"""Three independent model windows, then restore their parent's pending approval."""

import asyncio

from agentscope.message import TextBlock
from test_context_engine import (  # noqa: F401
    ORIGINAL,
    committed,
    context_report,
    structured,
    uncalibrated,
    window_of,
)
from test_core_runs import answer, assistant, invoke, receipts, send, system_prompt, wait
from test_delegation_recovery import member
from test_groups import key
from test_project_collaboration import config, post
from test_service import running

from super_agent.context_meter import _card
from super_agent.demo_model import DemoModel


async def test_three_windows_and_restart(tmp_path, monkeypatch, uncalibrated):  # noqa: F811
    cfg = config(tmp_path)
    roles = ["encounter-A", "combat-B", "cover-C"]
    counts = dict.fromkeys(roles, 0)
    window_of(monkeypatch, 32000)
    small = False
    submitted = False

    async def model(self, model_name, messages, **kwargs):
        nonlocal small, submitted
        if structured(kwargs):
            return await ORIGINAL(self, model_name, messages, **kwargs)
        prompt = system_prompt(messages)
        if "InspectionRole" in prompt:
            role = next(r for r in roles if r in prompt)
            assert "readonly-51" in prompt
            if counts[role] < 22:
                counts[role] += 1
                if min(counts.values()) >= 12 and not small:
                    small = True
                    window_of(monkeypatch, 25000)
                    _card.cache_clear()
                return answer(
                    TextBlock(text=("对照记录" + str(counts[role])) * 650),
                    invoke("Bash", command="echo sample"),
                )
            if not any(r.name == "report_work" for r in receipts(messages)):
                return answer(
                    invoke(
                        "report_work", decision="answer", text=role + "-proof", limitations="未实测"
                    )
                )
            return answer(TextBlock(text="done"))
        if not submitted:
            submitted = True
            return answer(invoke("delegate_work", tasks=tasks))
        return answer(TextBlock(text="done"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(cfg) as (_, c):
        h = await assistant(c)
        tasks = [
            {"agent_id": await member(c, r), "label": r, "goal": r + " readonly-51"} for r in roles
        ]
        tasks.append(
            {
                "agent_id": tasks[0]["agent_id"],
                "goal": "reject-this",
                "depends_on": roles,
                "requires_approval": True,
            }
        )
        rid = (await send(c, h, key(), "run"))["id"]
        row = await wait(c, rid, {"waiting_user"}, timeout=200)
        steps = row["collaboration"]["steps"]
        assert small and steps[-1].get("approval_pending"), (steps, counts)
        histories = await asyncio.gather(*(context_report(c, s["run_id"]) for s in steps[:3]))
        assert min(len(committed(h)) for h in histories) >= 2, [
            len(committed(h)) for h in histories
        ]
    async with running(cfg) as (_, c):
        row = await wait(c, rid, {"waiting_user"})
        assert row["collaboration"]["accepted"] == 3
        assert [s["goal"] for s in row["collaboration"]["steps"]] == [t["goal"] for t in tasks]
        await post(
            c,
            f"/runs/{rid}/delegations/" + steps[-1]["id"] + "/actions",
            action="cancel",
            version=row["version"],
            reason="拒绝修改",
        )
        row = await wait(c, rid, {"waiting_user"})
        assert row["collaboration"]["steps"][-1]["state"] == "canceled"
        audit = (await c.get(f"/runs/{rid}/collaboration/audit")).raise_for_status().json()
        assert len(audit["receipts"]) == 3 and len(audit["calls"]) >= 3 * 24
        assert all(x["state"] == "settled" for x in audit["calls"])
        for role, s in zip(roles, steps[:3], strict=True):
            report = (
                (await c.get(f"/runs/{rid}/delegations/" + s["id"] + "/reports/1"))
                .raise_for_status()
                .json()
            )
            assert report["text"] == role + "-proof" and report["limitations"] == "未实测"
