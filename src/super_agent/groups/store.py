"""One primary room per group. SQL is the authority for commands, delivery and replay."""

import hashlib
import json
import logging
import time
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import (
    JSON,
    Column,
    Float,
    Index,
    Integer,
    LargeBinary,
    String,
    Table,
    Text,
    UniqueConstraint,
    insert,
    select,
    update,
)

from ..records import insert_once, metadata

log = logging.getLogger(__name__)


def uid():
    return uuid4().hex


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def key(name="id"):
    return Column(name, String(64), primary_key=True)


def owner_column():
    return Column("owner", String(160), nullable=False)


def room_column():
    return Column("room", String(64), nullable=False)


# Roster is a versioned snapshot. A session is born with each membership and is never
# registered as a personal AgentScope chat. Its transcript is projected from posts/events.
schema = Table("harness_group_schema", metadata, key(), Column("version", Integer, nullable=False))
SCHEMA_VERSION = 3


async def initialize_schema(conn):
    await conn.execute(
        insert_once(schema, {"id": "groups", "version": SCHEMA_VERSION}, conn.dialect.name)
    )

    await conn.execute(
        update(schema)
        .where(schema.c.id == "groups", schema.c.version.in_([1, 2]))
        .values(version=SCHEMA_VERSION)
    )


async def schema_ready(conn):
    return await conn.scalar(select(schema.c.version).filter_by(id="groups")) == SCHEMA_VERSION


rooms = Table(
    "harness_group_room",
    metadata,
    key(),
    owner_column(),
    Column("config", JSON, nullable=False),
    Column("revision", Integer, nullable=False),
    Column("seq", Integer, nullable=False),
    Column("water", Integer, nullable=False),
    Column("seen", Integer, nullable=False),
    Column("updated", Float, nullable=False),
    Index("group_list", "owner", "updated"),
)
commands = Table(
    "harness_group_command",
    metadata,
    key(),
    owner_column(),
    Column("fingerprint", String(64), nullable=False),
    Column("result", JSON, nullable=False),
)
posts = Table(
    "harness_group_post",
    metadata,
    key(),
    owner_column(),
    room_column(),
    Column("seq", Integer, nullable=False),
    Column("text", Text, nullable=False),
    Column("created", Float, nullable=False),
    Column("assets", JSON, nullable=False),
    Column("audience", JSON, nullable=False),
    Column("water", Integer, nullable=False),
    UniqueConstraint("room", "seq"),
)
turns = Table(
    "harness_group_turn",
    metadata,
    key(),
    owner_column(),
    room_column(),
    Column("post", String(64), nullable=False),
    Column("seq", Integer, nullable=False),
    Column("session", String(64), nullable=False),
    Column("member", JSON, nullable=False),
    Column("attempt", Integer, nullable=False),
    Column("state", String(32), nullable=False),
    Column("version", Integer, nullable=False),
    Column("lease", String(64)),
    Column("expires", Float),
    Column("detail", JSON, nullable=False),
    Column("text", Text, nullable=False),
    Column("updated", Float, nullable=False),
    UniqueConstraint("post", "session", "attempt"),
    Index("group_delivery", "state", "expires", "updated"),
    Index("group_queue", "session", "seq", "state"),
)
events = Table(
    "harness_group_event",
    metadata,
    key("room"),
    Column("seq", Integer, primary_key=True),
    Column("kind", String(48), nullable=False),
    Column("post", String(64)),
    Column("operation", String(64)),
    Column("created", Float, nullable=False),
    Column("data", JSON, nullable=False),
)
assets = Table(
    "harness_group_asset",
    metadata,
    key(),
    owner_column(),
    room_column(),
    Column("info", JSON, nullable=False),
    Column("body", LargeBinary, nullable=False),
    Column("post", String(64)),
    Column("expires", Float),
    Index("group_expiry", "expires"),
)

ACTIVE = ("queued", "dispatching", "running", "waiting", "reconciling")
FINAL = ("completed", "quiet", "stopped", "revoked", "failed")


async def one(conn, table, **filters):
    return (await conn.execute(select(table).filter_by(**filters))).mappings().one_or_none()


async def room(conn, owner, rid, *, lock=False):
    if lock:
        # A real write serializes allocation on SQLite too (FOR UPDATE there is a no-op).
        stmt = (
            update(rooms)
            .filter_by(id=rid, owner=owner)
            .values(water=rooms.c.water)
            .returning(*rooms.c)
        )
        row = (await conn.execute(stmt)).mappings().first()
    else:
        row = await one(conn, rooms, id=rid, owner=owner)
    if not row:
        raise HTTPException(404, "group_not_found")
    return row


def public(row):
    return {
        "id": row["id"],
        "revision": row["revision"],
        "water": row["water"],
        "unread": row["water"] > row["seen"],
        "updated": row["updated"],
        **row["config"],
    }


async def command(conn, owner, kind, body, resource=""):
    data = body.model_dump(mode="json")
    if kind == "team.create" and not data.get("member_models"):
        data.pop("member_models", None)
    if kind == "item.create" and not data.get("baseline"):
        data.pop("baseline", None)
    if kind == "item.create" and not data.get("proposal_id"):
        data.pop("proposal_id", None)
        data.pop("proposal_version", None)
    if kind == "item.edit" and not data.get("attachments"):
        data.pop("attachments", None)
    if kind == "group.edit":
        for m in data.get("members",[]):
            if not m.get("inherit"):
                m.pop("inherit",None)
        for field in ("origin", "relay"):
            if not data.get(field):
                data.pop(field, None)
    cid = digest([owner, kind, data["request_id"]])
    values = {"id": cid, "owner": owner, "fingerprint": digest([resource, data]), "result": {}}
    created = await conn.scalar(
        insert_once(commands, values, conn.dialect.name).returning(commands.c.id)
    )
    if created:
        return cid, None
    old = await one(conn, commands, id=cid, owner=owner)
    if old["fingerprint"] != values["fingerprint"]:
        raise HTTPException(409, "request_id_conflict")
    log.info("Group command replay kind=%s id=%s", kind, cid)
    return cid, old["result"]


async def remember(conn, cid, result):
    await conn.execute(update(commands).filter_by(id=cid).values(result=result))
    return result


async def emit(conn, rid, kind, post=None, operation=None, **data):
    now = time.time()
    seq = await conn.scalar(
        update(rooms)
        .filter_by(id=rid)
        .values(water=rooms.c.water + 1, updated=now)
        .returning(rooms.c.water)
    )
    await conn.execute(
        insert(events).values(
            room=rid, seq=seq, kind=kind, post=post, operation=operation, created=now, data=data
        )
    )
    return seq


async def transition(conn, turn, state, *, text=None, extra=None, **changes):
    """Caller holds room lock. Only the exact version may consume a callback."""
    now = time.time()
    detail = {**turn["detail"], **(extra or {})}
    if turn["state"] == "running" or (detail.get("reservation") and state in FINAL):
        root = await one(conn, roots, id=turn["post"])
        if root and root["data"]["enabled"]:
            ledger = root["data"]
            reserve = detail.pop("reservation", 0)
            ledger["reserved"] = max(0, ledger.get("reserved", 0) - reserve)
            if turn["state"] == "running":
                usage = (extra or {}).get("usage") or {}
                tokens = int(usage.get("input") or 0) + int(usage.get("output") or 0)
                # Unknown receipts cannot free a reservation for repeated calls.
                ledger["tokens"] += tokens or reserve
            await conn.execute(update(roots).filter_by(id=turn["post"]).values(data=ledger))
    if state in FINAL or state in ("reconciling", "queued"):
        changes.update(lease=None, expires=None)
    if text is not None:
        changes["text"] = text
    stmt = (
        update(turns)
        .filter_by(id=turn["id"], version=turn["version"])
        .values(state=state, version=turn["version"] + 1, updated=now, detail=detail, **changes)
        .returning(*turns.c)
    )
    row = (await conn.execute(stmt)).mappings().first()
    if not row:
        raise HTTPException(409, "turn_changed")
    log.info(
        "Group turn id=%s room=%s previous=%s state=%s elapsed_ms=%d attempt=%d error=%s",
        turn["id"],
        turn["room"],
        turn["state"],
        state,
        round(1000 * (now - turn["updated"])),
        turn["attempt"],
        detail.get("error", "-"),
    )
    if (
        detail.get("exchange")
        and detail.get("origin") != "channel"
        and (state in FINAL or state == "reconciling")
    ):
        await conn.execute(
            update(exchanges)
            .filter_by(id=detail["exchange"], operation=row["id"])
            .values(state=state, updated=now)
        )
    await emit(
        conn,
        row["room"],
        "turn." + state,
        row["post"],
        row["id"],
        version=row["version"],
        author=row["member"]["name"],
    )
    return row


def turn_view(t):
    return {
        "id": t["id"],
        "post": t["post"],
        "agent_id": t["member"]["agent_id"],
        "member_id": t["session"],
        "name": t["member"]["name"],
        "state": t["state"],
        "version": t["version"],
        "attempt": t["attempt"],
        "text": t["text"],
        "updated": t["updated"],
        **{
            k: v
            for k, v in t["detail"].items()
            if k
            in (
                "error",
                "usage",
                "delivery",
                "reason",
                "kind",
                "source",
                "depth",
                "peer",
                "missing",
                "summary",
                "blocked",
                "selected",
                "omitted",
                "parent_name",
                "deadline_at",
                "decision",
                "proposal",
                "origin",
            )
        },
        "action": t["detail"].get("action") if t["state"] == "waiting" else None,
    }


# P1 adds tables without altering any native or P0 columns.
profiles = Table(
    "harness_bot_profile",
    metadata,
    owner_column(),
    Column("agent", String(255), nullable=False),
    key(),
    Column("version", Integer, nullable=False),
    Column("data", JSON, nullable=False),
    UniqueConstraint("owner", "agent"),
)
roots = Table(
    "harness_group_root",
    metadata,
    key(),
    owner_column(),
    room_column(),
    Column("data", JSON, nullable=False),
)
summaries = Table(
    "harness_group_summary",
    metadata,
    key(),
    owner_column(),
    room_column(),
    Column("post", String(64), nullable=False),
    Column("state", String(32), nullable=False),
    Column("data", JSON, nullable=False),
    Column("created", Float, nullable=False),
    Index("summary_poll", "state", "created"),
)
items = Table(
    "harness_work_item",
    metadata,
    key(),
    owner_column(),
    room_column(),
    Column("post", String(64), nullable=False),
    Column("state", String(32), nullable=False),
    Column("agent", String(255)),
    Column("version", Integer, nullable=False),
    Column("data", JSON, nullable=False),
    Column("updated", Float, nullable=False),
    Index("item_list", "owner", "updated"),
    Index("item_source", "room", "post"),
    Index("item_poll", "state", "updated"),
)


# Version 3. Bindings are immutable targets. A re-grant gets a new identity.
links = Table(
    "harness_group_link",
    metadata,
    key(),
    owner_column(),
    room_column(),
    Column("kind", String(20), nullable=False),
    Column("agent", String(255), nullable=False),
    Column("member", String(64), nullable=False),
    Column("guest", String(160)),
    Column("state", String(30), nullable=False),
    Column("version", Integer, nullable=False),
    Column("due", Float),
    Column("expires", Float),
    Column("config", JSON, nullable=False),
    Column("created", Float, nullable=False),
    Index("link_schedule", "state", "due"),
    Index("link_room", "owner", "room"),
    Index("link_guest", "guest", "state"),
)
exchanges = Table(
    "harness_group_exchange",
    metadata,
    key(),
    owner_column(),
    room_column(),
    Column("link", String(64), nullable=False),
    Column("kind", String(20), nullable=False),
    Column("post", String(64)),
    Column("operation", String(64)),
    Column("state", String(32), nullable=False),
    Column("data", JSON, nullable=False),
    Column("created", Float, nullable=False),
    Column("updated", Float, nullable=False),
    Index("exchange_post", "room", "post"),
    Index("exchange_history", "link", "created"),
    Index("exchange_work", "kind", "state", "updated"),
)
audit = Table(
    "harness_group_audit",
    metadata,
    key(),
    owner_column(),
    Column("link", String(64), nullable=False),
    Column("actor", String(160), nullable=False),
    Column("action", String(48), nullable=False),
    Column("version", Integer, nullable=False),
    Column("created", Float, nullable=False),
    Index("audit_history", "link", "created"),
)
