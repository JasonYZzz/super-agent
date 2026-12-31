import asyncio
from uuid import uuid4

from agentscope.app._tool import TeamSay
from agentscope.message import Msg, TextBlock, ThinkingBlock
from test_core_runs import assistant
from test_service import running, status

from super_agent.identity import Principal
from super_agent.settings import Settings


async def test_assemble_native_team_and_search_visible_messages(tmp_path, monkeypatch):
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        lead = await assistant(client)
        agent = (await client.post("/agent/", json={"name": "Research"})).json()["agent_id"]
        views = (await client.get("/sessions/", params={"agent_id": lead["agent_id"]})).json()
        payload = {
            "request_id": str(uuid4()),
            "name": "Editorial desk",
            "leader": lead["agent_id"],
            "description": "Review sources",
            "members": [agent],
            "model": views["sessions"][0]["session"]["config"]["chat_model_config"],
        }
        assert (await client.post("/workbench/teams", json=payload)).status_code == 422
        (
            await client.patch(
                "/agent/" + agent,
                json={
                    "chat_config": {
                        "invite_config": {"invitable": True, "invite_description": "Research"}
                    }
                },
            )
        ).raise_for_status()
        team = (await client.post("/workbench/teams", json=payload)).raise_for_status().json()
        assert (await client.post("/workbench/teams", json=payload)).json()["id"] == team["id"]
        changed = await client.post("/workbench/teams", json={**payload, "name": "Reused ID"})
        assert changed.status_code == 409
        assert len((await client.get("/workbench/teams")).json()) == 1
        views = (await client.get("/sessions/", params={"agent_id": agent})).json()["sessions"]
        member = views[0]["session"]
        assert member["team_id"] == team["id"]
        assert member["origin"]["type"] == "team"
        assert views[0]["team"]["members"][0]["session_id"] == member["id"]
        assert len(views) == 1
        storage = app.state.core_runs.storage
        await storage.upsert_message(
            member["user_id"],
            member["id"],
            Msg(
                name="Research",
                role="assistant",
                content=[
                    ThinkingBlock(thinking="hidden-token"),
                    TextBlock(text="Visible body 唯一中文验证"),
                ],
            ),
        )

        async def search(q):
            return (
                (await client.get("/workbench/conversations", params={"q": q}))
                .raise_for_status()
                .json()["items"]
            )

        assert len(await search("Editorial")) == 2
        assert (await search("唯一中文"))[0]["id"] == member["id"]
        assert not await search("hidden-token")
        assert not await search("%")

        core = app.state.core_runs
        deliver = TeamSay(
            storage=core.storage,
            message_bus=core.bus,
            workspace_manager=core.workspaces,
            user_id=member["user_id"],
            agent_id=lead["agent_id"],
            session_id=team["session_id"],
            role="leader",
        )
        result = await deliver("Check the sources", to="Research@" + agent[:8])
        assert "Delivered to 1 recipient" in result.content[0].text
        # The offline worker must finish its native turn before the test releases its workspace.
        ids = {"agent_id": agent, "session_id": member["id"]}
        await status(client, ids, "awaiting_permission")
        (
            await client.post(f"/sessions/{member['id']}/interrupt", params={"agent_id": agent})
        ).raise_for_status()
        await status(client, ids, "idle")
        # Interrupting a member also wakes the leader. Let the native turn
        # finish its workspace probes before closing the application's loop.
        for sid in (member["id"], team["session_id"]):
            if task := core.native.chat_run_registry.get(sid):
                await asyncio.wait_for(asyncio.shield(task), 10)

        async def another_owner(request):
            return Principal("another-owner", False)

        monkeypatch.setattr(
            "super_agent.identity.Identity.authenticate",
            lambda self, request: another_owner(request),
        )
        assert not await search("Editorial")
        assert not await search("唯一中文")
        assert (await client.get("/workbench/teams")).json() == []
