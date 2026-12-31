"""Owned bot preferences, private home sessions and portable role definitions."""

import re
import time
from datetime import UTC, datetime
from typing import Literal

from agentscope.app.storage import (
    AgentData,
    AgentRecord,
    ChatModelConfig,
    SessionConfig,
    SessionRecord,
)
from agentscope.app.storage._sql._mappers import _from_record
from agentscope.app.storage._sql._tables import AgentRow, SessionRow
from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..delegations.runtimes import Probe, preflight
from ..records import insert_once, memory_notes
from ..run_credentials import contains_credential
from .routing import Command
from .store import command, digest, one, profiles, remember, uid


class Profile(Command):
    version: int = Field(ge=0)
    model: ChatModelConfig | None = None
    permission: Literal["default", "explore", "accept_edits"] = "default"
    notify: bool = True
    paused: bool = False
    review_days: int = Field(default=0, ge=0, le=365)


class Pause(Command):
    paused: bool


class Home(Command):
    model: ChatModelConfig | None = None
    fallback: ChatModelConfig | None = None
    fresh: bool = False


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: Literal["super-agent.role.v1"]
    name: str = Field(min_length=1, max_length=80)
    system_prompt: str = Field(max_length=16000)
    responsibility: str = Field(default="", max_length=1000)


def private_role(doc):
    # Portable definitions must not carry a local identity, home directory or credential.
    text = f"{doc.name}\n{doc.responsibility}\n{doc.system_prompt}"
    return contains_credential(text) or bool(
        re.search(
            r"(?i)(?:/(?:Users|home|root)/|[a-z]:[\\/]Users[\\/]|~[/\\]|"
            r"\$(?:HOME|\{HOME\})|%USERPROFILE%|"
            r"[\w.+-]+@[\w.-]+\.[a-z]{2,}|"
            r"(?:user_?id|credential_?id|login|password|token|api[_-]?key|secret)[\"']?\s*[:=：]\s*\S|"
            r"\bBearer\s+\S+|-----BEGIN [A-Z ]*PRIVATE KEY-----)",
            text,
        )
    )


class ImportRole(Command):
    manifest: Manifest
    confirm: bool = False


async def owned(core, owner, aid):
    a = await core.storage.get_agent(owner, aid)
    if not a or a.user_id != owner or a.source != "user":
        raise HTTPException(404, "member_unavailable")
    return a


async def paused_ids(core, owner):
    async with core.store.engine.connect() as conn:
        return set(
            await conn.scalars(
                select(profiles.c.agent).where(
                    profiles.c.owner == owner, profiles.c.data["paused"].as_boolean().is_(True)
                )
            )
        )


async def check_active(core, owner, aid):
    disabled = await paused_ids(core, owner)
    if "*" in disabled or aid in disabled:
        raise HTTPException(409, "member_paused")


async def lock_profile(conn, owner, aid):
    key = digest([owner, aid])
    await conn.execute(
        insert_once(
            profiles,
            {"id": key, "owner": owner, "agent": aid, "version": 0, "data": {}},
            conn.dialect.name,
        )
    )
    return (
        (
            await conn.execute(
                update(profiles)
                .filter_by(id=key)
                .values(version=profiles.c.version)
                .returning(*profiles.c)
            )
        )
        .mappings()
        .one()
    )


async def check_model(core, owner, model):
    if model:
        try:
            await core.native.resource_access_service.resolve_credential(owner, model.credential_id)
        except (ValueError, KeyError, HTTPException) as exc:
            raise HTTPException(409, "model_unavailable") from exc


async def proposals(conn, owner, agent, revisions=None):
    rows = (await conn.execute(select(memory_notes).filter_by(owner=owner, agent=agent))).mappings()
    result = []
    for note in rows:
        if revisions is not None and note["revision"] not in revisions:
            continue
        cleaned = "\n\n".join(dict.fromkeys(note["body"].split("\n\n")))
        if cleaned and cleaned != note["body"]:
            result.append({**dict(note), "suggestion": cleaned})
    return result


async def review_due(core, now):
    """One bounded catch-up. Store revision identifiers only, never copy a private note."""
    if core.cfg.group_mode != "on" or not core.cfg.scheduler:
        return
    async with core.store.engine.connect() as conn:
        global_pause = select(profiles.c.owner).where(
            profiles.c.agent == "*", profiles.c.data["paused"].as_boolean().is_(True)
        )
        due = profiles.c.data["next_review"].as_float()
        stmt = select(profiles.c.owner, profiles.c.agent).where(
            profiles.c.data["review_days"].as_integer() > 0,
            profiles.c.data["paused"].as_boolean().is_not(True),
            profiles.c.owner.not_in(global_pause),
            due <= now,
        )
        if core.cfg.group_owners:
            stmt = stmt.where(profiles.c.owner.in_(core.cfg.group_owners))
        rows = (await conn.execute(stmt.order_by(due).limit(25))).all()
    for owner, aid in rows:
        async with core.store.engine.begin() as conn:
            profile = await lock_profile(conn, owner, aid)
            data = profile["data"]
            if not data.get("review_days") or data.get("paused") or data["next_review"] > now:
                continue
            notes = await proposals(conn, owner, aid)
            await conn.execute(
                update(profiles)
                .filter_by(id=profile["id"])
                .values(
                    data={
                        **data,
                        "next_review": now + 86400 * data["review_days"],
                        "review_revisions": [n["revision"] for n in notes],
                    }
                )
            )


def bot_routes(router, core, worker, viewer):
    engine = core.store.engine

    @router.post("/bot-runtimes/preflight")
    async def probe_runtimes(request: Request, body: list[Probe]):
        viewer(request, True)
        if not (
            request.state.principal.admin and core.cfg.environment == "local"
            and core.cfg.multi_bot_mode == "on" and core.cfg.multi_bot_runtime_probe
        ):
            raise HTTPException(403, "runtime_probe_disabled")
        if not 1 <= len(body) <= 20:
            raise HTTPException(422, "invalid_roster")
        async with core.bus.acquire_lock("bot-runtime-probes", ttl_secs=30):
            return await preflight(body)

    @router.get("/bots/{aid}")
    async def get_bot(request: Request, aid: str):
        owner = viewer(request)
        bot = await owned(core, owner, aid)
        async with engine.connect() as conn:
            profile = await one(conn, profiles, owner=owner, agent=aid)
        prefs = profile["data"] if profile else {}
        sessions = await core.storage.list_sessions(owner, aid)
        recent = [
            {"id": s.id, "name": s.config.name, "team": s.team_id}
            for s in sessions
            if not str(s.config.workspace_id).startswith("job-")
        ][:25]
        return {
            "id": aid,
            "name": bot.data.name,
            "system_prompt": bot.data.system_prompt,
            "role": bot.data.chat_config.invite_config.invite_description,
            "version": profile["version"] if profile else 0,
            "preferences": {k: v for k, v in prefs.items() if k not in {"review_revisions", "authorization_version"}},
            "workspace": core.cfg.workspace,
            "global_pause": "*" in await paused_ids(core, owner),
            "recent": recent,
            "modes": [
                m
                for m in core.cfg.session_permission_modes
                if m in ("default", "explore", "accept_edits")
            ],
        }

    @router.patch("/bots/{aid}")
    async def save(request: Request, aid: str, body: Profile):
        owner = viewer(request, True)
        await owned(core, owner, aid)
        if body.permission not in core.cfg.session_permission_modes:
            raise HTTPException(403, "permission_disabled")
        await check_model(core, owner, body.model)
        async with engine.begin() as conn:
            cid, old = await command(conn, owner, "bot.save", body, aid)
            if old:
                return old
            row = await lock_profile(conn, owner, aid)
            if row["version"] != body.version:
                raise HTTPException(409, "group_changed")
            data = {
                **row["data"],
                **body.model_dump(mode="json", exclude={"request_id", "version"}),
            }
            # Editing a default model or reminder must not revoke work already admitted.
            if body.paused != row["data"].get("paused", False) or body.permission != row[
                "data"
            ].get("permission", "default"):
                data["authorization_version"] = body.version + 1
            else:
                data["authorization_version"] = row["data"].get("authorization_version", row["version"])
            if data["review_days"] != row["data"].get("review_days"):
                data["next_review"] = time.time()
                data.pop("review_revisions", None)
            await conn.execute(
                update(profiles).filter_by(id=row["id"]).values(version=body.version + 1, data=data)
            )
            worker.wake.set()
            return await remember(conn, cid, {"version": body.version + 1})

    @router.post("/bot-pause")
    async def pause(request: Request, body: Pause):
        owner = viewer(request, True)
        async with engine.begin() as conn:
            cid, old = await command(conn, owner, "bot.pause", body)
            if old:
                return old
            row = await lock_profile(conn, owner, "*")
            await conn.execute(
                update(profiles)
                .filter_by(id=row["id"])
                .values(version=row["version"] + 1, data={"paused": body.paused})
            )
            worker.wake.set()
            return await remember(conn, cid, {"paused": body.paused})

    @router.post("/bots/{aid}/home")
    async def home(request: Request, aid: str, body: Home):
        owner = viewer(request, True)
        agent = await owned(core, owner, aid)
        async with engine.connect() as conn:
            profile = await one(conn, profiles, owner=owner, agent=aid)
        prefs = profile["data"] if profile else {}
        model = body.model or (
            ChatModelConfig.model_validate(prefs["model"]) if prefs.get("model") else body.fallback
        )
        await check_model(core, owner, model)
        sid = uid()
        wid = await core.workspaces.assign_workspace_id(user_id=owner, agent_id=aid, session_id=sid)
        async with AsyncSession(engine) as db, db.begin():
            conn = await db.connection()
            cid, old = await command(conn, owner, "bot.home", body, aid)
            if old:
                return old
            row = await lock_profile(conn, owner, aid)
            data = row["data"]
            if not body.fresh and data.get("home"):
                found = await db.scalar(
                    select(SessionRow.id).filter_by(
                        id=data["home"], agent_id=aid, user_id=owner, team_id=None
                    )
                )
                if found:
                    return await remember(conn, cid, {"session_id": found})
            if row["version"] != (profile["version"] if profile else 0):
                raise HTTPException(409, "group_changed")
            now = datetime.now(UTC).replace(tzinfo=None)
            session = SessionRecord(
                id=sid,
                user_id=owner,
                agent_id=aid,
                created_at=now,
                updated_at=now,
                config=SessionConfig(
                    workspace_id=wid,
                    name=agent.data.name + (" · Task" if body.fresh else " · Home"),
                    chat_model_config=model,
                ),
            )
            mode = data.get("permission", "default")
            if mode not in core.cfg.session_permission_modes:
                raise HTTPException(403, "permission_disabled")
            if mode != "default":
                from agentscope.permission import PermissionMode

                session.state.permission_context.mode = PermissionMode(mode)
            db.add(_from_record(SessionRow, session))
            if not body.fresh:
                await conn.execute(
                    update(profiles).filter_by(id=row["id"]).values(data={**data, "home": sid})
                )
            return await remember(conn, cid, {"session_id": sid})

    @router.get("/bots/{aid}/manifest")
    async def export(request: Request, aid: str):
        a = await owned(core, viewer(request), aid)
        doc = Manifest(
            format="super-agent.role.v1",
            name=a.data.name,
            system_prompt=a.data.system_prompt,
            responsibility=a.data.chat_config.invite_config.invite_description or "",
        )
        if private_role(doc):
            raise HTTPException(422, "private_credential")
        return doc

    @router.post("/bot-import")
    async def load(request: Request, body: ImportRole):
        owner = viewer(request, True)
        role = body.manifest
        if not role.name.strip() or private_role(role):
            raise HTTPException(422, "private_credential")
        async with AsyncSession(engine) as db, db.begin():
            conn = await db.connection()
            if body.confirm:
                cid, old = await command(conn, owner, "bot.import", body)
                if old:
                    return old
                await lock_profile(conn, owner, "*")
            names = await conn.scalars(
                select(AgentRow.payload["data"]["name"].as_string()).filter_by(user_id=owner)
            )
            duplicate = role.name.strip().casefold() in {str(n).casefold() for n in names}
            if not body.confirm:
                return {"preview": role, "duplicate": duplicate}
            if duplicate:
                raise HTTPException(409, "duplicate_bot")
            aid = uid()
            data = AgentData(
                id=aid,
                name=role.name.strip(),
                system_prompt=role.system_prompt,
                chat_config={
                    "invite_config": {"invitable": False, "invite_description": role.responsibility}
                },
            )
            db.add(_from_record(AgentRow, AgentRecord(id=aid, user_id=owner, data=data)))
            return await remember(conn, cid, {"id": aid})

    @router.get("/bots/{aid}/review")
    async def review(request: Request, aid: str):
        owner = viewer(request)
        await owned(core, owner, aid)
        if "*" in await paused_ids(core, owner):
            return []
        async with engine.connect() as conn:
            profile = await one(conn, profiles, owner=owner, agent=aid)
            prefs = profile["data"] if profile else {}
            if not prefs.get("review_days") or prefs.get("paused"):
                return []
            revisions = (
                prefs.get("review_revisions", [])
                if prefs.get("next_review", 0) > time.time()
                else None
            )
            return await proposals(conn, owner, aid, revisions)

    @router.post("/bots/{aid}/review/later")
    async def later(request: Request, aid: str):
        owner = viewer(request, True)
        await owned(core, owner, aid)
        async with engine.begin() as conn:
            p = await lock_profile(conn, owner, aid)
            data = p["data"]
            await conn.execute(
                update(profiles)
                .filter_by(id=p["id"])
                .values(
                    data={
                        **data,
                        "review_revisions": [],
                        "next_review": time.time() + 86400 * data.get("review_days", 0),
                    }
                )
            )
            return {"ok": True}
