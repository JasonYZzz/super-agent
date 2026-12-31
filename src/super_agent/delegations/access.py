"""Project authorization, versioned objects and metadata-only audit events."""

import time
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import insert, select, update

from ..groups.store import command, digest, one, remember
from ..records import projects
from .store import objects

RIGHTS = {
    "owner": {"view", "invite", "dispatch", "approve", "download", "share", "revoke", "admin"},
    "executor": {"view", "dispatch", "download"},
    "observer": {"view", "download"},
    "guest": {"view"},
}


def require(condition, reason="scope_denied", status=403):
    if not condition:
        raise HTTPException(status, reason)


async def project(conn, pid, owner=None, *, lock=False):
    if lock:
        await conn.execute(update(projects).filter_by(id=pid).values(updated=projects.c.updated))
    p = await one(conn, projects, id=pid)
    require(
        p and not p["archived"] and (owner is None or p["owner"] == owner),
        "project_unavailable",
        404,
    )
    return p


async def get(conn, p, kind, key, *, state=None):
    value = await one(conn, objects, project=p["id"], owner=p["owner"], kind=kind, id=key)
    require(value, "resource_unavailable", 404)
    if state:
        require(value["state"] == state, "resource_changed", 409)
    return value


async def records(conn, p, kind, *, state=None):
    q = select(objects).filter_by(project=p["id"], owner=p["owner"], kind=kind)
    if state:
        q = q.filter_by(state=state)
    return (await conn.execute(q.order_by(objects.c.created, objects.c.id))).mappings().all()


async def add(conn, p, kind, data, state="pending", key=None):
    now = time.time()
    value = {
        "id": key or uuid4().hex,
        "project": p["id"],
        "owner": p["owner"],
        "kind": kind,
        "state": state,
        "version": 1,
        "created": now,
        "updated": now,
        "data": data,
    }
    await conn.execute(insert(objects).values(**value))
    return value


async def save(conn, r, state, **data):
    values = {
        "state": state,
        "version": r["version"] + 1,
        "updated": time.time(),
        "data": {**r["data"], **data},
    }
    changed = await conn.execute(
        update(objects)
        .filter_by(id=r["id"], owner=r["owner"], project=r["project"], version=r["version"])
        .values(**values)
    )
    require(changed.rowcount, "resource_changed", 409)
    return dict(r, **values)


def public_object(r):
    return {k: r[k] for k in ("id", "version", "kind", "state", "created", "updated")}


async def audit(conn, p, actor, action, r, **fields):
    # No prompts, access tokens, file contents, names or private session IDs.
    await add(
        conn,
        p,
        "audit",
        dict(
            actor=actor,
            acting_for=p["owner"],
            action=action,
            target=r["id"],
            version=r.get("version", 1),
            at=time.time(),
            **fields,
        ),
        "recorded",
    )


async def authorize(conn, p, principal, right, *, shared=True, resource=None):
    if principal.owner == p["owner"]:
        return None
    require(shared and principal.tenant)
    now = time.time()
    for r in await records(conn, p, "access", state="active"):
        d = r["data"]
        if (
            d["tenant"] == principal.tenant
            and d["subject"] == principal.owner
            and d["expires"] > now
            and right in d["rights"]
            and right in RIGHTS[d["role"]]
        ):
            if resource is not None and (
                resource["created"] < d["since"]
                or (d["resources"] and resource["id"] not in d["resources"])
            ):
                continue
            return r
    raise HTTPException(403, "scope_denied")


@asynccontextmanager
async def scope(core, request, pid, right="admin", *, write=False, drain=False):
    cfg = core.cfg
    require(
        cfg.multi_bot_projects
        and cfg.multi_bot_mode in ({"on"} if write and not drain else {"on", "drain"})
    )
    actor = request.state.principal
    async with core.store.engine.begin() as conn:
        p = await project(conn, pid, lock=write)
        grant = await authorize(conn, p, actor, right, shared=cfg.multi_bot_sharing)
        yield conn, p, actor, grant


@asynccontextmanager
async def mutation(core, request, pid, body, action, right="admin", *, drain=False):
    async with scope(core, request, pid, right, write=True, drain=drain) as (conn, p, actor, grant):
        cid, replay = await command(conn, actor.owner, "project." + action, body, pid)
        result = {}
        yield conn, p, actor, grant, replay, result
        if replay is None:
            require(result, "missing_result", 500)
            await remember(conn, cid, result)
            await audit(conn, p, actor.owner, action, result, request=digest(body.request_id))
