"""P1 acceptance. Real database, AgentScope storage, queue and offline provider."""

import asyncio

import pytest
from test_groups import BASE, changes, key, make, path, send, wait
from test_service import running

from super_agent.settings import Settings


async def post(c, url, **data):
    return (await c.post(url, json={"request_id": key(), **data})).raise_for_status().json()


async def edit(c, g, **data):
    return (await c.patch(BASE + "/" + g["id"], json=changes(g, **data))).raise_for_status().json()


async def test_topics_and_relay(tmp_path):
    async with running(Settings(group_mode="on", data_dir=tmp_path)) as (_, c):
        parent = await edit(c, await make(c), relay=True)
        a, b = [
            await post(
                c, BASE + "/" + parent["id"] + "/rooms", revision=parent["revision"], name="线程"
            )
            for _ in range(2)
        ]
        assert len({g["members"][0]["id"] for g in (a, b, parent)}) == 3
        first = await send(c, a, "请教一个问题")
        replies = await wait(c, a, first, ["completed"] * 3)
        assert {t.get("kind") for t in replies} == {None, "ask", "receipt"}
        refusal = await send(c, a, "请教并拒绝")
        replies = await wait(c, a, refusal, ["completed"] * 3)
        assert any(t.get("decision") == "decline" for t in replies)
        assert any(t.get("kind") == "receipt" and "资料不足" in t["text"] for t in replies)
        assert not (await c.get(path(b) + "/posts")).json()["items"]
        relay = await send(c, b, "接力")
        turns = await wait(c, b, relay, ["completed"] * 2)
        assert sum(t.get("kind") == "mention" for t in turns) == 1
        blank = await post(c, BASE + "/" + parent["id"] + "/rooms", revision=parent["revision"])
        waiting = await send(c, blank, "计划草稿请发布")
        await wait(c, blank, waiting, ["waiting"])
        hit = (await c.get("/workbench/group-search", params={"q": "计划草稿"})).json()["items"]
        assert [(h["room"], h["title"]) for h in hit] == [(blank["id"], "计划草稿请发布")]
        await wait(c, a, await send(c, a, "独立排队"), ["completed"])
        await post(c, path(blank) + "/stop", group_revision=1)
        await wait(c, blank, waiting, ["stopped"])
        await wait(c, a, first, ["completed"] * 3)
        parent = await edit(c, parent, members=parent["members"][:-1], relay=True)
        for g in (a, b):
            view = (await c.get(BASE + "/" + g["id"])).json()
            assert len(view["members"]) == 2 and view["members"][0]["id"] == g["members"][0]["id"]
        closed = await c.patch(
            path(b), json={"request_id": key(), "revision": 2, "name": "改名", "closed": True}
        )
        assert closed.raise_for_status().json()["archived"]
        assert (
            await c.post(path(b) + "/preview", json={"text": "no", "group_revision": 3})
        ).status_code == 409

        reopened = await c.patch(
            path(b), json={"request_id": key(), "revision": 3, "name": "重开", "closed": False}
        )
        resumed = reopened.raise_for_status().json()
        assert not resumed["archived"] and resumed["name"] == "重开"
        await wait(c, resumed, await send(c, resumed, "新讨论"), ["completed"])


async def test_summary_snapshots(tmp_path):
    async with running(Settings(group_mode="on", data_dir=tmp_path)) as (_, c):
        g = await make(c)
        p = await send(c, g, "@研究员 @审稿人 核对")
        replies = await wait(c, g, p, ["completed"] * 2)
        ids = [m["id"] for m in g["members"]]
        body = {"revision": 1, "member_id": ids[0], "required": ids, "request_id": key()}
        url = "/workbench/posts/" + p["post_id"] + "/summary"
        assert (await c.post(url, json=body)).raise_for_status().json()["state"] == "incomplete"
        body.update(request_id=key(), allow_missing=True)
        a, b = await asyncio.gather(c.post(url, json=body), c.post(url, json=body))
        assert a.raise_for_status().json() == b.raise_for_status().json()
        rows = await wait(c, g, p, ["completed"] * 3)
        summary = next(t for t in rows if t.get("kind") == "summary")
        assert {v["id"] for v in summary["selected"]} == {t["id"] for t in replies}
        assert summary["missing"] == {ids[0]: "absent"}


async def test_private_home_and_pause(tmp_path):
    async with running(Settings(group_mode="on", data_dir=tmp_path)) as (_, c):
        g = await make(c)
        m = g["members"][0]
        url = "/workbench/bots/" + m["agent_id"]
        prefs = {"model": m["model"], "request_id": key(), "version": 0, "permission": "explore"}
        (await c.patch(url, json=prefs)).raise_for_status()
        a, b = await asyncio.gather(post(c, url + "/home"), post(c, url + "/home"))
        assert a == b
        fresh = await post(c, url + "/home", fresh=True)
        assert fresh != a
        profile = (await c.get(url)).raise_for_status().json()
        assert profile["preferences"]["home"] == a["session_id"]
        assert len(profile["recent"]) == 2
        origin = {"agent_id": m["agent_id"], **a}
        consultation = await post(
            c, BASE, name="咨询", origin=origin, mode="all", members=g["members"][1:2]
        )
        assert consultation["origin"] == origin
        assert not (await c.get(path(consultation) + "/posts")).json()["items"]
        bad = await c.post(
            BASE,
            json={
                "request_id": key(),
                "name": "越界",
                "members": g["members"][1:2],
                "origin": {**origin, "session_id": key()},
            },
        )
        assert bad.status_code == 404
        (
            await c.delete("/sessions/" + a["session_id"], params={"agent_id": m["agent_id"]})
        ).raise_for_status()
        rebuilt = await post(c, url + "/home")
        assert rebuilt not in (a, fresh)
        assert (await post(c, url + "/home")) == rebuilt
        (
            await c.patch(url, json={**prefs, "request_id": key(), "paused": True, "version": 1})
        ).raise_for_status()
        draft = {"text": "hello", "group_revision": 1}
        assert (await c.post(path(g) + "/preview", json=draft)).status_code == 409
        assert (
            await c.post(
                "/assistant/messages",
                json={**rebuilt, "agent_id": m["agent_id"], "request_id": key(), "text": "hello"},
            )
        ).status_code == 409
        await wait(c, g, await send(c, g, "@审稿人 好"), ["completed"])
        await post(c, "/workbench/bot-pause", paused=True)
        assert (
            await c.post(path(g) + "/preview", json={**draft, "text": "@审稿人 好"})
        ).status_code == 409


async def test_portable_role_and_memory(tmp_path):
    import time

    from super_agent.groups.bots import review_due

    async with running(Settings(group_mode="on", data_dir=tmp_path)) as (app, c):
        g = await make(c)
        aid = g["members"][0]["agent_id"]
        url = "/workbench/bots/" + aid
        manifest = (await c.get(url + "/manifest")).raise_for_status().json()
        assert set(manifest) == {"format", "name", "system_prompt", "responsibility"}
        assert (await post(c, "/workbench/bot-import", manifest=manifest))["duplicate"]
        manifest["name"] = "新成员"
        imported = await post(c, "/workbench/bot-import", manifest=manifest, confirm=True)
        assert (await c.get("/workbench/bots/" + imported["id"])).raise_for_status().json()[
            "name"
        ] == "新成员"
        assert (
            await c.post(
                "/workbench/bot-import",
                json={"request_id": key(), "manifest": dict(manifest, secret="bad")},
            )
        ).status_code == 422
        book = f"/agents/{aid}/memory/topic"
        note = {"kind": "project", "description": "topic", "body": "abc\n\nabc"}
        rev = (await c.put(book, json=note)).raise_for_status().json()["revision"]
        (
            await c.patch(url, json={"version": 0, "review_days": 1, "request_id": key()})
        ).raise_for_status()
        core = app.state.core_runs
        core.cfg.scheduler = True
        now = time.time()
        await asyncio.gather(review_due(core, now), review_due(core, now))
        assert (await c.get(url)).json()["preferences"]["next_review"] > now
        assert (await c.get(url + "/review")).json()[0]["suggestion"] == "abc"
        new = (
            (await c.put(book, json={**note, "body": "def", "expected_revision": rev}))
            .raise_for_status()
            .json()["revision"]
        )
        stale = await c.post(book + "/restore", params={"revision": rev, "expected_revision": rev})
        assert stale.status_code == 409
        (
            await c.post(book + "/restore", params={"revision": rev, "expected_revision": new})
        ).raise_for_status()
        assert len((await c.get(book + "/history")).json()) == 3
        assert (await c.get(book)).json()["body"] == note["body"]
        assert (await c.get(url + "/review")).json() == []
        await review_due(core, now + 5 * 86400)
        assert (await c.get(url + "/review")).json()[0]["suggestion"] == "abc"
        (await c.post(url + "/review/later")).raise_for_status()
        assert (await c.get(url + "/review")).json() == []


async def current(c, iid, states):
    for _ in range(200):
        items = (await c.get("/workbench/items")).raise_for_status().json()
        item = next(i for i in items if i["id"] == iid)
        if item["status"] in states:
            return item
        assert item["status"] not in ("failed", "blocked"), item
        await asyncio.sleep(0.075)
    pytest.fail(str(item))


async def test_assign_and_human_takeover(tmp_path):
    async with running(Settings(group_mode="on", data_dir=tmp_path)) as (_, c):
        g = await make(c, mode="mentions")
        p = await send(c, g, "仅供参考")
        url = "/workbench/posts/" + p["post_id"] + "/assign"
        body = {
            "revision": 1,
            "goal": "你好",
            "request_id": key(),
            "member_id": g["members"][1]["id"],
        }
        a, b = await asyncio.gather(c.post(url, json=body), c.post(url, json=body))
        iid = a.raise_for_status().json()["id"]
        assert b.raise_for_status().json()["id"] == iid
        item = await current(c, iid, {"succeeded"})
        assert item["shared"] == "" and len(item["history"]) == 1
        assert (tmp_path / "workspaces" / ("job-" + item["session"])).exists()
        url = "/workbench/items/" + iid
        args = {
            "version": item["version"],
            "run_id": item["run"],
            "action": "publish",
            "note": "已核对",
            "request_id": key(),
        }
        (await c.patch(url, json=args)).raise_for_status()
        assert (await c.patch(url, json={**args, "request_id": key()})).status_code == 409
        (
            await c.patch(
                url,
                json={
                    **args,
                    "action": "assign",
                    "version": item["version"] + 1,
                    "request_id": key(),
                },
            )
        ).raise_for_status()
        human = await current(c, iid, {"human"})
        assert (
            human["agent"] is None
            and len(human["publications"]) == 1
            and len(human["history"]) == 1
        )

        args = {
            "version": human["version"],
            "request_id": key(),
            "member_id": g["members"][2]["id"],
            "action": "assign",
        }
        a, b = await asyncio.gather(c.patch(url, json=args), c.patch(url, json=args))
        assert a.raise_for_status().json() == b.raise_for_status().json()
        new = await current(c, iid, {"succeeded"})
        assert new["agent"] == g["members"][2]["agent_id"]
        assert new["session"] != item["session"] and new["run"] != item["run"]
        assert new["publications"] == human["publications"] and len(new["history"]) == 2


@pytest.fixture
def code_source(tmp_path):
    import subprocess

    repo = tmp_path / "original"
    repo.mkdir()

    def git(*args):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    git("init", "-b", "codex/test")
    (repo / "README.md").write_text("committed")
    git("add", "README.md")
    git("-c", "user.email=test@example.com", "-c", "user.name=Test", "commit", "-m", "fixture")
    (repo / "README.md").write_text("private change")
    return repo


async def test_worker_snapshot_and_revision(tmp_path, code_source):
    cfg = Settings(data_dir=tmp_path / "data", group_mode="on", group_code_source=code_source)
    async with running(cfg) as (_, c):
        g = await make(c, mode="mentions")
        f = (
            (await c.post(path(g) + "/assets", files={"file": ("source.md", "周五发布".encode())}))
            .raise_for_status()
            .json()
        )
        p = await send(c, g, "讨论材料", [f["id"]])
        item = await post(
            c,
            "/workbench/posts/" + p["post_id"] + "/assign",
            revision=1,
            member_id=g["members"][0]["id"],
            goal="使用 project-brief 生成周报",
            skill="project-brief",
            files=[f["id"]],
            code=True,
        )
        i = await current(c, item["id"], {"succeeded"})
        workspace = cfg.data_dir / "workspaces" / ("job-" + i["session"]) / "source"
        jobs = (await c.get("/workbench/workers")).raise_for_status().json()
        assert jobs["workers"][0]["protection"] == "retained"
        assert jobs["workers"][0]["id"] == i["run"]
        assert (workspace / "README.md").read_text() == "committed"
        assert (code_source / "README.md").read_text() == "private change"
        run = (await c.get("/runs/" + i["run"])).json()
        assert "周五发布" in run["result"]["conclusion"]
        args = {
            "version": i["version"],
            "run_id": i["run"],
            "action": "revise",
            "note": "突出日期",
            "request_id": key(),
        }
        (await c.patch("/workbench/items/" + i["id"], json=args)).raise_for_status()
        changed = await current(c, i["id"], {"succeeded"})
        assert (
            changed["run"] != i["run"]
            and len(changed["history"]) == 2
            and changed["session"] == i["session"]
        )
        assert (await c.get("/runs/" + changed["run"])).json()["revision_of"] == i["run"]


async def test_queued_pause_and_resume(tmp_path):
    cfg = Settings(data_dir=tmp_path, group_mode="on")
    async with running(cfg) as (_, c):
        g = await make(c)
        p = await send(c, g, "请发布")
        (t,) = await wait(c, g, p, ["waiting"])
        later = await send(c, g, "hello")
        await post(c, "/workbench/bot-pause", paused=True)
        await post(
            c,
            "/workbench/turns/" + t["id"] + "/answer",
            version=t["version"],
            decision="deny",
            action_id=t["action"]["id"],
        )
        await wait(c, g, later, ["queued"])
    async with running(cfg) as (_, c):
        await wait(c, g, later, ["queued"])
        await post(c, "/workbench/bot-pause", paused=False)
        await wait(c, g, later, ["completed"])


async def test_relay_limits_and_stop(tmp_path, monkeypatch):
    from super_agent.groups.collaboration import recipients
    from super_agent.groups.dispatch import Dispatcher

    cfg = Settings(data_dir=tmp_path, group_mode="on")

    async def loop(worker, t, result, tools):
        name = "研究员" if t["member"]["name"] == "编辑" else "编辑"
        await worker.change(
            t, "completed", text="@" + name + " 请核实", extra={"usage": {"input": 10, "output": 5}}
        )

    monkeypatch.setattr(Dispatcher, "finish", loop)
    async with running(cfg) as (_, c):
        g = await edit(c, await make(c), relay=True)
        p = await send(c, g, "loop")
        rows = await wait(c, g, p, ["completed"] * 5)
        last = next(r for r in rows if r.get("blocked"))
        assert last["blocked"] == "relay_limit"
        budget = (await c.get(path(g) + "/posts")).json()["items"][0]["budget"]
        assert budget["reserved"] == 0 and budget["tokens"] == 75
        row = {"id": g["id"], "config": g, "revision": g["revision"]}
        quote = "“@研究员 不要发送” " + "🐈" * 1900 + " `@everyone` "
        (target,) = recipients(row, {"detail": {}}, quote + "@研究员 核对", None)
        assert target["trigger_at"] == len(quote)
        for text in ("@everyone hello", "`@研究员`", "> @研究员", "“@研究员”"):
            assert not recipients(
                {"id": g["id"], "config": g, "revision": g["revision"]}, {"detail": {}}, text, None
            )
    async with running(cfg) as (_, c):
        url = "/workbench/posts/" + p["post_id"] + "/continue"
        await post(c, url, revision=g["revision"], operation_id=last["id"], extra=2)
        rows = await wait(c, g, p, ["completed"] * 7)
        stop = await post(c, path(g) + "/stop", group_revision=g["revision"])
        blocked = next(r for r in rows if r.get("blocked"))
        r = await c.post(
            url,
            json={"request_id": key(), "revision": stop["revision"], "operation_id": blocked["id"]},
        )
        assert r.status_code == 409


async def test_item_recovers_across_replicas(tmp_path):
    cfg = Settings(data_dir=tmp_path, group_mode="on")
    async with running(cfg) as (_, c):
        g = await make(c, mode="mentions")
        p = await send(c, g, "记录")
        await post(c, "/workbench/bot-pause", paused=True)
        item = await post(
            c,
            "/workbench/posts/" + p["post_id"] + "/assign",
            revision=1,
            member_id=g["members"][0]["id"],
            goal="你好",
        )
        await current(c, item["id"], {"admitting"})
    async with running(cfg) as (_, a), running(cfg) as (_, b):
        await post(a, "/workbench/bot-pause", paused=False)
        i = await current(b, item["id"], {"succeeded"})
        assert len(i["history"]) == 1
        args = {"action": "assign", "version": i["version"], "run_id": i["run"]}
        url = "/workbench/items/" + i["id"]
        results = await asyncio.gather(
            *(client.patch(url, json={**args, "request_id": key()}) for client in (a, b))
        )
        assert sorted(r.status_code for r in results) == [200, 409]


async def test_assignment_revoked_and_owner_scoped(tmp_path, monkeypatch):
    from super_agent.identity import Principal

    cfg = Settings(data_dir=tmp_path, group_mode="on")
    async with running(cfg) as (_, c):
        g = await make(c, mode="mentions")
        p = await send(c, g, "讨论")
        await post(c, "/workbench/bot-pause", paused=True)
        url = "/workbench/posts/" + p["post_id"] + "/assign"
        item = await post(c, url, member_id=g["members"][0]["id"], goal="你好", revision=1)
        await edit(c, g, members=g["members"][1:])
        await post(c, "/workbench/bot-pause", paused=False)
        held = await current(c, item["id"], {"blocked"})
        assert held["error"] == "member_unavailable" and not held["history"]

        async def other(_self, _request):
            return Principal("someone-else", False)

        monkeypatch.setattr("super_agent.identity.Identity.authenticate", other)
        assert not (await c.get("/workbench/items")).json()
        assert not (await c.get("/workbench/workers")).json()["workers"]
        assert (await c.get("/workbench/bots/" + g["members"][1]["agent_id"])).status_code == 404
        assert (
            await c.patch(
                "/workbench/items/" + item["id"],
                json={"action": "assign", "version": held["version"], "request_id": key()},
            )
        ).status_code == 404
        assert (
            await c.post(url, json={"revision": 1, "goal": "x", "request_id": key()})
        ).status_code == 404


async def test_item_wait_and_reopen(tmp_path):
    import time

    async with running(Settings(group_mode="on", data_dir=tmp_path)) as (_, c):
        g = await make(c, mode="mentions")
        p = await send(c, g, "讨论")
        item = await post(
            c, "/workbench/posts/" + p["post_id"] + "/assign", goal="人工验收", revision=1
        )
        url = "/workbench/items/" + item["id"]

        async def change(action, version, **kw):
            return (
                (
                    await c.patch(
                        url, json={"request_id": key(), "version": version, "action": action, **kw}
                    )
                )
                .raise_for_status()
                .json()
            )

        await change("comment", 1, note="已收到")
        await change("later", 2, until=time.time() + 0.25)
        task = await current(c, item["id"], {"waiting"})
        assert task["unread"] and task["comments"][0]["text"] == "已收到"
        await change("read", task["version"])
        assert not (await current(c, item["id"], {"waiting"}))["unread"]
        await change("close", task["version"] + 1, note="核验结束")
        await change("reopen", task["version"] + 2)
        assert (await current(c, item["id"], {"human"}))["run"] is None


async def test_pending_summary_after_restart(tmp_path):
    cfg = Settings(group_mode="on", data_dir=tmp_path)
    async with running(cfg) as (_, c):
        g = await make(c)
        p = await send(c, g, "请发布")
        (t,) = await wait(c, g, p, ["waiting"])
        summary = await post(
            c,
            "/workbench/posts/" + p["post_id"] + "/summary",
            revision=1,
            member_id=g["members"][1]["id"],
            required=[g["members"][0]["id"]],
            wait_seconds=300,
        )
        assert summary["state"] == "pending"
    async with running(cfg) as (_, c):
        await post(
            c,
            "/workbench/turns/" + t["id"] + "/answer",
            version=t["version"],
            action_id=t["action"]["id"],
            decision="allow",
        )
        replies = await wait(c, g, p, ["completed", "completed"])
        assert sum(t.get("summary") == summary["id"] for t in replies) == 1


async def test_p0_migration_and_legacy_idempotency(tmp_path):
    from sqlalchemy import update

    from super_agent.groups.store import items, profiles, roots, schema, summaries
    from super_agent.migrate import migrate

    cfg = Settings(data_dir=tmp_path, group_mode="on")
    async with running(cfg) as (app, c):
        group = await make(c)
        p = await send(c, group, "hello")
        await wait(c, group, p, ["completed"])
    async with running(Settings(data_dir=tmp_path)) as (app, _), app.state.engine.begin() as conn:
        await conn.execute(update(schema).values(version=1))
        for table in (profiles, items, roots, summaries):
            await conn.run_sync(table.drop)
    await migrate(cfg)
    await migrate(cfg)
    async with running(cfg) as (_, c):
        await wait(c, group, p, ["completed"])
        await wait(c, group, await send(c, group, "new"), ["completed"])


async def test_capped_relay_does_not_override_operator_limit(tmp_path, monkeypatch):
    from super_agent.groups.dispatch import Dispatcher

    async def fanout(worker, t, result, tools):
        text = "@研究员 @审稿人 核对" if not t["detail"].get("source") else "完成"
        await worker.change(t, "completed", text=text, extra={"usage": {"input": 30, "output": 5}})

    monkeypatch.setattr(Dispatcher, "finish", fanout)
    cfg = Settings(data_dir=tmp_path, group_mode="on", run_max_replies=1, run_token_budget=500)
    async with running(cfg) as (_, c):
        g = await edit(c, await make(c), relay=True)
        p = await send(c, g, "核对")
        replies = await wait(c, g, p, ["completed"] * 2)
        blocked = next(r for r in replies if r.get("blocked"))
        url = "/workbench/posts/" + p["post_id"] + "/continue"
        r = await c.post(
            url,
            json={"request_id": key(), "revision": g["revision"], "operation_id": blocked["id"]},
        )
        assert r.status_code == 409
        budget = (await c.get(path(g) + "/posts")).json()["items"][0]["budget"]
        assert budget["policy"] == "capped" and budget["used"] == 1
        assert budget["tokens"] == 70 and budget["reserved"] == 0


async def test_item_plugin_restart_parallel_supplements_and_wrong_mount(tmp_path):
    """F09: a parked private execution survives restart without another assignee."""
    from test_plugins import bridge, configured, parked, scope, session_of

    cfg = configured(tmp_path, group_mode="on")
    async with running(cfg) as (app, c):
        group = await make(c, mode="mentions")
        p = await send(c, group, "只讨论")
        new = await post(
            c,
            "/workbench/posts/" + p["post_id"] + "/assign",
            revision=1,
            goal="演示 ppt-master",
            skill="ppt-master",
            member_id=group["members"][1]["id"],
        )
        job = await current(c, new["id"], {"waiting_user"})
        home = {"agent_id": job["agent"], "session_id": job["session"]}
        call, reply = await parked(app, home, "ppt_master_confirm", set())
        live = scope(home, call, reply)
        notes = ["核对标题", "核对版本"]
        await asyncio.gather(
            *(post(c, "/assistant/messages", **home, reply_to=job["run"], text=n) for n in notes)
        )
        row = (await c.get("/runs/" + job["run"])).json()
        assert all(any(line["text"] == n for line in row["dialogue"]) for n in notes)
        timeline = (await c.get(path(group) + "/posts")).text
        assert all(n not in timeline for n in notes)
    async with running(cfg) as (app, c):
        assert (await bridge(c, live, "confirm.view"))["ok"]
        job = await current(c, new["id"], {"waiting_user"})
        assert len(job["history"]) == 1
        session = await session_of(app, home)
        wid = session.config.workspace_id
        (marker,) = (cfg.data_dir / "workspaces" / wid / ".harness").iterdir()
        saved = marker.read_bytes()
        marker.write_text("wrong volume")
        with pytest.raises(RuntimeError, match="original volume"):
            await app.state.workspaces.get_workspace(
                session.user_id, job["agent"], job["session"], wid
            )
        marker.write_bytes(saved)
        assert (await bridge(c, live, "confirm.view"))["ok"]


async def test_summary_preserves_limitations(tmp_path, monkeypatch):
    import json

    from agentscope.message import TextBlock
    from test_core_runs import answer

    from super_agent.demo_model import DemoModel

    lengths = [1035, 1977, 4493]
    capture = []

    async def model(self, model_name, messages, **kwargs):
        data = json.loads(messages[-1].get_content_blocks("text")[0].text)
        if "evidence" in data:
            capture.extend(sorted(len(e["text"]) for e in data["evidence"]))
            assert all(e["text"].endswith("尚未实测") for e in data["evidence"])
            return answer(TextBlock(text="汇总"))
        return answer(TextBlock(text="甲" * (lengths.pop() - 4) + "尚未实测"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(group_mode="on", data_dir=tmp_path)) as (_app, c):
        g = await make(c, mode="all")
        p = await send(c, g, "请核查")
        await wait(c, g, p, ["completed"] * 3)
        mids = [m["id"] for m in g["members"]]
        (
            await c.post(
                "/workbench/posts/" + p["post_id"] + "/summary",
                json={"request_id": key(), "revision": 1, "member_id": mids[0], "required": mids},
            )
        ).raise_for_status()
        await wait(c, g, p, ["completed"] * 4)
        assert capture == [1035, 1977, 4493]


async def test_declined_peer_is_missing_for_strict_summary(tmp_path):

    async with running(Settings(group_mode="on", data_dir=tmp_path)) as (_, c):
        g = await edit(c, await make(c), relay=True)
        p = await send(c, g, "请教并拒绝")
        turns = await wait(c, g, p, ["completed"] * 3)
        declined = next(t for t in turns if t.get("decision") == "decline")
        body = {
            "request_id": key(),
            "revision": g["revision"],
            "member_id": g["members"][0]["id"],
            "required": [declined["member_id"]],
            "allow_missing": False,
        }
        plan = (
            (await c.post("/workbench/posts/" + p["post_id"] + "/summary", json=body))
            .raise_for_status()
            .json()
        )
        assert plan["state"] == "incomplete"
        view = (await c.get(path(g) + "/posts")).json()["items"][0]
        assert view["summaries"][0]["missing"] == {declined["member_id"]: "decline"}
        assert not view["summaries"][0]["selected"]
        assert view["summaries"][0]["responded"] == 1
        assert view["summaries"][0]["accepted"] == 0


async def test_proposal_needs_explicit_confirmation(tmp_path, monkeypatch):
    from agentscope.message import TextBlock
    from test_core_runs import answer, invoke, system_prompt

    from super_agent.demo_model import DemoModel

    jobs = []

    async def model(self, model_name, messages, **kwargs):
        if "group-discussion-v1" in system_prompt(messages):
            return answer(invoke("propose_execution", text="请核对样本"))
        from test_core_runs import receipts

        if not receipts(messages):
            return answer(invoke("read_source", source="input"))
        assert "selected-marker" in str(receipts(messages))
        assert "omitted-marker" not in str(messages)
        jobs.append(1)
        return answer(TextBlock(text="私有分析 [input] selected-marker"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(group_mode="on", multi_bot_mode="on", data_dir=tmp_path)) as (_, c):
        g = await make(c)
        for decline in (True, False):
            files = []
            for name in ("selected", "omitted"):
                f = await c.post(
                    path(g) + "/assets", files={"file": (name + ".md", (name + "-marker").encode())}
                )
                files.append(f.raise_for_status().json()["id"])
            p = await send(c, g, "讨论", files)
            (t,) = await wait(c, g, p, ["completed"])
            assert t["proposal"] == "pending" and not jobs
            url = "/workbench/posts/" + p["post_id"]
            data = {
                "revision": 1,
                "request_id": key(),
                "member_id": t["member_id"],
                "proposal_id": t["id"],
                "proposal_version": t["version"],
                "files": files[:1],
                "goal": t["text"],
            }
            if decline:
                await post(
                    c, url + "/proposals/" + t["id"] + "/decline", revision=1, version=t["version"]
                )
            else:
                r = (await c.post(url + "/assign", json=data)).raise_for_status().json()
                assert r == (await c.post(url + "/assign", json=data)).raise_for_status().json()
                item = await current(c, r["id"], {"succeeded"})
                assert not item["shared"] and jobs == [1]
                run = (await c.get("/runs/" + item["run"])).raise_for_status().json()
                assert run["attachments"] == ["selected.md"]
                assert "[input] selected-marker" in run["result"]["conclusion"]
                assert "私有分析" not in (await c.get(path(g) + "/posts")).text
            data["request_id"] = key()
            assert (await c.post(url + "/assign", json=data)).status_code == 409


async def test_small_summary_window_keeps_original_segments(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from agentscope.message import TextBlock
    from test_core_runs import answer

    from super_agent.context_meter import Route
    from super_agent.demo_model import DemoModel

    original = "开头证据" + "甲" * 2010 + "中间证据" + "乙" * 2300 + "尚未实测"

    async def model(self, model_name, messages, **kwargs):
        return answer(TextBlock(text=original))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    cfg = Settings(group_mode="on", data_dir=tmp_path)
    async with running(cfg) as (_, c):
        g = await make(c)
        p = await send(c, g, "总结")
        (t,) = await wait(c, g, p, ["completed"])
        url = "/workbench/posts/" + p["post_id"]
        monkeypatch.setattr(Route, "of", lambda *a: SimpleNamespace(cap=32))
        await post(
            c, url + "/summary", revision=1, member_id=t["member_id"], required=[t["member_id"]]
        )
        rows = await wait(c, g, p, ["completed"] * 2)
        text = next(r for r in rows if r.get("kind") == "summary")["text"]
        assert all(
            m in text for m in [t["id"], "开头证据", "中间证据", "尚未实测", "未生成综合判断"]
        )
    async with running(cfg) as (_, c):
        route = url + "/evidence/" + t["id"]
        assert (await c.get(route, params={"version": 1})).status_code == 409
        parts = [
            (await c.get(route, params={"version": t["version"], "offset": offset}))
            .raise_for_status()
            .json()
            for offset in (0, 4000)
        ]
        assert "".join(p["text"] for p in parts) == original


async def test_two_windows_original_offsets_and_stale_review(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    from agentscope.message import TextBlock
    from sqlalchemy import update
    from test_core_runs import answer

    from super_agent.context_meter import Route
    from super_agent.demo_model import DemoModel
    from super_agent.groups.store import turns as operations

    original = "开头证据" + "甲" * 2800 + "中间证据" + "乙" * 2800 + "尚未实测"
    seen = []
    markers = ("开头证据", "中间证据", "尚未实测")

    async def model(self, model_name, messages, **kwargs):
        data = json.loads(messages[-1].get_content_blocks("text")[0].text)
        if "evidence" not in data:
            return answer(TextBlock(text=original))
        (report,) = data["evidence"]
        seen.append(report)
        if len(seen) == 2:
            assert model_name == "demo-small"
        assert all(
            original[q["start"] : q["end"]] == q["text"] and marker in q["text"]
            for q, marker in zip(report["quotes"], markers, strict=True)
        )
        if len(seen) == 3:
            async with app.state.engine.begin() as conn:
                await conn.execute(
                    update(operations).filter_by(id=source["id"]).values(text="tampered")
                )
        return answer(TextBlock(text="引用 " + " ".join(markers)))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    cfg = Settings(group_mode="on", data_dir=tmp_path)
    async with running(cfg) as (app, c):
        g = await make(c)
        p = await send(c, g, "核查")
        (source,) = await wait(c, g, p, ["completed"])
        url = "/workbench/posts/" + p["post_id"]
        for i, size in enumerate((2900, 1700)):
            if i:
                g["members"][i]["model"]["model"] = "demo-small"
                g = await edit(c, g)
            monkeypatch.setattr(Route, "of", lambda *a, cap=size: SimpleNamespace(cap=cap))
            body = {
                "revision": g["revision"],
                "member_id": g["members"][i]["id"],
                "required": [source["member_id"]],
            }
            await asyncio.gather(*(post(c, url + "/summary", **body) for _ in range(3)))
            rows = await wait(c, g, p, ["completed"] * (i + 2))
            summary = next(
                t
                for t in rows
                if t.get("kind") == "summary" and t["member_id"] == body["member_id"]
            )
            assert summary["text"].startswith("引用 开头证据 中间证据 尚未实测")
            assert summary["omitted"][source["id"]] == seen[i]["omitted"]
        assert len(seen) == 2 and seen[0]["digest"] == seen[1]["digest"]
        assert len(seen[0]["quotes"][0]["text"]) > len(seen[1]["quotes"][0]["text"])
    async with running(cfg) as (app, c):
        route = url + "/evidence/" + source["id"]
        result = await c.get(route, params={"version": source["version"], "offset": 4000})
        assert result.json()["text"] == original[4000:]
        await post(
            c,
            url + "/summary",
            revision=g["revision"],
            member_id=g["members"][2]["id"],
            required=[source["member_id"]],
        )
        rows = await wait(c, g, p, ["completed"] * 3 + ["failed"])
        failed = next(t for t in rows if t["state"] == "failed")
        assert failed["error"] == "source_changed" and not failed["text"]
