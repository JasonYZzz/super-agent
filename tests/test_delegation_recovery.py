"""Transactional admission, correlated replies and restart of pending decisions."""

import asyncio

import pytest
from agentscope.message import TextBlock
from fastapi import HTTPException
from sqlalchemy import func, select
from test_core_runs import answer, assistant, invoke, receipts, send, system_prompt, wait
from test_groups import key
from test_service import running

from super_agent.delegations import service, store
from super_agent.demo_model import DemoModel
from super_agent.migrate import migrate
from super_agent.settings import Settings


async def member(c, name="Auditor"):
    return (
        (
            await c.post(
                "/agent/",
                json={
                    "name": name,
                    "system_prompt": "InspectionRole",
                    "chat_config": {
                        "invite_config": {"invitable": True, "invite_description": name}
                    },
                },
            )
        )
        .raise_for_status()
        .json()["agent_id"]
    )


async def until(c, rid, predicate):
    async with asyncio.timeout(22):
        while True:
            row = (await c.get("/runs/" + rid)).raise_for_status().json()
            if predicate(row):
                return row
            assert row["state"] not in {"failed", "waiting_reconciliation", "canceled"}, row
            await asyncio.sleep(0.075)


async def test_twenty_replays_out_of_order_partial_restart(tmp_path, monkeypatch):
    cfg = Settings(data_dir=tmp_path, multi_bot_mode="on")
    gate = asyncio.Event()
    started = asyncio.Event()
    slow = asyncio.Event()
    seen = []

    async def model(self, model_name, messages, **kwargs):
        prompt = system_prompt(messages)
        if "InspectionRole" in prompt:
            if any(b.name == "report_work" for b in receipts(messages)):
                return answer(TextBlock(text="已登记"))
            if "first-inspection" in prompt:
                await slow.wait()
                seen.append(1)
                return answer(
                    invoke("report_work", decision="answer", text="证据甲", limitations="待复查")
                )
            seen.append(2)
            return answer(invoke("report_work", decision="decline", text="没有项目权限"))
        started.set()
        await gate.wait()
        return answer(TextBlock(text="受限交付"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(cfg) as (app, c):
        h = await assistant(c)
        aid = await member(c)
        rid = (await send(c, h, key(), "分别核对两项"))["id"]
        url = "/runs/" + rid + "/delegations"
        await asyncio.wait_for(started.wait(), 5)
        row = (await c.get("/runs/" + rid)).json()
        body = {
            "request_id": key(),
            "version": row["version"],
            "tasks": [
                {"agent_id": aid, "goal": "first-inspection"},
                {"agent_id": aid, "goal": "second-inspection"},
            ],
        }
        try:
            original = service.enqueue

            async def fail(*args):
                await original(*args)
                raise HTTPException(409, "injected")

            with monkeypatch.context() as mp:
                mp.setattr(service, "enqueue", fail)
                assert (await c.post(url, json=body)).status_code == 409
            async with app.state.engine.connect() as conn:
                assert not await conn.scalar(select(func.count()).select_from(store.attempts))
            results = await asyncio.gather(*(c.post(url, json=body) for _ in range(20)))
            assert len({r.raise_for_status().text for r in results}) == 1
            assert (await c.post(url, json={**body, "tasks": body["tasks"][:1]})).status_code == 409
            async with app.state.engine.connect() as conn:
                assert await conn.scalar(select(func.count()).select_from(store.attempts)) == 2
                assert await conn.scalar(select(func.count()).select_from(store.plans)) == 1
            gate.set()
            row = await until(c, rid, lambda x: x["collaboration"]["responded"] == 1)
            assert row["collaboration"]["steps"][1]["state"] == "decline"
            assert row["collaboration"]["accepted"] == 0
        finally:
            gate.set()
            slow.set()
        row = await wait(c, rid, {"waiting_user"})
        assert seen == [2, 1]
        plan = row["collaboration"]
        assert plan["accepted"] == 1 and plan["responded"] == 2
        assert plan["phase"] == "decision"
        assert len({s["session_id"] for s in plan["steps"]}) == 2
    await migrate(cfg)
    await migrate(cfg)
    async with running(cfg) as (app, c):
        for step, expected in zip(plan["steps"], ["证据甲", "没有项目权限"], strict=True):
            response = await c.get(url + "/" + step["id"] + "/reports/1")
            assert response.raise_for_status().json()["text"] == expected
        decision = "/runs/" + rid + "/reviews/" + plan["review_id"] + "/decision"
        cmd = {
            "version": row["version"],
            "request_id": key(),
            "action": "accept_partial",
            "reason": "仅使用甲",
        }
        assert (await c.post(decision, json={**cmd, "version": 1})).status_code == 409
        (await c.post(decision, json=cmd)).raise_for_status()
        row = await wait(c, rid, {"succeeded"})
        assert row["result"]["quality"] == "partial"
        audit = (await c.get("/runs/" + rid + "/collaboration/audit")).raise_for_status().json()
        assert len(audit["receipts"]) == len(audit["attempts"]) == 2
        assert {e["step"] for e in audit["events"] if e["state"] == "succeeded"} == {
            step["id"] for step in plan["steps"]
        }
        assert {r["decision"] for r in audit["receipts"]} == {"decline", "answer"}
        assert audit["reviews"][0]["publication"]
        assert audit["revisions"][-1]["action"] == "accept_partial"
        assert "证据甲" not in str(audit) and "credential" not in str(audit)
        assert row["result"]["missing"][0]["id"] == plan["steps"][1]["id"]
        async with app.state.engine.connect() as conn:
            assert await store.ready(conn)
            assert await conn.scalar(select(func.count()).select_from(store.reviews)) == 1


@pytest.mark.parametrize("mode", ["off", "observe", "drain"])
async def test_modes_no_new_work(tmp_path, mode):
    async with running(Settings(data_dir=tmp_path, multi_bot_mode=mode)) as (_, c):
        row = await send(c, await assistant(c), key(), "hello")
        caps = (await c.get("/workbench/capabilities")).json()["multi_bot"]
        assert not caps["write"]
        r = await c.post(
            "/runs/" + row["id"] + "/delegations",
            json={
                "request_id": key(),
                "version": row["version"],
                "tasks": [{"agent_id": "x", "goal": "check"}],
            },
        )
        assert r.status_code == 403


@pytest.mark.parametrize("operation", ["cancel", "reassign", "revoke"])
async def test_attempt_fencing_and_approval_cancel(tmp_path, monkeypatch, operation):
    cfg = Settings(data_dir=tmp_path, multi_bot_mode="on", group_mode="on")
    seen = []

    async def model(self, model_name, messages, **kwargs):
        prompt = system_prompt(messages)
        if "InspectionRole" in prompt:
            if not any(r.name == "report_work" for r in receipts(messages)):
                seen.append(1)
                return answer(
                    invoke(
                        "report_work",
                        decision="decline" if len(seen) == 1 else "answer",
                        text="declined" if len(seen) == 1 else "answered",
                    )
                )
        elif not any(
            r.name == "delegate_work" for r in receipts(messages)
        ) and "answered" not in str(messages):
            return answer(
                invoke(
                    "delegate_work",
                    tasks=[
                        {
                            "agent_id": aid,
                            "goal": "first",
                            "requires_approval": operation != "reassign",
                        }
                    ],
                )
            )
        return answer(TextBlock(text="交付"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(cfg) as (_, c):
        h = await assistant(c)
        aid = await member(c)
        other = await member(c, "Second")
        rid = (await send(c, h, key(), "委托"))["id"]
        root = "/runs/" + rid
        row = await wait(c, rid, {"waiting_user"})
        s = row["collaboration"]["steps"][0]
        action = root + "/delegations/" + s["id"] + "/actions"
        command = {"version": row["version"], "request_id": key(), "reason": "确认"}
        if operation == "cancel":
            assert not seen
            (
                await c.post(
                    root + "/cancel", json={"version": row["version"], "request_id": key()}
                )
            ).raise_for_status()
            final = await wait(c, rid, {"canceled"})
            assert final["collaboration"]["steps"][0]["state"] == "canceled"
            assert (await c.post(action, json={**command, "action": "approve"})).status_code == 409
            assert not seen
        elif operation == "reassign":
            assert seen == [1]
            (
                await c.post(action, json={**command, "action": "reassign", "agent_id": other})
            ).raise_for_status()
            final = await wait(c, rid, {"succeeded"})
            latest = final["collaboration"]["steps"][0]
            assert latest["agent_id"] == other and latest["attempt"] == 2
            assert final["collaboration"]["accepted"] == 1 and seen == [1, 1]
            report = root + "/delegations/" + s["id"] + "/reports/"
            assert (await c.get(report + "1")).json()["text"] == "declined"
            assert (await c.get(report + "2")).json()["text"] == "answered"
        else:
            (
                await c.post("/workbench/bot-pause", json={"request_id": key(), "paused": True})
            ).raise_for_status()
            assert (await c.post(action, json={**command, "action": "approve"})).status_code == 409
            stopped = await until(c, rid, lambda x: x["collaboration"]["phase"] == "decision")
            assert not seen and stopped["collaboration"]["steps"][0]["state"] == "revoked"


@pytest.mark.parametrize("decline", [True, False])
async def test_multiple_receipts_never_replaced_by_late_ack(tmp_path, monkeypatch, decline):
    leader_turns = []
    first = "第一份" + "甲" * 4480 + "尚未实测"

    async def model(self, model_name, messages, **kwargs):
        prompt = system_prompt(messages)
        if "InspectionRole" in prompt:
            if any(r.name == "report_work" for r in receipts(messages)):
                return answer(TextBlock(text="收到"))
            text = "没有权限" if decline else first if "work-one" in prompt else "第二份"
            return answer(
                invoke("report_work", decision="decline" if decline else "answer", text=text)
            )
        leader_turns.append(str(messages))
        if len(leader_turns) == 1:
            return answer(invoke("delegate_work", tasks=tasks))
        return answer(TextBlock(text="复核"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path, multi_bot_mode="on")) as (_, c):
        h = await assistant(c)
        ids = [await member(c, name) for name in ("One", "Two", "Three")]
        tasks = [
            {"agent_id": aid, "goal": "work-" + title}
            for aid, title in zip(ids if decline else [ids[0]] * 2, ("one", "two", "three"))
        ]
        rid = (await send(c, h, key(), "验证多份回执"))["id"]
        row = await wait(c, rid, {"waiting_user" if decline else "succeeded"})
        plan = row["collaboration"]
        assert plan["responded"] == len(tasks)
        if decline:
            assert plan["phase"] == "decision" and not row["result"]
            assert plan["accepted"] == 0 and len(leader_turns) == 2
            assert all(s["reason"] == "没有权限" for s in plan["steps"])
        else:
            assert plan["accepted"] == 2
            assert first in leader_turns[-1] and "第二份" in leader_turns[-1]
            step = plan["steps"][0]
            url = f"/runs/{rid}/delegations/{step['id']}/reports/1"
            pages = [
                (await c.get(url, params={"offset": pos})).raise_for_status().json()
                for pos in (0, 4000)
            ]
            assert "".join(page["text"] for page in pages) == first
            assert {page["digest"] for page in pages} == {step["digest"]}


async def test_cancel_stops_siblings_while_member_requires_reconciliation(tmp_path, monkeypatch):
    cfg = Settings(data_dir=tmp_path, multi_bot_mode="on")
    written = []

    async def model(self, model_name, messages, **kwargs):
        if "InspectionRole" in system_prompt(messages):
            written.append("effect")
            return answer(TextBlock(text="回执未知"))
        if not any(r.name == "delegate_work" for r in receipts(messages)):
            return answer(invoke("delegate_work", tasks=tasks))
        return answer(TextBlock(text="已分派"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(cfg) as (app, c):
        runs = type(app.state.core_runs.store)
        original = runs.move

        async def unknown(instance, row, state, detail, **kwargs):
            if row["data"].get("delegation") and state == "succeeded":
                return await original(
                    instance, row, "waiting_reconciliation", "模拟外部写入后回执丢失"
                )
            return await original(instance, row, state, detail, **kwargs)

        monkeypatch.setattr(runs, "move", unknown)
        h = await assistant(c)
        tasks = [
            {"agent_id": await member(c, "write"), "goal": "effect"},
            {"agent_id": await member(c, "wait"), "goal": "later", "requires_approval": True},
        ]
        rid = (await send(c, h, key(), "核查"))["id"]
        root = "/runs/" + rid
        row = await until(
            c,
            rid,
            lambda r: (
                r.get("collaboration", {}).get("steps", [{}])[0].get("state")
                == "waiting_reconciliation"
            ),
        )
        first, second = row["collaboration"]["steps"]
        url = root + "/delegations/" + first["id"] + "/actions"
        child_url = "/runs/" + first["run_id"]
        child = (await c.get(child_url)).raise_for_status().json()
        for action in ("cancel", "retry", "recheck"):
            assert (
                await c.post(
                    child_url + "/" + action,
                    json={"request_id": key(), "version": child["version"]},
                )
            ).status_code == 409
        (
            await c.post(root + "/cancel", json={"request_id": key(), "version": row["version"]})
        ).raise_for_status()
        row = await until(c, rid, lambda r: r["collaboration"]["steps"][1]["state"] == "canceled")
        assert row["state"] == "canceling" and not row["collaboration"]["steps"][1].get(
            "approval_pending"
        )
        late = root + "/delegations/" + second["id"] + "/actions"
        body = {"request_id": key(), "version": row["version"], "reason": "offline-ledger-007"}
        assert (await c.post(late, json={**body, "action": "approve"})).status_code == 409
    async with running(cfg) as (_, c):
        cmd = {**body, "action": "reconcile"}
        accepted = (await c.post(url, json=cmd)).raise_for_status().json()
        final = await wait(c, rid, {"canceled"})
        assert accepted == (await c.post(url, json=cmd)).raise_for_status().json()
        assert written == ["effect"] and not final["result"]
        audit = (await c.get(root + "/collaboration/audit")).raise_for_status().json()
        assert audit["revisions"][-1]["outcome"] == "close_without_replay"
        assert not audit["reviews"] and "offline-ledger-007" not in str(audit)


async def test_observe_does_not_dispatch_and_drain_resumes_admitted_steps(tmp_path, monkeypatch):
    cfg = Settings(data_dir=tmp_path, multi_bot_mode="on")
    seen = []

    async def model(self, model_name, messages, **kwargs):
        if "InspectionRole" in system_prompt(messages):
            if not any(r.name == "report_work" for r in receipts(messages)):
                seen.append(1)
                return answer(invoke("report_work", decision="answer", text="complete"))
        elif not any(
            r.name == "delegate_work" for r in receipts(messages)
        ) and "complete" not in str(messages):
            return answer(invoke("delegate_work", tasks=tasks))
        return answer(TextBlock(text="已核对"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(cfg) as (_, c):
        h = await assistant(c)
        tasks = [{"agent_id": await member(c), "goal": "check", "requires_approval": True}]
        rid = (await send(c, h, key(), "委托"))["id"]
        root = "/runs/" + rid
        row = await wait(c, rid, {"waiting_user"})
        step = row["collaboration"]["steps"][0]
        action = root + "/delegations/" + step["id"] + "/actions"
        body = {
            "request_id": key(),
            "version": row["version"],
            "reason": "同意",
            "action": "approve",
        }
    for mode in ("observe", "off"):
        async with running(cfg.model_copy(update={"multi_bot_mode": mode})) as (app, c):
            core = app.state.core_runs
            await core.tick(await core.store.one(id=rid))
            view = (await c.get(root + "/collaboration")).raise_for_status().json()
            if mode == "observe":
                assert view["observation"]["candidate"] == "blocked"
            assert (await c.post(action, json=body)).status_code == 403
            assert not seen and (await c.get(root)).json() == row
    async with running(cfg.model_copy(update={"multi_bot_mode": "drain"})) as (_, c):
        (await c.post(action, json=body)).raise_for_status()
        assert (await wait(c, rid, {"succeeded"}))["collaboration"]["accepted"] == 1
        assert seen == [1]


async def test_mixed_results_supplement_and_reassignment(tmp_path, monkeypatch):
    visits = {"role-alpha": 0, "role-beta": 0, "role-gamma": 0}
    reviews = []
    calls = []

    async def model(self, model_name, messages, **kwargs):
        prompt = system_prompt(messages)
        if "InspectionRole" in prompt:
            if any(r.name == "report_work" for r in receipts(messages)):
                return answer(TextBlock(text="已提交"))
            role = next(k for k in visits if k in prompt)
            visits[role] += 1
            if role == "role-alpha" and visits[role] == 1:
                return answer(invoke("report_work", decision="decline", text="没有权限"))
            if role == "role-beta" and visits[role] == 1:
                return answer(TextBlock(text="正在查"))
            if role == "role-beta":
                assert "补充标记" in prompt
            return answer(invoke("report_work", decision="answer", text="valid-" + role))
        calls.append(1)
        if len(calls) == 1:
            return answer(invoke("delegate_work", tasks=tasks))
        if "valid-role-gamma" in str(messages):
            reviews.append(str(messages))
        return answer(TextBlock(text="复核"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path, multi_bot_mode="on")) as (_, c):
        h = await assistant(c)
        tasks = [{"agent_id": await member(c, k), "goal": k} for k in visits]
        other = await member(c, "replacement")
        rid = (await send(c, h, key(), "分别核对三项"))["id"]
        root = "/runs/" + rid
        row = await wait(c, rid, {"waiting_user"})
        plan = row["collaboration"]
        a, b, kept = plan["steps"]
        assert [a["state"], b["state"], kept["state"]] == ["decline", "insufficient", "accepted"]
        assert plan["accepted"] == 1 and not reviews
        stale = {
            "request_id": key(),
            "version": row["version"],
            "action": "accept_partial",
            "reason": "stale",
        }
        for step, action in [(a, "reassign"), (b, "supplement")]:
            url = root + "/delegations/" + step["id"] + "/actions"
            cmd = {
                "request_id": key(),
                "version": row["version"],
                "action": action,
                "reason": "补充标记",
            }
            if action == "reassign":
                cmd.update(agent_id=other)
            changed = (await c.post(url, json=cmd)).raise_for_status().json()
            assert changed == (await c.post(url, json=cmd)).raise_for_status().json()
            if action == "reassign":
                row = await wait(c, rid, {"waiting_user"})
                assert row["collaboration"]["accepted"] == 2
                assert (
                    await c.post(root + "/reviews/" + plan["review_id"] + "/decision", json=stale)
                ).status_code == 409
        final = await wait(c, rid, {"succeeded"})
        x, y, z = final["collaboration"]["steps"]
        assert x["attempt"] == y["attempt"] == 2 and x["agent_id"] == other
        assert z["run_id"] == kept["run_id"] and z["digest"] == kept["digest"]
        assert visits == {"role-alpha": 2, "role-beta": 2, "role-gamma": 1}
        assert len(reviews) == 1 and all("valid-" + k in reviews[0] for k in visits)
        assert "没有权限" not in reviews[0]
