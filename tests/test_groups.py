"""P0 integration using the real SQL store, dispatcher and offline AgentScope model."""

import asyncio
from uuid import uuid4

import pytest
from test_service import running

from super_agent.settings import Settings

BASE = "/workbench/groups"


def key():
    return uuid4().hex


def path(group):
    return "/workbench/rooms/" + group["id"]


async def make(client, names=("编辑", "研究员", "审稿人"), mode="bot"):
    cred = (
        (await client.post("/credential/", json={"data": {"type": "harness_demo", "name": key()}}))
        .raise_for_status()
        .json()
    )
    members = []
    for name in names:
        agent = (
            (
                await client.post(
                    "/agent/",
                    json={
                        "name": name,
                        "chat_config": {
                            "invite_config": {"invitable": True, "invite_description": name}
                        },
                    },
                )
            )
            .raise_for_status()
            .json()
        )
        members.append(
            {
                "agent_id": agent["agent_id"],
                "model": {
                    "type": "harness_demo_model",
                    "model": "demo",
                    "credential_id": cred["credential_id"],
                    "parameters": {},
                },
            }
        )
    body = {"request_id": key(), "name": "审阅组", "members": members, "mode": mode}
    group = (await client.post(BASE, json=body)).raise_for_status().json()
    assert (await client.post(BASE, json=body)).json() == group
    assert (await client.post(BASE, json={**body, "name": "other"})).status_code == 409
    return group


async def send(client, g, text, assets=None):
    draft = {"text": text, "group_revision": g["revision"], "assets": assets or []}
    route = (await client.post(path(g) + "/preview", json=draft)).raise_for_status().json()
    body = {
        **draft,
        "request_id": key(),
        "route_digest": route["route_digest"],
        "mentions": route["mentions"],
    }
    url = path(g) + "/posts"
    a, b = await asyncio.gather(client.post(url, json=body), client.post(url, json=body))
    assert a.raise_for_status().json() == b.raise_for_status().json()
    assert (await client.post(url, json={**body, "text": "changed"})).status_code == 409
    return a.json()


async def wait(client, g, post, expected):
    for _ in range(120):
        r = (
            (await client.get(path(g) + "/posts", params={"post_id": post["post_id"]}))
            .raise_for_status()
            .json()
        )
        turns = r["items"][0]["turns"]
        if sorted(t["state"] for t in turns) == sorted(expected):
            return turns
        await asyncio.sleep(0.05)
    pytest.fail(str(turns))


async def test_group_admission_and_replies(tmp_path):
    async with running(Settings(group_mode="on", data_dir=tmp_path)) as (_, client):
        g = await make(client, mode="all")
        p = await send(client, g, "@研究员，@审稿人 @研究员 核查")
        assert len(p["operations"]) == 2
        found = await wait(client, g, p, ["completed"] * 2)
        assert {t["name"] for t in found} == {"研究员", "审稿人"}
        assert all("已收到" in t["text"] for t in found)
        other = await send(client, g, "@编辑 汇总")
        assert "3 条" in (await wait(client, g, other, ["completed"]))[0]["text"]
        assert not (await client.get("/workbench/conversations", params={"q": "核查"})).json()[
            "items"
        ]


async def test_group_approval(tmp_path):
    cfg = Settings(group_mode="on", data_dir=tmp_path)
    async with running(cfg) as (_, client):
        g = await make(client)
        p = await send(client, g, "请发布简报")
        t = (await wait(client, g, p, ["waiting"]))[0]
    async with running(cfg) as (_, client):
        assert len((await client.get("/workbench/group-actions")).json()) == 1
        body = {
            "request_id": key(),
            "version": t["version"],
            "decision": "allow",
            "action_id": t["action"]["id"],
        }
        url = "/workbench/turns/" + t["id"] + "/answer"
        assert (await client.post(url, json={**body, "action_id": "bad"})).status_code == 409
        (await client.post(url, json=body)).raise_for_status()
        (await client.post(url, json=body)).raise_for_status()
        saved = (await wait(client, g, p, ["completed"]))[0]
        assert (await client.get("/workbench/group-deliveries")).json()[0]["id"] == t["id"]
        opened = path(g) + "/deliveries/" + t["id"] + "/read"
        for _ in range(2):
            (await client.post(opened)).raise_for_status()
        assert (await client.get("/workbench/group-deliveries")).json() == []
        r = await client.get(path(g) + "/assets/" + saved["delivery"]["id"])
        assert "发布简报" in r.text
        assert (await client.get("/workbench/group-actions")).json() == []


def changes(g, **updates):
    return (
        {k: g[k] for k in ("revision", "name", "members", "default", "mode", "description")}
        | {"request_id": key()}
        | updates
    )


async def test_group_membership_and_stop(tmp_path):
    async with running(Settings(group_mode="on", data_dir=tmp_path)) as (_, client):
        g = await make(client)
        p = await send(client, g, "@everyone 请发布")
        waiting = await wait(client, g, p, ["waiting"] * 3)
        p2 = await send(client, g, "消息二")
        await wait(client, g, p2, ["queued"])
        who = g["members"][0]
        stop = {"request_id": key(), "member_id": who["id"], "group_revision": g["revision"]}
        url = path(g) + "/stop"
        first = (await client.post(url, json=stop)).raise_for_status().json()
        assert (await client.post(url, json=stop)).json() == first
        await wait(client, g, p, ["stopped", "waiting", "waiting"])
        await wait(client, g, p2, ["stopped"])
        stale = next(t for t in waiting if t["name"] == who["name"])
        answer = "/workbench/turns/" + stale["id"] + "/answer"
        assert (
            await client.post(
                answer,
                json={
                    "request_id": key(),
                    "version": stale["version"],
                    "action_id": stale["action"]["id"],
                    "decision": "allow",
                },
            )
        ).status_code == 409
        cfg = BASE + "/" + g["id"]
        assert (await client.patch(cfg, json=changes(g))).status_code == 409
        g = (await client.get(cfg)).json()
        p3 = await send(client, g, "消息三")
        await wait(client, g, p3, ["completed"])
        reduced = (
            (await client.patch(cfg, json=changes(g, members=g["members"][1:])))
            .raise_for_status()
            .json()
        )
        assert reduced["mode"] == "mentions"
        again = (
            (await client.patch(cfg, json=changes(reduced, members=g["members"])))
            .raise_for_status()
            .json()
        )
        assert again["members"][0]["id"] != who["id"]
        assert not (await send(client, again, "仅供参考"))["operations"]
        (
            await client.delete(cfg, params={"revision": again["revision"], "request_id": key()})
        ).raise_for_status()
        await wait(client, g, p, ["stopped", "revoked", "revoked"])
        assert (await client.get(cfg)).json()["archived"]


async def test_group_assets_and_visibility(tmp_path, monkeypatch):
    from super_agent.identity import Principal

    async with running(Settings(group_mode="on", data_dir=tmp_path)) as (_, client):
        a = await make(client)
        b = (
            (await client.post(BASE, json=changes(a, revision=0, name="B")))
            .raise_for_status()
            .json()
        )
        f = (
            (await client.post(path(a) + "/assets", files={"file": ("abc.md", b"marker")}))
            .raise_for_status()
            .json()
        )
        draft = {"text": "ref", "group_revision": 1, "assets": [f["id"]]}
        assert (await client.post(path(b) + "/preview", json=draft)).status_code == 409
        data = await send(client, a, "read", [f["id"]])
        await wait(client, a, data, ["completed"])
        assert (await client.get(path(a) + "/posts", params={"q": "abc.md"})).json()["items"]
        assert not (await client.get(path(b) + "/posts", params={"q": "abc.md"})).json()["items"]
        asset_url = path(a) + "/assets/" + f["id"]
        assert (await client.get(asset_url)).content == b"marker"
        assert (await client.get(path(b) + "/assets/" + f["id"])).status_code == 404

        async def other(_self, _request):
            return Principal("other", False)

        monkeypatch.setattr("super_agent.identity.Identity.authenticate", other)
        assert not (await client.get(BASE)).json()
        for url in (path(a) + "/posts", path(a) + "/events", asset_url):
            assert (await client.get(url)).status_code == 404


async def test_group_no_implicit_access(tmp_path):
    for options in (
        {},
        {"group_mode": "on", "group_owners": ["other"]},
        {"group_mode": "readonly"},
    ):
        async with running(Settings(data_dir=tmp_path, **options)) as (_, client):
            mode = (await client.get("/workbench/capabilities")).json()["groups"]
            if mode == "readonly":
                assert (await client.get(BASE)).json() == []
                assert (
                    await client.post(
                        "/workbench/rooms/test/preview", json={"group_revision": 1, "text": "hi"}
                    )
                ).status_code == 403
            else:
                assert mode == "off" and (await client.get(BASE)).status_code == 404


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("@研究员，@审稿人。@研究员", ["研究员", "审稿人"]),
        ("@everyone : hello", ["编辑", "研究员", "审稿人"]),
        ("😄 @审稿人 核对", ["审稿人"]),
        ("`@研究员`\n> @审稿人\n“@研究员” a@example.com @/path.md", []),
        ("正文 @other", []),
        ("@不存在 请核实", None),
    ],
)
def test_group_mentions(text, expected):
    from fastapi import HTTPException

    from super_agent.groups.routing import Draft, resolve

    members = [
        {"id": key(), "agent_id": key(), "name": name, "paused": False}
        for name in ("编辑", "研究员", "审稿人")
    ]
    row = {
        "id": key(),
        "revision": 1,
        "config": {"archived": False, "members": members, "mode": "mentions"},
    }
    body = Draft(text=text, group_revision=1)
    if expected is None:
        with pytest.raises(HTTPException, match="unknown_mention"):
            resolve(body, row)
    else:
        got, route = resolve(body, row)
        assert [m["name"] for m in got] == expected
        if text.startswith("😄"):
            assert route["mentions"][0]["start"] == 3


async def test_group_recovery_and_fencing(tmp_path):
    from sqlalchemy import update

    from super_agent.groups.dispatch import Dispatcher
    from super_agent.groups.store import turns

    cfg = Settings(data_dir=tmp_path, group_mode="on")
    async with running(cfg) as (app, client):
        g = await make(client)
        p = await send(client, g, "@everyone 提问")
        rows = await wait(client, g, p, ["waiting"] * 3)
        core = app.state.core_runs
        # A lost dispatcher claim is safe to retry. An unacknowledged provider call is not.
        async with core.store.engine.begin() as conn:
            for t, state in zip(rows, ("dispatching", "running", "waiting"), strict=True):
                await conn.execute(
                    update(turns).filter_by(id=t["id"]).values(state=state, lease=key(), expires=1)
                )
        worker = Dispatcher(core)
        await worker.scan()
        await worker.close()
        rows = await wait(client, g, p, ["waiting", "reconciling", "failed"])
        lost = next(t for t in rows if t["state"] == "reconciling")
        url = "/workbench/turns/" + lost["id"] + "/resolve"
        body = {"request_id": key(), "decision": "stopped", "version": lost["version"]}
        assert (await client.post(url, json=body)).status_code == 409
        (await client.post(url, json={**body, "note": "已核对未发布"})).raise_for_status()
        await wait(client, g, p, ["waiting", "stopped", "failed"])


async def test_group_two_instances(tmp_path):
    cfg = Settings(data_dir=tmp_path, group_mode="on")
    async with running(cfg) as (_, a), running(cfg) as (_, b):
        g = await make(a)
        p = await send(a, g, "@everyone 发布")
        first, *_ = await wait(b, g, p, ["waiting"] * 3)
        url = "/workbench/turns/" + first["id"] + "/answer"
        body = {
            "version": first["version"],
            "decision": "allow",
            "action_id": first["action"]["id"],
        }
        results = await asyncio.gather(
            *(client.post(url, json={"request_id": key(), **body}) for client in (a, b))
        )
        assert sorted(r.status_code for r in results) == [200, 409]
        await wait(a, g, p, ["completed", "waiting", "waiting"])


async def test_atomic_send_and_publish(tmp_path, monkeypatch):
    """F01/F05. Crash after the insert, before the event and receipt commit."""
    from fastapi import HTTPException
    from sqlalchemy import func, select

    from super_agent.groups import service
    from super_agent.groups.store import assets

    async with running(Settings(group_mode="on", data_dir=tmp_path)) as (app, c):
        g = await make(c)
        draft = {"group_revision": 1, "text": "发布"}
        preview = (await c.post(path(g) + "/preview", json=draft)).json()
        payload = {**draft, "request_id": key(), "route_digest": preview["route_digest"]}
        url = path(g) + "/posts"

        def fail_after(original):
            async def wrapped(*args, **kwargs):
                await original(*args, **kwargs)
                raise HTTPException(503, "simulated_crash")

            return wrapped

        with monkeypatch.context() as m:
            m.setattr(service, "enqueue", fail_after(service.enqueue))
            assert (await c.post(url, json=payload)).status_code == 503
        snap = (await c.get(url)).json()
        assert not snap["items"] and snap["group"]["water"] == g["water"]
        p = (await c.post(url, json=payload)).raise_for_status().json()
        assert p["seq"] == 1
        (t,) = await wait(c, g, p, ["waiting"])
        url = "/workbench/turns/" + t["id"] + "/answer"
        body = {
            "request_id": key(),
            "version": t["version"],
            "decision": "allow",
            "action_id": t["action"]["id"],
        }
        with monkeypatch.context() as m:
            m.setattr(service, "attach", fail_after(service.attach))
            assert (await c.post(url, json=body)).status_code == 503
        await wait(c, g, p, ["waiting"])
        for expected in [0, 1, 1]:
            if expected:
                (await c.post(url, json=body)).raise_for_status()
            async with app.state.core_runs.store.engine.connect() as conn:
                assert await conn.scalar(select(func.count()).select_from(assets)) == expected


async def test_stale_preview_and_readonly_rollback(tmp_path):
    """A02/A05. A changed roster invalidates an old preview, downgrade preserves stop."""
    cfg = Settings(group_mode="on", data_dir=tmp_path)
    async with running(cfg) as (_, c):
        g = await make(c)
        draft = {"group_revision": 1, "text": "@编辑 hello"}
        route = (await c.post(path(g) + "/preview", json=draft)).raise_for_status().json()
        body = {**draft, "request_id": key(), "route_digest": route["route_digest"]}
        p = await send(c, g, "@everyone 发布")
        await wait(c, g, p, ["waiting"] * 3)
        members = g["members"]
        members[0]["paused"] = True
        g = (await c.patch(BASE + "/" + g["id"], json=changes(g))).raise_for_status().json()
        assert (await c.post(path(g) + "/posts", json=body)).status_code == 409
        draft["group_revision"] = g["revision"]
        assert (await c.post(path(g) + "/preview", json=draft)).json()["detail"] == "member_paused"
        await wait(c, g, p, ["revoked", "waiting", "waiting"])
    async with running(Settings(group_mode="readonly", data_dir=tmp_path)) as (_, c):
        assert (await c.post(path(g) + "/posts", json=body)).status_code == 403
        assert len((await c.get("/workbench/group-actions")).json()) == 2
        stop = {"request_id": key(), "group_revision": g["revision"]}
        (await c.post(path(g) + "/stop", json=stop)).raise_for_status()
        await wait(c, g, p, ["revoked", "stopped", "stopped"])
        mark = path(g) + "/read"
        water = (await c.post(mark, json={"through": 1000})).json()["through"]
        assert (await c.post(mark, json={"through": 1})).json()["through"] == water
    async with running(cfg) as (_, c):
        g = (await c.get(BASE + "/" + g["id"])).json()
        await wait(c, g, await send(c, g, "@研究员 继续"), ["completed"])


async def test_group_actual_model_boundary(tmp_path, monkeypatch):
    """A04. Capture only the isolated model boundary, using the same bot in two rooms."""
    from super_agent.groups import dispatch

    original = dispatch.inputs
    captured = []

    async def record(*args):
        messages, tools, meta = await original(*args)
        captured.append((str(messages), {f["function"]["name"] for f in tools}))
        return messages, tools, meta

    monkeypatch.setattr(dispatch, "inputs", record)
    async with running(Settings(group_mode="on", data_dir=tmp_path)) as (_, c):
        a = await make(c)
        b = (await c.post(BASE, json=changes(a, revision=0, name="B"))).raise_for_status().json()
        assert a["members"][0]["id"] != b["members"][0]["id"]
        await wait(c, a, await send(c, a, "marker-room-a"), ["completed"])
        await wait(c, b, await send(c, b, "marker-room-b"), ["completed"])
        assert "marker-room-a" in captured[0][0] and "marker-room-a" not in captured[1][0]
        assert "marker-room-b" in captured[1][0]
        assert all(t == {"ask_group_user", "publish_group_note"} for _, t in captured)
        assert not (
            await c.get("/sessions/", params={"agent_id": a["members"][0]["agent_id"]})
        ).json()["sessions"]


async def test_group_late_callback_and_queue(tmp_path, monkeypatch):
    """F02/F08. Drop the wakeup and park a callback until a stop has committed."""
    from super_agent.groups.dispatch import Dispatcher
    from super_agent.groups.routing import Send
    from super_agent.groups.service import admit
    from super_agent.groups.store import one, turns

    parked = asyncio.Event()
    release = asyncio.Event()
    original = Dispatcher.finish
    caught = []

    async def hold(worker, t, result, tools):
        if not caught:
            caught.append(t)
            parked.set()
            await release.wait()
        return await original(worker, t, result, tools)

    monkeypatch.setattr(Dispatcher, "finish", hold)
    async with running(Settings(group_mode="on", data_dir=tmp_path)) as (app, c):
        g = await make(c)
        draft = {"group_revision": 1, "text": "first"}
        preview = (await c.post(path(g) + "/preview", json=draft)).raise_for_status().json()
        from super_agent.identity import owner_id

        core = app.state.core_runs
        body = Send(**draft, request_id=key(), route_digest=preview["route_digest"])
        owner = owner_id("local", "development", "operator")
        post = await admit(core, owner, g["id"], body, preview=False)
        await asyncio.wait_for(parked.wait(), 5)
        assert (await c.post(path(g) + "/posts", json=body.model_dump())).json() == post
        stop = {"request_id": key(), "group_revision": 1}
        (await c.post(path(g) + "/stop", json=stop)).raise_for_status()
        release.set()
        assert await Dispatcher(core).change(caught[0], "completed", text="late") is None
        # Interrupt another stale callback exactly after it obtains the room
        # lock. The transaction must finish before the next admission.
        from super_agent.groups import dispatch

        lock_held = asyncio.Event()
        resume = asyncio.Event()
        checked = asyncio.Event()
        lookup = dispatch.room

        async def hold_lock(*args, **kwargs):
            result = await lookup(*args, **kwargs)
            if kwargs.get("lock"):
                lock_held.set()
                await resume.wait()
                checked.set()
            return result

        with monkeypatch.context() as mp:
            mp.setattr(dispatch, "room", hold_lock)
            late = asyncio.create_task(Dispatcher(core).change(caught[0], "completed", text="late"))
            await asyncio.wait_for(lock_held.wait(), 5)
            late.cancel()
            resume.set()
            with pytest.raises(asyncio.CancelledError):
                await late
            assert checked.is_set()
        async with core.store.engine.connect() as conn:
            closed = await one(conn, turns, id=caught[0]["id"])
            assert closed["state"] == "stopped" and not closed["text"]
        g = (await c.get(BASE + "/" + g["id"])).json()
        await wait(c, g, await send(c, g, "next"), ["completed"])


async def test_group_independent_actions_and_retry(tmp_path):
    """A03/F06. Distinct actions for parallel recipients and a queued follow-up."""
    async with running(Settings(group_mode="on", data_dir=tmp_path)) as (_, c):
        g = await make(c)
        first = await send(c, g, "@研究员 @审稿人 发布")
        a, b = await wait(c, g, first, ["waiting"] * 2)
        second = await send(c, g, "@" + a["name"] + " 发布")
        await wait(c, g, second, ["queued"])

        async def answer(turn, decision):
            payload = {
                "request_id": key(),
                "decision": decision,
                "action_id": turn["action"]["id"],
                "version": turn["version"],
            }
            url = "/workbench/turns/" + turn["id"] + "/answer"
            (await c.post(url, json=payload)).raise_for_status()

        await answer(b, "allow")
        await wait(c, g, first, ["waiting", "completed"])
        await answer(a, "deny")
        (follow,) = await wait(c, g, second, ["waiting"])
        assert follow["action"]["id"] != a["action"]["id"]
        await answer(follow, "allow")
        await wait(c, g, second, ["completed"])
        result = await wait(c, g, first, ["failed", "completed"])
        failed = next(t for t in result if t["state"] == "failed")
        url = "/workbench/turns/" + failed["id"] + "/retry"
        body = {"request_id": key(), "version": failed["version"]}
        (await c.post(url, json=body)).raise_for_status()
        retried = await wait(c, g, first, ["failed", "completed", "waiting"])
        assert sum(t["attempt"] == 2 for t in retried) == 1
        assert (await c.post(url, json={**body, "request_id": key()})).status_code == 409


async def test_image_only_post_and_revoked_invites(tmp_path):
    import base64

    async with running(Settings(group_mode="on", data_dir=tmp_path)) as (_, c):
        g = await make(c)
        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUB"
            "AScY42YAAAAASUVORK5CYII="
        )
        img = (
            (await c.post(path(g) + "/assets", files={"file": ("sample.png", png)}))
            .raise_for_status()
            .json()
        )
        p = await send(c, g, "", [img["id"]])
        await wait(c, g, p, ["completed"])
        draft = {"group_revision": 1, "text": "@everyone 讨论"}
        for m in g["members"][:2]:
            (
                await c.patch(
                    "/agent/" + m["agent_id"],
                    json={"chat_config": {"invite_config": {"invitable": False}}},
                )
            ).raise_for_status()
        conflict = await c.post(path(g) + "/preview", json=draft)
        assert conflict.status_code == 409
        issues = conflict.json()["detail"]["members"]
        assert [i["name"] for i in issues] == ["编辑", "研究员"]
        assert len((await c.get(path(g) + "/posts")).json()["items"]) == 1


async def test_version_gate_and_upgrade(tmp_path):
    from sqlalchemy import update

    from super_agent.groups.store import schema
    from super_agent.migrate import migrate

    cfg = Settings(data_dir=tmp_path, group_mode="on")
    async with running(cfg) as (app, c):
        g = await make(c)
        p = await send(c, g, "before upgrade")
        await wait(c, g, p, ["completed"])
        async with app.state.core_runs.store.engine.begin() as conn:
            await conn.execute(update(schema).values(version=2))
    await migrate(cfg)
    await migrate(cfg)
    async with running(cfg) as (app, c):
        await wait(c, g, p, ["completed"])
        assert (await c.get("/readyz")).status_code == 200
        async with app.state.core_runs.store.engine.begin() as conn:
            await conn.execute(update(schema).values(version=999))
        assert (await c.get("/readyz")).status_code == 503
    with pytest.raises(RuntimeError, match="Unsupported group schema"):
        async with running(cfg):
            pytest.fail("unknown schemas must not execute")


async def test_group_heartbeat_cannot_resurrect_or_overrun(tmp_path, monkeypatch):
    from super_agent.groups.dispatch import Dispatcher
    from super_agent.groups.store import one, turns

    parked, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def hold(worker, t, result, tools):
        calls.append(t)
        parked.set()
        await release.wait()

    monkeypatch.setattr(Dispatcher, "finish", hold)
    async with running(Settings(group_mode="on", data_dir=tmp_path, team_call_timeout=40)) as (
        app,
        c,
    ):
        g = await make(c)
        await send(c, g, "long")
        await asyncio.wait_for(parked.wait(), 5)
        t = calls[0]
        core = app.state.core_runs
        worker = Dispatcher(core)
        worker.active[t["lease"]] = asyncio.current_task()

        async def expiry():
            async with core.store.engine.connect() as conn:
                return (await one(conn, turns, id=t["id"]))["expires"]

        await worker.renew(t["expires"] - 15)
        assert await expiry() == pytest.approx(t["expires"] + 15, abs=0.01, rel=0)
        await worker.renew(t["expires"])
        assert await expiry() == t["detail"]["deadline"]
        await worker.renew(t["detail"]["deadline"] + 1)
        assert await expiry() == t["detail"]["deadline"]
        (
            await c.post(path(g) + "/stop", json={"group_revision": 1, "request_id": key()})
        ).raise_for_status()
        await worker.renew(t["expires"])
        assert await expiry() is None
        release.set()


async def test_expired_upload_and_changed_attachment_replay(tmp_path):
    from sqlalchemy import update

    from super_agent.groups.store import assets

    async with running(Settings(group_mode="on", data_dir=tmp_path)) as (app, c):
        g = await make(c, mode="mentions")
        url = path(g) + "/assets"
        ids = []
        for text in [b"v1", b"v2"]:
            f = (await c.post(url, files={"file": ("a.md", text)})).raise_for_status().json()
            ids.append(f["id"])
        draft = {"group_revision": 1, "assets": ids[:1]}
        route = (await c.post(path(g) + "/preview", json=draft)).json()
        payload = {**draft, "route_digest": route["route_digest"], "request_id": key()}
        (await c.post(path(g) + "/posts", json=payload)).raise_for_status()
        payload["assets"] = ids[1:]
        assert (await c.post(path(g) + "/posts", json=payload)).status_code == 409
        async with app.state.core_runs.store.engine.begin() as conn:
            await conn.execute(update(assets).filter_by(id=ids[1]).values(expires=1))
        assert (await c.get(url + "/" + ids[1])).status_code == 404
        assert (
            await c.post(path(g) + "/preview", json={**draft, "assets": ids[1:]})
        ).status_code == 409
        assert (await c.get(url + "/" + ids[0])).content == b"v1"
