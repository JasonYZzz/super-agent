"""Replay the three staggered requests with a controllable deadline clock."""

import asyncio
import os
import time

from agentscope.message import TextBlock
from test_core_runs import answer, assistant, invoke, receipts, send, system_prompt, wait
from test_delegation_recovery import member, until
from test_groups import key
from test_service import running

from super_agent.delegations import scheduler, service
from super_agent.demo_model import DemoModel
from super_agent.settings import Settings


async def test_staggered_review(tmp_path, monkeypatch):
    realtime = os.environ.get("MULTI_BOT_REALTIME") == "1"
    elapsed = 0
    epoch = time.time()
    gates = {role: asyncio.Event() for role in ("alpha", "bravo", "charlie")}
    entered = {role: asyncio.Event() for role in gates}
    leader = asyncio.Event()
    release = asyncio.Event()
    reviews = []

    async def model(self, model_name, messages, **kwargs):
        prompt = system_prompt(messages)
        if "InspectionRole" in prompt:
            role = next(role for role in gates if "inspect-" + role in prompt)
            entered[role].set()
            await gates[role].wait()
            if not any(r.name == "report_work" for r in receipts(messages)):
                return answer(invoke("report_work", decision="answer", text="verified-" + role))
            return answer(TextBlock(text="done"))
        if not leader.is_set():
            leader.set()
            await release.wait()
            return answer(TextBlock(text="waiting"))
        reviews.append(str(messages))
        return answer(TextBlock(text="reviewed"))

    async def advance(seconds):
        nonlocal elapsed
        if realtime:
            await asyncio.sleep(max(0, epoch + seconds - time.time()))
        elapsed = seconds
        print("checkpoint", seconds, round(time.time() - epoch, 2), flush=True)

    monkeypatch.setattr(DemoModel, "_call_api", model)
    if not realtime:
        monkeypatch.setattr(service, "deadline_now", lambda: epoch + elapsed)
        monkeypatch.setattr(scheduler, "deadline_now", lambda: epoch + elapsed)

    async with running(Settings(data_dir=tmp_path, multi_bot_mode="on")) as (_, c):
        h = await assistant(c)
        ids = {role: await member(c, role) for role in gates}
        rid = (await send(c, h, key(), "按批次检查"))["id"]
        root = "/runs/" + rid
        await asyncio.wait_for(leader.wait(), 10)

        async def submit(role):
            row = (await c.get(root)).raise_for_status().json()
            body = {
                "request_id": key(),
                "version": row["version"],
                "tasks": [
                    {
                        "agent_id": ids[role],
                        "goal": "inspect-" + role,
                        "requires_approval": role == "alpha",
                        "timeout": 900,
                    }
                ],
            }
            (await c.post(root + "/delegations", json=body)).raise_for_status()

        try:
            epoch = time.time()
            await advance(0)
            await submit("alpha")
            await advance(1)
            await submit("bravo")
            release.set()
            await asyncio.wait_for(entered["bravo"].wait(), 15)
            row = await wait(c, rid, {"waiting_user"})
            step = row["collaboration"]["steps"][0]
            assert step["approval_pending"] and not entered["alpha"].is_set()
            await advance(60)
            assert not (await c.get(root)).json()["result"] and not reviews
            await advance(74)
            url = root + "/delegations/" + step["id"] + "/actions"
            cmd = {
                "request_id": key(),
                "version": row["version"],
                "action": "approve",
                "reason": "继续",
            }
            (await c.post(url, json=cmd)).raise_for_status()
            await asyncio.wait_for(entered["alpha"].wait(), 15)
            for index, (role, second) in enumerate(zip(gates, (83, 187, 782)), 1):
                if index == 2:
                    await advance(104)
                    await submit("charlie")
                    await asyncio.wait_for(entered["charlie"].wait(), 15)
                await advance(second)
                before = (await c.get(root)).raise_for_status().json()
                assert not before["result"] and not reviews
                assert before["collaboration"]["accepted"] == index - 1
                gates[role].set()
                await until(c, rid, lambda r, count=index: r["collaboration"]["accepted"] == count)
            final = await wait(c, rid, {"succeeded"})
            assert len(reviews) == 1 and all("verified-" + role in reviews[0] for role in gates)
            assert final["result"]["conclusion"] == "reviewed"
            if realtime:
                assert time.time() - epoch >= 782
        finally:
            release.set()
            for gate in gates.values():
                gate.set()


def test_deadline_clock_is_stable_across_observations(monkeypatch):
    stamp = 10
    monkeypatch.setattr(service, "deadline_now", lambda: stamp)
    step = {"queue_timeout": 60, "approval_timeout": 180, "timeout": 900, "state": "pending"}
    service.set_deadline(step, "queue")
    assert step["deadline"] == 70
    stamp = 40
    service.set_deadline(step, "queue")
    assert step["deadline"] == 70
    service.set_deadline(step, "approval")
    assert step["deadline"] == 220
    assert scheduler.followup(step, 221) == "overdue"
    stamp = 250
    service.set_deadline(step, "reply")
    assert step["deadline"] == 1150
    assert scheduler.followup(step, 782) is None


async def test_expired_approval_and_unrelated_result(tmp_path, monkeypatch):
    stamp = time.time()
    monkeypatch.setattr(service, "deadline_now", lambda: stamp)
    monkeypatch.setattr(scheduler, "deadline_now", lambda: stamp)
    seen = []

    async def model(self, model_name, messages, **kwargs):
        prompt = system_prompt(messages)
        if "InspectionRole" in prompt:
            if not any(r.name == "report_work" for r in receipts(messages)):
                role = "waiting" if "approval-step" in prompt else "other"
                seen.append(role)
                return answer(invoke("report_work", decision="answer", text="receipt-" + role))
        elif not any(
            r.name == "delegate_work" for r in receipts(messages)
        ) and "receipt-other" not in str(messages):
            return answer(invoke("delegate_work", tasks=tasks))
        return answer(TextBlock(text="完成"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path, multi_bot_mode="on")) as (_, c):
        h = await assistant(c)
        tasks = [
            {
                "agent_id": await member(c, "waiting"),
                "goal": "approval-step",
                "approval_timeout": 60,
                "requires_approval": True,
            },
            {"agent_id": await member(c, "other"), "goal": "free-step"},
        ]
        rid = (await send(c, h, key(), "分别核对"))["id"]
        root = "/runs/" + rid
        row = await until(c, rid, lambda r: r.get("collaboration", {}).get("accepted") == 1)
        plan = row["collaboration"]
        assert seen == ["other"] and plan["steps"][0]["approval_pending"]
        url = root + "/delegations/" + plan["steps"][0]["id"] + "/actions"
        stamp += 61
        row = await until(c, rid, lambda r: r["collaboration"]["steps"][0].get("overdue"))
        assert not row["result"]
        body = {"reason": "继续", "version": row["version"], "request_id": key()}
        assert (await c.post(url, json={**body, "action": "approve"})).status_code == 409
        (await c.post(url, json={**body, "action": "extend", "seconds": 120})).raise_for_status()
        row = await wait(c, rid, {"waiting_user"})
        assert row["collaboration"]["steps"][0]["deadline"] == stamp + 120
        body.update(version=row["version"], request_id=key())
        (await c.post(url, json={**body, "action": "approve"})).raise_for_status()
        final = await wait(c, rid, {"succeeded"})
        assert seen == ["other", "waiting"] and final["collaboration"]["accepted"] == 2
