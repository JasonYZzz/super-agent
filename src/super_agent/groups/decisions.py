"""Reviewed room knowledge. No implicit ingestion of private chat or tool output."""

import time
from typing import Literal

from fastapi import HTTPException, Request, Response
from pydantic import Field
from sqlalchemy import Column, Float, Index, Integer, String, Table, Text, insert, select, update

from ..records import metadata
from ..run_credentials import contains_credential
from .routing import Command
from .sharing import access, guest_identity
from .store import command, digest, emit, one, posts, remember, room

decisions = Table(
    "harness_room_decisions",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("owner", String(160), nullable=False),
    Column("room", String(64), nullable=False),
    Column("topic", String(80), nullable=False),
    Column("post", String(64), nullable=False),
    Column("seq", Integer, nullable=False),
    Column("previous", String(64)),
    Column("text", Text, nullable=False),
    Column("state", String(24), nullable=False),
    Column("version", Integer, nullable=False),
    Column("created", Float, nullable=False),
    Column("expires", Float, nullable=False),
    Column("approver", String(160)),
    Column("changed", Float, nullable=False),
    Column("visibility", String(24), nullable=False),
    Index("ix_decisions_active", "owner", "room", "state", "expires"),
)


class Proposal(Command):
    revision: int
    post: str
    topic: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=1200)
    days: int = Field(default=30, ge=1, le=365)
    previous: str | None = None
    visibility: Literal["internal", "guests"] = "internal"


class Review(Command):
    version: int
    action: Literal["approve", "dismiss", "revoke"]


async def active(conn, row, guest=None):
    if row["config"]["archived"]:
        return []
    stmt = (
        select(decisions)
        .filter_by(owner=row["owner"], room=row["id"], state="approved")
        .where(decisions.c.expires > time.time())
    )
    if guest:
        if guest["config"]["scope"] != "room":
            raise HTTPException(403, "room_access_required")
        stmt = stmt.where(
            decisions.c.visibility == "guests", decisions.c.seq >= guest["config"]["start"]
        )
    return [
        {k: r[k] for k in ("id", "topic", "version", "text", "expires")}
        for r in (
            await conn.execute(stmt.order_by(decisions.c.changed.desc()).limit(16))
        ).mappings()
    ]


def routes(router, core, viewer):
    engine = core.store.engine

    def allowed():
        if not core.cfg.multi_bot_knowledge or core.cfg.multi_bot_mode != "on":
            raise HTTPException(403, "knowledge_disabled")

    @router.post("/rooms/{rid}/decisions")
    async def propose(request: Request, rid: str, body: Proposal):
        allowed()
        owner = viewer(request, True)
        if (
            not body.text.strip()
            or not body.topic.strip()
            or contains_credential(body.topic + " " + body.text)
        ):
            raise HTTPException(422, "invalid_decision")
        async with engine.begin() as conn:
            row = await room(conn, owner, rid, lock=True)
            cid, previous = await command(conn, owner, "decision.propose", body, rid)
            if previous:
                return previous
            source = await one(conn, posts, owner=owner, room=rid, id=body.post)
            if not source or row["config"]["archived"] or row["revision"] != body.revision:
                raise HTTPException(409, "source_changed")
            did = digest([owner, rid, body.model_dump(exclude={"request_id", "revision"})])
            if not await one(conn, decisions, id=did):
                now = time.time()
                await conn.execute(
                    insert(decisions).values(
                        id=did,
                        owner=owner,
                        room=rid,
                        topic=body.topic.strip(),
                        post=body.post,
                        seq=source["seq"],
                        previous=body.previous,
                        text=body.text.strip(),
                        state="proposed",
                        version=1,
                        created=now,
                        changed=now,
                        expires=now + body.days * 86400,
                        visibility=body.visibility,
                    )
                )
                await emit(conn, rid, "decision.proposed")
            return await remember(conn, cid, {"id": did})

    @router.post("/rooms/{rid}/decisions/{did}")
    async def review(request: Request, rid: str, did: str, body: Review):
        allowed()
        owner = viewer(request, True)
        async with engine.begin() as conn:
            row = await room(conn, owner, rid, lock=True)
            cid, previous = await command(conn, owner, "decision.review", body, [rid, did])
            if previous:
                return previous
            now = time.time()
            d = await one(conn, decisions, id=did, owner=owner, room=rid)
            expected = "approved" if body.action == "revoke" else "proposed"
            if (
                not d
                or d["version"] != body.version
                or d["state"] != expected
                or row["config"]["archived"]
                or (body.action == "approve" and d["expires"] <= now)
            ):
                raise HTTPException(409, "decision_changed")
            if body.action == "approve":
                old = await one(
                    conn, decisions, room=rid, owner=owner, topic=d["topic"], state="approved"
                )
                if (old and old["id"]) != d["previous"]:
                    raise HTTPException(409, "decision_conflict")
                if old:
                    await conn.execute(
                        update(decisions)
                        .filter_by(id=old["id"])
                        .values(state="replaced", version=old["version"] + 1, changed=now)
                    )
            state = {"approve": "approved", "dismiss": "dismissed", "revoke": "revoked"}[
                body.action
            ]
            await conn.execute(
                update(decisions)
                .filter_by(id=did)
                .values(state=state, version=body.version + 1, approver=owner, changed=now)
            )
            await emit(conn, rid, "decision." + state)
            return await remember(
                conn, cid, {"id": did, "state": state, "version": body.version + 1}
            )

    @router.get("/rooms/{rid}/decisions")
    async def history(request: Request, response: Response, rid: str):
        allowed()
        owner = viewer(request)
        response.headers["Cache-Control"] = "no-store"
        async with engine.connect() as conn:
            row = await room(conn, owner, rid)
            stmt = (
                select(decisions)
                .filter_by(owner=owner, room=rid)
                .order_by(decisions.c.changed.desc())
            )
            return {
                "active": await active(conn, row),
                "history": [dict(r) for r in (await conn.execute(stmt.limit(100))).mappings()],
            }

    @router.get("/invitations/{lid}/decisions")
    async def shared(request: Request, response: Response, lid: str):
        allowed()
        viewer(request)
        response.headers["Cache-Control"] = "no-store"
        async with engine.begin() as conn:
            row, link = await access(conn, core, guest_identity(request, core), lid)
            return await active(conn, row, link)
