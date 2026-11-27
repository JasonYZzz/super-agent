"""Measure the local workspace lifecycle at concurrency two using discrete nearest-rank P95."""

import asyncio
import json
import math
import tempfile
import time
from collections import defaultdict
from pathlib import Path

from super_agent.app import build_app
from super_agent.plugins import WorkspaceTools
from super_agent.settings import Settings


async def measure():
    root = Path(".runtime/benchmark").resolve()
    root.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(dir=root))
    app = build_app(
        Settings(
            data_dir=directory,
            environment="local",
            workspace="local",
            database_url=None,
            redis_url=None,
            grants_file=None,
            mcp_url=None,
        )
    )
    timings = defaultdict(list)

    async def sample(index):
        agent = f"agent-{index}"
        session = f"session-{index}"
        workspace = f"workspace-{index}"
        manager = app.state.workspaces
        args = ("operator", agent, session, workspace)
        start = time.perf_counter()
        ws = await manager.get_workspace(*args)
        timings["cold_ms"].append(1000 * (time.perf_counter() - start))
        tools = WorkspaceTools(app.state.engine, "operator", session, ws)
        receipt = json.loads(await tools.publish_report("h" * 4096))
        start = time.perf_counter()
        await manager.close(workspace)
        timings["close_ms"].append(1000 * (time.perf_counter() - start))
        start = time.perf_counter()
        ws = await manager.get_workspace(*args)
        timings["reopen_ms"].append(1000 * (time.perf_counter() - start))
        root = Path(ws.workdir)
        assert (root / receipt["path"]).read_bytes() == b"h" * 4096
        timings["workspace_file_bytes"].append(
            sum(f.stat().st_size for f in root.rglob("*") if f.is_file())
        )

    async with app.router.lifespan_context(app):
        for i in range(0, 20, 2):
            await asyncio.gather(sample(i), sample(i + 1))
    result = {
        "samples": 20,
        "concurrency": 2,
        "report_bytes": 4096,
        "p95": {
            key: round(sorted(vals)[math.ceil(len(vals) * 0.95) - 1], 3)
            for key, vals in timings.items()
        },
    }
    (directory / "result.json").write_text(json.dumps(result, indent=2))
    print(directory / "result.json")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(measure())
