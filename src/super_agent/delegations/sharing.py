"""Scoped collaboration views. Public grants never authorize access to private Runs."""

import time
from typing import Literal

from fastapi import HTTPException, Request, Response
from pydantic import Field

from ..groups.routing import Command
from ..groups.store import digest
from ..run_credentials import contains_credential
from .access import (
    RIGHTS,
    add,
    authorize,
    get,
    mutation,
    public_object,
    records,
    require,
    save,
    scope,
)
from .workspace import Revision, grant_for


class Invite(Command):
    subject: str = Field(pattern="^[a-f0-9]{64}$")
    role: Literal["executor", "observer", "guest"]
    bots: list[str] = Field(default_factory=list, max_length=20)
    resources: list[str] = Field(default_factory=list, max_length=100)
    rights: list[str] = Field(default_factory=list, max_length=4)
    ttl: int = Field(default=3600, ge=1, le=2592000)
    history: bool = False


class TaskRequest(Command):
    agent_id: str
    goal: str = Field(min_length=1, max_length=2000)


class Note(Command):
    topic: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=4000)
    source: str
    role: str | None = None
    kind: Literal["decision", "suggestion"] = "decision"
    visibility: Literal["private", "team"] = "private"
    ttl: int = Field(default=86400, ge=60, le=31536000)
    previous: str | None = None


class Decide(Revision):
    action: Literal["approve", "reject", "revoke", "rollback"]


def active(r, now):
    return r["state"] == "approved" and r["data"]["expires"] > now


async def source_allowed(conn, p, note):
    d = note["data"]
    if d["source"] == "manual":
        return d["author"] == p["owner"]
    try:
        source = await get(conn, p, "delivery", d["source"])
        s = source["data"]
        await grant_for(conn, p["owner"], s["agent"], s["grant"])
        if d["author"] == p["owner"]:
            return source["state"] in {"accepted", "returned"}
        access = await get(conn, p, "access", d.get("access"), state="active")
        a = access["data"]
        return (
            source["state"] == "accepted"
            and a["subject"] == d["author"]
            and "dispatch" in a["rights"]
            and source["id"] in a["resources"]
            and source["created"] >= a["since"]
            and a["expires"] > time.time()
        )
    except HTTPException:
        return False


async def visible(conn, p, actor, r, right="view"):
    try:
        g = await authorize(conn, p, actor, right, resource=r)
    except HTTPException:
        return False
    if not g:
        return True
    if r["kind"] == "knowledge":
        return (
            r["data"]["visibility"] == "team"
            and active(r, time.time())
            and await source_allowed(conn, p, r)
        )
    return r["state"] == "accepted" and r["id"] in g["data"]["resources"]


async def knowledge(conn, p, aid):
    now = time.time()
    return [
        {
            "id": r["id"],
            "version": r["version"],
            "topic": r["data"]["topic"],
            "text": r["data"]["text"],
        }
        for r in await records(conn, p, "knowledge", state="approved")
        if active(r, now)
        and r["data"]["visibility"] == "team"
        and r["data"]["role"] in {None, aid}
        and await source_allowed(conn, p, r)
    ]


async def suggest(conn, p, delivery, actor, reason):
    require(reason.strip() and not contains_credential(reason), "private_material", 422)
    # Only an explicit human review can propose a rule. The original conversation
    # and member report never become training material.
    aid = delivery["data"]["agent"]
    signature = digest([actor.owner, aid, "review", " ".join(reason.split())])
    for prior in await records(conn, p, "knowledge"):
        if prior["data"]["signature"] == signature:
            return prior["id"]
    topic = "review." + aid
    previous = next(
        (
            x["id"]
            for x in await records(conn, p, "knowledge", state="approved")
            if x["data"]["topic"] == topic and active(x, time.time())
        ),
        None,
    )
    r = await add(
        conn,
        p,
        "knowledge",
        {
            "kind": "suggestion",
            "text": reason,
            "topic": topic,
            "role": aid,
            "source": delivery["id"],
            "visibility": "team",
            "author": actor.owner,
            "signature": signature,
            "expires": time.time() + 30 * 86400,
            "previous": previous,
        },
    )
    return r["id"]


async def invalidate(conn, p, subject):
    for note in await records(conn, p, "knowledge"):
        if note["data"]["author"] == subject and note["state"] in {
            "pending",
            "approved",
            "replaced",
        }:
            await save(conn, note, "revoked")
    for kind in ("channel", "reminder", "request", "task_request"):
        for r in await records(conn, p, kind):
            if r["data"].get("subject") == subject and r["state"] not in {
                "revoked",
                "redacted",
                "done",
                "delivered",
                "unknown",
            }:
                if kind == "request":
                    from .channels import cancel_outbound

                    await cancel_outbound(conn, p, r)
                await save(conn, r, "revoked")


def routes(router, core):
    @router.get("/invitations")
    async def invitations(request: Request, response: Response):
        from sqlalchemy import select

        from ..records import projects
        from .store import objects

        actor = request.state.principal
        require(
            core.cfg.multi_bot_projects
            and core.cfg.multi_bot_mode in {"on", "drain"}
            and core.cfg.multi_bot_sharing
            and actor.tenant
        )
        response.headers["Cache-Control"] = "private, no-store"
        async with core.store.engine.connect() as conn:
            c = objects.c
            rows = await conn.execute(
                select(projects.c.id, projects.c.name, c.data)
                .join_from(projects, objects, projects.c.id == c.project)
                .where(
                    c.kind == "access",
                    c.state == "active",
                    c.data["subject"].as_string() == actor.owner,
                    c.data["tenant"].as_string() == actor.tenant,
                    projects.c.archived == 0,
                    projects.c.owner == c.owner,
                )
            )
            return [
                {"id": pid, "name": name, "role": d["role"]}
                for pid, name, d in rows
                if d["expires"] > time.time()
            ]

    @router.post("/{pid}/tasks")
    async def ask(pid: str, body: TaskRequest, request: Request):
        from ..groups.bots import check_active, owned

        async with mutation(core, request, pid, body, "request_task", "dispatch") as (
            conn,
            p,
            actor,
            g,
            old,
            result,
        ):
            require(g and body.agent_id in g["data"].get("bots", []) and not g["data"]["resources"])
            require(
                not contains_credential(body.goal) and body.goal.strip(), "private_material", 422
            )
            if old:
                return old
            bot = await owned(core, p["owner"], body.agent_id)
            require(bot.data.chat_config.invite_config.invitable)
            await check_active(core, p["owner"], body.agent_id)
            item = await add(
                conn,
                p,
                "task_request",
                {
                    "subject": actor.owner,
                    "agent": body.agent_id,
                    "goal": body.goal,
                    "access": g["id"],
                    "expires": g["data"]["expires"],
                },
            )
            result.update(public_object(item))
            return result

    @router.post("/{pid}/access")
    async def invite(pid: str, body: Invite, request: Request):
        async with mutation(core, request, pid, body, "access", "invite") as (
            conn,
            p,
            actor,
            _,
            old,
            result,
        ):
            require(core.cfg.multi_bot_sharing and actor.tenant and actor.owner != body.subject)
            if old:
                return old
            rights = set(body.rights or RIGHTS[body.role])
            require("view" in rights and rights <= RIGHTS[body.role], "invalid_rights")
            if body.bots:
                from ..groups.bots import check_active, owned

                for aid in body.bots:
                    bot = await owned(core, p["owner"], aid)
                    require(bot.data.chat_config.invite_config.invitable)
                    await check_active(core, p["owner"], aid)
            for rid in body.resources:
                r = await get(conn, p, "delivery", rid, state="accepted")
                await grant_for(conn, p["owner"], r["data"]["agent"], r["data"]["grant"])
            for r in await records(conn, p, "access", state="active"):
                if r["data"]["subject"] == body.subject:
                    await save(conn, r, "revoked")
                    await invalidate(conn, p, body.subject)
            now = time.time()
            row = await add(
                conn,
                p,
                "access",
                {
                    "subject": body.subject,
                    "tenant": actor.tenant,
                    "role": body.role,
                    "rights": sorted(rights),
                    "resources": body.resources,
                    "bots": body.bots,
                    "since": 0 if body.history else now,
                    "expires": now + body.ttl,
                },
                "active",
            )
            result.update(public_object(row), **row["data"])
            return result

    @router.post("/{pid}/access/{key}/revoke")
    async def revoke(pid: str, key: str, body: Revision, request: Request):
        async with mutation(
            core, request, pid, body, "revoke-access:" + key, "revoke", drain=True
        ) as (
            conn,
            p,
            _,
            _,
            old,
            result,
        ):
            if old:
                return old
            r = await get(conn, p, "access", key, state="active")
            require(body.version == r["version"], "version_changed", 409)
            await invalidate(conn, p, r["data"]["subject"])
            result.update(public_object(await save(conn, r, "revoked")))
            return result

    @router.get("/{pid}/shared")
    async def shared(pid: str, request: Request, response: Response):
        response.headers["Cache-Control"] = "private, no-store"
        async with scope(core, request, pid, "view") as (conn, p, actor, g):
            docs = []
            for r in await records(conn, p, "delivery", state="accepted" if g else None):
                if await visible(conn, p, actor, r):
                    try:
                        await grant_for(conn, p["owner"], r["data"]["agent"], r["data"]["grant"])
                    except HTTPException:
                        continue
                    docs.append(
                        dict(
                            public_object(r),
                            coverage=r["data"]["coverage"],
                            tested=r["data"].get("tested", False),
                            root=r["data"]["root"],
                            step=r["data"]["step"],
                            attempt=r["data"]["attempt"],
                        )
                    )
            notes = []
            if core.cfg.multi_bot_knowledge:
                for r in await records(conn, p, "knowledge"):
                    if await visible(conn, p, actor, r):
                        data = {
                            k: v
                            for k, v in r["data"].items()
                            if (not g and k != "access")
                            or k in {"topic", "text", "expires", "kind", "source"}
                        }
                        notes.append(
                            dict(
                                public_object(r),
                                **data,
                                active=active(r, time.time()) and await source_allowed(conn, p, r),
                            )
                        )
            tasks = []
            for r in await records(conn, p, "task_request"):
                d = r["data"]
                if (
                    r["state"] not in {"revoked", "redacted"}
                    and (not g or g["id"] == d["access"])
                    and d["expires"] > time.time()
                ):
                    tasks.append(
                        dict(
                            public_object(r),
                            agent=d["agent"],
                            goal=d["goal"],
                            **({} if g else {"access": d["access"]}),
                        )
                    )
            return {
                "tasks": tasks,
                "role": g["data"]["role"] if g else "owner",
                "bots": g["data"].get("bots", []) if g else [],
                "history_since": g["data"]["since"] if g else 0,
                "rights": g["data"]["rights"] if g else sorted(RIGHTS["owner"]),
                "deliveries": docs,
                "knowledge": notes,
            }

    @router.get("/{pid}/deliveries/{key}")
    async def download(pid: str, key: str, request: Request, response: Response):
        response.headers["Cache-Control"] = "private, no-store"
        async with scope(core, request, pid, "download") as (conn, p, actor, g):
            r = await get(conn, p, "delivery", key, state="accepted" if g else None)
            require(await visible(conn, p, actor, r, "download"))
            d = r["data"]
            await grant_for(conn, p["owner"], d["agent"], d["grant"])
            require(digest(d["files"]) == d["patch"], "evidence_changed", 409)
            if "report_data" in d:
                require(
                    digest(d["report_data"]) == d["report"]
                    and digest(d["proofs"]) == d["proof_digest"],
                    "evidence_changed",
                    409,
                )
            out = {
                k: v
                for k, v in d.items()
                if not g or k in {"coverage", "coverage_types", "tested", "files", "stage"}
            }
            out["proofs"] = [
                {k: v for k, v in x.items() if not g or k not in {"author", "worker"}}
                for x in d.get("proofs", [])
            ]
            return dict(public_object(r), **out)

    @router.post("/{pid}/knowledge")
    async def propose(pid: str, body: Note, request: Request):
        require(core.cfg.multi_bot_knowledge)
        async with mutation(core, request, pid, body, "propose", "dispatch") as (
            conn,
            p,
            actor,
            g,
            old,
            result,
        ):
            require(
                body.topic.strip()
                and body.text.strip()
                and not contains_credential(body.model_dump_json()),
                "private_material",
                422,
            )
            if body.source != "manual":
                source = await get(conn, p, "delivery", body.source)
                require(await visible(conn, p, actor, source))
                await grant_for(conn, p["owner"], source["data"]["agent"], source["data"]["grant"])
            else:
                require(not g and body.kind == "decision")
            if old:
                return old
            signature = digest([actor.owner, body.model_dump(exclude={"request_id"})])
            for r in await records(conn, p, "knowledge"):
                if r["data"]["signature"] == signature:
                    result.update(public_object(r))
                    return result
            row = await add(
                conn,
                p,
                "knowledge",
                dict(
                    **body.model_dump(exclude={"request_id"}),
                    author=actor.owner,
                    access=g["id"] if g else None,
                    signature=signature,
                    expires=time.time() + body.ttl,
                ),
            )
            result.update(public_object(row))
            return result

    @router.post("/{pid}/knowledge/{key}")
    async def decide(pid: str, key: str, body: Decide, request: Request):
        require(core.cfg.multi_bot_knowledge)
        async with mutation(core, request, pid, body, "review-note:" + key, "approve") as (
            conn,
            p,
            actor,
            _,
            old,
            result,
        ):
            if old:
                return old
            r = await get(conn, p, "knowledge", key)
            d = r["data"]
            require(r["version"] == body.version, "version_changed", 409)
            if body.action in {"approve", "reject"}:
                require(r["state"] == "pending", "decision_closed", 409)
            else:
                require(r["state"] == "approved", "decision_closed", 409)
            if body.action == "approve":
                require(d["expires"] > time.time(), "decision_expired", 409)
                require(await source_allowed(conn, p, r), "source_revoked")
                if d["author"] != p["owner"]:
                    from ..identity import Principal

                    source = await get(conn, p, "delivery", d["source"], state="accepted")
                    await grant_for(
                        conn, p["owner"], source["data"]["agent"], source["data"]["grant"]
                    )
                    await authorize(
                        conn,
                        p,
                        Principal(d["author"], False, actor.tenant),
                        "dispatch",
                        shared=core.cfg.multi_bot_sharing,
                        resource=source,
                    )
                previous = [
                    x
                    for x in await records(conn, p, "knowledge", state="approved")
                    if active(x, time.time())
                    and all(x["data"][k] == d[k] for k in ("topic", "role", "visibility"))
                ]
                require(
                    [x["id"] for x in previous] == ([d["previous"]] if d["previous"] else []),
                    "decision_conflict",
                    409,
                )
                for x in previous:
                    await save(conn, x, "replaced", replacement=r["id"])
            elif body.action == "rollback":
                require(d["previous"], "no_previous", 409)
                prev = await get(conn, p, "knowledge", d["previous"], state="replaced")
                require(
                    prev["data"]["expires"] > time.time()
                    and await source_allowed(conn, p, prev)
                    and prev["data"].get("replacement") == key,
                    "previous_expired",
                    409,
                )
                await save(conn, prev, "approved", replacement=None)
            state = {
                "approve": "approved",
                "reject": "rejected",
                "revoke": "revoked",
                "rollback": "rolled_back",
            }[body.action]
            result.update(public_object(await save(conn, r, state, reviewer=actor.owner)))
            return result

    @router.get("/{pid}/audit")
    async def history(pid: str, request: Request):
        async with scope(core, request, pid) as (conn, p, _, _):
            return [r["data"] for r in await records(conn, p, "audit")]
