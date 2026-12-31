"""Run offline multi-bot acceptance on two service instances sharing one store."""

import argparse
import asyncio
import tempfile
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path

import test_collaboration as groups
import test_delegation_completion as completion
import test_delegation_policy as policy
import test_delegation_recovery as recovery
import test_delegation_timing as timing
import test_mirror_lake as lake
import test_project_operations as operations
import test_project_sharing as sharing
from agentscope.message import TextBlock
from pytest import MonkeyPatch
from test_core_runs import answer, assistant, invoke, receipts, send, system_prompt, wait
from test_groups import key
from test_service import running
from verify_group_replicas import disposable_database

from super_agent.demo_model import DemoModel
from super_agent.settings import Settings


@asynccontextmanager
async def paired(cfg):
    async with running(cfg) as (app, client), running(cfg) as (_, observer):
        yield app, client
        # Both schedulers have been active throughout the scenario.
        assert (await observer.get("/readyz")).is_success


async def fanout(directory, mp, size):
    entered = asyncio.Event()
    release = asyncio.Event()
    reports = 0

    async def model(self, model_name, messages, **kwargs):
        nonlocal reports
        if "InspectionRole" in system_prompt(messages):
            if not any(r.name == "report_work" for r in receipts(messages)):
                reports += 1
                return answer(invoke("report_work", decision="answer", text="confirmed"))
        elif not entered.is_set():
            entered.set()
            await release.wait()
        return answer(TextBlock(text="review"))

    mp.setattr(DemoModel, "_call_api", model)
    cfg = Settings(data_dir=directory, multi_bot_mode="on")
    async with running(cfg) as (_, a), running(cfg) as (_, b):
        h = await assistant(a)
        ids = [await recovery.member(a, f"role-{i}") for i in range(size)]
        config = (await a.get("/sessions/", params={"agent_id": h["agent_id"]})).json()["sessions"][
            0
        ]["session"]["config"]["chat_model_config"]
        team = (
            (
                await a.post(
                    "/workbench/teams",
                    json={
                        "request_id": key(),
                        "leader": h["agent_id"],
                        "name": f"team-{size}",
                        "members": ids,
                        "model": config,
                    },
                )
            )
            .raise_for_status()
            .json()
        )
        row = await send(b, team, key(), "检查名册")
        root = "/runs/" + row["id"]
        try:
            await asyncio.wait_for(entered.wait(), 15)
            for i in range(0, size, 8):
                current = (await a.get(root)).raise_for_status().json()
                assert not current["result"]
                body = {
                    "version": current["version"],
                    "request_id": key(),
                    "tasks": [{"agent_id": aid, "goal": "check"} for aid in ids[i : i + 8]],
                }
                r = (await b.post(root + "/delegations", json=body)).raise_for_status()
                assert r.json()["collaboration"]["required"] == min(size, i + 8)
        finally:
            release.set()
        final = await wait(a, row["id"], {"succeeded"}, timeout=120)
        assert reports == final["collaboration"]["accepted"] == size
        audit = (await b.get(root + "/collaboration/audit")).raise_for_status().json()
        assert len(audit["receipts"]) == len(audit["attempts"]) == size
        assert len(audit["reviews"]) == 1 and audit["reviews"][0]["publication"]


async def project_matrix(directory, mp, kind):
    directory.mkdir()
    source = groups.code_source.__wrapped__(directory)
    if kind == "mirror":
        await lake.test_mirror_lake(directory, source, mp, 1)
    else:
        actors = sharing.actors.__wrapped__(mp)
        if kind == "operations":
            await operations.test_two_scanners_cleanup_and_restart(directory, source, mp, actors)
        elif kind == "rollback":
            await sharing.test_slack_thread_to_two_members_and_drain(directory, source, mp, actors)
        elif kind == "channels":
            await sharing.test_channels_human_approval_and_revoke(directory, source, mp, actors)


async def exercise(postgres, only=None):
    cases = [
        (completion, completion.test_leader_waits_for_all_replies, False),
        (completion, completion.test_leader_waits_for_all_replies, True),
        (timing, timing.test_staggered_review),
        (recovery, recovery.test_mixed_results_supplement_and_reassignment),
        (recovery, recovery.test_twenty_replays_out_of_order_partial_restart),
        (groups, groups.test_summary_preserves_limitations),
        (groups, groups.test_two_windows_original_offsets_and_stale_review),
        (policy, policy.test_single_remaining_member_call, 1, 0),
        (policy, policy.test_single_remaining_member_call, 0, 32000),
        (policy, policy.test_cached_member_tokens_and_provider_fee),
        (policy, policy.test_nested_worker_calls_share_the_member_budget),
        (policy, policy.test_member_summary_uses_root_ledger),
        (recovery, recovery.test_cancel_stops_siblings_while_member_requires_reconciliation),
        *((None, fanout, n) for n in (1, 3, 20)),
        (lake, project_matrix, "mirror"),
        (operations, project_matrix, "operations"),
        (sharing, project_matrix, "channels"),
        (sharing, project_matrix, "rollback"),
    ]
    if only:
        cases = [case for case in cases if case[1].__name__ == only]
        if not cases:
            raise ValueError("No matching case")
    for module, scenario, *args in cases:
        with tempfile.TemporaryDirectory() as d, MonkeyPatch.context() as mp:
            database = disposable_database(d) if postgres else nullcontext()
            with database as settings:
                if settings:
                    mp.setenv("HARNESS_DATABASE_URL", settings[0])
                    mp.setenv("HARNESS_REDIS_URL", settings[1])
                else:
                    mp.delenv("HARNESS_DATABASE_URL", raising=False)
                    mp.delenv("HARNESS_REDIS_URL", raising=False)
                if module:
                    mp.setattr(module, "running", paired)
                await scenario(Path(d) / "data", mp, *args)
                print("Passed", scenario.__name__, *args, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--postgres", action="store_true")
    parser.add_argument("--only")
    args = parser.parse_args()
    asyncio.run(exercise(args.postgres, args.only))
