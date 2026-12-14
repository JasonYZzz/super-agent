"""An authenticated bridge delivers normalized events. Outbound work has a separate receipt."""

import re
import time
from typing import Literal

from fastapi import HTTPException, Request
from pydantic import Field
from sqlalchemy import and_, or_, select

from ..run_credentials import contains_credential
from .exchange import admit_trigger, change, create_event, live, locked, record
from .routing import Command
from .store import command, digest, exchanges, one, remember, room, turns, uid

Provider = Literal["slack", "github", "linear", "webhook", "google"]
Action = Literal["reply", "search", "read", "draft", "send"]


class Connector(Command):
    revision: int
    member_id: str
    provider: Provider
    organization: str = Field(min_length=1, max_length=160)
    resource: str = Field(min_length=1, max_length=180)
    handle: str = Field(min_length=1, max_length=100)
    allow_requests: bool = False
    actors: list[str] = Field(min_length=1, max_length=100)
    capabilities: list[Action] = Field(default_factory=list)


class Event(Command):
    provider: Provider
    organization: str = Field(max_length=160)
    resource: str = Field(max_length=180)
    actor: str = Field(min_length=1, max_length=160)
    thread: str = Field(min_length=1, max_length=160)
    occurred: float
    trigger: Literal[
        "mention", "direct", "followup", "label", "event", "closed", "edited", "removed"
    ]
    text: str = Field(max_length=8000)
    bot: bool = False
    source: str = Field(default="", max_length=512)


class Outbound(Command):
    action: Action
    resource: str = Field(min_length=1, max_length=180)
    text: str = Field(default="", max_length=8000)
    recipient: str = Field(default="", max_length=254)


class Resolve(Command):
    result: str | None = Field(default=None, max_length=8000)
    action: Literal[
        "approve", "reject", "retry", "sent", "failed", "unknown", "confirm_sent", "confirm_failed"
    ]
    lease: str = ""
    receipt: str = Field(default="", max_length=240)


def admin(request, viewer):
    owner = viewer(request, True)
    if not request.state.principal.admin:
        raise HTTPException(403, "admin_only")
    return owner


def permit(cfg, link):
    if link["kind"] != "channel" or not live(cfg, link):
        raise HTTPException(403, "link_inactive")
    return link["config"]


async def process_channels(core, now):
    cfg = core.cfg
    async with core.store.engine.connect() as conn:
        # Do not let a page of running turns or unexpired leases starve the next event.
        stmt = (
            select(exchanges)
            .outerjoin(turns, turns.c.id == exchanges.c.operation)
            .where(
                exchanges.c.kind == "channel",
                or_(
                    exchanges.c.state == "received",
                    and_(exchanges.c.state == "retry", exchanges.c.data["next"].as_float() <= now),
                    and_(
                        exchanges.c.state == "sending",
                        exchanges.c.data["deadline"].as_float() <= now,
                    ),
                    and_(
                        exchanges.c.state == "queued",
                        turns.c.state.not_in(["queued", "dispatching", "running", "waiting"]),
                    ),
                    and_(
                        exchanges.c.state == "access_request",
                        exchanges.c.data["occurred"].as_float() < now - 86400,
                    ),
                ),
            )
        )
        if cfg.group_owners:
            stmt = stmt.where(exchanges.c.owner.in_(cfg.group_owners))
        rows = (await conn.execute(stmt.order_by(exchanges.c.updated).limit(100))).mappings().all()
    for old in rows:
        async with core.store.engine.begin() as conn:
            row, l = await locked(conn, old["owner"], old["link"])
            e = await one(conn, exchanges, id=old["id"])
            if old["state"] != e["state"]:
                continue
            d = e["data"]
            if e["state"] == "sending":
                if d.get("deadline", 0) <= now:
                    await change(conn, e, "unknown", lease=None)
                continue
            if not live(cfg, l) or row["config"]["archived"] or d["version"] != l["version"]:
                await change(conn, e, "revoked")
            elif e["state"] == "access_request":
                await change(conn, e, "expired")
            elif e["state"] in ("received", "retry"):
                if now - d["occurred"] > 86400:
                    await change(conn, e, "expired")
                elif d.get("next", 0) <= now:
                    try:
                        await admit_trigger(conn, core, row, l, e["id"], d["text"], d, received=e)
                    except HTTPException as error:
                        attempt = d.get("attempt", 0) + 1
                        await change(
                            conn,
                            e,
                            "dead" if attempt >= 4 else "retry",
                            attempt=attempt,
                            error=str(error.detail)[:120],
                            next=now + 2**attempt,
                        )
            else:
                t = await one(conn, turns, id=e["operation"])
                if t["state"] == "completed" and t["text"]:
                    if "reply" in l["config"]["capabilities"]:
                        await change(conn, e, "approval", action="reply", reply=t["text"][:8000])
                    else:
                        await change(conn, e, "completed")
                elif t["state"] in ("failed", "revoked", "stopped", "quiet", "reconciling"):
                    await change(conn, e, t["state"])


def routes(router, core, worker, viewer, create):
    engine = core.store.engine
    cfg = core.cfg

    @router.post("/rooms/{rid}/channels")
    async def connect(request: Request, rid: str, body: Connector):
        owner = admin(request, viewer)
        allowed = {"search", "read", "draft", "send"} if body.provider == "google" else {"reply"}
        if (
            body.provider not in cfg.group_connectors
            or (body.allow_requests and body.provider != "slack")
            or not set(body.capabilities) <= allowed
            or any(not v.strip() or len(v) > 160 or v == "*" for v in body.actors)
            or (body.provider == "github" and not re.fullmatch(r"[\w.-]+/[\w.-]+", body.resource))
        ):
            raise HTTPException(422, "invalid_channel")
        spec = body.model_dump(exclude={"revision", "member_id", "request_id"})
        async with engine.begin() as conn:
            row = await room(conn, owner, rid, lock=True)
            return await create(
                conn, row, body, "channel", {**spec, "title": body.provider + " · " + body.resource}
            )

    @router.post("/channels/{lid}/events", status_code=202)
    async def receive(request: Request, lid: str, body: Event):
        owner = admin(request, viewer)
        async with engine.begin() as conn:
            row, l = await locked(conn, owner, lid)
            spec = permit(cfg, l)
            if (
                body.provider != spec["provider"]
                or body.organization != spec["organization"]
                or body.resource != spec["resource"]
                or (body.actor not in spec["actors"] and not spec.get("allow_requests"))
                or body.actor == spec["handle"]
                or body.bot
                or body.provider == "google"
            ):
                raise HTTPException(403, "source_denied")
            if (
                row["config"]["archived"]
                or not body.text.strip()
                or contains_credential(body.model_dump_json())
            ):
                raise HTTPException(422, "invalid_material")
            if not (time.time() - 86400 <= body.occurred <= time.time() + 60):
                raise HTTPException(409, "source_expired")
            triggers = {
                "slack": {"mention", "direct", "followup"},
                "github": {"mention", "closed", "edited"},
                "linear": {"mention", "label", "removed", "closed", "edited"},
                "webhook": {"event"},
            }
            if body.trigger not in triggers[body.provider]:
                raise HTTPException(422, "unsupported_trigger")
            if body.trigger == "followup":
                prior = await conn.scalar(
                    select(exchanges.c.id)
                    .where(
                        exchanges.c.link == lid,
                        exchanges.c.data["thread"].as_string() == body.thread,
                        exchanges.c.data["version"].as_integer() == l["version"],
                        exchanges.c.data["trigger"].as_string().in_(["mention", "direct"]),
                        exchanges.c.operation.is_not(None),
                    )
                    .limit(1)
                )
                if not prior:
                    raise HTTPException(403, "thread_unknown")
            eid = digest([lid, body.request_id])
            data = {**body.model_dump(), "version": l["version"]}
            old = await one(conn, exchanges, id=eid)
            if old:
                if any(
                    old["data"].get(k) != v
                    for k, v in data.items()
                    if k not in ("occurred", "version")
                ):
                    raise HTTPException(409, "request_id_conflict")
                return {"id": eid, "state": old["state"]}
            passive = body.trigger in ("closed", "removed", "edited")
            if body.trigger in ("closed", "removed"):
                from .store import transition

                affected = (
                    (
                        await conn.execute(
                            select(exchanges).where(
                                exchanges.c.link == lid,
                                exchanges.c.data["thread"].as_string() == body.thread,
                                exchanges.c.state.in_(
                                    ["received", "queued", "approval", "retry", "outbox"]
                                ),
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
                for old in affected:
                    if old["data"]["occurred"] <= body.occurred:
                        if old["operation"]:
                            t = await one(conn, turns, id=old["operation"])
                            if t["state"] in ("queued", "dispatching", "running"):
                                await transition(conn, t, "revoked", text="")
                        await change(conn, old, "revoked")
            elif not passive:
                passive = bool(
                    await conn.scalar(
                        select(exchanges.c.id)
                        .where(
                            exchanges.c.link == lid,
                            exchanges.c.data["thread"].as_string() == body.thread,
                            exchanges.c.data["trigger"].as_string().in_(["closed", "removed"]),
                            exchanges.c.data["occurred"].as_float() >= body.occurred,
                        )
                        .limit(1)
                    )
                )
            # An optional Slack application covers this message alone, never future posts.
            state = "received" if body.actor in spec["actors"] else "access_request"
            return await create_event(conn, l, eid, "ignored" if passive else state, data)

    @router.post("/channels/{lid}/tools")
    async def tool(request: Request, lid: str, body: Outbound):
        owner = admin(request, viewer)
        async with engine.begin() as conn:
            row, l = await locked(conn, owner, lid)
            spec = permit(cfg, l)
            if (
                spec["provider"] != "google"
                or body.action not in spec["capabilities"]
                or body.resource != spec["resource"]
                or (
                    body.action == "draft"
                    and (body.recipient != spec["resource"] or not body.text.strip())
                )
                or row["config"]["archived"]
                or contains_credential(body.model_dump_json())
            ):
                raise HTTPException(403, "source_denied")
            if body.action == "draft" and not re.fullmatch(
                r"[^\s,<>@]+@[^\s,<>@]+", body.recipient
            ):
                raise HTTPException(422, "invalid_recipient")
            cid, old = await command(conn, owner, "channel.tool", body, lid)
            if old:
                return old
            result = await create_event(
                conn, l, cid, "approval", {"version": l["version"], **body.model_dump()}
            )
            return await remember(conn, cid, result)

    @router.post("/channels/{lid}/claim")
    async def claim(request: Request, lid: str):
        owner = admin(request, viewer)
        async with engine.begin() as conn:
            row, l = await locked(conn, owner, lid)
            spec = permit(cfg, l)
            from .collaboration import member

            if row["config"]["archived"] or not member(row, l["member"]):
                raise HTTPException(409, "member_unavailable")
            e = (
                (
                    await conn.execute(
                        select(exchanges)
                        .filter_by(link=lid, state="outbox")
                        .order_by(exchanges.c.created)
                        .limit(1)
                    )
                )
                .mappings()
                .first()
            )
            if not e:
                return {}
            d = e["data"]
            if d["version"] != l["version"] or d["action"] not in spec["capabilities"]:
                raise HTTPException(409, "link_changed")
            lease = uid()
            await change(conn, e, "sending", lease=lease, deadline=time.time() + 90)
            return {
                "id": e["id"],
                "lease": lease,
                "action": d["action"],
                "provider": spec["provider"],
                "resource": spec["resource"],
                "organization": spec["organization"],
                "thread": d.get("thread"),
                "text": d.get("reply", d["text"]),
                "recipient": d.get("recipient"),
            }

    @router.post("/channels/{lid}/events/{eid}")
    async def resolve(request: Request, lid: str, eid: str, body: Resolve):
        owner = admin(request, viewer)
        if contains_credential(body.receipt) or contains_credential(body.result or ""):
            raise HTTPException(422, "private_credential")
        async with engine.begin() as conn:
            row, l = await locked(conn, owner, lid)
            e = await one(conn, exchanges, id=eid, link=lid)
            if not e or l["kind"] != "channel":
                raise HTTPException(404, "event_missing")
            cid, old = await command(conn, owner, "channel.resolve", body, eid)
            if old:
                return old
            act = body.action
            changes = {}
            if act in ("approve", "reject", "retry"):
                permit(cfg, l)
                if e["data"]["version"] != l["version"] or row["config"]["archived"]:
                    raise HTTPException(409, "link_changed")
            if act in ("approve", "reject") and e["state"] == "access_request":
                if time.time() - e["data"]["occurred"] > 86400:
                    raise HTTPException(409, "source_expired")
                state = "received" if act == "approve" else "rejected"
                changes = {"admitted_by": owner}
            elif act in ("approve", "reject") and e["state"] == "approval":
                state = "outbox" if act == "approve" else "rejected"
                changes = {"approver": owner}
            elif (
                act in ("sent", "failed", "unknown")
                and e["state"] == "sending"
                and body.lease
                and e["data"]["lease"] == body.lease
            ):
                if body.result and e["data"].get("action") not in ("search", "read"):
                    raise HTTPException(422, "invalid_material")
                state = act
                changes = {"receipt": body.receipt, "lease": None, "result": body.result}
            elif (
                act in ("confirm_sent", "confirm_failed")
                and e["state"] == "unknown"
                and body.receipt.strip()
            ):
                state = act.removeprefix("confirm_")
                changes = {"receipt": body.receipt, "lease": None}
            elif (
                act == "retry"
                and e["state"] in ("failed", "dead")
                and (e["data"].get("approver") or not e["operation"])
            ):
                state = "outbox" if e["data"].get("approver") else "received"
                changes = {"attempt": 0, "next": 0}
            else:
                raise HTTPException(409, "event_changed")
            await change(conn, e, state, **changes)
            await record(conn, l, owner, act)
            return await remember(conn, cid, {"id": eid, "state": state})
