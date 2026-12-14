"""Owner-scoped projects. File tools use a per-request view, never a shared mutable cwd."""

import asyncio
import hashlib
import os
import tempfile
import time
from copy import copy
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from agentscope.app.message_bus import MessageBusKeys
from agentscope.app.storage._sql._tables import AgentRow, SessionRow
from agentscope.workspace import LocalWorkspace
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import IntegrityError

from .folder_picker import choose_folder
from .records import project_sessions as links
from .records import projects, receipt, report_labels, reports, runs
from .run_files import MAX_PACKAGE, delivery_path

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class ProjectInput(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None
    root: str | None = Field(default=None, max_length=4096)
    notes: str = Field(default="", max_length=3000)


class ProjectEdit(BaseModel):
    name: Name | None = None
    notes: str | None = Field(default=None, max_length=3000)
    archived: bool | None = None


class SaveOutput(BaseModel):
    session_id: str
    agent_id: str
    path: str
    run_id: str | None = None


def save_copy(root, data, name, suffix):
    if directory(root) != root:
        raise ValueError("Project moved")
    stem = "".join(c for c in name if c.isalnum() or c in " -_").strip()[:48] or "Report"
    if not suffix[1:].isalnum() or len(suffix) > 12:
        raise ValueError("Unknown format")
    # Publish a new, complete file, never replace an existing file or follow its link.
    with tempfile.NamedTemporaryFile(dir=root) as temp:
        temp.write(data)
        temp.flush()
        for i in range(100):
            filename = stem + (f" ({i})" if i else "") + suffix
            try:
                os.link(temp.name, Path(root) / filename)
                return filename
            except FileExistsError:
                continue
    raise ValueError("Too many copies")


class Membership(BaseModel):
    agent_id: str
    project_id: str | None


def local_projects(cfg):
    return cfg.workspace == "local" and cfg.environment == "local" and not cfg.oidc_issuer


def directory(raw):
    try:
        path = Path(raw).expanduser()
        if path.is_absolute():
            path = path.resolve(strict=True)
            if path.is_dir() and path.parent != path and path != Path.home():
                return str(path)
    except (OSError, ValueError, RuntimeError):
        pass
    raise HTTPException(422, "请选择存在的具体项目目录，不能使用根目录或主目录")


async def project_workspace(engine, ws, owner, session_id):
    async with engine.connect() as conn:
        row = (
            (
                await conn.execute(
                    select(projects)
                    .join(links)
                    .where(links.c.session_id == session_id, projects.c.owner == owner)
                )
            )
            .mappings()
            .first()
        )
    if not row:
        return ws
    view = copy(ws)
    view.project = row
    if row["root"]:
        # Never initialize project folders as AgentScope workspaces: their .mcp and
        # skills/ are untrusted project data. Keep offloading and receipts on ws.
        if not isinstance(ws, LocalWorkspace):
            raise RuntimeError("The project requires a local workspace")
        tools = LocalWorkspace(workdir=row["root"])

        async def list_tools():
            return await execution(view).list_tools()

        view.list_tools = list_tools
        view.execution = tools
    return view


def execution(ws):
    tools = getattr(ws, "execution", None)
    if tools is None:
        return ws
    if directory(tools.workdir) != tools.workdir:
        raise HTTPException(409, "项目目录已变化，请重新选择")
    return tools


def project_routes(core):
    router = APIRouter(prefix="/projects", tags=["projects"])
    engine = core.store.engine
    local = local_projects(core.cfg)
    picker = asyncio.Lock()

    @router.post("/choose-folder")
    async def pick_folder(request: Request):
        if not local or not request.state.principal.admin:
            raise HTTPException(403, "只有本机单用户服务支持选择本地目录")
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            raise HTTPException(415, "Expected JSON")
        if picker.locked():
            raise HTTPException(409, "请先完成已打开的目录选择")
        async with picker:
            selected = await asyncio.to_thread(choose_folder)
        return {"root": await asyncio.to_thread(directory, selected) if selected else None}

    @router.get("")
    async def index(request: Request):
        owner = request.state.principal.owner
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    select(projects)
                    .where(projects.c.owner == owner)
                    .order_by(projects.c.updated.desc())
                )
            ).mappings()
            result = {p["id"]: dict(p, sessions=[]) for p in rows}
            for p in result.values():
                del p["owner"]
            sessions = await conn.execute(
                select(
                    links.c.project_id,
                    SessionRow.id,
                    SessionRow.agent_id,
                    SessionRow.payload["config"]["name"].as_string().label("title"),
                    AgentRow.payload["data"]["name"].as_string().label("agent"),
                )
                .join_from(links, SessionRow, SessionRow.id == links.c.session_id)
                .join(AgentRow, AgentRow.id == SessionRow.agent_id)
                .where(SessionRow.user_id == owner, links.c.project_id.in_(result.keys()))
                .order_by(SessionRow.updated_at.desc())
            )
            for s in sessions.mappings():
                result[s["project_id"]]["sessions"].append(dict(s))
        return list(result.values())

    @router.post("")
    async def create(request: Request, body: ProjectInput):
        owner = request.state.principal.owner
        pid = uuid4().hex
        root = None
        if body.root:
            if not local:
                raise HTTPException(403, "只有本机单用户服务支持绑定本地目录")
            root = await asyncio.to_thread(directory, body.root)
        name = body.name or (Path(root).name.strip()[:100] if root else "")
        if not name:
            raise HTTPException(422, "请选择文件夹或填写项目名称")
        if not root and local:
            path = core.cfg.data_dir.resolve() / "projects" / pid
            await asyncio.to_thread(path.mkdir, parents=True, mode=0o700)
            root = str(path)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    insert(projects).values(
                        id=pid,
                        owner=owner,
                        name=name,
                        notes=body.notes,
                        root=root,
                        managed=int(not body.root),
                        archived=0,
                        updated=time.time(),
                    )
                )
        except IntegrityError:
            raise HTTPException(409, "此目录已经关联项目，请从项目列表打开") from None
        return {"id": pid}

    @router.patch("/{pid}")
    async def edit(pid: str, request: Request, body: ProjectEdit):
        owner = request.state.principal.owner
        values = body.model_dump(exclude_none=True)
        if "archived" in values:
            values["archived"] = int(values["archived"])
        async with engine.begin() as conn:
            changed = await conn.execute(
                update(projects)
                .filter_by(owner=owner, id=pid)
                .values(**values, updated=time.time())
            )
            if not changed.rowcount:
                raise HTTPException(404, "项目不存在")
        return {"id": pid}

    @router.post("/sessions/{sid}")
    async def assign(sid: str, request: Request, body: Membership):
        owner = request.state.principal.owner
        async with core.bus.acquire_lock(MessageBusKeys.session_config_lock(sid)):
            record = await core.storage.get_session(owner, body.agent_id, sid)
            if not record or record.agent_id != body.agent_id:
                raise HTTPException(404, "会话不存在")
            if await core.bus.is_locked(MessageBusKeys.session_lock(sid)) or (
                record.state and record.state.get_awaiting_tool_calls()
            ):
                raise HTTPException(409, "会话运行中，请在结束后移动")
            async with engine.begin() as conn:
                if await conn.scalar(select(runs.c.id).where(runs.c.active_session == sid)):
                    raise HTTPException(409, "请先结束当前委托")
                if body.project_id is not None:
                    changed = await conn.execute(
                        update(projects)
                        .filter_by(owner=owner, id=body.project_id, archived=0)
                        .values(updated=time.time())
                    )
                    if not changed.rowcount:
                        raise HTTPException(404, "项目不存在或已归档")
                await conn.execute(delete(links).where(links.c.session_id == sid))
                if body.project_id is not None:
                    await conn.execute(
                        insert(links).values(session_id=sid, project_id=body.project_id)
                    )
        return {"project_id": body.project_id}

    @router.post("/{pid}/save")
    async def save(pid: str, body: SaveOutput, request: Request):
        """Copy an existing verified delivery into the same local project for other chats."""
        from .plugins import read_verified

        if not local:
            raise HTTPException(403, "只有本机单用户服务支持保存到项目")
        owner = request.state.principal.owner
        sid = body.session_id
        async with core.bus.acquire_lock(MessageBusKeys.session_config_lock(sid)):
            record = await core.storage.get_session(owner, body.agent_id, sid)
            if not record or record.agent_id != body.agent_id:
                raise HTTPException(404, "会话不存在")
            async with engine.connect() as conn:
                root = await conn.scalar(
                    select(projects.c.root)
                    .join(links)
                    .where(
                        projects.c.owner == owner,
                        projects.c.id == pid,
                        projects.c.archived == 0,
                        links.c.session_id == sid,
                    )
                )
                title = await conn.scalar(
                    select(report_labels.c.title).where(
                        report_labels.c.owner == owner,
                        report_labels.c.session == sid,
                        report_labels.c.path == body.path,
                    )
                )
            if not root:
                raise HTTPException(404, "项目不可用")
            try:
                if body.run_id:
                    row = await core.store.one(
                        owner=owner, id=body.run_id, session_id=sid, state="succeeded"
                    )
                    expected = (
                        ((row or {}).get("data", {}).get("result") or {})
                        .get("files", {})
                        .get(body.path)
                    )
                    if not expected:
                        raise HTTPException(404, "交付物不存在")
                    path = delivery_path(core, row, body.path, expected)
                    if path.stat().st_size > MAX_PACKAGE:
                        raise HTTPException(413, "文件过大")
                    data = await asyncio.to_thread(path.read_bytes)
                    if hashlib.sha256(data).hexdigest() != expected:
                        raise ValueError()
                    name = title or Path(body.path).stem
                else:
                    published = await receipt(engine, owner, sid, body.path)
                    if not published:
                        raise HTTPException(404, "报告未发布")
                    ws = await core.workspaces.get_workspace(
                        owner, body.agent_id, sid, record.config.workspace_id
                    )
                    backend = ws.get_backend()
                    data = await read_verified(
                        backend, backend.join_path(ws.workdir, body.path), published
                    )
                    name = title or record.config.name or "Report"
                filename = await asyncio.to_thread(
                    save_copy, root, data, name, Path(body.path).suffix
                )
                return {"name": filename}
            except (OSError, ValueError) as exc:
                raise HTTPException(409, "产物校验失败或项目目录不可写") from exc

    @router.get("/outputs/{sid}")
    async def outputs(sid: str, request: Request, agent_id: str, shared: bool = False):
        owner = request.state.principal.owner
        record = await core.storage.get_session(owner, agent_id, sid)
        if not record or record.agent_id != agent_id:
            raise HTTPException(404, "会话不存在")
        async with engine.connect() as conn:
            ids = [sid]
            if shared:
                pid = await conn.scalar(
                    select(links.c.project_id)
                    .join(projects)
                    .where(links.c.session_id == sid, projects.c.owner == owner)
                )
                if pid:
                    ids = list(
                        await conn.scalars(
                            select(links.c.session_id).where(links.c.project_id == pid)
                        )
                    )
            return await inventory(conn, owner, ids)

    return router


def output_ref(session, path, run_id=None):
    """Stable within a conversation. A reference never grants access by itself."""
    return hashlib.sha256(f"{session}\0{run_id or ''}\0{path}".encode()).hexdigest()[:24]


async def inventory(conn, owner, ids):
    scope = {
        s.id: s
        for s in (
            await conn.execute(
                select(
                    SessionRow.id,
                    SessionRow.agent_id,
                    SessionRow.payload["config"]["name"].as_string().label("title"),
                    AgentRow.payload["data"]["name"].as_string().label("agent"),
                )
                .join_from(SessionRow, AgentRow, AgentRow.id == SessionRow.agent_id)
                .where(SessionRow.user_id == owner, SessionRow.id.in_(ids))
            )
        )
    }
    items = []
    tasks = []
    included = {}
    publications = {}
    rows = await conn.execute(
        select(
            runs.c.id,
            runs.c.session_id,
            runs.c.state,
            runs.c.goal,
            runs.c.updated,
            runs.c.data["outputs"].label("outputs"),
            runs.c.data["result"]["delivery"].label("delivery"),
        )
        .where(runs.c.owner == owner, runs.c.session_id.in_(scope.keys()))
        .order_by(runs.c.updated.desc())
    )
    for r in rows:
        s = scope[r.session_id]
        meta = {
            "session_id": s.id,
            "agent_id": s.agent_id,
            "agent": s.agent,
            "run_id": r.id,
            "created": r.updated,
        }
        tasks.append(dict(meta, title=r.goal[:160], state=r.state))
        if r.state == "succeeded":
            for output in r.outputs or []:
                publications[(s.id, output["path"])] = output
            for path in r.delivery or []:
                item = dict(meta, path=path, name=Path(path).name)
                included[(s.id, path)] = item
                items.append(item)
    rows = await conn.execute(
        select(reports, report_labels.c.title, report_labels.c.created)
        .outerjoin(
            report_labels,
            (reports.c.session == report_labels.c.session)
            & (reports.c.owner == report_labels.c.owner)
            & (reports.c.path == report_labels.c.path),
        )
        .where(reports.c.owner == owner, reports.c.session.in_(scope.keys()))
    )
    for r in rows:
        s = scope[r.session]
        title = r.title or s.title or "Report"
        if item := included.get((r.session, r.path)):
            item.update(name=title + Path(r.path).suffix, size=r.size)
            continue
        items.append(
            {
                "session_id": s.id,
                "agent_id": s.agent_id,
                "agent": s.agent,
                "created": r.created or 0,
                "path": r.path,
                "size": r.size,
                "name": title + Path(r.path).suffix,
            }
        )
    items.sort(key=lambda f: (f["created"], f["path"]))
    versions = {}
    legacy = {}
    for item in items:
        session, path = item["session_id"], item["path"]
        output = publications.get((session, path))
        ref = output_ref(session, path, item.get("run_id"))
        item["ref"] = ref
        item["document_id"] = output["document_id"] if output else ref
        if output and output.get("parent_ref"):
            item["parent_ref"] = output["parent_ref"]
        key = item["document_id"]
        versions[key] = versions.get(key, 0) + 1
        item["version"] = versions[key]
        # Preserve historical display numbering without equating same-named documents.
        if not output and not item.get("run_id"):
            old = (session, item["name"])
            legacy[old] = legacy.get(old, 0) + 1
            if legacy[old] > 1:
                item["version"] = legacy[old]
    return {"files": items[::-1], "tasks": tasks}
