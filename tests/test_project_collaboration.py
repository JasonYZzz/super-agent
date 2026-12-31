"""Mirror Lake, using real local Git trees, ASGI and isolated child sessions."""

import pytest
from agentscope.message import TextBlock
from test_collaboration import code_source  # noqa: F401
from test_core_runs import answer, assistant, invoke, receipts, send, system_prompt, wait
from test_delegation_recovery import member
from test_groups import key
from test_service import running

from super_agent.demo_model import DemoModel
from super_agent.settings import Settings


def config(tmp_path):
    return Settings(
        data_dir=tmp_path / "data",
        multi_bot_mode="on",
        multi_bot_projects=True,
        multi_bot_snapshots=True,
        multi_bot_handoff=True,
        multi_bot_sharing=True,
        multi_bot_knowledge=True,
        group_mode="on",
        multi_bot_operations=True,
        multi_bot_channels=True,
        multi_bot_meetings=True,
        multi_bot_teams=True,
    )


async def post(c, url, **data):
    res = await c.post(url, json={"request_id": key(), **data})
    assert res.is_success, (url, res.status_code, res.text[:500])
    return res.json()


@pytest.mark.parametrize("initialize", [False, True])
async def test_inventory_without_commit_returns_actionable_conflict(tmp_path, initialize):
    import asyncio
    import subprocess

    folder = tmp_path / "plain"
    folder.mkdir()
    if initialize:
        await asyncio.to_thread(
            subprocess.run, ["git", "init", "-q", "--template=", str(folder)], check=True
        )
    async with running(config(tmp_path)) as (_, c):
        project = (await c.post("/projects", json={"root": str(folder)})).raise_for_status().json()
        url = "/project-collaboration/" + project["id"]
        response = await c.get(url + "/inventory")
        assert response.status_code == 409 and response.json()["detail"] == "source_unavailable"
        assert (await c.get(url + "/desk")).raise_for_status().json()["baseline"] == []
        assert (folder / ".git").exists() == initialize


async def setup(c, source):
    pid = (await c.post("/projects", json={"root": str(source)})).raise_for_status().json()["id"]
    url = "/project-collaboration/" + pid
    names = ["README.md", "role.md"]
    preview = await post(c, url + "/inspect", names=names)
    baseline = await post(c, url + "/baselines", names=names, fingerprint=preview["fingerprint"])
    return url, baseline["id"]


async def run_worker(c, h, url, aid, baseline, monkeypatch, mode="handoff", before_approval=None):
    goal = "共同检查镜湖地形"
    grant = await post(
        c,
        url + "/grants",
        agent_id=aid,
        baseline=baseline,
        mode=mode,
        goal=goal,
        paths=["README.md"],
    )
    called = []
    submitted = False

    async def model(self, model_name, messages, **kwargs):
        history = receipts(messages)
        if "InspectionRole" in system_prompt(messages):
            called.append(1)
            if not history:
                return answer(invoke("read_project_file", path="README.md"))
            assert "private change" in str(history[0].output)
            if len(history) == 1:
                return answer(invoke("edit_project_file", path="README.md", text="fixed\n"))
            if len(history) == 2:
                assert (history[1].state == "success") == (mode != "read")
                return answer(
                    invoke(
                        "report_work", decision="answer", text="verified-821", limitations="未实测"
                    )
                )
            return answer(TextBlock(text="完成本项"))
        nonlocal submitted
        if not submitted:
            submitted = True
            return answer(
                invoke(
                    "delegate_work",
                    tasks=[
                        {
                            "label": "edit",
                            "goal": goal,
                            "agent_id": aid,
                            "grant": grant["id"],
                            "stage": "check" if mode == "read" else "write",
                            "acceptance": "核对源文件",
                        }
                    ],
                )
            )
        return answer(TextBlock(text="总结完成"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    rid = (await send(c, h, key(), "镜湖验收"))["id"]
    row = await wait(c, rid, {"waiting_user", "succeeded"})
    assert not called and row["state"] == "waiting_user", row
    step = row["collaboration"]["steps"][0]
    assert step["approval_pending"] and step["grant"] == grant["id"]
    if before_approval:
        await before_approval(row, grant)
    await post(
        c,
        f"/runs/{rid}/delegations/" + step["id"] + "/actions",
        action="approve",
        reason="核准限定范围",
        version=row["version"],
    )
    final = await wait(c, rid, {"succeeded", "waiting_user"})
    assert final["state"] == "succeeded", final["collaboration"]
    assert called == [1] * 4
    return final["collaboration"]["steps"][0]["run_id"], grant, rid


@pytest.mark.parametrize("mode", ["read", "isolated", "handoff"])
async def test_real_project_delegation(tmp_path, code_source, monkeypatch, mode):  # noqa: F811
    (code_source / "role.md").write_text("private role")
    async with running(config(tmp_path)) as (_, c):
        h = await assistant(c)
        aid = await member(c)
        url, baseline = await setup(c, code_source)
        wid, grant, _rid = await run_worker(c, h, url, aid, baseline, monkeypatch, mode)
        patch = url + "/workers/" + wid + "/patch"
        diff = (await c.get(patch)).raise_for_status().json()
        assert bool(diff["files"]) == (mode != "read")
        assert (code_source / "README.md").read_text() == "private change"
        await post(c, url + "/grants/" + grant["id"] + "/revoke", version=2)
        assert (await c.get(patch)).status_code in {403, 409}


@pytest.mark.parametrize(
    "interrupt", ["retry", "drift", "clean", "role_drift", "reconcile", "withdraw", "tampered"]
)
async def test_selected_handoff(tmp_path, code_source, monkeypatch, interrupt):  # noqa: F811
    from super_agent.delegations import handoff

    (code_source / "role.md").write_text("private role")
    index = (code_source / ".git/index").read_bytes()
    target = code_source / "README.md"
    async with running(config(tmp_path)) as (_, c):
        h = await assistant(c)
        aid = await member(c)
        url, baseline = await setup(c, code_source)
        wid, _, _ = await run_worker(c, h, url, aid, baseline, monkeypatch)
        base = url + "/workers/" + wid
        diff = (await c.get(base + "/patch")).raise_for_status().json()
        if interrupt == "tampered":
            proof = await post(
                c,
                base + "/evidence",
                version=diff["version"],
                name="check.log",
                content="b2s=",
                kind="test",
                environment="fixture",
                coverage="automated",
            )
            diff["version"] = proof["worker_version"]
        accepted = await post(
            c,
            base + "/review",
            action="accept",
            version=diff["version"],
            patch=diff["digest"],
            reason="限定单文件",
        )
        body = {"version": accepted["version"], "paths": ["README.md"], "patch": diff["digest"]}
        plan = await post(c, base + "/handoff", **body)
        assert (
            await c.post(base + "/handoff", json=dict(body, request_id=key()))
        ).status_code == 409
        assert target.read_text() == "private change"
        apply = url + "/handoffs/" + plan["id"] + "/apply"
        confirm = {"request_id": key(), "confirmation": plan["confirmation"]}
        assert (await c.post(apply, json=dict(confirm, confirmation="0" * 64))).status_code == 403
        if interrupt == "withdraw":
            blocked = await c.post(
                base + "/review",
                json={
                    "request_id": key(),
                    "reason": "keep",
                    "version": accepted["version"],
                    "action": "retain",
                    "patch": diff["digest"],
                },
            )
            assert blocked.status_code == 409 and blocked.json()["detail"] == "handoff_pending"
            withdrawn = await post(
                c, apply.replace("/apply", "/reconcile"), version=plan["version"], reason="no write"
            )
            assert withdrawn["state"] == "withdrawn"
            assert (await c.post(apply, json=confirm)).status_code == 409
            assert target.read_text() == "private change"
        elif interrupt == "tampered":
            folder = tmp_path / "data" / "project-evidence" / url.split("/")[-1] / wid
            next(folder.iterdir()).write_bytes(b"changed")
            failed = await c.post(apply, json=confirm)
            assert failed.status_code == 409 and failed.json()["detail"] == "artifact_changed"
            assert target.read_text() == "private change"
        elif interrupt == "role_drift":
            (code_source / "role.md").rename(code_source / "moved.md")
            assert (await c.post(apply, json=confirm)).status_code == 409
            assert target.read_text() == "private change"
            (code_source / "moved.md").rename(code_source / "role.md")
        elif interrupt == "drift":
            target.write_text("changed by user")
            assert (await c.post(apply, json=confirm)).status_code == 409
            assert target.read_text() == "changed by user"
        else:
            if interrupt in {"retry", "reconcile"}:
                original = handoff.replace_checked

                def fault(*args):
                    original(*args)
                    raise OSError("no receipt")

                monkeypatch.setattr(handoff, "replace_checked", fault)
                assert (await c.post(apply, json=confirm)).status_code == 409
                if interrupt == "retry":
                    monkeypatch.setattr(handoff, "replace_checked", original)
            if interrupt == "reconcile":
                current = (await c.get(url + "/desk")).json()["handoff"][0]
                assert current["state"] == "unknown"
                mtime = target.stat().st_mtime_ns
                checked = await post(
                    c,
                    apply.replace("/apply", "/reconcile"),
                    version=current["version"],
                    reason="inspect on disk",
                )
                assert checked["state"] == "delivered" and checked["matched"] == ["README.md"]
                assert target.stat().st_mtime_ns == mtime
            else:
                first = (await c.post(apply, json=confirm)).raise_for_status().json()
                assert first["state"] == "delivered"
                assert first == (await c.post(apply, json=confirm)).json()
            assert target.read_text() == "fixed\n"
            diff = (await c.get(base + "/patch")).json()
            saved = await post(
                c,
                base + "/review",
                action="recycle",
                version=diff["version"],
                patch=diff["digest"],
                reason="已归档",
            )
            assert saved["state"] == "recycled"
        assert (code_source / ".git/index").read_bytes() == index
        assert (code_source / "role.md").read_text() == "private role"


async def test_three_proposals_and_correction(tmp_path, code_source):  # noqa: F811
    import asyncio

    (code_source / "role.md").write_text("战斗、环境与遭遇实测，不能改写")
    cfg = config(tmp_path)
    async with running(cfg) as (_, c):
        h = await assistant(c)
        model = (await c.get("/sessions/", params={"agent_id": h["agent_id"]})).json()["sessions"][
            0
        ]["session"]["config"]["chat_model_config"]
        url, baseline = await setup(c, code_source)
        draft = {
            "project_id": url.split("/")[-1],
            "baseline": baseline,
            "roles": [
                {
                    "name": name,
                    "responsibility": "首次只读检查",
                    "document": "role.md",
                    "target": target,
                }
                for name, target in zip(
                    ["战斗", "环境", "遭遇"], ["demo", "demo", "wrong"], strict=True
                )
            ],
        }
        roles = url + "/roles"
        cards = (await post(c, roles, draft=draft))["cards"]
        assert cards == (await post(c, roles, draft=draft))["cards"]
        assert len(cards) == 3
        confirmed = []
        for card in cards:
            params = {"action": "create", "version": 1, "model": model}
            path = roles + "/" + card["id"]
            if card == cards[0]:
                a, b = await asyncio.gather(post(c, path, **params), post(c, path, **params))
                assert a == b
                confirmed.append(a)
            else:
                confirmed.append(await post(c, path, **params))
        assert [x["state"] for x in confirmed] == ["ready", "ready", "needs_review"]
    async with running(cfg) as (_, c):
        cards = (await c.get(roles)).json()
        assert len(cards) == 3
        existing = cards[2]
        result = await post(
            c,
            roles + "/" + existing["id"],
            version=existing["version"],
            action="reuse",
            agent_id=existing["agent"],
            model=model,
            allow_substitution=True,
        )
        assert result["state"] == "ready" and result["agent"] == existing["agent"]
        assert result["probe"]["read_only"] and not result["probe"]["tested"]
        assert model["credential_id"] not in str(result)
        assert not (await c.get(url + "/workers")).json()
        assert (code_source / "README.md").read_text() == "private change"
