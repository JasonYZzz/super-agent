"""Room-serialized triggers and their authorization boundary."""

import time

from fastapi import HTTPException
from sqlalchemy import func, insert, select, update

from ..run_credentials import contains_credential
from .collaboration import member, new_root
from .store import (
    ACTIVE,
    audit,
    emit,
    exchanges,
    links,
    one,
    posts,
    profiles,
    room,
    rooms,
    roots,
    transition,
    turns,
    uid,
)


def available(cfg, link):
    if cfg.group_mode != "on" or (cfg.group_owners and link["owner"] not in cfg.group_owners):
        return False
    match link["kind"]:
        case "schedule" | "watch":
            return cfg.group_automations
        case "share":
            return cfg.group_sharing
        case "channel":
            return link["config"]["provider"] in cfg.group_connectors
        case "device" | "inbox":
            return cfg.group_remote
    return False


def live(cfg, link, now=None):
    return bool(
        link
        and available(cfg, link)
        and link["state"] == "active"
        and (not link["expires"] or link["expires"] > (now or time.time()))
    )


async def locked(conn, owner, lid):
    link = await one(conn, links, id=lid, owner=owner)
    if not link:
        raise HTTPException(404, "link_missing")
    row = await room(conn, owner, link["room"], lock=True)
    return row, await one(conn, links, id=lid, owner=owner)


async def record(conn, link, actor, action):
    await conn.execute(
        insert(audit).values(
            id=uid(),
            owner=link["owner"],
            actor=actor,
            action=action,
            link=link["id"],
            version=link["version"],
            created=time.time(),
        )
    )


async def create_event(conn, link, eid, state, data, post=None, operation=None):
    now = time.time()
    await conn.execute(
        insert(exchanges).values(
            id=eid,
            link=link["id"],
            kind=link["kind"],
            room=link["room"],
            owner=link["owner"],
            post=post,
            operation=operation,
            state=state,
            data=data,
            created=now,
            updated=now,
        )
    )
    await emit(conn, link["room"], "exchange.changed", post, operation, exchange=eid, state=state)
    return {"id": eid, "state": state, "post": post, "operation": operation}


async def change(conn, event, state, **data):
    await conn.execute(
        update(exchanges)
        .filter_by(id=event["id"])
        .values(state=state, updated=time.time(), data={**event["data"], **data})
    )
    await emit(
        conn,
        event["room"],
        "exchange.changed",
        event["post"],
        event["operation"],
        exchange=event["id"],
        state=state,
    )


async def cancel_link(conn, link):
    pending = (
        (
            await conn.execute(
                select(exchanges).where(
                    exchanges.c.link == link["id"],
                    exchanges.c.state.in_(
                        [
                            "received",
                            "access_request",
                            "queued",
                            "proposed",
                            "outbox",
                            "sending",
                            "pending",
                            "accepted",
                            "retry",
                            "approval",
                        ]
                    ),
                )
            )
        )
        .mappings()
        .all()
    )
    for e in pending:
        t = await one(conn, turns, id=e["operation"]) if e["operation"] else None
        if (
            e["state"] == "queued"
            and t
            and (
                t["state"] not in ACTIVE
                or (link["kind"] == "schedule" and t["state"] not in ("queued", "dispatching"))
            )
            and link["kind"] != "channel"
        ):
            continue
        if (
            t
            and t["state"] in ("queued", "dispatching", "running", "waiting")
            and link["kind"] in ("share", "channel", "inbox", "schedule")
        ):
            await transition(conn, t, "revoked", text="", extra={"reason": "access_revoked"})
        state = {"sending": "unknown", "accepted": "cancel_unconfirmed"}.get(e["state"], "revoked")
        await change(conn, e, state)


async def check_turn(conn, cfg, t):
    """The same check applies before calling the model and before committing an answer."""
    if (
        t["detail"].get("origin") == "schedule"
        and t["state"] == "dispatching"
        and not cfg.group_automations
    ):
        return False
    policy = t["detail"].get("policy_version")
    if policy is not None:
        from ..run_store import RunStore

        if not await RunStore.lock_source_policy(conn, t["owner"], {"policy_version": policy}):
            return False
    key = t["detail"].get("authorization")
    if not key:
        return True
    link = await one(conn, links, id=key, owner=t["owner"], room=t["room"])
    return live(cfg, link) and link["version"] == t["detail"]["grant_version"]


async def admit_trigger(conn, core, row, link, eid, text, data, *, received=None):
    """Called under the room write lock. Trigger text never chooses the recipient."""
    from .service import enqueue, prepare

    if not live(core.cfg, link):
        raise HTTPException(409, "link_inactive")
    if not text.strip() or len(text) > 12000 or contains_credential(text):
        raise HTTPException(422, "invalid_material")
    m = member(row, link["member"])
    if row["config"]["archived"] or not m or m["agent_id"] != link["agent"]:
        raise HTTPException(409, "member_unavailable")
    owner, rid = row["owner"], row["id"]
    if await conn.scalar(
        select(profiles.c.id)
        .where(
            profiles.c.owner == owner,
            profiles.c.agent.in_(["*", link["agent"]]),
            profiles.c.data["paused"].as_boolean().is_(True),
        )
        .limit(1)
    ):
        raise HTTPException(409, "member_paused")
    if (
        await conn.scalar(
            select(func.count())
            .select_from(turns)
            .where(turns.c.room == rid, turns.c.state.in_(ACTIVE))
        )
        >= 256
    ):
        raise HTTPException(429, "room_busy")
    await prepare(core, owner, m)
    post = {
        "id": uid(),
        "owner": owner,
        "room": rid,
        "seq": row["seq"] + 1,
        "text": text,
        "assets": [],
        "audience": [m["id"]],
        "water": row["water"],
        "created": time.time(),
    }
    await conn.execute(update(rooms).filter_by(id=rid).values(seq=post["seq"]))
    await conn.execute(insert(posts).values(**post))
    await new_root(conn, core, row, post)
    detail = {"origin": link["kind"], "exchange": eid}
    if "policy_version" in data:
        detail["policy_version"] = data["policy_version"]
    if link["kind"] in ("share", "channel", "inbox"):
        # Never pass owner history, personal tools, or an automatic relay through a grant.
        detail.update(authorization=link["id"], grant_version=link["version"])
        if link["kind"] == "inbox":
            detail["deadline_at"] = data["expires"]
        root = await one(conn, roots, id=post["id"])
        await conn.execute(
            update(roots).filter_by(id=post["id"]).values(data={**root["data"], "enabled": False})
        )
    await emit(conn, rid, "post.created", post["id"], author=link["kind"])
    op = await enqueue(conn, post, m, detail=detail)
    if received:
        await conn.execute(
            update(exchanges)
            .filter_by(id=eid)
            .values(post=post["id"], operation=op, state="queued", updated=time.time())
        )
        return {"id": eid, "post": post["id"], "operation": op, "state": "queued"}
    return await create_event(conn, link, eid, "queued", data, post["id"], op)
