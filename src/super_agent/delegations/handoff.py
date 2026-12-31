"""Two separate human decisions: accept a worker's evidence, then apply selected files.

Only text replacements are supported. The actual checkout is never a worker's cwd.
"""

import asyncio
import os
import stat
import time
from contextlib import contextmanager
from typing import Literal

from fastapi import HTTPException, Request
from pydantic import Field

from ..groups.routing import Command
from ..groups.store import digest, one
from ..records import runs
from . import snapshots as files
from .access import add, audit, get, mutation, public_object, records, require, save, scope
from .workspace import Revision, changes, config, grant_for, verify_baseline


class Review(Revision):
    action: Literal["accept", "return", "discard", "retain", "recycle", "release"]
    suggest: bool = False
    reason: str = Field(min_length=1, max_length=2000)
    patch: str = Field(pattern="^[0-9a-f]{64}$")


class Select(Revision):
    paths: list[str] = Field(min_length=1, max_length=100)
    patch: str = Field(pattern="^[0-9a-f]{64}$")
    ttl: int = Field(default=900, ge=1, le=3600)


class Reconcile(Revision):
    reason: str = Field(min_length=1, max_length=1000)


class Apply(Command):
    confirmation: str = Field(pattern="^[0-9a-f]{64}$")


@contextmanager
def directory(root, path):
    parts = files.allowed(path)
    fd = os.open(root, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            sub = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = sub
        yield fd, parts[-1]
    finally:
        os.close(fd)


def read_at(fd, name, limit):
    try:
        f = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        return None, None
    with os.fdopen(f, "rb") as stream:
        info = os.fstat(f)
        require(
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= limit,
            "unsafe_target",
            409,
        )
        content = stream.read(limit + 1)
        require(len(content) == info.st_size, "source_changed", 409)
        return files.sha(content), stat.S_IMODE(info.st_mode)


def marker_for(operation, name):
    return ".collab-" + digest([operation, name])[:32]


def replace_checked(cfg, name, change, operation):
    """Move the old file aside and verify it before installing with no-clobber semantics."""
    with directory(cfg.group_code_source, name) as (fd, target):
        marker = marker_for(operation, name)
        current, mode = read_at(fd, target, cfg.group_snapshot_bytes)
        old, prior_mode = read_at(fd, marker, cfg.group_snapshot_bytes)
        if current == change["digest"]:
            if old == change["base"]:
                os.unlink(marker, dir_fd=fd)
            return "already_applied"
        require(
            current == change["base"] and not old or current is None and old == change["base"],
            "source_changed",
            409,
        )
        if not old:
            # The placeholder prevents reuse of an existing backup name.
            guard = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
            os.close(guard)
            try:
                os.replace(target, marker, src_dir_fd=fd, dst_dir_fd=fd)
            except OSError:
                os.unlink(marker, dir_fd=fd)
                raise
        try:
            old, prior_mode = read_at(fd, marker, cfg.group_snapshot_bytes)
            require(
                old == change["base"] and (mode is None or mode == prior_mode),
                "source_changed",
                409,
            )
            temp = marker + ".new"
            f = os.open(
                temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd
            )
            try:
                with os.fdopen(f, "wb") as stream:
                    stream.write(change["text"].encode())
                    stream.flush()
                    os.fchmod(stream.fileno(), prior_mode & 0o777)
                    os.fsync(stream.fileno())
                os.link(temp, target, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            finally:
                os.unlink(temp, dir_fd=fd)
            require(
                read_at(fd, target, cfg.group_snapshot_bytes)[0] == change["digest"],
                "reconciliation_required",
                409,
            )
        except BaseException:
            # Never replace another editor's new version. Retain the old file for reconciliation.
            os.link(marker, target, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            os.unlink(marker, dir_fd=fd)
            raise
        os.unlink(marker, dir_fd=fd)
        return "applied"


def transfer(cfg, p, w, r):
    selected = config(cfg, p)
    manifest = verify_baseline(cfg, p, w["data"]["baseline"])
    require(files.commit(selected) == manifest["head"], "source_changed", 409)
    index = files.inventory(selected)
    overlay = w["data"]["overlay"]
    paths = r["data"]["paths"]
    # Check every input, including role documents, before writing the first
    # selected file. Earlier successful partial handoffs have a new digest.
    for name, entry in manifest["files"].items():
        require(
            all(index.get(name, {}).get(k) == entry.get(k) for k in ("index", "index_mode")),
            "index_changed",
            409,
        )
        raw, mode = files.read(selected.group_code_source, name, selected.group_snapshot_bytes)
        actual = files.sha(raw) if raw is not None else None
        if name in paths and actual is None:
            # Resume only a rename which belongs to this exact operation.
            with directory(selected.group_code_source, name) as (fd, _):
                old, prior_mode = read_at(
                    fd, marker_for(r["id"], name), selected.group_snapshot_bytes
                )
                require(old == entry["work"], "source_changed", 409)
                mode = "100755" if prior_mode & 0o100 else "100644"
        elif name in paths:
            require(actual in {entry["work"], overlay[name]["digest"]}, "source_changed", 409)
        elif name in w["data"]["delivered"]:
            require(actual == overlay[name]["digest"], "source_changed", 409)
        else:
            require(actual == entry.get("work"), "source_changed", 409)
        require(mode == entry.get("work_mode"), "mode_changed", 409)
    return {name: replace_checked(selected, name, overlay[name], r["id"]) for name in paths}


def inspect_transfer(cfg, p, w, r):
    selected = config(cfg, p)
    manifest = verify_baseline(cfg, p, w["data"]["baseline"])
    seen = []
    for name in r["data"]["paths"]:
        try:
            with directory(selected.group_code_source, name) as (fd, target):
                marker = marker_for(r["id"], name)
                for sidecar in (marker, marker + ".new"):
                    require(
                        read_at(fd, sidecar, selected.group_snapshot_bytes)[0] is None,
                        "backup_pending",
                        409,
                    )
                actual, mode = read_at(fd, target, selected.group_snapshot_bytes)
        except OSError as exc:
            raise HTTPException(409, "source_changed") from exc
        change = w["data"]["overlay"][name]
        require(
            actual in {change["base"], change["digest"]}
            and bool(mode & 0o100) == (manifest["files"][name]["work_mode"] == "100755"),
            "source_changed",
            409,
        )
        if actual == change["digest"]:
            seen.append(name)
    return seen


async def check_delivery(conn, core, p, w):
    from .artifacts import load

    d = w["data"]
    delivery = await get(conn, p, "delivery", d["delivery"], state="accepted")
    record = delivery["data"]
    proofs = d.get("proofs", [])
    require(
        record["worker"] == w["id"]
        and record["patch"] == d["patch"] == digest(record["files"])
        and record["report"] == d["report"] == digest(record["report_data"])
        and digest(proofs) == record["proof_digest"] == digest(record["proofs"]),
        "delivery_changed",
        409,
    )
    for ref in proofs:
        await asyncio.to_thread(load, core, p, w["id"], ref)
    require(
        digest(await asyncio.to_thread(changes, core.cfg, p, w)) == d["patch"], "patch_changed", 409
    )


async def authorized(conn, p, w):
    d = w["data"]
    _, grant = await grant_for(conn, p["owner"], d["agent"], d["grant"])
    require(grant["data"]["mode"] == "handoff", "handoff_disabled")
    child = await one(conn, runs, id=w["id"], owner=p["owner"])
    root = await one(conn, runs, id=d["root"], owner=p["owner"])
    require(
        child
        and child["state"] == "succeeded"
        and root
        and root["state"] == "succeeded"
        and any(
            s.get("run_id") == w["id"] and s["state"] == "accepted"
            for s in root["data"]["collaboration"]["steps"]
        ),
        "unverified_delivery",
        409,
    )
    from .store import verify

    step = next(s for s in root["data"]["collaboration"]["steps"] if s.get("run_id") == w["id"])
    await verify(conn, root, step)


def routes(router, core):
    @router.post("/{pid}/workers/{wid}/review")
    async def review(pid: str, wid: str, body: Review, request: Request):
        async with mutation(core, request, pid, body, "worker." + body.action + wid, "approve") as (
            conn,
            p,
            actor,
            _,
            old,
            result,
        ):
            if old:
                return old
            w = await get(conn, p, "worker", wid)
            require(
                w["version"] == body.version
                and w["state"]
                in {
                    "reported",
                    "accepted",
                    "returned",
                    "discarded",
                    "delivered",
                    "retained",
                    "failed",
                    "canceled",
                },
                "worker_busy",
                409,
            )
            d = w["data"]
            await grant_for(conn, p["owner"], d["agent"], d["grant"])
            diff = await asyncio.to_thread(changes, core.cfg, p, w)
            require(digest(diff) == body.patch, "patch_changed", 409)
            require((w["state"] == "retained") == (body.action == "release"), "retained", 409)
            state = {
                "release": d.get("held_state", "reported"),
                "accept": "accepted",
                "return": "returned",
                "retain": "retained",
                "discard": "discarded",
                "recycle": "recycled",
            }[body.action]
            updates = {
                "decision": digest(body.reason),
                "reviewer": actor.owner,
                "patch": body.patch,
            }
            if body.action == "retain":
                updates["held_state"] = w["state"]
            if body.action in {"accept", "return"}:
                require(w["state"] == "reported", "not_reported", 409)
                child = await one(conn, runs, owner=p["owner"], id=wid)
                require(
                    child
                    and child["state"] == "succeeded"
                    and child["data"].get("member_report", {}).get("decision") == "answer",
                    "no_evidence",
                    409,
                )
                require(d["observations"], "no_evidence", 409)
                from .artifacts import load

                proofs = d.get("proofs", [])
                for ref in proofs:
                    await asyncio.to_thread(load, core, p, wid, ref)
                coverage = sorted({x["coverage"] for x in proofs})
                delivery = await add(
                    conn,
                    p,
                    "delivery",
                    {
                        "worker": wid,
                        "root": d["root"],
                        "step": d["step"],
                        "attempt": d["attempt"],
                        "report": d["report"],
                        "agent": d["agent"],
                        "grant": d["grant"],
                        "patch": body.patch,
                        "files": diff,
                        "baseline": d["baseline"],
                        "stage": d["stage"],
                        "coverage": coverage[-1] if coverage else "code_review",
                        "tested": any(c in {"device", "automated", "human"} for c in coverage),
                        "coverage_types": coverage or ["code_review"],
                        "proofs": proofs,
                        "proof_digest": digest(proofs),
                        "report_data": child["data"]["member_report"],
                        "reviewer": actor.owner,
                        "previous": d.get("delivery"),
                        "observations": d["observations"],
                        "recovery": d.get("recovery"),
                        "reason": digest(body.reason),
                    },
                    state,
                )
                result["delivery"] = updates["delivery"] = delivery["id"]
                if body.suggest:
                    from .sharing import suggest

                    require(core.cfg.multi_bot_knowledge)
                    result["suggestion"] = await suggest(conn, p, delivery, actor, body.reason)
            if body.action in {"recycle", "discard", "retain"}:
                for claim in await records(conn, p, "handoff"):
                    if claim["data"]["worker"] != wid:
                        continue
                    if claim["state"] == "pending" and claim["data"]["expires"] <= time.time():
                        await save(conn, claim, "expired")
                    else:
                        require(
                            claim["state"] not in {"pending", "applying", "unknown"},
                            "handoff_pending",
                            409,
                        )
            if body.action in {"recycle", "discard"}:
                root = await one(conn, runs, id=d["root"], owner=p["owner"])
                require(
                    root and root["state"] in {"succeeded", "failed", "canceled"},
                    "root_active",
                    409,
                )
                if body.action == "recycle":
                    require(
                        w["state"] != "retained"
                        and (
                            not diff
                            or w["state"] == "discarded"
                            or set(d["delivered"]) == set(d["overlay"])
                        ),
                        "undelivered_changes",
                        409,
                    )
                    updates["overlay"] = {}
            result.update(public_object(await save(conn, w, state, **updates)))
            return result

    @router.post("/{pid}/workers/{wid}/handoff")
    async def prepare(pid: str, wid: str, request: Request, body: Select):
        async with mutation(core, request, pid, body, "handoff.prepare" + wid) as (
            conn,
            p,
            actor,
            _,
            old,
            result,
        ):
            require(actor.admin and core.cfg.multi_bot_handoff)
            if old:
                return old
            w = await get(conn, p, "worker", wid, state="accepted")
            await authorized(conn, p, w)
            require(
                body.version == w["version"] and body.patch == w["data"]["patch"],
                "approval_changed",
                409,
            )
            await check_delivery(conn, core, p, w)
            paths = sorted(set(body.paths))
            require(set(paths) <= set(w["data"]["overlay"]) - set(w["data"]["delivered"]))
            for existing in await records(conn, p, "handoff"):
                if existing["state"] not in {"pending", "applying", "unknown"}:
                    continue
                if existing["state"] == "pending" and existing["data"]["expires"] <= time.time():
                    await save(conn, existing, "expired")
                    continue
                require(
                    existing["data"]["worker"] != wid
                    and not set(existing["data"]["paths"]) & set(paths),
                    "file_claimed",
                    409,
                )
            info = {
                "worker": wid,
                "version": body.version,
                "patch": body.patch,
                "paths": paths,
                "expires": time.time() + body.ttl,
                "baseline": w["data"]["baseline"],
            }
            r = await add(conn, p, "handoff", info)
            result.update(info, confirmation=digest([r["id"], info]), worker_version=body.version)
            result.update(public_object(r))
            return result

    @router.post("/{pid}/handoffs/{key}/reconcile")
    async def reconcile(pid: str, key: str, request: Request, body: Reconcile):
        # A stale approval cannot authorize another write. Match the actual
        # files against the frozen patch, including after a lost response.
        async with mutation(core, request, pid, body, "handoff.reconcile" + key, drain=True) as (
            conn,
            p,
            actor,
            _,
            old,
            result,
        ):
            require(actor.admin and core.cfg.multi_bot_handoff)
            if old:
                return old
            r = await get(conn, p, "handoff", key)
            require(
                r["version"] == body.version and r["state"] in {"pending", "applying", "unknown"},
                "handoff_changed",
                409,
            )
            info = r["data"]
            state = "withdrawn"
            seen = []
            if r["state"] != "pending":
                w = await get(conn, p, "worker", info["worker"], state="accepted")
                require(
                    w["version"] == info["version"] and w["data"]["patch"] == info["patch"],
                    "approval_changed",
                    409,
                )
                await check_delivery(conn, core, p, w)
                seen = await asyncio.to_thread(inspect_transfer, core.cfg, p, w, r)
                if seen:
                    state = "delivered" if seen == info["paths"] else "partial"
                    sent = sorted(set(w["data"]["delivered"]) | set(seen))
                    await save(
                        conn,
                        w,
                        "delivered" if set(sent) == set(w["data"]["overlay"]) else "accepted",
                        delivered=sent,
                    )
            updated = await save(
                conn, r, state, outcome={"matched": seen, "reason": digest(body.reason)}
            )
            result.update(public_object(updated), matched=seen)
            return result

    @router.post("/{pid}/handoffs/{key}/apply")
    async def apply(pid: str, key: str, request: Request, body: Apply):
        async with scope(core, request, pid, write=True) as (conn, p, actor, _):
            require(actor.admin and core.cfg.multi_bot_handoff)
            r = await get(conn, p, "handoff", key)
            info = r["data"]
            require(
                body.confirmation
                == digest([key, {k: v for k, v in info.items() if k not in {"outcome", "started"}}])
            )
            if r["state"] == "delivered":
                return public_object(r)
            require(
                r["state"] in {"pending", "applying", "unknown"} and time.time() < info["expires"],
                "approval_expired",
                409,
            )
            w = await get(conn, p, "worker", info["worker"], state="accepted")
            await authorized(conn, p, w)
            require(w["version"] == info["version"], "approval_changed", 409)
            if r["state"] == "pending":
                r = await save(conn, r, "applying", started=time.time())
                await audit(conn, p, actor.owner, "handoff.approve", r)
        async with scope(core, request, pid, write=True) as (conn, p, actor, _):
            r = await get(conn, p, "handoff", key)
            if r["state"] == "delivered":
                return public_object(r)
            require(
                r["state"] in {"applying", "unknown"} and time.time() < info["expires"],
                "approval_expired",
                409,
            )
            w = await get(conn, p, "worker", info["worker"], state="accepted")
            await authorized(conn, p, w)
            require(
                w["version"] == info["version"] and w["data"]["patch"] == info["patch"],
                "approval_changed",
                409,
            )
            await check_delivery(conn, core, p, w)
            try:
                outcome = await asyncio.to_thread(transfer, core.cfg, p, w, r)
            except (OSError, HTTPException) as exc:
                r = await save(conn, r, "unknown", outcome=getattr(exc, "detail", "io_error"))
                await audit(conn, p, actor.owner, "handoff.reconcile", r)
            else:
                r = await save(conn, r, "delivered", outcome=outcome)
                sent = sorted(set(w["data"]["delivered"]) | set(info["paths"]))
                await save(
                    conn,
                    w,
                    "delivered" if set(sent) == set(w["data"]["overlay"]) else "accepted",
                    delivered=sent,
                )
                await audit(conn, p, actor.owner, "handoff.delivered", r)
        if r["state"] == "unknown":
            raise HTTPException(409, "reconciliation_required")
        return public_object(r)
