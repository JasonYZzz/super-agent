import asyncio
import json
import time
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import httpx
import jwt
import pytest
from agentscope.app._service import ResourceAccessService
from agentscope.app.access import ResourceKind
from agentscope.app.message_bus import RedisMessageBus
from cryptography.hazmat.primitives.asymmetric import rsa
from fakeredis import FakeServer
from fakeredis.aioredis import FakeRedis

from super_agent.app import build_app
from super_agent.identity import FileSharingPolicy, owner_id
from super_agent.settings import Settings


@asynccontextmanager
async def running(cfg, bus=None):
    app = build_app(cfg, message_bus=bus, enable_demo=True)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client,
    ):
        yield app, client


async def create(client):
    agent = (
        (await client.post("/agent/", json={"name": "Local", "system_prompt": "Summarize project updates."}))
        .raise_for_status()
        .json()["agent_id"]
    )
    credential = (
        (
            await client.post(
                "/credential/", json={"data": {"type": "harness_demo", "name": "Local"}}
            )
        )
        .raise_for_status()
        .json()["credential_id"]
    )
    session = (
        (
            await client.post(
                "/sessions/",
                json={
                    "agent_id": agent,
                    "name": "Local",
                    "chat_model_config": {
                        "type": "harness_demo_model",
                        "model": "demo",
                        "parameters": {},
                        "credential_id": credential,
                    },
                },
            )
        )
        .raise_for_status()
        .json()["session_id"]
    )
    return {"agent_id": agent, "session_id": session}


async def status(client, ids, wanted):
    for _ in range(150):
        r = await client.get(
            f"/sessions/{ids['session_id']}/status", params={"agent_id": ids["agent_id"]}
        )
        if r.raise_for_status().json()["status"] == wanted:
            return
        await asyncio.sleep(0.03)
    pytest.fail(f"Expected {wanted}, last status {r.text}")


@pytest.mark.parametrize("action", ["allow", "deny", "interrupt"])
async def test_two_replicas_share_approvals_and_results(tmp_path, action):
    backend = FakeServer()
    one, two = [FakeRedis(server=backend, decode_responses=True) for _ in range(2)]
    cfg = Settings(data_dir=tmp_path)
    async with (
        running(cfg, RedisMessageBus(connection_pool=one.connection_pool)) as (_, a),
        running(cfg, RedisMessageBus(connection_pool=two.connection_pool)) as (app, b),
    ):
        ids = await create(a)
        agent, session = ids["agent_id"], ids["session_id"]
        msg = {"name": "user", "role": "user", "content": [{"type": "text", "text": "report"}]}
        queued = await a.post("/chat/", json={**ids, "input": msg})
        assert queued.raise_for_status().json()["queue_item_id"]
        await status(b, ids, "awaiting_permission")
        record = await app.state.storage.get_session(
            owner_id("local", "development", "operator"), agent, session
        )
        pending = next(
            c
            for m in record.state.context
            for c in m.get_content_blocks("tool_call")
            if c.state == "asking"
        )
        assert pending.name == "publish_report"
        path = f"artifacts/{session}"

        async def listing():
            return (
                (
                    await a.get(
                        "/workspace/directories",
                        params={**ids, "path": path, "exports_only": True},
                    )
                )
                .raise_for_status()
                .json()["entries"]
            )

        assert await listing() == []
        if action == "interrupt":
            (
                await b.post(f"/sessions/{session}/interrupt", params={"agent_id": agent})
            ).raise_for_status()
        else:
            decision = {
                "type": "USER_CONFIRM_RESULT",
                "reply_id": record.state.reply_id,
                "confirm_results": [
                    {
                        "confirmed": action == "allow",
                        "tool_call": pending.model_dump(mode="json"),
                    }
                ],
            }
            invalid = json.loads(json.dumps(decision))
            invalid["confirm_results"][0]["tool_call"]["input"] = "{}"
            assert (await b.post("/chat/", json={**ids, "input": invalid})).status_code == 409
            if action == "allow":
                forged = json.loads(json.dumps(decision))
                forged["confirm_results"][0]["rules"] = [
                    {
                        "tool_name": "Bash",
                        "rule_content": None,
                        "behavior": "allow",
                        "source": "suggested",
                    }
                ]
                assert (await b.post("/chat/", json={**ids, "input": forged})).status_code == 409
                decision["confirm_results"][0]["rules"] = [
                    rule.model_dump(mode="json") for rule in pending.suggested_rules
                ]
            (await b.post("/chat/", json={**ids, "input": decision})).raise_for_status()
        await status(b, ids, "idle")
        entries = await listing()
        if action == "allow":
            saved = await app.state.storage.get_session(
                owner_id("local", "development", "operator"), agent, session
            )
            assert saved.state.permission_context.allow_rules["publish_report"]
            assert len(entries) == 1
            params = {**ids, "path": path + "/" + entries[0]["name"]}
            token = (
                (await a.post("/workspace/files/download-token", params=params))
                .raise_for_status()
                .json()["token"]
            )
            assert (
                "report"
                in (await b.get("/workspace/files", params={**params, "token": token}))
                .raise_for_status()
                .text
            )
            mismatch = {**params, "path": path + "/other", "token": token}
            assert (await b.get("/workspace/files", params=mismatch)).status_code == 401
            secret = (tmp_path / "download.key").read_text()
            expired = jwt.encode(
                {
                    "sub": "owner",
                    "aud": "harness-download",
                    "agent": agent,
                    "session": session,
                    "path": params["path"],
                    "exp": time.time() - 1,
                },
                secret,
                algorithm="HS256",
            )
            assert (
                await b.get("/workspace/files", params={**params, "token": expired})
            ).status_code == 401
            (tmp_path / "workspaces" / agent / params["path"]).write_text("changed")
            assert (await a.get("/workspace/files", params=params)).status_code == 409
        else:
            assert entries == []
    await one.connection_pool.aclose()
    await two.connection_pool.aclose()


@pytest.mark.parametrize(
    ("mode", "expected_status", "report_count", "refusal"),
    [
        ("bypass", "idle", 1, None),
        ("explore", "idle", 0, "explore"),
        ("dont_ask", "idle", 0, "dont_ask"),
        ("accept_edits", "awaiting_permission", 0, None),
        ("default", "awaiting_permission", 0, None),
    ],
)
async def test_mode_change_rechecks_parked_approval(tmp_path, mode, expected_status, report_count, refusal):
    backend = FakeServer()
    one, two = [FakeRedis(server=backend, decode_responses=True) for _ in range(2)]
    cfg = Settings(data_dir=tmp_path)
    async with (
        running(cfg, RedisMessageBus(connection_pool=one.connection_pool)) as (_, a),
        running(cfg, RedisMessageBus(connection_pool=two.connection_pool)) as (app, b),
    ):
        ids = await create(a)
        agent, session = ids["agent_id"], ids["session_id"]
        msg = {"name": "user", "role": "user", "content": [{"type": "text", "text": "report"}]}
        queued = await a.post("/chat/", json={**ids, "input": msg})
        assert queued.raise_for_status().json()["queue_item_id"]
        await status(b, ids, "awaiting_permission")
        # The switch lands on the other replica, which owns neither the card nor the session.
        (
            await b.patch(f"/sessions/{session}", params=ids, json={"permission_mode": mode})
        ).raise_for_status()
        await status(a, ids, expected_status)
        listing = (
            (
                await a.get(
                    "/workspace/directories",
                    params={**ids, "path": f"artifacts/{session}", "exports_only": True},
                )
            )
            .raise_for_status()
            .json()["entries"]
        )
        assert len(listing) == report_count
        record = await app.state.storage.get_session(
            owner_id("local", "development", "operator"), agent, session
        )
        # The mode, not a saved rule, answered the prompt.
        assert not record.state.permission_context.allow_rules
        assert record.state.permission_context.mode.value == mode
        history = (await a.get(f"/sessions/{session}/messages", params=ids)).json()["messages"]
        results = [
            block for msg in history for block in msg["content"] if block["type"] == "tool_result"
        ]
        if refusal:
            assert [block["state"] for block in results] == ["success", "denied"]
            assert refusal in str(results[-1]["output"])
        else:
            assert [block["state"] for block in results] == ["success"] * len(results)
    await one.connection_pool.aclose()
    await two.connection_pool.aclose()


async def test_mode_change_while_the_answer_is_running_waits_for_the_reply(tmp_path, monkeypatch):
    from super_agent.demo_model import DemoModel

    generate = DemoModel._call_api
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def paused(model, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 3:
            # The reply has resumed on the user's own answer and is still running here.
            entered.set()
            await release.wait()
        return await generate(model, *args, **kwargs)

    monkeypatch.setattr(DemoModel, "_call_api", paused)
    backend = FakeServer()
    one, two = [FakeRedis(server=backend, decode_responses=True) for _ in range(2)]
    cfg = Settings(data_dir=tmp_path)
    async with (
        running(cfg, RedisMessageBus(connection_pool=one.connection_pool)) as (_, a),
        running(cfg, RedisMessageBus(connection_pool=two.connection_pool)) as (app, b),
    ):
        ids = await create(a)
        agent, session = ids["agent_id"], ids["session_id"]
        msg = {"name": "user", "role": "user", "content": [{"type": "text", "text": "report"}]}
        queued = await a.post("/chat/", json={**ids, "input": msg})
        assert queued.raise_for_status().json()["queue_item_id"]
        await status(b, ids, "awaiting_permission")
        owner = owner_id("local", "development", "operator")
        record = await app.state.storage.get_session(owner, agent, session)
        pending = next(
            c
            for m in record.state.context
            for c in m.get_content_blocks("tool_call")
            if c.state == "asking"
        )
        decision = {
            "type": "USER_CONFIRM_RESULT",
            "reply_id": record.state.reply_id,
            "confirm_results": [
                {"confirmed": True, "tool_call": pending.model_dump(mode="json"), "rules": None}
            ],
        }
        (await a.post("/chat/", json={**ids, "input": decision})).raise_for_status()
        await asyncio.wait_for(entered.wait(), 10)
        # Storage still shows the call as asking while the reply runs on the other replica.
        (
            await b.patch(f"/sessions/{session}", params=ids, json={"permission_mode": "bypass"})
        ).raise_for_status()
        release.set()
        await status(b, ids, "idle")
        entries = (
            (
                await a.get(
                    "/workspace/directories",
                    params={**ids, "path": f"artifacts/{session}", "exports_only": True},
                )
            )
            .raise_for_status()
            .json()["entries"]
        )
        assert len(entries) == 1
        saved = await app.state.storage.get_session(owner, agent, session)
        assert saved.state.permission_context.mode.value == "bypass"
        reply = await app.state.storage.get_message(owner, session, saved.state.reply_id)
        assert reply.finished_reason == "completed" and reply.error is None
    await one.connection_pool.aclose()
    await two.connection_pool.aclose()


async def test_mode_change_resumes_a_parked_browser_tool(tmp_path, monkeypatch):
    from agentscope.message import TextBlock, ToolCallBlock
    from agentscope.model import ChatResponse

    from super_agent.demo_model import DemoModel

    async def model(self, model_name, messages, **kwargs):
        answered = any(b.type == "tool_result" for m in messages for b in m.content)
        block = (
            TextBlock(text="已记录。")
            if answered
            else ToolCallBlock(id="browser-call", name="client__notes", input='{"text": "hi"}')
        )
        return ChatResponse(content=[block], is_last=True)

    monkeypatch.setattr(DemoModel, "_call_api", model)
    tool = {
        "name": "client__notes",
        "description": "take a note",
        "read_only": False,
        "input_schema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    }
    msg = {"name": "user", "role": "user", "content": [{"type": "text", "text": "记一条笔记"}]}
    owner = owner_id("local", "development", "operator")
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        ids = await create(client)
        agent, session = ids["agent_id"], ids["session_id"]
        # Only the browser can run this tool, and it sends the definition with each request.
        queued = await client.post(
            "/chat/", json={**ids, "input": msg, "client_external_tools": [tool]}
        )
        assert queued.raise_for_status().json()["queue_item_id"]
        await status(client, ids, "awaiting_permission")
        path = f"/sessions/{session}"
        (await client.patch(path, params=ids, json={"permission_mode": "bypass"})).raise_for_status()
        await status(client, ids, "awaiting_external_result")
        record = await app.state.storage.get_session(owner, agent, session)
        [call] = [c for c in record.state.get_awaiting_tool_calls() if c.name == "client__notes"]
        assert call.state == "submitted"
        result = {
            "type": "EXTERNAL_EXECUTION_RESULT",
            "reply_id": record.state.reply_id,
            "execution_results": [
                {
                    "type": "tool_result",
                    "id": call.id,
                    "name": call.name,
                    "output": [{"type": "text", "text": "saved in the browser"}],
                    "state": "success",
                }
            ],
        }
        (
            await client.post(
                "/chat/", json={**ids, "input": result, "client_external_tools": [tool]}
            )
        ).raise_for_status()
        await status(client, ids, "idle")
        history = (await client.get(path + "/messages", params=ids)).json()["messages"]
        assert [
            b["state"] for m in history for b in m["content"] if b["type"] == "tool_result"
        ] == ["success"]

        # Without the definition, as after a restart on an in-memory bus, the card stays.
        other = await create(client)
        queued = await client.post(
            "/chat/", json={**other, "input": msg, "client_external_tools": [tool]}
        )
        assert queued.raise_for_status().json()["queue_item_id"]
        await status(client, other, "awaiting_permission")
        await app.state.core_runs.bus.registry_del(
            f"harness:client-tools:{other['session_id']}", "tools"
        )
        (
            await client.patch(
                f"/sessions/{other['session_id']}", params=other, json={"permission_mode": "bypass"}
            )
        ).raise_for_status()
        await asyncio.sleep(1.5)
        current = (
            await client.get(f"/sessions/{other['session_id']}/status", params={"agent_id": other["agent_id"]})
        ).raise_for_status().json()
        assert current["status"] == "awaiting_permission"


async def test_local_api_contract(tmp_path):
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        ids = await create(client)
        assert (
            await client.post("/sessions/", json={**ids, "workspace_id": "manual"})
        ).status_code == 403
        for mode in ("default", "accept_edits", "explore", "bypass", "dont_ask"):
            (
                await client.patch(
                    "/sessions/" + ids["session_id"],
                    params=ids,
                    json={"permission_mode": mode},
                )
            ).raise_for_status()
        assert (await client.get("/sop/")).status_code == 404
        assert (await client.get("/readyz")).status_code == 200
        assert (
            await client.get("/health", headers={"Host": "nonlocal.invalid"})
        ).status_code == 403
        schema = (await client.get("/openapi.json")).raise_for_status().json()
        assert schema["x-harness"] == {
            "live_permission_mode": True,
            "session_permission_modes": [
                "default",
                "accept_edits",
                "explore",
                "bypass",
                "dont_ask",
            ],
            "workspace_exports": True,
            "projects": True,
            "local_projects": True,
            "agentic_memory": True,
            "library_import": True,
            "composer_references": True,
            "assistant_chat": True,
            "core_runs": True,
            "role_delegation": True,
            "conversation_outputs": True,
            "message_edits": True,
            "workbench": True,
            "workbench_tasks": True,
            "assistant_workspace": True,
            "group_protocol": 1,
            "bot_avatars": True,
            "managed_report": False,
            "scheduler_running_on_instance": False,
            "knowledge_base_enabled": False,
            "persistent_confirmation_rules": True,
            "plugins": [],
            "context_engine": True,
            "run_policy": "autonomous",
        }
        # A run's context is diagnostics only: its route is listed, and has no request body.
        assert "/runs/{rid}/context" in schema["paths"]
        assert "/chat/" in schema["paths"] and not any(
            p.startswith("/sop/") for p in schema["paths"]
        )
        assert (
            await client.post(
                "/workspace/files/download-token", params={**ids, "path": "private.txt"}
            )
        ).status_code == 404

        record = await app.state.storage.get_session(
            owner_id("local", "development", "operator"), ids["agent_id"], ids["session_id"]
        )
        ws = await app.state.workspaces.get_workspace(
            record.user_id, ids["agent_id"], ids["session_id"], record.config.workspace_id
        )
        Path(ws.workdir, "subdir").mkdir()
        listing = (
            (await client.get("/workspace/directories", params={**ids, "path": ""}))
            .raise_for_status()
            .json()
        )
        assert listing["path"] == ws.workdir
        assert any(entry["name"] == "subdir" for entry in listing["entries"])
        exported = (
            (
                await client.get(
                    "/workspace/directories",
                    params={**ids, "path": "", "exports_only": True},
                )
            )
            .raise_for_status()
            .json()
        )
        assert exported == {"path": "", "entries": [{"name": "artifacts", "is_dir": True}]}
        (
            await client.patch("/sessions/" + ids["session_id"], params=ids, json={"cwd": "subdir"})
        ).raise_for_status()
        status_view = (await client.get("/workspace/status", params=ids)).raise_for_status().json()
        assert status_view["cwd"] == str(Path(ws.workdir, "subdir"))


async def test_configured_session_modes(tmp_path):
    modes = ("default", "explore", "dont_ask")
    async with running(Settings(data_dir=tmp_path, session_permission_modes=modes)) as (_, client):
        ids = await create(client)
        advertised = (await client.get("/openapi.json")).json()["x-harness"][
            "session_permission_modes"
        ]
        assert advertised == list(modes)
        for mode in advertised:
            response = await client.patch(
                "/sessions/" + ids["session_id"], params=ids, json={"permission_mode": mode}
            )
            response.raise_for_status()
            sessions = (await client.get("/sessions/", params={"agent_id": ids["agent_id"]})).json()
            assert sessions["sessions"][0]["session"]["state"]["permission_context"]["mode"] == mode


@pytest.mark.parametrize(
    ("mode", "expected_status", "report_count"),
    [
        ("default", "awaiting_permission", 0),
        ("accept_edits", "awaiting_permission", 0),
        ("explore", "idle", 0),
        ("bypass", "idle", 1),
        ("dont_ask", "idle", 0),
    ],
)
async def test_business_tools_follow_permission_mode(tmp_path, mode, expected_status, report_count):
    async with running(Settings(data_dir=tmp_path)) as (_, client):
        ids = await create(client)
        (
            await client.patch(
                "/sessions/" + ids["session_id"],
                params=ids,
                json={"permission_mode": mode},
            )
        ).raise_for_status()
        msg = {"name": "user", "role": "user", "content": [{"type": "text", "text": "report"}]}
        (await client.post("/chat/", json={**ids, "input": msg})).raise_for_status()
        if expected_status == "idle":
            for _ in range(150):
                history = (
                    (await client.get(f"/sessions/{ids['session_id']}/messages", params=ids))
                    .raise_for_status()
                    .json()["messages"]
                )
                if any(m["role"] == "assistant" and m.get("finished_at") for m in history):
                    break
                await asyncio.sleep(0.03)
            else:
                pytest.fail(f"Reply did not finish in {mode} mode")
        await status(client, ids, expected_status)
        listing = (
            (
                await client.get(
                    "/workspace/directories",
                    params={
                        **ids,
                        "path": f"artifacts/{ids['session_id']}",
                        "exports_only": True,
                    },
                )
            )
            .raise_for_status()
            .json()
        )
        assert len(listing["entries"]) == report_count


async def test_switch_permission_mode_while_reply_is_running(tmp_path, monkeypatch):
    from super_agent.demo_model import DemoModel

    entered, resume = asyncio.Event(), asyncio.Event()
    generate = DemoModel._call_api

    async def paused(model, *args, **kwargs):
        entered.set()
        await resume.wait()
        return await generate(model, *args, **kwargs)

    monkeypatch.setattr(DemoModel, "_call_api", paused)
    async with running(Settings(data_dir=tmp_path)) as (_, client):
        ids = await create(client)
        path = "/sessions/" + ids["session_id"]
        body = {"permission_mode": "explore"}
        message = {"name": "user", "role": "user", "content": [{"type": "text", "text": "report"}]}
        (await client.post("/chat/", json={**ids, "input": message})).raise_for_status()
        try:
            await asyncio.wait_for(entered.wait(), 5)
            assert (await client.patch(path, params=ids, json={"name": "other"})).status_code == 409
            assert (await client.patch(path, params={"agent_id": "wrong"}, json=body)).status_code == 404
            (await client.patch(path, params=ids, json=body)).raise_for_status()
        finally:
            resume.set()
        await status(client, ids, "idle")
        sessions = (await client.get("/sessions/", params=ids)).json()["sessions"]
        state = sessions[0]["session"]["state"]
        assert state["permission_context"]["mode"] == "explore"
        history = (await client.get(path + "/messages", params=ids)).json()["messages"]
        assert any(
            block.get("state") == "denied" and "explore" in str(block.get("output"))
            for msg in history for block in msg["content"] if block["type"] == "tool_result"
        )


@pytest.fixture
def local_jwks():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    payload = json.dumps({"keys": [{**jwk, "kid": "local", "use": "sig"}]}).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield key, f"http://127.0.0.1:{server.server_port}/jwks"
        finally:
            server.shutdown()
            thread.join()


async def test_oidc_tenants_same_subject_and_spoofed_header(tmp_path, local_jwks):
    key, url = local_jwks
    cfg = Settings(
        data_dir=tmp_path,
        oidc_issuer="https://id.test",
        oidc_audience="api",
        oidc_jwks_url=url,
    )

    def headers(tenant, **overrides):
        claims = {
            "iss": cfg.oidc_issuer,
            "aud": "api",
            "sub": "member",
            "tid": tenant,
            "exp": int(time.time()) + 60,
            **overrides,
        }
        return {
            "Authorization": "Bearer "
            + jwt.encode(claims, key, algorithm="RS256", headers={"kid": "local"}),
            "X-User-ID": "same",
        }

    async with running(cfg) as (app, client):
        agent = (
            (
                await client.post(
                    "/agent/", json={"name": "Test", "system_prompt": "Test"}, headers=headers("A")
                )
            )
            .raise_for_status()
            .json()["agent_id"]
        )
        session = (
            (await client.post("/sessions/", json={"agent_id": agent}, headers=headers("A")))
            .raise_for_status()
            .json()["session_id"]
        )
        assert (await client.get("/agent/")).status_code == 401
        assert (await client.get("/agent/", headers=headers("A", aud="other"))).status_code == 401
        assert (
            await client.get("/agent/", headers=headers("A", exp=int(time.time()) - 1))
        ).status_code == 401
        assert agent in (await client.get("/agent/", headers=headers("A"))).text
        assert agent not in (await client.get("/agent/", headers=headers("B"))).text
        choice = {"avatar_id": "fox"}
        (
            await client.post(f"/bot-avatars/{agent}", json=choice, headers=headers("A"))
        ).raise_for_status()
        assert (
            await client.post(f"/bot-avatars/{agent}", json=choice, headers=headers("B"))
        ).status_code == 404
        assert (
            agent not in (await client.get("/bot-avatars", headers=headers("B"))).json()["choices"]
        )
        home = (await client.post("/assistant", headers=headers("A"))).raise_for_status().json()
        source = (
            (
                await client.post(
                    "/run-inputs",
                    files={"file": ("meeting.md", b"Review on Friday")},
                    headers=headers("A"),
                )
            )
            .raise_for_status()
            .json()
        )
        req = {
            "session_id": home["session_id"],
            "request_id": "private-brief",
            "text": "review",
            "agent_id": home["agent_id"],
            "attachments": [source],
        }
        rid = (
            (await client.post("/assistant/messages", json=req, headers=headers("A")))
            .raise_for_status()
            .json()["id"]
        )
        for suffix in ["", "/events", "/draft"]:
            assert (
                await client.get("/runs/" + rid + suffix, headers=headers("B"))
            ).status_code == 404
        assert (
            await client.post(
                "/runs/" + rid + "/approve",
                json={"version": 1, "request_id": "foreign"},
                headers=headers("B"),
            )
        ).status_code == 404
        memory = f"/agents/{agent}/memory"
        note = {"kind": "user", "description": "format", "body": "Private to A."}
        (await client.put(memory + "/style", json=note, headers=headers("A"))).raise_for_status()
        assert (await client.get(memory, headers=headers("B"))).status_code == 404
        owner = owner_id(cfg.oidc_issuer, "A", "member")
        viewer = owner_id(cfg.oidc_issuer, "B", "member")
        # Exercise the memory router's shared-agent resolver without launching a sandbox.
        grants = tmp_path / "memory-grants.json"
        app.state.resource_access_service = ResourceAccessService(
            app.state.storage, FileSharingPolicy(grants)
        )
        grants.write_text(
            json.dumps(
                {
                    viewer: [
                        {
                            "kind": "agent",
                            "owner_id": owner,
                            "resource_id": agent,
                            "permission": "read",
                        }
                    ]
                }
            )
        )
        assert (await client.get(memory, headers=headers("B"))).raise_for_status().json()[
            "topics"
        ] == []
        (
            await client.put(
                memory + "/style", json={**note, "body": "Private to B."}, headers=headers("B")
            )
        ).raise_for_status()
        assert (await client.get(memory + "/style", headers=headers("A"))).json()["body"] == note[
            "body"
        ]
        grants.write_text("{}")
        assert (await client.get(memory + "/style", headers=headers("B"))).status_code == 404
        assert (
            await client.get(
                "/workspace/directories",
                params={"agent_id": agent, "session_id": session},
                headers=headers("B"),
            )
        ).status_code == 404
        assert (await client.post("/credential/", json={}, headers=headers("A"))).status_code == 403
        assert (await client.delete("/mcp/missing", headers=headers("A"))).status_code == 404
        assert (await client.delete("/skill/missing", headers=headers("A"))).status_code == 404
        assert (
            await client.post(
                "/hub/mcp/missing/cards/card/install",
                json={"values": {}},
                headers=headers("A"),
            )
        ).status_code == 404
        assert (
            await client.post(
                "/workspace/mcp/from-library",
                params={"agent_id": agent, "session_id": session},
                json={"mcp_ids": []},
                headers=headers("A"),
            )
        ).status_code == 201


async def test_sharing_grant_and_revoke(tmp_path):
    path = tmp_path / "grants.json"
    policy = FileSharingPolicy(path)
    for permission in ["read", "edit"]:
        path.write_text(
            json.dumps(
                {
                    "viewer": [
                        {
                            "kind": "agent",
                            "owner_id": "owner",
                            "resource_id": "resource",
                            "permission": permission,
                        }
                    ]
                }
            )
        )
        assert len(await policy.list_accessible("viewer", ResourceKind.AGENT, None)) == 1
        assert (await policy.can_edit("viewer", ResourceKind.AGENT, "owner", "resource", None)) == (
            permission == "edit"
        )
    path.write_text("{}")
    assert not await policy.list_accessible("viewer", ResourceKind.AGENT, None)


async def test_native_budget_finishes_reply_without_publishing(tmp_path):
    async with running(Settings(data_dir=tmp_path, token_budget=1)) as (_, client):
        ids = await create(client)
        msg = {"name": "user", "role": "user", "content": [{"type": "text", "text": "核对会议记录"}]}
        (await client.post("/chat/", json={**ids, "input": msg})).raise_for_status()
        for _ in range(120):
            history = await client.get(f"/sessions/{ids['session_id']}/messages", params=ids)
            if "按预算结束" in history.raise_for_status().text:
                break
            await asyncio.sleep(0.03)
        else:
            pytest.fail("Native reply budget did not close the turn")
        entries = (
            await client.get(
                "/workspace/directories",
                params={
                    **ids,
                    "path": "artifacts/" + ids["session_id"],
                    "exports_only": True,
                },
            )
        ).json()["entries"]
        assert entries == []


async def test_workspace_text_editing_stays_disabled(tmp_path):
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        ids = await create(client)
        params = {**ids, "path": "notes.txt"}
        assert (await client.get("/workspace/files/edit-access", params=params)).status_code == 404
        assert (await client.get("/workspace/files/text", params=params)).status_code == 404
        assert (await client.put("/workspace/files/text", params=params, json={})).status_code == 404
        assert "/workspace/files/edit-access" not in app.openapi()["paths"]
        assert "/workspace/files/text" not in app.openapi()["paths"]


async def test_deleted_session_revokes_issued_download(tmp_path):
    from super_agent.plugins import WorkspaceTools

    async with running(Settings(data_dir=tmp_path)) as (app, client):
        ids = await create(client)
        aid, sid = ids["agent_id"], ids["session_id"]
        owner = owner_id("local", "development", "operator")
        session = await app.state.storage.get_session(owner, aid, sid)
        ws = await app.state.workspaces.get_workspace(owner, aid, sid, session.config.workspace_id)
        report = json.loads(
            await WorkspaceTools(app.state.engine, owner, sid, ws).publish_report("retain")
        )
        params = {**ids, "path": report["path"]}
        token = (
            (await client.post("/workspace/files/download-token", params=params))
            .raise_for_status()
            .json()["token"]
        )
        (await client.delete(f"/sessions/{sid}", params={"agent_id": aid})).raise_for_status()
        assert (
            await client.get("/workspace/files", params={**params, "token": token})
        ).status_code == 404
        assert (tmp_path / "workspaces" / aid / report["path"]).read_bytes() == b"retain"


async def test_chat_composer_lists_session_resources(tmp_path):
    async with running(Settings(data_dir=tmp_path)) as (_, client):
        ids = await create(client)
        workdir = (await client.get("/workspace/status", params=ids)).raise_for_status().json()
        root = Path(workdir["workdir"])
        inputs = root / "input files"
        inputs.mkdir()
        (inputs / "notes.txt").write_text("example")
        outside = tmp_path / "other"
        outside.mkdir()
        (root / "external-link").symlink_to(outside, target_is_directory=True)
        url = "/workspace/composer/directory"
        listing = (await client.get(url, params=ids)).raise_for_status().json()
        assert {"name": "input files", "is_dir": True} in listing["entries"]
        assert all(
            entry["name"] not in {".harness", "external-link"} for entry in listing["entries"]
        )
        listing = (
            (await client.get(url, params={**ids, "path": inputs.name, "q": "note"}))
            .raise_for_status()
            .json()
        )
        assert listing["path"] == str(inputs.resolve())
        assert listing["entries"] == [{"name": "notes.txt", "is_dir": False}]
        assert (await client.get(url, params={**ids, "path": "external-link"})).status_code == 404
        assert (await client.get(url, params={**ids, "session_id": "missing"})).status_code == 404
        tools = (
            (await client.get("/workspace/composer/tools", params=ids)).raise_for_status().json()
        )
        assert {item["name"] for item in tools} == {
            "publish_report",
            "publish_file",
        }
