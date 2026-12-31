"""Conversation lookup and explicit assembly of native AgentScope teams."""

import json
from datetime import UTC, datetime
from typing import Annotated
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from agentscope.app.access import ResourceKind
from agentscope.app.storage import (
    AgentRecord,
    ChatModelConfig,
    SessionConfig,
    SessionRecord,
    TeamData,
    TeamMember,
    TeamOrigin,
    TeamRecord,
)
from agentscope.app.storage._sql._mappers import _from_record, _to_record
from agentscope.app.storage._sql._tables import AgentRow, SessionRow, TeamRow
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import String, bindparam, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .groups.store import command, profiles, remember

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class AssembleTeam(BaseModel):
    request_id: UUID
    name: Name
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ""
    leader: str
    members: list[str] = Field(min_length=1, max_length=20)
    model: ChatModelConfig
    member_models: dict[str, ChatModelConfig] = Field(default_factory=dict, max_length=20)


def search_statement(postgres, searching):
    # Only human-visible text contributes to a match. JSON is projected before matching,
    # including on SQLite where the stored representation can contain escaped Unicode.
    title = "s.payload->'config'->>'name'"
    if not searching:
        matches = "NULL AS excerpt"
        predicate = ""
    else:

        def array_items(column, path):
            if postgres:
                return f"json_array_elements(coalesce({column}->'{path}', '[]'::json))"
            return f"json_each({column}, '$.{path}')"

        blocks = array_items("m.payload", "content")
        dialogue = array_items("r.data", "dialogue")
        matches = f"""
            coalesce(
              (select b.value->>'text' from messages m cross join {blocks} b
               where m.session_id=s.id and m.payload->>'role' in ('user','assistant')
                 and b.value->>'type'='text' and lower(b.value->>'text') like :pattern escape '!'
               order by m.created_at desc limit 1),
              (select d.value->>'text' from harness_run r cross join {dialogue} d
               where r.owner=:owner and r.session_id=s.id
                 and d.value->>'role' in ('user','assistant')
                 and lower(d.value->>'text') like :pattern escape '!'
               order by r.updated desc limit 1),
              (select case when lower(r.goal) like :pattern escape '!' then r.goal
                           else r.data->'result'->>'conclusion' end from harness_run r
               where r.owner=:owner and r.session_id=s.id and
                 (lower(r.goal) like :pattern escape '!' or
                  (r.state='succeeded' and lower(r.data->'result'->>'conclusion') like :pattern escape '!'))
               order by r.updated desc limit 1)
            ) as excerpt"""
        predicate = "where lower(title) like :pattern escape '!' or excerpt is not null"
    return text(f"""
        select * from (
            select s.id, s.agent_id, s.updated_at, {title} as title, {matches}
            from sessions s where s.user_id=:owner and s.agent_id in :agents
        ) hits {predicate} order by updated_at desc, id desc limit 31 offset :offset
    """).bindparams(bindparam("agents", expanding=True, type_=String()))


def assistant_workspace_routes(core):
    router = APIRouter(prefix="/workbench", tags=["assistants"])
    engine = core.store.engine

    async def defaults(owner):
        if core.cfg.multi_bot_mode != "on":
            return {}
        async with engine.connect() as conn:
            return {
                aid: d["model"]
                for aid, d in await conn.execute(
                    select(profiles.c.agent, profiles.c.data).filter_by(owner=owner)
                )
                if d.get("model") and not d.get("paused")
            }

    @router.get("/role-defaults")
    async def role_defaults(request: Request):
        return {
            aid: {
                "model": m["model"],
                "type": m["type"],
                "effort": m.get("parameters", {}).get("effort"),
            }
            for aid, m in (await defaults(request.state.principal.owner)).items()
        }

    @router.get("/conversations")
    async def conversations(
        request: Request, q: str = Query("", max_length=200), offset: int = Query(0, ge=0)
    ):
        owner = request.state.principal.owner
        agents = await core.native.resource_access_service.list_resource(owner, ResourceKind.AGENT)
        names = {agent.id: agent.data.name for agent in agents}
        term = q.strip().lower()
        escaped = term.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        async with engine.connect() as conn:
            rows = (
                (
                    await conn.execute(
                        search_statement(conn.dialect.name == "postgresql", bool(term)),
                        {
                            "owner": owner,
                            "pattern": f"%{escaped}%",
                            "offset": offset,
                            "agents": list(names),
                        },
                    )
                )
                .mappings()
                .all()
            )
        items = []
        for row in rows[:30]:
            excerpt = row["excerpt"] or ""
            start = max(0, excerpt.lower().find(term) - 30)
            items.append(
                {
                    **row,
                    "agent_name": names[row["agent_id"]],
                    "excerpt": ("…" if start else "") + excerpt[start : start + 150],
                }
            )
        return {"items": items, "more": len(rows) > 30}

    @router.get("/teams")
    async def teams(request: Request):
        owner = request.state.principal.owner
        async with AsyncSession(engine) as db:
            rows = await db.execute(
                select(TeamRow, SessionRow.agent_id)
                .join(SessionRow, SessionRow.id == TeamRow.session_id)
                .where(TeamRow.user_id == owner, SessionRow.user_id == owner)
                .order_by(TeamRow.created_at.desc(), TeamRow.id.desc())
            )
            return [
                _to_record(row, TeamRecord).model_copy(update={"leader_agent_id": leader})
                for row, leader in rows
            ]

    @router.post("/teams", status_code=201)
    async def assemble(request: Request, body: AssembleTeam):
        owner = request.state.principal.owner
        ids = [body.leader, *body.members]
        if len(set(ids)) != len(ids):
            raise HTTPException(422, "负责人和成员必须是不同的助理")
        if body.member_models:
            if core.cfg.multi_bot_mode != "on":
                raise HTTPException(403, "成员配置覆盖功能未开放")
            if not set(body.member_models) <= set(body.members):
                raise HTTPException(422, "模型覆盖必须属于受邀成员")
        identity = body.model_dump(mode="json")
        if not body.member_models:
            identity.pop("member_models")
        key = json.dumps([owner, identity], sort_keys=True)
        team_id = uuid5(NAMESPACE_URL, key).hex
        async with core.bus.acquire_lock(f"assemble:{owner}:{body.request_id}"):
            existing = await core.storage.get_team(owner, team_id)
            if existing:
                async with engine.begin() as conn:
                    cid, _ = await command(conn, owner, "team.create", body)
                    await remember(conn, cid, {"id": team_id})
                return existing
            from .delegations.roles import effective

            prefs = await defaults(owner)
            selected = {
                aid: ChatModelConfig.model_validate(
                    effective(body.member_models.get(aid), None, prefs.get(aid), body.model)[0]
                )
                for aid in body.members
            }
            for model in [body.model, *selected.values()]:
                await core.native.resource_access_service.resolve_credential(
                    owner, model.credential_id
                )
            async with AsyncSession(engine) as db, db.begin():
                conn = await db.connection()
                cid, replay = await command(conn, owner, "team.create", body)
                if replay:
                    raise HTTPException(409, "Team no longer available")
                await remember(conn, cid, {"id": team_id})
                rows = await db.scalars(
                    select(AgentRow)
                    .where(
                        AgentRow.user_id == owner, AgentRow.source == "user", AgentRow.id.in_(ids)
                    )
                    .order_by(AgentRow.id)
                    .with_for_update()
                )
                agents = {row.id: _to_record(row, AgentRecord) for row in rows}
                if len(agents) != len(ids):
                    raise HTTPException(404, "助理不存在或不可用于此团队")
                if any(
                    not agents[i].data.chat_config.invite_config.invitable for i in body.members
                ):
                    raise HTTPException(422, "成员需要在助理设置中开启允许邀请")
                now = datetime.now(UTC).replace(tzinfo=None)
                members = []
                session_ids = {}
                for aid in ids:
                    sid = uuid4().hex
                    session_ids[aid] = sid
                    workspace = await core.workspaces.assign_workspace_id(
                        user_id=owner, agent_id=aid, session_id=sid
                    )
                    session = SessionRecord(
                        id=sid,
                        created_at=now,
                        updated_at=now,
                        user_id=owner,
                        agent_id=aid,
                        team_id=team_id,
                        config=SessionConfig(
                            name=body.name,
                            workspace_id=workspace,
                            chat_model_config=selected.get(aid, body.model),
                        ),
                        **({"origin": TeamOrigin()} if aid != body.leader else {}),
                    )
                    db.add(_from_record(SessionRow, session))
                    if aid != body.leader:
                        members.append(
                            TeamMember(owner_id=owner, agent_id=aid, session_id=sid, role="invited")
                        )
                team = TeamRecord(
                    id=team_id,
                    created_at=now,
                    updated_at=now,
                    user_id=owner,
                    leader_agent_id=body.leader,
                    session_id=session_ids[body.leader],
                    data=TeamData(name=body.name, description=body.description, members=members),
                )
                db.add(_from_record(TeamRow, team))
            return team

    return router
