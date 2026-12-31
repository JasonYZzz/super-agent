"""Two synthetic tenants on an isolated local database. No network or provider activity."""

import argparse
import asyncio
import json
import statistics
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from test_service import running

from super_agent.delegations.access import add, project, save
from super_agent.delegations.operations import admit
from super_agent.identity import Identity, Principal, owner_id
from super_agent.settings import Settings


async def identity(self, request):
    tenant = request.headers["test-tenant"]
    return Principal(owner_id("fixture", tenant, "same-name"), True, tenant)


async def exercise(seconds, interval):
    with tempfile.TemporaryDirectory() as temp, patch.object(Identity, "authenticate", identity):
        cfg = Settings(
            data_dir=Path(temp),
            multi_bot_projects=True,
            multi_bot_operations=True,
            multi_bot_mode="on",
        )
        async with running(cfg) as (app, c):
            targets = {}
            for tenant in ("alpha", "beta"):
                headers = {"test-tenant": tenant}
                pid = (
                    (await c.post("/projects", json={"name": "mirror"}, headers=headers))
                    .raise_for_status()
                    .json()["id"]
                )
                targets[tenant] = (pid, headers)
            engine = app.state.engine

            async def submit(tenant):
                job = {"tenant": tenant, "model": "offline", "limit": 4, "model_limit": 2}
                async with engine.begin() as conn:
                    p = await project(conn, targets[tenant][0], lock=True)
                    try:
                        await admit(conn, job)
                    except HTTPException as exc:
                        assert exc.status_code == 429
                        return None
                    return await add(conn, p, "worker", dict(**job, overlay={}), "running")

            start = time.monotonic()
            timings = []
            while True:
                tick = time.monotonic()
                burst = await asyncio.gather(*(submit("alpha") for _ in range(8)), submit("beta"))
                assert sum(r is not None for r in burst) == 3 and burst[-1]
                for tenant, (pid, headers) in targets.items():
                    url = f"/project-collaboration/{pid}/operations"
                    body = (await c.get(url, headers=headers)).raise_for_status().json()
                    assert body["workers"]["running"] == (2 if tenant == "alpha" else 1)
                    assert (
                        await c.get(
                            url, headers={"test-tenant": ("beta" if tenant == "alpha" else "alpha")}
                        )
                    ).status_code == 403
                async with engine.begin() as conn:
                    for w in burst:
                        if w:
                            await save(conn, w, "canceled")
                timings.append(time.monotonic() - tick)
                elapsed = time.monotonic() - start
                if len(timings) % 12 == 1 or elapsed >= seconds:
                    print(
                        json.dumps(
                            {
                                "elapsed": round(elapsed, 2),
                                "rounds": len(timings),
                                "p50": round(statistics.median(timings), 3),
                                "p95": round(sorted(timings)[int(0.95 * (len(timings) - 1))], 3),
                                "refusals": 6 * len(timings),
                                "canceled": 3 * len(timings),
                            }
                        ),
                        flush=True,
                    )
                if elapsed >= seconds:
                    break
                await asyncio.sleep(min(interval, seconds - elapsed))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seconds", type=int, default=7200)
    parser.add_argument("--interval", type=float, default=15)
    options = parser.parse_args()
    asyncio.run(exercise(options.seconds, options.interval))
