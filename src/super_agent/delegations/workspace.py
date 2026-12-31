"""Bound project grants. Workers only see verified baseline blobs and their own overlay."""

import asyncio
import difflib
import time
from pathlib import Path
from typing import Literal

from fastapi import Request
from pydantic import Field

from ..groups.routing import Command
from ..groups.store import digest, one
from ..projects import local_projects
from ..records import runs
from ..run_store import TERMINAL
from . import snapshots as files
from .access import add, audit, get, mutation, project, public_object, records, require, save, scope
from .store import objects


class Selection(Command):
    names: list[str] = Field(min_length=1, max_length=2000)
    fingerprint: str | None = None
    previous: str | None = None


class Upload(Command):
    files: dict[str, str] = Field(min_length=1, max_length=100)


class Grant(Command):
    initiated_by: str | None = None
    task_request: str | None = None
    role_id: str | None = None
    baseline: str
    agent_id: str
    paths: list[str] = Field(min_length=1, max_length=2000)
    mode: Literal["read", "isolated", "handoff"] = "read"
    ttl: int = Field(default=3600, ge=1, le=86400)
    goal: str = Field(min_length=1, max_length=8000)


class Revision(Command):
    version: int = Field(ge=1)


def config(cfg, p):
    require(cfg.multi_bot_snapshots and cfg.multi_bot_projects)
    # A legacy room and a project can bind the same checkout. Keep their blob
    # stores separate so a project retention sweep cannot remove room evidence.
    cfg = cfg.model_copy(update={"data_dir": cfg.data_dir / "project-data" / p["id"]})
    if not p["root"] and not local_projects(cfg):
        return cfg.model_copy(update={"group_code_source": None})
    require(local_projects(cfg))
    require(p["root"], "project_unavailable", 409)
    path = Path(p["root"])
    require(
        path.is_dir() and not path.is_symlink() and path.resolve() == path, "project_changed", 409
    )
    return cfg.model_copy(update={"group_code_source": path})


def verify_baseline(cfg, p, baseline, *, live=False):
    selected = config(cfg, p)
    _, manifest = files.verify(
        selected, p["owner"], baseline, managed=None if p["root"] else p["id"]
    )
    if live and p["root"]:
        current = files.capture(selected, list(manifest["files"]))
        require(
            current == {k: v for k, v in manifest.items() if k != "reused"}, "source_changed", 409
        )
    return manifest


async def grant_for(conn, owner, aid, key, *, lock=False):
    row = await one(conn, objects, id=key, owner=owner, kind="grant")
    require(row, "grant_missing", 403)
    p = await project(conn, row["project"], owner, lock=lock)
    g = await get(conn, p, "grant", key, state="active")
    d = g["data"]
    require(d["agent"] == aid and d["expires"] > time.time(), "grant_revoked")
    if d.get("initiated_by"):
        access = await get(conn, p, "access", d["initiated_by"], state="active")
        require(
            access["data"]["expires"] > time.time()
            and "dispatch" in access["data"]["rights"]
            and aid in access["data"]["bots"],
            "access_revoked",
        )
    return p, g


async def bind(conn, row, step):
    p, g = await grant_for(conn, row["owner"], step["agent_id"], step["grant"], lock=True)
    data = g["data"]
    require(
        data["goal"] == digest(step["goal"])
        and (not data.get("step") or data["step"] == step["id"]),
        "grant_scope_mismatch",
    )
    if step["stage"] == "protect":
        require(data["mode"] == "read", "protection_read_only")
    require(step["stage"] != "write" or data["mode"] != "read", "read_only")
    require(not data.get("root") or data["root"] == row["id"], "grant_in_use", 409)
    if not data.get("step"):
        await save(conn, g, "active", step=step["id"], root=row["id"])
        if data.get("task_request"):
            task = await get(conn, p, "task_request", data["task_request"], state="authorized")
            await save(conn, task, "scheduled", root=row["id"], step=step["id"])
    step.update(
        project=p["id"],
        baseline=data["baseline"],
        expires=data["expires"],
        access=data["mode"],
        paths=data["paths"],
        temporary=True,
    )
    if data.get("role"):
        role = (await get(conn, p, "role", data["role"], state="ready"))["data"]
        if role.get("cli"):
            require(data["mode"] == "read", "runtime_read_only")
            step.update(runtime=role["runtime"], model=role["model"], context_owner="native")
    step["requires_approval"] = True


async def link_worker(conn, child, step):
    p, g = await grant_for(conn, child["owner"], child["agent_id"], step["grant"], lock=True)
    require(g["data"].get("step") == step["id"] and step.get("approval"), "approval_required")
    job = child["data"].get("project_job")
    require(job and job["grant"] == g["id"] and job["stage"] == step["stage"])
    from .operations import admit

    await admit(conn, job)
    await add(
        conn,
        p,
        "worker",
        dict(
            **job,
            agent=child["agent_id"],
            root=g["data"]["root"],
            baseline=step["baseline"],
            step=step["id"],
            attempt=step["attempt"],
            overlay={},
            expires=step["expires"],
            approval=step["approval"],
            observations=[],
            delivered=[],
        ),
        "running",
        child["id"],
    )
    await audit(
        conn, p, p["owner"], "worker.start", child, agent=child["agent_id"], root=g["data"]["root"]
    )


async def finish_worker(conn, row, state, data):
    if not data.get("project_job"):
        return
    r = await one(conn, objects, id=row["id"], owner=row["owner"], kind="worker")
    if not r or r["state"] not in {"running", "waiting_user", "waiting_reconciliation"}:
        return
    final = "reported" if state == "succeeded" else state
    await save(conn, r, final, report=digest(data.get("member_report")), tokens=data.get("tokens"))
    if state in TERMINAL:
        grant = await one(conn, objects, id=r["data"]["grant"], kind="grant")
        if grant and grant["data"].get("task_request"):
            task = await one(conn, objects, id=grant["data"]["task_request"], kind="task_request")
            if task and task["state"] == "scheduled":
                await save(conn, task, final)


async def authorize_worker(conn, core, child, write=False):
    cfg = core.cfg
    require(cfg.multi_bot_mode in ({"on"} if write else {"on", "drain"}))
    p, g = await grant_for(
        conn, child["owner"], child["agent_id"], child["data"]["project_job"]["grant"], lock=True
    )
    w = await get(conn, p, "worker", child["id"], state="running")
    root = await one(conn, runs, id=w["data"]["root"], owner=p["owner"])
    current = await one(conn, runs, id=child["id"], owner=p["owner"])
    require(
        root
        and root["state"] in {"running", "waiting_user"}
        and current
        and current["state"] == "running"
    )
    step = next(
        (s for s in root["data"]["collaboration"]["steps"] if s["id"] == w["data"]["step"]), None
    )
    require(
        step
        and step.get("approval") == w["data"]["approval"]
        and step["attempt"] == w["data"]["attempt"]
    )
    from .store import verify

    await verify(conn, root, step)
    if write:
        require(
            w["data"]["stage"] == "write" and g["data"]["mode"] in {"isolated", "handoff"},
            "read_only",
        )
    return p, g, w


async def use(core, child, path="", offset=0, text=None):
    started = time.monotonic()
    async with core.store.engine.begin() as conn:
        p, g, w = await authorize_worker(conn, core, child, text is not None)
        d = g["data"]
        selected = config(core.cfg, p)
        require(not path or path in d["paths"], "outside_selection")
        overlay = w["data"]["overlay"]
        if not path:
            require(text is None)
            return {"paths": d["paths"][offset : offset + 50], "count": len(d["paths"])}
        source = await asyncio.to_thread(
            files.excerpt,
            selected,
            p["owner"],
            d["baseline"],
            path,
            offset,
            managed=None if p["root"] else p["id"],
        )
        if text is not None:
            require(not source["binary"] and len(text.encode()) <= 256000, "unsupported_edit", 422)
            overlay = {
                **overlay,
                path: {"text": text, "digest": files.sha(text.encode()), "base": source["sha256"]},
            }
            require(
                sum(len(x["text"].encode()) for x in overlay.values())
                <= min(2**20, selected.group_snapshot_bytes),
                "quota_exceeded",
                409,
            )
            result = {"path": path, "digest": overlay[path]["digest"], "isolated": True}
        elif path in overlay:
            edit = overlay[path]
            result = {
                "text": edit["text"][offset : offset + 8000],
                "sha256": edit["digest"],
                "offset": offset,
            }
        else:
            result = source
        require(d["expires"] > time.time(), "grant_expired")
        history = w["data"]["observations"]
        await save(
            conn,
            w,
            "running",
            overlay=overlay,
            tool_seconds=w["data"].get("tool_seconds", 0) + time.monotonic() - started,
            observations=[
                *history[-199:],
                {
                    "at": time.time(),
                    "path": path,
                    "operation": "edit" if text is not None else "read",
                    "digest": digest(result),
                },
            ],
        )
        return result


def changes(cfg, p, worker):
    data = worker["data"]
    selected = config(cfg, p)
    base, manifest = files.verify(
        selected, p["owner"], data["baseline"], managed=None if p["root"] else p["id"]
    )
    result = []
    for name, value in data["overlay"].items():
        ref = manifest["files"][name]["work"]
        original, _ = files.read(
            files.location(base, manifest, ref), ref, selected.group_snapshot_bytes
        )
        require(
            files.sha(original) == ref == value["base"]
            and files.sha(value["text"].encode()) == value["digest"],
            "patch_changed",
            409,
        )
        patch = difflib.unified_diff(
            original.decode().splitlines(True),
            value["text"].splitlines(True),
            fromfile="a/" + name,
            tofile="b/" + name,
        )
        result.append(
            {
                "path": name,
                "before": ref,
                "after": value["digest"],
                "patch": "".join(
                    line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
                    for line in patch
                ),
            }
        )
    return result


def routes(router, core):
    @router.get("/{pid}/desk")
    async def desk(pid: str, request: Request):
        async with scope(core, request, pid) as (conn, p, _, _):
            result = {}
            for kind in ("baseline", "grant", "handoff", "access", "reminder"):
                result[kind] = []
                for r in await records(conn, p, kind):
                    if r["state"] == "redacted":
                        continue
                    d = {
                        k: v
                        for k, v in r["data"].items()
                        if k not in {"tenant", "outcome", "started"}
                    }
                    if kind == "handoff":
                        d["confirmation"] = digest([r["id"], d])
                        d["worker_version"] = d.pop("version")
                        d["expired"] = d["expires"] <= time.time()
                    result[kind].append(dict(public_object(r), **d))
            return result

    @router.post("/{pid}/materials")
    async def upload(pid: str, body: Upload, request: Request):
        async with mutation(core, request, pid, body, "upload") as (conn, p, actor, _, old, result):
            require(
                not p["root"]
                and actor.tenant
                and core.cfg.multi_bot_sharing
                and not local_projects(core.cfg)
            )
            if old:
                return old
            key, manifest = await asyncio.to_thread(
                files.protect_upload, config(core.cfg, p), p["owner"], pid, body.files
            )
            r = await one(conn, objects, kind="baseline", id=key, project=pid)
            if r and r["state"] == "redacted":
                r = await save(conn, r, "verified")
            if not r:
                r = await add(
                    conn,
                    p,
                    "baseline",
                    {
                        "paths": sorted(body.files),
                        "head": manifest["head"],
                        "bytes": manifest["size"],
                        "managed": True,
                    },
                    "verified",
                    key,
                )
            result.update(public_object(r), **r["data"])
            return result

    @router.get("/{pid}/inventory")
    async def inventory(pid: str, request: Request):
        async with scope(core, request, pid) as (_, p, actor, _):
            require(actor.admin)
            return await asyncio.to_thread(files.preview, config(core.cfg, p))

    @router.post("/{pid}/inspect")
    async def inspect(pid: str, request: Request, body: Selection):
        async with scope(core, request, pid) as (_, p, actor, _):
            require(actor.admin)
            return await asyncio.to_thread(files.inspect_selection, config(core.cfg, p), body.names)

    @router.post("/{pid}/baselines")
    async def protect(pid: str, request: Request, body: Selection):
        async with mutation(core, request, pid, body, "protect") as (
            conn,
            p,
            actor,
            _,
            old,
            result,
        ):
            require(actor.admin and body.fingerprint, "inspection_required", 409)
            if old:
                return old
            if body.previous:
                await get(conn, p, "baseline", body.previous, state="verified")
            cfg = config(core.cfg, p)
            key = await asyncio.to_thread(
                files.protect, cfg, p["owner"], body.names, body.fingerprint, body.previous
            )
            manifest = await asyncio.to_thread(verify_baseline, core.cfg, p, key, live=True)
            existing = await one(conn, objects, id=key, kind="baseline")
            if existing:
                require(existing["project"] == pid and existing["owner"] == p["owner"])
                r = (
                    await save(conn, existing, "verified")
                    if existing["state"] == "redacted"
                    else existing
                )
            else:
                r = await add(
                    conn,
                    p,
                    "baseline",
                    {
                        "head": manifest["head"],
                        "paths": sorted(body.names),
                        "bytes": manifest["size"],
                        "exclusion": "not_selected_or_restricted",
                        "previous": body.previous,
                    },
                    "verified",
                    key,
                )
            result.update(public_object(r), **r["data"])
            return result

    @router.post("/{pid}/grants")
    async def grant(pid: str, request: Request, body: Grant):
        from ..groups.bots import check_active, owned

        actor = request.state.principal
        require(actor.admin or (actor.tenant and core.cfg.multi_bot_sharing))
        await owned(core, actor.owner, body.agent_id)
        await check_active(core, actor.owner, body.agent_id)
        async with mutation(core, request, pid, body, "grant") as (conn, p, actor, _, old, result):
            if old:
                return old
            baseline = await get(conn, p, "baseline", body.baseline, state="verified")
            require(
                set(body.paths) <= set(baseline["data"]["paths"])
                and len(set(body.paths)) == len(body.paths)
            )
            require(not p["root"] or actor.admin)
            require(
                body.mode != "handoff" or (p["root"] and core.cfg.multi_bot_handoff and actor.admin)
            )
            require(bool(body.task_request) == bool(body.initiated_by), "task_request_required")
            if body.initiated_by:
                requested = await get(conn, p, "task_request", body.task_request, state="pending")
                require(
                    requested["data"]["access"] == body.initiated_by
                    and requested["data"]["agent"] == body.agent_id
                    and requested["data"]["goal"].strip() == body.goal.strip(),
                    "request_mismatch",
                )
                await save(conn, requested, "authorized")
                require(core.cfg.multi_bot_sharing and body.mode == "read")
                invitation = await get(conn, p, "access", body.initiated_by, state="active")
                acl = invitation["data"]
                require(
                    acl["expires"] > time.time()
                    and "dispatch" in acl["rights"]
                    and body.agent_id in acl.get("bots", [])
                )
                require(not acl["resources"] or body.baseline in acl["resources"])
            if body.role_id:
                role = await get(conn, p, "role", body.role_id, state="ready")
                require(
                    role["data"]["agent"] == body.agent_id
                    and role["data"]["baseline"] == body.baseline,
                    "role_mismatch",
                )
            await asyncio.to_thread(verify_baseline, core.cfg, p, body.baseline, live=True)
            r = await add(
                conn,
                p,
                "grant",
                {
                    "agent": body.agent_id,
                    "initiated_by": body.initiated_by,
                    "task_request": body.task_request,
                    "tenant": actor.tenant or actor.owner,
                    "role": body.role_id,
                    "baseline": body.baseline,
                    "paths": sorted(body.paths),
                    "mode": body.mode,
                    "goal": digest(body.goal.strip()),
                    "expires": time.time() + body.ttl,
                },
                "active",
            )
            result.update(public_object(r), **r["data"])
            return result

    @router.post("/{pid}/grants/{key}/revoke")
    async def revoke(pid: str, key: str, request: Request, body: Revision):
        async with mutation(core, request, pid, body, "revoke:" + key, drain=True) as (
            conn,
            p,
            _actor,
            _,
            old,
            result,
        ):
            if old:
                return old
            r = await get(conn, p, "grant", key, state="active")
            require(r["version"] == body.version, "grant_changed", 409)
            result.update(public_object(await save(conn, r, "revoked")))
            return result

    @router.get("/{pid}/workers")
    async def workers(pid: str, request: Request):
        async with scope(core, request, pid) as (conn, p, _, _):
            from .sharing import knowledge

            output = []
            for w in await records(conn, p, "worker"):
                if w["state"] == "redacted":
                    continue
                d = w["data"]
                refs = await knowledge(conn, p, d["agent"]) if core.cfg.multi_bot_knowledge else []
                changed = [[n["id"], n["version"]] for n in refs] != d.get("decisions", [])
                output.append(
                    dict(
                        public_object(w),
                        knowledge_changed=changed,
                        **{
                            k: v
                            for k, v in w["data"].items()
                            if k not in {"overlay", "tenant", "limit", "model_limit"}
                        },
                        changed=list(w["data"]["overlay"]),
                    )
                )
            return output

    @router.get("/{pid}/workers/{wid}/patch")
    async def patch(pid: str, wid: str, request: Request):
        async with scope(core, request, pid) as (conn, p, _, _):
            w = await get(conn, p, "worker", wid)
            await grant_for(conn, p["owner"], w["data"]["agent"], w["data"]["grant"])
            diff = await asyncio.to_thread(changes, core.cfg, p, w)
            return dict(public_object(w), files=diff, digest=digest(diff))
