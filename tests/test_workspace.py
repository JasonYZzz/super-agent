import asyncio
import errno
import json
import sys
from pathlib import Path

import pytest
from agentscope.mcp import MCPClient, StdioMCPConfig
from agentscope.message import ToolResultBlock, UserMsg
from pydantic import ValidationError
from sqlalchemy import select

from super_agent.app import build_app
from super_agent.migrate import migrate
from super_agent.plugins import WorkspaceTools
from super_agent.records import reports, tickets, updates
from super_agent.settings import Settings


@pytest.fixture
async def app(tmp_path):
    instance = build_app(Settings(data_dir=tmp_path))
    async with instance.router.lifespan_context(instance):
        yield instance


async def test_workspace_mount_loss_and_recovery(app):
    manager = app.state.workspaces
    ws = await manager.get_workspace("owner", "alpha", "s1", "w1")
    root = Path(ws.workdir)
    path = json.loads(
        await WorkspaceTools(app.state.engine, "owner", "s1", ws).publish_report("retained")
    )["path"]
    await manager.close("w1")
    original = root.rename(root.with_name("original"))
    with pytest.raises(RuntimeError, match="restore"):
        await manager.get_workspace("owner", "alpha", "s1", "w1")
    other = await manager.get_workspace("owner", "beta", "s2", "w2")
    assert not (Path(other.workdir) / path).exists()
    await manager.close("w1")
    root.rename(root.with_name("empty-replacement"))
    original.rename(root)
    reopened = await manager.get_workspace("owner", "alpha", "s1", "w1")
    assert (Path(reopened.workdir) / path).read_text() == "retained"
    with pytest.raises(PermissionError):
        await manager.get_workspace("other", "alpha", "s3", "w1")


async def test_workspace_lease_holds_native_manager_until_release(app):
    manager = app.state.workspaces
    scope = {"user_id": "owner", "agent_id": "alpha", "session_id": "s1"}
    async with manager.lease_workspace(**scope, workspace_id="w1") as ws:
        assert ws.workspace_id == "w1"
        assert manager.native._held["w1"] == 1
        async with manager.lease_workspace(**scope, workspace_id="w1"):
            assert manager.native._held["w1"] == 2
        assert manager.native._held["w1"] == 1
    assert not manager.native._held

    with pytest.raises(RuntimeError, match="leave"):
        async with manager.lease_workspace(**scope, workspace_id="w1"):
            raise RuntimeError("leave")
    assert not manager.native._held


async def test_concurrent_reports_and_interrupted_write(app, monkeypatch):
    manager = app.state.workspaces
    ws = await manager.get_workspace("owner", "agent", "s1", "w")
    shared = await manager.get_workspace("owner", "agent", "s2", "w")
    assert ws.workdir == shared.workdir
    one, two = [WorkspaceTools(app.state.engine, "owner", s, ws) for s in ("s1", "s2")]
    backend = ws.get_backend()
    write = backend.write_file

    async def simulate_full_disk(path, data):
        if data == b"interrupted":
            await write(path, data[:2])
            raise OSError(errno.ENOSPC, "workspace quota")
        await write(path, data)

    monkeypatch.setattr(backend, "write_file", simulate_full_disk)
    failure, ok, repeated = await asyncio.gather(
        one.publish_report("interrupted"),
        two.publish_report("complete"),
        two.publish_report("complete"),
        return_exceptions=True,
    )
    assert isinstance(failure, OSError) and failure.errno == errno.ENOSPC
    assert json.loads(ok) == json.loads(repeated)
    async with app.state.engine.connect() as conn:
        assert list((await conn.execute(select(reports.c.session))).scalars()) == ["s2"]


async def test_ticket_receipts_and_stale_updates(app):
    engine = app.state.engine
    async with engine.begin() as conn:
        await conn.execute(
            tickets.insert().values(
                owner="A", number="T", description="Test", status="open", revision=1
            )
        )
    one = WorkspaceTools(engine, "A", "s1", None)
    two = WorkspaceTools(engine, "B", "s2", None)
    assert await two.lookup_ticket("T") == "Ticket not found"
    results = await asyncio.gather(*(one.update_ticket("T", 1, "resolved") for _ in range(6)))
    assert len(set(results)) == 1
    with pytest.raises(ValueError, match="revision"):
        await one.update_ticket("T", 1, "open")
    assert json.loads(await one.lookup_ticket("T"))["revision"] == 2
    async with engine.connect() as conn:
        assert len((await conn.execute(select(updates))).all()) == 1


async def test_workspace_resources_and_cleanup(app):
    ws = await app.state.workspaces.get_workspace("A", "alpha", "s1", "w")
    scope = {"agent_id": "alpha", "session_id": "s1"}
    assert "reporting" in [s.name for s in await ws.list_skills(agent_id="alpha")]
    client = MCPClient(
        name="catalog",
        is_stateful=True,
        mcp_config=StdioMCPConfig(
            command=sys.executable, args=[str(Path(__file__).with_name("reference_mcp.py"))]
        ),
    )
    await ws.add_mcp(client, **scope)
    await app.state.workspaces.get_workspace("A", "alpha", "s1", "w")
    assert client.trust_annotations is False
    app.state.workspaces.trusted_mcp_annotations = frozenset({"catalog"})
    await app.state.workspaces.get_workspace("A", "alpha", "s1", "w")
    assert client.trust_annotations is True
    assert await ws.list_mcps(agent_id="alpha", session_id="s2") == []
    tool = await client.get_tool("report_format")
    result = await tool()
    assert "UTF-8 Markdown" in str(result)
    await ws.remove_mcp("catalog", **scope)
    assert not await ws.list_mcps(**scope)
    a = await ws.offload_context("s1", [UserMsg("op", "first")])
    b = await ws.offload_tool_result(
        "s2", ToolResultBlock(id="long", name="example", output="data" * 1000)
    )
    assert "first" in Path(a).read_text() and Path(b).read_text() == "data" * 1000
    await ws.purge_session(agent_id="alpha", session_id="s1")
    assert not Path(a).exists() and Path(b).is_file()


async def test_repeatable_migration(tmp_path):
    cfg = Settings(data_dir=tmp_path)
    await migrate(cfg)
    await migrate(cfg)
    instance = build_app(cfg)
    async with instance.router.lifespan_context(instance), instance.state.engine.connect() as conn:
        assert not (await conn.execute(select(reports))).all()
        index = (
            await conn.exec_driver_sql("PRAGMA index_list('sessions')")
        ).all()
        assert any(row[1] == "ix_sessions_user_agent_created_id" for row in index)
        columns = (
            await conn.exec_driver_sql("PRAGMA index_info('ix_sessions_user_agent_created_id')")
        ).all()
        assert [row[2] for row in columns] == ["user_id", "agent_id", "created_at", "id"]


def test_production_config_rejects_development_defaults(tmp_path):
    with pytest.raises(ValidationError):
        Settings(data_dir=tmp_path, environment="production")


@pytest.mark.parametrize("backend", ["k8s", "docker"])
async def test_sandbox_assignment_per_session(tmp_path, backend):
    from super_agent.workspaces import make_manager

    manager = make_manager(Settings(data_dir=tmp_path, workspace=backend))
    first = await manager.assign_workspace_id(user_id="A", agent_id="agent", session_id="first")
    second = await manager.assign_workspace_id(user_id="A", agent_id="agent", session_id="second")
    assert first and second and first != second
