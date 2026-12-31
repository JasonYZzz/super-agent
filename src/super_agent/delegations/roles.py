"""Role proposals are inert until a person accepts each individual card."""

import asyncio
from typing import Literal
from uuid import uuid4

from agentscope.app.storage import AgentData, AgentRecord, ChatModelConfig
from agentscope.app.storage._sql._mappers import _from_record
from agentscope.app.storage._sql._tables import AgentRow
from fastapi import Request
from pydantic import Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..groups.bots import Manifest, check_model, lock_profile, private_role
from ..groups.routing import Command
from ..groups.store import digest, profiles
from . import snapshots
from .access import add, audit, get, mutation, project, public_object, records, require, save, scope
from .protocol import Input
from .workspace import Revision, config, verify_baseline


class Proposal(Input):
    name: str = Field(min_length=1, max_length=80)
    responsibility: str = Field(min_length=1, max_length=1000)
    document: str = Field(min_length=1, max_length=512)
    runtime: Literal["api", "codex", "kimi", "claude"] = "api"
    target: str = Field(default="", max_length=120)
    effort: str | None = Field(default=None, max_length=32)


class Draft(Input):
    project_id: str
    baseline: str
    roles: list[Proposal] = Field(min_length=1, max_length=20)


class Propose(Command):
    draft: Draft


class Confirm(Revision):
    action: Literal["create", "reuse", "reject"]
    agent_id: str | None = None
    model: ChatModelConfig | None = None
    allow_substitution: bool = False


def portable(r):
    return dict(
        public_object(r),
        **{k: v for k, v in r["data"].items() if k not in {"config", "signature", "confirmation"}},
    )


async def propose(conn, core, p, body):
    require(
        p["id"] == body.project_id
        and core.cfg.multi_bot_projects
        and core.cfg.multi_bot_mode == "on"
    )
    baseline = await get(conn, p, "baseline", body.baseline, state="verified")
    names = await conn.execute(
        select(AgentRow.id, AgentRow.payload["data"]["name"].as_string()).where(
            AgentRow.user_id == p["owner"], AgentRow.source == "user"
        )
    )
    agents = list(names)
    existing = list(await records(conn, p, "role"))
    result = []
    for role in body.roles:
        require(role.document in baseline["data"]["paths"], "outside_selection")
        require(
            not private_role(
                Manifest(
                    format="super-agent.role.v1", name=role.name, system_prompt=role.responsibility
                )
            )
        )
        signature = digest([role.model_dump(), body.baseline])
        duplicate = next((x for x in existing if x["data"]["signature"] == signature), None)
        if duplicate:
            result.append(portable(duplicate))
            continue
        same = [aid for aid, name in agents if name.casefold() == role.name.casefold()]
        waiting = [
            x["id"]
            for x in existing
            if x["state"] == "pending" and x["data"]["name"].casefold() == role.name.casefold()
        ]
        r = await add(
            conn,
            p,
            "role",
            dict(
                **role.model_dump(),
                baseline=body.baseline,
                signature=signature,
                matches=same,
                conflicts=waiting,
                permissions=["read_project_file", "report_work"],
            ),
        )
        existing.append(r)
        result.append(portable(r))
        await audit(conn, p, p["owner"], "role.propose", r)
    return result


async def draft_roles(core, owner, body):
    async with core.store.engine.begin() as conn:
        p = await project(conn, body.project_id, owner, lock=True)
        return await propose(conn, core, p, body)


def effective(override, member, profile, workspace):
    for origin, value in (
        ("confirmed", override),
        ("member", member),
        ("profile", profile),
        ("workspace", workspace),
    ):
        if value:
            return value, origin
    return None, "unconfigured"


async def accept(conn, core, p, r, body):
    d = r["data"]
    if body.action == "reject":
        return await save(conn, r, "rejected")
    require(
        body.action == "reuse" if body.agent_id else body.action == "create", "invalid_role", 422
    )
    if d.get("agent"):
        require(d["agent"] == body.agent_id, "already_created", 409)
    await lock_profile(conn, p["owner"], "*")
    entries = (
        await conn.execute(
            select(AgentRow.id, AgentRow.payload).where(
                AgentRow.user_id == p["owner"], AgentRow.source == "user"
            )
        )
    ).all()
    if body.agent_id:
        existing = next((data["data"] for aid, data in entries if aid == body.agent_id), None)
        require(
            existing and existing.get("chat_config", {}).get("invite_config", {}).get("invitable"),
            "not_invitable",
        )
        aid = body.agent_id
    else:
        require(
            not any(data["data"]["name"].casefold() == d["name"].casefold() for _, data in entries),
            "duplicate_bot",
            409,
        )
        aid = uuid4().hex
        agent = AgentData(
            id=aid,
            name=d["name"],
            system_prompt=d["responsibility"],
            chat_config={
                "invite_config": {"invitable": True, "invite_description": d["responsibility"]}
            },
        )
        async with AsyncSession(bind=conn, join_transaction_mode="rollback_only") as db:
            db.add(_from_record(AgentRow, AgentRecord(id=aid, user_id=p["owner"], data=agent)))
            await db.commit()
    profile = await lock_profile(conn, p["owner"], aid)
    require(not profile["data"].get("paused"), "member_paused")
    model, origin = effective(body.model, None, profile["data"].get("model"), None)
    result = {"agent": aid, "origin": origin}
    if not model:
        return await save(conn, r, "needs_configuration", **result)
    selected = ChatModelConfig.model_validate(model)
    cli = d["runtime"] != "api" and not body.allow_substitution
    if cli:
        from .adapter import launcher
        from .runtimes import Probe

        worker = launcher(core.cfg, d["runtime"])
        if not worker or not d["target"]:
            return await save(conn, r, "needs_review", **result, blocker="runtime_unavailable")
        blockers = worker.capability.blockers(d["target"], d["effort"])
        if blockers:
            return await save(conn, r, "needs_review", **result, blocker=blockers[0])
        result["cli"] = Probe(
            runtime=d["runtime"], model=d["target"], effort=d["effort"]
        ).model_dump()
    if not cli and d["target"] and d["target"] != selected.model and not body.allow_substitution:
        return await save(conn, r, "needs_review", **result, blocker="model_unverified")
    if (
        not cli
        and d["effort"]
        and selected.parameters.get("effort") != d["effort"]
        and not body.allow_substitution
    ):
        return await save(conn, r, "needs_review", **result, blocker="effort_unverified")
    cfg = config(core.cfg, p)
    manifest = await asyncio.to_thread(verify_baseline, core.cfg, p, d["baseline"], live=True)
    evidence = await asyncio.to_thread(
        snapshots.excerpt,
        cfg,
        p["owner"],
        d["baseline"],
        d["document"],
        0,
        managed=None if p["root"] else p["id"],
    )
    require(not evidence["binary"] and evidence.get("text", "").strip(), "unreadable_role", 409)
    result.update(
        config=selected.model_dump(mode="json"),
        model=d["target"] if cli else selected.model,
        context_owner="native" if cli else "context_engine",
        blocker=None,
        substitute=body.allow_substitution,
        probe={
            "document": d["document"],
            "digest": evidence["sha256"],
            "head": manifest["head"],
            "read_only": True,
            "project": p["id"],
            "denied": ["write", "shell", "network", "publish"],
            "tools": ["read_project_file", "report_work"],
            "tested": False,
            "actual_model": None,
        },
    )
    # Only the new identity gets an initial default. A reuse never rewrites another project.
    if not body.agent_id and not cli:
        await conn.execute(
            update(profiles)
            .filter_by(id=profile["id"])
            .values(
                version=profile["version"] + 1, data={**profile["data"], "model": result["config"]}
            )
        )
    return await save(conn, r, "ready", **result)


def routes(router, core):
    @router.get("/{pid}/roles")
    async def listing(pid: str, request: Request):
        async with scope(core, request, pid) as (conn, p, _, _):
            return [portable(r) for r in await records(conn, p, "role")]

    @router.post("/{pid}/roles")
    async def propose_cards(pid: str, request: Request, body: Propose):
        async with mutation(core, request, pid, body, "role.propose") as (
            conn,
            p,
            _actor,
            _,
            old,
            result,
        ):
            if old:
                return old
            result.update(id=pid, cards=await propose(conn, core, p, body.draft))
            return result

    @router.post("/{pid}/roles/{key}")
    async def confirm(pid: str, key: str, request: Request, body: Confirm):
        if body.action != "reject":
            await check_model(core, request.state.principal.owner, body.model)
        async with mutation(core, request, pid, body, "role.accept:" + key) as (
            conn,
            p,
            _actor,
            _,
            old,
            result,
        ):
            if old:
                return old
            card = await get(conn, p, "role", key)
            if card["state"] == "ready" and card["version"] == body.version + 1:
                require(
                    card["data"]["confirmation"] == digest(body.model_dump(exclude={"request_id"})),
                    "role_changed",
                    409,
                )
                result.update(portable(card))
                return result
            require(
                card["state"] in {"pending", "needs_review", "needs_configuration"}
                and card["version"] == body.version,
                "role_changed",
                409,
            )
            card = dict(
                card,
                data={
                    **card["data"],
                    "confirmation": digest(body.model_dump(exclude={"request_id"})),
                },
            )
            result.update(portable(await accept(conn, core, p, card, body)))
            return result
