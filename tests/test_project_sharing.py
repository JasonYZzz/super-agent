"""Shared projection, scoped actors and connector contracts with no external I/O."""

import time

import pytest
from test_collaboration import code_source  # noqa: F401
from test_core_runs import assistant
from test_delegation_recovery import member
from test_groups import key
from test_project_collaboration import config, post, run_worker, setup
from test_service import running

from super_agent.identity import Identity, Principal, owner_id


@pytest.fixture
def actors(monkeypatch):
    def who(name):
        return owner_id("test", "office", name)

    async def identify(self, request):
        name = request.headers.get("test-user", "owner")
        return Principal(who(name), name == "owner", request.headers.get("test-tenant", "office"))

    monkeypatch.setattr(Identity, "authenticate", identify)
    return who


async def test_project_knowledge_access_and_rollback(tmp_path, code_source, actors):  # noqa: F811
    (code_source / "role.md").write_text("role")
    cfg = config(tmp_path)
    async with running(cfg) as (_, c):
        url, _ = await setup(c, code_source)
        notes = url + "/knowledge"
        shared = url + "/shared"
        grants = {}
        for name in ("executor", "observer", "guest"):
            grants[name] = await post(c, url + "/access", role=name, subject=actors(name))
        guest = {"test-user": "guest"}
        assert (
            await c.get(shared, headers={**guest, "test-tenant": "elsewhere"})
        ).status_code == 403
        assert (await c.get(shared, headers={"test-user": "another"})).status_code == 403
        for role in grants:
            headers = {"test-user": role}
            assert (await c.get(shared, headers=headers)).json()["role"] == role
            assert (await c.get(url + "/audit", headers=headers)).status_code == 403
            assert (await c.get(url + "/workers", headers=headers)).status_code == 403
        data = {"topic": "model", "text": "v1", "source": "manual", "visibility": "team"}
        first = await post(c, notes, **data)
        assert not (await c.get(shared, headers=guest)).json()["knowledge"]
        cmd = {"version": 1, "action": "approve"}
        assert (
            await c.post(notes + "/" + first["id"], json=dict(cmd, request_id=key()), headers=guest)
        ).status_code == 403
        await post(c, notes + "/" + first["id"], **cmd)
        second = await post(c, notes, **dict(data, text="v2", previous=first["id"]))
        await post(c, notes + "/" + second["id"], **cmd)

        async def visible():
            return [x["text"] for x in (await c.get(shared, headers=guest)).json()["knowledge"]]

        assert await visible() == ["v2"]
        await post(c, notes + "/" + second["id"], action="rollback", version=2)
        assert await visible() == ["v1"]
        await post(c, url + "/access/" + grants["guest"]["id"] + "/revoke", version=1)
        assert (await c.get(shared, headers=guest)).status_code == 403
    async with running(cfg) as (_, c):
        assert (await c.get(shared, headers=guest)).status_code == 403
        assert (await c.get(shared, headers={"test-user": "observer"})).is_success


async def test_channels_human_approval_and_revoke(tmp_path, code_source, monkeypatch, actors):  # noqa: F811
    (code_source / "role.md").write_text("role")
    cfg = config(tmp_path).model_copy(
        update={"group_connectors": ["slack", "github", "linear", "webhook", "google"]}
    )
    async with running(cfg) as (_, c):
        url, baseline = await setup(c, code_source)
        h = await assistant(c)
        aid = await member(c)
        wid, _grant, root = await run_worker(c, h, url, aid, baseline, monkeypatch)
        patch = (await c.get(url + "/workers/" + wid + "/patch")).json()
        await post(
            c,
            url + "/workers/" + wid + "/review",
            action="accept",
            version=patch["version"],
            patch=patch["digest"],
            reason="review",
        )
        delivery = (await c.get(url + "/shared")).json()["deliveries"][0]
        executor = await post(
            c,
            url + "/access",
            subject=actors("user"),
            role="executor",
            history=True,
            resources=[delivery["id"]],
        )
        target = url + "/deliveries/" + delivery["id"]
        headers = {"test-user": "user"}
        assert (await c.get(target, headers=headers)).is_success
        assert (await c.get(target, headers={"test-user": "unknown"})).status_code == 403
        for provider in ("slack", "teams", "github", "linear", "webhook", "google", "meeting"):
            write = provider not in {"google", "meeting"}
            link = await post(
                c,
                url + "/channels",
                provider=provider,
                organization="org",
                resource="thread-room",
                external_user="actor",
                subject=actors("user"),
                handle="team-bot",
                write=write,
            )
            endpoint = url + "/channels/" + link["id"]
            body = {
                "event": "e1",
                "sequence": 1,
                "organization": "org",
                "resource": "thread-room",
                "thread": "t1",
                "actor": "actor",
                "text": "action item",
                "occurred": time.time(),
                "action": "open",
            }
            events = endpoint + "/events"
            for bad in (
                {"bot": True},
                {"organization": "other"},
                {"actor": "other"},
                {"occurred": 1},
            ):
                assert (
                    await c.post(events, json=dict({**body, **bad}, request_id=key()))
                ).status_code in {403, 409}
            req = await post(c, events, **body)
            assert req == await post(c, events, **body)
            url_request = url + "/requests/" + req["id"]
            attached = await post(c, url_request + "/link", version=req["version"], root=root)
            assert attached["progress"]["state"] == "succeeded"
            approval = url_request + "/approve"
            decision = {
                "version": attached["version"],
                "thread": "t1",
                "text": "公开回执",
                "action": {"github": "comment", "linear": "status"}.get(provider, "reply"),
            }
            for override in ({"thread": "wrong"}, {"attachments": ["private"]}):
                assert (
                    await c.post(approval, json=dict({**decision, **override}, request_id=key()))
                ).status_code == 403
            if write:
                out = await post(c, approval, **decision)
                queue = url + "/outbound/" + out["id"]
                claim = await post(c, queue + "/claim", version=1)
                assert claim["thread"] == "t1" and claim["idempotency_key"] == out["id"]
                assert (
                    await c.post(queue + "/claim", json={"version": 1, "request_id": key()})
                ).status_code == 409
                rec = await post(
                    c, queue + "/receipt", version=2, status="unknown", reference="receipt lost"
                )
                assert rec["state"] == "unknown"
                await post(
                    c,
                    queue + "/receipt",
                    version=3,
                    status="delivered",
                    reference="operator checked",
                )
            else:
                assert (
                    await c.post(approval, json=dict(decision, request_id=key()))
                ).status_code == 403
            await post(c, events, **dict(body, action="delete", sequence=3, event="e3", text=""))
            assert (
                await c.post(
                    events, json=dict(body, action="edit", sequence=2, event="e2", request_id=key())
                )
            ).status_code == 409
            await post(c, endpoint + "/revoke", version=1)
            assert (await c.post(events, json=dict(body, request_id=key()))).status_code == 409
        await post(c, url + "/access/" + executor["id"] + "/revoke", version=1)
        assert (await c.get(target, headers=headers)).status_code == 403
        audit = (await c.get(url + "/audit")).json()
        assert "公开回执" not in str(audit) and "private change" not in str(audit)


@pytest.mark.parametrize("phase", ["approval", "generating", "completed"])
async def test_tenant_task_revoke_and_no_private_chat(tmp_path, actors, monkeypatch, phase):
    import asyncio

    from agentscope.message import TextBlock
    from test_core_runs import answer, invoke, receipts, send, system_prompt, wait

    from super_agent.demo_model import DemoModel

    cfg = config(tmp_path).model_copy(
        update={
            "oidc_issuer": "https://mock.invalid",
            "oidc_jwks_url": "https://mock.invalid/keys",
            "oidc_audience": "test",
        }
    )
    async with running(cfg) as (_, c):
        h = await assistant(c)
        aid = await member(c)
        pid = (await c.post("/projects", json={"name": "mirror"})).raise_for_status().json()["id"]
        url = "/project-collaboration/" + pid
        baseline = await post(c, url + "/materials", files={"user.txt": "only named material"})
        rights = {}
        for name in ("executor", "observer", "guest"):
            rights[name] = await post(
                c, url + "/access", subject=actors(name), role=name, bots=[aid]
            )
            hdr = {"test-user": name}
            assert (await c.get(url + "/shared", headers=hdr)).json()["role"] == name
            assert (await c.get("/project-collaboration/invitations", headers=hdr)).json()[0][
                "id"
            ] == pid
            assert (await c.get(url + "/desk", headers=hdr)).status_code == 403
            assert (await c.get(url + "/workers", headers=hdr)).status_code == 403
            for path, body in [
                ("/access", {"subject": actors("member"), "role": "guest"}),
                ("/access/" + rights[name]["id"] + "/revoke", {"version": 1}),
                ("/knowledge/" + "c" * 32, {"action": "approve", "version": 1}),
            ]:
                assert (
                    await c.post(url + path, json=dict(body, request_id=key()), headers=hdr)
                ).status_code == 403
            res = await c.post(
                url + "/tasks",
                headers=hdr,
                json={"agent_id": aid, "goal": "team check", "request_id": key()},
            )
            if name == "executor":
                task = res.raise_for_status().json()
            else:
                assert res.status_code == 403
        user = {"test-user": "executor"}
        assert not (await c.get(url + "/shared", headers=hdr)).json()["tasks"]
        data = {
            "agent_id": aid,
            "goal": "team check",
            "baseline": baseline["id"],
            "paths": ["user.txt"],
            "initiated_by": rights["executor"]["id"],
            "task_request": task["id"],
        }
        assert (
            await c.post(url + "/grants", json=dict(data, mode="handoff", request_id=key()))
        ).status_code == 403
        grant = await post(c, url + "/grants", **data)
        started = asyncio.Event()
        resume = asyncio.Event()

        async def model(self, model_name, messages, **kwargs):
            if "InspectionRole" in system_prompt(messages):
                started.set()
                if phase == "generating":
                    await resume.wait()
                history = receipts(messages)
                if not history:
                    return answer(invoke("read_project_file", path="user.txt"))
                assert "only named material" in str(history[0].output)
                if len(history) == 1:
                    return answer(invoke("report_work", decision="answer", text="limited-proof"))
            elif not receipts(messages) and "limited-proof" not in str(messages):
                return answer(
                    invoke(
                        "delegate_work",
                        tasks=[
                            {
                                "agent_id": aid,
                                "goal": "team check",
                                "grant": grant["id"],
                                "acceptance": "read selected file",
                            }
                        ],
                    )
                )
            return answer(TextBlock(text="done"))

        monkeypatch.setattr(DemoModel, "_call_api", model)
        rid = (await send(c, h, key(), "owner-only-message"))["id"]
        row = await wait(c, rid, {"waiting_user"})
        step = row["collaboration"]["steps"][0]
        action = f"/runs/{rid}/delegations/" + step["id"] + "/actions"
        decision = {"action": "approve", "version": row["version"], "reason": "test"}
        assert (
            await c.post(action, json=dict(decision, request_id=key()), headers=user)
        ).status_code in {403, 404}
        assert (await c.get("/runs/" + rid, headers=user)).status_code in {403, 404}
        if phase != "approval":
            await post(c, action, **decision)
            await asyncio.wait_for(started.wait(), 10)
        if phase == "completed":
            row = await wait(c, rid, {"succeeded"})
            assert "owner-only-message" not in (await c.get(url + "/shared", headers=user)).text
            worker = url + "/workers/" + row["collaboration"]["steps"][0]["run_id"]
            patch = (await c.get(worker + "/patch")).raise_for_status().json()
        await post(c, url + "/access/" + rights["executor"]["id"] + "/revoke", version=1)
        resume.set()
        if phase == "approval":
            assert (await c.post(action, json=dict(decision, request_id=key()))).status_code == 409
            assert not started.is_set()
        elif phase == "completed":
            assert (
                await c.post(
                    worker + "/review",
                    json={
                        "request_id": key(),
                        "action": "accept",
                        "reason": "late",
                        "version": patch["version"],
                        "patch": patch["digest"],
                    },
                )
            ).status_code == 409
        else:
            row = await wait(c, rid, {"waiting_user"})
            assert row["collaboration"]["accepted"] == 0
            assert not (await c.get(url + "/workers")).json()[0]["observations"]
        assert (await c.get(url + "/shared", headers=user)).status_code == 403
        assert (await c.get(url + "/shared", headers={"test-user": "observer"})).is_success
        assert not (await c.get("/project-collaboration/invitations", headers=user)).json()
        assert "owner-only-message" not in (await c.get(url + "/audit")).text


async def test_slack_thread_to_two_members_and_drain(tmp_path, code_source, monkeypatch, actors):  # noqa: F811
    """A synthetic thread precedes the private work. No HTTP transport leaves ASGI."""
    from agentscope.message import TextBlock
    from test_core_runs import answer, invoke, receipts, send, system_prompt, wait
    from test_mirror_lake import until

    from super_agent.delegations.access import project
    from super_agent.delegations.operations import sweep
    from super_agent.delegations.sharing import knowledge
    from super_agent.demo_model import DemoModel

    (code_source / "role.md").write_text("role")
    cfg = config(tmp_path).model_copy(update={"group_connectors": ["slack"]})
    tasks = []
    opened = False

    async def offline(self, model_name, messages, **kwargs):
        nonlocal opened
        if "InspectionRole" in system_prompt(messages):
            history = receipts(messages)
            if not history:
                return answer(invoke("read_project_file", path="README.md"))
            assert "private change" in str(history[0].output)
            if len(history) == 1:
                return answer(
                    invoke(
                        "report_work",
                        decision="answer",
                        text="private inspection",
                        limitations="offline",
                    )
                )
        elif not opened:
            opened = True
            return answer(invoke("delegate_work", tasks=tasks))
        return answer(TextBlock(text="private result"))

    monkeypatch.setattr(DemoModel, "_call_api", offline)
    user = {"test-user": "user"}
    guest = {"test-user": "guest"}
    async with running(cfg) as (app, c):
        url, baseline = await setup(c, code_source)
        h = await assistant(c)
        ids = [await member(c, "Inspector A"), await member(c, "Inspector B")]
        await post(c, url + "/access", role="guest", subject=actors("guest"))
        executor = await post(c, url + "/access", role="executor", subject=actors("user"), bots=ids)
        binding = {
            "provider": "slack",
            "organization": "org",
            "resource": "authorized-room",
            "external_user": "actor",
            "handle": "bot",
            "write": True,
        }
        assert (
            await c.post(
                url + "/channels", json=dict(binding, request_id=key(), subject=actors("guest"))
            )
        ).status_code == 403
        link = await post(c, url + "/channels", **binding, subject=actors("user"))
        events = url + "/channels/" + link["id"] + "/events"
        body = {
            "event": "e1",
            "sequence": 1,
            "organization": "org",
            "resource": "authorized-room",
            "thread": "thread",
            "actor": "actor",
            "text": "check two views",
            "occurred": time.time(),
            "action": "open",
        }
        req = await post(c, events, **body)
        assert req == await post(c, events, **body)
        assert (await c.get(url + "/requests", headers=guest)).json() == []
        request = url + "/requests/" + req["id"]
        for i, aid in enumerate(ids):
            goal = f"check {i}"
            grant = await post(
                c,
                url + "/grants",
                agent_id=aid,
                goal=goal,
                mode="read",
                baseline=baseline,
                paths=["README.md"],
            )
            tasks.append(
                {
                    "label": f"inspect{i}",
                    "agent_id": aid,
                    "goal": goal,
                    "grant": grant["id"],
                    "stage": "check",
                    "acceptance": "evidence",
                }
            )
        root = (await send(c, h, key(), "inspect"))["id"]
        row = await wait(c, root, {"waiting_user"})
        linked = await post(c, request + "/link", version=req["version"], root=root)
        assert linked["progress"]["accepted"] == 0
        decision = {
            "version": linked["version"],
            "thread": "thread",
            "action": "reply",
            "text": "两份检查已收齐",
        }
        assert (
            await c.post(request + "/approve", json=dict(decision, request_id=key()))
        ).status_code == 409
        for i in range(2):
            row = await until(
                c,
                root,
                lambda plan, i=i: (
                    plan["steps"][i].get("approval_pending")
                    and (not i or plan["steps"][0]["state"] == "accepted")
                ),
            )
            step = row["collaboration"]["steps"][i]
            await post(
                c,
                f"/runs/{root}/delegations/" + step["id"] + "/actions",
                action="approve",
                reason="reviewed",
                version=row["version"],
            )
        row = await wait(c, root, {"succeeded"})
        view = (await c.get(url + "/requests", headers=user)).raise_for_status().json()
        assert len(view) == 1 and view[0]["progress"]["accepted"] == 2
        assert view[0]["progress"]["version"] == row["version"] and "private" not in str(view)
        assert (
            await c.post(request + "/approve", json=dict(decision, request_id=key()), headers=user)
        ).status_code == 403
        worker = row["collaboration"]["steps"][0]["run_id"]
        path = url + "/workers/" + worker
        diff = (await c.get(path + "/patch")).json()
        review = await post(
            c,
            path + "/review",
            action="accept",
            patch=diff["digest"],
            version=diff["version"],
            reason="explicit review",
            suggest=True,
        )
        await post(c, url + "/knowledge/" + review["suggestion"], version=1, action="approve")
        async with app.state.engine.connect() as conn:
            p = await project(conn, url.split("/")[-1])
            assert len(await knowledge(conn, p, ids[0])) == 1
        approved = await post(c, request + "/approve", **decision, ttl=1)
        await sweep(app.state.core_runs, time.time() + 5)
        assert (
            await c.post(
                url + "/outbound/" + approved["id"] + "/claim",
                json={"request_id": key(), "version": 1},
            )
        ).status_code == 409
        revised = await post(c, events, **dict(body, action="edit", event="e2", sequence=2))
        linked = await post(c, request + "/link", version=revised["version"], root=root)
        approved = await post(c, request + "/approve", **dict(decision, version=linked["version"]))
        path = url + "/outbound/" + approved["id"]
        claim = await post(c, path + "/claim", version=1, channel=link["id"])
        assert claim["text"] == decision["text"] and "private" not in str(claim)
        await sweep(app.state.core_runs, time.time() + 65)
        outbox = (await c.get(url + "/outbound")).raise_for_status().json()
        assert {o["state"] for o in outbox} == {"expired", "unknown"} and "text" not in str(outbox)
        assert (await c.get(url + "/outbound", headers=user)).status_code == 403
        active = next(o for o in outbox if o["state"] == "unknown")
        source = next(
            g for g in (await c.get(url + "/desk")).json()["grant"] if g["agent"] == ids[0]
        )
    async with running(
        cfg.model_copy(update={"multi_bot_mode": "drain", "group_connectors": []})
    ) as (_, c):
        assert (await c.post(events, json=dict(body, request_id=key()))).status_code == 403
        assert (
            await c.post(path + "/claim", json={"request_id": key(), "version": 1})
        ).status_code == 403
        assert (await c.get(url + "/requests")).json() == []
        await post(
            c,
            path + "/receipt",
            version=active["version"],
            status="delivered",
            reference="checked-42",
        )
        await post(c, url + "/access/" + executor["id"] + "/revoke", version=1)
        await post(c, url + "/grants/" + source["id"] + "/revoke", version=source["version"])
    async with running(cfg.model_copy(update={"multi_bot_mode": "off"})) as (_, c):
        assert (await c.get(url + "/desk")).status_code == 403
    async with running(cfg) as (app, c):
        assert (
            await c.post(path + "/claim", json={"request_id": key(), "version": 1})
        ).status_code == 409
        assert (await c.post(events, json=dict(body, request_id=key()))).status_code == 409
        assert (await c.get(url + "/requests", headers=user)).status_code == 403
        assert (await c.get(url + "/operations", params={"root": root})).json()["outbound"] == {
            "delivered": 1,
            "expired": 1,
        }
        async with app.state.engine.connect() as conn:
            assert not await knowledge(conn, p, ids[0])
        assert (await c.get(url + "/shared", headers=guest)).json()["knowledge"] == []
