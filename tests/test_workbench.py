import asyncio

from test_core_runs import assistant, wait
from test_service import create, running

from super_agent.identity import Principal, owner_id
from super_agent.settings import Settings


async def test_role_delegation_delivery_and_owner_scope(tmp_path, monkeypatch):
    cfg = Settings(data_dir=tmp_path)
    async with running(cfg) as (app, client):
        role = await create(client)
        other = await assistant(client)
        attachment = (
            (
                await client.post(
                    "/run-inputs",
                    files={"file": ("minutes.md", "联调改到周五".encode(), "text/markdown")},
                )
            )
            .raise_for_status()
            .json()
        )
        body = {
            **role,
            "request_id": "release-brief",
            "text": "使用 project-brief 整理发布简报",
            "attachments": [attachment],
        }
        endpoint = "/assistant/messages"
        wrong = await client.post(endpoint, json={**body, "agent_id": other["agent_id"]})
        assert wrong.status_code == 404
        first, replay = await asyncio.gather(*(client.post(endpoint, json=body) for _ in range(2)))
        run = first.raise_for_status().json()
        assert replay.raise_for_status().json()["id"] == run["id"]
        assert (await client.post(endpoint, json={**body, "text": "改目标"})).status_code == 409
        done = await wait(client, run["id"], {"succeeded"})
        assert done["agent_id"] == role["agent_id"] and done["session_id"] == role["session_id"]
        assert "联调改到周五" in done["result"]["conclusion"]
        tasks = {
            "view": "deliveries",
            "agent_id": role["agent_id"],
            "q": "周五",
            "with_total": "true",
        }
        found = (await client.get("/workbench/records", params=tasks)).raise_for_status().json()
        assert found["total"] == 1 and found["items"][0]["run"]["id"] == run["id"]
        assert not (
            await client.get("/workbench/records", params={**tasks, "agent_id": other["agent_id"]})
        ).json()["items"]
        assert "project-brief" in done["skill_versions"] and done["plan"]
        assert done["revision_available"]
        revise_url = f"/runs/{run['id']}/revise"
        edit = {"request_id": "brief-v2", "version": done["version"], "text": "请突出日期变化"}
        assert (
            await client.post(revise_url, json={**edit, "version": done["version"] - 1})
        ).status_code == 409
        draft = (await client.post(revise_url, json=edit)).raise_for_status().json()
        replay = (await client.post(revise_url, json=edit)).raise_for_status().json()
        assert replay["id"] == draft["id"] != run["id"]
        assert draft["revision_of"] == run["id"] and draft["session_id"] == role["session_id"]
        assert (await client.post(revise_url, json={**edit, "text": "其他要求"})).status_code == 409
        revised = await wait(client, draft["id"], {"succeeded"})
        assert revised["skill_versions"] == done["skill_versions"]
        assert "联调改到周五" in revised["result"]["conclusion"]
        assert (await client.get("/runs/" + run["id"])).json()["result"] == done["result"]
        store = app.state.core_runs.store
        async with store.engine.begin() as conn:
            for seq in range(101, 129):
                await store.event(
                    conn, run["id"], seq, "waiting_user", "historical notice", run["created"] - 1
                )
        query = {"view": "notifications", "agent_id": role["agent_id"]}
        first_page = (await client.get("/workbench/records", params=query)).json()
        second_page = (
            await client.get("/workbench/records", params={**query, "before": first_page["next"]})
        ).json()
        events = [
            (e["run"]["id"], e["seq"]) for page in [first_page, second_page] for e in page["items"]
        ]
        assert len(first_page["items"]) == 25
        assert len(set(events)) == len(events)
        assert {(run["id"], seq) for seq in range(101, 129)} <= set(events)

        async def other_principal(request):
            return Principal("other-verified-owner", False)

        monkeypatch.setattr(app.state.identity, "authenticate", other_principal)
        assert (await client.get("/workbench/records", params=tasks)).json()["total"] == 0
        assert not (await client.get("/workbench/records", params=query)).json()["items"]
        assert (
            await client.post("/workbench/notifications/" + run["id"] + "/101/read")
        ).status_code == 404

        assert (await client.post(revise_url, json=edit)).status_code == 404
        assert (await client.post(endpoint, json=body)).status_code == 404


async def test_decision_review_revision_keeps_pasted_material(tmp_path):
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        role = await create(client)
        # A role created before the upgrade has its own existing skill selection.
        role_owner = owner_id("local", "development", "operator")
        ws = await app.state.workspaces.get_workspace(
            role_owner, role["agent_id"], role["session_id"]
        )
        await ws.remove_skill("decision-review", agent_id=role["agent_id"])
        run = (
            (
                await client.post(
                    "/assistant/messages",
                    json={
                        **role,
                        "request_id": "decision",
                        "text": "使用 decision-review 梳理以下记录。\n团队已确认周五联调。",
                    },
                )
            )
            .raise_for_status()
            .json()
        )
        first = await wait(client, run["id"], {"succeeded"})
        assert "decision-review" in first["skill_versions"] and first["result"]["checks"]
        next_run = (
            (
                await client.post(
                    f"/runs/{run['id']}/revise",
                    json={
                        "text": "请突出已决定的事项",
                        "version": first["version"],
                        "request_id": "decision-v2",
                    },
                )
            )
            .raise_for_status()
            .json()
        )
        revised = await wait(client, next_run["id"], {"succeeded"})
        assert any(
            e["source"] == "revision/material" and "周五联调" in e["quote"]
            for e in revised["result"]["evidence"]
        )
