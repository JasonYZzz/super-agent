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

from agentscope.app._bus_ops import enqueue_run_trigger
from agentscope.app._client_external_tool import (
    CLIENT_EXTERNAL_TOOL_NAME_PREFIX,
    ClientBuiltinToolName,
    ClientExternalToolDefinition,
)
from agentscope.app.message_bus import MessageBusKeys
from agentscope.app.storage import AgentData, AgentRecord, ChatModelConfig, SessionConfig
from agentscope.event import ConfirmResult, ExternalExecutionResultEvent, UserConfirmResultEvent
from agentscope.message import (
    Base64Source,
    DataBlock,
    TextBlock,
    ToolCallState,
    ToolResultBlock,
    ToolResultState,
    UserMsg,
)
from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator

from .budget import CALLS, BudgetGuard, weighted
from .context_store import ContextStore
from .delegations.protocol import releasable
from .outputs import verify_outputs
from .permissions import RECHECK
from .policy import (
    AUTONOMOUS,
    CAPPED,
    assess_completion,
    autonomous,
    join_segments,
    made_progress,
    pinned_policy,
    policy_of,
    round_keys,
)
from .ppt_catalog import PptChoice
from .run_credentials import KEY_NAME, credential_requested, run_cipher
from .run_files import (
    BRIEF_TEMPLATES,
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
from .run_store import TERMINAL, RunStore
from .team_runs import TeamRuns, reviewable
from .team_runs import summary as team_summary

log = logging.getLogger("uvicorn.error.runs")

BUDGET = "已达到任务预算，可追加预算以继续本次任务"
# A card's own countdown ends first; the service only ends a timed wait that outlives it.
PLUGIN_GRACE = 5.0
# How long a session keeps the browser tools its client last sent.
CLIENT_TOOLS_TTL = 7 * 86400
CLIENT_TOOLS = "harness:client-tools:{}"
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
    if not releasable(data):
        return ["等待成员回执并由负责人复核"]
    if data.get("revision_source"):
        return ["核对原文并发布修订后的报告"]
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


# Limits a client asks for in so many words; absent ones keep a conversation autonomous.
OPTIONAL_LIMITS = ("token_limit", "round_limit", "timeout_seconds")


class ChatTurn(ClientTools):
    preview_ref: str | None = Field(default=None, pattern=r"^[0-9a-f]{24}$")
    ppt_template: PptChoice | None = None
    token_limit: int | None = Field(default=None, gt=0)
    round_limit: int | None = Field(default=None, ge=1)
    timeout_seconds: int | None = Field(default=None, ge=60)
    agent_id: str | None = Field(default=None, min_length=1, max_length=255)
    team_profile: None = Field(default=None, exclude=True, json_schema_extra={"deprecated": True})
    session_id: str = Field(min_length=1, max_length=255)
    request_id: str = Field(min_length=1, max_length=128)
    text: str = Field(default="", max_length=32000)
    attachments: list[Attachment] = Field(default_factory=list, max_length=12)
    reply_to: str | None = None


class NewRun(ClientTools):
    preview_ref: str | None = Field(default=None, pattern=r"^[0-9a-f]{24}$")
    ppt_template: PptChoice | None = None
    team_profile: None = Field(default=None, exclude=True, json_schema_extra={"deprecated": True})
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
    token_limit: int | None = Field(default=None, gt=0)
    round_limit: int | None = Field(default=None, ge=1)
    timeout_seconds: int | None = Field(default=None, ge=60)


class Control(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    version: int = Field(ge=1)
    text: str = Field(default="", max_length=12000)
    remote_consent: bool = False


def body_hash(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def revisable(row):
    data = row["data"]
    return bool(
        row["state"] == "succeeded"
        and data["request"].get("conversation")
        and not data.get("team")
        and not {REPORT, PPT}.intersection(data["skills"])
    )


def public(row):
    fields = ("id", "agent_id", "session_id", "goal", "state", "version", "updated", "created")
    data = row["data"]
    from .delegations.protocol import progress
    return {
        **({"phase":data["collaboration"]["phase"],
            "collaboration":progress(data["collaboration"], data)} if data.get("collaboration") else {}),
        "result": data.get("result") if row["state"] == "succeeded" else None,
        "revision_available": revisable(row),
        "edit_source": data.get("edit_source"),
        "editable": bool(
            row["state"] in TERMINAL and data["request"].get("conversation")
            and data.get("message_ids") and not data.get("team") and not data.get("source_event")
        ),
        "schedule_draft": data.get("schedule_draft") if row["state"] == "succeeded" else None,
        "supplements_received": len(data.get("supplements", [])),
        "supplements_sent": data.get("sent_notes", 0),
        "revision_outcome": data.get("revision_outcome"),
        "revision_of": data.get("revision_of"),
        "source_event": data.get("source_event"),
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
        "policy": policy_of(data)["name"],
        "context": data.get("context"),
    }


class CoreRuns:
    def __init__(self, cfg, engine, storage, workspaces, bus, secret, plugins=None):
        self.cfg = cfg
        self.secret = secret
        self.store = RunStore(engine)
        self.context = ContextStore(engine)
        self.storage = storage
        self.workspaces = workspaces
        self.bus = bus
        self.plugins = plugins or {}
        self.card_tools = {
            card.name: (plugin, card)
            for plugin in self.plugins.values()
            for card in plugin.card_tools()
        }
        # When a parked card last began a timed round, by call id. It only ever lengthens the wait.
        self.rounds = {}
        # Calls the clock answered, until the reply takes the result.
        self.timed_out = set()
        self.started = time.time()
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
            if aid == self.assistant_id(owner) and record.data.system_prompt in LEGACY_PROMPTS:
                template = Path(__file__).with_name("templates") / "core-agent.v1.json"
                data = record.data.model_copy(
                    update={"system_prompt": json.loads(template.read_text())["system_prompt"]}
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
        if body.conversation and session and session.team_id:
            team = await self.storage.get_team(owner, session.team_id)
            if not team or team.session_id != sid:
                raise HTTPException(422, "请从团队负责人的会话交办任务")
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

    async def pin_skills(self, ws, aid, names, *, allow_bundled=False):
        skills = {}
        available = {s.name: s for s in await ws.list_skills(agent_id=aid)}
        for name in names:
            if name in self.plugins:
                # A plugin's tools run its skill where it is installed; the model reads it there too.
                skills[name] = await asyncio.to_thread(self.plugin_skill, self.plugins[name])
                continue
            skill = available.get(name)
            trusted_dir = {
                REPORT: self.cfg.report_skill_dir,
                PPT: self.cfg.ppt_skill_dir,
            }.get(name)
            if allow_bundled and name in BRIEF_TEMPLATES:
                # Earlier agent partitions retain their original skill selection.
                # An explicit request can use the packaged template for this Run alone.
                trusted_dir = Path(__file__).with_name("skills") / name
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

    @staticmethod
    def plugin_skill(plugin):
        markdown = plugin.markdown
        return {
            "digest": plugin.digest,
            "markdown": markdown,
            "acceptance": declares_acceptance(markdown),
            "dir": str(plugin.skill_dir),
        }

    def parked_card(self, session):
        """The plugin card call this session is waiting on, or None."""
        if not session or not session.state or not self.card_tools:
            return None
        for message in session.state.context or []:
            for block in message.get_content_blocks("tool_call"):
                if block.state == ToolCallState.SUBMITTED and block.name in self.card_tools:
                    return block
        return None

    @staticmethod
    def arguments_of(call):
        return json.loads(call.input) if isinstance(call.input, str) else call.input

    def wait_of(self, call, known=None):
        """What the run remembers about a parked card call: which one, its time limit, the hold."""
        if known and known.get("call") == call.id:
            return known
        plugin, _ = self.card_tools[call.name]
        return {
            "call": call.id,
            "budget": plugin.wait_budget(call.name, self.arguments_of(call)),
            "since": time.time(),
            "held": False,
        }

    def deadline(self, wait):
        """When a timed card call ends by itself: None while the user holds it or it has none."""
        if not wait or not wait.get("budget") or wait.get("held"):
            return None
        anchor = max(wait["since"], self.rounds.get(wait["call"], 0), self.started)
        return anchor + wait["budget"] + PLUGIN_GRACE

    def card_expired(self, row, call_id):
        """Whether a card's call ran out of time, so a late answer may no longer reach the skill."""
        if call_id in self.timed_out:
            return True
        wait = row["data"].get("plugin_wait") or {}
        deadline = self.deadline(wait) if wait.get("call") == call_id else None
        return deadline is not None and time.time() >= deadline

    def card_round(self, call_id, command, plugin):
        """A card began or resumed a timed round: its clock starts from what was just served."""
        if command in plugin.clock_commands:
            self.rounds[call_id] = time.time()

    async def hold_card(self, row, call):
        """The user is working on the card: its time limit must not end the call under their hands."""
        for _ in range(3):
            wait = self.wait_of(call, row["data"].get("plugin_wait"))
            if wait["held"]:
                return
            moved = await self.store.move(
                row, row["state"], row["data"]["detail"], plugin_wait={**wait, "held": True}
            )
            if moved:
                return
            row = await self.store.one(id=row["id"])
            if row is None:
                return

    async def timeout_card(self, row, session, call):
        """Answer a timed card call nobody answered, with the result its plugin defines for that."""
        plugin, _ = self.card_tools[call.name]
        result = plugin.timeout(call.name, self.arguments_of(call))
        # Claimed through the run's version, so one tick answers a call however many are racing.
        if not await self.store.move(
            row,
            row["state"],
            row["data"]["detail"],
            plugin_wait=None,
            event_detail="插件卡片等待到期，无人表态，已按超时继续",
        ):
            return
        self.timed_out.add(call.id)
        self.rounds.pop(call.id, None)
        event = ExternalExecutionResultEvent(
            reply_id=session.state.reply_id,
            execution_results=[
                ToolResultBlock(
                    id=call.id,
                    name=call.name,
                    output=[TextBlock(text=json.dumps(result, ensure_ascii=False))],
                    state=ToolResultState.SUCCESS,
                )
            ],
        )
        client_tools = ClientTools.model_validate(row["data"]["request"])
        try:
            # The same resume path the browser uses when a card answers.
            await enqueue_run_trigger(
                self.bus,
                row["owner"],
                row["session_id"],
                row["agent_id"],
                kind="resume",
                inputs=event,
                client_external_tools=client_tools.client_external_tools or None,
                client_builtin_tools=client_tools.client_builtin_tools or None,
            )
        except Exception:
            # The call stays parked without a clock: the next tick gives it a new one and tries again.
            self.timed_out.discard(call.id)
            log.exception("Plugin card %s could not be timed out for %s", call.id, row["id"])

    async def wait_card(self, row):
        """Follow the card call this run waits on. True when the next tick should read it again."""
        session = await self.storage.get_session(row["owner"], row["agent_id"], row["session_id"])
        call = self.parked_card(session)
        if call is not None and call.id in self.timed_out:
            return False
        self.timed_out = set()
        known = row["data"].get("plugin_wait")
        if (known or {}).get("call") != (call.id if call else None):
            # The first card of this wait, or the next card of the same reply: each has its own clock.
            await self.store.move(
                row,
                row["state"],
                row["data"]["detail"],
                plugin_wait=self.wait_of(call) if call else None,
            )
            return True
        deadline = self.deadline(known)
        if deadline is None or time.time() < deadline:
            return False
        await self.timeout_card(row, session, call)
        return True

    async def submit(self, owner, body, parent=None, admission_hash=None, *, revision=None,item_link=None, edit_source=None, delegation=None, project_job=None):
        original = body.model_dump()
        if body.preview_ref is None:
            original.pop("preview_ref")
        if body.ppt_template is None:
            original.pop("ppt_template")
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
        # A limit a request names is part of its identity; an unnamed one keeps earlier keys valid.
        for field in OPTIONAL_LIMITS:
            if original.get(field) is None:
                original.pop(field, None)
        fingerprint = admission_hash or body_hash([original, parent])
        rid = uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([owner, body.request_id])).hex
        async with self.bus.acquire_lock(f"harness:admission:{owner}", ttl_secs=120):
            old = await self.store.one(id=rid, owner=owner)
            if old:
                if old["fingerprint"] != fingerprint:
                    raise HTTPException(409, "请求编号和已保存输入不匹配")
                return old
            from .groups.bots import check_active
            await check_active(self, owner, body.agent_id or self.assistant_id(owner))
            if body.ppt_template is not None:
                plugin = self.plugins.get("ppt-master")
                if not plugin:
                    raise HTTPException(409, "PPT 插件未启用")
                if not plugin.accepts(body.ppt_template):
                    raise HTTPException(422, "所选模板或视觉风格已不可用，请重新选择")
                if plugin.id not in body.skill_refs:
                    body.skill_refs.append(plugin.id)
            if not self.cfg.core_runs:
                raise HTTPException(503, "通用助手已暂停受理新请求")
            if body.conversation and REPORT in body.skill_refs and not body.domain.strip():
                body.domain = report_domain(body.goal)
            if not body.goal.strip():
                raise HTTPException(422, "请输入任务目标")
            if body.asset and not (self.files / "inputs" / owner / body.asset).is_file():
                raise HTTPException(404, "输入文件不存在")
            if body.conversation and not body.session_id:
                raise HTTPException(422, "请先选择助理会话")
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
            aid, sid, wid, session = await self.session(owner, body, rid)
            skills = {}
            skill_error = None
            if body.skill_refs:
                ws = await self.workspaces.get_workspace(owner, aid, sid, wid)
                try:
                    skills = await self.pin_skills(ws, aid, body.skill_refs, allow_bundled=True)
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
            policy = pinned_policy(self.cfg, body.model_dump())
            capped = policy["name"] == CAPPED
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
                # An autonomous run has no budget to pause on; its rounds only yield the scheduler.
                "round_limit": (body.round_limit or self.cfg.run_max_replies) if capped else None,
                "token_limit": (body.token_limit or self.cfg.run_token_budget) if capped else None,
                "usage": {},
                "detail": skill_error or "任务已受理",
                "policy": policy,
                "deadline": time.time() + (self.cfg.run_timeout if capped else body.timeout_seconds or 0)
                if capped or body.timeout_seconds
                else None,
            }
            if delegation:
                data["delegation"] = delegation
                if project_job:
                    data["project_job"] = project_job
            if edit_source:
                data["edit_source"] = edit_source
            if item_link:
                data["item_link"]=item_link
            if revision:
                previous = revision["data"]
                data["revision_of"] = revision["id"]
                data["revision_material"] = "\n".join(
                    filter(
                        None,
                        [
                            previous.get("revision_material"),
                            revision["goal"],
                            *previous.get("supplements", []),
                        ],
                    )
                )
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
        # A summary no live run can still be writing is closed before any run is dispatched.
        await self.context.recover(time.time() - 600)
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

    def guard(self, run, tools=None, assistant=False):
        """One reply's ceiling: what a capped run has left, a runaway ceiling elsewhere, or none.

        Work that may run until it is delivered, an autonomous run or an ordinary turn of the
        assistant, is only metered. The meter still feeds the usage a run reports.
        """
        ceiling = self.cfg.token_budget
        explicit = "token_budget" in self.cfg.model_fields_set
        if run:
            # A capped run is bounded by what is left of its own budget.
            limit = (
                None
                if autonomous(run["data"])
                else min(
                    ceiling,
                    run["data"].get("token_limit", self.cfg.run_token_budget)
                    - run["data"]["tokens"],
                )
            )
        elif assistant:
            # The assistant's own turn has no budget to fall back to: switching the policy off
            # must not bring back a ceiling nobody wrote out.
            limit = ceiling if explicit else None
        else:
            limit = ceiling
        return BudgetGuard(
            limit,
            self.cfg.run_cache_weight,
            self.cfg.run_soft_ratio,
            done_tools=tools.done_tools if tools else (),
            task=run is not None,
            on_forced=tools.budget_exhausted if tools else None,
        )

    async def context_note(self, rid, **changes):
        """Record what the context engine did or hit, leaving the status the run shows alone.

        A note that says nothing to the user adds no event to the run's trail.
        """
        event = changes.pop("event_detail", None)
        for _ in range(2):
            row = await self.store.one(id=rid)
            if row is None or row["state"] in TERMINAL:
                return
            if await self.store.move(
                row,
                row["state"],
                row["data"]["detail"],
                event_detail=event,
                silent=event is None,
                **changes,
            ):
                return

    def recheck(self, user_id, agent_id, session_id, calls):
        """A new permission mode also decides the calls a reply has parked on confirmation."""
        try:
            self.native.chat_run_registry.spawn(
                self.recheck_parked(user_id, agent_id, session_id, calls),
                session_id=session_id,
                name=f"permission-recheck:{session_id}",
            )
        except RuntimeError:
            # A reply is running here; its next permission check reads the new mode.
            pass

    async def remember_client_tools(self, session_id, tools):
        """Keep what the client's browser can do, for a reply the service resumes on its own."""
        await self.bus.registry_set(
            CLIENT_TOOLS.format(session_id), "tools", json.dumps(tools), ttl_secs=CLIENT_TOOLS_TTL
        )

    async def last_client_tools(self, session_id):
        remembered = await self.bus.registry_get(CLIENT_TOOLS.format(session_id), "tools")
        return json.loads(remembered) if remembered else None

    async def recheck_parked(self, user_id, agent_id, session_id, calls):
        try:
            async with self.bus.acquire_lock(
                MessageBusKeys.chat_input_dispatch_lock(session_id),
                ttl_secs=MessageBusKeys.CHAT_INPUT_DISPATCH_TTL_SECS,
            ):
                # Serialized with queued messages like a client's answer; an in-flight reply reads
                # the new mode itself, so only an idle session has calls to re-decide.
                if await self.bus.is_locked(MessageBusKeys.session_lock(session_id)):
                    return
                session = await self.storage.get_session(user_id, agent_id, session_id)
                if not session or session.agent_id != agent_id:
                    return
                parked = [
                    call
                    for call in session.state.get_awaiting_tool_calls()
                    if call.state == ToolCallState.ASKING and call.id in calls
                ]
                if not parked:
                    return
                row = await self.store.one(owner=user_id, active_session=session_id)
                saved = row["data"]["request"] if row else await self.last_client_tools(session_id)
                if any(
                    call.name.startswith(CLIENT_EXTERNAL_TOOL_NAME_PREFIX) for call in parked
                ) and not (saved or {}).get("client_external_tools"):
                    # Without its definition the call could only fail on resume; the client sends
                    # one with its own answer, so the card stays.
                    return
                client = ClientTools.model_validate(saved or {})
                await self.native.chat_service.run(
                    user_id=user_id,
                    agent_id=agent_id,
                    session_id=session_id,
                    input_msg=UserConfirmResultEvent(
                        reply_id=session.state.reply_id,
                        confirm_results=[
                            ConfirmResult(confirmed=True, tool_call=call) for call in parked
                        ],
                        metadata={RECHECK: [call.id for call in parked]},
                    ),
                    client_builtin_tools=client.client_builtin_tools or None,
                    client_external_tools=client.client_external_tools or None,
                )
        except Exception:
            log.exception("Re-checking parked approvals failed for session %s", session_id)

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
            elif self.cfg.multi_bot_mode in {"off", "observe"} and (
                row["data"].get("collaboration") or row["data"].get("delegation")
            ):
                # A rollback may leave durable attempts. Resume only on a compatible node.
                await self.store.later(row, 2)
            elif row["data"]["deadline"] and time.time() > row["data"]["deadline"]:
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
        if data.get("review_input"):
            texts.append(data["review_input"])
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

    async def budget_boundary(self, row, progress, **updates):
        data = row["data"]
        extensions = data.get("auto_extensions", 0)
        if (
            data["request"].get("conversation")
            and progress
            and extensions < self.cfg.run_auto_extensions
        ):
            tokens = updates.get("tokens", data["tokens"])
            await self.store.move(
                row,
                "queued",
                "已记录工具进展，自动续跑以完成交付",
                auto_extensions=extensions + 1,
                round_limit=max(data.get("round_limit", 0), data["round"] + self.cfg.run_max_replies),
                token_limit=max(data.get("token_limit", 0), tokens + self.cfg.run_token_budget),
                reason=None,
                continuation={"reason": "budget", "missing": pending_items(data)},
                **updates,
            )
        else:
            await self.store.move(row, "waiting_user", BUDGET, reason="budget", **updates)

    async def outputs_ready(self, row):
        if not releasable(row["data"]):
            return False
        try:
            await verify_outputs(self, row)
        except (ValueError, OSError):
            await self.store.move(row, "failed", "发布文件校验失败，请检查原文件后重试")
            return False
        return True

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
                if not (self.card_tools and await self.wait_card(row)):
                    await self.store.later(row, 1)
            else:
                wait = {}
                if self.card_tools and status == "awaiting_external_result":
                    call = self.parked_card(await self.storage.get_session(*args))
                    wait["plugin_wait"] = self.wait_of(call, d.get("plugin_wait")) if call else None
                await self.store.move(
                    row, "waiting_user", "请在会话中处理当前工具请求", reason="approval", **wait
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
                    unmetered=d.get("unmetered", False) or not reply.usage or not (reply.usage.input_tokens or reply.usage.output_tokens),
                    event_detail=detail,
                )
                return
        if d.get("collaboration",{}).get("phase") in {"waiting_members","decision"}:
            from .delegations.scheduler import advance
            await advance(self,row)
            return
        if row["state"] == "verifying":
            if await self.outputs_ready(row):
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
                noted = d.get("context_error") or {}
                # What the engine saw while this round's request was being sent.
                refusal = noted if noted.get("round") == d["round"] else None
                if refusal and refusal["kind"] == "quota":
                    # Waiting cannot refill an account: the user is told what to do.
                    await self.store.move(
                        row,
                        "failed",
                        "模型服务商的账户额度或余额不足，请处理后重新尝试",
                        tokens=tokens,
                        usage=usage,
                    )
                    return
                if refusal and refusal["kind"] == "overflow":
                    await self.store.move(
                        row,
                        "failed",
                        "模型拒绝了超出上下文窗口的请求，缩小后仍未通过；请缩短当前输入或改用窗口更大的模型",
                        tokens=tokens,
                        usage=usage,
                    )
                    return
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
            calls = {call.id: call.input for call in msg.get_content_blocks("tool_call")}
            results = msg.get_content_blocks("tool_result")
            work = []
            for block in results:
                output = block.output
                if isinstance(output, list):
                    output = [
                        part.model_dump(mode="json", exclude={"id", "created_at", "finished_at"})
                        for part in output
                    ]
                work.append((block.name, calls.get(block.id), block.state, output))
            fingerprint = body_hash(work)
            successful = [item for item in work if item[2] == "success"]
            repeating_call = len(successful) >= 3 and successful[-3:].count(successful[-1]) == 3
            progress = bool(successful) and not repeating_call and fingerprint != d.get("last_work")
            if d.get("budget_forced") == d["round"]:
                await self.budget_boundary(
                    row, progress, tokens=tokens, usage=usage, budget_forced=None,
                    last_work=fingerprint,
                )
                return
            answer = final_answer(msg)
            media = bool(msg.get_content_blocks("data"))
            policy = policy_of(d)
            repeats = d.get("repeats", 0) + 1 if fingerprint == d.get("last_work") else 0
            idle, done = d.get("idle", 0), d.get("done_work", [])
            if policy["name"] == AUTONOMOUS:
                keys = round_keys(msg)
                progress = made_progress(keys, set(done))
                done = [*done, *keys][-4000:]
            missing = pending_items(d)
            unsent = d.get("sent_notes", 0) != len(d.get("supplements", []))
            owed = missing if acceptance(d) or unsent or d.get("revision_source") or not (answer or media) else []
            verdict = assess_completion(
                policy,
                msg.finished_reason,
                owed=owed,
                collaboration_ready=releasable(d),
                progress=progress,
                answer=bool(answer or media),
                idle=idle,
                segments=len(d.get("answer_segments", [])),
                continuations=d.get("continuations", 0) + 1,
                repeats=repeats,
                limit=self.cfg.run_continuation_limit,
            )
            idle = 0 if progress else idle + 1
            if (
                verdict.outcome == "delivered"
                and d["request"].get("conversation")
                and msg.finished_reason in {"completed", "exceed_max_iters", "length"}
            ):
                # The model stopped calling tools, so its final text is the delivery.
                if not await self.outputs_ready(row):
                    return
                parts = [*d.get("answer_segments", []), answer]
                conclusion = join_segments(parts) if len(parts) > 1 else answer
                reason = msg.finished_reason
                detail = (
                    f"模型输出达到长度上限，已续写 {len(parts) - 1} 次仍未结束，返回已输出的内容"
                    if reason == "length" and len(parts) > 1
                    else "模型输出达到长度上限，返回当前内容"
                    if reason == "length"
                    else "已达到单次回复的最大步数，返回当前结论"
                    if reason == "exceed_max_iters"
                    else "模型已返回媒体结果"
                    if media and not answer
                    else "回复已保存"
                )
                await self.store.move(
                    row,
                    "succeeded",
                    detail,
                    tokens=tokens,
                    usage=usage,
                    reason=None,
                    idle=idle,
                    done_work=done,
                    result={
                        "kind": "answer",
                        "quality": verdict.quality,
                        "conclusion": conclusion,
                        # The reply's own closing text is the answer, so the client shows it in
                        # place; an answer written over several rounds is shown once, whole.
                        "origin": "reply" if conclusion == answer else "assembled",
                    },
                )
                return
            stalled = verdict.outcome == "await_user"
            count = d.get("continuations", 0) + 1
            kept = [*d.get("answer_segments", []), answer] if verdict.reason == "length" else []
            note = {
                "iteration_cap": f"已达到单次回复的最大步数，第 {count} 次续跑以完成交付",
                "length": f"回答因长度上限中断，第 {count} 次续写",
            }.get(verdict.reason, f"本轮已结束，第 {count} 次续跑以完成交付")
            await self.store.move(
                row,
                "waiting_user" if stalled else "queued",
                "已多次续跑仍未满足交付条件（"
                + "；".join(missing)
                + "）。可继续执行、补充要求或取消。"
                if stalled
                else note,
                tokens=tokens,
                usage=usage,
                reason="stalled" if stalled else None,
                made_progress=progress,
                repeats=repeats,
                last_work=fingerprint,
                continuations=count,
                idle=idle,
                done_work=done,
                answer_segments=kept,
                continuation=None
                if stalled
                else {
                    "reason": verdict.reason,
                    "count": count,
                    "missing": missing,
                    "tail": kept[-1][-160:] if kept else None,
                },
            )
            return
        if not autonomous(d) and (
            d["round"] >= d.get("round_limit", self.cfg.run_max_replies)
            or d["tokens"] >= d.get("token_limit", self.cfg.run_token_budget)
        ):
            await self.budget_boundary(row, d.get("made_progress", False))
            return
        msg = await asyncio.to_thread(self.conversation_input, row)
        claimed = await self.store.move(
            row,
            "running",
            "正在处理请求",
            round=d["round"] + 1,
            **({"review_sent":d["collaboration"]["review_id"],"review_input":None}
               if d.get("review_input") else {}),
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
                    "deadline": d.get("deadline") or time.time() + self.cfg.run_timeout,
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
                    "deadline": d.get("deadline") or time.time() + self.cfg.run_timeout,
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
        if row["data"].get("collaboration"):
            from .delegations.scheduler import cancel
            if not await cancel(self,row):
                return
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
