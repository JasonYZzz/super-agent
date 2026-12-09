"""Owner-scoped identity artwork shared by agent configuration and team views."""

import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select, update

from .records import agent_avatars, insert_once
from .team_runs import identifier
from .ticket_review import PROFILE, ROLES

CATALOG = json.loads(Path(__file__).with_name("bot_avatars.json").read_text())
IDS = {item["id"] for item in CATALOG}


class AvatarChoice(BaseModel):
    avatar_id: str


def avatar_routes(storage, engine):
    router = APIRouter()

    @router.get("/bot-avatars")
    async def avatars(request: Request):
        owner = request.state.principal.owner
        choices = {identifier(PROFILE, owner, role): avatar for role, (_, avatar) in ROLES.items()}
        async with engine.connect() as conn:
            choices.update(
                (
                    await conn.execute(
                        select(agent_avatars.c.agent_id, agent_avatars.c.avatar_id).where(
                            agent_avatars.c.owner == owner
                        )
                    )
                ).all()
            )
        return {"catalog": CATALOG, "choices": choices}

    @router.post("/bot-avatars/{agent_id}")
    async def choose(request: Request, agent_id: str, body: AvatarChoice):
        owner = request.state.principal.owner
        if not await storage.get_agent(owner, agent_id):
            raise HTTPException(404, "助理不存在")
        if body.avatar_id not in IDS:
            raise HTTPException(422, "头像编号不在内置图库中")
        values = {"owner": owner, "agent_id": agent_id, "avatar_id": body.avatar_id}
        async with engine.begin() as conn:
            await conn.execute(insert_once(agent_avatars, values, conn.dialect.name))
            await conn.execute(
                update(agent_avatars)
                .filter_by(owner=owner, agent_id=agent_id)
                .values(avatar_id=body.avatar_id)
            )
        return body

    return router
