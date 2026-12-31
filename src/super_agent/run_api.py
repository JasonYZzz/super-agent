"""User-owned task admission, inspection, controls and verified downloads."""

import asyncio
import hashlib
import os
import re
import tempfile
import zipfile
from pathlib import Path

from agentscope.model import ChatUsage
from fastapi import APIRouter, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from .conversation import send_turn
from .message_edits import MessageEdit, edit_message
from .policy import policy_of
from .run_credentials import contains_credential, credential_requested, run_cipher
from .run_files import REPORT, delivery_path, digest, freeze, inside
from .run_store import TERMINAL
from .runs import ChatTurn, Control, NewRun, body_hash, pending_items, public, revisable
from .team_runs import reviewable


class ProviderLedger(BaseModel):
    operation: str = Field(pattern=r"^[a-f0-9]{32}$")
    reference: str = Field(min_length=1, max_length=160)
    model_calls: int = Field(ge=0, le=1)
    input_tokens: int = Field(ge=0, le=100_000_000)
    output_tokens: int = Field(ge=0, le=100_000_000)
    cache_input_tokens: int = Field(default=0, ge=0, le=100_000_000)


def run_routes(core):
    router = APIRouter(tags=["tasks"])

    async def owned(request, rid):
        row = await core.store.one(owner=request.state.principal.owner, id=rid)
        if not row:
            raise HTTPException(404, "任务不存在")
        return row

    from .delegations.service import routes

    routes(router, core, owned)

    @router.post("/assistant")
    async def assistant(request: Request):
        return await core.bootstrap(request.state.principal.owner)

    @router.post("/assistant/messages", status_code=202)
    async def message(request: Request, body: ChatTurn):
        try:
            return public(await send_turn(core, request.state.principal.owner, body))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/assistant/edits", status_code=202)
    async def edit(request: Request, body: MessageEdit):
        try:
            return public(await edit_message(core, request.state.principal.owner, body))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/run-inputs", status_code=201)
    async def upload(request: Request, file: UploadFile):
        if not core.cfg.core_runs:
            raise HTTPException(503, "通用助手已暂停接收附件")
        root = core.files / "inputs" / request.state.principal.owner
        root.mkdir(parents=True, exist_ok=True)
        sha = hashlib.sha256()
        size = 0
        with tempfile.NamedTemporaryFile(dir=root) as tmp:
            while part := await file.read(1024 * 1024):
                size += len(part)
                if size > 64 * 1024 * 1024:
                    raise HTTPException(413, "文件超过 64 MiB")
                sha.update(part)
                tmp.write(part)
            tmp.flush()
            asset = sha.hexdigest()
            try:
                os.link(tmp.name, root / asset)
            except FileExistsError:
                pass
        return {"asset": asset, "filename": Path(file.filename or "input.txt").name, "size": size}

    @router.post("/runs", status_code=202)
    async def create(request: Request, body: NewRun):
        try:
            return public(await core.submit(request.state.principal.owner, body))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get("/runs")
    async def recent(
        request: Request,
        session_id: str | None = None,
        before: str | None = None,
        open_only: bool = Query(default=False, alias="open"),
    ):
        """`open=1` lists the owner's unfinished runs across every session, for reminders."""
        return [
            public(r)
            for r in await core.store.recent(
                request.state.principal.owner, session_id, before, open_only
            )
        ]

    @router.get("/runs/{rid}")
    async def get(request: Request, rid: str):
        return public(await owned(request, rid))

    @router.get("/runs/{rid}/events")
    async def events(request: Request, rid: str, after: int = Query(default=0, ge=0)):
        await owned(request, rid)
        return await core.store.history(rid, after)

    @router.get("/runs/{rid}/context")
    async def context(request: Request, rid: str):
        """How full the run's recent model windows were, and its session's checkpoints.

        Only numbers and metadata: no message text, summary or request content is returned.
        """
        row = await owned(request, rid)
        return {
            "policy": policy_of(row["data"]),
            "latest": row["data"].get("context"),
            "error": row["data"].get("context_error"),
            "checkpoints": await core.context.history(row["owner"], row["session_id"]),
        }

    @router.get("/runs/{rid}/skills/{name}")
    async def skill_document(request: Request, rid: str, name: str):
        row = await owned(request, rid)
        skill = row["data"].get("skills", {}).get(name)
        if not skill or "markdown" not in skill:
            raise HTTPException(404, "技能文档不存在")
        return PlainTextResponse(skill["markdown"], headers={"Cache-Control": "no-store"})

    @router.get("/runs/{rid}/attachments/{index}")
    async def attachment_file(request: Request, rid: str, index: int, revision: int | None = None):
        row = await owned(request, rid)
        data = row["data"]
        items = data.get("initial_attachments", data["request"].get("attachments", []))
        if revision is not None:
            if (data.get("team") or {}).get("revision") != revision:
                raise HTTPException(409, "材料修订已变化，请刷新")
            items = data["request"]["attachments"]
        if not 0 <= index < len(items):
            raise HTTPException(404, "附件不存在")
        item = items[index]
        asset = item.get("asset", "")
        if not re.fullmatch(r"[a-f0-9]{64}", asset):
            raise HTTPException(404, "附件不存在")
        target = core.files / "inputs" / request.state.principal.owner / asset
        if not target.is_file():
            raise HTTPException(404, "附件不存在")
        if revision is not None and digest(target) != asset:
            raise HTTPException(409, "材料摘要不符")
        return FileResponse(
            target,
            filename=Path(item["filename"]).name,
            media_type="application/octet-stream",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    @router.get("/runs/{rid}/files")
    async def download(request: Request, rid: str, path: str):
        row = await owned(request, rid)
        files = (row["data"].get("result") or {}).get("files", {})
        if row["state"] != "succeeded" or path not in files:
            raise HTTPException(404, "交付物不存在")
        try:
            target = delivery_path(core, row, path, files[path])
            if digest(target) != files[path]:
                raise ValueError()
        except (OSError, ValueError) as exc:
            raise HTTPException(409, "交付物校验失败") from exc
        return FileResponse(
            target,
            filename=Path(path).name,
            media_type="application/octet-stream",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    @router.get("/runs/{rid}/archive")
    async def archive(request: Request, rid: str):
        row = await owned(request, rid)
        files = (row["data"].get("result") or {}).get("files", {})
        if row["state"] != "succeeded" or not files:
            raise HTTPException(404, "无已验收的文件")

        def build():
            with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
                target = Path(tmp.name)
            try:
                with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
                    for name, expected in files.items():
                        src = delivery_path(core, row, name, expected)
                        sha = hashlib.sha256()
                        with src.open("rb") as inp, archive.open(name, "w") as out:
                            while chunk := inp.read(1024 * 1024):
                                sha.update(chunk)
                                out.write(chunk)
                        if sha.hexdigest() != expected:
                            raise ValueError(name)
                return target
            except BaseException:
                target.unlink(missing_ok=True)
                raise

        try:
            target = await asyncio.to_thread(build)
        except (OSError, ValueError) as exc:
            raise HTTPException(409, "交付目录校验失败") from exc
        return FileResponse(
            target,
            filename="report.zip",
            media_type="application/zip",
            background=BackgroundTask(target.unlink, missing_ok=True),
        )

    @router.post("/runs/{rid}/credential", status_code=202)
    async def credential(request: Request, rid: str):
        row = await owned(request, rid)
        if not credential_requested(row):
            raise HTTPException(409, "当前执行没有待填写的密钥")
        # Validation errors on this endpoint must never echo the request body.
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(422, "密钥请求格式无效") from None
        if not isinstance(body, dict) or body.get("version") != row["version"]:
            raise HTTPException(409, "执行状态已更新，请刷新后重试")
        value = body.get("value")
        if not isinstance(value, str) or not re.fullmatch(r"[!-~]{1,1024}", value):
            raise HTTPException(422, "请填写不含空格或换行的密钥")
        envelope = run_cipher(core.secret, row).encrypt(value.encode()).decode()
        consent = row["data"]["request"]["remote_consent"]
        updated = await core.store.move(
            row,
            "queued" if consent else "waiting_user",
            "已配置本次报告的密钥，继续生成报告。"
            if consent
            else "已配置本次报告的密钥，请确认是否授权远程处理。",
            reason=None if consent else "consent",
            credential_envelope=envelope,
            credential_available=True,
        )
        if not updated:
            raise HTTPException(409, "执行状态已更新，请刷新后重试")
        return public(updated)

    @router.get("/runs/{rid}/draft")
    async def team_draft(request: Request, rid: str):
        row = await owned(request, rid)
        key = row["data"].get("draft")
        if not row["data"].get("team") or not reviewable(row):
            raise HTTPException(404, "没有待核对的报告草稿")
        try:
            path = inside(core.folder(row, "deliveries"), key)
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != key:
                raise ValueError("草稿摘要不符")
        except (OSError, ValueError) as exc:
            raise HTTPException(409, "草稿校验失败") from exc
        return PlainTextResponse(raw, headers={"Cache-Control": "no-store"})

    @router.post("/runs/{rid}/assignments/{role}/ledger")
    async def record_ledger(request: Request, rid: str, role: str, body: ProviderLedger):
        row = await owned(request, rid)
        if not request.state.principal.admin:
            raise HTTPException(403, "记录供应商账单需管理员权限")
        team = row["data"].get("team") or {}
        step = team.get("steps", {}).get(role, {})
        if body.operation != step.get("operation") or not step.get("claim"):
            raise HTTPException(409, "账单必须对应原派工尝试")
        if (
            body.cache_input_tokens > body.input_tokens
            or (not body.model_calls and (body.input_tokens or body.output_tokens))
            or not body.reference.strip()
        ):
            raise HTTPException(422, "请核对账单编号和用量")
        usage = ChatUsage(
            **body.model_dump(include={"input_tokens", "output_tokens", "cache_input_tokens"}),
            time=0,
        )
        receipt = {
            "error": "已按供应商账单结清，未取得可验收成果",
            "ledger_reference": body.reference,
            "tokens": core.cost(usage),
            "usage": body.model_dump(
                include={"model_calls", "input_tokens", "output_tokens", "cache_input_tokens"}
            ),
        }
        if step["state"] == "unknown":
            await core.teams.save(rid, step["claim"], receipt)
        if await core.teams.receipt(step["claim"]) != receipt:
            raise HTTPException(409, "原操作已有其他回执，或尚未进入待对账状态")
        return {"operation": body.operation, "reference": body.reference}

    @router.post("/runs/{rid}/assignments/{role}/retry", status_code=202)
    async def retry_member(request: Request, rid: str, role: str, body: Control):
        row = await owned(request, rid)
        key = body_hash(["retry_step", role, body.model_dump()])
        commands = dict(row["data"].get("commands", {}))
        if body.request_id in commands:
            if commands[body.request_id] != key:
                raise HTTPException(409, "控制请求编号已使用")
            return public(row)
        if not row["data"].get("team") or role not in row["data"]["team"]["steps"]:
            raise HTTPException(404, "成员不存在")
        if body.version != row["version"] or row["state"] in TERMINAL:
            raise HTTPException(409, "任务已更新，请刷新状态")
        commands[body.request_id] = key
        updated = await core.teams.control(row, "retry_step", commands, role)
        return public(await core.store.command_result(updated, row, body.request_id, key))

    @router.post("/runs/{rid}/{action}", status_code=202)
    async def control(request: Request, rid: str, action: str, body: Control):
        row = await owned(request, rid)
        d = row["data"]
        commands = dict(d.get("commands", {}))
        key = body_hash([action, body.model_dump()])
        if body.request_id in commands:
            if commands[body.request_id] != key:
                raise HTTPException(409, "控制请求编号已使用")
            return public(row)
        if d.get("delegation") and row["state"] == "waiting_reconciliation":
            raise HTTPException(409, "请在原委托核对成员执行记录")
        if d.get("delegation") and action in {"retry", "revise"}:
            raise HTTPException(409, "请从原委托操作")
        if action == "revise":
            if not revisable(row) or row["version"] != body.version:
                raise HTTPException(409, "请选择已完成的交付版本")
            text = body.text.strip()
            if not text or contains_credential(text):
                raise HTTPException(422, "请提供修改要求，凭据请在设置中配置")
            amendment = NewRun(
                agent_id=row["agent_id"],
                session_id=row["session_id"],
                conversation=True,
                request_id=body.request_id,
                goal=text,
                attachments=d["request"].get("attachments", []),
                asset=d.get("asset"),
                skill_refs=list(d["skills"]),
            )
            return public(
                await core.submit(
                    row["owner"], amendment, revision=row, admission_hash=body_hash([rid, key])
                )
            )
        if action == "retry":
            if row["state"] not in TERMINAL:
                raise HTTPException(409, "请等待当前执行结清")
            if d.get("team"):
                raise HTTPException(410, "该委托已归档，请在原会话提交新目标")
            original = NewRun.model_validate(d["request"])
            # New attempts can require new remote spending consent.
            original.request_id = body.request_id
            original.remote_consent = body.remote_consent
            original.agent_id = row["agent_id"]
            original.session_id = row["session_id"]
            return public(await core.submit(row["owner"], original, parent=rid))
        if action not in {"input", "cancel", "extend", "recheck", "resume"} and not (
            action == "approve" and d.get("team")
        ):
            raise HTTPException(404)
        if body.version != row["version"] or row["state"] in TERMINAL:
            raise HTTPException(409, "任务已更新，请刷新状态")
        commands[body.request_id] = key
        if action == "cancel":
            new = await core.store.move(row, "canceling", "正在结清已派发的操作", commands=commands)
        elif d.get("team") and action != "extend":
            new = await core.teams.control(row, action, commands)
        elif action == "resume":
            if (
                row["state"] != "waiting_user"
                or d.get("reason") not in {"stalled", "input"}
                or not d["request"].get("conversation")
            ):
                raise HTTPException(409, "此执行不能直接继续")
            new = await core.store.move(
                row,
                "queued",
                "使用当前会话工具继续",
                commands=commands,
                reason=None,
                repeats=0,
                continuations=0,
                idle=0,
                continuation={
                    "reason": "stalled",
                    "count": 0,
                    "missing": pending_items(d),
                },
            )
        elif action == "extend":
            if row["state"] != "waiting_user" or d.get("reason") != "budget":
                raise HTTPException(409, "当前没有预算待处理")
            new = await core.store.move(
                row,
                "queued",
                "用户已追加一段任务预算",
                commands=commands,
                reason=None,
                round_limit=d["round"] + core.cfg.run_max_replies,
                token_limit=(d["token_limit"] if d.get("team") else d["tokens"])
                + core.cfg.run_token_budget,
                continuations=0,
                continuation={"reason": "budget", "count": 0, "missing": pending_items(d)},
            )
        elif action == "recheck":
            if row["state"] != "waiting_reconciliation":
                raise HTTPException(409, "当前没有待核实操作")
            folder = core.folder(row, d.get("phase", "check"))
            if d.get("reason") == "skill_version":
                for skill in d["skills"].values():
                    snapshot = core.files / "snapshots" / skill["digest"]
                    if (
                        not snapshot.is_dir()
                        or await asyncio.to_thread(freeze, snapshot, core.files / "snapshots")
                        != skill["digest"]
                    ):
                        raise HTTPException(409, "原版本仍不可用")
                state = "waiting_job"
            elif d.get("phase"):
                if not (folder / "exit.json").is_file():
                    raise HTTPException(409, "尚未找到退出回执")
                state = "canceling" if (folder / "cancel").exists() else "waiting_job"
            elif d.get("reply_id") and await core.storage.get_message(
                row["owner"], row["session_id"], d["reply_id"]
            ):
                state = "running"
            else:
                raise HTTPException(409, "尚未找到相应回复")
            new = await core.store.move(
                row, state, "已核实原执行条件", commands=commands, reason=None
            )
        elif row["state"] == "waiting_reconciliation":
            raise HTTPException(409, "需先核实原操作，再决定是否重新执行")
        elif row["state"] == "canceling":
            raise HTTPException(409, "取消请求正在处理")
        elif body.remote_consent:
            if REPORT not in d["skills"]:
                raise HTTPException(422, "此任务没有报告作业")
            new = await core.store.move(
                row,
                row["state"],
                "已记录本次远程授权",
                commands=commands,
                request={**d["request"], "remote_consent": True},
            )
        elif body.text.strip():
            if REPORT in d["skills"] or d["request"].get("ppt_mode"):
                raise HTTPException(409, "此作业按已提交的参数执行，请在通用助手对话中说明新的要求")
            target = (
                "queued"
                if row["state"] == "verifying" or d.get("reason") in {"stalled", "input"}
                else row["state"]
            )
            new = await core.store.move(
                row,
                target,
                "已记录补充要求",
                commands=commands,
                result=None,
                repeats=0,
                idle=0,
                answer_segments=[],
                plan=[],
                reason=None if target == "queued" else d.get("reason"),
                supplements=[*d.get("supplements", []), body.text.strip()],
                continuations=0,
                continuation=None,
            )
        else:
            raise HTTPException(422, "请填写补充要求")
        return public(await core.store.command_result(new, row, body.request_id, key))

    return router
