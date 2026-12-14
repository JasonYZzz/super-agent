"""The bridge a plugin card uses: one skill command per request, scoped to its parked call.

A card is browser code, so it never reaches a skill directly. Every request names the call
it answers, must belong to the session that owns the workspace, and may only run the
commands its card was given. The skill's own refusals come back unchanged for the card to show.
"""

import asyncio
import time
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote
from xml.etree.ElementTree import ParseError

from agentscope.app._service import WorkspaceService
from agentscope.message import ToolCallState
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .plugin_host import BridgeError, ToolError, resolve_project
from .ppt_sample import sample_svg
from .projects import execution

MAX_EXPORT_BYTES = 128 * 1024 * 1024
ENDED = "本次插件交互已结束，请回到最新的卡片"
MISSING = "文件不存在"


class Scope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(min_length=1, max_length=255)
    session_id: str = Field(min_length=1, max_length=255)
    call_id: str = Field(min_length=1, max_length=255)
    reply_id: str = Field(min_length=1, max_length=255)


class SurfaceRequest(Scope):
    cmd: str = Field(min_length=1, max_length=64)
    args: dict[str, object] = Field(default_factory=dict)


def refused(error):
    """A refusal is an answer, not a transport failure: the card shows the skill's own words."""
    body = {"code": error.code, "message": error.message, "status": getattr(error, "status", 400)}
    if getattr(error, "details", None) is not None:
        body["details"] = error.details
    return {"ok": False, "error": body}


def export_path(raw, root):
    """A file inside the workspace, named relative to it or by the absolute path a skill gave."""
    if not isinstance(raw, str) or not raw or "\\" in raw or "\x00" in raw:
        raise HTTPException(404, MISSING)
    try:
        target = resolve_project(raw, root)
    except ToolError:
        raise HTTPException(404, MISSING) from None
    if not target.is_file():
        raise HTTPException(404, MISSING)
    return target, target.relative_to(Path(root).resolve()).parts


def plugin_routes(storage, workspaces, plugins, core):
    router = APIRouter(prefix="/plugins", tags=["plugins"])
    service = WorkspaceService(storage, workspaces, "")

    async def parked(request, scope):
        """The plugin, its card's tool, the workspace and the pending call; else refused."""
        plugin = plugins.get(request.path_params["plugin_id"])
        if plugin is None:
            raise HTTPException(404, "插件未启用")
        owner = request.state.principal.owner
        session = await storage.get_session(owner, scope.agent_id, scope.session_id)
        if not session or not session.state or session.agent_id != scope.agent_id:
            raise HTTPException(404, "会话不存在")
        # Only the exact call the agent parked may be answered, and only while it is pending.
        calls = [
            block
            for message in session.state.context or []
            for block in message.get_content_blocks("tool_call")
            if block.id == scope.call_id and block.state == ToolCallState.SUBMITTED
        ]
        card = plugin.card_tool(calls[0].name) if len(calls) == 1 else None
        if card is None or session.state.reply_id != scope.reply_id:
            raise HTTPException(409, ENDED)
        ws = await service.resolve(owner, scope.agent_id, scope.session_id)
        return plugin, card, execution(ws), calls[0]

    async def waiting(request, scope):
        """The run that owns the parked call. A call out of time is already being answered."""
        row = await core.store.one(
            owner=request.state.principal.owner, active_session=scope.session_id
        )
        if row is not None and core.card_expired(row, scope.call_id):
            raise HTTPException(409, ENDED)
        return row

    @router.get("/ppt-master/styles")
    def ppt_styles():
        plugin = plugins.get("ppt-master")
        if plugin is None:
            raise HTTPException(404, "插件未启用")
        return list(plugin.starter_styles(covers=True).values())

    @lru_cache(maxsize=1)
    def ppt_catalog(_window):
        plugin = plugins.get("ppt-master")
        if plugin is None:
            raise HTTPException(404, "插件未启用")
        return plugin.catalog()

    @router.get("/ppt-master/catalog")
    def library():
        return list(ppt_catalog(int(time.monotonic()) // 5).items.values())

    @router.get("/ppt-master/catalog/image")
    def library_image(key: str, role: str):
        catalog = ppt_catalog(int(time.monotonic()) // 5)
        path = catalog.assets.get((key, role))
        if path is None:
            raise HTTPException(404, MISSING)
        headers = {
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; img-src data:; style-src 'unsafe-inline'; sandbox",
            "Cache-Control": "private, max-age=60",
        }
        if role.startswith("page-"):
            entry = catalog.items[key]
            try:
                content = sample_svg(
                    path,
                    entry.get("subject") or entry["label"],
                    int(role[5:]),
                    key,
                    catalog.examples.get(key),
                )
            except (OSError, ValueError, ParseError) as exc:
                raise HTTPException(422, "模板样页无法预览") from exc
            return Response(content, media_type="image/svg+xml", headers=headers)
        return FileResponse(path, headers=headers)

    @router.post("/{plugin_id}/surface")
    async def surface(request: Request, body: SurfaceRequest):
        # A streamed tool-call event can arrive before AgentScope commits the parked
        # session snapshot. Only retry the initial lookup, never a skill command.
        for delay in (0, 0.05, 0.15, 0.35, 0.6):
            if delay:
                await asyncio.sleep(delay)
            try:
                plugin, card, ws, call = await parked(request, body)
                break
            except HTTPException as exc:
                if body.cmd not in ("confirm.view", "preview.slides") or exc.status_code != 409:
                    raise
        else:
            raise HTTPException(409, ENDED)
        if body.cmd not in card.commands:
            raise HTTPException(403, "插件卡片不能调用这个命令")
        row = await waiting(request, body)
        args = dict(body.args)
        # A card that names no project means the one its call was opened for.
        args.setdefault("project", core.arguments_of(call).get("project"))
        try:
            project = resolve_project(args["project"], ws.workdir)
            if project != resolve_project(core.arguments_of(call).get("project"), ws.workdir):
                raise HTTPException(403, "项目与当前卡片不匹配")
            args["project"] = str(project)
        except ToolError as exc:
            return refused(exc)
        if body.cmd == "preview.slide":
            # Previews are published relative to the workspace, so a card can open them by name.
            args["cwd"] = ws.workdir
        try:
            data = await plugin.surface(ws, body.cmd, args)
        except BridgeError as exc:
            return refused(exc)
        if isinstance(data, dict):
            plugin.decorate(body.cmd, data, ws, row["data"]["request"] if row else None)
        await plugin.served(ws, body.cmd, args, data)
        core.card_round(call.id, body.cmd, plugin)
        return {"ok": True, "data": data}

    @router.post("/{plugin_id}/hold")
    async def hold(request: Request, body: Scope):
        _, _, _, call = await parked(request, body)
        # The user is still working on the card: a timed wait must not end under their hands.
        row = await waiting(request, body)
        if row is not None:
            await core.hold_card(row, call)
        return {"ok": True}

    @router.get("/{plugin_id}/files")
    async def file(
        request: Request,
        plugin_id: str,
        agent_id: str,
        session_id: str,
        call_id: str,
        reply_id: str,
        path: str,
    ):
        try:
            scope = Scope(
                agent_id=agent_id, session_id=session_id, call_id=call_id, reply_id=reply_id
            )
        except ValidationError:
            raise HTTPException(422, "Invalid request") from None
        plugin, _, ws, _ = await parked(request, scope)
        target, parts = export_path(path, ws.workdir)
        if not plugin.opens(parts):
            raise HTTPException(404, MISSING)
        if target.stat().st_size > MAX_EXPORT_BYTES:
            raise HTTPException(413, "文件过大")
        data = await ws.get_backend().read_file(target)
        name = quote(target.name)
        return Response(
            data,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{name}",
                "X-File-Name": name,
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            },
        )

    return router
