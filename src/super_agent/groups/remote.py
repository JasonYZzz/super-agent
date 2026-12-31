"""Pull-based remote questions. The host never claims a peer has stopped."""

import hashlib
import hmac
import re
import secrets
import time
from typing import Literal

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update

from ..run_credentials import contains_credential
from .exchange import change, create_event, live, locked, record
from .routing import Command, valid_name
from .store import command, digest, exchanges, links, one, posts, remember, room, roots, uid

UNSAFE = re.compile(
    r"(?i)(?:file:|(?:^|[\s(\"'\u4e00-\u9fff])(?:[a-z]:[\\/]|/|~[/\\]|\.{1,2}[/\\]|\\\\)|\b(?:bearer\s+|(?:token|secret|password|api[_-]?key)\s*[:=])|-----BEGIN |data:image/)"
)


def safe(text):
    if not text.strip() or UNSAFE.search(text) or contains_credential(text):
        raise HTTPException(422, "unsafe_remote_text")
    return text


class Peer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    protocol: Literal[1]
    device: str = Field(min_length=1, max_length=100)
    bot: str = Field(min_length=1, max_length=128)
    home: str = Field(min_length=1, max_length=128)


class Inbox(Command):
    revision: int
    member_id: str
    device: str = Field(min_length=1, max_length=100)


class Incoming(Command, Peer):
    text: str = Field(min_length=1, max_length=4000)
    expires: float


class Pair(Command, Peer):
    revision: int
    member_id: str
    name: str = Field(max_length=80)
    proof: str = Field(pattern=r"^[a-f0-9]{64}$")


class Rotate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    hours: int = Field(ge=1, le=168, default=24)
    project_id: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")
    actions: list[Literal["poll", "answer"]] = Field(
        default_factory=lambda: ["poll", "answer"], min_length=1, max_length=2
    )


async def check_scope(conn, core, link, action):
    cfg = link["config"]
    if cfg.get("scoped_until") is None:
        return
    if (
        not core.cfg.multi_bot_device_tokens
        or cfg["scoped_until"] <= time.time()
        or action not in cfg.get("actions", ["poll", "answer"])
    ):
        raise HTTPException(403, "device_scope")
    if pid := cfg.get("project_id"):
        from ..delegations.access import project

        if not core.cfg.multi_bot_projects or core.cfg.multi_bot_mode != "on":
            raise HTTPException(403, "project_disabled")
        await project(conn, pid, link["owner"], lock=True)


async def device_principal(core, request):
    """Only newly issued expiring grants can replace a host token on two exact routes."""
    from ..identity import Principal

    if (
        not core.cfg.multi_bot_device_tokens
        or not core.cfg.group_remote
        or request.method != "POST"
        or request.headers.get("authorization")
    ):
        return None
    match = re.fullmatch(
        r"/workbench/devices/([a-f0-9]{32})/(?:poll|answer/[a-f0-9]{64})", request.scope["path"]
    )
    if not match or not request.headers.get("X-Pair-Key"):
        return None
    async with core.store.engine.connect() as conn:
        link = await one(conn, links, id=match[1], kind="device")
    if not link or not link["config"].get("scoped_until"):
        return None
    if (
        link["config"]["scoped_until"] <= time.time()
        or not live(core.cfg, link)
        or not hmac.compare_digest(
            link["config"]["proof"],
            hashlib.sha256(request.headers["X-Pair-Key"].encode()).hexdigest(),
        )
    ):
        raise HTTPException(403, "device_mismatch")
    request.state.device_grant = (link["id"], link["version"])
    return Principal(link["owner"], False)


class Ask(Command):
    project_id: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")
    revision: int
    devices: list[str] = Field(min_length=1, max_length=8)
    post_id: str
    text: str = Field(min_length=1, max_length=4000)
    preview: str | None = None


class Answer(Peer):
    receipt: str
    decision: Literal["answer", "decline"]
    text: str = Field(min_length=1, max_length=8000)


async def compatible(conn, row, link):
    name = link["config"]["title"].casefold()
    if not valid_name(link["config"]["title"]) or any(
        m["name"].casefold() == name for m in row["config"]["members"]
    ):
        raise HTTPException(409, "ambiguous_mention")
    existing = await conn.scalars(
        select(links.c.config).where(
            links.c.room == row["id"],
            links.c.kind == "device",
            links.c.id != link["id"],
            links.c.state.in_(["active", "pairing", "paused"]),
        )
    )
    for cfg in existing:
        if cfg["title"].casefold() == name or (cfg["device"], cfg["bot"]) == (
            link["config"]["device"],
            link["config"]["bot"],
        ):
            raise HTTPException(409, "ambiguous_mention")


def verify(request, l, body):
    cfg = l["config"]
    key = request.headers.get("X-Pair-Key", "")
    if (
        l["kind"] != "device"
        or (cfg.get("scoped_until") is not None and cfg["scoped_until"] <= time.time())
        or getattr(request.state, "device_grant", (l["id"], l["version"]))
        != (l["id"], l["version"])
        or len(key) < 32
        or not hmac.compare_digest(hashlib.sha256(key.encode()).hexdigest(), cfg["proof"])
        or any(getattr(body, k) != cfg[k] for k in ("protocol", "device", "home", "bot"))
    ):
        raise HTTPException(403, "device_mismatch")


async def cancel_room(conn, rid):
    jobs = (
        (
            await conn.execute(
                select(exchanges).where(
                    exchanges.c.room == rid,
                    exchanges.c.kind == "device",
                    exchanges.c.state.in_(["pending", "accepted"]),
                )
            )
        )
        .mappings()
        .all()
    )
    for e in jobs:
        await change(conn, e, "cancel_unconfirmed" if e["state"] == "accepted" else "canceled")


async def expire(core, now):
    async with core.store.engine.connect() as conn:
        stmt = select(exchanges).where(
            exchanges.c.kind == "device",
            exchanges.c.state.in_(["pending", "accepted"]),
            exchanges.c.data["expires"].as_float() <= now,
        )
        if core.cfg.group_owners:
            stmt = stmt.where(exchanges.c.owner.in_(core.cfg.group_owners))
        rows = (await conn.execute(stmt.limit(50))).mappings().all()
    for old in rows:
        async with core.store.engine.begin() as conn:
            await locked(conn, old["owner"], old["link"])
            e = await one(conn, exchanges, id=old["id"])
            if e["state"] in ("pending", "accepted"):
                await change(conn, e, "expired")


def routes(router, core, worker, viewer, create, set_state):
    engine = core.store.engine
    cfg = core.cfg

    def host(request):
        owner = viewer(request, True)
        if not cfg.group_remote or not request.state.principal.admin:
            raise HTTPException(403, "remote_disabled")
        return owner

    @router.post("/rooms/{rid}/peer-inbox")
    async def open_inbox(request: Request, rid: str, body: Inbox):
        from .collaboration import member
        from .store import profiles

        owner = host(request)
        async with engine.begin() as conn:
            row = await room(conn, owner, rid, lock=True)
            m = member(row, body.member_id)
            if not m:
                raise HTTPException(409, "member_unavailable")
            profile = await one(conn, profiles, owner=owner, agent=m["agent_id"])
            home = profile and profile["data"].get("home")
            if not home:
                raise HTTPException(409, "home_missing")
            spec = {
                "protocol": 1,
                "device": body.device,
                "bot": m["agent_id"],
                "home": home,
                "title": m["name"],
            }
            return await create(conn, row, body, "inbox", spec)

    @router.post("/peer-inbox/{lid}")
    async def deliver(request: Request, lid: str, body: Incoming):
        from agentscope.app.storage._sql._tables import SessionRow

        from .exchange import admit_trigger
        from .store import profiles, turns

        owner = host(request)
        safe(body.text)
        async with engine.begin() as conn:
            row, l = await locked(conn, owner, lid)
            if (
                l["kind"] != "inbox"
                or not live(cfg, l)
                or row["config"]["archived"]
                or any(
                    getattr(body, f) != l["config"][f]
                    for f in ("device", "bot", "home", "protocol")
                )
            ):
                raise HTTPException(403, "device_mismatch")
            profile = await one(conn, profiles, owner=owner, agent=body.bot)
            if (
                not profile
                or profile["data"].get("home") != body.home
                or not await conn.scalar(
                    select(SessionRow.id).filter_by(
                        user_id=owner, agent_id=body.bot, id=body.home, team_id=None
                    )
                )
            ):
                raise HTTPException(409, "home_missing")
            if not time.time() < body.expires <= time.time() + 86460:
                raise HTTPException(409, "expired")
            eid = digest([lid, body.request_id])
            e = await one(conn, exchanges, id=eid)
            if not e:
                await admit_trigger(
                    conn,
                    core,
                    row,
                    l,
                    eid,
                    body.text,
                    {"fingerprint": digest(body.model_dump()), "expires": body.expires},
                )
                worker.wake.set()
                return {"state": "queued"}
            if e["data"]["fingerprint"] != digest(body.model_dump()):
                raise HTTPException(409, "request_id_conflict")
            t = await one(conn, turns, id=e["operation"])
            if t["state"] == "completed":
                return {"state": "answered", "text": safe(t["text"][:8000])}
            if t["state"] in ("failed", "revoked", "stopped", "quiet", "reconciling"):
                return {"state": "declined", "text": "No confirmed answer."}
            return {"state": "queued"}

    @router.post("/rooms/{rid}/devices")
    async def pair(request: Request, rid: str, body: Pair):
        owner = host(request)
        spec = {
            **body.model_dump(include={"protocol", "device", "bot", "home", "proof"}),
            "title": body.name,
            "seen": 0,
        }
        async with engine.begin() as conn:
            row = await room(conn, owner, rid, lock=True)
            result = await create(conn, row, body, "device", spec)
            await compatible(conn, row, await one(conn, links, id=result["id"]))
            return result

    @router.post("/devices/{lid}/rotate")
    async def rotate(request: Request, lid: str, body: Rotate):
        from fastapi.responses import JSONResponse

        from .exchange import cancel_link

        owner = host(request)
        if not cfg.multi_bot_device_tokens:
            raise HTTPException(403, "rotation_disabled")
        async with engine.begin() as conn:
            row, link = await locked(conn, owner, lid)
            if (
                link["kind"] != "device"
                or link["version"] != body.version
                or not live(cfg, link)
                or row["config"]["archived"]
            ):
                raise HTTPException(409, "link_changed")
            if len(set(body.actions)) != len(body.actions) or "poll" not in body.actions:
                raise HTTPException(422, "invalid_scope")
            project_id = body.project_id or link["config"].get("project_id")
            if project_id:
                from ..delegations.access import audit, project

                if not cfg.multi_bot_projects or cfg.multi_bot_mode != "on":
                    raise HTTPException(403, "project_disabled")
                selected = await project(conn, project_id, owner, lock=True)
                await audit(
                    conn,
                    selected,
                    owner,
                    "device.rotate",
                    dict(link, version=link["version"] + 1),
                    actions=body.actions,
                    bot=link["config"]["bot"],
                    device=digest(link["config"]["device"]),
                )
            await cancel_link(conn, link)
            token = secrets.token_urlsafe(32)
            until = time.time() + body.hours * 3600
            values = {
                **link["config"],
                "proof": hashlib.sha256(token.encode()).hexdigest(),
                "scoped_until": until,
                "project_id": project_id,
                "actions": body.actions,
                "seen": 0,
            }
            result = await set_state(conn, row, dict(link, config=values), owner, "active")
            await record(conn, dict(link, version=result["version"]), owner, "rotate")
            return JSONResponse(
                {**result, "key": token, "expires": until}, headers={"Cache-Control": "no-store"}
            )

    def device_owner(request, lid):
        grant = getattr(request.state, "device_grant", None)
        if grant and grant[0] == lid:
            return viewer(request, True)
        return host(request)

    @router.post("/devices/{lid}/poll")
    async def poll(request: Request, lid: str, body: Peer):
        owner = device_owner(request, lid)
        async with engine.begin() as conn:
            row, l = await locked(conn, owner, lid)
            verify(request, l, body)
            await check_scope(conn, core, l, "poll")
            await compatible(conn, row, l)
            if l["state"] == "pairing":
                await set_state(conn, row, l, owner, "active")
                l = await one(conn, links, id=lid)
            if not live(cfg, l) or row["config"]["archived"]:
                raise HTTPException(403, "link_inactive")
            now = time.time()
            await conn.execute(
                update(links).filter_by(id=lid).values(config={**l["config"], "seen": now})
            )
            jobs = (
                await conn.execute(
                    select(exchanges)
                    .where(
                        exchanges.c.link == lid,
                        exchanges.c.state.in_(["pending", "accepted"]),
                        exchanges.c.data["expires"].as_float() > now,
                    )
                    .order_by(exchanges.c.created)
                    .limit(10)
                )
            ).mappings()
            result = []
            for e in jobs:
                if e["data"].get("project_id") != l["config"].get("project_id"):
                    continue
                if e["data"]["version"] != l["version"]:
                    continue
                receipt = e["data"].get("receipt") or uid()
                if e["state"] == "pending":
                    await change(conn, e, "accepted", receipt=receipt)
                result.append(
                    {
                        "id": e["id"],
                        "receipt": receipt,
                        "text": e["data"]["text"],
                        "expires": e["data"]["expires"],
                        "project_id": e["data"].get("project_id"),
                        "can_answer": "answer" in l["config"].get("actions", ["answer"]),
                    }
                )
            return {"questions": result}

    @router.post("/rooms/{rid}/remote/{action}")
    async def ask(request: Request, rid: str, action: Literal["preview", "send"], body: Ask):
        owner = host(request)
        safe(body.text)
        async with engine.begin() as conn:
            row = await room(conn, owner, rid, lock=True)
            post = await one(conn, posts, id=body.post_id, owner=owner, room=rid)
            root = await one(conn, roots, id=body.post_id, owner=owner)
            if (
                not post
                or not root
                or root["data"]["closed"]
                or row["config"]["archived"]
                or row["revision"] != body.revision
            ):
                raise HTTPException(409, "group_changed")
            devices = []
            for lid in sorted(set(body.devices)):
                link = await one(conn, links, id=lid, room=rid, owner=owner, kind="device")
                if not live(cfg, link):
                    raise HTTPException(409, "device_mismatch")
                await compatible(conn, row, link)
                await check_scope(conn, core, link, "poll")
                if body.project_id != link["config"].get("project_id"):
                    raise HTTPException(403, "device_project_mismatch")
                devices.append(link)
            material = {
                "project_id": body.project_id,
                "text": body.text,
                "targets": [
                    {"id": l["id"], "name": l["config"]["title"], "version": l["version"]}
                    for l in devices
                ],
            }
            fingerprint = digest([owner, rid, post["id"], row["revision"], material])
            if action == "preview":
                return {**material, "preview": fingerprint}
            if fingerprint != body.preview:
                raise HTTPException(409, "preview_changed")
            cid, old = await command(conn, owner, "remote.ask", body, rid)
            if old:
                return old
            ids = []
            for l in devices:
                eid = digest([cid, l["id"]])
                await create_event(
                    conn,
                    l,
                    eid,
                    "pending",
                    {
                        "version": l["version"],
                        "text": body.text,
                        "project_id": body.project_id,
                        "title": l["config"]["title"],
                        "expires": time.time() + 86400,
                    },
                    post["id"],
                )
                ids.append(eid)
            return await remember(conn, cid, {"ids": ids})

    @router.post("/devices/{lid}/answer/{eid}")
    async def answer(request: Request, lid: str, eid: str, body: Answer):
        owner = device_owner(request, lid)
        safe(body.text)
        async with engine.begin() as conn:
            row, l = await locked(conn, owner, lid)
            verify(request, l, body)
            await check_scope(conn, core, l, "answer")
            e = await one(conn, exchanges, id=eid, link=lid)
            if not e or not body.receipt or e["data"].get("receipt") != body.receipt:
                raise HTTPException(403, "device_mismatch")
            if e["state"] in ("answered", "declined") and e["data"].get("digest") == digest(
                body.model_dump()
            ):
                return {"state": e["state"]}
            root = await one(conn, roots, id=e["post"])
            if (
                e["state"] != "accepted"
                or e["data"]["expires"] <= time.time()
                or not live(cfg, l)
                or e["data"]["version"] != l["version"]
                or not root
                or root["data"]["closed"]
                or row["config"]["archived"]
            ):
                raise HTTPException(409, "event_changed")
            state = "answered" if body.decision == "answer" else "declined"
            await change(conn, e, state, answer=body.text, digest=digest(body.model_dump()))
            if pid := l["config"].get("project_id"):
                from ..delegations.access import audit, project

                await audit(
                    conn,
                    await project(conn, pid, owner),
                    digest(body.device),
                    "device." + state,
                    l,
                    event=eid,
                    bot=body.bot,
                )
            await record(conn, l, digest(body.device), state)
            return {"state": state}

    @router.post("/devices/{lid}/cancel/{eid}")
    async def cancel(request: Request, lid: str, eid: str):
        owner = host(request)
        async with engine.begin() as conn:
            _, _l = await locked(conn, owner, lid)
            e = await one(conn, exchanges, id=eid, link=lid, kind="device")
            if not e or e["state"] not in ("pending", "accepted", "cancel_unconfirmed"):
                raise HTTPException(409, "event_changed")
            state = "canceled" if e["state"] == "pending" else "cancel_unconfirmed"
            await change(conn, e, state)
            return {"state": state}
