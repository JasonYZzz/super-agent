"""Owner-scoped command journal, attempt outbox and immutable evidence."""

import time

from fastapi import HTTPException
from sqlalchemy import (
    JSON,
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    UniqueConstraint,
    insert,
    select,
    update,
)

from ..groups.store import digest, one
from ..records import insert_once, metadata, runs

VERSION = 1
schema = Table(
    "harness_delegation_schema",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("version", Integer, nullable=False),
)


def scoped(name, *columns):
    return Table(
        "harness_delegation_" + name,
        metadata,
        Column("root", String(32), ForeignKey(runs.c.id, ondelete="CASCADE"), primary_key=True),
        Column("owner", String(160), nullable=False),
        Column("created", Float, nullable=False, default=time.time),
        *columns,
    )


commands = scoped(
    "commands",
    Column("key", String(128), primary_key=True),
    Column("fingerprint", String(64), nullable=False),
    Column("result", JSON),
)
plans = scoped(
    "plans", Column("version", Integer, primary_key=True), Column("snapshot", JSON, nullable=False)
)
attempts = scoped(
    "attempts",
    Column("step", String(32), primary_key=True),
    Column("number", Integer, primary_key=True),
    Column("agent", String(255), nullable=False),
    Column("session", String(32), unique=True, nullable=False),
    Column("child", String(32), unique=True),
    Column("state", String(32), nullable=False),
    Column("payload", JSON, nullable=False),
    Column("due", Float, nullable=False),
    Column("lease", Integer, nullable=False, default=0),
    Index("ix_member_pending", "owner", "agent", "state"),
    Index("ix_attempt_due", "state", "due"),
)
calls = scoped(
    "calls",
    Column("id", String(64), primary_key=True),
    Column("child", String(32), nullable=False, index=True),
    Column("state", String(20), nullable=False),
    Column("tokens", Integer),
    Column("usage", JSON),
)
receipts = scoped(
    "receipts",
    Column("step", String(32), primary_key=True),
    Column("number", Integer, primary_key=True),
    Column("source", String(64), unique=True, nullable=False),
    Column("report", JSON, nullable=False),
    Column("digest", String(64), nullable=False),
)
reviews = scoped(
    "reviews",
    Column("id", String(64), primary_key=True),
    Column("version", Integer, nullable=False),
    Column("evidence", JSON, nullable=False),
    Column("publication", JSON),
    UniqueConstraint("root", "version"),
)


async def initialize(conn):
    await conn.execute(insert_once(schema, {"id": 1, "version": VERSION}, conn.dialect.name))


async def ready(conn):
    if await conn.scalar(select(schema.c.version).filter_by(id=1)) != VERSION:
        return False
    for table in (commands, plans, attempts, calls, receipts, reviews, objects, capacity):
        await conn.execute(select(table).limit(0))
    return True


def scope(row):
    return {"owner": row["owner"], "root": row["id"]}


def condition(row, step):
    return dict(**scope(row), step=step["id"], number=step["attempt"])


async def lock(conn, row):
    # Take the same write lock on SQLite and PostgreSQL before checking the revision.
    where = {"id": row["id"], "owner": row["owner"]}
    await conn.execute(update(runs).filter_by(**where).values(version=runs.c.version))
    current = await one(conn, runs, **where)
    if not current:
        raise HTTPException(404, "任务不存在")
    return current


async def link(conn, child, ref):
    current = await lock(conn, {"owner": child["owner"], "id": ref["root"]})
    if current["state"] not in {"running", "waiting_user"}:
        raise HTTPException(409, "根任务已停止")
    step = next(
        (
            s
            for s in current["data"]["collaboration"]["steps"]
            if s["id"] == ref["step"] and s["attempt"] == ref["number"]
        ),
        None,
    )
    if not step or step["state"] != "pending":
        raise HTTPException(409, "原委托已失效")
    await verify(conn, current, step)
    if step.get("grant"):
        from .workspace import link_worker

        await link_worker(conn, child, step)
    result = await conn.execute(
        update(attempts)
        .filter_by(
            **ref,
            owner=child["owner"],
            session=child["session_id"],
            agent=child["agent_id"],
            state="dispatching",
            child=None,
        )
        .values(state="running", child=child["id"])
    )
    if not result.rowcount:
        raise HTTPException(409, "派发已失效")


async def snapshot(conn, row, plan):
    await conn.execute(insert(plans).values(**scope(row), version=plan["version"], snapshot=plan))


def evidence(plan):
    return [(s["id"], s["attempt"], s["state"], s.get("digest")) for s in plan["steps"]]


def review_id(plan):
    return digest([plan["version"], evidence(plan)])


async def verify(conn, row, step):
    from agentscope.app.storage._sql._tables import AgentRow, TeamRow

    from ..groups.bots import lock_profile

    owner = row["owner"]
    aid = step["agent_id"]
    if step.get("grant"):
        from .workspace import grant_for

        _, g = await grant_for(conn, owner, aid, step["grant"], lock=True)
        if g["data"].get("step") != step["id"] or g["data"]["baseline"] != step["baseline"]:
            raise HTTPException(403, "grant_changed")
    attempt = await one(conn, attempts, **condition(row, step))
    config = attempt["payload"]["config"]
    for target in ("*", aid):
        profile = await lock_profile(conn, owner, target)
        if profile["data"].get("paused") or (
            target == aid
            and profile["data"].get("authorization_version", profile["version"])
            != config["profile"]
        ):
            raise HTTPException(409, "成员授权已改变")
    agent = await conn.scalar(
        select(AgentRow.payload).filter_by(user_id=owner, id=aid, source="user").with_for_update()
    )
    if not agent or not agent["data"].get("chat_config", {}).get("invite_config", {}).get(
        "invitable"
    ):
        raise HTTPException(409, "成员已不可邀")
    if team_id := config.get("team_id"):
        team = await conn.scalar(
            select(TeamRow.payload)
            .filter_by(id=team_id, user_id=owner, session_id=row["session_id"])
            .with_for_update()
        )
        if not team or not any(
            m["agent_id"] == aid and m["owner_id"] == owner for m in team["data"]["members"]
        ):
            raise HTTPException(409, "成员已退出团队")
    if step["state"] == "accepted":
        report = await one(conn, receipts, **condition(row, step))
        if not report or digest(report["report"]) != step["digest"]:
            raise HTTPException(409, "证据已改变")


async def publish(conn, row, data):
    plan = data["collaboration"]
    # Lock project scopes in stable order before any profile locks. A revoke
    # either wins before this check or waits for the publication to commit.
    from .access import project

    scopes = {s["project"] for s in plan["steps"] if s.get("project") and s["state"] == "accepted"}
    for pid in sorted(scopes):
        await project(conn, pid, row["owner"], lock=True)
    for step in sorted(plan["steps"], key=lambda step: step["agent_id"]):
        if step["state"] == "accepted":
            await verify(conn, row, step)
    result = await conn.execute(
        update(reviews)
        .filter_by(**scope(row), id=review_id(plan))
        .where(reviews.c.publication.is_(None))
        .values(
            publication={
                "at": time.time(),
                "result": digest(data["result"]),
                "files": {output["ref"]: output["digest"] for output in data.get("outputs", [])},
                "artifacts": data["result"].get("files", {}),
                "resolution": digest(plan.get("resolution")),
                "version": row["version"] + 1,
            }
        )
    )
    if not result.rowcount:
        raise HTTPException(409, "复核版本已改变")


# Project-scoped records outlive ephemeral workers and their private sessions.
objects = Table(
    "harness_collaboration_object",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("project", String(32), ForeignKey("harness_project.id"), nullable=False),
    Column("owner", String(160), nullable=False),
    Column("kind", String(32), nullable=False),
    Column("state", String(32), nullable=False),
    Column("version", Integer, nullable=False),
    Column("created", Float, nullable=False),
    Column("updated", Float, nullable=False),
    Column("data", JSON, nullable=False),
    Index("ix_collaboration_project", "project", "owner", "kind", "state"),
)

capacity = Table(
    "harness_collaboration_capacity",
    metadata,
    Column("tenant", String(160), primary_key=True),
    Column("seen", Float, nullable=False),
)
