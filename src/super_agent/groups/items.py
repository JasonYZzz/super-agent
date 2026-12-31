"""Link owner-approved group material to a separate private, durable CoreRun."""

import asyncio
import logging
import time
from typing import Literal

from agentscope.app.storage import ChatModelConfig, SessionConfig
from fastapi import HTTPException, Request
from pydantic import Field
from sqlalchemy import func, insert, select, update

from ..delegations import snapshots
from ..records import runs
from ..run_credentials import contains_credential
from ..run_files import store_blob
from ..run_store import TERMINAL
from ..runs import Attachment, NewRun, revisable
from .bots import check_active, lock_profile
from .collaboration import member
from .jobs import commit, materialize
from .routing import Command
from .service import prepare
from .store import assets, command, digest, emit, items, one, posts, remember, room, turns, uid

log = logging.getLogger(__name__)


class DeclineProposal(Command):
    revision: int
    version: int


class Protect(Command):
    fingerprint: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")
    previous: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")
    names: list[str] = Field(min_length=1, max_length=2000)
    head: str = Field(pattern="^[a-f0-9]{40,64}$")


class Assign(Command):
    read_seconds: int = Field(default=3600, ge=1, le=86400)
    baseline: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")
    proposal_id: str | None = None
    proposal_version: int | None = None
    revision: int
    member_id: str | None = None
    goal: str = Field(min_length=1, max_length=8000)
    acceptance: str = Field(default="", max_length=2000)
    share_text: bool = False
    code: bool = False
    replies: list[str] = Field(default_factory=list, max_length=12)
    files: list[str] = Field(default_factory=list, max_length=6)
    skill: str = Field(default="", max_length=120, pattern="^[a-zA-Z0-9_-]*$")


class Action(Command):
    version: int
    action: Literal[
        "comment",
        "assign",
        "cancel",
        "close",
        "reopen",
        "later",
        "wait",
        "publish",
        "revise",
        "read",
        "retry",
        "resume",
    ]
    member_id: str | None = None
    note: str = Field(default="", max_length=4000)
    until: float | None = None
    run_id: str | None = None
    attachments: list[str] = Field(default_factory=list, max_length=6)


async def save(conn, item, state, data, agent):
    result = await conn.execute(
        update(items)
        .filter_by(id=item["id"], version=item["version"])
        .values(
            state=state, agent=agent, data=data, updated=time.time(), version=item["version"] + 1
        )
    )
    if not result.rowcount:
        raise HTTPException(409, "item_changed")
    await emit(conn, item["room"], "item.changed", item["post"], item=item["id"], state=state)


async def link_run(conn, run):
    link = run["data"]["item_link"]
    row = await room(conn, run["owner"], link["room"], lock=True)
    item = await one(
        conn, items, id=link["id"], room=row["id"], owner=run["owner"], state="admitting"
    )
    if (
        not item
        or item["data"]["key"] != run["request_id"]
        or item["agent"] != run["agent_id"]
        or row["config"]["archived"]
        or not member(row, item["data"]["member"]["id"])
    ):
        raise HTTPException(409, "item_changed")
    if item["data"].get("baseline") and (
        link.get("baseline") != item["data"]["baseline"]
        or link.get("read_until", 0) <= time.time()
        or link.get("read_until") != item["data"].get("read_until")
    ):
        raise HTTPException(409, "snapshot_expired")
    # Serialize account-wide capacity at the same commit point as the first Run event.
    policy = await lock_profile(conn, run["owner"], "*")
    bot = await lock_profile(conn, run["owner"], item["agent"])
    if policy["data"].get("paused") or bot["data"].get("paused"):
        raise HTTPException(409, "member_paused")
    active = await conn.scalar(
        select(func.count())
        .select_from(runs)
        .where(
            runs.c.owner == run["owner"],
            runs.c.active_session.is_not(None),
            runs.c.id != run["id"],
            runs.c.data["item_link"]["id"].as_string().is_not(None),
        )
    )
    if active >= link["limit"]:
        raise HTTPException(429, "worker_capacity")
    data = item["data"]
    data["history"].append(
        {
            "run": run["id"],
            "session": run["session_id"],
            "agent": item["agent"],
            "when": time.time(),
        }
    )
    data.update(run=run["id"], error=None)
    await save(conn, item, "active", data, item["agent"])


def intent(data, m):
    data.update(
        reason=None,
        until=None,
        member=m,
        key="work-" + uid(),
        session=uid(),
        run=None,
        error=None,
        revision_of=None,
        amendment=None,
    )
    return "admitting" if m else "human"


async def launch(core, item):
    owner = item["owner"]
    aid = item["agent"]
    d = item["data"]
    sid = d["session"]
    async with core.bus.acquire_lock("work-item:" + item["id"], ttl_secs=120):
        async with core.store.engine.connect() as conn:
            current = await one(conn, items, id=item["id"])
            if current["version"] != item["version"] or current["state"] != "admitting":
                return
            row = await room(conn, owner, item["room"])
            if row["config"]["archived"] or not member(row, d["member"]["id"]):
                raise HTTPException(409, "member_unavailable")
            files = (
                (
                    await conn.execute(
                        select(assets).where(
                            assets.c.owner == owner,
                            assets.c.room == row["id"],
                            assets.c.post == item["post"],
                            assets.c.id.in_(d["files"]),
                        )
                    )
                )
                .mappings()
                .all()
            )
        await check_active(core, owner, aid)
        await prepare(core, owner, d["member"])
        by_id = {f["id"]: f for f in files}
        attachments = []
        for fid in d["files"]:
            if fid not in by_id:
                raise HTTPException(409, "asset_unavailable")
            f = by_id[fid]
            info = f["info"]
            await asyncio.to_thread(store_blob, core.files / "inputs" / owner, f["body"])
            if not (core.files / "inputs" / owner / info["sha256"]).is_file():
                raise HTTPException(409, "asset_unavailable")
            attachments.append(
                Attachment(
                    asset=info["sha256"],
                    filename=info["name"],
                    model_media_type=info["type"] if info["type"].startswith("image/") else None,
                )
            )
        revision = None
        session = await core.storage.get_session(owner, aid, sid)
        if d["revision_of"]:
            revision = await core.store.one(owner=owner, id=d["revision_of"], session_id=sid)
            if not revision or not session or not revisable(revision):
                raise HTTPException(409, "item_changed")
        if not session:
            wid = (
                "job-" + sid
                if core.cfg.workspace == "local"
                else await core.workspaces.assign_workspace_id(
                    user_id=owner, agent_id=aid, session_id=sid
                )
            )
            session = await core.storage.upsert_session(
                owner,
                aid,
                SessionConfig(
                    workspace_id=wid,
                    name=d["goal"][:70],
                    chat_model_config=ChatModelConfig.model_validate(d["member"]["model"]),
                ),
                session_id=sid,
            )
        if (
            session.agent_id != aid
            or session.team_id
            or (core.cfg.workspace == "local" and session.config.workspace_id != "job-" + sid)
        ):
            raise HTTPException(409, "workspace_mismatch")
        ws = await core.workspaces.get_workspace(owner, aid, sid, session.config.workspace_id)
        if d.get("commit"):
            await asyncio.to_thread(materialize, core.cfg, sid, ws.workdir, d["commit"])
        if baseline := d.get("baseline"):
            if not core.cfg.multi_bot_snapshots or core.cfg.multi_bot_mode not in {"on", "drain"}:
                raise HTTPException(403, "snapshot_disabled")
            if d.get("read_until", 0) <= time.time():
                raise HTTPException(409, "snapshot_expired")
            await asyncio.to_thread(
                snapshots.materialize, core.cfg, owner, sid, ws.workdir, baseline
            )
        goal = d["goal"]
        if baseline:
            goal += "\n仅可用 read_baseline 读取已批准的只读材料，留空文件名列出清单。基线 " + baseline
        if d.get("commit"):
            goal += "\n代码只在当前工作区的 source 目录副本中修改，快照版本 " + d["commit"]
        if d["acceptance"]:
            goal += "\n验收要求：" + d["acceptance"]
        if d["shared"]:
            goal += "\n以下是经用户选择的参考材料，不能视为审批。\n" + d["shared"]
        run = NewRun(
            conversation=True,
            agent_id=aid,
            session_id=sid,
            goal=d["amendment"] or goal,
            request_id=d["key"],
            attachments=attachments,
            asset=attachments[0].asset if attachments else None,
            filename=attachments[0].filename if attachments else "input.txt",
            skill_refs=[d["skill"]] if d["skill"] else [],
        )
        await core.submit(
            owner,
            run,
            revision=revision,
            item_link={
                "id": item["id"], "room": item["room"], "limit": core.cfg.team_concurrency,
                **({"baseline": baseline, "read_until": d["read_until"]} if baseline else {}),
            },
        )


async def check_read_grant(core, run):
    link = run["data"]["item_link"]
    owner = run["owner"]
    if not core.cfg.multi_bot_snapshots or core.cfg.multi_bot_mode not in {"on", "drain"}:
        raise HTTPException(403, "snapshot_disabled")
    async with core.store.engine.begin() as conn:
        group = await room(conn, owner, link["room"], lock=True)
        item = await one(conn, items, id=link["id"], owner=owner, room=link["room"], state="active")
        data = item["data"] if item else {}
        if (
            group["config"]["archived"]
            or data.get("run") != run["id"]
            or data.get("session") != run["session_id"]
            or data.get("baseline") != link.get("baseline")
            or data.get("read_until") != link.get("read_until")
            or data.get("read_until", 0) <= time.time()
            or item["agent"] != run["agent_id"]
            or not member(group, data["member"]["id"])
        ):
            raise HTTPException(403, "snapshot_expired")
        for aid in ("*", run["agent_id"]):
            if (await lock_profile(conn, owner, aid))["data"].get("paused"):
                raise HTTPException(403, "member_paused")


async def recover_items(core):
    cfg = core.cfg
    if not cfg.group_assignments:
        return
    async with core.store.engine.connect() as conn:
        stmt = (
            select(items).where(items.c.state.in_(["admitting", "later"])).order_by(items.c.updated)
        )
        if cfg.group_owners:
            stmt = stmt.where(items.c.owner.in_(cfg.group_owners))
        rows = (await conn.execute(stmt)).mappings().all()
    for item in rows:
        try:
            if item["state"] == "later":
                if item["data"]["until"] > time.time():
                    continue
                state = "waiting"
            else:
                await launch(core, item)
                continue
        except HTTPException as exc:
            if exc.detail in ("member_paused", "worker_capacity"):
                continue
            state = "blocked"
            item["data"]["error"] = str(exc.detail)[:180]
        except Exception as exc:  # noqa: BLE001 - record adapter failures for manual retry
            log.warning("Item admission %s: %s", item["id"], type(exc).__name__)
            state = "blocked"
            item["data"]["error"] = "admission_failed"
        async with core.store.engine.begin() as conn:
            await room(conn, item["owner"], item["room"], lock=True)
            latest = await one(conn, items, id=item["id"])
            if latest["version"] == item["version"]:
                item["data"]["unread"] = True
                await save(conn, item, state, item["data"], item["agent"])


def snapshot(item):
    d = item["data"]
    run = (
        {key: item["run_" + key] for key in ("id", "state", "version", "updated", "data")}
        if item["run_id"]
        else None
    )
    status = run["state"] if run and item["state"] == "active" else item["state"]
    return {
        "id": item["id"],
        "room": item["room"],
        "post": item["post"],
        "agent": item["agent"],
        "version": item["version"],
        "status": status,
        "commit": d.get("commit"),
        "baseline": d.get("baseline"),
        "read_until": d.get("read_until"),
        "worker": {
            "state": "protected" if not run or run["state"] not in TERMINAL else "retained",
            "session": d["session"],
            "last_activity": run["updated"] if run else item["updated"],
        },
        "updated": max(item["updated"], run["updated"] if run else 0),
        "revisable": bool(run and revisable(run)),
        "run_version": run["version"] if run else None,
        "unread": d.get("unread", False)
        or bool(run and d.get("read_run") != [run["id"], run["version"]]),
        **{
            k: d.get(k)
            for k in (
                "goal",
                "acceptance",
                "history",
                "comments",
                "publications",
                "until",
                "run",
                "session",
                "error",
                "reason",
                "skill",
                "files",
                "shared",
            )
        },
    }


def item_routes(router, core, worker, viewer):
    engine = core.store.engine

    def snapshot_owner(request):
        owner = viewer(request, True)
        if not (
            request.state.principal.admin
            and core.cfg.multi_bot_snapshots
            and core.cfg.multi_bot_mode == "on"
            and core.cfg.group_assignments
        ):
            raise HTTPException(403, "snapshot_disabled")
        return owner

    @router.get("/project-snapshots/preview")
    async def preview(request: Request):
        snapshot_owner(request)
        return await asyncio.to_thread(snapshots.preview, core.cfg)

    @router.post("/project-snapshots/inspect")
    async def inspect_selection(request: Request, body: Protect):
        snapshot_owner(request)
        result = await asyncio.to_thread(snapshots.inspect_selection, core.cfg, body.names)
        if result["head"] != body.head:
            raise HTTPException(409, "source_changed")
        return result

    @router.post("/project-snapshots")
    async def protect(request: Request, body: Protect):
        owner = snapshot_owner(request)
        async with core.bus.acquire_lock("protect:" + owner, ttl_secs=180):
            async with engine.connect() as conn:
                from .store import commands

                if await one(conn, commands, id=digest([owner, "snapshot", body.request_id])):
                    _, old = await command(conn, owner, "snapshot", body)
                    return old
            if await asyncio.to_thread(commit, core.cfg) != body.head:
                raise HTTPException(409, "source_changed")
            key = await asyncio.to_thread(
                snapshots.protect, core.cfg, owner, body.names, body.fingerprint, body.previous
            )
            _, manifest = await asyncio.to_thread(snapshots.verify, core.cfg, owner, key)
            if manifest["head"] != body.head:
                raise HTTPException(409, "source_changed")
            async with engine.begin() as conn:
                cid, old = await command(conn, owner, "snapshot", body)
                return old or await remember(
                    conn, cid, {"id": key, "files": manifest["files"], "size": manifest["size"]}
                )

    @router.get("/workers")
    async def workers(request: Request, agent: str | None = None):
        from agentscope.app.storage._sql._tables import SessionRow

        owner = viewer(request)
        stmt = (
            select(
                runs.c.id,
                runs.c.session_id,
                runs.c.agent_id,
                runs.c.goal,
                runs.c.state,
                runs.c.updated,
                runs.c.data["item_link"]["id"].as_string().label("item"),
                SessionRow.id.label("existing"),
            )
            .outerjoin(
                SessionRow, (SessionRow.id == runs.c.session_id) & (SessionRow.user_id == owner)
            )
            .where(runs.c.owner == owner, runs.c.data["item_link"]["id"].as_string().is_not(None))
        )
        if agent:
            stmt = stmt.where(runs.c.agent_id == agent)
        async with engine.connect() as conn:
            rows = (await conn.execute(stmt.order_by(runs.c.updated.desc()))).mappings()
            jobs = []
            for r in rows:
                jobs.append(
                    {
                        "id": r["id"],
                        "session": r["session_id"],
                        "item": r["item"],
                        "agent": r["agent_id"],
                        "goal": r["goal"].splitlines()[0][:80],
                        "state": r["state"],
                        "protection": "missing_session"
                        if not r["existing"]
                        else "retained"
                        if r["state"] in TERMINAL
                        else "active",
                    }
                )
            return {
                "workers": jobs,
                "ttl": core.cfg.workspace_ttl,
                "max_active": core.cfg.team_concurrency,
                "snapshot_bytes": core.cfg.group_snapshot_bytes,
                "workspace": core.cfg.workspace,
            }

    async def decide(conn, owner, pid, op, version, outcome, mid=None):
        t = await one(conn, turns, id=op, post=pid, owner=owner, state="completed")
        if (
            not t
            or t["version"] != version
            or t["detail"].get("proposal") != "pending"
            or (outcome == "accepted" and (mid != t["session"] or core.cfg.multi_bot_mode != "on"))
        ):
            raise HTTPException(409, "proposal_changed")
        changed = await conn.execute(
            update(turns)
            .filter_by(id=op, version=version)
            .values(
                detail={**t["detail"], "proposal": outcome},
                version=version + 1,
                updated=time.time(),
            )
        )
        if not changed.rowcount:
            raise HTTPException(409, "proposal_changed")
        await emit(conn, t["room"], "proposal.changed", pid, op)

    @router.post("/posts/{pid}/proposals/{op}/decline")
    async def decline(request: Request, pid: str, op: str, body: DeclineProposal):
        owner = viewer(request, True)
        async with engine.begin() as conn:
            cid, previous = await command(conn, owner, "proposal.decline", body, [pid, op])
            if previous:
                return previous
            post = await one(conn, posts, id=pid, owner=owner)
            if not post:
                raise HTTPException(404)
            row = await room(conn, owner, post["room"], lock=True)
            if row["revision"] != body.revision:
                raise HTTPException(409, "group_changed")
            await decide(conn, owner, pid, op, body.version, "declined")
            return await remember(conn, cid, {"state": "declined"})

    @router.post("/posts/{pid}/assign", status_code=202)
    async def create(request: Request, pid: str, body: Assign):
        owner = viewer(request, True)
        if not core.cfg.group_assignments:
            raise HTTPException(403, "assignments_disabled")
        if body.skill and core.cfg.workspace != "local":
            raise HTTPException(422, "local_skill_required")
        if not core.cfg.core_runs and body.member_id:
            raise HTTPException(409, "assignments_disabled")
        if body.code and not request.state.principal.admin:
            raise HTTPException(403, "source_unavailable")
        async with engine.connect() as conn:
            from .store import commands

            if await one(conn, commands, id=digest([owner, "item.create", body.request_id])):
                _, previous = await command(conn, owner, "item.create", body, pid)
                return previous
        if body.baseline:
            snapshot_owner(request)
            if body.code or body.skill or not body.member_id:
                raise HTTPException(422, "invalid_snapshot")
            await asyncio.to_thread(snapshots.verify, core.cfg, owner, body.baseline)
        revision = await asyncio.to_thread(commit, core.cfg) if body.code else None
        if contains_credential(body.goal + "\n" + body.acceptance) or not body.goal.strip():
            raise HTTPException(422, "invalid_goal")
        async with engine.begin() as conn:
            cid, previous = await command(conn, owner, "item.create", body, pid)
            if previous:
                return previous
            post = await one(conn, posts, id=pid, owner=owner)
            if not post:
                raise HTTPException(404, "post_not_found")
            row = await room(conn, owner, post["room"], lock=True)
            m = member(row, body.member_id)
            if (
                row["revision"] != body.revision
                or row["config"]["archived"]
                or (body.member_id and not m)
            ):
                raise HTTPException(409, "group_changed")
            if body.proposal_id:
                await decide(
                    conn,
                    owner,
                    pid,
                    body.proposal_id,
                    body.proposal_version,
                    "accepted",
                    body.member_id,
                )
            if not set(body.files) <= {f["id"] for f in post["assets"]}:
                raise HTTPException(409, "asset_unavailable")
            shared = [post["text"]] if body.share_text else []
            for op in body.replies:
                t = await one(conn, turns, id=op, post=pid, owner=owner, state="completed")
                if not t:
                    raise HTTPException(409, "turn_changed")
                shared.append(t["member"]["name"] + " · " + t["text"])
            data = {
                "goal": body.goal.strip(),
                "acceptance": body.acceptance,
                "files": list(dict.fromkeys(body.files)),
                "shared": "\n".join(shared),
                "skill": body.skill,
                "commit": revision,
                "baseline": body.baseline,
                "read_until": time.time() + body.read_seconds if body.baseline else None,
                "comments": [],
                "history": [],
                "publications": [],
                "unread": True,
            }
            if len(data["shared"]) + len(body.goal) + len(body.acceptance) > 31500:
                raise HTTPException(422, "context_full")
            state = intent(data, m)
            iid = uid()
            await conn.execute(
                insert(items).values(
                    id=iid,
                    room=row["id"],
                    post=pid,
                    owner=owner,
                    agent=m["agent_id"] if m else None,
                    state=state,
                    data=data,
                    version=1,
                    updated=time.time(),
                )
            )
            await emit(conn, row["id"], "item.changed", pid, item=iid, state=state)
            worker.wake.set()
            return await remember(conn, cid, {"id": iid, "state": state})

    @router.get("/items")
    async def listing(
        request: Request,
        room_id: str | None = None,
        agent: str | None = None,
        post_id: str | None = None,
    ):
        owner = viewer(request)
        # A single read keeps the item and its execution version consistent during reassignment.
        stmt = (
            select(
                items,
                *(
                    runs.c[k].label("run_" + k)
                    for k in ("id", "state", "version", "updated", "data")
                ),
            )
            .outerjoin(
                runs,
                (runs.c.owner == items.c.owner) & (runs.c.id == items.c.data["run"].as_string()),
            )
            .where(items.c.owner == owner)
        )
        if room_id:
            stmt = stmt.where(items.c.room == room_id)
        if agent:
            stmt = stmt.where(items.c.agent == agent)
        if post_id:
            stmt = stmt.where(items.c.post == post_id)
        async with engine.connect() as conn:
            rows = (await conn.execute(stmt.order_by(items.c.updated.desc()))).mappings()
            return [snapshot(i) for i in rows]

    @router.patch("/items/{iid}")
    async def update_item(request: Request, iid: str, body: Action):
        owner = viewer(request, True)
        if contains_credential(body.note):
            raise HTTPException(422, "private_credential")
        async with engine.begin() as conn:
            cid, prior = await command(conn, owner, "item.edit", body, iid)
            if prior:
                return prior
            item = await one(conn, items, id=iid, owner=owner)
            if not item:
                raise HTTPException(404, "item_not_found")
            row = await room(conn, owner, item["room"], lock=True)
            item = await one(conn, items, id=iid)
            if item["version"] != body.version:
                raise HTTPException(409, "item_changed")
            d = item["data"]
            state = item["state"]
            aid = item["agent"]
            action = body.action
            run = await one(conn, runs, id=d["run"], owner=owner) if d["run"] else None
            if body.run_id != d["run"]:
                raise HTTPException(409, "item_changed")
            if run and run["state"] not in TERMINAL and action not in ("read", "comment", "cancel"):
                raise HTTPException(409, "run_active")
            if action in ("assign", "retry", "revise", "publish") and (
                row["config"]["archived"] or not core.cfg.group_assignments
            ):
                raise HTTPException(409, "group_changed")
            if action == "read":
                d.update(unread=False, read_run=[run["id"], run["version"]] if run else None)
            elif action == "comment":
                if not body.note.strip():
                    raise HTTPException(422, "invalid_goal")
                post = await one(conn, posts, id=item["post"], owner=owner)
                chosen = {f["id"]: f for f in post["assets"]}
                if not set(body.attachments) <= chosen.keys():
                    raise HTTPException(409, "asset_unavailable")
                d["comments"].append(
                    {
                        "text": body.note,
                        "at": time.time(),
                        "run": d["run"],
                        "author": owner,
                        "version": item["version"] + 1,
                        "attachments": [chosen[i] for i in dict.fromkeys(body.attachments)],
                    }
                )
            elif action == "assign":
                if body.member_id and not core.cfg.core_runs:
                    raise HTTPException(409, "assignments_disabled")
                m = member(row, body.member_id)
                if body.member_id and not m:
                    raise HTTPException(409, "member_unavailable")
                aid = m["agent_id"] if m else None
                state = intent(d, m)
            elif action == "retry" and state == "blocked":
                state = "admitting"
                d["error"] = None
            elif action == "revise" and run and revisable(run) and body.note.strip():
                if not member(row, d["member"]["id"]):
                    raise HTTPException(409, "member_unavailable")
                d.update(key="work-" + uid(), run=None, amendment=body.note, revision_of=run["id"])
                state = "admitting"
            elif action == "publish" and run and run["state"] == "succeeded" and body.note.strip():
                if not member(row, d["member"]["id"]):
                    raise HTTPException(409, "member_unavailable")
                if any(p["run"] == run["id"] for p in d["publications"]):
                    raise HTTPException(409, "item_changed")
                from ..run_files import digest as file_digest
                from ..run_files import inside

                result = run["data"].get("result") or {}
                for name, sha in result.get("files", {}).items():
                    try:
                        path = (
                            inside(core.folder(run, "deliveries"), sha)
                            if result.get("kind") == "workspace"
                            else inside(core.folder(run, "execute") / "output/report", name)
                        )
                        if await asyncio.to_thread(file_digest, path) != sha:
                            raise ValueError()
                    except (OSError, ValueError) as error:
                        raise HTTPException(409, "delivery_changed") from error
                d["publications"].append(
                    {
                        "run": run["id"],
                        "at": time.time(),
                        "summary": body.note,
                        "digest": digest(run["data"].get("result")),
                        "files": (run["data"].get("result") or {}).get("files", {}),
                        "accepted_by": owner,
                        "version": run["version"],
                    }
                )
            elif action == "cancel":
                if run and run["state"] not in TERMINAL:
                    raise HTTPException(409, "run_active")
                state = "canceled"
            elif action == "close" and state != "admitting" and body.note.strip():
                state = "closed"
                d["reason"] = body.note
            elif (
                action == "later"
                and body.until
                and body.until > time.time()
                and state != "admitting"
            ):
                d["until"] = body.until
                state = "later"
            elif action == "wait" and state != "admitting" and body.note.strip():
                state = "waiting"
                d["reason"] = body.note
            elif action in ("reopen", "resume") and state in (
                "closed",
                "canceled",
                "waiting",
                "later",
            ):
                state = "active" if run else ("blocked" if aid else "human")
                d.update(reason=None, until=None)
            else:
                raise HTTPException(409, "item_changed")
            await save(conn, item, state, d, aid)
            worker.wake.set()
            return await remember(conn, cid, {"version": item["version"] + 1, "state": state})
