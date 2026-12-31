"""One writer per root. Persist membership, input and dispatch before invoking agents."""

import copy
import time
from uuid import uuid4

from agentscope.app.storage import ChatModelConfig
from agentscope.app.storage._sql._tables import AgentRow
from fastapi import HTTPException, Request
from sqlalchemy import insert, select, update

from ..groups.bots import check_active, owned, paused_ids
from ..groups.store import digest, one, profiles
from ..policy import autonomous
from ..records import run_events, runs
from ..run_files import PPT, REPORT
from ..run_store import TERMINAL
from . import store
from .protocol import (
    Action,
    Command,
    Decision,
    Submit,
    Work,
    approval_key,
    conflicts,
    digest_conflicts,
    order,
    prerequisites,
    progress,
    releasable,
)


def deadline_now():
    return time.time()


ACTIVE = {
    "pending",
    "running",
    "waiting_user",
    "canceling",
    "dispatching",
    "waiting_reconciliation",
}


def eligible(row):
    d = row["data"]
    return (
        d["request"].get("conversation")
        and not {PPT, REPORT}.intersection(d.get("skills", {}))
        and not any(d.get(k) for k in ("delegation", "team", "item_link", "source_event"))
        and autonomous(d)
    )


async def roster(core, row):
    owner = row["owner"]
    session = await core.storage.get_session(owner, row["agent_id"], row["session_id"])
    if not session:
        return []
    disabled = await paused_ids(core, owner)
    if "*" in disabled:
        return []
    stmt = select(AgentRow.id, AgentRow.payload).filter_by(user_id=owner, source="user")
    if session.team_id:
        team = await core.storage.get_team(owner, session.team_id)
        if not team or team.session_id != row["session_id"]:
            return []
        stmt = stmt.where(
            AgentRow.id.in_([m.agent_id for m in team.data.members if m.owner_id == owner])
        )
    async with core.store.engine.connect() as conn:
        return [
            {"agent_id": aid, "name": p["data"]["name"]}
            for aid, p in await conn.execute(stmt.order_by(AgentRow.id))
            if aid != row["agent_id"]
            and aid not in disabled
            and p["data"].get("chat_config", {}).get("invite_config", {}).get("invitable")
        ]


async def resolve(core, row, aid, *, pinned=None):
    owner = row["owner"]
    if aid == row["agent_id"]:
        raise HTTPException(422, "不能向自己循环派工")
    agent = await owned(core, owner, aid)
    await check_active(core, owner, aid)
    if not agent.data.chat_config.invite_config.invitable:
        raise HTTPException(403, "成员未允许邀请")
    session = await core.storage.get_session(owner, row["agent_id"], row["session_id"])
    if not session:
        raise HTTPException(409, "负责人会话不可用")
    team_id = session.team_id
    if session.team_id:
        team = await core.storage.get_team(owner, session.team_id)
        member = (
            next((m for m in team.data.members if m.agent_id == aid and m.owner_id == owner), None)
            if team
            else None
        )
        if not member or team.session_id != row["session_id"]:
            raise HTTPException(403, "成员不在当前团队")
        session = await core.storage.get_session(owner, aid, member.session_id)
    async with core.store.engine.connect() as conn:
        profile = await one(conn, profiles, owner=owner, agent=aid)
    prefs = profile["data"] if profile else {}
    # A team's model is pinned when the user confirms the roster.
    from .roles import effective

    session_model = session and session.config.chat_model_config
    model, _ = effective(
        None, session_model if team_id else None, prefs.get("model"), session_model
    )
    if pinned:
        model = pinned["model"]
    if not model:
        raise HTTPException(409, "请先配置成员模型")
    chosen = ChatModelConfig.model_validate(model)
    await core.native.resource_access_service.resolve_credential(owner, chosen.credential_id)
    if prefs.get("permission", "default") != "default":
        raise HTTPException(403, "暂不支持非默认权限的委托")
    return {
        "name": agent.data.name,
        "team_id": team_id,
        "origin": pinned["origin"]
        if pinned
        else ("team" if team_id else ("profile" if prefs.get("model") else "session")),
        "model": chosen.model_dump(mode="json"),
        "permission": prefs.get("permission", "default"),
        "profile": prefs.get("authorization_version", profile["version"] if profile else 0),
    }


def authorization(config):
    # Display names are snapshots for the audit trail, never permission identifiers.
    return digest({key: value for key, value in config.items() if key != "name"})


def set_deadline(step, phase):
    if step.get("deadline_kind") == phase:
        return
    key = {"queue": "queue_timeout", "approval": "approval_timeout", "reply": "timeout"}[phase]
    step.update(deadline_kind=phase, deadline=deadline_now() + step.get(key, step["timeout"]))
    step.pop("overdue", None)


async def enqueue(conn, row, work, config, previous=None):
    if work.grant:
        from .access import get
        from .workspace import grant_for

        project, grant = await grant_for(conn, row["owner"], work.agent_id, work.grant)
        if role_id := grant["data"].get("role"):
            role = await get(conn, project, "role", role_id, state="ready")
            config = dict(config, model=role["data"]["config"], origin="confirmed")
    now = time.time()
    step = dict(
        **work.model_dump(),
        id=previous["id"] if previous else uuid4().hex,
        name=config["name"],
        model=config["model"]["model"],
        model_source=config["origin"],
        attempt=previous["attempt"] + 1 if previous else 1,
        state="pending",
        queued_at=now,
        runtime="api",
        effort=config["model"].get("parameters", {}).get("effort"),
        authorization=authorization(config),
    )
    if work.grant:
        from .workspace import bind

        await bind(conn, row, step)
    set_deadline(step, "queue")
    await conn.execute(
        insert(store.attempts).values(
            **store.condition(row, step),
            agent=work.agent_id,
            session=uuid4().hex,
            state="pending",
            due=now,
            payload={"work": work.model_dump(), "config": config},
        )
    )
    if work.intent == "notice":
        # The durable member inbox is the destination. Notifications never start a model.
        await store.verify(conn, row, step)
        step["state"] = "notified"
        await conn.execute(
            update(store.attempts).filter_by(**store.condition(row, step)).values(state="notified")
        )
    return step


def work_of(step):
    return Work.model_validate({k: step[k] for k in Work.model_fields if k in step})


def ordered(tasks, existing=()):
    try:
        return order(tasks, existing)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


async def revise(conn, row, steps, previous, work, config):
    if previous.get("label") != work.label or previous.get("intent") == "notice":
        raise HTTPException(409, "修订需保留步骤标识")
    if previous.get("grant") and not work.grant:
        raise HTTPException(403, "修订不能移除项目边界")
    planned = [work if s is previous else work_of(s) for s in steps]
    by_work = {id(w): s for w, s in zip(planned, steps, strict=True)}
    affected = set()
    result = []
    for task in ordered(planned):
        s = by_work[id(task)]
        if s is not previous and not affected.intersection(task.depends_on):
            result.append(s)
            continue
        if task.label:
            affected.add(task.label)
        if s["state"] not in {
            "pending",
            "blocked",
            "failed",
            "decline",
            "insufficient",
            "canceled",
            "revoked",
        } or s.get("reconciled"):
            raise HTTPException(409, "请先核对已执行的操作")
        old = await one(conn, store.attempts, **store.condition(row, s))
        if old["state"] in {"dispatching", "running", "waiting_reconciliation"} or (
            old["child"]
            and s["state"] not in {"decline", "insufficient", "failed", "canceled", "revoked"}
        ):
            raise HTTPException(409, "正在派发或结果未核对")
        if s["state"] == "pending":
            await stop(conn, row, s)
        if s is not previous and s["state"] not in {"blocked", "canceled"}:
            raise HTTPException(409, "下游成果需要单独核对")
        if s is not previous and old["state"] == "canceled" and s["state"] != "blocked":
            raise HTTPException(409, "已取消的步骤需要明确重试")
        new = await enqueue(
            conn, row, task, config if s is previous else old["payload"]["config"], s
        )
        if new.get("project") != s.get("project"):
            raise HTTPException(403, "不能跨项目修订")
        result.append(new)
    steps[:] = result


async def change(core, row, body, *, step_id=None, review=None, tool=False):
    key = dict(**store.scope(row), key=body.request_id)
    fingerprint = digest([step_id, review, body.model_dump(exclude={"version"} if tool else set())])

    def replay(previous):
        if previous["fingerprint"] != fingerprint:
            raise HTTPException(409, "请求编号已用于其他内容")
        return previous["result"]

    async with core.store.engine.connect() as conn:
        previous = await one(conn, store.commands, **key)
        if previous:
            return replay(previous)
    if row["data"].get("delegation"):
        raise HTTPException(409, "成员不能回派负责人或继续转派")
    if not eligible(row):
        raise HTTPException(409, "仅支持自主模式普通主聊或团队负责人")
    configs = {}
    if isinstance(body, Submit):
        if core.cfg.multi_bot_mode != "on":
            raise HTTPException(403, "已停止新增派工")
        failures = []
        for aid in dict.fromkeys(task.agent_id for task in body.tasks):
            try:
                configs[aid] = await resolve(core, row, aid)
            except HTTPException as exc:
                failures.append({"agent_id": aid, "status": exc.status_code, "reason": exc.detail})
        if failures:
            raise HTTPException(failures[0]["status"], failures)
    elif core.cfg.multi_bot_mode not in {"on", "drain"}:
        raise HTTPException(403, "当前只读")
    elif isinstance(body, Action) and body.action in {"retry", "reassign", "supplement", "revise"}:
        if core.cfg.multi_bot_mode == "drain":
            raise HTTPException(403, "排空期间不可创建新执行尝试")
        previous_step = next(
            (
                s
                for s in row["data"].get("collaboration", {}).get("steps", [])
                if s["id"] == step_id
            ),
            None,
        )
        if not previous_step:
            raise HTTPException(404)
        aid = body.agent_id if body.action == "reassign" else previous_step["agent_id"]
        if body.replacement:
            aid = body.replacement.agent_id
        if not aid:
            raise HTTPException(422, "请选择成员")
        configs[aid] = await resolve(core, row, aid)
    async with core.store.engine.begin() as conn:
        row = await store.lock(conn, row)
        previous = await one(conn, store.commands, **key)
        if previous:
            return replay(previous)
        d = row["data"]
        closing = (
            row["state"] == "canceling" and isinstance(body, Action) and body.action == "reconcile"
        )
        if (
            row["version"] != body.version
            or (
                not closing
                and row["state"] not in {"running", "waiting_user"}
                and not (row["state"] == "queued" and isinstance(body, Submit) and not tool)
            )
            or (row["state"] == "waiting_user" and d.get("reason") != "members")
            or not eligible(row)
        ):
            raise HTTPException(409, "任务状态已改变，请刷新")
        plan = copy.deepcopy(d.get("collaboration") or {"steps": [], "version": 0})
        if plan.get("phase") == "reviewing" and (tool or not isinstance(body, Submit)):
            raise HTTPException(409, "正在复核")
        steps = plan["steps"]
        if not steps:
            plan["member_call_limit"] = core.cfg.multi_bot_member_calls
            plan["member_token_limit"] = core.cfg.multi_bot_member_tokens
            plan["cache_weight"] = core.cfg.run_cache_weight
            limit = core.cfg.multi_bot_root_timeout
            plan["root_deadline"] = d.get("deadline") or (time.time() + limit if limit else None)
        state = "running"
        plan["command"] = {
            "id": body.request_id,
            "actor": "leader" if tool else "owner",
            "action": getattr(body, "action", "submit"),
            "reason": getattr(body, "reason", ""),
            "target": step_id or review,
        }
        if isinstance(body, Submit):
            plan.pop("partial", None)
            plan.pop("resolution", None)
            existing = {s.get("label") for s in steps}
            if any(w.label and w.label in existing for w in body.tasks):
                raise HTTPException(409, "步骤名称已使用")
            if len(steps) + len(body.tasks) > 20:
                raise HTTPException(422, "每项任务最多二十份委托")
            if any(w.grant for w in body.tasks) and not core.cfg.multi_bot_projects:
                raise HTTPException(403, "projects_disabled")
            for work in ordered(body.tasks, existing):
                steps.append(await enqueue(conn, row, work, configs[work.agent_id]))
        elif isinstance(body, Action):
            s = next((s for s in steps if s["id"] == step_id), None)
            if not s:
                raise HTTPException(404)
            if body.action == "reconcile":
                if s["state"] != "waiting_reconciliation" or not s.get("run_id"):
                    raise HTTPException(409, "没有待对账的成员")
                child = await one(conn, runs, id=s["run_id"], owner=row["owner"])
                if not child or child["state"] != "waiting_reconciliation":
                    raise HTTPException(409, "成员状态已改变")
                proof = {
                    "actor": row["owner"],
                    "reference": body.reason,
                    "at": time.time(),
                    "action": "close_without_replay",
                }
                # This resolves accounting only. Never infer success or authorize another write.
                updated = await core.store.move(
                    child,
                    "failed",
                    "人工已核对，未获得可验收成果",
                    transaction=conn,
                    reconciliation=proof,
                )
                if not updated:
                    raise HTTPException(409, "成员状态已改变")
                s.update(
                    state="canceled" if closing else "failed",
                    reconciled=True,
                    reason="已人工核对，不重复执行",
                )
                await conn.execute(
                    update(store.attempts)
                    .filter_by(**store.condition(row, s))
                    .values(state=s["state"])
                )
                state = "canceling" if closing else "running"
            elif s["state"] == "waiting_reconciliation" or s.get("reconciled"):
                raise HTTPException(409, "对账任务禁止重新执行")
            elif body.action == "revise":
                if body.replacement.grant and not core.cfg.multi_bot_projects:
                    raise HTTPException(403, "projects_disabled")
                await revise(conn, row, steps, s, body.replacement, configs[aid])
                plan.pop("resolution", None)
                plan.pop("partial", None)
            elif body.action == "approve":
                if (
                    not s.get("approval_pending")
                    or s["state"] != "pending"
                    or s["deadline"] <= deadline_now()
                ):
                    raise HTTPException(409, "批准对象已改变或过期")
                if any(dep["state"] != "accepted" for dep in prerequisites(steps, s)):
                    raise HTTPException(409, "前置条件未满足")
                await store.verify(conn, row, s)
                s["approval_revision"] = plan["version"] + 1
                s["approved_until"] = s["deadline"]
                s["approval"] = approval_key(steps, s)
                s.pop("approval_pending")
                set_deadline(s, "queue")
            elif body.action == "remind":
                if s["state"] not in {"pending", "running", "waiting_user"}:
                    raise HTTPException(409, "委托已结束")
                await store.verify(conn, row, s)
                where = store.condition(row, s)
                attempt = await one(conn, store.attempts, **where)
                payload = attempt["payload"]
                reminder = {
                    "id": uuid4().hex,
                    "created": time.time(),
                    "text": body.reason,
                    "root": row["id"],
                }
                reminders = payload.get("reminders", [])
                if reminders and reminder["created"] - reminders[-1]["created"] < 60:
                    raise HTTPException(429, "请勿重复催办")
                await conn.execute(
                    update(store.attempts)
                    .filter_by(**where)
                    .values(payload={**payload, "reminders": [*reminders[-19:], reminder]})
                )
                s["last_reminder"] = reminder["created"]
            elif body.action == "extend":
                if s["state"] not in ACTIVE:
                    raise HTTPException(409)
                s["deadline"] = max(s["deadline"], deadline_now()) + body.seconds
                s.pop("overdue", None)
            elif body.action == "cancel":
                if s["state"] not in ACTIVE:
                    raise HTTPException(409)
                await stop(conn, row, s)
            else:
                if s["state"] in ACTIVE or s["state"] in {"accepted", "notified"}:
                    raise HTTPException(409, "请先停止并结清原尝试")
                work = {k: s[k] for k in Work.model_fields if k in s}
                work["agent_id"] = aid
                if body.grant:
                    if not s.get("grant") or not core.cfg.multi_bot_projects:
                        raise HTTPException(403, "projects_disabled")
                    work["grant"] = body.grant
                elif s.get("grant") and body.action in {"supplement", "reassign"}:
                    raise HTTPException(409, "new_grant_required")
                if body.action == "supplement":
                    work["goal"] += "\n" + body.reason
                if len(work["goal"]) > 8000:
                    raise HTTPException(422, "目标过长")
                plan["past_tokens"] = plan.get("past_tokens", 0) + s.get("tokens", 0)
                await revise(conn, row, steps, s, Work(**work), configs[aid])
        else:
            if not steps or plan.get("review_id") != review or plan.get("phase") != "decision":
                raise HTTPException(409, "证据已改变")
            if body.action == "reject":
                state = "canceling"
            elif body.action == "resolve":
                if not conflicts(steps) or plan.get("resolution"):
                    raise HTTPException(409, "没有待裁决的冲突")
                plan["resolution"] = {
                    "evidence": digest_conflicts(plan),
                    "reason": body.reason,
                    "actor": "owner",
                }
            else:
                if conflicts(steps) and not plan.get("resolution"):
                    raise HTTPException(409, "请先裁决冲突")
                plan["partial"] = body.reason
        for step in steps:
            if step.get("project"):
                parents = prerequisites(steps, step)
                if any(dep.get("baseline") != step.get("baseline") for dep in parents):
                    raise HTTPException(409, "baseline_mismatch")
                if step["stage"] == "review" and any(
                    dep["agent_id"] == step["agent_id"] for dep in parents
                ):
                    raise HTTPException(409, "independent_review_required")
            if any(
                parent.get("project") != step.get("project")
                for parent in prerequisites(steps, step)
            ):
                raise HTTPException(403, "依赖的材料不能跨项目")
        plan.update(
            version=plan["version"] + 1, phase="waiting_members", review_id=None, followups=[]
        )
        await store.snapshot(conn, row, plan)
        updated = await core.store.move(
            row,
            state,
            "已更新成员分工",
            transaction=conn,
            collaboration=plan,
            deadline=plan.get("root_deadline") or d.get("deadline"),
            review_sent=None,
            review_input=None,
            reason=None,
            result=None,
        )
        if not updated:
            raise HTTPException(409)
        result = {"version": updated["version"], "collaboration": progress(plan, updated["data"])}
        await conn.execute(
            insert(store.commands).values(**key, fingerprint=fingerprint, result=result)
        )
        return result


async def stop(conn, row, s):
    where = store.condition(row, s)
    attempt = await one(conn, store.attempts, **where)
    child = (
        await one(conn, runs, id=attempt["child"], owner=row["owner"]) if attempt["child"] else None
    )
    if child and child["state"] == "waiting_reconciliation":
        raise HTTPException(409, "请先核对原执行")
    s.pop("approval_pending", None)
    s.pop("approval", None)
    s["state"] = "canceling" if child and child["state"] not in TERMINAL else "canceled"
    await conn.execute(update(store.attempts).filter_by(**where).values(state=s["state"]))


async def compare_completion(core, row):
    """Read-only comparison. Message bodies, recipients and tool arguments stay private."""
    data = row["data"]
    plan = data.get("collaboration")
    native = 0
    missing = 0
    for mid in dict.fromkeys(data.get("message_ids", [])):
        msg = await core.storage.get_message(row["owner"], row["session_id"], mid)
        if not msg:
            missing += 1
        elif msg.role == "assistant":
            native += sum(
                call.name in {"TeamSay", "AgentInvite", "AgentCreate"}
                for call in msg.get_content_blocks("tool_call")
            )
    candidate = "eligible" if releasable(data) else "blocked"
    if not plan:
        candidate = "unattributed" if native or missing else "unchanged"
    complete = (
        row["state"] == "succeeded" and (data.get("result") or {}).get("quality") == "complete"
    )
    return {
        "actual": row["state"],
        "candidate": candidate,
        "native_calls": native,
        "missing_messages": missing,
        "needs_review": complete and candidate in {"unattributed", "blocked"},
    }


def routes(router, core, owned_run):
    @router.get("/workbench/bots/{aid}/notices")
    async def notices(request: Request, aid: str):
        owner = request.state.principal.owner
        await owned(core, owner, aid)
        await check_active(core, owner, aid)
        async with core.store.engine.connect() as conn:
            rows = await conn.execute(
                select(store.attempts)
                .filter_by(owner=owner, agent=aid, state="notified")
                .order_by(store.attempts.c.created.desc())
                .limit(100)
            )
            reminders = await conn.execute(
                select(store.attempts.c.payload)
                .filter_by(owner=owner, agent=aid)
                .where(store.attempts.c.state.in_(["pending", "dispatching", "running"]))
            )
            inbox = [notice for item in reminders.scalars() for notice in item.get("reminders", [])]
            inbox += [
                {
                    "id": r["step"],
                    "root": r["root"],
                    "created": r["created"],
                    "text": r["payload"]["work"]["goal"],
                }
                for r in rows.mappings()
            ]
            return sorted(inbox, key=lambda message: message["created"], reverse=True)[:100]

    @router.post("/runs/{rid}/delegations")
    async def submit(request: Request, rid: str, body: Submit):
        return await change(core, await owned_run(request, rid), body)

    @router.post("/runs/{rid}/reviews")
    async def request_review(request: Request, rid: str, body: Command):
        """A manual request wakes the automatic reviewer. It cannot select different evidence."""
        row = await owned_run(request, rid)
        scope = store.scope(row)
        key = {**scope, "key": body.request_id}
        fingerprint = digest(["request_review", body.model_dump()])
        async with core.store.engine.begin() as conn:
            current = await store.lock(conn, row)
            prior = await one(conn, store.commands, **key)
            if prior:
                if prior["fingerprint"] != fingerprint:
                    raise HTTPException(409, "请求编号已用于其他内容")
                return prior["result"]
            plan = current["data"].get("collaboration")
            if core.cfg.multi_bot_mode not in {"on", "drain"} or not plan:
                raise HTTPException(409, "当前任务没有可复核的协作计划")
            if current["version"] != body.version or current["state"] not in {
                "queued",
                "running",
                "waiting_user",
                "verifying",
                "succeeded",
            }:
                raise HTTPException(409, "请刷新执行状态")
            if plan["phase"] == "waiting_members":
                await conn.execute(
                    update(runs)
                    .filter_by(id=rid, owner=row["owner"])
                    .values(next_check=time.time())
                )
            result = {
                "phase": plan["phase"],
                "review_id": plan.get("review_id"),
                "version": current["version"],
            }
            await conn.execute(
                insert(store.commands).values(**key, fingerprint=fingerprint, result=result)
            )
            return result

    @router.get("/runs/{rid}/collaboration/audit")
    async def audit(request: Request, rid: str):
        row = await owned_run(request, rid)
        scope = store.scope(row)
        async with core.store.engine.connect() as conn:
            revisions = (
                await conn.execute(
                    select(store.plans).filter_by(**scope).order_by(store.plans.c.version)
                )
            ).mappings()
            attempts = (
                await conn.execute(
                    select(store.attempts).filter_by(**scope).order_by(store.attempts.c.created)
                )
            ).mappings()
            reports = (
                await conn.execute(
                    select(store.receipts).filter_by(**scope).order_by(store.receipts.c.created)
                )
            ).mappings()
            reviews = (
                await conn.execute(
                    select(store.reviews).filter_by(**scope).order_by(store.reviews.c.created)
                )
            ).mappings()
            # Project state transitions without copying model text, file paths or tools.
            a = store.attempts
            billing = (
                (
                    await conn.execute(
                        select(store.calls).filter_by(**scope).order_by(store.calls.c.created)
                    )
                )
                .mappings()
                .all()
            )
            events = await conn.execute(
                select(
                    a.c.step, a.c.number, run_events.c.seq, run_events.c.state, run_events.c.created
                )
                .select_from(a.join(run_events, a.c.child == run_events.c.run_id))
                .where(a.c.root == rid, a.c.owner == row["owner"])
                .order_by(run_events.c.created, a.c.step, run_events.c.seq)
            )
            return {
                "root": rid,
                "events": [dict(event) for event in events.mappings()],
                "calls": [
                    {k: c[k] for k in ("child", "id", "state", "created", "tokens", "usage")}
                    for c in billing
                    if c["child"] != rid
                ],
                "leader_calls": [
                    {k: c[k] for k in ("id", "state", "created", "tokens", "usage")}
                    for c in billing
                    if c["child"] == rid
                ],
                "owner": row["owner"],
                "leader": row["agent_id"],
                "revisions": [
                    {
                        "version": r["version"],
                        "at": r["created"],
                        "action": r["snapshot"]["command"]["action"],
                        "actor": r["snapshot"]["command"].get("actor", "owner"),
                        "target": r["snapshot"]["command"].get("target"),
                        "digest": digest(r["snapshot"]),
                        **(
                            {
                                "reference_digest": digest(r["snapshot"]["command"]["reason"]),
                                "outcome": "close_without_replay",
                            }
                            if r["snapshot"]["command"]["action"] == "reconcile"
                            else {}
                        ),
                    }
                    for r in revisions
                ],
                "attempts": [
                    {
                        k: r[k]
                        for k in ("step", "number", "agent", "child", "lease", "state", "created")
                    }
                    for r in attempts
                ],
                "receipts": [
                    {
                        **{k: r[k] for k in ("step", "number", "source", "digest", "created")},
                        "decision": r["report"]["decision"],
                        "length": len(r["report"]["text"]),
                        "has_evidence": bool(r["report"].get("evidence")),
                        "has_limitations": bool(r["report"].get("limitations")),
                    }
                    for r in reports
                ],
                "reviews": [
                    {k: r[k] for k in ("id", "version", "publication", "created")} for r in reviews
                ],
            }

    @router.get("/runs/{rid}/collaboration")
    async def read(request: Request, rid: str):
        row = await owned_run(request, rid)
        plan = row["data"].get("collaboration")
        return {
            "version": row["version"],
            "cursor": row["version"],
            **(
                {"observation": await compare_completion(core, row)}
                if core.cfg.multi_bot_mode == "observe"
                else {}
            ),
            "collaboration": progress(plan, row["data"]) if plan else None,
            "roster": await roster(core, row)
            if core.cfg.multi_bot_mode == "on" and eligible(row)
            else [],
        }

    @router.post("/runs/{rid}/delegations/{did}/actions")
    async def action(request: Request, rid: str, did: str, body: Action):
        return await change(core, await owned_run(request, rid), body, step_id=did)

    @router.post("/runs/{rid}/reviews/{review}/decision")
    async def decide(request: Request, rid: str, review: str, body: Decision):
        return await change(core, await owned_run(request, rid), body, review=review)

    @router.get("/runs/{rid}/delegations/{did}/reports/{number}")
    async def evidence(request: Request, rid: str, did: str, number: int, offset: int = 0):
        row = await owned_run(request, rid)
        async with core.store.engine.connect() as conn:
            receipt = await one(conn, store.receipts, **store.scope(row), step=did, number=number)
            attempt = await one(conn, store.attempts, **store.scope(row), step=did, number=number)
        if not receipt or not attempt:
            raise HTTPException(404)
        if grant := attempt["payload"]["work"].get("grant"):
            from .workspace import grant_for

            async with core.store.engine.connect() as conn:
                await grant_for(conn, row["owner"], attempt["agent"], grant)
        pinned = attempt["payload"]["config"]
        current = await resolve(core, row, attempt["agent"], pinned=pinned)
        if authorization(current) != authorization(pinned):
            raise HTTPException(403, "成员授权已改变")
        report = receipt["report"]
        if digest(report) != receipt["digest"]:
            raise HTTPException(409, "原文摘要校验失败")
        if not 0 <= offset <= len(report["text"]):
            raise HTTPException(422)
        return dict(
            report,
            text=report["text"][offset : offset + 4000],
            offset=offset,
            length=len(report["text"]),
            digest=receipt["digest"],
        )
