"""Group-only HTTP surface. Never expose raw agent sessions, tool payloads or private files."""

import asyncio
import json
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, update

from ..run_credentials import contains_credential
from . import decisions
from .dispatch import enabled
from .routing import Control, Draft, GroupEdit, Send, Stop
from .service import admit, attach, cancel, configure, control
from .store import (
    assets,
    command,
    emit,
    events,
    exchanges,
    one,
    posts,
    profiles,
    public,
    remember,
    room,
    rooms,
    roots,
    summaries,
    turn_view,
    turns,
)


class ReadMark(BaseModel):
    through: int = Field(ge=0)


def matching(term):
    return or_(
        func.lower(posts.c.text).contains(term, autoescape=True),
        select(turns.c.id)
        .where(
            turns.c.post == posts.c.id,
            turns.c.state == "completed",
            func.lower(turns.c.text).contains(term, autoescape=True),
        )
        .exists(),
        select(assets.c.id)
        .where(
            assets.c.post == posts.c.id,
            func.lower(assets.c.info["name"].as_string()).contains(term, autoescape=True),
        )
        .exists(),
    )


def group_routes(core, worker):
    router = APIRouter(prefix="/workbench", tags=["groups"])
    engine = core.store.engine

    def viewer(request, write=False):
        owner = request.state.principal.owner
        if not enabled(core.cfg, owner):
            raise HTTPException(404, "groups_disabled")
        if write and core.cfg.group_mode != "on":
            raise HTTPException(403, "groups_readonly")
        return owner

    @router.get("/capabilities")
    async def caps(request: Request):
        return {
            "groups": core.cfg.group_mode
            if enabled(core.cfg, request.state.principal.owner)
            else "off",
            "multi_bot": {
                "protocol": 1, "mode": core.cfg.multi_bot_mode,
                "snapshots":bool(core.cfg.multi_bot_snapshots and core.cfg.multi_bot_mode=="on"
                    and core.cfg.group_mode=="on" and core.cfg.group_assignments and core.cfg.group_code_source
                    and core.cfg.workspace=="local" and core.cfg.environment=="local"
                    and request.state.principal.admin),
                "knowledge":core.cfg.multi_bot_knowledge and core.cfg.multi_bot_mode=="on",
                "projects":core.cfg.multi_bot_projects and core.cfg.multi_bot_mode in {"on","drain"},
                "handoff":core.cfg.multi_bot_handoff and core.cfg.multi_bot_mode=="on",
                "operations":core.cfg.multi_bot_operations,
                "channels":core.cfg.multi_bot_channels and request.state.principal.admin,
                "sharing":core.cfg.multi_bot_sharing and bool(request.state.principal.tenant),
                "device_tokens":core.cfg.multi_bot_device_tokens and core.cfg.group_remote and request.state.principal.admin,
                "write": core.cfg.multi_bot_mode == "on",
                "actions": core.cfg.multi_bot_mode in {"on","drain"},
            },
            "group_protocol": 1,
            "max_members": 32,
            "collaboration": 1,
            "extensions": {
                "automations": core.cfg.group_automations,
                "scheduler": core.cfg.scheduler and core.cfg.group_automations,
                "sharing": bool(core.cfg.group_sharing and request.state.principal.tenant),
                "connectors": core.cfg.group_connectors,
                "remote": core.cfg.group_remote,
                "admin": request.state.principal.admin,
            },
            "relay": core.cfg.group_relay,
            "assignments": core.cfg.group_assignments,
            "code": bool(
                core.cfg.group_code_source
                and core.cfg.workspace == "local"
                and core.cfg.environment == "local"
                and request.state.principal.admin
            ),
        }

    @router.get("/shareable")
    async def shareable(request: Request, agent_id: str, session_id: str):
        owner = viewer(request)
        s = await core.storage.get_session(owner, agent_id, session_id)
        if not s or s.agent_id != agent_id or s.user_id != owner or s.team_id:
            raise HTTPException(404, "session_not_found")
        messages, _ = await core.storage.list_messages(owner, session_id, limit=20)
        options = []
        for msg in messages:
            text = msg.get_text_content()
            if msg.role in ("assistant", "user") and text and not contains_credential(text):
                options.append({"id": msg.id, "role": msg.role, "text": text[:8000]})
        return options

    @router.get("/groups")
    async def listing(request: Request):
        owner = viewer(request)
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(rooms).filter_by(owner=owner).order_by(rooms.c.updated.desc())
                )
            ).mappings()
            return sorted([public(r) for r in rows], key=lambda g: g["position"])

    @router.get("/groups/{rid}")
    async def get(request: Request, rid: str):
        async with engine.connect() as conn:
            return public(await room(conn, viewer(request), rid))

    @router.post("/groups", status_code=201)
    async def create(request: Request, body: GroupEdit):
        return await configure(core, viewer(request, True), body)

    @router.patch("/groups/{rid}")
    async def edit(request: Request, rid: str, body: GroupEdit):
        result = await configure(core, viewer(request, True), body, rid)
        worker.wake.set()
        return result

    @router.delete("/groups/{rid}")
    async def archive(request: Request, rid: str, revision: int, request_id: str):
        owner = viewer(request, True)
        async with engine.connect() as conn:
            row = await room(conn, owner, rid)
        config = dict(row["config"], revision=revision, request_id=request_id, archived=True)
        return await configure(core, owner, GroupEdit.model_validate(config), rid)

    @router.post("/rooms/{rid}/preview")
    async def preview(request: Request, rid: str, body: Draft):
        if contains_credential(body.text):
            raise HTTPException(422, "private_credential")
        return await admit(core, viewer(request, True), rid, body, preview=True)

    @router.post("/rooms/{rid}/posts", status_code=202)
    async def send(request: Request, rid: str, body: Send):
        if contains_credential(body.text):
            raise HTTPException(422, "private_credential")
        result = await admit(core, viewer(request, True), rid, body, preview=False)
        worker.wake.set()
        return result

    @router.post("/rooms/{rid}/stop")
    async def stop(request: Request, rid: str, body: Stop):
        owner = viewer(request)
        async with engine.begin() as conn:
            cid, previous = await command(conn, owner, "stop", body, rid)
            if previous:
                return previous
            row = await room(conn, owner, rid, lock=True)
            if row["revision"] != body.group_revision:
                raise HTTPException(409, "group_changed")
            ids = [
                m["id"]
                for m in row["config"]["members"]
                if not body.member_id or m["id"] == body.member_id
            ]
            if not ids:
                raise HTTPException(409, "member_unavailable")
            await cancel(conn, rid, ids, "stopped")
            if not body.member_id:
                from .collaboration import fence

                await fence(conn, rid, ids, True)
            await conn.execute(update(rooms).filter_by(id=rid).values(revision=row["revision"] + 1))
            await emit(conn, rid, "room.stopped", through=row["seq"], members=ids)
            result = await remember(
                conn, cid, {"through": row["seq"], "revision": row["revision"] + 1}
            )
        worker.wake.set()
        return result

    @router.post("/turns/{op}/{kind}")
    async def action(request: Request, op: str, kind: str, body: Control):
        if kind not in ("retry", "resolve", "answer"):
            raise HTTPException(404, "unknown_action")
        if contains_credential(body.note):
            raise HTTPException(422, "private_credential")
        result = await control(core, viewer(request, kind != "resolve"), op, kind, body)
        worker.wake.set()
        return result

    @router.get("/group-actions")
    async def actions(request: Request):
        owner = viewer(request)
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(turns)
                    .where(turns.c.owner == owner, turns.c.state.in_(["waiting", "reconciling"]))
                    .order_by(turns.c.updated)
                )
            ).mappings()
            return [
                {
                    "room": r["room"],
                    "post": r["post"],
                    "id": r["id"],
                    "state": r["state"],
                    "name": r["member"]["name"],
                }
                for r in rows
            ]

    @router.get("/group-deliveries")
    async def deliveries(request: Request):
        """Opening a room does not acknowledge the files delivered there."""
        owner = viewer(request)
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(turns.c.room, turns.c.post, turns.c.id, turns.c.member)
                    .where(
                        turns.c.owner == owner,
                        turns.c.state == "completed",
                        turns.c.detail["delivery"]["id"].as_string().is_not(None),
                        turns.c.detail["opened"].as_float().is_(None),
                        ~turns.c.member["agent_id"]
                        .as_string()
                        .in_(
                            select(profiles.c.agent).where(
                                profiles.c.owner == owner,
                                profiles.c.data["notify"].as_boolean().is_(False),
                            )
                        ),
                    )
                    .order_by(turns.c.updated.desc())
                )
            ).mappings()
            return [
                {
                    "room": t["room"],
                    "post": t["post"],
                    "id": t["id"],
                    "name": t["member"]["name"],
                    "state": "delivered",
                }
                for t in rows
            ]

    @router.post("/rooms/{rid}/deliveries/{op}/read")
    async def opened(request: Request, rid: str, op: str):
        owner = viewer(request)
        async with engine.begin() as conn:
            await room(conn, owner, rid, lock=True)
            t = await one(conn, turns, room=rid, owner=owner, id=op, state="completed")
            if not t or "delivery" not in t["detail"]:
                raise HTTPException(404, "turn_not_found")
            if "opened" not in t["detail"]:
                await conn.execute(
                    update(turns)
                    .filter_by(id=op)
                    .values(detail={**t["detail"], "opened": time.time()})
                )
            return {"read": True}

    @router.get("/group-search")
    async def search(
        request: Request,
        q: str = Query(min_length=1, max_length=200),
        offset: int = Query(default=0, ge=0),
    ):
        owner = viewer(request)
        term = q.strip().lower()
        title = rooms.c.config["name"].as_string()
        stmt = (
            select(posts.c.id, posts.c.room, posts.c.text, title.label("title"))
            .join(rooms, rooms.c.id == posts.c.room)
            .where(
                rooms.c.owner == owner,
                posts.c.owner == owner,
                or_(matching(term), func.lower(title).contains(term, autoescape=True)),
            )
            .order_by(posts.c.created.desc(), posts.c.id.desc())
            .offset(offset)
            .limit(31)
        )
        async with engine.connect() as conn:
            rows = (await conn.execute(stmt)).mappings().all()
        return {
            "items": [
                {"id": r["id"], "room": r["room"], "title": r["title"], "excerpt": r["text"][:150]}
                for r in rows[:30]
            ],
            "more": len(rows) > 30,
        }

    @router.get("/rooms/{rid}/posts")
    async def timeline(
        request: Request,
        rid: str,
        before_seq: int | None = None,
        q: str = Query("", max_length=200),
        limit: int = Query(40, ge=1, le=100),
        post_id: str | None = None,
    ):
        owner = viewer(request)
        async with engine.connect() as conn:
            row = await room(conn, owner, rid)
            stmt = select(posts).filter_by(room=rid, owner=owner)
            if before_seq is not None:
                stmt = stmt.where(posts.c.seq < before_seq)
            if post_id:
                stmt = stmt.where(posts.c.id == post_id)
            if q.strip():
                term = q.strip().lower()
                stmt = stmt.where(matching(term))
            rows = (
                (await conn.execute(stmt.order_by(posts.c.seq.desc()).limit(limit + 1)))
                .mappings()
                .all()
            )
            items = {
                p["id"]: {k: v for k, v in p.items() if k not in ("owner", "water")} | {"turns": []}
                for p in reversed(rows[:limit])
            }
            if items:
                for root in (
                    await conn.execute(
                        select(roots).where(roots.c.id.in_(list(items)), roots.c.owner == owner)
                    )
                ).mappings():
                    items[root["id"]]["budget"] = {
                        k: v for k, v in root["data"].items() if k not in ("roster", "stopped")
                    }
                for plan in (
                    await conn.execute(
                        select(summaries)
                        .where(summaries.c.post.in_(list(items)), summaries.c.owner == owner)
                        .order_by(summaries.c.created)
                    )
                ).mappings():
                    items[plan["post"]].setdefault("summaries", []).append(
                        {"id": plan["id"], "state": plan["state"], **plan["data"]}
                    )
                remote_rows = (
                    await conn.execute(
                        select(exchanges)
                        .where(
                            exchanges.c.owner == owner,
                            exchanges.c.room == rid,
                            exchanges.c.kind == "device",
                            exchanges.c.post.in_(list(items)),
                        )
                        .order_by(exchanges.c.created)
                    )
                ).mappings()
                for r in remote_rows:
                    items[r["post"]].setdefault("remote", []).append(
                        {
                            "id": r["id"],
                            "link": r["link"],
                            "name": r["data"]["title"],
                            "state": r["state"],
                            "text": r["data"]["text"],
                            "answer": r["data"].get("answer"),
                        }
                    )
                replies = (
                    await conn.execute(
                        select(turns)
                        .where(turns.c.room == rid, turns.c.post.in_(list(items)))
                        .order_by(turns.c.seq, turns.c.attempt, turns.c.id)
                    )
                ).mappings()
                for t in replies:
                    items[t["post"]]["turns"].append(turn_view(t))
            return {"group": public(row), "items": list(items.values()), "more": len(rows) > limit}

    @router.post("/rooms/{rid}/read")
    async def read(request: Request, rid: str, body: ReadMark):
        async with engine.begin() as conn:
            row = await room(conn, viewer(request), rid, lock=True)
            seen = max(row["seen"], min(body.through, row["water"]))
            await conn.execute(update(rooms).filter_by(id=rid).values(seen=seen))
            return {"through": seen}

    @router.get("/rooms/{rid}/events")
    async def stream(request: Request, rid: str, after: int = Query(0, ge=0)):
        owner = viewer(request)
        async with engine.connect() as conn:
            await room(conn, owner, rid)
        try:
            cursor = max(after, int(request.headers.get("last-event-id", "0")))
        except ValueError as exc:
            raise HTTPException(422, "invalid_cursor") from exc

        async def watch():
            nonlocal cursor
            yield ": ready\n\n"
            idle = 0
            while enabled(core.cfg, owner):
                async with engine.connect() as conn:
                    rows = (
                        (
                            await conn.execute(
                                select(events)
                                .where(events.c.room == rid, events.c.seq > cursor)
                                .order_by(events.c.seq)
                                .limit(100)
                            )
                        )
                        .mappings()
                        .all()
                    )
                for e in rows:
                    cursor = e["seq"]
                    yield f"id: {cursor}\ndata: {json.dumps(dict(e))}\n\n"
                if not rows:
                    idle += 1
                    if idle % 25 == 0:
                        yield ": keepalive\n\n"
                    await asyncio.sleep(0.6)

        return StreamingResponse(
            watch(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @router.post("/rooms/{rid}/assets")
    async def upload(request: Request, rid: str, file: UploadFile):
        owner = viewer(request, True)
        name = Path(file.filename or "upload").name[:160]
        raw = await file.read(6 * 1024 * 1024 + 1)
        if not raw or len(raw) > 6 * 1024 * 1024:
            raise HTTPException(422, "files_too_large")
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        elif raw.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
        elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            mime = "image/webp"
        else:
            try:
                if (
                    b"\x00" in raw
                    or len(raw) > 100000
                    or contains_credential(raw.decode("utf-8-sig"))
                ):
                    raise ValueError
            except ValueError as exc:
                raise HTTPException(422, "unsupported_file") from exc
            mime = "text/plain"
        async with engine.begin() as conn:
            row = await room(conn, owner, rid, lock=True)
            if row["config"]["archived"]:
                raise HTTPException(409, "group_changed")
            return await attach(conn, owner, rid, name, mime, raw)

    @router.get("/rooms/{rid}/assets/{aid}")
    async def download(request: Request, rid: str, aid: str):
        async with engine.connect() as conn:
            f = await one(conn, assets, owner=viewer(request), room=rid, id=aid)
            if not f or (f["expires"] and f["expires"] <= time.time()):
                raise HTTPException(404, "asset_unavailable")
            filename = quote(f["info"]["name"], safe="")
            return Response(
                f["body"],
                media_type=f["info"]["type"],
                headers={
                    "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
                    "X-Content-Type-Options": "nosniff",
                    "Cache-Control": "no-store",
                },
            )

    from .bots import bot_routes
    from .collaboration import collaboration_routes
    from .items import item_routes

    decisions.routes(router,core,viewer)
    collaboration_routes(router, core, worker, viewer)
    bot_routes(router, core, worker, viewer)
    item_routes(router, core, worker, viewer)
    from .extensions import extension_routes

    extension_routes(router, core, worker, viewer)
    return router
