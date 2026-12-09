import asyncio

from test_core_runs import assistant, send, wait
from test_service import running

from super_agent.settings import Settings

CSV = b"ticket_id,expected,actual,evidence\nA,10.00,9.00,receipt-1\nA,1,1,\n"


async def uploaded(client, data=CSV):
    return (
        (await client.post("/run-inputs", files={"file": ("tickets.csv", data, "text/csv")}))
        .raise_for_status()
        .json()
    )


async def test_review_publish_after_restart(tmp_path):
    cfg = Settings(data_dir=tmp_path, team_runs=True)
    async with running(cfg) as (_, client):
        home = await assistant(client)
        asset = await uploaded(client)
        options = {"team_profile": "ticket-review-v1", "attachments": [asset]}
        row = await send(client, home, "review", "核查", **options)
        rid = row["id"]
        assert (await send(client, home, "review", "核查", **options))["id"] == rid
        row = await wait(client, rid, {"waiting_user"})
        assert row["reason"] == "team_approval", row
        assert len({m["session_id"] for m in row["team"]["members"]}) == 2
        assert row["usage"]["model_calls"] == 2
        draft = (await client.get(f"/runs/{rid}/draft")).raise_for_status().content
        assert all(w.encode() in draft for w in ["工单号重复", "缺少凭据", "-1.00", "receipt-1"])
    async with running(cfg) as (_, client):
        command = {"version": row["version"], "request_id": "publish"}
        approvals = await asyncio.gather(
            *(client.post(f"/runs/{rid}/approve", json=command) for _ in range(2))
        )
        assert all(r.raise_for_status().json()["state"] == "succeeded" for r in approvals)
        assert (
            await client.get(f"/runs/{rid}/files", params={"path": "ticket-review.md"})
        ).raise_for_status().content == draft


async def test_member_retry_input_revision_and_tamper(tmp_path, monkeypatch):
    from super_agent import team_runs

    validate = team_runs.validate
    failed = []

    def fail_first_accounting(role, rows, text):
        if role == "accounting" and not failed:
            failed.append(True)
            raise ValueError("复算错误")
        return validate(role, rows, text)

    monkeypatch.setattr(team_runs, "validate", fail_first_accounting)
    async with running(Settings(data_dir=tmp_path, team_runs=True)) as (app, client):
        home = await assistant(client)
        asset = await uploaded(client)
        row = await send(
            client, home, "start", "核查", team_profile="ticket-review-v1", attachments=[asset]
        )
        rid = row["id"]
        row = await wait(client, rid, {"waiting_user"})
        assert row["reason"] == "team_retry"
        assert not row["draft_available"]
        base = f"/runs/{rid}"
        cmd = {"version": row["version"], "request_id": "retry"}
        assert (await client.post(base + "/approve", json=cmd)).status_code == 409
        (await client.post(base + "/assignments/accounting/retry", json=cmd)).raise_for_status()
        row = await wait(client, rid, {"waiting_user"})
        assert row["reason"] == "team_approval"
        assert row["usage"]["model_calls"] == 3
        original = {m["role"]: m for m in row["team"]["members"]}
        replacement = await uploaded(client, CSV.replace(b"receipt-1", b"invoice-2"))
        revised = await send(
            client, home, "correction", "", reply_to=rid, attachments=[replacement]
        )
        assert not revised["draft_available"]
        assert (
            await client.post(
                base + "/approve", json={"version": row["version"], "request_id": "obsolete"}
            )
        ).status_code == 409
        row = await wait(client, rid, {"waiting_user"})
        assert row["team"]["revision"] == 2 and row["usage"]["model_calls"] == 4
        members = {m["role"]: m for m in row["team"]["members"]}
        assert original["accounting"]["session_id"] == members["accounting"]["session_id"]
        assert original["evidence"]["session_id"] != members["evidence"]["session_id"]
        core = app.state.core_runs
        saved = await core.store.one(id=rid)
        assert (
            await client.get(base + "/attachments/0", params={"revision": 1})
        ).status_code == 409
        source = core.files / "inputs" / saved["owner"] / replacement["asset"]
        original_bytes = source.read_bytes()
        source.write_bytes(CSV)
        invalid = {"version": row["version"], "request_id": "stale-file"}
        assert (await client.post(base + "/approve", json=invalid)).status_code == 409
        source.write_bytes(original_bytes)
        (core.folder(saved, "deliveries") / saved["data"]["draft"]).write_bytes(b"changed")
        assert (await client.get(base + "/draft")).status_code == 409
        assert (
            await client.post(
                base + "/approve", json={"version": row["version"], "request_id": "tamper"}
            )
        ).status_code == 409


async def test_parallel_cancel_and_reconcile(tmp_path, monkeypatch):
    import asyncio

    from super_agent.demo_model import DemoModel

    called = []
    release = asyncio.Event()
    entered = asyncio.Event()
    original = DemoModel._call_api

    async def hold(model, name, messages, **kwargs):
        assert not kwargs.get("tools")
        called.append(messages[0].get_content_blocks("text")[0].text.splitlines()[0])
        if len(called) == 2:
            entered.set()
        await release.wait()
        return await original(model, name, messages, **kwargs)

    monkeypatch.setattr(DemoModel, "_call_api", hold)
    cfg = Settings(data_dir=tmp_path, team_runs=True, team_call_timeout=3)
    async with running(cfg) as (_app, client):
        home = await assistant(client)
        rid = (
            await send(
                client,
                home,
                "parallel",
                "核查",
                attachments=[await uploaded(client)],
                team_profile="ticket-review-v1",
            )
        )["id"]
        await asyncio.wait_for(entered.wait(), 10)
        row = (await client.get("/runs/" + rid)).json()
        (
            await client.post(
                f"/runs/{rid}/cancel", json={"version": row["version"], "request_id": "cancel"}
            )
        ).raise_for_status()
        row = await wait(client, rid, {"waiting_reconciliation"})
        assert row["reason"] == "team_cancel"
        assert row["usage"]["model_calls"] == 0
        cmd = {"request_id": "recheck", "version": row["version"]}
        assert (await client.post(f"/runs/{rid}/recheck", json=cmd)).status_code == 409
        # A late provider ledger entry arrives independently, after the worker's timeout.
        for step in row["team"]["members"]:
            ledger = {
                "operation": step["operation"],
                "reference": "invoice-" + step["role"],
                "input_tokens": 8,
                "output_tokens": 4,
                "model_calls": 1,
            }
            for _ in range(2):
                (
                    await client.post(f"/runs/{rid}/assignments/{step['role']}/ledger", json=ledger)
                ).raise_for_status()
        (await client.post(f"/runs/{rid}/recheck", json=cmd)).raise_for_status()
        row = await wait(client, rid, {"canceled"})
        assert row["tokens"] == 24 and not row["draft_available"]
        assert len(set(called)) == 2


async def test_budget_and_admission(tmp_path):
    cfg = Settings(data_dir=tmp_path, team_runs=True, run_token_budget=1000)
    async with running(cfg) as (app, client):
        home = await assistant(client)
        options = {"team_profile": "ticket-review-v1", "attachments": [await uploaded(client)]}
        request = dict(options, session_id=home["session_id"], request_id="bad", text="核查")
        assert (
            await client.post(
                "/assistant/messages",
                json={**request, "attachments": [await uploaded(client, b"bad")]},
            )
        ).status_code == 422
        app.state.core_runs.cfg.team_runs = False
        assert (await client.post("/assistant/messages", json=request)).status_code == 503
        app.state.core_runs.cfg.team_runs = True
        rid = (await send(client, home, "small-budget", "核查", **options))["id"]
        row = await wait(client, rid, {"waiting_user"})
        assert row["reason"] == "budget" and row["tokens"] == 0
        for n in range(5):
            if row["reason"] == "team_approval":
                break
            (
                await client.post(
                    f"/runs/{rid}/extend",
                    json={"version": row["version"], "request_id": f"extend{n}"},
                )
            ).raise_for_status()
            row = await wait(client, rid, {"waiting_user"})
        assert row["reason"] == "team_approval" and row["usage"]["model_calls"] == 2


async def test_avatar_catalog_persistence(tmp_path):
    import hashlib
    from pathlib import Path

    from super_agent.migrate import migrate

    cfg = Settings(data_dir=tmp_path)
    async with running(cfg) as (_, client):
        home = await assistant(client)
        catalog = (await client.get("/bot-avatars")).raise_for_status().json()["catalog"]
        root = Path(__file__).resolve().parents[1] / "web_ui/frontend/public/bot-avatars"
        assert (
            len(
                {
                    hashlib.sha256((root / (c["id"] + ".webp")).read_bytes()).digest()
                    for c in catalog
                }
            )
            == 20
        )
        put = "/bot-avatars/" + home["agent_id"]
        assert (await client.post(put, json={"avatar_id": "unknown"})).status_code == 422
        (await client.post(put, json={"avatar_id": "fox"})).raise_for_status()
    await migrate(cfg)
    await migrate(cfg)
    async with running(cfg) as (_, client):
        assert (await client.get("/bot-avatars")).json()["choices"][home["agent_id"]] == "fox"


async def test_recover_pre_call_and_expire_waiting_approval(tmp_path, monkeypatch):
    import asyncio
    import time

    from super_agent.team_runs import TeamRuns

    cfg = Settings(data_dir=tmp_path, team_runs=True)
    acquired = asyncio.Event()
    real = TeamRuns.execute

    async def crash_before_setup(*_):
        acquired.set()

    monkeypatch.setattr(TeamRuns, "execute", crash_before_setup)
    async with running(cfg) as (app, client):
        home = await assistant(client)
        rid = (
            await send(
                client,
                home,
                "takeover",
                "核查",
                attachments=[await uploaded(client)],
                team_profile="ticket-review-v1",
            )
        )["id"]
        await asyncio.wait_for(acquired.wait(), 5)
    monkeypatch.setattr(TeamRuns, "execute", real)
    # Advance only the saved lease clock to simulate resuming the following day.
    from super_agent.records import service_engine
    from super_agent.run_store import RunStore

    engine = service_engine(cfg.sql_url)
    try:
        store = RunStore(engine)
        row = await store.one(id=rid)
        team = row["data"]["team"]
        for step in team["steps"].values():
            if step["state"] == "preparing":
                step["expires"] = time.time() - 86400
        assert await store.move(row, "running", "恢复测试", team=team)
    finally:
        await engine.dispose()
    async with running(cfg) as (app, client):
        row = await wait(client, rid, {"waiting_user"})
        assert row["reason"] == "team_approval" and row["usage"]["model_calls"] == 2
        core = app.state.core_runs
        row = await core.store.one(id=rid)
        row = await core.store.move(row, "waiting_user", "截止时间到期", deadline=time.time() - 1)
        assert (
            await client.post(
                f"/runs/{rid}/approve", json={"version": row["version"], "request_id": "expired"}
            )
        ).status_code == 409
        final = await wait(client, rid, {"failed"})
        assert final["usage"]["model_calls"] == 2 and final["result"] is None


def test_contract_rejects_bad_evidence_and_rounding():
    import json

    import pytest

    from super_agent.ticket_review import demo_answer, material, report, validate

    rows = [
        {"record": 1, "ticket_id": "R", "evidence": "待补充", "expected": "0.10", "actual": "0.30"}
    ]
    notes = {}
    for role in ("evidence", "accounting"):
        values = material(rows, role)
        response = json.loads(demo_answer({"role": role, "records": values}))
        wrong = dict(response[0])
        if role == "accounting":
            wrong["difference"] = "0.19"
        else:
            wrong["quote"] = "未知"
            response[0]["sufficient"] = False
        with pytest.raises(ValueError):
            validate(role, values, json.dumps([wrong]))
        notes[role] = validate(role, values, json.dumps(response))
    _, result = report(rows, notes, "a" * 64, 1)
    assert "凭据不足，待人工核实".encode() in result and b"0.20" in result


async def test_upgrade_legacy_local_snapshot(tmp_path):
    from super_agent.migrate import migrate
    from super_agent.records import agent_avatars, team_receipts

    cfg = Settings(data_dir=tmp_path)
    async with running(cfg) as (app, client):
        home = await assistant(client)
        old = await send(client, home, "legacy", "你好")
        old = await wait(client, old["id"], {"succeeded"})
        # The previous release had the same native tables and neither of these two harness tables.
        async with app.state.engine.begin() as conn:
            await conn.run_sync(team_receipts.drop)
            await conn.run_sync(agent_avatars.drop)
    await migrate(cfg)
    await migrate(cfg)
    async with running(cfg) as (_, client):
        assert (await send(client, home, "legacy", "你好"))["result"] == old["result"]
        assert len((await client.get("/bot-avatars")).raise_for_status().json()["catalog"]) == 20
