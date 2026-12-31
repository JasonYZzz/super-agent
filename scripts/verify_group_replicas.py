"""Disposable PostgreSQL, Redis and two API replicas. Run with PYTHONPATH=tests and uv --with pgserver."""

import argparse
import asyncio
import os
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import asynccontextmanager, contextmanager
from math import ceil
from pathlib import Path
from statistics import median

import httpx
from test_groups import make, path, send, wait
from test_service import running

from super_agent.migrate import migrate
from super_agent.settings import Settings


@asynccontextmanager
async def replica(d, url, redis, *, marker=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HARNESS_", "OTEL_"))}
    env.update(
        HARNESS_DATA_DIR=str(Path(d) / "data"),
        HARNESS_GROUP_MODE="on",
        HARNESS_MULTI_BOT_MODE="on",
    )
    if url:
        env.update(HARNESS_DATABASE_URL=url, HARNESS_REDIS_URL=redis)
    factory = "super_agent.demo:build_demo_app"
    if marker:
        factory = "verify_delegation_crashes:build_fault_app"
        env["PYTHONPATH"] = (
            str(Path(__file__).parent.resolve()) + os.pathsep + env.get("PYTHONPATH", "")
        )
        env["DELEGATION_CRASH_MARKER"] = str(marker)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "uvicorn",
            factory,
            "--factory",
            "--fd",
            str(sock.fileno()),
            "--no-access-log",
            env=env,
            pass_fds=(sock.fileno(),),
        )
        try:
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{sock.getsockname()[1]}", trust_env=False, timeout=30
            ) as client:
                for _ in range(400):
                    if proc.returncode is not None:
                        raise RuntimeError("API exited during startup")
                    try:
                        if (await client.get("/readyz", timeout=0.25)).is_success:
                            break
                    except httpx.TransportError:
                        pass
                    await asyncio.sleep(0.1)
                else:
                    raise TimeoutError("API did not start")
                yield proc, client
        finally:
            if proc.returncode is None:
                proc.kill()
            await asyncio.wait_for(proc.wait(), timeout=10)


async def check_crash(d, url, redis):
    async with replica(d, url, redis) as (first, a), replica(d, url, redis) as (second, b):
        g = await make(a)
        p = await send(a, g, "发布")
        (turn,) = await wait(b, g, p, ["waiting"])
        first.kill()
        await asyncio.wait_for(first.wait(), timeout=10)
        answer = "/workbench/turns/" + turn["id"] + "/answer"
        body = {
            "version": turn["version"],
            "request_id": "confirm",
            "decision": "allow",
            "action_id": turn["action"]["id"],
        }
        receipt = (await b.post(answer, json=body)).raise_for_status().json()
        second.kill()
        await asyncio.wait_for(second.wait(), timeout=10)
    async with replica(d, url, redis) as (_, c):
        assert (await c.post(answer, json=body)).raise_for_status().json() == receipt
        (turn,) = await wait(c, g, p, ["completed"])
        url = path(g) + "/assets/" + turn["delivery"]["id"]
        assert "发布" in (await c.get(url)).raise_for_status().text
        assert len((await c.get("/workbench/group-deliveries")).raise_for_status().json()) == 1
        print("Passed two process kills, replay, delivery and download")


async def check_member_crash(d, url, redis):
    """Stop one owner at approval and the survivor immediately after publication."""
    from test_core_runs import assistant
    from test_core_runs import send as chat
    from test_core_runs import wait as finish
    from test_delegation_recovery import member
    from test_groups import key

    async with replica(d, url, redis) as (first, a), replica(d, url, redis) as (second, b):
        home = await assistant(a)
        ids = [await member(a, name) for name in ("Combat", "Environment", "Encounter")]
        row = await chat(a, home, key(), "镜湖离线演练 " + " ".join(ids))
        rid = row["id"]
        root = "/runs/" + rid
        async with asyncio.timeout(60):
            while True:
                row = (await b.get(root)).raise_for_status().json()
                plan = row.get("collaboration", {})
                if row["state"] == "waiting_user" and plan.get("accepted") == 2:
                    break
                assert row["state"] not in {"failed", "canceled", "succeeded"}, row["state"]
                await asyncio.sleep(0.2)
        first.kill()
        await asyncio.wait_for(first.wait(), timeout=10)
        pending = next(s for s in plan["steps"] if s.get("approval_pending"))
        endpoint = root + "/delegations/" + pending["id"] + "/actions"
        cmd = {
            "action": "approve",
            "reason": "离线样例",
            "request_id": key(),
            "version": row["version"],
        }
        receipt = (await b.post(endpoint, json=cmd)).raise_for_status().json()
        result = await finish(b, rid, {"succeeded"}, timeout=60)
        second.kill()
        await asyncio.wait_for(second.wait(), timeout=10)
    async with replica(d, url, redis) as (_, c):
        assert (await c.post(endpoint, json=cmd)).raise_for_status().json() == receipt
        assert (await c.get(root)).raise_for_status().json() == result
        audit = (await c.get(root + "/collaboration/audit")).raise_for_status().json()
        assert len(audit["receipts"]) == len(audit["attempts"]) == 3
        assert len(audit["reviews"]) == 1 and audit["reviews"][0]["publication"]
        assert len(audit["calls"]) == 6
        print("Passed approval failover, publication restart and replay, three member receipts")


async def check_delegation(a, b):
    from unittest.mock import patch

    from agentscope.message import TextBlock
    from test_core_runs import answer, assistant, invoke, receipts, system_prompt
    from test_core_runs import send as chat
    from test_core_runs import wait as finish
    from test_delegation_recovery import member
    from test_groups import key

    from super_agent.demo_model import DemoModel

    home = await assistant(a)
    aid = await member(a)
    entered = asyncio.Event()
    release = asyncio.Event()
    reports = []

    async def model(self, model_name, messages, **kwargs):
        if "InspectionRole" in system_prompt(messages):
            if not any(x.name == "report_work" for x in receipts(messages)):
                reports.append(1)
                return answer(invoke("report_work", decision="answer", text="已核对"))
        else:
            entered.set()
            await release.wait()
        return answer(TextBlock(text="已完成"))

    with patch.object(DemoModel, "_call_api", model):
        root = await chat(a, home, key(), "审查")
        url = "/runs/" + root["id"]
        try:
            await asyncio.wait_for(entered.wait(), 10)
            current = (await b.get(url)).raise_for_status().json()
            body = {
                "request_id": key(),
                "version": current["version"],
                "tasks": [{"agent_id": aid, "goal": "检查"}],
            }
            results = await asyncio.gather(
                *(client.post(url + "/delegations", json=body) for client in (a, b) * 10)
            )
            assert len({r.raise_for_status().text for r in results}) == 1
        finally:
            release.set()
        result = await finish(b, root["id"], {"succeeded"}, timeout=45)
        assert result["collaboration"]["accepted"] == 1 and len(reports) == 1
        assert result == (await a.get(url)).raise_for_status().json()
    print("Passed multi-bot concurrent admission, single dispatch and review")


async def run(d, url, redis, samples):
    cfg = Settings(
        data_dir=Path(d) / "data",
        group_mode="on",
        multi_bot_mode="on",
        group_automations=True,
        group_connectors=["webhook"],
        database_url=url,
        redis_url=redis,
    )
    await migrate(cfg)
    await migrate(cfg)
    await check_crash(d, url, redis)
    await check_member_crash(d, url, redis)
    async with running(cfg) as (_, a), running(cfg) as (_, b):
        from test_collaboration import current, edit, post
        from test_groups import BASE, key

        await check_delegation(a, b)
        group = await edit(a, await make(a), relay=True)
        topic = await post(
            b, BASE + "/" + group["id"] + "/rooms", revision=group["revision"], name="P1"
        )
        first = await send(a, topic, "请教一个问题")
        replies = await wait(b, topic, first, ["completed"] * 3)
        assert any(t.get("kind") == "receipt" for t in replies)
        member = topic["members"][0]
        home = "/workbench/bots/" + member["agent_id"] + "/home"
        chats = await asyncio.gather(*(post(c, home, model=member["model"]) for c in (a, b)))
        assert chats[0] == chats[1]
        assign = "/workbench/posts/" + first["post_id"] + "/assign"
        body = {"member_id": member["id"], "request_id": key(), "revision": 1, "goal": "你好"}
        entries = await asyncio.gather(*(c.post(assign, json=body) for c in (a, b)))
        assert entries[0].raise_for_status().json() == entries[1].raise_for_status().json()
        result = await current(b, entries[0].json()["id"], {"succeeded"})
        assert len(result["history"]) == 1
        print("Passed P1 topic, receipt, concurrent home and assignment")
        from test_group_extensions import eventually, history, state

        plan = await state(
            a,
            await post(
                a,
                path(topic) + "/plans",
                member_id=member["id"],
                revision=1,
                title="Test",
                zone="UTC",
                text="check",
            ),
        )
        trigger = "/workbench/plans/" + plan["id"] + "/fire"
        deliveries = await asyncio.gather(
            *(post(c, trigger, version=2, event_id="same-source") for c in (a, b))
        )
        assert deliveries[0]["id"] == deliveries[1]["id"] and len(await history(b, plan["id"])) == 1
        hook = await state(
            b,
            await post(
                b,
                path(topic) + "/channels",
                revision=1,
                member_id=member["id"],
                provider="webhook",
                organization="test",
                resource="topics",
                actors=["human"],
                handle="bot",
                capabilities=["reply"],
            ),
        )
        endpoint = "/workbench/channels/" + hook["id"]
        payload = {
            "request_id": "same-event",
            "provider": "webhook",
            "organization": "test",
            "resource": "topics",
            "actor": "human",
            "thread": "root",
            "trigger": "event",
            "text": "check",
            "occurred": time.time(),
        }
        await asyncio.gather(*(post(c, endpoint + "/events", **payload) for c in (a, b)))
        e = await eventually(a, hook["id"], "approval")
        await post(a, endpoint + "/events/" + e["id"], action="approve")
        claims = await asyncio.gather(*(post(c, endpoint + "/claim") for c in (a, b)))
        assert sum(bool(r) for r in claims) == 1
        print("Passed P2 concurrent schedule, ingress and single outbound claim")
        for count in (2, 8, 32):
            times = []
            for sample in range(samples):
                start = time.monotonic()
                g = await make(a, ["测试" + str(i) for i in range(count)], mode="all")
                a1 = time.monotonic()
                p = await send(a, g, "@everyone hello")
                a2 = time.monotonic()
                await wait(b, g, p, ["completed"] * count)
                a3 = time.monotonic()
                timeline = path(g) + "/posts"
                snap = (await b.get(timeline)).raise_for_status().json()
                a4 = time.monotonic()
                assert len(snap["items"]) == 1 and len(snap["items"][0]["turns"]) == count
                p = await send(b, g, "@everyone 发布")
                await wait(a, g, p, ["waiting"] * count)
                a5 = time.monotonic()
                (
                    await a.post(
                        path(g) + "/stop",
                        json={
                            "request_id": "s" + f"{count}-{sample}",
                            "group_revision": g["revision"],
                        },
                    )
                ).raise_for_status()
                await wait(b, g, p, ["stopped"] * count)
                times.append([a1 - start, a2 - a1, a3 - a2, a4 - a3, time.monotonic() - a5])
            print(f"{count} members, {samples} samples, p50 / p95 milliseconds")
            for label, series in zip(
                ("setup", "send+replay", "completed", "snapshot", "stop"),
                zip(*times, strict=True),
                strict=True,
            ):
                print(
                    label,
                    round(median(series) * 1000, 1),
                    round(sorted(series)[ceil(len(series) * 0.95) - 1] * 1000, 1),
                )


@contextmanager
def disposable_database(d):
    import pgserver

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    r = subprocess.Popen(
        ["redis-server", "--port", str(port), "--bind", "127.0.0.1", "--save", "", "--dir", d],
        stdout=subprocess.DEVNULL,
    )
    try:
        with pgserver.get_server(d + "/postgres") as pg:
            assert r.poll() is None
            yield (
                pg.get_uri().replace("postgresql://", "postgresql+asyncpg://"),
                f"redis://127.0.0.1:{port}",
            )
    finally:
        r.terminate()
        r.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples", type=int, default=20)
    options = parser.parse_args()
    if options.samples < 1:
        parser.error("--samples must be positive")
    with tempfile.TemporaryDirectory() as d, disposable_database(d) as (url, redis):
        asyncio.run(run(d, url, redis, options.samples))
