"""MB0-01: an intermediate leader answer cannot settle a delegated request."""

import asyncio

import pytest
from agentscope.message import TextBlock
from test_core_runs import answer, assistant, invoke, offered, receipts, send, system_prompt
from test_groups import key
from test_service import running

from super_agent.demo_model import DemoModel
from super_agent.settings import Settings


async def assert_blocked(core, rid):
    from fastapi import HTTPException

    from super_agent.plugins import WorkspaceTools
    from super_agent.policy import INCOMPLETE, assess_completion, policy_of
    from super_agent.run_tools import RunTools

    row = await core.store.one(id=rid)
    tools = RunTools(row, core, None)
    outputs = WorkspaceTools(
        core.store.engine, row["owner"], row["session_id"], None, tools.outputs
    )
    with pytest.raises(ValueError, match="等待成员"):
        await outputs.publish_report("# 全部完成")
    with pytest.raises(ValueError, match="等待成员"):
        await tools.submit_conclusion("全部完成")
    with pytest.raises(ValueError, match="协作复核"):
        await tools.run_managed_skill("report")
    assert not await core.outputs_ready(row)
    for state in ("verifying", "succeeded"):
        with pytest.raises(HTTPException) as exc:
            await core.store.move(row, state, "全部完成", result={"quality": "complete"})
        assert exc.value.status_code == 409
    for reason in ("completed", "length", "exceed_max_iters"):
        assert (
            assess_completion(
                policy_of(row["data"]),
                reason,
                owed=[],
                progress=False,
                answer=True,
                collaboration_ready=False,
            )
            == INCOMPLETE
        )


@pytest.mark.parametrize("team_mode", [True, False, "exit"])
async def test_leader_waits_for_all_replies(tmp_path, monkeypatch, team_mode):
    roles = ("Combat", "World", "NPC")
    releases = {role: asyncio.Event() for role in roles}
    members = set()
    calls = []
    reported = set()
    received = set()

    async def model(self, model_name, messages, **kwargs):
        role = next(
            (x for x in ("Combat", "World", "NPC") if "RoleProbe" + x in system_prompt(messages)),
            None,
        )
        tools = {f["name"] for f in offered(kwargs)}
        if role:
            members.add(role)
            await releases[role].wait()
            if any(b.name == "report_work" for b in receipts(messages)):
                return answer(TextBlock(text="Done"))
            reported.add(role)
            return answer(
                invoke("report_work", decision="answer", text="Finished " + role, evidence=role)
            )
        for name in ("Combat", "World", "NPC"):
            if "Finished " + name in str(messages):
                received.add(name)
        calls.append([b.name for b in receipts(messages)])
        if len(calls) == 1:
            assert "delegate_work" in tools
            if team_mode:
                assert "TeamSay" in tools
            assert all(aid in system_prompt(messages) for aid in ms)
            return answer(
                invoke(
                    "delegate_work", tasks=[{"agent_id": aid, "goal": "Check " + aid} for aid in ms]
                )
            )
        return answer(
            TextBlock(text="已分派，正在等待三位成员。" if len(reported) < 3 else "收到后续回信。")
        )

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path, multi_bot_mode="on")) as (_app, c):
        h = await assistant(c)
        ms = []
        for name in ("Combat", "World", "NPC"):
            m = (
                (
                    await c.post(
                        "/agent/",
                        json={
                            "name": name,
                            "system_prompt": "RoleProbe" + name,
                            "chat_config": {
                                "invite_config": {"invitable": True, "invite_description": name}
                            },
                        },
                    )
                )
                .raise_for_status()
                .json()
            )
            ms.append(m["agent_id"])
        conf = (await c.get("/sessions/", params={"agent_id": h["agent_id"]})).json()["sessions"][
            0
        ]["session"]["config"]["chat_model_config"]
        team = (
            (
                await c.post(
                    "/workbench/teams",
                    json={
                        "request_id": key(),
                        "name": "Review",
                        "leader": h["agent_id"],
                        "members": ms,
                        "model": conf,
                    },
                )
            )
            .raise_for_status()
            .json()
        )
        row = await send(
            c, team if team_mode else h, key(), "请让三位同事各自检查，收齐三份回复再总结。"
        )
        try:
            for _ in range(220):
                state = (await c.get("/runs/" + row["id"])).raise_for_status().json()
                assert state["state"] not in {"succeeded", "failed", "canceled"}
                if len(members) == 3 and state.get("phase") == "waiting_members":
                    break
                await asyncio.sleep(0.05)
            assert len(members) == 3 and not reported
            if team_mode is False:
                from test_delegation_recovery import until

                ready = await until(
                    c,
                    row["id"],
                    lambda r: all(s.get("run_id") for s in r["collaboration"]["steps"]),
                )
                child = ready["collaboration"]["steps"][0]["run_id"]
                response = await c.post(
                    "/runs/" + child + "/delegations",
                    json={
                        "request_id": key(),
                        "version": 1,
                        "tasks": [{"agent_id": h["agent_id"], "goal": "cycle"}],
                    },
                )
                assert response.status_code == 409 and "回派" in response.text
            assert state["phase"] == "waiting_members" and state["result"] is None
            for i, role in enumerate(roles, 1):
                await assert_blocked(_app.state.core_runs, row["id"])
                if team_mode == "exit" and i == 3:
                    from agentscope.app.storage._sql._tables import TeamRow
                    from sqlalchemy import select, update

                    async with _app.state.engine.begin() as conn:
                        query = select(TeamRow.payload).filter_by(id=team["id"])
                        payload = await conn.scalar(query)
                        # Remove one accepted member and the final in-flight member.
                        payload["data"]["members"] = [
                            m for m in payload["data"]["members"] if m["agent_id"] == ms[1]
                        ]
                        await conn.execute(
                            update(TeamRow).filter_by(id=team["id"]).values(payload=payload)
                        )
                releases[role].set()
                if i < 3:
                    for _ in range(120):
                        state = (await c.get("/runs/" + row["id"])).raise_for_status().json()
                        assert state["state"] == "running" and state["result"] is None
                        if state["collaboration"]["accepted"] == i:
                            break
                        await asyncio.sleep(0.05)
                    assert state["collaboration"]["accepted"] == i
                    assert len(calls) == 2
        finally:
            for gate in releases.values():
                gate.set()
        from test_core_runs import wait

        if team_mode == "exit":
            state = await wait(c, row["id"], {"waiting_user"})
            assert state["result"] is None and not received
            plan = state["collaboration"]
            assert plan["phase"] == "decision"
            assert plan["accepted"] == plan["responded"] == 1
            assert [s["state"] for s in plan["steps"]] == ["revoked", "accepted", "revoked"]
            url = "/runs/" + row["id"]
            report = url + "/delegations/" + plan["steps"][0]["id"] + "/reports/1"
            assert (await c.get(report)).status_code == 403
            audit = (await c.get(url + "/collaboration/audit")).raise_for_status().json()
            assert [s["state"] for s in audit["attempts"]].count("revoked") == 2
            assert not audit["reviews"]
            return
        state = await wait(c, row["id"], {"succeeded"})
        assert len(calls) == 3
        assert len(received) == len(reported) == 3
        assert state["result"]["conclusion"] == "收到后续回信。"
        assert state["collaboration"]["accepted"] == 3


async def test_fourth_member_invalidates_inflight_review(tmp_path, monkeypatch):
    from test_core_runs import wait
    from test_delegation_recovery import member

    review = asyncio.Event()
    release = asyncio.Event()
    seen = []

    async def model(self, model_name, messages, **kwargs):
        prompt = system_prompt(messages)
        if "InspectionRole" in prompt:
            if not any(r.name == "report_work" for r in receipts(messages)):
                step = next(m for m in ids if m in prompt)
                seen.append(step)
                return answer(invoke("report_work", decision="answer", text="confirmed-" + step))
            return answer(TextBlock(text="done"))
        if "confirmed-" in str(messages):
            if len(seen) == 3:
                review.set()
                await release.wait()
                return answer(TextBlock(text="old review"))
            return answer(TextBlock(text="four confirmed"))
        if not any(r.name == "delegate_work" for r in receipts(messages)):
            return answer(
                invoke(
                    "delegate_work",
                    tasks=[{"agent_id": aid, "goal": "check " + aid} for aid in ids[:3]],
                )
            )
        return answer(TextBlock(text="waiting"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path, multi_bot_mode="on", group_mode="on")) as (_, c):
        h = await assistant(c)
        ids = [await member(c, "Inspector" + str(i)) for i in range(4)]
        disabled = (await c.post("/agent/", json={"name": "disabled"})).json()["agent_id"]
        paused = await member(c, "paused")
        (
            await c.patch(
                "/workbench/bots/" + paused,
                json={"version": 0, "request_id": key(), "paused": True},
            )
        ).raise_for_status()
        root = (await send(c, h, key(), "inspect"))["id"]
        url = "/runs/" + root
        try:
            await asyncio.wait_for(review.wait(), 20)
            current = (await c.get(url)).json()
            assert current["collaboration"]["accepted"] == 3 and current["result"] is None
            body = {
                "request_id": key(),
                "version": current["version"],
                "tasks": [
                    {"agent_id": aid, "goal": "must fail"}
                    for aid in (disabled, "another-account", h["agent_id"], paused)
                ],
            }
            errors = (await c.post(url + "/delegations", json=body)).json()["detail"]
            assert [e["status"] for e in errors] == [403, 404, 422, 409]
            body["tasks"] = [{"agent_id": ids[3], "goal": "extra " + ids[3]}]
            (await c.post(url + "/delegations", json=body)).raise_for_status()
        finally:
            release.set()
        result = await wait(c, root, {"succeeded"})
        assert result["result"]["conclusion"] == "four confirmed"
        assert sorted(seen) == sorted(ids)
        audit = (await c.get(url + "/collaboration/audit")).json()
        assert (
            len(audit["reviews"]) == 2
            and sum(bool(r["publication"]) for r in audit["reviews"]) == 1
        )


@pytest.mark.parametrize("corrupt_before", [True, False])
async def test_manual_review_shares_selection_and_checks_artifact(
    tmp_path, monkeypatch, corrupt_before
):
    from types import SimpleNamespace

    from test_core_runs import wait
    from test_delegation_recovery import member, until

    from super_agent.run_tools import RunTools

    gate = asyncio.Event()
    entered = asyncio.Event()
    review = asyncio.Event()
    finish = asyncio.Event()
    reviewed = []

    async def model(self, model_name, messages, **kwargs):
        if "InspectionRole" in system_prompt(messages):
            if not any(r.name == "report_work" for r in receipts(messages)):
                entered.set()
                await gate.wait()
                return answer(invoke("report_work", decision="answer", text="confirmed-source"))
            return answer(TextBlock(text="done"))
        if "confirmed-source" in str(messages):
            reviewed.append(1)
            review.set()
            await finish.wait()
        elif not any(r.name == "delegate_work" for r in receipts(messages)):
            return answer(invoke("delegate_work", tasks=tasks))
        return answer(TextBlock(text="review"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path, multi_bot_mode="on")) as (app, c):
        core = app.state.core_runs
        h = await assistant(c)
        tasks = [{"agent_id": await member(c, x), "goal": x} for x in ("Alpha", "Beta")]
        rid = (await send(c, h, key(), "汇总两人"))["id"]
        root = "/runs/" + rid
        try:
            await asyncio.wait_for(entered.wait(), 20)
            current = await until(
                c, rid, lambda r: all(s.get("run_id") for s in r["collaboration"]["steps"])
            )
            body = {"version": current["version"], "request_id": key()}
            callers = [asyncio.create_task(c.post(root + "/reviews", json=body)) for _ in range(5)]
            gate.set()
            replies = await asyncio.gather(*callers)
            assert len({r.raise_for_status().text for r in replies}) == 1
            await asyncio.wait_for(review.wait(), 25)
            row = await core.store.one(id=rid)
            assert row["data"]["collaboration"]["phase"] == "reviewing"
            tools = RunTools(row, core, SimpleNamespace(workdir=str(tmp_path)))
            (tmp_path / "result.md").write_text("frozen")
            await tools.submit_conclusion("verified", artifacts=["result.md"])
            verifying = await core.store.one(id=rid)
            assert verifying["state"] == "verifying"
            expected = verifying["data"]["result"]["files"]["result.md"]
            snapshot = core.folder(row, "deliveries") / expected
            if corrupt_before:
                snapshot.write_text("changed")
        finally:
            gate.set()
            finish.set()
        state = "failed" if corrupt_before else "succeeded"
        final = await wait(c, rid, {state})
        audit = (await c.get(root + "/collaboration/audit")).json()
        assert len(audit["reviews"]) == 1 and reviewed == [1]
        publication = audit["reviews"][0]["publication"]
        if corrupt_before:
            assert not publication and final["result"] is None
            return
        assert publication["artifacts"]["result.md"] == expected
        url = root + "/files?path=result.md"
        assert (await c.get(url)).text == "frozen"
        snapshot.write_text("changed")
        assert (await c.get(url)).status_code == 409
