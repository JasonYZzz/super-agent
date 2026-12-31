"""Fenced admission, local follow-up suggestions, retention and operational counts."""

import time
from collections import Counter
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Request
from pydantic import Field
from sqlalchemy import func, select, update

from ..groups.routing import Command
from ..groups.store import digest, one
from ..records import insert_once, projects, run_events, runs
from ..run_store import TERMINAL
from .access import add, get, mutation, project, public_object, records, require, save, scope
from .store import attempts, calls, capacity, objects
from .workspace import Revision


async def admit(conn, job):
    tenant = job["tenant"]
    now = time.time()
    await conn.execute(insert_once(capacity, {"tenant": tenant, "seen": now}, conn.dialect.name))
    await conn.execute(update(capacity).filter_by(tenant=tenant).values(seen=now))
    c = objects.c
    # Reuse the JSON key bind parameter so PostgreSQL sees the same grouping expression.
    model = c.data["model"].as_string()
    counts = dict(
        (
            await conn.execute(
                select(model, func.count())
                .where(
                    c.kind == "worker",
                    c.state.in_(["running", "waiting_user"]),
                    c.data["tenant"].as_string() == tenant,
                )
                .group_by(model)
            )
        ).all()
    )
    require(
        sum(counts.values()) < job["limit"] and counts.get(job["model"], 0) < job["model_limit"],
        "worker_capacity",
        429,
    )


class Follow(Command):
    root: str
    subject: str = ""
    timezone: str = Field(max_length=100)
    start: int = Field(default=9, ge=0, le=23)
    end: int = Field(default=18, ge=0, le=24)
    quiet_until: float = 0
    frequency: int = Field(default=3600, ge=60, le=86400)
    max_daily: int = Field(default=3, ge=1, le=24)


class Retention(Command):
    days: int = Field(ge=1, le=3650)
    policy: dict[
        Literal[
            "worker",
            "knowledge",
            "request",
            "task_request",
            "outbound",
            "notice",
            "artifact",
            "baseline",
        ],
        Annotated[int, Field(ge=1, le=3650)],
    ] = Field(default_factory=dict)
    exceptions: list[str] = Field(default_factory=list, max_length=500)
    confirm: str | None = None


def permitted(d, now):
    clock = datetime.fromtimestamp(now, ZoneInfo(d["timezone"]))
    start, end = d["start"], d["end"]
    open_hours = (
        start <= clock.hour < end if start < end else clock.hour >= start or clock.hour < end
    )
    return (
        open_hours
        and now >= d["quiet_until"]
        and now - d.get("last", 0) >= d["frequency"]
        and (d.get("day") != clock.date().isoformat() or d["daily"] < d["max_daily"])
    )


async def pending(conn, p, d, now):
    if d["subject"] != p["owner"]:
        access = await one(
            conn, objects, kind="access", id=d["access"], project=p["id"], state="active"
        )
        if not access or access["data"]["expires"] <= now:
            return []
    row = await one(conn, runs, id=d["root"], owner=p["owner"])
    if not row or row["state"] not in {"running", "waiting_user"}:
        return []
    plan = row["data"].get("collaboration", {})
    out = []
    for step in plan.get("steps", []):
        if step.get("project") != p["id"] or step["state"] in {
            "accepted",
            "revoked",
            "canceled",
            "notified",
        }:
            continue
        grant = await one(conn, objects, id=step["grant"], project=p["id"], state="active")
        if not grant or grant["data"]["expires"] <= now:
            continue
        cause = (
            "approval"
            if step.get("approval_pending")
            else (
                "dependency"
                if step["state"] == "blocked"
                else "evidence"
                if step["state"] in {"insufficient", "decline", "failed"}
                else "overdue"
                if step["deadline"] <= now
                else "due_soon"
                if step["deadline"] <= now + 300
                else None
            )
        )
        if cause:
            out.append(
                {"root": d["root"], "version": plan["version"], "step": step["id"], "cause": cause}
            )
    return out


async def sweep(core, now):
    if not (
        core.cfg.multi_bot_projects
        and core.cfg.multi_bot_operations
        and core.cfg.multi_bot_mode == "on"
    ):
        return
    async with core.store.engine.connect() as conn:
        targets = (
            (
                await conn.execute(
                    select(objects.c.project)
                    .where(
                        ((objects.c.kind == "reminder") & (objects.c.state == "active"))
                        | (
                            (objects.c.kind == "outbound")
                            & (objects.c.state.in_(["claimed", "approved"]))
                        )
                    )
                    .distinct()
                )
            )
            .scalars()
            .all()
        )
    for pid in targets:
        async with core.store.engine.begin() as conn:
            p = await one(conn, projects, id=pid)
            if not p or p["archived"]:
                continue
            p = await project(conn, pid, lock=True)
            for out in await records(conn, p, "outbound"):
                if out["state"] == "claimed" and out["data"]["claimed"] < now - 60:
                    await save(conn, out, "unknown")
                elif out["state"] == "approved" and out["data"]["expires"] <= now:
                    await save(conn, out, "expired")
            for rule in await records(conn, p, "reminder", state="active"):
                d = rule["data"]
                if not permitted(d, now):
                    continue
                for item in await pending(conn, p, d, now):
                    identity = digest([pid, d["subject"], item])
                    if await one(conn, objects, id=identity):
                        continue
                    await add(
                        conn,
                        p,
                        "notice",
                        dict(**item, subject=d["subject"], rule=rule["id"]),
                        "pending",
                        identity,
                    )
                    today = datetime.fromtimestamp(now, ZoneInfo(d["timezone"])).date().isoformat()
                    await save(
                        conn,
                        rule,
                        "active",
                        last=now,
                        day=today,
                        daily=1 + (d.get("daily", 0) if d.get("day") == today else 0),
                    )
                    break


async def candidates(conn, p, body, now):
    candidates = []
    outbound = await records(conn, p, "outbound")
    pending = {
        x["data"]["request"] for x in outbound if x["state"] in {"claimed", "unknown", "approved"}
    }
    handed = await records(conn, p, "handoff")
    deliveries = await records(conn, p, "delivery")
    references = {v["id"] for r in deliveries for v in r["data"].get("proofs", [])}
    batches = await records(conn, p, "baseline")
    used = {r["data"].get("previous") for r in batches if r["state"] == "verified"}
    for kind in ("role", "grant", "worker", "delivery", "handoff"):
        used.update(r["data"].get("baseline") for r in await records(conn, p, kind))
    for kind, states in {
        "worker": {"discarded", "delivered", "canceled", "failed"},
        "knowledge": {"rejected", "revoked", "rolled_back"},
        "request": {"closed", "revoked"},
        "notice": {"dismissed"},
        "task_request": {"revoked"},
        "outbound": {"expired", "delivered", "revoked", "refused"},
        "artifact": {"verified"},
        "baseline": {"verified"},
    }.items():
        before = now - body.policy.get(kind, body.days) * 86400
        for r in await records(conn, p, kind):
            if r["id"] in body.exceptions or r["updated"] > before or r["state"] not in states:
                continue
            if kind == "baseline" and (r["id"] in used or "baseline" not in body.policy):
                continue
            if kind == "artifact":
                wid = r["data"]["worker"]
                w = await get(conn, p, "worker", wid)
                if (
                    r["id"] in references
                    or wid in body.exceptions
                    or w["state"] not in {"discarded", "recycled", "redacted"}
                    or "artifact" not in body.policy
                ):
                    continue
            if kind in {"task_request", "request"}:
                if r["id"] in pending:
                    continue
                if rid := r["data"].get("root"):
                    root = await one(conn, runs, id=rid, owner=p["owner"])
                    if not root or root["state"] not in TERMINAL:
                        continue
            if kind == "worker":
                root = await one(conn, runs, id=r["data"]["root"], owner=p["owner"])
                if (
                    not root
                    or root["state"] not in TERMINAL
                    or (r["state"] not in {"discarded", "delivered"} and r["data"]["overlay"])
                ):
                    continue
                if any(
                    x["data"]["worker"] == r["id"]
                    and x["state"] in {"applying", "pending", "unknown"}
                    for x in handed
                ):
                    continue
            candidates.append(r)
    return candidates


def remove_material(core, p, row, remaining):
    # The retention API never resolves user-supplied filenames. It only removes
    # verified content-addressed blobs in the service's own store.
    import re

    from .artifacts import folder
    from .snapshots import sha

    d = row["data"]
    if row["kind"] == "baseline":
        directory = (
            core.cfg.data_dir.resolve()
            / "project-data"
            / p["id"]
            / "baselines"
            / sha(p["owner"].encode())
            / row["id"]
        )
        require(
            directory.resolve() == directory and re.fullmatch("[a-f0-9]{64}", row["id"]),
            "unsafe_storage",
            409,
        )
        if not directory.exists():
            return
        files = list(directory.iterdir())
        for path in files:
            require(
                path.is_file()
                and not path.is_symlink()
                and (path.name == "manifest" or re.fullmatch("[a-f0-9]{64}", path.name)),
                "unsafe_storage",
                409,
            )
        for path in sorted(files, key=lambda f: f.name == "manifest"):
            path.unlink(missing_ok=True)
        directory.rmdir()
    elif row["kind"] == "artifact":
        if (d["worker"], d["sha256"]) in remaining:
            return
        directory = folder(core, p, d["worker"])
        require(
            directory.resolve() == directory and re.fullmatch("[a-f0-9]{64}", d["sha256"]),
            "unsafe_storage",
            409,
        )
        (directory / d["sha256"]).unlink(missing_ok=True)


async def costs(conn, workers, thresholds):
    amounts = Counter()
    unknown = 0
    seconds = 0.0
    rows = await conn.execute(
        select(calls.c.usage).where(calls.c.child.in_([w["id"] for w in workers]))
    )
    for usage in rows.scalars():
        seconds += usage.get("seconds", 0)
        fee = usage.get("cost")
        if fee:
            amounts[fee["currency"]] += Decimal(fee["amount"])
        else:
            unknown += 1
    return {
        "known_cost": {k: str(v) for k, v in amounts.items()},
        "unpriced_calls": unknown,
        "model_seconds": round(seconds, 3),
        "alerts": [
            k for k, v in amounts.items() if k in thresholds and v >= Decimal(str(thresholds[k]))
        ],
    }


async def durations(conn, ids, now):
    rows = await conn.execute(
        select(run_events.c.run_id, run_events.c.created, run_events.c.state)
        .where(run_events.c.run_id.in_(ids))
        .order_by(run_events.c.run_id, run_events.c.seq)
    )
    totals = Counter()
    last = {}
    for rid, at, state in rows:
        if rid in last:
            when, prior = last[rid]
            totals[prior] += max(0, at - when)
        last[rid] = (at, state)
    for when, state in last.values():
        if state not in TERMINAL:
            totals[state] += max(0, now - when)
    return {k: round(v, 3) for k, v in totals.items() if k not in TERMINAL}


def routes(router, core):
    @router.post("/{pid}/reminders")
    async def follow(pid: str, body: Follow, request: Request):
        require(core.cfg.multi_bot_operations and body.start != body.end)
        try:
            ZoneInfo(body.timezone)
        except (ValueError, ZoneInfoNotFoundError):
            require(False, "invalid_zone", 422)
        async with mutation(core, request, pid, body, "follow") as (conn, p, _, _, old, result):
            if old:
                return old
            row = await one(conn, runs, id=body.root, owner=p["owner"])
            require(
                row
                and any(
                    s.get("project") == pid
                    for s in row["data"].get("collaboration", {}).get("steps", [])
                ),
                "unknown_task",
                404,
            )
            access = None
            if not body.subject:
                body.subject = p["owner"]
            if body.subject != p["owner"]:
                require(core.cfg.multi_bot_sharing)
                access = next(
                    (
                        x
                        for x in await records(conn, p, "access", state="active")
                        if x["data"]["subject"] == body.subject
                        and "dispatch" in x["data"]["rights"]
                        and not x["data"]["resources"]
                    ),
                    None,
                )
                require(access)
            for rule in await records(conn, p, "reminder", state="active"):
                if rule["data"]["root"] == body.root and rule["data"]["subject"] == body.subject:
                    await save(conn, rule, "paused")
            r = await add(
                conn,
                p,
                "reminder",
                dict(
                    **body.model_dump(exclude={"request_id"}),
                    access=access["id"] if access else None,
                ),
                "active",
            )
            result.update(public_object(r))
            return result

    @router.get("/{pid}/notices")
    async def notices(pid: str, request: Request):
        require(core.cfg.multi_bot_operations)
        async with scope(core, request, pid, "view") as (conn, p, actor, _):
            visible = []
            for item in await records(conn, p, "notice", state="pending"):
                d = item["data"]
                if d["subject"] != actor.owner:
                    continue
                rule = await get(conn, p, "reminder", d["rule"])
                if rule["state"] == "active" and any(
                    all(x[k] == d[k] for k in x)
                    for x in await pending(conn, p, rule["data"], time.time())
                ):
                    visible.append(dict(public_object(item), **d))
            return visible

    @router.post("/{pid}/notices/{key}/dismiss")
    async def dismiss(pid: str, key: str, body: Revision, request: Request):
        async with mutation(core, request, pid, body, "dismiss" + key, "view") as (
            conn,
            p,
            actor,
            _,
            old,
            result,
        ):
            if old:
                return old
            item = await get(conn, p, "notice", key, state="pending")
            require(item["data"]["subject"] == actor.owner and body.version == item["version"])
            result.update(public_object(await save(conn, item, "dismissed")))
            return result

    @router.post("/{pid}/reminders/{key}/pause")
    async def pause(pid: str, key: str, body: Revision, request: Request):
        async with mutation(core, request, pid, body, "pause" + key) as (
            conn,
            p,
            _,
            _,
            old,
            result,
        ):
            if old:
                return old
            rule = await get(conn, p, "reminder", key, state="active")
            require(body.version == rule["version"], "stale_version", 409)
            result.update(public_object(await save(conn, rule, "paused")))
            return result

    @router.get("/{pid}/operations")
    async def metrics(pid: str, request: Request, root: str | None = None):
        require(core.cfg.multi_bot_operations)
        async with scope(core, request, pid) as (conn, p, _, _):
            workers = await records(conn, p, "worker")
            roots = {
                r["data"]["root"] for r in await records(conn, p, "grant") if r["data"].get("root")
            }
            if root:
                require(root in roots, "unknown_root", 404)
                roots = {root}
                workers = [w for w in workers if w["data"]["root"] == root]
            grants = [g["id"] for g in await records(conn, p, "grant")]
            active = await conn.execute(
                select(attempts.c.created, attempts.c.lease, attempts.c.state).where(
                    attempts.c.root.in_(roots),
                    attempts.c.owner == p["owner"],
                    attempts.c.payload["work"]["grant"].as_string().in_(grants),
                )
            )
            rows = active.all()
            now = time.time()
            times = [now - created for created, _, state in rows if state == "pending"]
            out = [
                x
                for x in await records(conn, p, "outbound")
                if not root or x["data"]["root"]["id"] == root
            ]
            billing = await costs(conn, workers, core.cfg.multi_bot_cost_alerts)
            states = await durations(conn, roots, now)
            workers_by_id = {w["id"] for w in workers}
            artifacts = [
                x
                for x in await records(conn, p, "artifact", state="verified")
                if not root or x["data"]["worker"] in workers_by_id
            ]
            handoffs = [
                x
                for x in await records(conn, p, "handoff")
                if not root or x["data"]["worker"] in workers_by_id
            ]
            request_ids = {
                x["id"]
                for x in await records(conn, p, "request")
                if not root or x["data"].get("root") == root
            }
            return {
                **billing,
                "tool_seconds": round(sum(w["data"].get("tool_seconds", 0) for w in workers), 3),
                "human_wait_seconds": states.get("waiting_user", 0),
                "root_state_seconds": states,
                "artifact_bytes": sum(x["data"]["bytes"] for x in artifacts),
                "duplicates": sum(
                    x["data"].get("duplicates", 0)
                    for x in await records(conn, p, "inbound")
                    if not root or x["data"]["result"]["id"] in request_ids
                ),
                "unknown": sum(x["state"] == "unknown" for x in [*out, *handoffs]),
                "model_workers": Counter(
                    x["data"]["model"] for x in workers if x["state"] in {"running", "waiting_user"}
                ),
                "workers": Counter(x["state"] for x in workers),
                "roots": sorted(roots),
                "tokens": sum(w["data"].get("tokens") or 0 for w in workers)
                if all(
                    w["data"].get("tokens") is not None and w["data"].get("usage_known", True)
                    for w in workers
                )
                else None,
                "oldest_wait": max(times, default=0),
                "queued": len(times),
                "takeovers": sum(max(0, lease - 1) for _, lease, _ in rows),
                "outbound": Counter(x["state"] for x in out),
                "backlog": sum(x["state"] == "approved" for x in out),
                "overlay_bytes": sum(
                    len(v["text"].encode()) for w in workers for v in w["data"]["overlay"].values()
                ),
            }

    @router.post("/{pid}/retention")
    async def retention(pid: str, body: Retention, request: Request):
        require(core.cfg.multi_bot_operations)
        async with mutation(core, request, pid, body, "retention") as (
            conn,
            p,
            _actor,
            _,
            old,
            result,
        ):
            if old:
                return old
            rows = await candidates(conn, p, body, time.time())
            proposal = [public_object(r) for r in rows]
            fingerprint = digest([pid, body.days, body.policy, body.exceptions, proposal])
            failed = []
            if body.confirm:
                require(body.confirm == fingerprint, "preview_changed", 409)
                selected = {r["id"] for r in rows}
                remaining = {
                    (x["data"]["worker"], x["data"]["sha256"])
                    for x in await records(conn, p, "artifact", state="verified")
                    if x["id"] not in selected
                }
                for r in rows:
                    try:
                        remove_material(core, p, r, remaining)
                    except OSError:
                        failed.append(r["id"])
                        continue
                    await save(
                        conn,
                        r,
                        "redacted",
                        text="",
                        goal="",
                        overlay={},
                        observations=[],
                        proofs=[],
                        responsibility="",
                        name="",
                        environment="",
                        limitations="",
                    )
            result.update(
                id=pid,
                preview=proposal,
                confirmation=fingerprint,
                failed=failed,
                redacted=len(rows) - len(failed) if body.confirm else 0,
            )
            return result
