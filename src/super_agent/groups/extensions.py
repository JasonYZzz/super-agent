"""Owner administration, capability gates and durable operation history."""

import time
from typing import Literal

from fastapi import HTTPException, Request
from sqlalchemy import insert, select, update

from ..run_credentials import contains_credential
from . import automations
from .collaboration import member
from .exchange import available, cancel_link, locked, record
from .routing import Command
from .store import audit, command, emit, exchanges, links, one, remember, turns, uid


class Decision(Command):
    version: int
    action: Literal["activate", "pause", "revoke", "approve", "reject"]


async def create(conn, row, body, kind, spec, *, guest=None, expires=None):
    cid, old = await command(conn, row["owner"], "link." + kind, body, row["id"])
    if old:
        return old
    if row["config"]["archived"] or row["revision"] != body.revision:
        raise HTTPException(409, "group_changed")
    m = member(row, body.member_id)
    if not m:
        raise HTTPException(409, "member_unavailable")
    if any(contains_credential(v) for v in spec.values() if isinstance(v, str)):
        raise HTTPException(422, "private_credential")
    initial = {"share": "invited", "device": "pairing"}.get(kind, "draft")
    link = {
        "id": uid(),
        "owner": row["owner"],
        "room": row["id"],
        "kind": kind,
        "state": initial,
        "member": m["id"],
        "agent": m["agent_id"],
        "guest": guest,
        "version": 1,
        "config": spec,
        "expires": expires,
        "created": time.time(),
    }
    await conn.execute(insert(links).values(**link))
    await record(conn, link, row["owner"], "create")
    await emit(conn, row["id"], "link.changed")
    return await remember(conn, cid, {"id": link["id"], "state": initial, "version": 1})


async def set_state(conn, row, link, actor, state):
    new = dict(link, state=state, version=link["version"] + 1, due=None)
    if state == "active":
        if row["config"]["archived"] or not member(row, link["member"]):
            raise HTTPException(409, "member_unavailable")
        if link["kind"] == "share":
            new["config"] = {**link["config"], "start": row["seq"] + 1}
        if link["kind"] in ("watch", "schedule"):
            new["due"] = automations.occurrences(link["config"], time.time(), 1)[0]
    else:
        await cancel_link(conn, link)
    await conn.execute(
        update(links)
        .filter_by(id=link["id"])
        .values(state=state, version=new["version"], due=new["due"], config=new["config"])
    )
    await record(conn, new, actor, state)
    await emit(conn, row["id"], "link.changed")
    return {"id": link["id"], "version": new["version"], "state": state, "due": new["due"]}


async def sweep(core):
    cfg = core.cfg
    if not (cfg.group_automations or cfg.group_connectors or cfg.group_sharing or cfg.group_remote):
        return
    now = time.time()
    async with core.store.engine.connect() as conn:
        stmt = select(links).where(
            links.c.expires <= now, links.c.state.not_in(["revoked", "expired", "rejected"])
        )
        if cfg.group_owners:
            stmt = stmt.where(links.c.owner.in_(cfg.group_owners))
        rows = (await conn.execute(stmt.limit(50))).mappings().all()
    for old in rows:
        async with core.store.engine.begin() as conn:
            row, link = await locked(conn, old["owner"], old["id"])
            if link["state"] == old["state"]:
                await set_state(conn, row, link, "service", "expired")
    await automations.due(core, now)
    if cfg.group_connectors:
        from .channels import process_channels

        await process_channels(core, now)
    if cfg.group_remote:
        from .remote import expire

        await expire(core, now)


def extension_routes(router, core, worker, viewer):
    from . import channels, remote, sharing

    engine = core.store.engine
    cfg = core.cfg
    automations.routes(router, core, worker, viewer, create)
    sharing.routes(router, core, worker, viewer, create, set_state)
    channels.routes(router, core, worker, viewer, create)
    remote.routes(router, core, worker, viewer, create, set_state)

    @router.get("/links")
    async def listing(request: Request, room_id: str | None = None, agent: str | None = None):
        owner = viewer(request)
        stmt = select(links).where(links.c.owner == owner)
        if room_id:
            stmt = stmt.where(links.c.room == room_id)
        if agent:
            stmt = stmt.where(links.c.agent == agent)
        result = []
        async with engine.connect() as conn:
            rows = (await conn.execute(stmt.order_by(links.c.created.desc()))).mappings()
            for l in rows:
                spec = {k: v for k, v in l["config"].items() if k not in ("proof", "tenant")}
                result.append(
                    {
                        **dict(l),
                        "config": spec,
                        "available": available(cfg, l),
                        "online": l["kind"] == "device"
                        and spec.get("seen", 0) > time.time() - 90
                        and l["state"] == "active",
                    }
                )
        return result

    @router.get("/links/{lid}/history")
    async def history(request: Request, lid: str, offset: int = 0, event_id: str | None = None):
        owner = viewer(request)
        async with engine.connect() as conn:
            link = await one(conn, links, id=lid, owner=owner)
            if not link:
                raise HTTPException(404, "link_missing")
            stmt = (
                select(exchanges, turns.c.state.label("turn_state"))
                .outerjoin(turns, turns.c.id == exchanges.c.operation)
                .where(exchanges.c.link == lid)
            )
            if event_id:
                stmt = stmt.where(exchanges.c.id == event_id)
            events = (
                await conn.execute(
                    stmt.order_by(exchanges.c.created.desc()).offset(max(0, offset)).limit(50)
                )
            ).mappings()
            log = (
                await conn.execute(
                    select(audit)
                    .filter_by(link=lid, owner=owner)
                    .order_by(audit.c.created.desc())
                    .limit(50)
                )
            ).mappings()
            return {
                "events": [
                    {**dict(e), "data": {k: v for k, v in e["data"].items() if k not in ("lease",)}}
                    for e in events
                ],
                "audit": [dict(a) for a in log],
            }

    @router.patch("/links/{lid}")
    async def edit_link(request: Request, lid: str, body: Decision):
        owner = viewer(request, body.action not in ("revoke", "pause", "reject"))
        async with engine.begin() as conn:
            row, link = await locked(conn, owner, lid)
            if (
                link["kind"] in ("schedule", "watch", "channel", "inbox", "device")
                and not request.state.principal.admin
                and body.action != "revoke"
            ):
                raise HTTPException(403, "admin_only")
            cid, old = await command(conn, owner, "link.update", body, lid)
            if old:
                return old
            if link["version"] != body.version or link["state"] in (
                "rejected",
                "revoked",
                "expired",
            ):
                raise HTTPException(409, "link_changed")
            if body.action in ("activate", "approve") and (
                not available(cfg, link) or (link["expires"] and link["expires"] <= time.time())
            ):
                raise HTTPException(409, "link_inactive")
            valid = {
                "activate": ["draft", "paused"],
                "pause": ["active"],
                "approve": ["requested"],
                "reject": ["requested"],
            }
            if body.action != "revoke" and link["state"] not in valid[body.action]:
                raise HTTPException(409, "link_changed")
            target = {
                "activate": "active",
                "pause": "paused",
                "revoke": "revoked",
                "approve": "active",
                "reject": "rejected",
            }[body.action]
            if target == "active" and link["kind"] == "device":
                await remote.compatible(conn, row, link)
            result = await set_state(conn, row, link, owner, target)
            return await remember(conn, cid, result)
