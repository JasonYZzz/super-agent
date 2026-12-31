"""A10–A13, F10: use the real API, queue, SQL store and offline provider."""

import asyncio
import hashlib
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import jwt
import pytest
from sqlalchemy import update
from test_collaboration import edit, post
from test_groups import key, make, path, send, wait
from test_service import local_jwks, running  # noqa: F401

from super_agent.groups.automations import Plan, due, occurrences
from super_agent.groups.store import links
from super_agent.settings import Settings

BASE = "/workbench"


async def state(c, l, action="activate"):
    req = {"request_id": key(), "version": l["version"], "action": action}
    return (await c.patch(BASE + "/links/" + l["id"], json=req)).raise_for_status().json()


async def history(c, lid):
    return (await c.get(BASE + "/links/" + lid + "/history")).raise_for_status().json()["events"]


async def eventually(c, lid, wanted):
    for _ in range(120):
        rows = await history(c, lid)
        for e in rows:
            if e["state"] == wanted:
                return e
        await asyncio.sleep(0.075)
    pytest.fail(str(rows))


def test_calendar_handles_dst_gap_and_fold():
    tz = ZoneInfo("America/New_York")
    data = Plan(
        request_id=key(),
        revision=1,
        title="周会",
        text="日程",
        member_id="test",
        zone=str(tz),
        hour=2,
        minute=30,
    ).model_dump()
    stamps = occurrences(data, datetime(2026, 3, 7, tzinfo=tz).timestamp())
    assert [datetime.fromtimestamp(t, tz).day for t in stamps] == [7, 9, 10]
    data.update(hour=1)
    start = datetime(2026, 11, 1, tzinfo=tz).timestamp()
    stamps = occurrences(data, start)
    assert stamps[1] - stamps[0] == 25 * 3600
    data.update(frequency="cron", rule="30 1 * * 1-5")
    cron = occurrences(data, start)
    data.update(frequency="rrule", rule="FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=1;BYMINUTE=30")
    assert occurrences(data, start) == cron


async def test_plans_restart_member_and_event_dedup(tmp_path):
    cfg = Settings(data_dir=tmp_path, group_mode="on", group_automations=True)
    async with running(cfg) as (_, c):
        g = await make(c, mode="all")
        spec = {
            "revision": 1,
            "member_id": g["members"][1]["id"],
            "title": "周会",
            "zone": "Asia/Shanghai",
            "text": "@everyone 早报",
        }
        assert len((await post(c, BASE + "/plans/preview", **spec))["next"]) == 3
        draft = await post(c, path(g) + "/plans", **spec)
        url = BASE + "/plans/" + draft["id"] + "/fire"
        assert (await c.post(url, json={"version": 1, "request_id": key()})).status_code == 409
        l = await state(c, draft)
        a, b = await asyncio.gather(
            *(post(c, url, version=2, event_id="issue#1") for _ in range(2))
        )
        assert a["id"] == b["id"] and a["post"] == b["post"]
        (t,) = await wait(c, g, {"post_id": a["post"]}, ["completed"])
        assert t["origin"] == "schedule" and t["member_id"] == spec["member_id"]
    async with running(cfg) as (app, c):
        core = app.state.core_runs
        now = time.time()
        async with core.store.engine.begin() as conn:
            await conn.execute(update(links).filter_by(id=l["id"]).values(due=now - 5 * 86400))
        await due(core, now)
        assert len(await history(c, l["id"])) == 1
        core.cfg.scheduler = True
        await asyncio.gather(due(core, now), due(core, now))
        assert len(await history(c, l["id"])) == 2
        core.cfg.scheduler = False
        smaller = await edit(c, g, members=g["members"][:1] + g["members"][2:])
        await edit(c, smaller, members=g["members"])
        resp = await c.post(url, json={"version": 2, "request_id": key()})
        assert resp.status_code == 409 and "member_unavailable" in resp.text
        await state(c, l, "pause")
        assert (await c.post(url, json={"version": 2, "request_id": key()})).status_code == 409


@pytest.mark.parametrize("decision", ["accept", "dismiss"])
async def test_watch_readonly_and_suggestion(tmp_path, decision):
    async with running(Settings(group_mode="on", group_automations=True, data_dir=tmp_path)) as (
        _,
        c,
    ):
        g = await make(c, mode="mentions")
        p = await send(c, g, "讨论")
        await post(c, BASE + "/posts/" + p["post_id"] + "/assign", revision=1, goal="检查")
        l = await state(
            c,
            await post(
                c,
                path(g) + "/plans",
                kind="watch",
                member_id=g["members"][0]["id"],
                revision=1,
                title="检查",
                text="请核实",
                zone="UTC",
                source_post=p["post_id"],
            ),
        )
        url = BASE + "/plans/" + l["id"] + "/fire"
        a = await post(c, url, version=2)
        assert a["state"] == "proposed"
        assert not (await c.get(BASE + "/items")).json()[0]["comments"]
        decide = BASE + "/suggestions/" + a["id"] + "/" + decision
        results = await asyncio.gather(c.post(decide), c.post(decide))
        assert sorted(r.status_code for r in results) == [200, 409]
        assert len((await c.get(BASE + "/items")).json()) == (2 if decision == "accept" else 1)
        assert (await post(c, url, version=2))["state"] == "silent"
        assert not (await c.get(path(g) + "/posts")).json()["items"][0]["turns"]


async def test_verified_invitation_and_explicit_files(tmp_path, local_jwks, monkeypatch):  # noqa: F811
    private, url = local_jwks
    cfg = Settings(
        group_mode="on",
        group_sharing=True,
        multi_bot_mode="on",
        multi_bot_knowledge=True,
        data_dir=tmp_path,
        oidc_issuer="https://id.test",
        oidc_jwks_url=url,
        oidc_audience="api",
    )

    def as_user(c, subject, tenant="a"):
        claims = {
            "iss": cfg.oidc_issuer,
            "sub": subject,
            "aud": "api",
            "tid": tenant,
            "exp": int(time.time()) + 600,
            "scope": "harness.admin",
        }
        c.headers["authorization"] = "Bearer " + jwt.encode(
            claims, private, algorithm="RS256", headers={"kid": "local"}
        )

    async with running(cfg) as (_, c):
        as_user(c, "guest")
        guest = (await c.get(BASE + "/invitations")).raise_for_status().json()["identity"]
        as_user(c, "owner")
        g = await make(c, mode="mentions")
        old = await send(c, g, "private-marker")
        inv = await post(
            c,
            path(g) + "/invitations",
            guest=guest,
            revision=1,
            member_id=g["members"][0]["id"],
            ask=True,
            download=True,
            approval=True,
        )
        url = BASE + "/invitations/" + inv["id"]
        as_user(c, "guest", "b")
        assert (await c.get(url + "/messages")).status_code == 404
        as_user(c, "guest")
        assert (await c.get(path(g) + "/posts")).status_code == 404
        args = {"version": 1, "decision": "accept", "request_id": key()}
        req = await post(c, url + "/decision", **args)
        assert await post(c, url + "/decision", **args) == req
        assert (await c.get(url + "/messages")).status_code == 403
        as_user(c, "owner")
        l = await state(c, req, "approve")
        share = BASE + "/links/" + l["id"] + "/copy"
        assert (
            await c.post(share, json={"version": 3, "request_id": key(), "post_id": old["post_id"]})
        ).status_code == 403
        f = (await c.post(path(g) + "/assets", files={"file": ("ok.md", b"authorized")})).json()
        p = await send(c, g, "selected", [f["id"]])
        decisions = path(g) + "/decisions"
        for text, source, scope in [
            ("private", p, "internal"),
            ("old", old, "guests"),
            ("authorized", p, "guests"),
        ]:
            item = await post(
                c,
                decisions,
                revision=1,
                topic=text,
                text=text,
                post=source["post_id"],
                visibility=scope,
            )
            await post(c, decisions + "/" + item["id"], version=1, action="approve")
        as_user(c, "guest", "b")
        assert (await c.get(url + "/decisions")).status_code == 404
        as_user(c, "guest")
        assert [d["text"] for d in (await c.get(url + "/decisions")).raise_for_status().json()] == [
            "authorized"
        ]
        as_user(c, "owner")
        copy = await post(c, share, version=3, post_id=p["post_id"], files=[f["id"]])
        dl = url + "/files/" + copy["id"] + "/" + f["id"]
        as_user(c, "guest")
        await post(c, url + "/ask", version=3, text="核对")
        for _ in range(100):
            view = (await c.get(url + "/messages")).raise_for_status()
            if "已收到" in view.text:
                break
            await asyncio.sleep(0.06)
        assert "private-marker" not in view.text and "群记录 0 条" in view.text
        assert (await c.get(dl)).content == b"authorized"
        assert not (await c.get(BASE + "/group-search", params={"q": "private-marker"})).json()[
            "items"
        ]
        from super_agent.groups.dispatch import Dispatcher

        blocked, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        original = Dispatcher.finish

        async def hold(worker, t, result, tools):
            blocked.set()
            await release.wait()
            await original(worker, t, result, tools)
            finished.set()

        monkeypatch.setattr(Dispatcher, "finish", hold)
        await post(c, url + "/ask", version=3, text="late-answer")
        await asyncio.wait_for(blocked.wait(), 5)
        as_user(c, "owner")
        await state(c, l, "revoke")
        release.set()
        await asyncio.wait_for(finished.wait(), 5)
        assert any(e["turn_state"] == "revoked" for e in await history(c, l["id"]))
    async with running(cfg) as (_, c):
        as_user(c, "guest")
        assert (await c.get(url + "/decisions")).status_code == 403
        assert (await c.get(dl)).status_code == 403
        assert (await c.get(url + "/messages")).status_code == 403
        assert (await c.post(url + "/decision", json=args)).status_code == 403


@pytest.mark.parametrize(
    ("provider", "resource", "trigger"),
    [
        ("slack", "C123", "mention"),
        ("github", "test/one", "mention"),
        ("linear", "P", "label"),
        ("webhook", "orders", "event"),
    ],
)
async def test_channel_outbox_and_recovery(tmp_path, provider, resource, trigger):
    cfg = Settings(group_mode="on", group_connectors=[provider], data_dir=tmp_path)
    async with running(cfg) as (_, c):
        g = await make(c)
        l = await state(
            c,
            await post(
                c,
                path(g) + "/channels",
                revision=1,
                member_id=g["members"][0]["id"],
                provider=provider,
                resource=resource,
                organization="org",
                actors=["human"],
                handle="bot",
                capabilities=["reply"],
            ),
        )
        lid = l["id"]
        url = BASE + "/channels/" + lid
        body = {
            "provider": provider,
            "resource": resource,
            "organization": "org",
            "thread": "44",
            "actor": "human",
            "text": "问题",
            "request_id": "evt",
            "trigger": trigger,
            "occurred": time.time(),
        }
        assert (await c.post(url + "/events", json={**body, "actor": "another"})).status_code == 403
        assert (await c.post(url + "/events", json={**body, "bot": True})).status_code == 403
        a, b = await asyncio.gather(
            post(c, url + "/events", **body), post(c, url + "/events", **body)
        )
        assert a["id"] == b["id"]
        e = await eventually(c, lid, "approval")
        assert (await post(c, url + "/claim")) == {}
        update_url = url + "/events/" + e["id"]
        await post(c, update_url, action="approve")
        job = await post(c, url + "/claim")
        assert job["thread"] == "44"
        await post(c, update_url, action="failed", lease=job["lease"])
    async with running(cfg) as (_, c):
        await post(c, update_url, action="retry")
        job = await post(c, url + "/claim")
        await post(c, update_url, action="unknown", lease=job["lease"])
        assert (
            await c.post(update_url, json={"request_id": key(), "action": "retry"})
        ).status_code == 409
        await post(c, update_url, action="confirm_sent", receipt="ref")
        assert len((await c.get(path(g) + "/posts")).json()["items"]) == 1
        await state(c, l, "revoke")
        assert (await c.post(url + "/events", json=body)).status_code == 403


async def test_remote_pair_exact_preview_and_late_answer(tmp_path):
    cfg = Settings(group_mode="on", group_remote=True, data_dir=tmp_path)
    async with running(cfg) as (_, c):
        g = await make(c, mode="mentions")
        p = await send(c, g, "私人内容不传送")
        peer = {"device": key(), "bot": key(), "home": key(), "protocol": 1}
        secret = key()
        pair = await post(
            c,
            path(g) + "/devices",
            revision=1,
            member_id=g["members"][0]["id"],
            name="远程",
            **peer,
            proof=hashlib.sha256(secret.encode()).hexdigest(),
        )
        url = BASE + "/devices/" + pair["id"]
        c.headers["X-Pair-Key"] = secret
        assert (await c.post(url + "/poll", json={**peer, "home": "different"})).status_code == 403
        assert not (await c.post(url + "/poll", json=peer)).raise_for_status().json()["questions"]
        data = {
            "devices": [pair["id"]],
            "post_id": p["post_id"],
            "revision": 1,
            "text": "请核实",
            "request_id": key(),
        }
        target = path(g) + "/remote/"
        assert (
            await c.post(target + "preview", json={**data, "text": "查看 /Users/private"})
        ).status_code == 422
        preview = await post(c, target + "preview", **data)
        data["preview"] = preview["preview"]
        assert (await c.post(target + "send", json={**data, "text": "变化"})).status_code == 409
        r = await post(c, target + "send", **data)
        assert await post(c, target + "send", **data) == r
    async with running(cfg) as (_, c):
        c.headers["X-Pair-Key"] = secret
        (q,) = (await c.post(url + "/poll", json=peer)).json()["questions"]
        assert q["text"] == preview["text"] and "私人" not in str(q)
        answer = {**peer, "receipt": q["receipt"], "decision": "answer", "text": "@编辑 不启动"}
        for _ in range(2):
            (await c.post(url + "/answer/" + q["id"], json=answer)).raise_for_status()
        message = (await c.get(path(g) + "/posts")).json()["items"][0]
        assert len(message["remote"]) == 1 and not message["turns"]
        await post(c, target + "send", **{**data, "request_id": key()})
        (q,) = (await c.post(url + "/poll", json=peer)).json()["questions"]
        await post(c, path(g) + "/stop", group_revision=1)
        assert (
            await c.post(url + "/answer/" + q["id"], json={**answer, "receipt": q["receipt"]})
        ).status_code == 409
        assert (await history(c, pair["id"]))[0]["state"] == "cancel_unconfirmed"


async def test_two_independent_peer_services_offline_resume(tmp_path):
    from super_agent.peer_worker import identify, tick

    cfg = Settings(data_dir=tmp_path / "host", group_mode="on", group_remote=True)
    remote = Settings(data_dir=tmp_path / "peer", group_mode="on", group_remote=True)
    async with running(cfg) as (_, c), running(remote) as (_, d):
        g = await make(c, mode="mentions")
        dest = await make(d, mode="mentions")
        m = dest["members"][0]
        home = await post(d, BASE + "/bots/" + m["agent_id"] + "/home", model=m["model"])
        inbox = await state(
            d,
            await post(
                d, path(dest) + "/peer-inbox", revision=1, member_id=m["id"], device="secondary"
            ),
        )
        peer = await identify(d, inbox["id"])
        secret = key()
        pair = await post(
            c,
            path(g) + "/devices",
            revision=1,
            member_id=g["members"][1]["id"],
            name="对侧",
            **peer,
            proof=hashlib.sha256(secret.encode()).hexdigest(),
        )
        c.headers["X-Pair-Key"] = secret
        await tick(d, c, inbox["id"], pair["id"])
        p = await send(c, g, "仅留在主机")
        data = {
            "devices": [pair["id"]],
            "post_id": p["post_id"],
            "revision": 1,
            "text": "请总结",
            "request_id": key(),
        }
        target = path(g) + "/remote/"
        preview = await post(c, target + "preview", **data)
        await post(c, target + "send", **data, preview=preview["preview"])
        await tick(d, c, inbox["id"], pair["id"])
        copies = (await d.get(path(dest) + "/posts")).json()["items"]
        assert len(copies) == 1 and copies[0]["text"] == "请总结"
        await wait(d, dest, {"post_id": copies[0]["id"]}, ["completed"])
    async with running(cfg) as (_, c), running(remote) as (_, d):
        c.headers["X-Pair-Key"] = secret
        await tick(d, c, inbox["id"], pair["id"])
        await tick(d, c, inbox["id"], pair["id"])
        (e,) = await history(c, pair["id"])
        assert e["state"] == "answered" and "请总结" in e["data"]["answer"]
        assert len((await d.get(path(dest) + "/posts")).json()["items"]) == 1
        (
            await d.delete("/sessions/" + home["session_id"], params={"agent_id": peer["bot"]})
        ).raise_for_status()
        await post(d, BASE + "/bots/" + m["agent_id"] + "/home", model=m["model"])
        with pytest.raises(RuntimeError):
            await tick(d, c, inbox["id"], pair["id"])


async def test_google_is_readonly_and_bridge_is_bound(tmp_path):
    import httpx

    from super_agent.channel_bridge import Bridge, deliver

    cfg = Settings(group_mode="on", group_connectors=["google"], data_dir=tmp_path)
    async with running(cfg) as (_, c):
        g = await make(c)
        l = await state(
            c,
            await post(
                c,
                path(g) + "/channels",
                revision=1,
                member_id=g["members"][0]["id"],
                provider="google",
                resource="file1",
                organization="test@example.org",
                actors=["human"],
                handle="bot",
                capabilities=["read"],
            ),
        )
        lid = l["id"]
        url = BASE + "/channels/" + lid
        for action in ["draft", "send", "search"]:
            assert (
                await c.post(
                    url + "/tools",
                    json={"resource": "file1", "action": action, "request_id": key()},
                )
            ).status_code == 403
        tool = await post(c, url + "/tools", resource="file1", action="read")
        await post(c, url + "/events/" + tool["id"], action="approve")
        scope = Bridge(
            api="http://localhost",
            link=lid,
            provider="google",
            organization="test@example.org",
            resource="file1",
            handle="bot",
            bot_id="app",
            token="test",
        )

        def transport(req):
            assert req.method == "GET"
            if req.url.path.endswith("/about"):
                return httpx.Response(200, json={"user": {"emailAddress": "test@example.org"}})
            assert req.url.path.endswith("/files/file1")
            return httpx.Response(200, text="document")

        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as remote:
            assert await deliver(scope, c, remote)
            assert not await deliver(scope, c, remote)
        (e,) = await history(c, lid)
        assert e["state"] == "sent" and "document" in e["data"]["result"]


def test_signed_ingress_and_origin_filters():
    import hmac
    import json

    from fastapi import HTTPException

    from super_agent.channel_bridge import Bridge, normalize, verify

    cfg = Bridge(
        api="http://localhost",
        link=key(),
        provider="slack",
        organization="T",
        resource="C",
        handle="bot",
        bot_id="B",
        signing_key="test-key",
    )
    stamp = int(time.time())
    event = {
        "team_id": "T",
        "event_id": "evt",
        "event_time": stamp,
        "event": {
            "type": "app_mention",
            "channel": "C",
            "user": "U",
            "ts": "44",
            "text": "<@B> question",
        },
    }
    payload = json.dumps(event).encode()
    sig = hmac.new(b"test-key", f"v0:{stamp}:".encode() + payload, hashlib.sha256).hexdigest()
    headers = {"x-slack-request-timestamp": str(stamp), "x-slack-signature": "v0=" + sig}
    verify(cfg, headers, payload, stamp)
    assert normalize(cfg, event, stamp).trigger == "mention"
    with pytest.raises(HTTPException):
        verify(cfg, headers, payload + b" ", stamp)
    with pytest.raises(HTTPException):
        verify(cfg, headers, payload, stamp + 360)
    event["event"]["bot_id"] = "B"
    assert normalize(cfg, event, stamp) is None
    github = {
        "sender": {"id": 12, "type": "User"},
        "installation": {"id": 4},
        "repository": {"full_name": "a/b"},
        "action": "created",
        "issue": {"number": 4},
        "comment": {
            "id": 22,
            "body": "@bot review",
            "updated_at": "2026-01-02T03:04:05Z",
            "html_url": "https://example.org",
        },
    }
    assert normalize(cfg.model_copy(update={"provider": "github"}), github, stamp).thread == "4"
    linear = {
        "actor": {"id": "U", "type": "user"},
        "organizationId": "org",
        "action": "create",
        "type": "Issue",
        "webhookTimestamp": stamp * 1000,
        "data": {
            "id": "id",
            "title": "Issue",
            "projectId": "P",
            "labels": [{"name": "bot:bot", "id": "label"}],
            "updatedAt": "2026",
        },
    }
    assert (
        normalize(cfg.model_copy(update={"provider": "linear"}), linear, stamp).trigger == "label"
    )


async def test_slack_requests_allow_one_message_only(tmp_path):
    cfg = Settings(group_mode="on", group_connectors=["slack"], data_dir=tmp_path)
    async with running(cfg) as (_, c):
        g = await make(c)
        link = await state(
            c,
            await post(
                c,
                path(g) + "/channels",
                revision=1,
                member_id=g["members"][0]["id"],
                provider="slack",
                organization="T",
                resource="C",
                handle="bot",
                actors=["U1"],
                allow_requests=True,
                capabilities=["reply"],
            ),
        )
        url = BASE + "/channels/" + link["id"] + "/events"
        data = {
            "provider": "slack",
            "organization": "T",
            "resource": "C",
            "thread": "123",
            "actor": "U2",
            "text": "help",
            "trigger": "mention",
            "occurred": time.time(),
        }
        first = await post(c, url, **data)
        assert first["state"] == "access_request"
        assert not (await c.get(path(g) + "/posts")).json()["items"]
        await post(c, url + "/" + first["id"], action="approve")
        await eventually(c, link["id"], "approval")
        second = await post(c, url, **{**data, "trigger": "followup"})
        assert second["state"] == "access_request"
        await post(c, url + "/" + second["id"], action="reject")
        assert len((await c.get(path(g) + "/posts")).json()["items"]) == 1
        assert await post(c, BASE + "/channels/" + link["id"] + "/claim") == {}


@pytest.mark.parametrize(
    ("provider", "action", "resource"),
    [
        ("google", "search", "folder"),
        ("google", "draft", "mock@example.org"),
        ("google", "send", "draft1"),
        ("slack", "reply", "C"),
        ("linear", "reply", "P"),
        ("github", "reply", "a/b"),
        ("webhook", "reply", "orders"),
    ],
)
async def test_outbound_wire_contract(provider, action, resource):
    import base64
    import json

    import httpx

    from super_agent.channel_bridge import Bridge, perform

    cfg = Bridge(
        api="http://localhost",
        link=key(),
        provider=provider,
        organization="app@example.org",
        resource=resource,
        handle="bot",
        bot_id="B",
        token="test",
        callback="https://example.org/callback",
    )
    job = {
        "id": key(),
        "provider": provider,
        "organization": cfg.organization,
        "resource": resource,
        "text": "hello",
        "thread": "42",
        "action": action,
        "recipient": resource,
    }
    account = cfg.organization

    def transport(req):
        if req.url.path.endswith("/about"):
            return httpx.Response(200, json={"user": {"emailAddress": account}})
        if req.url.path.endswith("/profile"):
            return httpx.Response(200, json={"emailAddress": account})
        if action == "search":
            assert "'folder' in parents" in req.url.params["q"]
        else:
            assert req.method == "POST"
            body = json.loads(req.content)
            if action == "draft":
                assert b"To: mock@example.org" in base64.urlsafe_b64decode(body["message"]["raw"])
            elif action == "send":
                assert req.url.path.endswith("/drafts/send") and body == {"id": "draft1"}
            elif provider == "slack":
                assert body["thread_ts"] == "42" and body["channel"] == "C"
            elif provider == "linear":
                assert body["variables"]["input"] == {"body": "hello", "issueId": "42"}
            elif provider == "github":
                assert req.url.path == "/repos/a/b/issues/42/comments"
            else:
                assert req.headers["Idempotency-Key"] == job["id"]
        return httpx.Response(200, json={"id": "ref"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as remote:
        assert (await perform(remote, cfg, job)).is_success
        with pytest.raises(ValueError, match="binding_mismatch"):
            await perform(remote, cfg, {**job, "resource": "other"})
        if provider == "google":
            account = "another@example.org"
            with pytest.raises(ValueError, match="google_account_mismatch"):
                await perform(remote, cfg, job)


async def test_csv_source_trigger_keeps_native_receipt_and_policy(tmp_path):
    from sqlalchemy import insert

    from super_agent.groups.store import one
    from super_agent.records import source_events, source_policies

    cfg = Settings(group_mode="on", group_automations=True, data_dir=tmp_path)
    async with running(cfg) as (app, c):
        g = await make(c)
        plan = await state(
            c,
            await post(
                c,
                path(g) + "/plans",
                revision=1,
                title="CSV",
                zone="UTC",
                text="check",
                member_id=g["members"][0]["id"],
            ),
        )
        event_id = key()
        engine = app.state.core_runs.store.engine
        async with engine.begin() as conn:
            owner = (await one(conn, links, id=plan["id"]))["owner"]
            await conn.execute(
                insert(source_policies).values(owner=owner, version=1, mode="observe")
            )
            await conn.execute(
                insert(source_events).values(
                    owner=owner,
                    id=event_id,
                    policy_version=1,
                    created=time.time(),
                    context="private-csv",
                    asset=key(),
                    thread=key(),
                    external_id=key(),
                    filename="private.csv",
                    receipt="old",
                )
            )
        url = BASE + "/plans/" + plan["id"] + "/fire"
        a = await post(c, url, version=2, source_event=event_id)
        b = await post(c, url, version=2, source_event=event_id)
        assert a["id"] == b["id"]
        await wait(c, g, {"post_id": a["post"]}, ["completed"])
        assert "private-csv" not in (await c.get(path(g) + "/posts")).text
        async with engine.begin() as conn:
            assert (await one(conn, source_events, id=event_id))["receipt"] == "old"
            await conn.execute(update(source_policies).filter_by(owner=owner).values(version=2))
        resp = await c.post(url, json={"request_id": key(), "version": 2, "source_event": event_id})
        assert resp.status_code == 403


async def test_webhook_signed_ingress_and_lost_outbox_receipt(tmp_path, monkeypatch):
    import hmac
    import json

    import httpx

    from super_agent.channel_bridge import Bridge, create_app
    from super_agent.groups.channels import process_channels

    cfg = Settings(group_mode="on", group_connectors=["webhook"], data_dir=tmp_path)
    async with running(cfg) as (app, c):
        g = await make(c)
        link = await state(
            c,
            await post(
                c,
                path(g) + "/channels",
                revision=1,
                member_id=g["members"][0]["id"],
                provider="webhook",
                resource="orders",
                organization="T",
                handle="bot",
                actors=["U"],
                capabilities=["reply"],
            ),
        )
        lid = link["id"]
        for name, value in {
            "API": "http://localhost",
            "PROVIDER": "webhook",
            "RESOURCE": "orders",
            "ORGANIZATION": "T",
            "HANDLE": "bot",
            "BOT_ID": "B",
            "SIGNING_KEY": "test",
            "LINK": lid,
        }.items():
            monkeypatch.setenv("BRIDGE_" + name, value)

        def local(self):
            return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=self.api)

        monkeypatch.setattr(Bridge, "service", local)
        now = int(time.time())
        raw = json.dumps(
            {
                "request_id": "order1",
                "organization": "T",
                "resource": "orders",
                "actor": "U",
                "thread": "44",
                "text": "hello",
                "occurred": now,
            }
        ).encode()
        sig = hmac.new(b"test", str(now).encode() + b":" + raw, hashlib.sha256).hexdigest()
        headers = {"X-Event-Time": str(now), "X-Event-Signature": "sha256=" + sig}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app()), base_url="http://localhost"
        ) as gateway:
            assert (
                await gateway.post("/events", content=raw + b" ", headers=headers)
            ).status_code == 403
            first = (
                (await gateway.post("/events", content=raw, headers=headers))
                .raise_for_status()
                .json()
            )
            assert (await gateway.post("/events", content=raw, headers=headers)).json() == first
        await eventually(c, lid, "approval")
        url = BASE + "/channels/" + lid
        await post(c, url + "/events/" + first["id"], action="approve")
        assert (await post(c, url + "/claim"))["id"] == first["id"]
        await process_channels(app.state.core_runs, time.time() + 91)
        assert (await history(c, lid))[0]["state"] == "unknown"
        assert not await post(c, url + "/claim")


async def test_device_rotation_scope_and_inflight_cancel(tmp_path, monkeypatch):
    from fastapi import HTTPException

    from super_agent.identity import Identity

    cfg = Settings(
        group_mode="on",
        group_remote=True,
        multi_bot_device_tokens=True,
        multi_bot_projects=True,
        multi_bot_mode="on",
        data_dir=tmp_path,
    )
    async with running(cfg) as (_, c):
        g = await make(c, mode="mentions")
        p = await send(c, g, "讨论")
        peer = {"device": key(), "bot": key(), "home": key(), "protocol": 1}
        secret = key()
        pair = await post(
            c,
            path(g) + "/devices",
            revision=1,
            member_id=g["members"][0]["id"],
            name="临时设备",
            **peer,
            proof=hashlib.sha256(secret.encode()).hexdigest(),
        )
        url = BASE + "/devices/" + pair["id"]
        c.headers["X-Pair-Key"] = secret
        (await c.post(url + "/poll", json=peer)).raise_for_status()
        token = (await c.post(url + "/rotate", json={"version": 2})).raise_for_status()
        assert token.headers["cache-control"] == "no-store"
        assert (await c.post(url + "/poll", json=peer)).status_code == 403
        c.headers["X-Pair-Key"] = token.json()["key"]
        data = {
            "devices": [pair["id"]],
            "post_id": p["post_id"],
            "revision": 1,
            "text": "请核对",
            "request_id": key(),
        }
        target = path(g) + "/remote/"
        data["preview"] = (await post(c, target + "preview", **data))["preview"]
        await post(c, target + "send", **data)

        async def reject(self, request):
            raise HTTPException(401)

        with monkeypatch.context() as mp:
            mp.setattr(Identity, "authenticate", reject)
            # Enable bearer-mode checks on the live boundary without making a network request.
            from super_agent.boundary import ServiceBoundary

            boundary = c._transport.app.middleware_stack
            while not isinstance(boundary, ServiceBoundary):
                boundary = boundary.app
            mp.setattr(boundary.identity, "keys", object())
            (q,) = (await c.post(url + "/poll", json=peer)).raise_for_status().json()["questions"]
            assert (await c.get("/runs")).status_code == 401
            assert (await c.post(url + "/rotate", json={"version": 3})).status_code == 401
        renewed = (await c.post(url + "/rotate", json={"version": 3})).raise_for_status().json()
        assert (await c.post(url + "/poll", json=peer)).status_code == 403
        assert (await history(c, pair["id"]))[0]["state"] == "cancel_unconfirmed"
        c.headers["X-Pair-Key"] = renewed["key"]
        assert not (await c.post(url + "/poll", json=peer)).json()["questions"]
        assert (
            await c.post(
                url + "/answer/" + q["id"],
                json={**peer, "receipt": q["receipt"], "decision": "answer", "text": "late"},
            )
        ).status_code == 409
        project = (await c.post("/projects", json={"name": "mirror"})).json()["id"]
        rotated = (
            (
                await c.post(
                    url + "/rotate", json={"version": 4, "project_id": project, "actions": ["poll"]}
                )
            )
            .raise_for_status()
            .json()
        )
        c.headers["X-Pair-Key"] = rotated["key"]
        assert (await c.post(target + "preview", json=data)).status_code == 403
        data.update(project_id=project, request_id=key())
        data["preview"] = (await post(c, target + "preview", **data))["preview"]
        await post(c, target + "send", **data)
        (q,) = (await c.post(url + "/poll", json=peer)).raise_for_status().json()["questions"]
        assert q["project_id"] == project and not q["can_answer"]
        assert (
            await c.post(
                url + "/answer/" + q["id"],
                json={**peer, "receipt": q["receipt"], "decision": "answer", "text": "late"},
            )
        ).status_code == 403
        (await c.patch("/projects/" + project, json={"archived": True})).raise_for_status()
        assert (await c.post(url + "/poll", json=peer)).status_code == 404
