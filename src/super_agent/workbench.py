"""Owner-scoped work lists, delegation history and delivery records."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import and_, func, select

from .records import insert_once, notice_reads, run_events, runs
from .run_store import TERMINAL
from .runs import public


def workbench_routes(core):
    router = APIRouter(prefix="/workbench", tags=["workbench"])
    engine = core.store.engine

    @router.get("/records")
    async def records(
        request: Request,
        view: Literal["attention", "deliveries", "notifications", "tasks"],
        before: str | None = None,
        agent_id: str | None = None,
        q: str = Query("", max_length=200),
        since: float | None = None,
        until: float | None = None,
        unread: bool = False,
        results_only: bool = False,
        phase: Literal["active", "waiting", "succeeded", "failed", "canceled"] | None = None,
        limit: int = Query(25, ge=1, le=25),
        with_total: bool = False,
    ):
        owner = request.state.principal.owner
        notices = view == "notifications"
        if notices:
            join = runs.join(run_events, runs.c.id == run_events.c.run_id).outerjoin(
                notice_reads,
                and_(notice_reads.c.run_id == runs.c.id, notice_reads.c.seq == run_events.c.seq),
            )
            stmt = (
                select(
                    runs,
                    run_events.c.seq,
                    run_events.c.created.label("at"),
                    run_events.c.detail.label("notice"),
                    notice_reads.c.seq.label("seen"),
                )
                .select_from(join)
                .where(
                    run_events.c.state.in_(
                        [
                            "waiting_user",
                            "waiting_reconciliation",
                            "succeeded",
                            "failed",
                            "canceled",
                        ]
                    )
                )
            )
            stamp, seq = run_events.c.created, run_events.c.seq
            if unread:
                stmt = stmt.where(notice_reads.c.seq.is_(None))
        else:
            stmt = select(runs)
            stamp, seq = runs.c.updated, runs.c.version
            waiting = (runs.c.state == "waiting_reconciliation") | (
                (runs.c.state == "waiting_user")
                & (func.coalesce(runs.c.data["detail"].as_string(), "") != "已记录本次远程授权")
            )
            if view == "attention" or (view == "tasks" and phase == "waiting"):
                stmt = stmt.where(waiting)
            elif view == "tasks" and phase == "active":
                stmt = stmt.where(runs.c.state.not_in(TERMINAL), ~waiting)
            elif view == "tasks" and phase:
                stmt = stmt.where(runs.c.state == phase)
            elif view == "deliveries":
                stmt = stmt.where(
                    runs.c.state == "succeeded",
                    (runs.c.data["result"]["delivery"][0].as_string().is_not(None))
                    | (func.coalesce(runs.c.data["result"]["conclusion"].as_string(), "") != ""),
                )
                if results_only:
                    stmt = stmt.where(
                        runs.c.data["outputs"][0]["ref"].as_string().is_not(None)
                        | runs.c.data["result"]["delivery"][0].as_string().is_not(None)
                        | runs.c.data["result"]["checks"][0]["finding"].as_string().is_not(None)
                    )
        stmt = stmt.where(runs.c.owner == owner)
        if agent_id:
            stmt = stmt.where(runs.c.agent_id == agent_id)
        if q:
            stmt = stmt.where(
                runs.c.goal.contains(q, autoescape=True)
                | runs.c.data["request"]["attachments"][0]["filename"]
                .as_string()
                .contains(q, autoescape=True)
                | runs.c.data["result"]["delivery"].as_string().contains(q, autoescape=True)
                | runs.c.data["result"]["conclusion"].as_string().contains(q, autoescape=True)
            )
        if since is not None:
            stmt = stmt.where(stamp >= since)
        if until is not None:
            stmt = stmt.where(stamp < until)
        count_query = select(func.count()).select_from(stmt.subquery()) if with_total else None
        if before:
            try:
                raw_time, rid, raw_seq = before.split(":")
                instant, version = float(raw_time), int(raw_seq)
            except ValueError as exc:
                raise HTTPException(422, "无效游标") from exc
            stmt = stmt.where(
                (stamp < instant)
                | ((stamp == instant) & (runs.c.id < rid))
                | ((stamp == instant) & (runs.c.id == rid) & (seq < version))
            )
        async with engine.connect() as conn:
            total = await conn.scalar(count_query) if count_query is not None else None
            rows = (
                (
                    await conn.execute(
                        stmt.order_by(stamp.desc(), runs.c.id.desc(), seq.desc()).limit(limit + 1)
                    )
                )
                .mappings()
                .all()
            )
        items = []
        cursor = None
        for row in rows[:limit]:
            item = public(row)
            at = row["at"] if notices else row["updated"]
            version = row["seq"] if notices else row["version"]
            items.append(
                {
                    "run": item,
                    "at": at,
                    "seq": version,
                    "notice": row.get("notice"),
                    "read": row.get("seen") is not None,
                }
            )
            cursor = f"{at}:{row['id']}:{version}"
        return {
            "items": items,
            "next": cursor if len(rows) > limit else None,
            **({"total": total} if with_total else {}),
            "admin": request.state.principal.admin,
        }

    @router.post("/notifications/{rid}/{seq}/read")
    async def mark_read(request: Request, rid: str, seq: int):
        async with engine.begin() as conn:
            event = await conn.scalar(
                select(run_events.c.seq)
                .join(runs)
                .where(
                    runs.c.owner == request.state.principal.owner,
                    runs.c.id == rid,
                    run_events.c.seq == seq,
                )
            )
            if event is None:
                raise HTTPException(404, "通知不存在")
            await conn.execute(
                insert_once(notice_reads, {"run_id": rid, "seq": seq}, conn.dialect.name)
            )
        return {"read": True}

    return router
