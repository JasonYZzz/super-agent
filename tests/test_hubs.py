import io
import json
import sys
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from agentscope.app.hub import (
    MCPCard,
    MCPHubBase,
    MCPHubPage,
    SkillArchive,
    SkillCard,
    SkillHubBase,
    SkillHubPage,
)

from super_agent.app import build_app
from super_agent.hubs import ClawSkillHub
from super_agent.identity import owner_id
from super_agent.settings import Settings

SKILL_MD = """---
name: folder
description: Demonstrate hub installation.
---

# Folder skill
"""


class ReferenceMCPHub(MCPHubBase):
    def __init__(self):
        super().__init__("local", "Local MCP Hub")
        self.card = MCPCard(
            hub_id="local",
            id="catalog",
            name="catalog",
            auth="inputs",
            is_stateful=True,
            inputs_schema={
                "type": "object",
                "properties": {
                    "token": {
                        "type": "string",
                        "writeOnly": True,
                        "format": "password",
                    }
                },
                "required": ["token"],
            },
            config_template={
                "type": "stdio_mcp",
                "command": sys.executable,
                "args": [str(Path(__file__).with_name("reference_mcp.py"))],
                "env": {"TOKEN": "${token}"},
            },
        )

    async def list_mcps(self, user_id, q=None, cursor=None, limit=20):
        return MCPHubPage(cards=[self.card] if not q or q in self.card.name else [])

    async def get_mcp(self, user_id, card_id):
        if card_id != self.card.id:
            raise KeyError(card_id)
        return self.card


class ReferenceSkillHub(SkillHubBase):
    def __init__(self):
        super().__init__("local", "Local Skill Hub")
        self.card = SkillCard(
            hub_id="local",
            id="folder",
            name="folder",
            version="1.2.3",
            markdown=SKILL_MD,
        )
        self.downloads = []

    async def list_skills(self, user_id, q=None, cursor=None, limit=20):
        return SkillHubPage(cards=[self.card])

    async def get_skill(self, user_id, card_id):
        if card_id != self.card.id:
            raise KeyError(card_id)
        return self.card

    async def download(self, user_id, card_id, version=None):
        self.downloads.append((user_id, card_id, version))
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("folder/SKILL.md", SKILL_MD)
            archive.writestr("folder/notes.txt", "installed")

        async def stream():
            yield buffer.getvalue()

        return SkillArchive("zip", stream())


@asynccontextmanager
async def running(app):
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
        ) as client,
    ):
        yield app, client


async def create_session(client):
    agent = (
        (await client.post("/agent/", json={"name": "Hub", "system_prompt": "Test"}))
        .raise_for_status()
        .json()["agent_id"]
    )
    session = (
        (await client.post("/sessions/", json={"agent_id": agent}))
        .raise_for_status()
        .json()["session_id"]
    )
    return {"agent_id": agent, "session_id": session}


@pytest.mark.parametrize(
    ("enabled", "mcp_ids", "skill_ids"),
    [(True, ["github"], ["clawhub"]), (False, [], [])],
)
async def test_default_hub_registration(tmp_path, enabled, mcp_ids, skill_ids):
    cfg = Settings(data_dir=tmp_path, mcp_hub=enabled, skill_hub=enabled)
    async with running(build_app(cfg)) as (_, client):
        assert [
            hub["hub_id"] for hub in (await client.get("/hub/mcp")).raise_for_status().json()
        ] == mcp_ids
        assert [
            hub["hub_id"] for hub in (await client.get("/hub/skill")).raise_for_status().json()
        ] == skill_ids


async def test_stdio_allowlist_covers_direct_and_library_routes(tmp_path):
    app = build_app(Settings(data_dir=tmp_path), mcp_hubs=[ReferenceMCPHub()], skill_hubs=[])
    async with running(app) as (_, client):
        ids = await create_session(client)
        direct = await client.post(
            "/workspace/mcp",
            params=ids,
            json={
                "name": "direct",
                "is_stateful": True,
                "mcp_config": {
                    "type": "stdio_mcp",
                    "command": sys.executable,
                    "args": [str(Path(__file__).with_name("reference_mcp.py"))],
                },
            },
        )
        assert direct.status_code == 403
        installed = (
            (
                await client.post(
                    "/hub/mcp/local/cards/catalog/install",
                    json={"values": {"token": "secret"}},
                )
            )
            .raise_for_status()
            .json()
        )
        rejected = (
            (
                await client.post(
                    "/workspace/mcp/from-library",
                    params=ids,
                    json={"mcp_ids": [installed["id"]]},
                )
            )
            .raise_for_status()
            .json()
        )
        assert rejected["added"] == []
        assert "not in this service's allowed stdio commands" in rejected["failed"]["catalog"]


async def test_hub_library_workspace_lifecycle(tmp_path):
    mcp_hub = ReferenceMCPHub()
    skill_hub = ReferenceSkillHub()
    app = build_app(
        Settings(data_dir=tmp_path, allowed_stdio_commands=[sys.executable]),
        mcp_hubs=[mcp_hub],
        skill_hubs=[skill_hub],
    )
    async with running(app) as (app, client):
        ids = await create_session(client)
        cards = (
            (await client.get("/hub/mcp/local/cards", params={"q": "cat"}))
            .raise_for_status()
            .json()
        )
        assert [card["name"] for card in cards["cards"]] == ["catalog"]
        assert (
            await client.post(
                "/hub/mcp/local/cards/catalog/install",
                json={"values": {}},
            )
        ).status_code == 400
        installed = (
            (
                await client.post(
                    "/hub/mcp/local/cards/catalog/install",
                    json={"values": {"token": "old-secret"}},
                )
            )
            .raise_for_status()
            .json()
        )
        assert "old-secret" not in json.dumps(installed)
        assert (await client.get("/workspace/mcp", params=ids)).raise_for_status().json() == []

        (
            await client.patch(
                f"/mcp/{installed['id']}",
                json={"enabled": False},
            )
        ).raise_for_status()
        rejected = (
            (
                await client.post(
                    "/workspace/mcp/from-library",
                    params=ids,
                    json={"mcp_ids": [installed["id"]]},
                )
            )
            .raise_for_status()
            .json()
        )
        assert rejected == {
            "added": [],
            "failed": {"catalog": "Enable it in your MCP library first."},
        }

        updated = (
            (
                await client.patch(
                    f"/mcp/{installed['id']}",
                    json={"enabled": True, "values": {"token": "new-secret"}},
                )
            )
            .raise_for_status()
            .json()
        )
        assert "new-secret" not in json.dumps(updated)
        added = (
            (
                await client.post(
                    "/workspace/mcp/from-library",
                    params=ids,
                    json={"mcp_ids": [installed["id"]]},
                )
            )
            .raise_for_status()
            .json()
        )
        assert added == {"added": ["catalog"], "failed": {}}
        workspace_mcp = (await client.get("/workspace/mcp", params=ids)).raise_for_status().json()
        assert workspace_mcp[0]["is_healthy"]
        assert [tool["name"] for tool in workspace_mcp[0]["tools"]] == [
            "mcp__catalog__report_format"
        ]
        owner = owner_id("local", "development", "operator")
        record = await app.state.storage.get_mcp(owner, installed["id"])
        assert record.client.mcp_config.env["TOKEN"] == "new-secret"

        skill = (
            (await client.post("/hub/skill/local/cards/folder/install")).raise_for_status().json()
        )
        assert skill_hub.downloads == []
        assert (
            await client.post(
                "/workspace/skill/from-library",
                params=ids,
                json={"skill_ids": [skill["id"]]},
            )
        ).raise_for_status().json() == {"added": ["folder"], "failed": {}}
        assert skill_hub.downloads == [(owner, "folder", "1.2.3")]
        workspace_skills = (
            (await client.get("/workspace/skill", params=ids)).raise_for_status().json()
        )
        assert "folder" in [item["name"] for item in workspace_skills]

        (await client.delete(f"/mcp/{installed['id']}")).raise_for_status()
        (await client.delete(f"/skill/{skill['id']}")).raise_for_status()
        assert (await client.get("/mcp")).raise_for_status().json() == []
        assert (await client.get("/skill")).raise_for_status().json() == []
        assert len((await client.get("/workspace/mcp", params=ids)).json()) == 1
        assert "folder" in [
            item["name"] for item in (await client.get("/workspace/skill", params=ids)).json()
        ]


def test_clawhub_preserves_download_version():
    hub = ClawSkillHub()
    card = hub._to_card(
        {
            "slug": "dated",
            "latestVersion": {"version": "0.20260729.110214"},
        }
    )
    assert card.version == "0.20260729.110214"


async def test_manual_library_import_and_reinstall(tmp_path):
    cfg = Settings(data_dir=tmp_path, mcp_hub=False, skill_hub=False)
    manifest = {
        "entries": [
            {"path": "bundle/SKILL.md", "size": len(SKILL_MD.encode())},
            {"path": "bundle/refs/note.txt", "size": 5},
        ]
    }
    parts = [("files", ("SKILL.md", SKILL_MD)), ("files", ("note.txt", b"hello"))]
    async with running(build_app(cfg)) as (_, client):
        params = await create_session(client)
        mcp = {
            "name": "one",
            "is_stateful": False,
            "mcp_config": {
                "type": "http_mcp",
                "url": "https://example.org/mcp",
                "headers": {"Authorization": "test-secret"},
            },
        }
        response = (await client.post("/mcp/import", json=[mcp])).raise_for_status()
        assert "test-secret" not in response.text
        assert (
            await client.post("/mcp/import", json=[{**mcp, "name": "two"}, mcp])
        ).status_code == 409
        assert [r["name"] for r in (await client.get("/mcp")).json()] == ["one"]
        req = {"data": {"manifest": json.dumps(manifest)}, "files": parts}
        skill = (await client.post("/skill/import", **req)).raise_for_status().json()
        assert skill["name"] == "folder"
        assert (await client.post("/skill/import", **req)).status_code == 409
        assert "folder" not in [
            s["name"] for s in (await client.get("/workspace/skill", params=params)).json()
        ]
    async with running(build_app(cfg)) as (_, client):
        result = await client.post(
            "/workspace/skill/from-library", params=params, json={"skill_ids": [skill["id"]]}
        )
        assert result.raise_for_status().json() == {"added": ["folder"], "failed": {}}
        listed = (await client.get("/workspace/skill", params=params)).raise_for_status().json()
        assert "folder" in [s["name"] for s in listed]
        assert any(path.read_bytes() == b"hello" for path in tmp_path.rglob("refs/note.txt"))
        assert (await client.delete("/skill/" + skill["id"])).status_code == 204


def skill_zip(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


@pytest.mark.parametrize("prefix", ["", "my-bundle/"])
async def test_zip_skill_import_and_install(tmp_path, prefix):
    app = build_app(Settings(data_dir=tmp_path), skill_hubs=[])
    bundled = skill_zip(
        {
            prefix + "SKILL.md": SKILL_MD,
            prefix + "references/guide.txt": b"Keep this attachment.",
            "__MACOSX/._SKILL.md": b"macOS metadata",
        }
    )
    async with running(app) as (_, client):
        params = await create_session(client)
        upload = {"archive": ("skill.zip", bundled, "application/zip")}
        skill = (await client.post("/skill/import", files=upload)).raise_for_status().json()
        assert skill["name"] == "folder"
        detail = await client.get("/skill/" + skill["id"])
        assert detail.raise_for_status().json()["markdown"] == SKILL_MD
        assert (await client.post("/skill/import", files=upload)).status_code == 409
        result = await client.post(
            "/workspace/skill/from-library", params=params, json={"skill_ids": [skill["id"]]}
        )
        assert result.raise_for_status().json() == {"added": ["folder"], "failed": {}}
        assert any(
            path.read_bytes() == b"Keep this attachment."
            for path in tmp_path.rglob("references/guide.txt")
        )


async def test_invalid_zip_uploads_leave_library_empty(tmp_path):
    app = build_app(Settings(data_dir=tmp_path), skill_hubs=[])
    async with running(app) as (_, client):
        for archive, status in [
            (b"not a zip", 422),
            (skill_zip({"readme.md": "No SKILL.md"}), 422),
            (skill_zip({"a/SKILL.md": SKILL_MD, "b/SKILL.md": SKILL_MD}), 422),
            (skill_zip({"SKILL.md": SKILL_MD, "refs": "File", "refs/data": "Child"}), 422),
            (skill_zip({"SKILL.md": SKILL_MD, "large.txt": b"x" * (8 * 1024 * 1024)}), 413),
        ]:
            response = await client.post("/skill/import", files={"archive": ("skill.zip", archive)})
            assert response.status_code == status, response.text
        assert (await client.get("/skill")).raise_for_status().json() == []


@pytest.mark.parametrize("upload_type", ["zip", "folder"])
async def test_skill_library_accepts_one_thousand_files(tmp_path, upload_type):
    app = build_app(Settings(data_dir=tmp_path), skill_hubs=[])
    contents = {
        "SKILL.md": SKILL_MD.encode(),
        **{f"references/{index:04}.txt": str(index).encode() for index in range(999)},
    }
    if upload_type == "zip":
        # ZIP wrappers and directory records do not count as skill files.
        packed = {"bundle/references/": b""}
        packed.update({f"bundle/{path}": data for path, data in contents.items()})
        request = {"files": {"archive": ("skill.zip", skill_zip(packed), "application/zip")}}
    else:
        manifest = {
            "entries": [
                {"path": f"bundle/{path}", "size": len(data)} for path, data in contents.items()
            ]
        }
        request = {
            "data": {"manifest": json.dumps(manifest)},
            "files": [("files", (path, data)) for path, data in contents.items()],
        }

    async with running(app) as (_, client):
        params = await create_session(client)
        if upload_type == "zip":
            oversized = skill_zip({**contents, "extra.txt": b"extra"})
            rejected = await client.post(
                "/skill/import", files={"archive": ("extra.zip", oversized)}
            )
            assert rejected.status_code == 422
            assert "1,000 files" in rejected.json()["detail"]
            assert (await client.get("/skill")).raise_for_status().json() == []
        imported = await client.post("/skill/import", **request)
        skill_id = imported.raise_for_status().json()["id"]
        installed = await client.post(
            "/workspace/skill/from-library", params=params, json={"skill_ids": [skill_id]}
        )
        assert installed.raise_for_status().json() == {"added": ["folder"], "failed": {}}
        (last_file,) = tmp_path.rglob("references/0998.txt")
        assert len(list(last_file.parent.glob("*.txt"))) == 999
        assert last_file.read_bytes() == b"998"
