"""Two independent E–G drills. All model responses and game observations are fixtures."""

import asyncio
import base64
import json
import time

import pytest
from agentscope.message import TextBlock
from test_collaboration import code_source  # noqa: F401
from test_core_runs import answer, assistant, invoke, receipts, send, system_prompt, wait
from test_groups import key
from test_project_collaboration import config, post, setup
from test_service import running

from super_agent.demo_model import DemoModel


async def until(c, rid, check):
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        row = (await c.get("/runs/" + rid)).raise_for_status().json()
        plan = row.get("collaboration")
        if plan and check(plan):
            return row
        await asyncio.sleep(0.2)
    pytest.fail(str(row.get("collaboration") or row.get("detail")))


@pytest.mark.parametrize("batch", [1, 2])
async def test_mirror_lake(tmp_path, code_source, monkeypatch, batch):  # noqa: F811
    role_names = ["遭遇", "战斗", "环境"]
    (code_source / "role.md").write_text("站立受击、跳跃躲避、落地战技、水面和草丛遮挡")
    index = (code_source / ".git/index").read_bytes()
    target = code_source / "README.md"
    cfg = config(tmp_path)
    started = []
    tasks = []
    submitted = False
    samples = {
        "safety": "核对可恢复的工作树与索引",
        "jump": "站立受击 5，跳跃躲避 0",
        "combat": "落地接战技延迟 2 帧",
        "cover": "水面可见，草丛遮挡",
        "fix": "修复范围仅 README.md",
    }

    async def offline(self, model_name, messages, **kwargs):
        nonlocal submitted
        prompt = system_prompt(messages)
        history = receipts(messages)
        if (
            "delegate_work"
            not in [f.get("function", {}).get("name") for f in kwargs.get("tools", [])]
            and "fixture-" in prompt
        ):
            stage = next(s for s in samples if "fixture-" + s in prompt.split("前置步骤材料")[0])
            if not history:
                if stage == "combat":
                    assert samples["jump"] in prompt
                started.append(stage)
                return answer(invoke("read_project_file", path="README.md"))
            assert "private change" in str(history[0].output)
            if stage == "fix" and len(history) == 1:
                return answer(
                    invoke(
                        "edit_project_file", path="README.md", text="private change\nreviewed fix\n"
                    )
                )
            if not any(r.name == "report_work" for r in history):
                return answer(
                    invoke(
                        "report_work",
                        decision="answer",
                        text=samples[stage],
                        limitations="合成记录，未实测",
                    )
                )
            return answer(TextBlock(text="done"))
        if not submitted:
            submitted = True
            return answer(invoke("delegate_work", tasks=tasks))
        return answer(TextBlock(text="镜湖样例报告，未实测"))

    monkeypatch.setattr(DemoModel, "_call_api", offline)
    async with running(cfg) as (_, c):
        h = await assistant(c)
        model = (await c.get("/sessions/", params={"agent_id": h["agent_id"]})).json()["sessions"][
            0
        ]["session"]["config"]["chat_model_config"]
        url, baseline = await setup(c, code_source)
        roles = url + "/roles"
        draft = {
            "project_id": url.split("/")[-1],
            "baseline": baseline,
            "roles": [
                {
                    "name": n,
                    "responsibility": "fixture-role " + n,
                    "document": "role.md",
                    "target": ("other" if i == 2 else "demo"),
                }
                for i, n in enumerate(role_names)
            ],
        }
        cards = (await post(c, roles, draft=draft))["cards"]
        confirmed = [
            await post(c, roles + "/" + r["id"], version=1, action="create", model=model)
            for r in cards
        ]
        assert [x["state"] for x in confirmed] == ["ready", "ready", "needs_review"]
        last = confirmed[-1]
        confirmed[-1] = await post(
            c,
            roles + "/" + last["id"],
            action="reuse",
            agent_id=last["agent"],
            model=model,
            version=2,
            allow_substitution=True,
        )
        for label, idx, stage, depends in [
            ("safety", 0, "protect", []),
            ("jump", 0, "test", ["safety"]),
            ("cover", 2, "test", ["safety"]),
            ("combat", 1, "test", ["jump"]),
            ("fix", 1, "write", ["combat", "cover"]),
        ]:
            role = confirmed[idx]
            goal = "fixture-" + label
            grant = await post(
                c,
                url + "/grants",
                baseline=baseline,
                role_id=role["id"],
                paths=["README.md"],
                agent_id=role["agent"],
                mode="handoff" if stage == "write" else "read",
                goal=goal,
            )
            tasks.append(
                {
                    "label": label,
                    "agent_id": role["agent"],
                    "goal": goal,
                    "acceptance": "记录限制",
                    "depends_on": depends,
                    "stage": stage,
                    "grant": grant["id"],
                }
            )
        rid = (await send(c, h, key(), "镜湖联合检查"))["id"]

        async def action(c, row, label, op, **kw):
            task = next(s for s in row["collaboration"]["steps"] if s["label"] == label)
            return await post(
                c,
                f"/runs/{rid}/delegations/" + task["id"] + "/actions",
                action=op,
                reason="核对合同",
                version=row["version"],
                **kw,
            )

        row = await wait(c, rid, {"waiting_user"})
        assert not started
        await action(c, row, "safety", "approve")
        row = await until(c, rid, lambda p: p["steps"][0].get("review_pending"))
        assert started == ["safety"]
    async with running(cfg) as (_, c):
        workers = (await c.get(url + "/workers")).raise_for_status().json()
        assert len(workers) == 1 and workers[0]["recovery"]["manifest"] == baseline
        assert workers[0]["recovery"]["layers"] == ["staged", "work"]

        async def review(w, proof=None):
            path = url + "/workers/" + w["id"]
            if proof:
                await post(
                    c,
                    path + "/evidence",
                    version=w["version"],
                    name="record.log",
                    kind="test",
                    coverage="automated",
                    environment="fixture-" + str(batch),
                    limitations="离线样例",
                    content=base64.b64encode(proof.encode()).decode(),
                )
            patch = (await c.get(path + "/patch")).raise_for_status().json()
            return await post(
                c,
                path + "/review",
                version=patch["version"],
                action="accept",
                reason="验收样例",
                patch=patch["digest"],
            ), patch

        await review(workers[0])
        for stage in ["jump", "cover", "combat", "fix"]:
            row = await until(
                c,
                rid,
                lambda p, stage=stage: any(
                    s["label"] == stage and s.get("approval_pending") for s in p["steps"]
                ),
            )
            assert target.read_text() == "private change"
            if stage == "fix":
                await action(c, row, stage, "cancel")
                row = await until(c, rid, lambda p: p["phase"] == "decision")
                assert "fix" not in started
                await action(
                    c,
                    row,
                    stage,
                    "revise",
                    replacement=dict(tasks[-1], acceptance="限定原有文件，仅追加一行"),
                )
                row = await until(c, rid, lambda p: p["steps"][-1].get("approval_pending"))
            await action(c, row, stage, "approve")
        final = await wait(c, rid, {"succeeded"}, timeout=45)
        assert final["collaboration"]["accepted"] == 5
        assert sorted(started) == sorted(samples) and started.index("jump") < started.index(
            "combat"
        )
        workers = (await c.get(url + "/workers")).json()
        assert len(workers) == 5 and {w["baseline"] for w in workers} == {baseline}
        for item in workers:
            if item["stage"] == "test":
                label = next(
                    s["label"] for s in final["collaboration"]["steps"] if s["run_id"] == item["id"]
                )
                await review(item, samples[label])
        w = next(w for w in workers if w["stage"] == "write")
        accepted, patch = await review(w)
        assert len(patch["files"]) == 1 and "+reviewed fix" in patch["files"][0]["patch"]
        plan = await post(
            c,
            url + "/workers/" + w["id"] + "/handoff",
            paths=["README.md"],
            version=accepted["version"],
            patch=patch["digest"],
        )
        assert target.read_text() == "private change"
        await post(c, url + "/handoffs/" + plan["id"] + "/apply", confirmation=plan["confirmation"])
        assert target.read_text() == "private change\nreviewed fix\n"
        assert (code_source / ".git/index").read_bytes() == index
        result = (await c.get(url + "/shared")).json()["deliveries"]
        assert len(result) == 5 and sum(r["tested"] for r in result) == 3
        assert len(list((cfg.data_dir / "project-evidence" / url.split("/")[-1]).iterdir())) == 3
        print(
            json.dumps(
                {
                    "batch": batch,
                    "steps": started,
                    "delivered": len(result),
                    "baseline": baseline,
                    "live": False,
                }
            )
        )
