import asyncio
import time
from datetime import datetime

from agentscope.message import TextBlock
from sqlalchemy import update
from test_collaboration import code_source  # noqa: F401
from test_core_runs import answer, assistant, invoke, receipts, send, system_prompt, wait
from test_delegation_recovery import member
from test_groups import key
from test_project_collaboration import config, post, run_worker, setup
from test_project_sharing import actors  # noqa: F401
from test_service import running

from super_agent.delegations.operations import permitted, sweep
from super_agent.delegations.store import objects
from super_agent.demo_model import DemoModel


def test_reminder_dst_midnight_and_quiet_period():
    rule = {
        "timezone": "America/New_York",
        "start": 22,
        "quiet_until": 0,
        "end": 3,
        "frequency": 3600,
        "max_daily": 1,
    }
    first = datetime.fromisoformat("2025-11-02T01:30:00-04:00").timestamp()
    assert permitted(rule, first)
    assert not permitted(dict(rule, quiet_until=first + 30), first)
    assert not permitted(dict(rule, day="2025-11-02", daily=1), first + 3600)
    assert permitted(dict(rule, day="2025-11-01", daily=1), first + 3600)
    spring = datetime.fromisoformat("2025-03-09T01:59:00-05:00").timestamp()
    assert permitted(rule, spring) and not permitted(rule, spring + 60)


async def test_two_scanners_cleanup_and_restart(tmp_path, code_source, monkeypatch, actors):  # noqa: F811
    (code_source / "role.md").write_text("role")
    cfg = config(tmp_path)
    async with running(cfg) as (app, c):
        h = await assistant(c)
        aid = await member(c)
        url, baseline = await setup(c, code_source)
        core = app.state.core_runs
        dismissed = []

        async def hold(row, grant):
            rule = {
                "root": row["id"],
                "subject": actors("owner"),
                "timezone": "UTC",
                "start": 0,
                "end": 24,
            }
            await post(c, url + "/reminders", **rule)
            now = time.time()
            await asyncio.gather(sweep(core, now), sweep(core, now))
            notices = (await c.get(url + "/notices")).raise_for_status().json()
            assert len(notices) == 1 and notices[0]["cause"] == "approval"
            n = notices[0]
            await post(c, url + "/notices/" + n["id"] + "/dismiss", version=1)
            dismissed.append(n["id"])
            await sweep(core, now + 3700)
            assert not (await c.get(url + "/notices")).json()
            rule = await post(c, url + "/reminders", **rule)
            await post(c, url + "/reminders/" + rule["id"] + "/pause", version=1)
            assert not (await c.get(url + "/workers")).json()

        wid, _, rid = await run_worker(c, h, url, aid, baseline, monkeypatch, before_approval=hold)
        async with app.state.engine.begin() as conn:
            await conn.execute(update(objects).values(updated=time.time() - 86400 * 3))
        retention = url + "/retention"
        preview = await post(c, retention, days=1)
        assert [x["id"] for x in preview["preview"]] == dismissed
        assert not (await post(c, retention, days=1, exceptions=dismissed))["preview"]
        assert (
            await c.post(
                retention, json={"request_id": key(), "days": 2, "confirm": preview["confirmation"]}
            )
        ).status_code == 409
        request = {"days": 1, "confirm": preview["confirmation"], "request_id": key()}
        first = await post(c, retention, **request)
        assert first["redacted"] == 1
        assert first == await post(c, retention, **request)
    async with running(cfg) as (app, c):
        await sweep(app.state.core_runs, time.time())
        assert not (await c.get(url + "/notices")).json()
        assert not (await post(c, retention, days=1))["preview"]
        data = (await c.get(url + "/operations")).raise_for_status().json()
        assert (
            data["roots"] == [rid]
            and data["overlay_bytes"] == 6
            and data["workers"] == {"reported": 1}
        )
        assert (await c.get(url + "/workers/" + wid + "/patch")).is_success


async def test_revise_and_extend_dag(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    calls = []

    async def model(self, model_name, messages, **kwargs):
        prompt = system_prompt(messages)
        if "InspectionRole" in prompt:
            if not receipts(messages):
                calls.append(
                    next(s for s in ("fixed-root", "tail-node", "extra-node") if s in prompt)
                )
                return answer(invoke("report_work", decision="answer", text="reviewed"))
        elif not receipts(messages) and "reviewed" not in str(messages):
            return answer(invoke("delegate_work", tasks=[tail, base]))
        return answer(TextBlock(text="done"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(cfg) as (_, c):
        h = await assistant(c)
        aid = await member(c)
        base = {"goal": "precheck", "agent_id": aid, "label": "base", "requires_approval": True}
        tail = {"goal": "tail-node", "agent_id": aid, "label": "end", "depends_on": ["base"]}
        rid = (await send(c, h, key(), "run"))["id"]
        url = "/runs/" + rid + "/delegations"
        row = await wait(c, rid, {"waiting_user"})
        step = row["collaboration"]["steps"][0]
        action = url + "/" + step["id"] + "/actions"
        body = {"version": row["version"], "action": "revise", "reason": "scope"}
        assert (
            await c.post(
                action,
                json=dict(body, request_id=key(), replacement=dict(base, depends_on=["end"])),
            )
        ).status_code == 422
        await post(c, action, **body, replacement=dict(base, goal="fixed-root"))
        row = await wait(c, rid, {"waiting_user"})
        assert [s["attempt"] for s in row["collaboration"]["steps"]] == [2, 2]
        await post(
            c, url, version=row["version"], tasks=[dict(tail, label="extra", goal="extra-node")]
        )
        row = await wait(c, rid, {"waiting_user"})
        assert not calls
        await post(c, action, version=row["version"], action="approve", reason="verified")
        row = await wait(c, rid, {"succeeded"})
        assert calls[0] == "fixed-root" and sorted(calls) == [
            "extra-node",
            "fixed-root",
            "tail-node",
        ]
        assert row["collaboration"]["accepted"] == 3


async def test_retention_retries_and_blocks_references(tmp_path, code_source, monkeypatch):  # noqa:F811
    from super_agent.delegations import operations

    (code_source / "role.md").write_text("role")
    cfg = config(tmp_path)
    async with running(cfg) as (app, c):
        url, base = await setup(c, code_source)
        aid = await member(c)
        await post(c, url + "/grants", baseline=base, goal="read", paths=["role.md"], agent_id=aid)
        selection = await post(c, url + "/inspect", names=["role.md"])
        unused = await post(
            c, url + "/baselines", names=["role.md"], fingerprint=selection["fingerprint"]
        )
        async with app.state.engine.begin() as conn:
            await conn.execute(update(objects).values(updated=time.time() - 86400 * 3))
        retention = url + "/retention"
        data = {"days": 1, "policy": {"baseline": 2}}
        assert not (await post(c, retention, days=1))["preview"]
        before = await post(c, retention, **data)
        assert [x["id"] for x in before["preview"]] == [unused["id"]]

        def broken(*args):
            raise OSError("busy")

        with monkeypatch.context() as mp:
            mp.setattr(operations, "remove_material", broken)
            failed = await post(c, retention, confirm=before["confirmation"], **data)
            assert failed["failed"] == [unused["id"]] and failed["redacted"] == 0
        retry = await post(c, retention, confirm=before["confirmation"], **data)
        assert retry["redacted"] == 1 and not retry["failed"]
        assert not (await post(c, retention, **data))["preview"]
        assert (code_source / "role.md").read_text() == "role"
        assert [x["id"] for x in (await c.get(url + "/desk")).json()["baseline"]] == [base]
        assert len(list((cfg.data_dir / "project-data").rglob("manifest"))) == 1


async def test_cost_alert_and_new_decision(tmp_path, code_source, monkeypatch):  # noqa:F811
    from sqlalchemy import select

    from super_agent.delegations.store import calls

    (code_source / "role.md").write_text("role")
    cfg = config(tmp_path)
    cfg.multi_bot_cost_alerts = {"USD": 0.01}
    async with running(cfg) as (app, c):
        h = await assistant(c)
        aid = await member(c)
        url, base = await setup(c, code_source)

        async def change(text, previous=None):
            note = await post(
                c,
                url + "/knowledge",
                topic="runtime",
                text=text,
                source="manual",
                visibility="team",
                previous=previous,
            )
            return await post(c, url + "/knowledge/" + note["id"], version=1, action="approve")

        first = await change("v1-approved")
        wid, _, rid = await run_worker(c, h, url, aid, base, monkeypatch, mode="read")
        assert not (await c.get(url + "/workers")).json()[0]["knowledge_changed"]
        current = await change("v2-approved", first["id"])
        assert (await c.get(url + "/workers")).json()[0]["knowledge_changed"]
        wid2, _, _ = await run_worker(c, h, url, aid, base, monkeypatch, mode="read")
        assert (await c.get(url + "/workers")).json()[1]["decisions"] == [[current["id"], 2]]
        async with app.state.engine.begin() as conn:
            k = await conn.scalar(select(calls.c.id).filter_by(child=wid))
            await conn.execute(
                update(calls)
                .filter_by(id=k)
                .values(usage={"cost": {"currency": "USD", "amount": "0.02"}})
            )
        metrics = (await c.get(url + "/operations", params={"root": rid})).raise_for_status().json()
        assert metrics["alerts"] == ["USD"] and metrics["unpriced_calls"] == 3
        assert metrics["known_cost"] == {"USD": "0.02"} and metrics["human_wait_seconds"] >= 0
        assert metrics["model_seconds"] >= 0 and metrics["tool_seconds"] >= 0
        assert (await c.get(url + "/operations", params={"root": wid2})).status_code == 404


async def test_two_tenants_storage_pressure_rate_limit_and_cancel(tmp_path, monkeypatch):
    """Use actual ASGI runs during tenant-scoped faults; never contact a provider."""
    import errno
    from pathlib import Path

    from fastapi import HTTPException
    from test_mirror_lake import until

    from super_agent.delegations import scheduler
    from super_agent.identity import Identity, Principal, owner_id

    cfg = config(tmp_path).model_copy(
        update={
            "oidc_issuer": "https://mock.invalid",
            "oidc_jwks_url": "https://mock.invalid/keys",
            "oidc_audience": "test",
            "multi_bot_project_concurrency": 1,
        }
    )

    async def identify(self, request):
        tenant = request.headers["test-tenant"]
        return Principal(owner_id("fixture", tenant, "same-name"), True, tenant)

    monkeypatch.setattr(Identity, "authenticate", identify)
    blocked = asyncio.Event()
    entered = asyncio.Event()
    release = asyncio.Event()
    plans = {}
    receipts_seen = []
    launch = scheduler.launch

    async def throttle(core, row, step, attempt):
        if step["label"] == "alpha":
            blocked.set()
            raise HTTPException(429, "limited")
        await launch(core, row, step, attempt)

    monkeypatch.setattr(scheduler, "launch", throttle)

    async def model(self, model_name, messages, **kwargs):
        history = receipts(messages)
        if "InspectionRole" in system_prompt(messages):
            if not history:
                return answer(invoke("read_project_file", path="README.md"))
            assert "beta material" in str(history[0].output)
            receipts_seen.append("beta")
            entered.set()
            await release.wait()
            return answer(TextBlock(text="late"))
        if not history:
            label = next(iter(plans))
            return answer(invoke("delegate_work", tasks=[plans.pop(label)]))
        return answer(TextBlock(text="finished"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(cfg) as (_, c):

        async def submit(tenant):
            c.headers["test-tenant"] = tenant
            home = await assistant(c)
            aid = await member(c)
            pid = (
                (await c.post("/projects", json={"name": "mirror"})).raise_for_status().json()["id"]
            )
            url = "/project-collaboration/" + pid
            files = {"README.md": tenant + " material"}
            if tenant == "alpha":
                original = Path.write_bytes

                def unavailable(path, content):
                    if path.name == "manifest":
                        raise OSError(errno.ENOSPC, "quota")
                    return original(path, content)

                with monkeypatch.context() as mp:
                    mp.setattr(Path, "write_bytes", unavailable)
                    failed = await c.post(
                        url + "/materials", json={"files": files, "request_id": key()}
                    )
                    assert (
                        failed.status_code == 507
                        and failed.json()["detail"] == "snapshot_disk_full"
                    )
                    assert not (await c.get(url + "/desk")).json()["baseline"]
            baseline = await post(c, url + "/materials", files=files)
            grant = await post(
                c,
                url + "/grants",
                agent_id=aid,
                goal=tenant,
                mode="read",
                baseline=baseline["id"],
                paths=list(files),
            )
            plans[tenant] = {
                "agent_id": aid,
                "label": tenant,
                "grant": grant["id"],
                "goal": tenant,
                "stage": "check",
                "acceptance": "evidence",
            }
            rid = (await send(c, home, key(), tenant))["id"]
            row = await wait(c, rid, {"waiting_user"})
            step = row["collaboration"]["steps"][0]
            await post(
                c,
                f"/runs/{rid}/delegations/" + step["id"] + "/actions",
                action="approve",
                reason="test",
                version=row["version"],
            )
            return url, rid

        async def cancel(rid):
            async with asyncio.timeout(15):
                while True:
                    row = (await c.get("/runs/" + rid)).raise_for_status().json()
                    response = await c.post(
                        "/runs/" + rid + "/cancel",
                        json={"request_id": key(), "version": row["version"]},
                    )
                    if response.status_code != 409:
                        response.raise_for_status()
                        break
                    await asyncio.sleep(0.05)

        try:
            a, aroot = await submit("alpha")
            await asyncio.wait_for(blocked.wait(), 15)
            b, broot = await submit("beta")
            await asyncio.wait_for(entered.wait(), 15)
            assert (await c.get(a + "/operations")).status_code in {403, 404}
            assert (await c.get(b + "/operations")).json()["workers"] == {"running": 1}
            await cancel(broot)
            release.set()
            await wait(c, broot, {"canceled"})
            c.headers["test-tenant"] = "alpha"
            await until(c, aroot, lambda plan: plan["steps"][0]["state"] == "pending")
            assert not (await c.get(a + "/workers")).json()
            await cancel(aroot)
            await wait(c, aroot, {"canceled"})
            assert receipts_seen == ["beta"]
        finally:
            release.set()
