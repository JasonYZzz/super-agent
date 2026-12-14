"""Resend an edited prompt with just its earlier, visible conversational context."""

import re
from uuid import uuid4

from agentscope.app.message_bus import MessageBusKeys
from agentscope.message import Msg, TextBlock
from agentscope.state import AgentState
from fastapi import HTTPException
from pydantic import Field
from sqlalchemy import insert, select

from .conversation import send_turn
from .records import project_sessions, projects
from .run_credentials import contains_credential
from .run_store import TERMINAL
from .runs import ChatTurn, ClientTools, body_hash


class MessageEdit(ClientTools):
    session_id: str = Field(min_length=1, max_length=255)
    agent_id: str = Field(min_length=1, max_length=255)
    request_id: str = Field(min_length=1, max_length=128)
    message_id: str = Field(min_length=1, max_length=255)
    run_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    text: str = Field(min_length=1, max_length=32000)


def visible_message(message):
    """Never replay approvals, hidden reasoning, tool inputs or unfinished tool calls."""
    if message.role not in {"user", "assistant"}:
        return None
    content = message.content
    if message.role == "assistant":
        for i in reversed(range(len(content))):
            if content[i].type in {"tool_call", "tool_result"}:
                content = content[i + 1 :]
                break
    text = "\n\n".join(b.text for b in content if b.type == "text")
    if not text.strip():
        return None
    return Msg(
        name=message.name,
        role=message.role,
        created_at=message.created_at,
        finished_at=message.finished_at or message.created_at,
        content=[TextBlock(text=text)],
    )


async def edit_message(core, owner, body):
    aid, sid = body.agent_id, body.session_id
    fingerprint = body_hash(["edit", body.model_dump()])
    text = body.text.strip()
    if not text or contains_credential(text):
        raise HTTPException(422, "请填写有效消息，勿在消息中提交密钥")
    async with core.bus.acquire_lock(MessageBusKeys.session_config_lock(sid), ttl_secs=120):
        source = await core.storage.get_session(owner, aid, sid)
        if not source or source.agent_id != aid or source.user_id != owner:
            raise HTTPException(404, "找不到原会话")
        if old := await core.store.one(owner=owner, request_id=body.request_id):
            if old["fingerprint"] != fingerprint:
                raise HTTPException(409, "请求编号已使用")
            return old
        if source.team_id or not core.cfg.core_runs:
            raise HTTPException(409, "当前会话不支持分支编辑")
        if (
            await core.store.one(owner=owner, active_session=sid)
            or await core.native.session_service.get_session_status(owner, aid, sid) != "idle"
        ):
            raise HTTPException(409, "请等待当前回复结束后编辑")
        original = await core.storage.get_message(owner, sid, body.message_id)
        if not original or original.role != "user":
            raise HTTPException(404, "找不到原消息")
        attachments = []
        template = None
        if body.run_id:
            row = await core.store.one(owner=owner, agent_id=aid, session_id=sid, id=body.run_id)
            if not row or row["state"] not in TERMINAL:
                raise HTTPException(404, "无法编辑这条消息")
            data = row["data"]
            req = data["request"]
            if (
                not req.get("conversation")
                or data.get("team")
                or data.get("source_event")
                or data.get("message_ids", [])[:1] != [body.message_id]
            ):
                raise HTTPException(409, "无法编辑这条消息")
            attachments = data.get("initial_attachments", req.get("attachments", []))
            template = req.get("ppt_template")
            skills = re.findall(r'^Skill to use: "[\w-]+"$', row["goal"], re.MULTILINE)
            text = "\n".join([*skills, text])
        elif any(b.type != "text" for b in original.content):
            raise HTTPException(409, "此消息含不能转移的附件")
        branch = uuid4().hex
        turn = ChatTurn(
            agent_id=aid,
            session_id=branch,
            request_id=body.request_id,
            text=text,
            attachments=attachments,
            ppt_template=template,
            client_builtin_tools=body.client_builtin_tools,
            client_external_tools=body.client_external_tools,
        )
        history = []
        cursor = body.message_id
        while True:
            batch, more = await core.storage.list_messages(owner, sid, before=cursor, limit=100)
            history.append([m for item in batch if (m := visible_message(item))])
            if not more or not batch:
                break
            cursor = batch[0].id
        prefix = [m for page in reversed(history) for m in page]
        wid = await core.workspaces.assign_workspace_id(
            user_id=owner, agent_id=aid, session_id=branch
        )
        config = source.config.model_copy(
            update={"workspace_id": wid, "name": body.text.strip().splitlines()[0][:70]}
        )
        await core.storage.upsert_session(
            owner, aid, config, AgentState(session_id=branch, context=prefix), session_id=branch
        )
        try:
            async with core.store.engine.begin() as conn:
                pid = await conn.scalar(
                    select(projects.c.id)
                    .join(project_sessions, project_sessions.c.project_id == projects.c.id)
                    .where(project_sessions.c.session_id == sid, projects.c.owner == owner)
                )
                if pid:
                    await conn.execute(
                        insert(project_sessions).values(session_id=branch, project_id=pid)
                    )
            for msg in prefix:
                await core.storage.upsert_message(owner, branch, msg)
            return await send_turn(
                core,
                owner,
                turn,
                edit_source={
                    "session_id": sid,
                    "run_id": body.run_id,
                    "message_id": body.message_id,
                },
                edit_hash=fingerprint,
            )
        except Exception:
            if not await core.store.one(owner=owner, session_id=branch, request_id=body.request_id):
                await core.storage.delete_session(owner, aid, branch)
            raise
