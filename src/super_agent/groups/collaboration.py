"""Topic rosters, bounded follow-up turns and snapshot-based summaries."""

import time

from fastapi import HTTPException, Request
from pydantic import Field
from sqlalchemy import insert, select, update

from ..policy import pinned_policy
from ..run_credentials import contains_credential
from .routing import Command, Draft, resolve
from .store import (
    command,
    digest,
    emit,
    one,
    posts,
    profiles,
    public,
    remember,
    room,
    rooms,
    roots,
    summaries,
    transition,
    turns,
    uid,
)

REPLY_TOOL = {
    "type": "function",
    "function": {
        "name": "reply_peer",
        "description": "Answer the peer's question or decline with a reason. This returns a public receipt.",
        "parameters": {
            "type": "object",
            "properties": {
                "decision": {"type": "string", "enum": ["answer", "decline", "insufficient"]},
                "text": {"type": "string"},
            },
            "required": ["decision", "text"],
            "additionalProperties": False,
        },
    },
}


PEER_TOOL = {
    "type": "function",
    "function": {
        "name": "request_peer",
        "description": "Ask one listed group peer for input, or hand off. Use the exact name. An ask returns the answer to you.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "text": {"type": "string"},
                "kind": {"type": "string", "enum": ["ask", "handoff"]},
            },
            "required": ["name", "text", "kind"],
            "additionalProperties": False,
        },
    },
}


class Topic(Command):
    revision: int
    name: str = Field(default="", max_length=100)
    closed: bool = False


class Summary(Command):
    revision: int
    member_id: str
    required: list[str] = Field(min_length=1, max_length=32)
    wait_seconds: int = Field(default=0, ge=0, le=86400)
    allow_missing: bool = False


class Continue(Command):
    revision: int
    operation_id: str
    extra: int = Field(default=2, ge=1, le=6)


def topic_config(parent, old, name, closed):
    retained = {m["agent_id"]: m for m in old.get("members", [])}
    members = []
    for m in parent["config"]["members"]:
        prev = retained.get(m["agent_id"])
        members.append(dict(m, id=prev["id"] if prev else uid()))
    return dict(
        parent["config"],
        members=members,
        parent=parent["id"],
        name=name,
        closed=closed,
        archived=closed or parent["config"]["archived"],
    )


async def sync_topics(conn, parent):
    from .service import cancel

    ids = await conn.scalars(
        select(rooms.c.id)
        .where(
            rooms.c.owner == parent["owner"], rooms.c.config["parent"].as_string() == parent["id"]
        )
        .order_by(rooms.c.id)
    )
    for rid in ids:
        row = await room(conn, parent["owner"], rid, lock=True)
        old = row["config"]
        cfg = topic_config(parent, old, old["name"], old["closed"])
        if cfg["archived"]:
            await fence(conn, rid, [], True)
        allowed = {m["id"] for m in cfg["members"] if not m["paused"] and not cfg["archived"]}
        await cancel(
            conn, rid, [m["id"] for m in old["members"] if m["id"] not in allowed], "revoked"
        )
        await conn.execute(
            update(rooms).filter_by(id=rid).values(config=cfg, revision=row["revision"] + 1)
        )
        await emit(conn, rid, "membership.changed")


async def new_root(conn, core, row, post):
    policy = pinned_policy(core.cfg, {"conversation": True})["name"]
    data = {
        "enabled": bool(row["config"].get("relay") and core.cfg.group_relay),
        "policy": policy,
        "max_steps": min(6, core.cfg.run_max_replies) if policy == "capped" else 6,
        "max_depth": 4,
        "used": 0,
        "tokens": 0,
        "reserved": 0,
        "step_limit": core.cfg.run_max_replies if policy == "capped" else None,
        "cap": min(core.cfg.run_token_budget, core.cfg.token_budget)
        if policy == "capped"
        else 120000,
        "stopped": [],
        "closed": False,
        "extensions": 0,
        "roster": [m["id"] for m in row["config"]["members"]],
    }
    await conn.execute(
        insert(roots).values(id=post["id"], room=row["id"], owner=row["owner"], data=data)
    )


def member(row, mid):
    return next((m for m in row["config"]["members"] if m["id"] == mid and not m["paused"]), None)


async def fence(conn, rid, mids, whole=False):
    if whole:
        from .remote import cancel_room

        await cancel_room(conn, rid)
    # All rows are protected by the same room write lock as enqueue.
    rows = (await conn.execute(select(roots).filter_by(room=rid))).mappings()
    for r in rows:
        data = r["data"]
        if whole:
            data["closed"] = True
        else:
            data["stopped"] = sorted(set(data["stopped"]) | set(mids))
        await conn.execute(update(roots).filter_by(id=r["id"]).values(data=data))
    pending = (
        await conn.execute(select(summaries).filter_by(room=rid, state="pending"))
    ).mappings()
    for plan in pending:
        if whole or plan["data"]["member_id"] in mids:
            await conn.execute(update(summaries).filter_by(id=plan["id"]).values(state="stopped"))


async def append_turn(conn, post, m, detail):
    from sqlalchemy import func

    from .service import enqueue

    last = await conn.scalar(
        select(func.max(turns.c.attempt)).filter_by(post=post["id"], session=m["id"])
    )
    return await enqueue(conn, post, m, (last or 0) + 1, detail)


def recipients(row, t, text, request):
    members = row["config"]["members"]
    if request:
        return [m for m in members if m["name"] == request["name"]]
    if t["detail"].get("kind") == "ask":
        return [m for m in members if m["id"] == t["detail"]["return_to"]]
    if not text or len(text) > 32000:
        return []
    try:
        targets, route = resolve(Draft(group_revision=row["revision"], text=text), row)
    except HTTPException:
        return []
    if route["reason"] != "explicit" or route.get("broadcast"):
        return []
    # Resolver offsets are UTF-16 for the editor. Keep the actual, unquoted trigger.
    positions = {}
    raw = text.encode("utf-16-le")
    for hit in route["mentions"]:
        positions.setdefault(hit["member_id"], hit["start"])
    return [
        dict(m, trigger_at=len(raw[: 2 * positions[m["id"]]].decode("utf-16-le"))) for m in targets
    ]


async def finish_public(conn, core, row, t, text, info, request=None, manual=0):
    root = await one(conn, roots, id=t["post"])
    if (
        info.get("proposal")
        or not root
        or not root["data"]["enabled"]
        or t["detail"].get("kind") in ("summary", "receipt")
    ):
        if request or manual:
            raise HTTPException(409, "relay_disabled")
        return await transition(conn, t, "completed", text=text, extra=info)
    ledger = root["data"]
    if manual:
        if (
            not t["detail"].get("blocked")
            or ledger["closed"]
            or ledger["extensions"] >= 3
            or t["session"] in ledger["stopped"]
        ):
            raise HTTPException(409, "cannot_continue")
        ledger["extensions"] += 1
        ledger["max_steps"] += manual
        ledger["max_depth"] += manual
        if ledger.get("step_limit") is not None:
            ledger["max_steps"] = min(ledger["max_steps"], ledger["step_limit"])
        if ledger["policy"] != "capped":
            ledger["cap"] += manual * 20000
    else:
        # Settlement runs in the same room transaction, including quiet/failed calls.
        result = await transition(conn, t, "completed", text=text, extra=info)
        ledger = (await one(conn, roots, id=t["post"]))["data"]
    children = list(t["detail"].get("children", []))
    depth = t["detail"].get("depth", 0) + 1
    post = await one(conn, posts, id=t["post"])
    targets = recipients(row, t, text, request)
    blocked = None
    peers = []
    if not (core.cfg.group_relay and row["config"].get("relay")) or ledger["closed"]:
        targets = []
        if request:
            blocked = "relay_disabled"
    if request and not targets:
        blocked = "member_unavailable"
    if manual:
        result = t
    paused = set()
    if targets:
        paused = set(
            await conn.scalars(
                select(profiles.c.agent).where(
                    profiles.c.owner == row["owner"],
                    profiles.c.data["paused"].as_boolean().is_(True),
                )
            )
        )
    for target in targets:
        m = dict(target)
        at = m.pop("trigger_at", 0)
        mid = m["id"]
        if mid in children:
            continue
        if (
            mid == t["session"]
            or mid not in ledger["roster"]
            or mid in ledger["stopped"]
            or m["paused"]
            or "*" in paused
            or m["agent_id"] in paused
        ):
            if request:
                blocked = "member_unavailable"
            continue
        reserve = min(20000, max(1, ledger["cap"] // 6))
        if (
            ledger["used"] >= ledger["max_steps"]
            or depth > ledger["max_depth"]
            or ledger["tokens"] + ledger.get("reserved", 0) + reserve > ledger["cap"]
            or len(peers) >= 3
        ):
            blocked = "relay_limit"
            break
        kind = (
            request["kind"]
            if request
            else ("receipt" if t["detail"].get("kind") == "ask" else "mention")
        )
        trigger = request["text"] if request else text
        if kind == "receipt" and result["detail"].get("decision") == "decline":
            trigger = "Peer declined: " + text
        if kind == "mention":
            trigger = trigger[max(0, at - 250) : at + 1500]
        detail = {
            "kind": kind,
            "reservation": reserve,
            "depth": depth,
            "source": t["id"],
            "parent_name": t["member"]["name"],
            "trigger": trigger[:12000],
            "return_to": t["session"],
            "deadline_at": time.time() + 900,
        }
        child = await append_turn(conn, post, m, detail)
        children.append(mid)
        peers.append({"operation": child, "name": m["name"], "kind": kind})
        ledger["used"] += 1
        ledger["reserved"] = ledger.get("reserved", 0) + reserve
    await conn.execute(update(roots).filter_by(id=t["post"]).values(data=ledger))
    if manual and not peers:
        raise HTTPException(409, "cannot_continue")
    if peers or blocked or manual:
        detail = {
            **result["detail"],
            "peer": result["detail"].get("peer", []) + peers,
            "children": children,
            "blocked": blocked,
            "peer_request": request,
        }
        await conn.execute(update(turns).filter_by(id=t["id"]).values(detail=detail))
        await emit(conn, row["id"], "relay.changed", t["post"], t["id"])
    return result


async def settle_summary(conn, row, plan):
    data = plan["data"]
    pid = plan["post"]
    target = member(row, data["member_id"])
    root = await one(conn, roots, id=pid)
    if (
        row["config"]["archived"]
        or not target
        or (root and (root["data"]["closed"] or data["member_id"] in root["data"]["stopped"]))
    ):
        state = "stopped"
    else:
        evidence = {}
        missing = {}
        results = (
            await conn.execute(
                select(turns).filter_by(post=pid).order_by(turns.c.updated, turns.c.id)
            )
        ).mappings()
        for r in results:
            if r["detail"].get("kind") not in {"summary", "receipt"} and (
                not data["until"] or r["updated"] <= data["until"]
            ):
                evidence.setdefault(r["session"], []).append(r)
        accepted = []
        responded = 0
        for mid in data["required"]:
            if not member(row, mid):
                missing[mid] = "unavailable"
            elif mid not in evidence:
                missing[mid] = "absent"
            else:
                for r in evidence[mid]:
                    decision = r["detail"].get("decision")
                    if r["detail"].get("proposal"):
                        missing[mid] = "proposal"
                        continue
                    if r["state"] != "completed" or not (r["text"] or "").strip():
                        missing[mid] = r["state"] if r["state"] != "completed" else "empty"
                        continue
                    responded += 1
                    if decision in {"decline", "insufficient"}:
                        missing[mid] = decision
                        continue
                    accepted.append(
                        {
                            "id": r["id"],
                            "version": r["version"],
                            "name": r["member"]["name"],
                            "text": r["text"],
                            "length": len(r["text"]),
                            "digest": digest(r["text"]),
                        }
                    )
        if (
            missing
            and data["until"] > time.time()
            and any(
                reason not in {"decline", "insufficient", "unavailable"}
                for reason in missing.values()
            )
        ):
            return
        data.update(missing=missing, responded=responded, accepted=len(accepted))
        data["selected"] = [
            {k: r[k] for k in ("id", "version", "length", "digest")} for r in accepted
        ]
        if missing and not data["allow_missing"]:
            state = "incomplete"
        else:
            # The caller holds the room lock. Different request IDs for the same
            # reviewer and frozen evidence share one live or completed publication.
            snapshot = digest([row["revision"], target["id"], data["selected"], missing])
            data["snapshot"] = snapshot
            previous = await conn.execute(
                select(summaries.c.data).filter_by(post=pid, owner=plan["owner"], state="submitted")
            )
            for old in previous.scalars():
                if old.get("snapshot") != snapshot:
                    continue
                op = await one(conn, turns, id=old["operation"], post=pid)
                if op and op["state"] not in {"failed", "canceled", "revoked", "stopped"}:
                    data["operation"] = old["operation"]
                    await conn.execute(
                        update(summaries)
                        .filter_by(id=plan["id"])
                        .values(state="submitted", data=data)
                    )
                    await emit(conn, row["id"], "summary.changed", pid)
                    return
            post = await one(conn, posts, id=pid)
            data["operation"] = await append_turn(
                conn,
                post,
                target,
                {
                    "kind": "summary",
                    "summary": plan["id"],
                    "missing": missing,
                    "selected": data["selected"],
                    "evidence": accepted,
                },
            )
            state = "submitted"
    await conn.execute(update(summaries).filter_by(id=plan["id"]).values(state=state, data=data))
    await emit(conn, row["id"], "summary.changed", pid)


async def check_summaries(core):
    cfg = core.cfg
    async with core.store.engine.connect() as conn:
        stmt = select(summaries).filter_by(state="pending").order_by(summaries.c.created)
        if cfg.group_owners:
            stmt = stmt.where(summaries.c.owner.in_(cfg.group_owners))
        plans = (await conn.execute(stmt)).mappings().all()
    for plan in plans:
        async with core.store.engine.begin() as conn:
            row = await room(conn, plan["owner"], plan["room"], lock=True)
            latest = await one(conn, summaries, id=plan["id"])
            if latest["state"] == "pending":
                await settle_summary(conn, row, latest)


def collaboration_routes(router, core, worker, viewer):
    engine = core.store.engine

    @router.post("/groups/{gid}/rooms")
    async def create_topic(request: Request, gid: str, body: Topic):
        owner = viewer(request, True)
        async with engine.begin() as conn:
            cid, previous = await command(conn, owner, "topic.create", body, gid)
            if previous:
                return previous
            parent = await room(conn, owner, gid, lock=True)
            if (
                parent["revision"] != body.revision
                or parent["config"].get("parent")
                or parent["config"]["archived"]
            ):
                raise HTTPException(409, "group_changed")
            if contains_credential(body.name):
                raise HTTPException(422, "private_credential")
            rid = uid()
            cfg = topic_config(parent, {}, body.name.strip(), False)
            await conn.execute(
                insert(rooms).values(
                    id=rid,
                    owner=owner,
                    config=cfg,
                    revision=1,
                    seq=0,
                    water=0,
                    seen=0,
                    updated=time.time(),
                )
            )
            await emit(conn, rid, "membership.changed")
            await emit(conn, gid, "topic.created", topic=rid)
            return await remember(conn, cid, public(await room(conn, owner, rid)))

    @router.patch("/rooms/{rid}")
    async def edit_topic(request: Request, rid: str, body: Topic):
        from .service import cancel

        owner = viewer(request, True)
        async with engine.begin() as conn:
            cid, previous = await command(conn, owner, "topic.edit", body, rid)
            if previous:
                return previous
            row = await room(conn, owner, rid, lock=True)
            cfg = row["config"]
            if not cfg.get("parent") or row["revision"] != body.revision:
                raise HTTPException(409, "group_changed")
            parent = await room(conn, owner, cfg["parent"])
            if parent["config"]["archived"] or contains_credential(body.name):
                raise HTTPException(409, "group_changed")
            cfg.update(name=body.name.strip(), closed=body.closed, archived=body.closed)
            if body.closed:
                await cancel(conn, rid, [m["id"] for m in cfg["members"]], "revoked")
                await fence(conn, rid, [], True)
            await conn.execute(
                update(rooms).filter_by(id=rid).values(config=cfg, revision=body.revision + 1)
            )
            await emit(conn, rid, "membership.changed")
            return await remember(conn, cid, public(await room(conn, owner, rid)))

    @router.get("/posts/{pid}/evidence/{op}")
    async def evidence_segment(request: Request, pid: str, op: str, version: int, offset: int = 0):
        owner = viewer(request)
        async with engine.connect() as conn:
            entry = await one(conn, turns, owner=owner, post=pid, id=op, state="completed")
            if not entry:
                raise HTTPException(404)
            group = await room(conn, owner, entry["room"])
            text = entry["text"]
            if not member(group, entry["session"]) or version != entry["version"]:
                raise HTTPException(409, "source_changed")
            if not 0 <= offset <= len(text):
                raise HTTPException(422)
            return {
                "id": op,
                "version": version,
                "length": len(text),
                "digest": digest(text),
                "offset": offset,
                "text": text[offset : offset + 4000],
            }

    @router.post("/posts/{pid}/summary")
    async def summary(request: Request, pid: str, body: Summary):
        owner = viewer(request, True)
        async with engine.begin() as conn:
            cid, old = await command(conn, owner, "summary", body, pid)
            if old:
                return old
            post = await one(conn, posts, id=pid, owner=owner)
            if not post:
                raise HTTPException(404, "post_not_found")
            row = await room(conn, owner, post["room"], lock=True)
            ids = {m["id"] for m in row["config"]["members"]}
            if (
                row["revision"] != body.revision
                or row["config"]["archived"]
                or not member(row, body.member_id)
                or not set(body.required) <= ids
            ):
                raise HTTPException(409, "group_changed")
            sid = uid()
            now = time.time()
            data = {
                "member_id": body.member_id,
                "required": list(dict.fromkeys(body.required)),
                "until": now + body.wait_seconds if body.wait_seconds else 0,
                "allow_missing": body.allow_missing,
            }
            await conn.execute(
                insert(summaries).values(
                    id=sid,
                    owner=owner,
                    room=row["id"],
                    post=pid,
                    state="pending",
                    created=now,
                    data=data,
                )
            )
            await settle_summary(conn, row, await one(conn, summaries, id=sid))
            plan = await one(conn, summaries, id=sid)
            worker.wake.set()
            return await remember(conn, cid, {"id": sid, "state": plan["state"]})

    @router.post("/posts/{pid}/continue")
    async def extend(request: Request, pid: str, body: Continue):
        owner = viewer(request, True)
        async with engine.begin() as conn:
            cid, old = await command(conn, owner, "relay.extend", body, pid)
            if old:
                return old
            t = await one(
                conn, turns, id=body.operation_id, owner=owner, post=pid, state="completed"
            )
            if not t:
                raise HTTPException(404, "turn_not_found")
            row = await room(conn, owner, t["room"], lock=True)
            if row["revision"] != body.revision or row["config"]["archived"]:
                raise HTTPException(409, "group_changed")
            t = await one(conn, turns, id=t["id"])
            await finish_public(
                conn, core, row, t, t["text"], {}, t["detail"].get("peer_request"), body.extra
            )
            worker.wake.set()
            return await remember(conn, cid, {"added": body.extra})
