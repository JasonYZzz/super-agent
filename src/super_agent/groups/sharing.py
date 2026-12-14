"""An invited principal gets an isolated projection, never the owner's group routes."""

import time
from typing import Literal
from urllib.parse import quote

from fastapi import HTTPException, Request, Response
from pydantic import Field
from sqlalchemy import select

from .collaboration import member
from .exchange import admit_trigger, create_event, live, locked, record
from .routing import Command
from .store import assets, command, exchanges, links, one, posts, remember, room, turns


class Invitation(Command):
    revision: int
    member_id: str
    guest: str = Field(pattern=r"^[a-f0-9]{64}$")
    scope: Literal["room", "bot"] = "room"
    ask: bool = False
    download: bool = False
    approval: bool = False
    hours: int = Field(default=24, ge=1, le=24 * 90)


class Choice(Command):
    version: int
    decision: Literal["accept", "reject", "leave"]


class Question(Command):
    version: int
    text: str = Field(min_length=1, max_length=8000)


class Copy(Command):
    version: int
    post_id: str
    files: list[str] = Field(default_factory=list, max_length=6)


def guest_identity(request, core):
    p = request.state.principal
    if not p.tenant or not core.cfg.group_sharing:
        raise HTTPException(403, "verified_identity_required")
    return p


async def access(conn, core, p, lid, *, pending=False):
    link = await one(conn, links, id=lid, guest=p.owner, kind="share")
    if not link or link["config"]["tenant"] != p.tenant:
        raise HTTPException(404, "link_missing")
    row, link = await locked(conn, link["owner"], lid)
    if not (
        core.cfg.group_mode == "on"
        and (not core.cfg.group_owners or link["owner"] in core.cfg.group_owners)
        and link["expires"] > time.time()
        and not row["config"]["archived"]
        and member(row, link["member"])
        and (pending or live(core.cfg, link))
    ):
        raise HTTPException(403, "access_revoked")
    return row, link


def routes(router, core, worker, viewer, create, set_state):
    engine = core.store.engine

    @router.get("/invitations")
    async def inbox(request: Request, response: Response):
        viewer(request)
        p = guest_identity(request, core)
        response.headers["Cache-Control"] = "no-store"
        async with engine.connect() as conn:
            stmt = select(links).where(
                links.c.kind == "share",
                links.c.guest == p.owner,
                links.c.state.in_(["invited", "requested", "active"]),
                links.c.expires > time.time(),
            )
            rows = (await conn.execute(stmt)).mappings()
            return {
                "identity": p.owner,
                "invitations": [
                    {k: r[k] for k in ("id", "version", "state", "expires", "owner")}
                    | {k: r["config"][k] for k in ("title", "scope", "ask", "download", "approval")}
                    for r in rows
                    if r["config"]["tenant"] == p.tenant
                ],
            }

    @router.post("/rooms/{rid}/invitations")
    async def invite(request: Request, rid: str, body: Invitation):
        owner = viewer(request, True)
        p = guest_identity(request, core)
        if body.guest == owner or (body.scope == "bot" and body.download):
            raise HTTPException(422, "invalid_guest")
        async with engine.begin() as conn:
            row = await room(conn, owner, rid, lock=True)
            m = member(row, body.member_id)
            if not m:
                raise HTTPException(409, "member_unavailable")
            spec = {
                "title": m["name"] if body.scope == "bot" else row["config"]["name"],
                "scope": body.scope,
                "tenant": p.tenant,
                "ask": body.ask,
                "download": body.download,
                "approval": body.approval,
                "start": row["seq"] + 1,
            }
            return await create(
                conn,
                row,
                body,
                "share",
                spec,
                guest=body.guest,
                expires=time.time() + body.hours * 3600,
            )

    @router.post("/invitations/{lid}/decision")
    async def decide(request: Request, lid: str, body: Choice):
        viewer(request, True)
        p = guest_identity(request, core)
        async with engine.begin() as conn:
            row, l = await access(conn, core, p, lid, pending=True)
            if l["state"] in ("expired", "revoked", "rejected"):
                raise HTTPException(403, "access_revoked")
            cid, old = await command(conn, p.owner, "invitation", body, lid)
            if old:
                return old
            if l["version"] != body.version or (
                body.decision != "leave" and l["state"] != "invited"
            ):
                raise HTTPException(409, "link_changed")
            state = {
                "accept": "requested" if l["config"]["approval"] else "active",
                "reject": "rejected",
                "leave": "revoked",
            }[body.decision]
            return await remember(conn, cid, await set_state(conn, row, l, p.owner, state))

    @router.post("/invitations/{lid}/ask")
    async def ask(request: Request, lid: str, body: Question):
        viewer(request, True)
        p = guest_identity(request, core)
        async with engine.begin() as conn:
            row, l = await access(conn, core, p, lid)
            if not l["config"]["ask"] or body.version != l["version"]:
                raise HTTPException(403, "ask_disabled")
            cid, old = await command(conn, p.owner, "share.ask", body, lid)
            if old:
                return old
            await admit_trigger(
                conn, core, row, l, cid, body.text, {"actor": p.owner, "version": l["version"]}
            )
            await record(conn, l, p.owner, "ask")
            worker.wake.set()
            return await remember(conn, cid, {"id": cid})

    @router.post("/links/{lid}/copy")
    async def share_copy(request: Request, lid: str, body: Copy):
        owner = viewer(request, True)
        p = guest_identity(request, core)
        async with engine.begin() as conn:
            row, l = await locked(conn, owner, lid)
            spec = l["config"]
            if (
                l["kind"] != "share"
                or row["config"]["archived"]
                or not member(row, l["member"])
                or spec["scope"] != "room"
                or spec["tenant"] != p.tenant
                or not live(core.cfg, l)
                or body.version != l["version"]
                or (body.files and not spec["download"])
            ):
                raise HTTPException(403, "access_revoked")
            post = await one(conn, posts, id=body.post_id, owner=owner, room=row["id"])
            if (
                not post
                or post["created"] < l["created"]
                or post["seq"] < spec["start"]
                or not set(body.files) <= {a["id"] for a in post["assets"]}
            ):
                raise HTTPException(403, "history_private")
            cid, old = await command(conn, owner, "share.copy", body, lid)
            if old:
                return old
            await create_event(
                conn,
                l,
                cid,
                "shared",
                {"actor": owner, "version": l["version"], "files": body.files},
                post["id"],
            )
            await record(conn, l, owner, "copy")
            return await remember(conn, cid, {"id": cid})

    @router.get("/invitations/{lid}/messages")
    async def messages(
        request: Request, response: Response, lid: str, q: str = "", offset: int = 0
    ):
        viewer(request)
        p = guest_identity(request, core)
        response.headers["Cache-Control"] = "no-store"
        async with engine.begin() as conn:
            _, l = await access(conn, core, p, lid)
            stmt = (
                select(
                    exchanges.c.id,
                    exchanges.c.data,
                    posts.c.text,
                    posts.c.assets,
                    turns.c.state,
                    turns.c.text.label("answer"),
                )
                .select_from(
                    exchanges.join(posts, posts.c.id == exchanges.c.post).outerjoin(
                        turns, turns.c.id == exchanges.c.operation
                    )
                )
                .where(
                    exchanges.c.link == lid,
                    exchanges.c.data["version"].as_integer() == l["version"],
                )
            )
            if q.strip():
                stmt = stmt.where(
                    posts.c.text.contains(q.strip(), autoescape=True)
                    | (
                        (turns.c.state == "completed")
                        & turns.c.text.contains(q.strip(), autoescape=True)
                    )
                )
            rows = (
                await conn.execute(
                    stmt.order_by(exchanges.c.created.desc()).offset(max(0, offset)).limit(50)
                )
            ).mappings()
            return [
                {
                    "id": r["id"],
                    "text": r["text"],
                    "answer": r["answer"] if r["state"] == "completed" else None,
                    "state": r["state"] or "shared",
                    "files": [
                        {"id": f["id"], "name": f["name"]}
                        for f in r["assets"]
                        if f["id"] in r["data"].get("files", [])
                    ],
                }
                for r in rows
            ]

    @router.get("/invitations/{lid}/files/{eid}/{aid}")
    async def download(request: Request, lid: str, eid: str, aid: str):
        viewer(request)
        p = guest_identity(request, core)
        async with engine.begin() as conn:
            _, l = await access(conn, core, p, lid)
            e = await one(conn, exchanges, id=eid, link=lid, state="shared")
            if (
                not e
                or e["data"]["version"] != l["version"]
                or not l["config"]["download"]
                or aid not in e["data"]["files"]
            ):
                raise HTTPException(403, "access_revoked")
            f = await one(conn, assets, id=aid, owner=l["owner"], room=l["room"], post=e["post"])
            if not f:
                raise HTTPException(404, "asset_unavailable")
            await record(conn, l, p.owner, "download")
            return Response(
                f["body"],
                media_type="application/octet-stream",
                headers={
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                    "Content-Disposition": "attachment; filename*=UTF-8''"
                    + quote(f["info"]["name"], safe=""),
                },
            )
