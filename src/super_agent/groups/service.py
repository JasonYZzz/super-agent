"""Owner-only group administration and admission. No model work inside a transaction."""

import hashlib
import time
from fnmatch import fnmatchcase

from agentscope.app._service._model import get_model
from agentscope.app.storage import ChatModelConfig
from agentscope.app.storage._sql._tables import AgentRow
from fastapi import HTTPException
from sqlalchemy import func, insert, select, update

from ..run_credentials import contains_credential
from .collaboration import fence, new_root, sync_topics
from .routing import resolve, valid_name
from .store import (
    ACTIVE,
    assets,
    command,
    commands,
    digest,
    emit,
    one,
    posts,
    profiles,
    public,
    remember,
    room,
    rooms,
    transition,
    turns,
    uid,
)


async def prepare(core, owner, member, *, check_name=True):
    agent = await core.storage.get_agent(owner, member["agent_id"])
    if (
        not agent
        or agent.user_id != owner
        or agent.source != "user"
        or not agent.data.chat_config.invite_config.invitable
    ):
        raise HTTPException(409, "member_unavailable")
    name = agent.data.name
    if check_name and name != member["name"]:
        raise HTTPException(409, "member_renamed")
    try:
        model = await get_model(
            owner,
            ChatModelConfig.model_validate(member["model"]),
            core.native.resource_access_service,
        )
    except (ValueError, TypeError, HTTPException, KeyError) as exc:
        raise HTTPException(409, "model_unavailable") from exc
    return agent, model


async def cancel(conn, rid, sessions, state):
    if sessions:
        await fence(conn, rid, sessions)
    live = (
        (
            await conn.execute(
                select(turns).where(
                    turns.c.room == rid, turns.c.session.in_(sessions), turns.c.state.in_(ACTIVE)
                )
            )
        )
        .mappings()
        .all()
    )
    for t in live:
        if t["state"] != "reconciling":
            await transition(conn, t, state, text="", extra={"reason": state})


async def configure(core, owner, body, rid=None):
    creating = rid is None
    engine = core.store.engine
    async with engine.connect() as conn:
        if await one(conn, commands, id=digest([owner, "group.edit", body.request_id])):
            _, replay = await command(conn, owner, "group.edit", body, rid or "")
            return replay
        if not creating:
            previous = await room(conn, owner, rid)
            if previous["config"].get("parent") or previous["revision"] != body.revision:
                raise HTTPException(409, "group_changed")
    if creating and body.origin:
        source = await core.storage.get_session(owner, body.origin.agent_id, body.origin.session_id)
        if (
            not source
            or source.agent_id != body.origin.agent_id
            or source.user_id != owner
            or source.team_id
        ):
            raise HTTPException(404, "session_not_found")
    if not body.name.strip() or (
        creating and (len(body.members) < (1 if body.origin else 2) or body.archived)
    ):
        raise HTTPException(422, "invalid_group")
    if not body.archived and contains_credential(body.name + "\n" + body.description):
        raise HTTPException(422, "private_credential")
    old = {} if creating else {m["agent_id"]: m for m in previous["config"]["members"]}
    members = []
    names = set()
    ids = set()
    for entry in body.members:
        aid = entry.agent_id
        m = entry.model_dump(mode="json")
        if body.archived:
            if aid not in old:
                raise HTTPException(422, "invalid_group")
            m = old[aid]
        else:
            inherit = m.pop("inherit", False)
            if inherit and core.cfg.multi_bot_mode == "on":
                from ..delegations.roles import effective

                async with core.store.engine.connect() as conn:
                    pref = await one(conn, profiles, owner=owner, agent=aid)
                m["model"], m["model_source"] = effective(
                    None, None, pref and pref["data"].get("model"), m["model"]
                )
            else:
                m["model_source"] = "member"
            agent, _ = await prepare(core, owner, m, check_name=False)
            m.update(name=agent.data.name, id=old[aid]["id"] if aid in old else uid())
        if aid in ids or not valid_name(m["name"]) or m["name"].casefold() in names:
            raise HTTPException(422, "ambiguous_mention")
        members.append(m)
        names.add(m["name"].casefold())
        ids.add(aid)
    config = body.model_dump(exclude={"request_id", "revision", "members"})
    config.update(name=body.name.strip(), members=members)
    if not creating:
        config["origin"] = previous["config"].get("origin")
    if body.mode == "bot":
        default = body.default or members[0]["agent_id"]
        if (
            not creating
            and previous["config"]["default"] not in ids
            and (body.default is None or default not in ids)
            and previous["config"]["mode"] == "bot"
        ):
            config.update(mode="mentions", default=None)
        elif default not in ids:
            raise HTTPException(422, "invalid_default")
        else:
            config["default"] = default
    else:
        config["default"] = None
    async with engine.begin() as conn:
        # The preliminary lookup uses no reservation. This insert decides the winner.
        cid, replay = await command(conn, owner, "group.edit", body, rid or "")
        if replay:
            return replay
        if creating:
            rid = uid()
            await conn.execute(
                insert(rooms).values(
                    id=rid,
                    owner=owner,
                    config=config,
                    revision=1,
                    seq=0,
                    water=0,
                    seen=0,
                    updated=time.time(),
                )
            )
        else:
            current = await room(conn, owner, rid, lock=True)
            if current["revision"] != body.revision:
                raise HTTPException(409, "group_changed")
            if body.archived:
                await fence(conn, rid, [], True)
                config = {**current["config"], "archived": True}
            staying = {m["id"] for m in members if not m["paused"] and not body.archived}
            await cancel(
                conn, rid, [m["id"] for m in old.values() if m["id"] not in staying], "revoked"
            )
            await conn.execute(
                update(rooms).filter_by(id=rid).values(config=config, revision=body.revision + 1)
            )
        if not creating:
            await sync_topics(conn, await room(conn, owner, rid))
        await emit(conn, rid, "membership.changed")
        return await remember(conn, cid, public(await room(conn, owner, rid)))


async def resolve_assets(conn, owner, rid, ids):
    if not ids:
        return []
    rows = (
        await conn.execute(
            select(assets.c.id, assets.c.info).where(
                assets.c.owner == owner,
                assets.c.room == rid,
                assets.c.id.in_(ids),
                assets.c.post.is_(None),
                assets.c.expires > time.time(),
            )
        )
    ).all()
    mapping = dict(rows)
    if len(mapping) != len(ids):
        raise HTTPException(409, "asset_unavailable")
    if sum(info["size"] for info in mapping.values()) > 12 * 1024 * 1024:
        raise HTTPException(422, "files_too_large")
    return [mapping[i] for i in ids]


async def enqueue(conn, post, member, attempt=1, detail=None):
    op = uid()
    await conn.execute(
        insert(turns).values(
            id=op,
            room=post["room"],
            owner=post["owner"],
            post=post["id"],
            seq=post["seq"],
            session=member["id"],
            member=member,
            attempt=attempt,
            state="queued",
            version=1,
            updated=time.time(),
            text="",
            detail=detail or {},
        )
    )
    await emit(conn, post["room"], "turn.queued", post["id"], op)
    return op


async def admit(core, owner, rid, body, *, preview):
    engine = core.store.engine
    async with engine.connect() as conn:
        row = await room(conn, owner, rid)
        if not preview:
            cached = await one(conn, commands, id=digest([owner, "send", body.request_id]))
            if cached:
                _, replay = await command(conn, owner, "send", body, rid)
                return replay
        targets, route = resolve(body, row)
        if not preview and body.assets:
            # A concurrent replay can already have bound the files to this very post.
            # Check the command again before treating that binding as a conflict.
            try:
                files = await resolve_assets(conn, owner, rid, body.assets)
            except HTTPException:
                if await one(conn, commands, id=digest([owner, "send", body.request_id])):
                    _, replay = await command(conn, owner, "send", body, rid)
                    return replay
                raise
        else:
            files = await resolve_assets(conn, owner, rid, body.assets)
    issues = []
    from .bots import paused_ids

    paused = await paused_ids(core, owner)
    for m in targets:
        if "*" in paused or m["agent_id"] in paused:
            issues.append({"name": m["name"], "code": "member_paused"})
            continue
        try:
            _, model = await prepare(core, owner, m)
        except HTTPException as exc:
            issues.append({"name": m["name"], "code": exc.detail})
            continue
        types = getattr(model.formatter, "input_types", None)
        if (
            any(
                f["type"].startswith("image/")
                and not any(fnmatchcase(f["type"], p) for p in (types or []))
                for f in files
            )
            and model.type != "harness_demo_model"
        ):
            issues.append({"name": m["name"], "code": "image_unsupported"})
    if issues:
        status = 422 if all(i["code"] == "image_unsupported" for i in issues) else 409
        raise HTTPException(status, {"members": issues})
    if preview:
        return route
    if body.route_digest != route["route_digest"]:
        raise HTTPException(409, "route_changed")
    async with engine.begin() as conn:
        cid, replay = await command(conn, owner, "send", body, rid)
        if replay:
            return replay
        row = await room(conn, owner, rid, lock=True)
        targets, route = resolve(body, row)
        files = await resolve_assets(conn, owner, rid, body.assets)
        pending = await conn.scalar(
            select(func.count())
            .select_from(turns)
            .where(turns.c.room == rid, turns.c.state.in_(ACTIVE))
        )
        if pending + len(targets) > 256:
            raise HTTPException(429, "room_busy")
        pid = uid()
        post = {
            "id": pid,
            "owner": owner,
            "room": rid,
            "seq": row["seq"] + 1,
            "water": row["water"],
            "created": time.time(),
            "text": body.text,
            "assets": files,
            "audience": route["targets"],
        }
        await conn.execute(update(rooms).filter_by(id=rid).values(seq=post["seq"]))
        await conn.execute(insert(posts).values(**post))
        await new_root(conn, core, row, post)
        if row["config"].get("parent") and not row["config"]["name"]:
            cfg = dict(row["config"], name=body.text.strip()[:42] or files[0]["name"][:42])
            await conn.execute(update(rooms).filter_by(id=rid).values(config=cfg))
        if files:
            await conn.execute(
                update(assets).where(assets.c.id.in_(body.assets)).values(post=pid, expires=None)
            )
        await emit(conn, rid, "post.created", pid)
        ops = [await enqueue(conn, post, m) for m in targets]
        return await remember(conn, cid, {"post_id": pid, "seq": post["seq"], "operations": ops})


async def control(core, owner, op, kind, body):
    async with core.store.engine.begin() as conn:
        cid, replay = await command(conn, owner, kind, body, op)
        if replay:
            return replay
        found = await one(conn, turns, id=op, owner=owner)
        if not found:
            raise HTTPException(404, "turn_not_found")
        row = await room(conn, owner, found["room"], lock=True)
        t = await one(conn, turns, id=op)
        if body.version != t["version"]:
            raise HTTPException(409, "turn_changed")
        if kind == "resolve":
            if (
                t["state"] != "reconciling"
                or not body.note.strip()
                or body.decision not in ("failed", "stopped")
            ):
                raise HTTPException(409, "invalid_resolution")
            await transition(conn, t, body.decision, text="", extra={"resolution": body.note})
        else:
            member = next((m for m in row["config"]["members"] if m["id"] == t["session"]), None)
            if not member or member["paused"] or row["config"]["archived"]:
                raise HTTPException(409, "member_unavailable")
            if kind == "retry":
                if t["detail"].get("authorization") or t["detail"].get("origin") == "schedule":
                    raise HTTPException(409, "source_retry_required")
                latest = await conn.scalar(
                    select(func.max(turns.c.attempt)).filter_by(
                        post=t["post"], session=t["session"]
                    )
                )
                if t["state"] != "failed" or t["attempt"] != latest:
                    raise HTTPException(409, "turn_changed")
                busy = await conn.scalar(
                    select(turns.c.id)
                    .where(turns.c.session == t["session"], turns.c.state.in_(ACTIVE))
                    .limit(1)
                )
                if busy:
                    raise HTTPException(409, "member_busy")
                post = await one(conn, posts, id=t["post"])
                from .store import roots

                root = await one(conn, roots, id=t["post"])
                if root and (root["data"]["closed"] or t["session"] in root["data"]["stopped"]):
                    raise HTTPException(409, "cannot_continue")
                detail = {
                    k: v
                    for k, v in t["detail"].items()
                    if k
                    in (
                        "kind",
                        "depth",
                        "source",
                        "parent_name",
                        "trigger",
                        "return_to",
                        "summary",
                        "selected",
                        "evidence",
                        "missing",
                    )
                }
                if detail.get("source"):
                    detail["deadline_at"] = time.time() + 900
                op = await enqueue(conn, post, member, latest + 1, {**detail, "retry_of": op})
            else:
                action = t["detail"].get("action")
                if (
                    t["state"] != "waiting"
                    or not action
                    or action["id"] != body.action_id
                    or (time.time() >= t["expires"])
                ):
                    raise HTTPException(409, "turn_changed")
                # Check the grant with the same connection as the approval write.
                data = await conn.scalar(
                    select(AgentRow.payload)
                    .filter_by(user_id=owner, id=member["agent_id"], source="user")
                    .with_for_update()
                )
                invite = (
                    (data or {}).get("data", {}).get("chat_config", {}).get("invite_config", {})
                )
                if not invite.get("invitable"):
                    raise HTTPException(409, "member_unavailable")
                if body.decision == "deny":
                    await transition(conn, t, "failed", text="", extra={"error": "declined"})
                elif (
                    action["kind"] == "ask_group_user"
                    and body.decision == "reply"
                    and body.note.strip()
                ):
                    await transition(conn, t, "queued", text="", extra={"answer": body.note})
                elif action["kind"] == "publish_group_note" and body.decision == "allow":
                    info = await attach(
                        conn,
                        owner,
                        t["room"],
                        "note.md",
                        "text/markdown",
                        action["text"].encode(),
                        t["post"],
                    )
                    await transition(
                        conn, t, "completed", text=action["text"], extra={"delivery": info}
                    )
                else:
                    raise HTTPException(422, "invalid_decision")
        return await remember(conn, cid, {"operation_id": op})


async def attach(conn, owner, rid, name, mime, raw, pid=None):
    aid = uid()
    info = {
        "id": aid,
        "name": name,
        "type": mime,
        "size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    await conn.execute(
        insert(assets).values(
            id=aid,
            owner=owner,
            room=rid,
            info=info,
            body=raw,
            post=pid,
            expires=None if pid else time.time() + 86400,
        )
    )
    return info
