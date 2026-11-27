"""Run once before starting production replicas."""

import asyncio

from agentscope.app.storage import AsyncSQLAlchemyStorage

from .records import metadata, service_engine
from .settings import Settings


async def migrate(cfg):
    cfg.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    engine = service_engine(cfg.sql_url)
    try:
        async with (
            AsyncSQLAlchemyStorage(
                cfg.sql_url, engine=engine, create_tables=False, auto_migrate=True
            ),
            engine.begin() as conn,
        ):
            await conn.run_sync(metadata.create_all)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(migrate(Settings()))
