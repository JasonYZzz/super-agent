"""Stop isolated offline API processes at durable boundaries and verify the same root."""

import argparse
import asyncio
import os
import tempfile
from contextlib import AsyncExitStack
from pathlib import Path

from test_core_runs import assistant
from test_core_runs import send as chat
from test_delegation_recovery import member
from test_groups import key

from super_agent.demo import build_demo_app
from super_agent.migrate import migrate
from super_agent.settings import Settings

POINTS = ("outbox", "linked", "approval", "frozen", "publishing", "published")


def build_fault_app():
    """Only loaded in the disposable child's uvicorn factory. No hooks in production."""
    from super_agent.delegations import scheduler
    from super_agent.run_store import RunStore
    from super_agent.runs import CoreRuns

    marker = Path(os.environ["DELEGATION_CRASH_MARKER"])
    point = marker.name
    assert point in POINTS

    async def park(rid):
        marker.write_text(rid)
        await asyncio.Event().wait()

    dispatch = scheduler.dispatch
    tick = CoreRuns.chat_tick
    move = RunStore.move

    async def fault_dispatch(core, row, step):
        if point == "outbox":
            await park(row["id"])
        await dispatch(core, row, step)
        if point == "linked":
            await park(row["id"])

    async def fault_tick(core, row):
        if point == "frozen" and row["data"].get("review_input"):
            await park(row["id"])
        await tick(core, row)

    async def fault_move(store, row, state, detail, **kwargs):
        publishing = state == "succeeded" and row["data"].get("collaboration")
        if point == "publishing" and publishing:
            await park(row["id"])
        result = await move(store, row, state, detail, **kwargs)
        if point == "published" and publishing and result:
            await park(row["id"])
        return result

    scheduler.dispatch = fault_dispatch
    CoreRuns.chat_tick = fault_tick
    RunStore.move = fault_move
    return build_demo_app()


async def check(directory, url, redis, cold):
    from verify_group_replicas import replica

    directory = Path(directory)
    settings = Settings(
        data_dir=directory / "data",
        group_mode="on",
        multi_bot_mode="on",
        database_url=url,
        redis_url=redis,
    )
    await migrate(settings)
    action = approval = receipt = None
    async with AsyncExitStack() as stack:

        async def start(index):
            marker = directory / POINTS[index] if index < len(POINTS) else None
            return await stack.enter_async_context(replica(directory, url, redis, marker=marker))

        proc, client = await start(0)
        for index, point in enumerate(POINTS):
            marker = directory / point
            if point == "outbox":
                home = await assistant(client)
                ids = [await member(client, n) for n in ("A", "B", "C")]
                rid = (await chat(client, home, key(), "镜湖离线演练 " + " ".join(ids)))["id"]
                root = "/runs/" + rid
            if point == "frozen":
                assert action and approval
                receipt = (await client.post(action, json=approval)).raise_for_status().json()
            async with asyncio.timeout(100):
                while True:
                    row = (await client.get(root, timeout=15)).raise_for_status().json()
                    plan = row.get("collaboration", {})
                    if point == "approval":
                        if row["state"] == "waiting_user" and plan.get("accepted") == 2:
                            pending = next(s for s in plan["steps"] if s.get("approval_pending"))
                            action = root + "/delegations/" + pending["id"] + "/actions"
                            approval = {
                                "version": row["version"],
                                "action": "approve",
                                "request_id": key(),
                                "reason": "恢复审批",
                            }
                            break
                    elif marker.exists() and marker.read_text() == rid:
                        break
                    assert row["state"] not in {"failed", "canceled", "waiting_reconciliation"}, (
                        row["state"]
                    )
                    await asyncio.sleep(0.2)
            if point in ("outbox", "linked"):
                audit = (await client.get(root + "/collaboration/audit")).raise_for_status().json()
                assert sum(bool(a["child"]) for a in audit["attempts"]) == int(point == "linked")
            if point == "published":
                assert row["state"] == "succeeded"
            else:
                assert row["result"] is None
            # In overlap mode the successor is already healthy and polling when
            # we kill the predecessor. Cold mode leaves no service alive in between.
            stopped = proc
            if not cold:
                proc, client = await start(index + 1)
                assert stopped.returncode is None and proc.returncode is None
            stopped.kill()
            await asyncio.wait_for(stopped.wait(), timeout=15)
            print("Stopped", point, row["state"], plan["accepted"], flush=True)
            if cold:
                proc, client = await start(index + 1)

        assert receipt == (await client.post(action, json=approval)).raise_for_status().json()
        result = (await client.get(root)).raise_for_status().json()
        assert result["state"] == "succeeded" and result["collaboration"]["accepted"] == 3
        audit = (await client.get(root + "/collaboration/audit")).raise_for_status().json()
        assert len(audit["receipts"]) == len(audit["attempts"]) == 3
        assert len({a["child"] for a in audit["attempts"]}) == 3
        assert len(audit["reviews"]) == 1 and audit["reviews"][0]["publication"]
        assert len(audit["calls"]) == 6
        print(
            "Passed six process kills, three distinct children, one review and publication",
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--postgres", action="store_true")
    parser.add_argument("--cold", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as d:
        if args.postgres:
            from verify_group_replicas import disposable_database

            with disposable_database(d) as (url, redis):
                asyncio.run(check(d, url, redis, args.cold))
        else:
            asyncio.run(check(d, None, None, args.cold))
