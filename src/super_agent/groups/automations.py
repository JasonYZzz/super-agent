"""Local wall-clock schedules. Nonexistent minutes are skipped, folds run once."""

import time
from datetime import datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException, Request
from pydantic import Field
from sqlalchemy import insert, select, update

from .exchange import admit_trigger, change, create_event, live, locked, record
from .routing import Command
from .store import (
    ACTIVE,
    command,
    digest,
    exchanges,
    items,
    links,
    one,
    posts,
    remember,
    room,
    turns,
)


class Plan(Command):
    revision: int
    member_id: str
    kind: Literal["schedule", "watch"] = "schedule"
    title: str = Field(min_length=1, max_length=96)
    zone: str = Field(max_length=80)
    frequency: Literal["hourly", "daily", "weekdays", "weekly", "cron", "rrule"] = "daily"
    hour: int = Field(default=9, ge=0, le=23)
    minute: int = Field(default=0, ge=0, le=59)
    weekday: int = Field(default=0, ge=0, le=6)
    rule: str = Field(default="", max_length=120)
    text: str = Field(min_length=1, max_length=8000)
    source_post: str | None = None
    catch_up: Literal["skip", "latest"] = "latest"
    overlap: Literal["skip", "queue"] = "skip"
    work_start: int = Field(default=0, ge=0, le=23)
    work_end: int = Field(default=24, ge=1, le=24)
    scan_limit: int = Field(default=20, ge=1, le=100)


class Fire(Command):
    version: int
    source_event: str | None = Field(default=None, min_length=1, max_length=64)
    event_id: str | None = Field(default=None, min_length=1, max_length=120)


def calendar(spec):
    try:
        tz = ZoneInfo(spec["zone"])
        hourly = spec["frequency"] == "hourly"
        days = {"weekdays": range(5), "weekly": [spec["weekday"]]}.get(spec["frequency"], range(7))
        minute, hour = spec["minute"], spec["hour"]
        if spec["frequency"] == "cron":
            mm, hh, dom, month, dow = spec["rule"].split()
            if dom != "*" or month != "*":
                raise ValueError
            hourly = hh == "*"
            hour = 0 if hourly else int(hh)
            minute = int(mm)
            if dow != "*":
                days = range(5) if dow == "1-5" else [(int(dow) - 1) % 7]
                if dow != "1-5" and not 0 <= int(dow) <= 7:
                    raise ValueError
        if spec["frequency"] == "rrule":
            fields = spec["rule"].removeprefix("RRULE:").split(";")
            rule = dict(x.split("=") for x in fields)
            freq = rule["FREQ"]
            if (
                len(rule) != len(fields)
                or set(rule) - {"FREQ", "BYDAY", "BYHOUR", "BYMINUTE"}
                or freq not in {"HOURLY", "DAILY", "WEEKLY"}
            ):
                raise ValueError
            hourly = freq == "HOURLY"
            if hourly and "BYHOUR" in rule:
                raise ValueError
            if freq == "WEEKLY" and not rule.get("BYDAY"):
                raise ValueError
            if rule.get("BYDAY"):
                days = [
                    ["MO", "TU", "WE", "TH", "FR", "SA", "SU"].index(day)
                    for day in rule["BYDAY"].split(",")
                ]
            hour = int(rule.get("BYHOUR", hour))
            minute = int(rule.get("BYMINUTE", minute))
        if not (0 <= minute < 60 and 0 <= hour < 24 and spec["work_start"] < spec["work_end"]):
            raise ValueError
        hours = [
            h
            for h in (range(24) if hourly else [hour])
            if spec["work_start"] <= h < spec["work_end"]
        ]
        if not hours:
            raise ValueError
        return tz, days, hours, minute
    except (ValueError, KeyError, ZoneInfoNotFoundError) as exc:
        raise HTTPException(422, "invalid_schedule") from exc


def occurrences(spec, after, count=3, *, back=False):
    tz, days, hours, mm = calendar(spec)
    start = datetime.fromtimestamp(after, tz).date()
    result = []
    step = -1 if back else 1
    for i in range(60):
        day = start + timedelta(days=i * step)
        if day.weekday() not in days:
            continue
        for hour in hours[::step]:
            dt = datetime(day.year, day.month, day.day, hour, mm, tzinfo=tz, fold=0)
            ts = dt.timestamp()
            if (ts <= after if back else ts > after) and datetime.fromtimestamp(ts, tz) == dt:
                result.append(ts)
                if len(result) == count:
                    return result
    raise HTTPException(422, "invalid_schedule")


async def fire(conn, core, row, link, eid, now, data):
    cfg = link["config"]
    if not live(core.cfg, link):
        raise HTTPException(409, "link_inactive")
    if link["kind"] == "watch":
        from .bots import check_active
        from .collaboration import member

        m = member(row, link["member"])
        if row["config"]["archived"] or not m:
            raise HTTPException(409, "member_unavailable")
        await check_active(core, row["owner"], link["agent"])
        # Read only the chosen room, never invoke tools or a model during inspection.
        if (
            not cfg["work_start"]
            <= datetime.fromtimestamp(now, ZoneInfo(cfg["zone"])).hour
            < cfg["work_end"]
        ):
            return await create_event(conn, link, eid, "silent", data)
        stmt = select(items).where(
            items.c.room == row["id"],
            items.c.owner == row["owner"],
            items.c.state.in_(["waiting", "blocked", "human"]),
            items.c.data["watch_source"].as_string().is_(None),
        )
        if cfg.get("source_post"):
            stmt = stmt.where(items.c.post == cfg["source_post"])
        matches = (
            await conn.execute(stmt.order_by(items.c.updated.desc()).limit(cfg["scan_limit"]))
        ).mappings()
        for item in matches:
            proposal = digest([link["id"], item["id"], item["state"], item["data"].get("run")])
            if not await conn.scalar(
                select(exchanges.c.id)
                .where(
                    exchanges.c.link == link["id"],
                    exchanges.c.data["proposal"].as_string() == proposal,
                )
                .limit(1)
            ):
                return await create_event(
                    conn,
                    link,
                    eid,
                    "proposed",
                    {
                        **data,
                        "proposal": proposal,
                        "item": item["id"],
                        "evidence": item["state"],
                        "version": item["version"],
                        "suggestion": cfg["text"],
                    },
                    post=item["post"],
                )
        return await create_event(conn, link, eid, "silent", data)
    if cfg["overlap"] == "skip":
        busy = await conn.scalar(
            select(turns.c.id)
            .join(exchanges, exchanges.c.operation == turns.c.id)
            .where(exchanges.c.link == link["id"], turns.c.state.in_(ACTIVE))
            .limit(1)
        )
        if busy:
            return await create_event(conn, link, eid, "overlap", data)
    return await admit_trigger(conn, core, row, link, eid, cfg["text"], data)


async def due(core, now):
    if not core.cfg.group_automations or not core.cfg.scheduler:
        return
    async with core.store.engine.connect() as conn:
        stmt = select(links).where(
            links.c.kind.in_(["schedule", "watch"]), links.c.state == "active", links.c.due <= now
        )
        if core.cfg.group_owners:
            stmt = stmt.where(links.c.owner.in_(core.cfg.group_owners))
        rows = (await conn.execute(stmt.order_by(links.c.due).limit(50))).mappings().all()
    for old in rows:
        async with core.store.engine.begin() as conn:
            row, link = await locked(conn, old["owner"], old["id"])
            if not live(core.cfg, link, now) or link["due"] > now:
                continue
            spec = link["config"]
            slot = occurrences(spec, now, 1, back=True)[0]
            key = digest([link["id"], slot])
            data = {"slot": slot, "first_due": link["due"], "reason": "scheduled"}
            if not await one(conn, exchanges, id=key):
                if spec["catch_up"] == "skip" and now - slot >= 60:
                    await create_event(conn, link, key, "missed", data)
                else:
                    try:
                        await fire(conn, core, row, link, key, now, data)
                    except HTTPException as e:
                        await create_event(
                            conn, link, key, "blocked", {**data, "error": str(e.detail)[:120]}
                        )
            await conn.execute(
                update(links).filter_by(id=link["id"]).values(due=occurrences(spec, now, 1)[0])
            )


def routes(router, core, worker, viewer, create):
    engine = core.store.engine

    @router.post("/plans/preview")
    async def preview(request: Request, body: Plan):
        viewer(request)
        return {
            "next": occurrences(body.model_dump(), time.time()),
            "scheduler": core.cfg.scheduler,
        }

    @router.post("/rooms/{rid}/plans")
    async def plan(request: Request, rid: str, body: Plan):
        owner = viewer(request, True)
        if not request.state.principal.admin or not core.cfg.group_automations:
            raise HTTPException(403, "automation_disabled")
        spec = body.model_dump(exclude={"revision", "request_id", "member_id", "kind"})
        occurrences(spec, time.time())
        async with engine.begin() as conn:
            row = await room(conn, owner, rid, lock=True)
            if body.source_post and not await one(
                conn, posts, id=body.source_post, room=rid, owner=owner
            ):
                raise HTTPException(404, "post_not_found")
            return await create(conn, row, body, body.kind, spec)

    @router.post("/plans/{lid}/fire")
    async def manual(request: Request, lid: str, body: Fire):
        owner = viewer(request, True)
        if not request.state.principal.admin or not core.cfg.group_automations:
            raise HTTPException(403, "automation_disabled")
        async with engine.begin() as conn:
            row, link = await locked(conn, owner, lid)
            if link["kind"] not in ("schedule", "watch") or not live(core.cfg, link):
                raise HTTPException(409, "link_inactive")
            cid, old = await command(conn, owner, "plan.fire", body, lid)
            if old:
                return old
            if link["version"] != body.version:
                raise HTTPException(409, "link_changed")
            data = {"reason": "event" if body.event_id else "manual", "source": body.event_id}
            eid = digest([lid, "source", body.event_id]) if body.event_id else cid
            if body.source_event:
                from ..records import source_events

                if body.event_id or link["kind"] != "schedule":
                    raise HTTPException(422, "invalid_source")
                source = await one(conn, source_events, owner=owner, id=body.source_event)
                if not source or not await core.store.lock_source_policy(conn, owner, source):
                    raise HTTPException(403, "source_denied")
                # The CSV asset, original run and receipt remain private and unchanged.
                data = {
                    "reason": "source_event",
                    "source": body.source_event,
                    "policy_version": source["policy_version"],
                }
                eid = digest([lid, "source_event", body.source_event])
            previous = await one(conn, exchanges, id=eid)
            if previous:
                result = {k: previous[k] for k in ("id", "post", "operation", "state")}
            else:
                result = await fire(
                    conn,
                    core,
                    row,
                    link,
                    eid,
                    time.time(),
                    data,
                )
            worker.wake.set()
            return await remember(conn, cid, result)

    @router.post("/suggestions/{eid}/{decision}")
    async def decide(request: Request, eid: str, decision: Literal["accept", "dismiss"]):
        owner = viewer(request, True)
        async with engine.begin() as conn:
            e = await one(conn, exchanges, id=eid, owner=owner, kind="watch")
            if not e:
                raise HTTPException(404, "event_missing")
            row, link = await locked(conn, owner, e["link"])
            e = await one(conn, exchanges, id=eid)
            if not live(core.cfg, link) or e["state"] != "proposed":
                raise HTTPException(409, "link_changed")
            task = await one(conn, items, id=e["data"]["item"], owner=owner, room=row["id"])
            if decision == "accept" and (
                not task or task["version"] != e["data"]["version"] or row["config"]["archived"]
            ):
                raise HTTPException(409, "item_changed")
            if decision == "accept":
                from .items import intent
                from .store import emit, uid

                if not core.cfg.group_assignments:
                    raise HTTPException(403, "assignments_disabled")
                iid = uid()
                data = {
                    "goal": e["data"]["suggestion"],
                    "watch_source": eid,
                    "acceptance": "",
                    "files": [],
                    "shared": "",
                    "skill": "",
                    "comments": [],
                    "history": [],
                    "publications": [],
                    "unread": True,
                }
                state = intent(data, None)
                await conn.execute(
                    insert(items).values(
                        id=iid,
                        room=row["id"],
                        post=e["post"],
                        owner=owner,
                        agent=None,
                        state=state,
                        data=data,
                        version=1,
                        updated=time.time(),
                    )
                )
                await emit(conn, row["id"], "item.changed", e["post"], item=iid, state=state)
                await change(conn, e, "accepted_suggestion", created_item=iid)
            else:
                await change(conn, e, "dismissed")
            await record(conn, link, owner, decision)
            return {"ok": True}
