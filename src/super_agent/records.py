"""Plugin metadata only. AgentScope owns sessions, messages and scheduling."""

from agentscope.app.storage._sql._tables import AgentRow, SessionRow, SkillRow
from sqlalchemy import (
    JSON,
    Column,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    MetaData,
    PrimaryKeyConstraint,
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
memory_history = Table(
    "harness_memory_history",metadata,
    Column("revision",String(32),primary_key=True),
    Column("owner",String(160),nullable=False),
    Column("agent",String(255),ForeignKey(AgentRow.id,ondelete="CASCADE"),nullable=False),
    Column("topic",String(64),nullable=False),
    Column("snapshot",JSON,nullable=False),
    Column("modified",Float,nullable=False),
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
# A summary of a session's older work and what it covers. Only committed rows are ever read.
context_checkpoints = Table(
    "harness_context_checkpoint",
    metadata,
    Column("owner", String(160), nullable=False),
    Column(
        "session", String(160), ForeignKey(SessionRow.id, ondelete="CASCADE"), nullable=False
    ),
    Column("generation", Integer, nullable=False),
    Column("parent", Integer),
    Column("revision", String(32), nullable=False),
    Column("cursor", Integer, nullable=False),
    Column("cursor_id", String(64), nullable=False),
    Column("messages", JSON, nullable=False),
    Column("blocks", Integer, nullable=False),
    Column("route", String(255), nullable=False),
    Column("policy_version", Integer, nullable=False),
    Column("tools", String(64), nullable=False),
    Column("skills", String(64), nullable=False),
    Column("summary", Text, nullable=False),
    Column("estimates", JSON, nullable=False),
    Column("status", String(16), nullable=False, index=True),
    Column("created", Float, nullable=False),
    PrimaryKeyConstraint("owner", "session", "generation"),
)
# The one checkpoint a session resumes from.
context_pointer = Table(
    "harness_context_pointer",
    metadata,
    Column("owner", String(160), primary_key=True),
    Column(
        "session",
        String(160),
        ForeignKey(SessionRow.id, ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("generation", Integer, nullable=False),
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

# Read receipts and source decisions are owned through their run or authenticated owner.
notice_reads = Table(
    "harness_notice_read",
    metadata,
    Column("run_id", String(32), ForeignKey(runs.c.id), primary_key=True),
    Column("seq", Integer, primary_key=True),
)
source_policies = Table(
    "harness_csv_policy",
    metadata,
    Column("owner", String(160), primary_key=True),
    Column("version", Integer, nullable=False),
    Column("mode", String(16), nullable=False),
)
source_events = Table(
    "harness_csv_event",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("owner", String(160), nullable=False, index=True),
    Column("thread", String(100), nullable=False),
    Column("external_id", String(100), nullable=False),
    Column("asset", String(64), nullable=False),
    Column("filename", String(200), nullable=False),
    Column("context", Text, nullable=False),
    Column("policy_version", Integer, nullable=False),
    Column("created", Float, nullable=False, index=True),
    Column("run_id", String(32), ForeignKey(runs.c.id), unique=True),
    Column("receipt", String(64)),
)

# Membership is independent of the native agent's workspace and its lifecycle.
projects = Table(
    "harness_project", metadata,
    Column("id", String(32), primary_key=True),
    Column("owner", String(160), nullable=False, index=True),
    Column("name", String(100), nullable=False),
    Column("root", Text),
    Column("managed", Integer, nullable=False),
    Column("notes", Text, nullable=False),
    Column("archived", Integer, nullable=False),
    Column("updated", Float, nullable=False),
    UniqueConstraint("owner", "root"),
)
project_sessions = Table(
    "harness_project_session", metadata,
    Column("session_id", String(160), ForeignKey(SessionRow.id, ondelete="CASCADE"), primary_key=True),
    Column("project_id", String(32), ForeignKey(projects.c.id), nullable=False, index=True),
)
report_labels = Table(
    "harness_report_label", metadata,
    Column("owner", String(160), primary_key=True),
    Column("session", String(160), primary_key=True),
    Column("path", String(320), primary_key=True),
    Column("title", String(160), nullable=False),
    Column("created", Float, nullable=False),
)
