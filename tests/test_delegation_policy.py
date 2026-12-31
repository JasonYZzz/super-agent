"""Approval and prerequisite constraints for explicit multi-step work."""

import asyncio

import pytest
from agentscope.message import TextBlock
from pydantic import ValidationError
from test_core_runs import answer, assistant, invoke, receipts, send, system_prompt, wait
from test_delegation_recovery import member
from test_groups import key
from test_service import running

from super_agent.delegations.protocol import Batch
from super_agent.demo_model import DemoModel
from super_agent.settings import Settings


def test_cycle_duplicate_and_unknown_dependency():
    base = {"agent_id": "x", "goal": "check", "label": "A"}
    for second in (
        base,
        {**base, "label": "B", "depends_on": ["B"]},
        {**base, "label": "B", "depends_on": ["C"]},
    ):
        with pytest.raises(ValidationError):
            Batch(tasks=[base, second])


async def test_dependency_stage_approval_and_notification(tmp_path, monkeypatch):
    cfg = Settings(data_dir=tmp_path, multi_bot_mode="on", multi_bot_root_timeout=7200)
    seen = []

    async def model(self, model_name, messages, **kwargs):
        prompt = system_prompt(messages)
        if "InspectionRole" in prompt:
            if not any(r.name == "report_work" for r in receipts(messages)):
                stage = "after" if "fix-stage" in prompt else "before"
                if stage == "after":
                    assert "verified-baseline" in prompt
                seen.append(stage)
                return answer(invoke("report_work", decision="answer", text="verified-baseline"))
        elif not any(
            r.name == "delegate_work" for r in receipts(messages)
        ) and "verified-baseline" not in str(messages):
            return answer(
                invoke(
                    "delegate_work",
                    tasks=[
                        {"agent_id": aid, "goal": "inspect", "label": "base"},
                        {
                            "agent_id": aid,
                            "goal": "fix-stage",
                            "depends_on": ["base"],
                            "requires_approval": True,
                        },
                        {"agent_id": aid, "goal": "notification", "intent": "notice"},
                    ],
                )
            )
        return answer(TextBlock(text="complete"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(cfg) as (_, c):
        h = await assistant(c)
        aid = await member(c)
        rid = (await send(c, h, key(), "先检查"))["id"]
        row = await wait(c, rid, {"waiting_user"})
        assert row["reason"] == "members" and seen == ["before"]
        plan = row["collaboration"]
        assert plan["required"] == 2
        assert plan["steps"][1]["approval_pending"]
        assert plan["steps"][2]["state"] == "notified"
        notices = (await c.get("/workbench/bots/" + aid + "/notices")).raise_for_status().json()
        assert len(notices) == 1 and notices[0]["text"] == "notification"
        url = "/runs/" + rid + "/delegations/" + plan["steps"][1]["id"] + "/actions"
        assert plan["root_deadline"] and plan["steps"][1]["deadline_kind"] == "approval"
        command = {
            "request_id": key(),
            "action": "remind",
            "reason": "请核对",
            "version": row["version"],
        }
        sent = (await c.post(url, json=command)).raise_for_status().json()
        assert sent == (await c.post(url, json=command)).raise_for_status().json()
        assert sent["collaboration"]["steps"][1]["approval_pending"]
        notices = (await c.get("/workbench/bots/" + aid + "/notices")).raise_for_status().json()
        assert [n["text"] for n in notices] == ["请核对", "notification"]
        row = await wait(c, rid, {"waiting_user"})
        assert (
            await c.post(url, json={**command, "request_id": key(), "version": row["version"]})
        ).status_code == 429
        body = {"action": "approve", "reason": "同意", "version": row["version"]}
        pair = await asyncio.gather(
            *(c.post(url, json={**body, "request_id": key()}) for _ in range(2))
        )
        assert sorted(r.status_code for r in pair) == [200, 409]
        final = await wait(c, rid, {"succeeded"})
        assert seen == ["before", "after"]
        assert final["collaboration"]["accepted"] == 2


async def test_conflicting_reports_require_owner_decision(tmp_path, monkeypatch):
    reviews = []
    calls = []

    async def model(self, model_name, messages, **kwargs):
        prompt = system_prompt(messages)
        if "InspectionRole" in prompt:
            if any(r.name == "report_work" for r in receipts(messages)):
                return answer(TextBlock(text="done"))
            claim = "通过" if "check-one" in prompt else "阻塞"
            return answer(
                invoke("report_work", decision="answer", text=claim, findings={"回归": claim})
            )
        calls.append(1)
        if len(calls) == 1:
            return answer(invoke("delegate_work", tasks=tasks))
        if "owner_resolution" in str(messages):
            reviews.append(str(messages))
        return answer(TextBlock(text="复核"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path, multi_bot_mode="on")) as (_, c):
        h = await assistant(c)
        tasks = [{"agent_id": await member(c, x), "goal": "check-" + x} for x in ("one", "two")]
        rid = (await send(c, h, key(), "交叉检查"))["id"]
        row = await wait(c, rid, {"waiting_user"})
        plan = row["collaboration"]
        assert not row["result"] and plan["accepted"] == 2 and not reviews
        assert {claim["value"] for claim in plan["conflicts"]["回归"]} == {"通过", "阻塞"}
        url = f"/runs/{rid}/reviews/{plan['review_id']}/decision"
        cmd = {"reason": "按阻塞处理，保留双方证据", "version": row["version"], "request_id": key()}
        assert (await c.post(url, json={**cmd, "action": "accept_partial"})).status_code == 409
        cmd["action"] = "resolve"
        a, b = await asyncio.gather(c.post(url, json=cmd), c.post(url, json=cmd))
        assert a.raise_for_status().json() == b.raise_for_status().json()
        final = await wait(c, rid, {"succeeded"})
        assert final["collaboration"]["resolution"]["reason"] == cmd["reason"]
        assert len(reviews) == 1 and cmd["reason"] in reviews[0]
        audit = (await c.get(f"/runs/{rid}/collaboration/audit")).json()
        assert len(audit["receipts"]) == 2 and len(audit["reviews"]) == 1
        assert len(audit["calls"]) == 4
        usage = final["collaboration"]["root_usage"]
        assert usage["cost"] is None
        if usage["total_tokens"] is not None:
            assert (
                usage["total_tokens"] == final["tokens"] + final["collaboration"]["member_tokens"]
            )
        assert audit["reviews"][0]["publication"]["resolution"]


@pytest.mark.parametrize("calls,tokens", [(1, 0), (0, 32000)])
async def test_single_remaining_member_call(tmp_path, monkeypatch, calls, tokens):
    cfg = Settings(
        data_dir=tmp_path,
        multi_bot_mode="on",
        multi_bot_member_calls=calls,
        multi_bot_member_tokens=tokens,
    )
    called = []

    async def model(self, model_name, messages, **kwargs):
        if "InspectionRole" in system_prompt(messages):
            called.append(1)
            response = answer(TextBlock(text="仅进度"))
            if tokens:
                response.usage = None
            return response
        if not any(r.name == "delegate_work" for r in receipts(messages)):
            return answer(invoke("delegate_work", tasks=tasks))
        return answer(TextBlock(text="已分派"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(cfg) as (app, c):
        h = await assistant(c)
        tasks = [{"agent_id": await member(c, x), "goal": x} for x in ("A", "B", "C")]
        rid = (await send(c, h, key(), "仅剩一次"))["id"]
        row = await wait(c, rid, {"waiting_user"})
        assert called == [1] and row["result"] is None
        plan = row["collaboration"]
        assert plan["member_call_limit"] == calls and not plan["accepted"]
        assert plan["member_token_limit"] == tokens
        if tokens:
            assert plan["member_usage"]["held_tokens"] == tokens
            assert plan["member_usage"]["unknown"] == 1
            assert plan["member_usage"]["tokens"] == 0
        assert plan["phase"] == "decision"
        audit = (await c.get(f"/runs/{rid}/collaboration/audit")).json()
        assert len(audit["calls"]) == 1
        call = audit["calls"][0]
        assert call["state"] in {"unknown", "settled"}
        assert plan["member_usage"][call["state"]] == 1
        assert plan["member_usage"]["cost"] is None
        if call["state"] == "unknown":
            assert plan["member_tokens"] is None
        from types import SimpleNamespace

        from super_agent.delegations import meter

        child = await app.state.core_runs.store.one(id=call["child"])
        replay = SimpleNamespace(input_tokens=100, output_tokens=10, cache_input_tokens=80)
        assert not await meter.settle(app.state.engine, child, call["id"], replay, 0.1)
        again = (await c.get(f"/runs/{rid}/collaboration/audit")).json()
        assert again["calls"] == [call]


def test_unknown_charges_and_retry_costs_are_not_doubled():
    from super_agent.delegations.protocol import progress

    usage = {"tokens": 100, "settled": 2, "unknown": 0, "reserved": 0}
    plan = {
        "steps": [{"intent": "question", "state": "accepted", "tokens": 70}],
        "version": 2,
        "phase": "reviewing",
        "past_tokens": 30,
        "member_usage": usage,
    }
    leader = {"tokens": 25}
    assert progress(plan, leader)["root_usage"]["total_tokens"] == 125
    for status in ("unknown", "reserved"):
        usage[status] = 1
        view = progress(plan, leader)
        assert view["root_usage"]["total_tokens"] is view["member_tokens"] is None
        usage[status] = 0
    assert progress(plan, {**leader, "unmetered": True})["root_usage"]["total_tokens"] is None


async def test_explicit_ceiling_cannot_open_an_unbounded_child(tmp_path, monkeypatch):
    cfg = Settings(data_dir=tmp_path, multi_bot_mode="on", run_token_budget=50000)
    started, gate = asyncio.Event(), asyncio.Event()

    async def model(self, model_name, messages, **kwargs):
        from test_core_runs import offered

        assert "delegate_work" not in {t["name"] for t in offered(kwargs)}
        started.set()
        await gate.wait()
        return answer(TextBlock(text="done"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(cfg) as (_, c):
        h = await assistant(c)
        aid = await member(c, "limited")
        rid = (await send(c, h, key(), "有显式上限"))["id"]
        try:
            await asyncio.wait_for(started.wait(), 10)
            root = "/runs/" + rid
            row = (await c.get(root)).json()
            rejected = await c.post(
                root + "/delegations",
                json={
                    "version": row["version"],
                    "request_id": key(),
                    "tasks": [{"agent_id": aid, "goal": "outside"}],
                },
            )
            assert rejected.status_code == 409 and "自主模式" in rejected.text
            assert not (await c.get(root + "/collaboration/audit")).json()["attempts"]
        finally:
            gate.set()
        await wait(c, rid, {"succeeded"})


async def test_cached_member_tokens_and_provider_fee(tmp_path, monkeypatch):
    cfg = Settings(
        data_dir=tmp_path,
        multi_bot_mode="on",
        multi_bot_member_tokens=32038,
        run_cache_weight=0.1,
    )

    async def model(self, model_name, messages, **kwargs):
        if "InspectionRole" in system_prompt(messages):
            block = (
                TextBlock(text="done")
                if any(r.name == "report_work" for r in receipts(messages))
                else invoke("report_work", decision="answer", text="检查完毕")
            )
            result = answer(block)
            result.usage.input_tokens = 100
            result.usage.cache_input_tokens = 80
            result.usage.output_tokens = 10
            result.usage.metadata = {
                "actual_cost": {"currency": "USD", "amount": "0.0015"},
                "secret": "not-for-export",
            }
            return result
        if not any(r.name == "delegate_work" for r in receipts(messages)) and "检查完毕" not in str(
            messages
        ):
            result = answer(invoke("delegate_work", tasks=[{"agent_id": aid, "goal": "检查"}]))
        else:
            result = answer(TextBlock(text="复核结束"))
        result.usage.metadata = {"actual_cost": {"currency": "USD", "amount": "0.001"}}
        return result

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(cfg) as (_, c):
        h = await assistant(c)
        aid = await member(c)
        rid = (await send(c, h, key(), "计量回执"))["id"]
        row = await wait(c, rid, {"succeeded", "waiting_user"})
        plan = row["collaboration"]
        assert row["state"] == "succeeded", plan
        assert plan["member_usage"] == {
            "tokens": 76,
            "held_tokens": 0,
            "settled": 2,
            "unknown": 0,
            "reserved": 0,
            "cost": {"USD": "0.0030"},
        }
        audit = (await c.get(f"/runs/{rid}/collaboration/audit")).json()
        leaders = len(audit["leader_calls"])
        assert leaders >= 2
        from decimal import Decimal

        assert Decimal(plan["root_usage"]["cost"]["USD"]) == Decimal("0.001") * (3 + leaders)
        assert len(audit["calls"]) == 2 and "not-for-export" not in str(audit)


async def test_nested_worker_calls_share_the_member_budget(tmp_path, monkeypatch):
    from super_agent.delegations.meter import worker_call

    cfg = Settings(data_dir=tmp_path, multi_bot_mode="on", multi_bot_member_calls=3)
    started, release = asyncio.Event(), asyncio.Event()

    async def model(self, model_name, messages, **kwargs):
        if "InspectionRole" in system_prompt(messages):
            started.set()
            await release.wait()
            if not any(r.name == "report_work" for r in receipts(messages)):
                return answer(invoke("report_work", decision="answer", text="worker-proof-413"))
            return answer(TextBlock(text="结束"))
        if not any(
            r.name == "delegate_work" for r in receipts(messages)
        ) and "worker-proof-413" not in str(messages):
            return answer(invoke("delegate_work", tasks=[{"agent_id": aid, "goal": "执行"}]))
        return answer(TextBlock(text="汇总"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(cfg) as (app, c):
        h = await assistant(c)
        aid = await member(c)
        rid = (await send(c, h, key(), "嵌套计量"))["id"]
        core = app.state.core_runs
        url = f"/runs/{rid}/collaboration/audit"
        executed = []
        try:
            await asyncio.wait_for(started.wait(), 15)
            audit = (await c.get(url)).raise_for_status().json()
            child = await core.store.one(id=audit["calls"][0]["child"])

            async def invoke_worker():
                executed.append(1)
                with pytest.raises(ValueError, match="不能再次转派"):
                    await worker_call(core, child, "deeper", "1", 32000, invoke_worker)
                return answer(TextBlock(text="独立回报"))

            async def submit():
                return await worker_call(core, child, "local", "1", 32000, invoke_worker)

            outcomes = await asyncio.gather(submit(), submit(), return_exceptions=True)
            assert sum(isinstance(x, ValueError) for x in outcomes) == 1
            assert executed == [1]
        finally:
            release.set()
        row = await wait(c, rid, {"succeeded", "waiting_user"})
        assert row["state"] == "succeeded"
        plan = row["collaboration"]
        assert plan["member_tokens"] == 15
        assert plan["root_usage"]["total_tokens"] == 15 + row["tokens"]
        audit = (await c.get(url)).json()
        assert len(audit["calls"]) == 3
        assert sum("worker" in call["usage"] for call in audit["calls"]) == 1
        with pytest.raises(ValueError, match="失效"):
            await worker_call(core, child, "late", "2", 32000, invoke_worker)
        assert executed == [1]


async def test_member_summary_uses_root_ledger(tmp_path, monkeypatch):
    from test_context_engine import ORIGINAL, committed, context_report, structured

    remaining = 14
    cfg = Settings(data_dir=tmp_path, multi_bot_mode="on", multi_bot_member_tokens=300000)

    async def model(self, model_name, messages, **kwargs):
        nonlocal remaining
        if structured(kwargs):
            return await ORIGINAL(self, model_name, messages, **kwargs)
        if "InspectionRole" in system_prompt(messages):
            if remaining:
                remaining -= 1
                return answer(
                    TextBlock(text=("记录" + str(remaining)) * 550),
                    invoke("Bash", command=f"echo {remaining}"),
                )
            if not any(r.name == "report_work" for r in receipts(messages)):
                return answer(invoke("report_work", decision="answer", text="window-proof-71"))
            return answer(TextBlock(text="完成"))
        if not any(
            r.name == "delegate_work" for r in receipts(messages)
        ) and "window-proof-71" not in str(messages):
            return answer(invoke("delegate_work", tasks=[{"agent_id": aid, "goal": "检查"}]))
        return answer(TextBlock(text="已复核"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(cfg) as (_, c):
        h = await assistant(c)
        aid = await member(c)
        rid = (await send(c, h, key(), "成员长文"))["id"]
        row = await wait(c, rid, {"succeeded", "waiting_user"}, timeout=60)
        step = row["collaboration"]["steps"][0]
        assert row["state"] == "succeeded", step
        history = await context_report(c, step["run_id"])
        assert committed(history)
        audit = (await c.get(f"/runs/{rid}/collaboration/audit")).json()
        summaries = [x for x in audit["calls"] if x["usage"].get("worker")]
        assert summaries and all(x["state"] == "settled" for x in summaries)
        assert len(audit["calls"]) == 16 + len(summaries)
        assert row["collaboration"]["member_tokens"] == sum(x["tokens"] for x in audit["calls"])
