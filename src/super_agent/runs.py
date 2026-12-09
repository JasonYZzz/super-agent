"""Durable user tasks layered on the native AgentScope session and reply lifecycle."""

import asyncio
import base64
import hashlib
import json
import logging
import os
import subprocess
import sys
import time
import uuid
import zipfile
from pathlib import Path
from typing import Literal

from agentscope.app._client_external_tool import ClientBuiltinToolName, ClientExternalToolDefinition
from agentscope.app.storage import AgentData, AgentRecord, ChatModelConfig, SessionConfig
from agentscope.message import Base64Source, DataBlock, TextBlock, UserMsg
from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator

from .budget import CALLS, BudgetGuard, weighted
from .run_credentials import KEY_NAME, credential_requested, run_cipher
from .run_files import (
    PPT,
    REPORT,
    declares_acceptance,
    digest,
    freeze,
    inside,
    job_progress,
    registered_versions,
    report_domain,
    report_result,
    resolve_local_skill,
)
from .run_store import RunStore
from .team_runs import TeamRuns, reviewable
from .team_runs import plan as team_plan
from .team_runs import summary as team_summary
from .ticket_review import read_tickets

log = logging.getLogger("uvicorn.error.runs")

BUDGET = "已达到任务预算，可追加预算以继续本次任务"
# Skills shipped with the service that always owe an evidenced acceptance.
BUILTIN_ACCEPTANCE = {"reporting", "evidence-analysis"}
LEGACY_PROMPTS = frozenset(
    {
        (
            "按用户目标完成分析和交付。读取指定技能、核实材料，区分事实、推断与未知。每轮从已验证进度继续。"
            "给出明确结论并标注证据。受管任务中使用 submit_conclusion 提交结论与证据，"
            "文件任务按服务端验收条件交付；仅在缺少关键输入时提问。"
        )
    }
)


def acceptance(data):
    """Whether a run owes the evidence protocol: a registered plan, or a skill that declares it."""
    return (
        not data["request"].get("conversation")
        or bool(data.get("plan"))
        or any(skill.get("acceptance") for skill in data["skills"].values())
    )


def pending_items(data):
    """What a run still owes before it can be delivered, in the order the model should resolve it."""
    if not acceptance(data):
        return ["给出最终回答"]
    items = []
    if data["skills"] and not data.get("plan"):
        items.append("用 plan_delivery 登记所选技能的验收步骤")
    items.append("用 submit_conclusion 提交结论、原文引文和逐项 checks")
    return items


def final_answer(msg):
    """The text a reply produced after its last tool call: its answer, not the narration before it."""
    last = max(
        (i for i, b in enumerate(msg.content) if b.type in {"tool_call", "tool_result"}),
        default=-1,
    )
    return "\n".join(b.text for b in msg.content[last + 1 :] if b.type == "text").strip()


class Attachment(BaseModel):
    asset: str = Field(pattern=r"^[a-f0-9]{64}$")
    filename: str = Field(min_length=1, max_length=200)
    model_media_type: str | None = Field(
        default=None, pattern=r"^[a-zA-Z0-9.+-]+/[a-zA-Z0-9.+-]+$", max_length=128
    )


class ClientTools(BaseModel):
    client_builtin_tools: list[ClientBuiltinToolName] = Field(default_factory=list, max_length=1)
    client_external_tools: list[ClientExternalToolDefinition] = Field(
        default_factory=list, max_length=16
    )

    @field_validator("client_external_tools")
    @classmethod
    def unique_tool_names(cls, definitions):
        if len({item.name for item in definitions}) != len(definitions):
            raise ValueError("浏览器工具名称重复")
        return definitions


class ChatTurn(ClientTools):
    team_profile: Literal["ticket-review-v1"] | None = None
    session_id: str = Field(min_length=1, max_length=255)
    request_id: str = Field(min_length=1, max_length=128)
    text: str = Field(default="", max_length=32000)
    attachments: list[Attachment] = Field(default_factory=list, max_length=12)
    reply_to: str | None = None


class NewRun(ClientTools):
    team_profile: Literal["ticket-review-v1"] | None = None
    conversation: bool = False
    attachments: list[Attachment] = Field(default_factory=list, max_length=12)
    goal: str = Field(min_length=1, max_length=32000)
    request_id: str = Field(min_length=1, max_length=128)
    agent_id: str | None = None
    session_id: str | None = None
    chat_model_config: ChatModelConfig | None = None
    skill_refs: list[str] = Field(default_factory=list, max_length=12)
    asset: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    filename: str = Field(default="input.txt", max_length=200)
    domain: str = Field(default="", max_length=120)
    remote_consent: bool = False
    report_parent: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    ppt_mode: Literal["outline", "full_text"] | None = None
    required_formats: list[Literal["html", "docx"]] = Field(default_factory=list, max_length=2)


class Control(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    version: int = Field(ge=1)
    text: str = Field(default="", max_length=12000)
    remote_consent: bool = False


def body_hash(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def public(row):
    fields = ("id", "agent_id", "session_id", "goal", "state", "version", "updated", "created")
    data = row["data"]
    return {
        "result": data.get("result") if row["state"] == "succeeded" else None,
        "dialogue": data.get(
            "dialogue", [{"role": "user", "text": s} for s in data.get("supplements", [])]
        ),
        "attachments": [
            a["filename"]
            for a in data.get("initial_attachments", data["request"].get("attachments", []))
        ],
        "message_ids": data.get("message_ids", []),
        **(
            {
                "team": {
                    **team_summary(data["team"]),
                    "filename": data["request"]["attachments"][0]["filename"],
                },
                "draft_available": reviewable(row),
            }
            if "team" in data
            else {}
        ),
        "skill_versions": {name: skill["digest"] for name, skill in data["skills"].items()},
        "plan": data.get("plan", []),
        **{k: row[k] for k in fields},
        "credential_input": {"name": KEY_NAME, "label": "本次报告的 SiliconFlow 密钥"}
        if credential_requested(row)
        else None,
        "presentation_available": bool(
            row["state"] == "succeeded"
            and REPORT in data["skills"]
            and data.get("presentation_enabled")
        ),
        **{k: data.get(k) for k in ("detail", "round", "tokens", "parent", "reason", "progress")},
        "usage": {
            k: (data.get("usage") or {}).get(k, 0)
            for k in (
                "model_calls",
                "tool_calls",
                "input_tokens",
                "cache_input_tokens",
                "output_tokens",
            )
        },
        "limits": {"rounds": data.get("round_limit"), "tokens": data.get("token_limit")},
    }


class CoreRuns:
    def __init__(self, cfg, engine, storage, workspaces, bus, secret):
        self.cfg = cfg
        self.secret = secret
        self.store = RunStore(engine)
        self.storage = storage
        self.workspaces = workspaces
        self.bus = bus
        self.files = cfg.data_dir.resolve() / "core-runs"
        self.working = {}
        self.children = set()
        self.teams = TeamRuns(self)

    @staticmethod
    def assistant_id(owner):
        return uuid.uuid5(uuid.NAMESPACE_URL, f"super-agent/core/v1/{owner}").hex

    async def ensure_agent(self, owner, aid):
        record = await self.storage.get_agent(owner, aid)
        if record:
            # The built-in assistant's prompt belongs to the service, so earlier copies follow it.
            if record.data.system_prompt in LEGACY_PROMPTS:
                template = Path(__file__).with_name("templates") / "core-agent.v1.json"
                data = record.data.model_copy(
                    update={
                        "system_prompt": json.loads(template.read_text())["system_prompt"]
                    }
                )
                await self.storage.upsert_agent(owner, record.model_copy(update={"data": data}))
            return
        if aid != self.assistant_id(owner):
            raise HTTPException(404, "智能体不存在")
        template = Path(__file__).with_name("templates") / "core-agent.v1.json"
        data = AgentData(id=aid, **json.loads(template.read_text()))
        await self.storage.upsert_agent(owner, AgentRecord(id=aid, user_id=owner, data=data))

    async def bootstrap(self, owner):
        aid = self.assistant_id(owner)
        async with self.bus.acquire_lock(f"harness:admission:{owner}", ttl_secs=120):
            await self.ensure_agent(owner, aid)
            sessions = await self.storage.list_sessions(owner, aid)
            if sessions:
                sid = sessions[0].id
            else:
                sid = uuid.uuid5(uuid.NAMESPACE_URL, f"{aid}/initial-session").hex
                wid = await self.workspaces.assign_workspace_id(
                    user_id=owner, agent_id=aid, session_id=sid
                )
                await self.storage.upsert_session(
                    owner, aid, SessionConfig(workspace_id=wid, name="通用助手对话"), session_id=sid
                )
        return {"agent_id": aid, "session_id": sid}

    async def session(self, owner, body, rid):
        aid = body.agent_id or self.assistant_id(owner)
        await self.ensure_agent(owner, aid)
        sid = body.session_id or rid
        session = await self.storage.get_session(owner, aid, sid)
        if session and session.agent_id != aid:
            raise HTTPException(404, "会话不存在")
        if not session:
            if body.session_id:
                raise HTTPException(404, "会话不存在")
            model = body.chat_model_config
            if model:
                await self.native.resource_access_service.resolve_credential(
                    owner, model.credential_id
                )
            wid = await self.workspaces.assign_workspace_id(
                user_id=owner, agent_id=aid, session_id=sid
            )
        else:
            wid = session.config.workspace_id
        return aid, sid, wid, session

    async def pin_skills(self, ws, aid, names):
        skills = {}
        available = {s.name: s for s in await ws.list_skills(agent_id=aid)}
        for name in names:
            skill = available.get(name)
            trusted_dir = {
                REPORT: self.cfg.report_skill_dir,
                PPT: self.cfg.ppt_skill_dir,
            }.get(name)
            if not skill and not trusted_dir:
                raise HTTPException(422, f"智能体尚未装备技能 {name}")
            if self.cfg.workspace != "local":
                raise HTTPException(422, "当前持久技能包执行器需要本地工作区")
            source = resolve_local_skill(ws, skill) if skill else trusted_dir.resolve()
            key = await asyncio.to_thread(freeze, source, self.files / "snapshots")
            if name in {REPORT, PPT}:
                interpreter = self.cfg.report_python if name == REPORT else self.cfg.ppt_python
                if not trusted_dir or not interpreter or not interpreter.is_file():
                    raise HTTPException(422, "请配置受管报告技能目录和运行环境")
                trusted = await asyncio.to_thread(
                    freeze, trusted_dir.resolve(), self.files / "snapshots"
                )
                if key != trusted and key not in registered_versions(self.files, name):
                    raise HTTPException(
                        409,
                        f"技能 {name} 的版本 {key[:12]} 尚未登记。当前默认版本为 {trusted[:12]}，请管理员核对安装源后登记此版本。",
                    )
            markdown = (self.files / "snapshots" / key / "SKILL.md").read_text()
            skills[name] = {
                "digest": key,
                "markdown": markdown,
                "acceptance": name in BUILTIN_ACCEPTANCE or declares_acceptance(markdown),
            }
        return skills

    async def submit(self, owner, body, parent=None, admission_hash=None):
        original = body.model_dump()
        if body.team_profile is None:
            original.pop("team_profile", None)
        for attachment in original["attachments"]:
            if attachment.get("model_media_type") is None:
                attachment.pop("model_media_type", None)
        # Keep the admission key of requests created before chat integration.
        if not body.conversation and not body.attachments:
            original.pop("conversation")
            original.pop("attachments")
        for field in ("client_builtin_tools", "client_external_tools"):
            if not original.get(field):
                original.pop(field, None)
        fingerprint = admission_hash or body_hash([original, parent])
        rid = uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([owner, body.request_id])).hex
        async with self.bus.acquire_lock(f"harness:admission:{owner}", ttl_secs=120):
            old = await self.store.one(id=rid, owner=owner)
            if old:
                if old["fingerprint"] != fingerprint:
                    raise HTTPException(409, "请求编号和已保存输入不匹配")
                return old
            if not self.cfg.core_runs:
                raise HTTPException(503, "通用助手已暂停受理新请求")
            if body.conversation and REPORT in body.skill_refs and not body.domain.strip():
                body.domain = report_domain(body.goal)
            if not body.goal.strip():
                raise HTTPException(422, "请输入任务目标")
            if body.asset and not (self.files / "inputs" / owner / body.asset).is_file():
                raise HTTPException(404, "输入文件不存在")
            if body.conversation and body.agent_id != self.assistant_id(owner):
                raise HTTPException(422, "此消息需要通用助手会话")
            for attachment in body.attachments:
                if not (self.files / "inputs" / owner / attachment.asset).is_file():
                    raise HTTPException(404, "附件不存在")
            if (
                REPORT in body.skill_refs
                and not body.conversation
                and (not body.asset or not body.domain.strip())
            ):
                raise HTTPException(422, "科研报告需要输入文件和研究领域")
            if PPT in body.skill_refs and body.skill_refs != [PPT]:
                raise HTTPException(422, "演示技能需单独使用")
            if PPT in body.skill_refs and (not body.conversation or body.report_parent):
                if (not body.ppt_mode and not body.conversation) or not body.report_parent:
                    raise HTTPException(422, "制作 PPT 需要已验收报告及明确导出方式")
                if body.ppt_mode == "outline" and not body.asset:
                    raise HTTPException(422, "请上传已复核的逐页大纲 JSON")
                original = await self.store.one(owner=owner, id=body.report_parent)
                if (
                    not original
                    or original["state"] != "succeeded"
                    or REPORT not in original["data"]["skills"]
                ):
                    raise HTTPException(404, "找不到已验收的源报告")
            elif (body.ppt_mode or body.report_parent) and PPT not in body.skill_refs:
                raise HTTPException(422, "请选用报告演示技能")
            if REPORT in body.skill_refs and body.skill_refs != [REPORT]:
                raise HTTPException(422, "报告与其他技能请分别提交")
            team = None
            if body.team_profile:
                if not self.cfg.team_runs:
                    raise HTTPException(503, "团队协作已暂停接收新委托")
                if not body.conversation or not body.session_id or body.skill_refs:
                    raise HTTPException(422, "请在通用助手会话使用工单团队，不可与其他技能混用")
                rows = await asyncio.to_thread(read_tickets, self, owner, original["attachments"])
                team = team_plan(owner, rid, rows, body.goal, original["attachments"][0]["asset"])
            aid, sid, wid, session = await self.session(owner, body, rid)
            skills = {}
            skill_error = None
            if body.skill_refs:
                ws = await self.workspaces.get_workspace(owner, aid, sid, wid)
                try:
                    skills = await self.pin_skills(ws, aid, body.skill_refs)
                except (HTTPException, ValueError) as exc:
                    if not body.conversation:
                        raise
                    skill_error = str(exc.detail if isinstance(exc, HTTPException) else exc)
            if session is None:
                await self.storage.upsert_session(
                    owner,
                    aid,
                    SessionConfig(
                        workspace_id=wid,
                        name=body.goal[:70],
                        chat_model_config=body.chat_model_config,
                    ),
                    session_id=sid,
                )
            elif (
                body.session_id
                and await self.native.session_service.get_session_status(owner, aid, sid) != "idle"
            ):
                raise HTTPException(409, "此会话还有未结束的回复")
            data = {
                "skills": skills,
                "message_ids": [],
                "initial_attachments": [a.model_dump() for a in body.attachments],
                "presentation_enabled": bool(self.cfg.ppt_skill_dir and self.cfg.ppt_python),
                "request": body.model_dump(),
                "asset": body.asset,
                "parent": parent,
                "round": 0,
                "tokens": 0,
                "round_limit": self.cfg.run_max_replies,
                "token_limit": self.cfg.run_token_budget,
                "usage": {},
                "detail": skill_error or "任务已受理",
                "deadline": time.time() + self.cfg.run_timeout,
            }
            if team:
                data.update(team=team, deadline=time.time() + self.cfg.team_timeout)
            return await self.store.create(
                {
                    "id": rid,
                    "owner": owner,
                    "request_id": body.request_id,
                    "fingerprint": fingerprint,
                    "agent_id": aid,
                    "session_id": sid,
                    "active_session": None if skill_error else sid,
                    "goal": body.goal,
                    "state": "failed" if skill_error else "queued",
                    "data": data,
                }
            )

    async def start(self, native):
        self.native = native.state
        self.poller = asyncio.create_task(self.poll())

    async def stop(self):
        self.poller.cancel()
        await asyncio.gather(self.poller, return_exceptions=True)
        for task in self.working.values():
            task.cancel()
        await asyncio.gather(*self.working.values(), return_exceptions=True)
        await self.teams.close()

    def cost(self, usage):
        return weighted(usage, self.cfg.run_cache_weight)

    def guard(self, run, tools=None):
        """One reply's budget: what is left of the task budget for a run, otherwise a runaway ceiling."""
        limit = self.cfg.token_budget
        if run:
            limit = min(
                limit, run["data"].get("token_limit", self.cfg.run_token_budget) - run["data"]["tokens"]
            )
        return BudgetGuard(
            limit,
            self.cfg.run_cache_weight,
            self.cfg.run_soft_ratio,
            done_tools=tools.done_tools if tools else (),
            task=run is not None,
            on_forced=tools.budget_exhausted if tools else None,
        )

    async def usage(self, data, reply, args):
        """Accumulated per-run usage: calls, tool results and the raw tokens behind the weighted cost."""
        session = await self.storage.get_session(*args)
        state = session.state.middle_context.get(BudgetGuard.__name__, {}) if session else {}
        usage = dict(data.get("usage") or {})
        raw = reply.usage
        for name, value in (
            ("model_calls", state.get(CALLS, 0)),
            ("tool_calls", len(reply.get_content_blocks("tool_result"))),
            ("input_tokens", raw.input_tokens if raw else 0),
            ("cache_input_tokens", raw.cache_input_tokens if raw else 0),
            ("output_tokens", raw.output_tokens if raw else 0),
        ):
            usage[name] = usage.get(name, 0) + value
        return usage

    async def poll(self):
        while True:
            try:
                self.working = {key: task for key, task in self.working.items() if not task.done()}
                self.children = {p for p in self.children if p.poll() is None}
                for row in await self.store.due():
                    if row["id"] not in self.working:
                        self.working[row["id"]] = asyncio.create_task(self.tick(row))
            except Exception:
                log.exception("Run scheduler polling failed")
            await asyncio.sleep(0.5)

    async def tick(self, row):
        try:
            if row["data"].get("team"):
                await self.teams.tick(row)
            elif row["state"] == "canceling":
                await self.settle_cancel(row)
            elif time.time() > row["data"]["deadline"]:
                await self.store.move(row, "canceling", "任务时限已到，正在结清执行", expired=True)
            elif {REPORT, PPT}.intersection(row["data"]["skills"]):
                await self.report_tick(row)
            else:
                await self.chat_tick(row)
        except (
            ValueError,
            OSError,
            KeyError,
            IndexError,
            TypeError,
            zipfile.BadZipFile,
            HTTPException,
        ) as exc:
            await self.store.move(row, "failed", str(exc)[:600])
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Run tick failed for %s", row["id"])
            await self.store.move(row, "waiting_reconciliation", "执行状态无法核实，请核对运行记录")

    def conversation_input(self, row):
        data = row["data"]
        attachments = data["request"].get("attachments", [])
        notes = data.get("supplements", [])
        # Older runs have already dispatched their first text turn.
        sent = data.get("sent_attachments", len(attachments) if data["round"] else 0)
        note_index = data.get("sent_notes", len(notes) if data["round"] else 0)
        texts = ([row["goal"]] if not data["round"] else []) + notes[note_index:]
        blocks = [TextBlock(text=text) for text in texts]
        for item in attachments[sent:]:
            mime = item.get("model_media_type")
            if mime:
                path = self.files / "inputs" / row["owner"] / item["asset"]
                blocks.append(
                    DataBlock(
                        name=item["filename"],
                        source=Base64Source(
                            media_type=mime,
                            data=base64.b64encode(path.read_bytes()).decode("ascii"),
                        ),
                    )
                )
        return UserMsg(name="operator", content=blocks) if blocks else None

    async def chat_tick(self, row):
        d = row["data"]
        args = row["owner"], row["agent_id"], row["session_id"]
        status = await self.native.session_service.get_session_status(*args)
        if status is None:
            await self.store.move(row, "failed", "会话已删除")
            return
        if status == "running":
            await self.store.later(row, 1)
            return
        if status in {"awaiting_permission", "awaiting_external_result"}:
            if d.get("reason") == "approval" and row["state"] == "waiting_user":
                await self.store.later(row, 1)
            else:
                await self.store.move(
                    row, "waiting_user", "请在会话中处理当前工具请求", reason="approval"
                )
            return
        reply_id = d.get("reply_id")
        if reply_id and d.get("accounted_reply") != reply_id:
            reply = await self.storage.get_message(row["owner"], row["session_id"], reply_id)
            if reply and reply.finished_reason:
                detail = "已登记本轮用量" if reply.usage else "本轮缺少模型用量回执"
                await self.store.move(
                    row,
                    row["state"],
                    d["detail"] if row["state"] == "waiting_user" else detail,
                    tokens=d["tokens"] + self.cost(reply.usage),
                    usage=await self.usage(d, reply, args),
                    accounted_reply=reply_id,
                    event_detail=detail,
                )
                return
        if row["state"] == "verifying":
            await self.store.move(row, "succeeded", "结论和证据已交付")
            return
        session = await self.storage.get_session(*args)
        if not session.config.chat_model_config:
            if d.get("reason") == "model":
                await self.store.later(row, 2)
            else:
                await self.store.move(
                    row, "waiting_user", "请在会话中选择模型，设置后会自动开始", reason="model"
                )
            return
        if row["state"] == "waiting_user" and d.get("reason") in {"budget", "stalled", "input"}:
            await self.store.later(row, 30)
            return
        if row["state"] == "running" or d.get("reason") == "approval":
            messages, _ = await self.storage.list_messages(
                row["owner"], row["session_id"], limit=100
            )
            latest = [m for m in messages if m.id == d.get("reply_id") and m.role == "assistant"]
            if not latest and d.get("input_id"):
                index = next((i for i, m in enumerate(messages) if m.id == d["input_id"]), None)
                if index is not None:
                    latest = [m for m in messages[index + 1 :] if m.role == "assistant"]
            if not latest:
                if time.time() - d["dispatched"] < 15:
                    await self.store.later(row, 1)
                else:
                    await self.store.move(row, "waiting_reconciliation", "未找到该次调用的可靠回执")
                return
            msg = latest[-1]
            if not msg.finished_reason:
                await self.store.move(
                    row, "waiting_reconciliation", "回复缺少终止回执，等待核实原执行"
                )
                return
            unaccounted = msg.id != d.get("accounted_reply")
            tokens = d["tokens"] + (self.cost(msg.usage) if msg.usage and unaccounted else 0)
            usage = await self.usage(d, msg, args) if unaccounted else d.get("usage") or {}
            if msg.finished_reason == "interrupted":
                await self.store.move(row, "canceled", "回复已中断", tokens=tokens, usage=usage)
                return
            if msg.finished_reason == "error":
                if (
                    not msg.error
                    or msg.error.type not in {"connection", "rate_limit", "upstream"}
                    or d.get("errors", 0) >= 3
                ):
                    await self.store.move(
                        row,
                        "failed",
                        msg.error.message if msg.error else "模型调用失败",
                        tokens=tokens,
                        usage=usage,
                    )
                    return
                await self.store.move(
                    row,
                    "retry_wait",
                    "模型服务暂时不可用，稍后重试",
                    delay=2 ** (1 + d.get("errors", 0)),
                    errors=d.get("errors", 0) + 1,
                    reason=None,
                    tokens=tokens,
                    usage=usage,
                    continuation={
                        "reason": "error",
                        "count": d.get("continuations", 0),
                        "missing": pending_items(d),
                    },
                )
                return
            work = [
                b.model_dump(mode="json", exclude={"id"})
                for b in msg.get_content_blocks("tool_result")
            ]
            if d.get("budget_forced") == d["round"]:
                # The guard closed this reply: without a submitted conclusion it is a pause, not progress.
                await self.store.move(
                    row,
                    "waiting_user",
                    BUDGET,
                    tokens=tokens,
                    usage=usage,
                    reason="budget",
                    budget_forced=None,
                )
                return
            answer = final_answer(msg)
            media = bool(msg.get_content_blocks("data"))
            capped = msg.finished_reason == "exceed_max_iters"
            truncated = msg.finished_reason == "length"
            if (
                d["request"].get("conversation")
                and msg.finished_reason in {"completed", "exceed_max_iters", "length"}
                and not acceptance(d)
                and d.get("sent_notes", 0) == len(d.get("supplements", []))
                and (answer or media)
            ):
                # The model stopped calling tools on its own, so its final text is the delivery.
                await self.store.move(
                    row,
                    "succeeded",
                    "模型输出达到长度上限，返回当前内容"
                    if truncated
                    else "已达到单次回复的最大步数，返回当前结论"
                    if capped
                    else "模型已返回媒体结果"
                    if media and not answer
                    else "回复已保存",
                    tokens=tokens,
                    usage=usage,
                    reason=None,
                    result={
                        "kind": "answer",
                        "quality": "partial" if capped or truncated else "complete",
                        "conclusion": answer,
                        # The reply's own closing text is the answer, so the client shows it in place.
                        "origin": "reply",
                    },
                )
                return
            fingerprint = body_hash(work)
            repeats = d.get("repeats", 0) + 1 if fingerprint == d.get("last_work") else 0
            missing = pending_items(d)
            count = d.get("continuations", 0) + 1
            stalled = repeats >= 3 or count > self.cfg.run_continuation_limit
            await self.store.move(
                row,
                "waiting_user" if stalled else "queued",
                "已多次续跑仍未满足交付条件（"
                + "；".join(missing)
                + "）。可继续执行、补充要求或取消。"
                if stalled
                else f"本轮已结束，第 {count} 次续跑以完成交付",
                tokens=tokens,
                usage=usage,
                reason="stalled" if stalled else None,
                repeats=repeats,
                last_work=fingerprint,
                continuations=count,
                continuation=None
                if stalled
                else {"reason": "incomplete", "count": count, "missing": missing},
            )
            return
        if d["round"] >= d.get("round_limit", self.cfg.run_max_replies) or d["tokens"] >= d.get(
            "token_limit", self.cfg.run_token_budget
        ):
            await self.store.move(row, "waiting_user", BUDGET, reason="budget")
            return
        msg = await asyncio.to_thread(self.conversation_input, row)
        claimed = await self.store.move(
            row,
            "running",
            "正在处理请求",
            round=d["round"] + 1,
            input_id=msg.id if msg else None,
            sent_attachments=len(d["request"].get("attachments", [])),
            sent_notes=len(d.get("supplements", [])),
            message_ids=[*d.get("message_ids", []), msg.id] if msg else d.get("message_ids", []),
            reply_id=None,
            dispatched=time.time(),
            reason=None,
            budget_forced=None,
            delay=1,
        )
        if claimed:
            client_tools = ClientTools.model_validate(d["request"])
            self.native.chat_run_registry.spawn(
                self.native.chat_service.run(
                    user_id=args[0],
                    agent_id=args[1],
                    session_id=args[2],
                    input_msg=msg,
                    client_builtin_tools=client_tools.client_builtin_tools or None,
                    client_external_tools=client_tools.client_external_tools or None,
                ),
                session_id=row["session_id"],
            )

    def folder(self, row, phase):
        return self.files / "jobs" / row["id"] / phase

    async def report_tick(self, row):
        d = row["data"]
        req = d["request"]
        ppt = PPT in d["skills"]
        if d["request"].get("conversation"):
            missing = None
            if not ppt and not d.get("asset"):
                missing = ("file", "请在聊天框附上用于生成报告的 WOS 文件。")
            elif not ppt and not req["domain"].strip():
                missing = ("domain", "请告诉我这份报告的研究领域。")
            elif ppt and not req.get("report_parent"):
                await self.store.move(row, "failed", "当前会话还没有已验收的源报告。")
                return
            elif ppt and not req.get("ppt_mode"):
                missing = ("outline", "请附上已复核的逐页大纲 JSON，或回复「全文导出」。")
            if missing:
                if d.get("reason") == missing[0]:
                    await self.store.later(row, 5)
                else:
                    await self.store.move(row, "waiting_user", missing[1], reason=missing[0])
                return
        if row["state"] == "verifying":
            if ppt:
                folder = self.folder(row, "execute")
                result = await asyncio.to_thread(self.presentation_result, folder)
            else:
                result = await asyncio.to_thread(
                    report_result,
                    self.folder(row, "execute"),
                    req["required_formats"],
                )
            await self.store.move(row, "succeeded", "交付清单已通过校验", result=result)
            return
        credential = os.getenv(KEY_NAME, "").strip()
        envelope = d.get("credential_envelope")
        credential_available = bool(envelope or credential)
        if (
            not ppt
            and d.get("preflight")
            and not (req["remote_consent"] and credential_available)
            and not (self.folder(row, "execute") / "started.json").exists()
        ):
            reason = "credential" if req["remote_consent"] else "consent"
            if (
                row["state"] == "waiting_user"
                and d.get("reason") == reason
                and d.get("credential_available") == credential_available
                and "服务端" not in d.get("detail", "")
            ):
                await self.store.later(row, 3)
            else:
                detail = "已获授权，请在本条回复中填写 SILICONFLOW_API_KEY，提交后将继续本次报告。"
                if reason == "consent":
                    detail = "预检通过，请确认本次远程处理"
                    if not credential_available:
                        detail += "；请在本条回复中填写 SILICONFLOW_API_KEY"
                await self.store.move(
                    row,
                    "waiting_user",
                    detail,
                    reason=reason,
                    credential_available=credential_available,
                )
            return
        phase = "execute" if ppt or d.get("preflight") else "check"
        folder = self.folder(row, phase)
        if row["state"] != "waiting_job" or d.get("phase") != phase:
            await self.store.move(
                row,
                "waiting_job",
                "正在执行本地预检"
                if phase == "check"
                else "正在制作 PPT"
                if ppt
                else "正在生成报告",
                phase=phase,
                reason=None,
            )
            return
        folder.mkdir(parents=True, exist_ok=True)
        marker = folder / "exit.json"
        if marker.exists():
            rc = json.loads(marker.read_text())["code"]
            if phase == "check":
                lines = (folder / "process.log").read_text(errors="replace").splitlines()
                report = json.loads(lines[-1]) if lines else {}
                if rc or report.get("status") != "ready":
                    await self.store.move(
                        row,
                        "failed",
                        "预检未通过：" + "；".join(report.get("problems", ["请检查运行环境"])),
                    )
                else:
                    await self.store.move(
                        row,
                        "queued",
                        "本地预检通过",
                        preflight=True,
                        progress={"rows": report.get("rows")},
                    )
            elif rc:
                progress = await asyncio.to_thread(job_progress, folder, d.get("progress", {}))
                stage = "制作 PPT" if ppt else progress.get("phase") or "生成报告"
                await self.store.move(
                    row,
                    "failed",
                    f"{stage} 阶段退出，退出码 {rc}。已保留执行记录。",
                    progress=progress,
                )
            else:
                await self.store.move(row, "verifying", "正在核验报告与证据清单")
            return
        if (folder / "started.json").exists():
            heartbeat = folder / "heartbeat"
            stamp = (heartbeat if heartbeat.exists() else folder / "started.json").stat().st_mtime
            if time.time() - stamp > 90:
                await self.store.move(
                    row, "waiting_reconciliation", "作业心跳中断，需要核实原执行结果"
                )
                return
            progress = await asyncio.to_thread(job_progress, folder, d.get("progress", {}))
            if progress != d.get("progress", {}):
                await self.store.move(row, "waiting_job", "报告执行中", progress=progress)
                return
            await self.store.later(row, 1)
            return
        async with self.bus.acquire_lock(f"harness:job:{row['id']}", ttl_secs=30):
            current = await self.store.one(id=row["id"])
            if current["version"] != row["version"] or (folder / "started.json").exists():
                return
            name = PPT if ppt else REPORT
            version = d["skills"][name]["digest"]
            snapshot = self.files / "snapshots" / version
            if (
                not snapshot.is_dir()
                or await asyncio.to_thread(freeze, snapshot, self.files / "snapshots") != version
            ):
                await self.store.move(
                    row,
                    "waiting_reconciliation",
                    "已固定的技能版本不可用，请恢复原版本",
                    reason="skill_version",
                )
                return
            jobfile = folder / "job.json"
            if not jobfile.exists() and ppt:
                original = await self.store.one(owner=row["owner"], id=req["report_parent"])
                manifest = inside(
                    self.folder(original, "execute") / "output/report", "evidence.json"
                )
                if digest(manifest) != original["data"]["result"]["files"]["evidence.json"]:
                    raise ValueError("源报告清单已变更")
                spec = {
                    "phase": "ppt",
                    "deadline": d["deadline"],
                    "python": str(self.cfg.ppt_python),
                    "script": str(
                        inside(
                            self.files / "snapshots" / d["skills"][PPT]["digest"],
                            "scripts/make_ppt.py",
                        )
                    ),
                    "evidence": str(manifest),
                    "mode": req["ppt_mode"],
                    "outline": str(self.files / "inputs" / row["owner"] / d["asset"])
                    if d.get("asset")
                    else None,
                }
                tmp = jobfile.with_suffix(".tmp")
                tmp.write_text(json.dumps(spec))
                tmp.replace(jobfile)
            elif not jobfile.exists():
                src = self.files / "inputs" / row["owner"] / d["asset"]
                suffix = Path(req["filename"]).suffix.lower()
                if suffix == ".tsv":
                    suffix = ".txt"
                if suffix not in {".xlsx", ".csv", ".txt", ".tsv"}:
                    raise ValueError("报告输入需要 XLSX、CSV 或制表符文件")
                source = folder / ("source" + suffix)
                if not source.exists():
                    os.link(src, source)
                script = inside(
                    self.files / "snapshots" / d["skills"][REPORT]["digest"],
                    "scripts/run_report.py",
                )
                spec = {
                    "phase": phase,
                    "deadline": d["deadline"],
                    "python": str(self.cfg.report_python),
                    "source": str(source),
                    "source_sha256": d["asset"],
                    "domain": req["domain"],
                    "script": str(script),
                }
                tmp = jobfile.with_suffix(".tmp")
                tmp.write_text(json.dumps(spec))
                tmp.replace(jobfile)
            env = os.environ.copy()
            env.pop(KEY_NAME, None)
            if phase == "execute" and not ppt:
                if envelope:
                    try:
                        credential = run_cipher(self.secret, row).decrypt(envelope).decode()
                    except InvalidToken:
                        await self.store.move(
                            row,
                            "waiting_user",
                            "请重新填写本次报告的 SiliconFlow 密钥。",
                            credential_envelope=None,
                            credential_available=False,
                            reason="credential",
                        )
                        return
                env[KEY_NAME] = credential
            self.children.add(
                await asyncio.to_thread(
                    subprocess.Popen,
                    [sys.executable, "-m", "super_agent.report_job", str(folder)],
                    env=env,
                    start_new_session=True,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            )
            await self.store.later(row, 1)

    @staticmethod
    def presentation_result(folder):
        file = inside(folder / "output/report", "presentation.pptx")
        receipt = json.loads((folder / "process.log").read_text().splitlines()[-1])
        with zipfile.ZipFile(file) as package:
            slides = sum(
                n.startswith("ppt/slides/slide") and n.endswith(".xml") for n in package.namelist()
            )
            if (
                not slides
                or slides != receipt.get("slides")
                or receipt.get("status") != "completed"
                or package.testzip()
            ):
                raise ValueError("PPTX 页数或交付回执不匹配")
        return {
            "quality": "complete",
            "conclusion": f"已从验收报告生成 {slides} 页演示文稿。",
            "delivery": [file.name],
            "files": {file.name: digest(file)},
        }

    async def settle_cancel(self, row):
        if {REPORT, PPT}.intersection(row["data"]["skills"]):
            folder = self.folder(row, row["data"].get("phase", "check"))
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "cancel").touch()
            if (folder / "started.json").exists() and not (folder / "exit.json").exists():
                stamp = folder / "heartbeat"
                if (
                    time.time()
                    - (stamp if stamp.exists() else folder / "started.json").stat().st_mtime
                    > 90
                ):
                    await self.store.move(
                        row, "waiting_reconciliation", "无法确认外部作业是否已停止"
                    )
                else:
                    await self.store.later(row, 1)
                return
        else:
            args = row["owner"], row["agent_id"], row["session_id"]
            status = await self.native.session_service.get_session_status(*args)
            if status and status != "idle":
                await self.native.chat_service.interrupt(args[0], args[2], args[1])
                await self.store.later(row, 1)
                return
        expired = row["data"].get("expired")
        await self.store.move(
            row, "failed" if expired else "canceled", "任务超时" if expired else "已取消"
        )
