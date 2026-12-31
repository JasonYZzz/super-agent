"""Run once before starting production replicas."""

import asyncio

from agentscope.app.storage import AsyncSQLAlchemyStorage
from sqlalchemy import inspect

from .delegations import store as delegation_store
from .groups import decisions  # noqa: F401 - register room decisions
from .groups.store import initialize_schema
from .records import metadata, service_engine
from .settings import Settings


async def migrate(cfg):
    cfg.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    engine = service_engine(cfg.sql_url)
    try:
        # Local service snapshots created with create_all predate Alembic tracking.
        # Keep their native schema managed the same way as local app startup.
        async with engine.connect() as conn:
            tables = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
        local_snapshot = (
            cfg.environment == "local" and "agents" in tables and "alembic_version" not in tables
        )
        async with (
            AsyncSQLAlchemyStorage(
                cfg.sql_url,
                engine=engine,
                create_tables=local_snapshot,
                auto_migrate=not local_snapshot,
            ),
            engine.begin() as conn,
        ):
            await conn.run_sync(metadata.create_all)
            await initialize_schema(conn)
            await delegation_store.initialize(conn)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(migrate(Settings()))
