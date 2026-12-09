"""Plugin metadata only. AgentScope owns sessions, messages and scheduling."""

from agentscope.app.storage._sql._tables import AgentRow, SkillRow
from sqlalchemy import (
    JSON,
    Column,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    event,
    select,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

metadata = MetaData()
bindings = Table(
    "harness_workspace_binding",
    metadata,
    Column("workspace", String(160), primary_key=True),
    Column("owner", String(160), nullable=False),
    Column("marker", String(64), nullable=False),
)
memory_notes = Table(
    "harness_memory_note",
    metadata,
    Column("owner", String(160), primary_key=True),
    Column("agent", String(255), ForeignKey(AgentRow.id, ondelete="CASCADE"), primary_key=True),
    Column("topic", String(64), primary_key=True),
    Column("kind", String(16), nullable=False),
    Column("description", String(160), nullable=False),
    Column("body", Text, nullable=False),
    Column("revision", String(32), nullable=False),
    Column("modified", Float, nullable=False),
)
skill_archives = Table(
    "harness_skill_archive",
    metadata,
    Column("skill_id", String(255), ForeignKey(SkillRow.id, ondelete="CASCADE"), primary_key=True),
    Column("archive", LargeBinary, nullable=False),
)
reports = Table(
    "harness_report",
    metadata,
    Column("owner", String(160), primary_key=True),
    Column("session", String(160), primary_key=True),
    Column("path", String(320), primary_key=True),
    Column("digest", String(64), nullable=False),
    Column("size", Integer, nullable=False),
)


def insert_once(table, values, dialect):
    insert = pg_insert if dialect == "postgresql" else sqlite_insert
    return insert(table).values(**values).on_conflict_do_nothing()


async def receipt(engine: AsyncEngine, owner: str, session: str, path: str):
    async with engine.connect() as conn:
        result = await conn.execute(
            select(reports).filter_by(owner=owner, session=session, path=path)
        )
        return result.mappings().one_or_none()


tickets = Table(
    "harness_ticket",
    metadata,
    Column("owner", String(160), primary_key=True),
    Column("number", String(64), primary_key=True),
    Column("description", String(2048), nullable=False),
    Column("status", String(32), nullable=False),
    Column("revision", Integer, nullable=False),
)
updates = Table(
    "harness_ticket_receipt",
    metadata,
    Column("operation", String(64), primary_key=True),
    Column("revision", Integer, nullable=False),
)


def service_engine(url):
    engine = create_async_engine(url, pool_pre_ping=True)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine.sync_engine, "connect")
        def enable_foreign_keys(connection, _record):
            cursor = connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys=ON")
            finally:
                cursor.close()

    return engine


# Run state and its public event are committed together under a revision check.

runs = Table(
    "harness_run",
    metadata,
    Column("id", String(32), primary_key=True),
    Column("owner", String(160), nullable=False),
    Column("request_id", String(128), nullable=False),
    Column("fingerprint", String(64), nullable=False),
    Column("agent_id", String(255), nullable=False),
    Column("session_id", String(255), nullable=False, index=True),
    Column("active_session", String(255), unique=True),
    Column("goal", Text, nullable=False),
    Column("state", String(40), nullable=False, index=True),
    Column("version", Integer, nullable=False),
    Column("created", Float, nullable=False),
    Column("updated", Float, nullable=False),
    Column("next_check", Float, nullable=False, index=True),
    Column("data", JSON, nullable=False),
    UniqueConstraint("owner", "request_id"),
)
team_receipts = Table(
    "harness_team_receipt",
    metadata,
    Column("operation", String(32), primary_key=True),
    Column("run_id", String(32), ForeignKey(runs.c.id), nullable=False, index=True),
    Column("payload", JSON, nullable=False),
)
agent_avatars = Table(
    "harness_agent_avatar",
    metadata,
    Column("agent_id", String(255), ForeignKey(AgentRow.id, ondelete="CASCADE"), primary_key=True),
    Column("owner", String(160), nullable=False, index=True),
    Column("avatar_id", String(64), nullable=False),
)
run_events = Table(
    "harness_run_event",
    metadata,
    Column("run_id", String(32), ForeignKey(runs.c.id), primary_key=True),
    Column("seq", Integer, primary_key=True),
    Column("state", String(40), nullable=False),
    Column("detail", Text, nullable=False),
    Column("created", Float, nullable=False),
)
