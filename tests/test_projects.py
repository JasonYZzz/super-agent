import json

import pytest
from sqlalchemy import select
from test_core_runs import assistant
from test_service import running

from super_agent.identity import owner_id
from super_agent.plugins import WorkspaceTools
from super_agent.projects import execution
from super_agent.records import project_sessions
from super_agent.settings import Settings


async def test_project_membership_and_files(tmp_path):
    root = tmp_path / "existing"
    root.mkdir()
    (root / "notes.md").write_text("data")
    (root / "outside").symlink_to(tmp_path)
    cfg = Settings(data_dir=tmp_path / "service")
    owner = owner_id("local", "development", "operator")
    async with running(cfg) as (app, client):
        ids = await assistant(client)
        aid, sid = ids["agent_id"], ids["session_id"]
        url = "/projects/sessions/" + sid
        create = {"name": "My project", "root": str(root), "notes": "Use the glossary"}
        assert (await client.post("/projects", json={**create, "root": "/"})).status_code == 422
        pid = (await client.post("/projects", json=create)).raise_for_status().json()["id"]
        assert (await client.post("/projects", json=create)).status_code == 409
        binding = {"agent_id": aid, "project_id": pid}
        (await client.post(url, json=binding)).raise_for_status()
        assert (
            await client.post(url, json={**binding, "project_id": "missing"})
        ).status_code == 404
        listing = (await client.get("/projects")).raise_for_status().json()
        assert listing[0]["sessions"][0]["id"] == sid
        files = (await client.get("/workspace/composer/directory", params=ids)).raise_for_status()
        assert files.json()["entries"] == [{"name": "notes.md", "is_dir": False}]
        sid2 = (
            (await client.post("/sessions/", json={"agent_id": aid}))
            .raise_for_status()
            .json()["session_id"]
        )
        session = await app.state.storage.get_session(owner, aid, sid)
        wid = session.config.workspace_id
        ws = await app.state.workspaces.get_workspace(owner, aid, sid, wid)
        other = await app.state.workspaces.get_workspace(owner, aid, sid2, wid)
        assert execution(other).workdir != str(root)
        assert execution(ws).workdir == str(root)
        tools = await ws.list_tools()
        assert await tools[0]._get_effective_cwd() == str(root)
        publish = WorkspaceTools(app.state.engine, owner, sid, ws)
        assert "Use the glossary" in await publish.on_system_prompt(None, "")
        path = json.loads(await publish.publish_report("# Findings\n\nReport"))["path"]
        (await client.post("/projects/sessions/" + sid2, json=binding)).raise_for_status()
        outputs = (
            (
                await client.get(
                    "/projects/outputs/" + sid2, params={"agent_id": aid, "shared": True}
                )
            )
            .raise_for_status()
            .json()
        )
        assert outputs["files"][0]["name"] == "Findings.md"
        save = f"/projects/{pid}/save"
        source = {**ids, "path": path}
        assert (await client.post(save, json={**source, "path": "notes.md"})).status_code == 404
        assert (await client.post(save, json=source)).json()["name"] == "Findings.md"
        assert (await client.post(save, json=source)).json()["name"] == "Findings (1).md"
        assert (root / "Findings.md").read_text().startswith("# Findings")
        with pytest.raises(ValueError):
            await publish.publish_file("../notes.md")
        with pytest.raises(ValueError):
            await publish.publish_file("outside/existing/notes.md")
        await publish.publish_report("# Findings\n\nUpdated report")
        same_name = (await client.get("/projects/outputs/" + sid, params={"agent_id": aid})).json()
        assert [f["version"] for f in same_name["files"]] == [2, 1]
        assert not (await client.get("/projects/outputs/" + sid2, params={"agent_id": aid})).json()[
            "files"
        ]
        (await client.post(url, json={**binding, "project_id": None})).raise_for_status()
        assert (await client.post(save, json=source)).status_code == 404
        assert (await client.get("/workspace/files", params={**ids, "path": path})).text.startswith(
            "# Findings"
        )
        (await client.patch("/projects/" + pid, json={"archived": True})).raise_for_status()
        assert (await client.post(url, json=binding)).status_code == 404
        async with app.state.engine.connect() as conn:
            assert (await conn.scalars(select(project_sessions.c.session_id))).all() == [sid2]
    async with running(cfg) as (_, client):
        assert (await client.get("/projects")).json()[0]["archived"]
        assert (root / "notes.md").read_text() == "data"


async def test_project_turn_uses_selected_folder_and_publishes_files(tmp_path, monkeypatch):
    from agentscope.message import TextBlock
    from test_core_runs import answer, invoke, receipts, send, system_prompt, wait

    from super_agent.demo_model import DemoModel

    prompts = []

    async def model(self, model_name, messages, **kwargs):
        prompts.append(system_prompt(messages))
        done = {b.name for b in receipts(messages)}
        if "Bash" not in done:
            return answer(invoke("Bash", command="echo hello > result.txt"))
        if "publish_file" not in done:
            return answer(invoke("publish_file", path="result.txt"))
        return answer(TextBlock(text="Done"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path)) as (_, client):
        home = await assistant(client)
        agent, session = home["agent_id"], home["session_id"]
        pid = (
            (await client.post("/projects", json={"name": "Test", "notes": "My instructions"}))
            .raise_for_status()
            .json()["id"]
        )
        (
            await client.post(
                "/projects/sessions/" + session, json={"agent_id": agent, "project_id": pid}
            )
        ).raise_for_status()
        (
            await client.patch(
                "/sessions/" + session,
                params={"agent_id": agent},
                json={"permission_mode": "bypass"},
            )
        ).raise_for_status()
        row = await send(client, home, "publish", "Create result.txt")
        await wait(client, row["id"], {"succeeded"})
        assert (tmp_path / "projects" / pid / "result.txt").read_text() == "hello\n"
        assert "My instructions" in prompts[-1]
        data = (
            (await client.get("/projects/outputs/" + session, params={"agent_id": agent}))
            .raise_for_status()
            .json()
        )
        assert data["files"][0]["name"] == "result.txt"
        assert data["tasks"][0]["state"] == "succeeded"
        params = {**home, "path": data["files"][0]["path"]}
        assert (await client.get("/workspace/files", params=params)).text == "hello\n"


@pytest.mark.parametrize("name", [None, "", "   ", "  自定义  "])
async def test_folder_default_and_override(tmp_path, name):
    folder = tmp_path / "示例 项目"
    folder.mkdir()
    async with running(Settings(data_dir=tmp_path / "service")) as (_, client):
        body = {"root": f"{folder}/"}
        if name is not None:
            body["name"] = name
        (await client.post("/projects", json=body)).raise_for_status()
        (item,) = (await client.get("/projects")).json()
        assert item["name"] == ((name or "").strip() or folder.name)
        assert item["root"] == str(folder.resolve())
        assert not item["managed"]
        assert not list(folder.iterdir())


async def test_native_folder_selection_does_not_create_project(tmp_path, monkeypatch):
    folder = tmp_path / "Project"
    folder.mkdir()
    async with running(Settings(data_dir=tmp_path / "service")) as (_, client):
        url = "/projects/choose-folder"
        monkeypatch.setattr("super_agent.projects.choose_folder", lambda: str(folder))
        assert (await client.post(url, json={})).json() == {"root": str(folder.resolve())}
        monkeypatch.setattr("super_agent.projects.choose_folder", lambda: None)
        assert (await client.post(url, json={})).json() == {"root": None}
        assert (await client.post(url, content="")).status_code == 415
        assert (await client.post("/projects", json={"name": "  "})).status_code == 422
        assert (await client.get("/projects")).json() == []
        assert not (tmp_path / "service" / "projects").exists()
