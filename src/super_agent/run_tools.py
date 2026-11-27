"""Evidence-producing tools for a bounded analysis run, assembled by Agent Service."""

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Literal

from agentscope.event import ReplyStartEvent
from agentscope.message import TextBlock, ToolResultState
from agentscope.middleware import MiddlewareBase
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import FunctionTool, ToolChoice, ToolResponse
from fastapi import HTTPException
from pydantic import BaseModel, Field

from .conversation import formats, report_parent
from .forecast import ForecastInput, weather_forecast
from .run_files import PPT, REPORT, inside, snapshot_outputs, store_blob
from .runs import acceptance, pending_items

PLAIN = (
    "用当前会话实际提供的工具完成用户的要求，做完直接给出最终回答，这一轮以你的最终文字结束。"
    "需要实时信息时先查询再回答，天气优先用 weather_forecast；"
    "按内容使用 Markdown 表格、标题或列表，引用实际来源。"
    "任务没做完不要提前结束；确实缺少只有用户才能提供的信息时用 request_details 提问。"
    "要交付的文件直接写入工作区，并在回答里给出路径。"
)
ACCEPTANCE = (
    "本次委托需要验收交付。有选定技能时先用 plan_delivery 列出适用的必做步骤，逐条引用 SKILL.md 原文；"
    "完成后用 submit_conclusion 提交结论、原文引文和逐项 checks（rule 和 evidence_index 从 1 起计）。"
    "材料用 read_source 读取：goal 是任务原文，input 是上传材料，工具回执可引用 observation/ 编号，"
    "工作区文件用 workspace/ 相对路径。文件交付请将实际生成的工作区相对路径放入 submit_conclusion 的 artifacts。"
    "已核实的步骤无需重复。"
)
MANAGED = (
    "文献态势报告和从已交付报告制作演示稿使用 run_managed_skill。仅解释技能用法时直接回答。"
    "研究领域从用户提供的信息提取，缺失可留空让系统追问。"
)
LEGACY = (
    "结论使用 submit_conclusion 提交并校验原文引文。goal 是任务原文，input 是上传材料。"
    "用 read_source 读取材料。已核实的步骤无需重复。"
)
LEGACY_PLAN = (
    "有选定技能时先用 plan_delivery 列出适用的必做步骤，逐条引用 SKILL.md 原文。"
    "文件交付请将实际生成的工作区相对路径放入 submit_conclusion 的 artifacts。"
    "最终 checks 使用从 1 起计的 rule 和 evidence_index，把每一步的发现关联到材料。"
)
ASK = "仅当必需信息确实只能由用户提供时用 request_details。工具失败先检查原因和可用替代途径。"
CONTINUED = {
    "incomplete": "上一轮回复结束时还没有满足交付条件",
    "budget": "上一轮因执行预算用完而暂停，现已追加预算",
    "stalled": "用户要求在上次停下的地方继续",
    "error": "上一轮因模型服务错误而中断",
}


class Citation(BaseModel):
    source: str = Field(min_length=1, max_length=512)
    quote: str = Field(min_length=1, max_length=1500)


class DeliveryPlan(BaseModel):
    rules: list[Citation] = Field(min_length=1, max_length=30)


class Check(BaseModel):
    rule: int = Field(ge=1, le=30)
    finding: str = Field(min_length=2, max_length=4000)
    evidence_index: int = Field(ge=1, le=40)


class ManagedSkill(BaseModel):
    name: Literal["research-landscape-report", "research-landscape-ppt"]
    domain: str = Field(default="", max_length=120)


class MissingInput(BaseModel):
    question: str = Field(min_length=2, max_length=1000)


class SelectSkill(BaseModel):
    name: str = Field(min_length=1, max_length=160)


class Conclusion(BaseModel):
    artifacts: list[str] = Field(default_factory=list, max_length=32)
    conclusion: str = Field(min_length=2, max_length=32000)
    evidence: list[Citation] = Field(default_factory=list, max_length=40)
    limitations: str = Field(default="", max_length=4000)
    checks: list[Check] = Field(default_factory=list, max_length=30)


class ReadSource(BaseModel):
    source: str = Field(min_length=1, max_length=512)
    offset: int = Field(default=0, ge=0)


class RunTools(MiddlewareBase):
    """Run only the evidenced-analysis tools and native planning tools in managed replies."""

    allowed = frozenset(
        {
            "read_source",
            "load_skill",
            "request_details",
            "plan_delivery",
            "submit_conclusion",
            "TaskCreate",
            "TaskUpdate",
            "TaskList",
            "TaskGet",
        }
    )
    completion = "submit_conclusion"
    # Past the budget only these may still run, so a finished task can still be submitted.
    done_tools = (completion,)

    def __init__(self, row, core, workspace):
        self.row = row
        self.core = core
        self.store = core.store
        self.files = core.files
        self.ws = workspace
        self.local = core.cfg.workspace == "local"
        self.conversation = bool(row["data"]["request"].get("conversation"))
        self.forced = False
        if self.conversation:
            self.allowed = self.allowed | {"run_managed_skill"}

    async def on_system_prompt(self, agent, current_prompt):
        data = self.row["data"]
        request = data["request"]
        attachments = request.get("attachments", [])
        strict = acceptance(data)
        parts = [current_prompt, "当前委托：" + self.row["goal"]]
        if self.conversation:
            parts.append(await self.working_directory())
            # One completion rule per run: plain work ends with the model's final text.
            parts.append(ACCEPTANCE if strict else PLAIN)
            parts.append(MANAGED)
            if any(a.get("model_media_type") for a in attachments):
                parts.append(
                    "用户消息中的媒体已随原生数据块交给模型，可以直接解读；文本附件用 read_source。"
                )
            for i, asset in enumerate(attachments, 1):
                if asset.get("model_media_type"):
                    parts.append(
                        f"附件 {asset['filename']} 已作为 {asset['model_media_type']} 数据块发送。"
                    )
                    continue
                parts.append(
                    f"附件 {asset['filename']} 的来源标识为 "
                    + ("input" if i == 1 else f"input/{i}")
                )
            previous = await self.store.recent(self.row["owner"], self.row["session_id"])
            for prior in reversed(
                [r for r in previous if r["state"] == "succeeded" and r["id"] != self.row["id"]][-4:]
            ):
                result = prior["data"].get("result") or {}
                parts.append(
                    "本会话已交付记录："
                    + json.dumps(
                        {
                            "问题": prior["goal"][:120],
                            "结论": result.get("conclusion", "")[:300],
                            "文件": result.get("delivery", [])[:8],
                        },
                        ensure_ascii=False,
                    )
                )
        else:
            parts.append(LEGACY)
        if data.get("asset") and not any(a.get("model_media_type") for a in attachments):
            parts.append(
                "本次已上传 input，必须阅读并引用实际材料。"
                if strict
                else "本次已上传 input，回答前先阅读实际材料。"
            )
        if self.local:
            offered = [
                s.name
                for s in await self.ws.list_skills(agent_id=self.row["agent_id"])
                if s.name not in {REPORT, PPT}
            ]
            if offered:
                parts.append("按需使用 load_skill 固定已装备的文本技能：" + "、".join(offered))
        if not self.conversation:
            parts.append(LEGACY_PLAN)
        if data.get("plan"):
            parts.append("已登记的验收步骤：" + json.dumps(data["plan"], ensure_ascii=False))
        for name, skill in data["skills"].items():
            parts.append(
                f"用户选定的技能材料 skill/{name}/SKILL.md（按任务约束使用）\n{skill['markdown']}"
            )
        parts.append(ASK)
        note = data.get("continuation")
        if note:
            # A resumed run must know why it was woken and what is still missing.
            parts.append(
                f"续跑说明：用户没有新增要求，这是本次任务的第 {data['round']} 轮回复。"
                f"{CONTINUED.get(note.get('reason'), '上一轮提前结束')}。还差："
                + "；".join(note.get("missing") or pending_items(data))
                + "。请直接完成剩下的步骤，不要重复之前已经输出过的文字。"
            )
        parts.extend("用户补充：" + note for note in data.get("supplements", []))
        return "\n\n".join(parts)

    async def working_directory(self):
        """Tell the model where this session's files are, so it doesn't spend its first steps searching."""
        root = self.ws.workdir
        backend = self.ws.get_backend()
        notes = []
        try:
            session = await self.core.storage.get_session(
                self.row["owner"], self.row["agent_id"], self.row["session_id"]
            )
            cwd = session.config.cwd if session else None
            focus = backend.abspath(cwd, cwd=root) if cwd else root
            entries = await backend.scandir(focus)
            if cwd:
                notes.append(f"用户为本次会话选定的目录是 {focus}。")
            if not [e.name for e in entries if not e.name.startswith(".") and e.name != "skills"]:
                notes.append(
                    "该目录目前没有项目文件。用户提到的材料或项目不在这里时，先询问它的位置，"
                    "不要到其它目录里逐层查找。"
                )
        except (OSError, ValueError, NotImplementedError):
            notes.append("暂时无法列出该目录的内容。")
        return f"文件工具的工作目录是 {root}。" + "".join(notes)

    async def on_reply(self, agent, input_kwargs, next_handler):
        async for event in next_handler(**input_kwargs):
            if isinstance(event, ReplyStartEvent):
                current = await self.store.one(id=self.row["id"])
                if (
                    current["state"] == "running"
                    and event.reply_id not in current["data"].get("message_ids", [])
                    and current["data"]["round"] == self.row["data"]["round"]
                ):
                    await self.store.move(
                        current,
                        "running",
                        "已开始本轮推理",
                        reply_id=event.reply_id,
                        message_ids=[*current["data"].get("message_ids", []), event.reply_id],
                    )
            yield event

    async def list_tools(self):
        allow = PermissionDecision(
            behavior=PermissionBehavior.ALLOW, message="Task-scoped evidence"
        )
        chat_tools = []
        if self.conversation:
            chat_tools = [
                FunctionTool(
                    weather_forecast,
                    input_schema=ForecastInput,
                    is_read_only=True,
                    permission=allow,
                ),
                FunctionTool(self.run_managed_skill, input_schema=ManagedSkill, permission=allow),
            ]
        return [
            *chat_tools,
            FunctionTool(
                self.read_source, input_schema=ReadSource, is_read_only=True, permission=allow
            ),
            FunctionTool(self.request_details, input_schema=MissingInput, permission=allow),
            FunctionTool(self.load_skill, input_schema=SelectSkill, permission=allow),
            FunctionTool(self.plan_delivery, input_schema=DeliveryPlan, permission=allow),
            FunctionTool(self.submit_conclusion, input_schema=Conclusion, permission=allow),
        ]

    async def on_reasoning(self, agent, input_kwargs, next_handler):
        choice = input_kwargs.get("tool_choice") or ToolChoice(mode="auto")
        if not self.conversation and choice.mode in {"auto", "required"}:
            names = sorted(
                self.allowed if choice.tools is None else self.allowed.intersection(choice.tools)
            )
            input_kwargs["tool_choice"] = ToolChoice(
                mode=choice.mode if names else "none", tools=names or None
            )
        async for event in next_handler(**input_kwargs):
            yield event

    async def on_acting(self, agent, input_kwargs, next_handler):
        call = input_kwargs["tool_call"]
        if not self.conversation and call.name not in self.allowed:
            yield ToolResponse(
                id=call.id,
                state=ToolResultState.DENIED,
                content=[TextBlock(text="此受管任务仅使用已登记的材料和工具。")],
            )
            return
        if self.forced and call.name not in self.done_tools:
            yield ToolResponse(
                id=call.id,
                state=ToolResultState.DENIED,
                content=[TextBlock(text="执行预算已用完，本轮只能提交结论。")],
            )
            return
        if self.conversation and call.name == "Skill" and self.local:
            name = json.loads(call.input)["skill"]
            try:
                text = (
                    f"此技能的执行入口为 run_managed_skill(name={name})。"
                    if name in {REPORT, PPT}
                    else await self.load_skill(name)
                )
                yield ToolResponse(id=call.id, content=[TextBlock(text=text)])
            except (ValueError, HTTPException) as exc:
                yield ToolResponse(
                    id=call.id, state=ToolResultState.ERROR, content=[TextBlock(text=str(exc))]
                )
            return
        native_action = self.conversation and call.name not in self.allowed
        if native_action:
            try:
                await self.active()
            except ValueError as exc:
                yield ToolResponse(
                    id=call.id, state=ToolResultState.DENIED, content=[TextBlock(text=str(exc))]
                )
                return
        async for event in next_handler(**input_kwargs):
            if (
                native_action
                and isinstance(event, ToolResponse)
                and event.state == ToolResultState.SUCCESS
            ):
                text = "\n".join(b.text for b in event.content if isinstance(b, TextBlock))
                if text:
                    key = await asyncio.to_thread(self.save_observation, call.name, text)
                    event = event.model_copy(
                        update={
                            "content": [
                                *event.content,
                                TextBlock(text="本次工具回执来源：observation/" + key),
                            ]
                        }
                    )
            yield event

    def save_observation(self, tool, text):
        payload = json.dumps({"tool": tool, "text": text[:64000]}, ensure_ascii=False).encode()
        return store_blob(self.core.folder(self.row, "observations"), payload)

    def observation(self, source):
        key = source.removeprefix("observation/")
        if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise ValueError("工具回执编号无效")
        raw = (self.core.folder(self.row, "observations") / key).read_bytes()
        if hashlib.sha256(raw).hexdigest() != key:
            raise ValueError("工具回执校验失败")
        return json.loads(raw)

    def source_text(self, source):
        data = self.row["data"]
        if source == "goal":
            return self.row["goal"]
        if source == "input" and data.get("asset"):
            path = self.files / "inputs" / self.row["owner"] / data["asset"]
        elif source.startswith("input/") and source[6:].isdigit():
            index = int(source[6:]) - 1
            assets = data["request"].get("attachments", [])
            if not 0 <= index < len(assets):
                raise ValueError("附件不存在")
            path = self.files / "inputs" / self.row["owner"] / assets[index]["asset"]
        elif source.startswith("skill/"):
            _, name, relative = source.split("/", 2)
            skill = data["skills"][name]
            if relative == "SKILL.md":
                return skill["markdown"]
            path = inside(self.files / "snapshots" / skill["digest"], relative)
        elif source.startswith("observation/") and self.conversation:
            return self.observation(source)["text"]
        elif source.startswith("workspace/") and self.local:
            path = inside(Path(self.ws.workdir), source.removeprefix("workspace/"))
        else:
            raise ValueError("材料不存在；可选 goal、input、skill/名称/文件或 workspace/相对路径")
        if path.stat().st_size > 8 * 1024 * 1024:
            raise ValueError("文本材料超过 8 MiB，请分段提供")
        return path.read_text(encoding="utf-8")

    async def read_source(self, source: str, offset: int = 0) -> str:
        """Read up to 12000 characters of a named source at the specified character offset."""
        return self.source_text(source)[offset : offset + 12000]

    async def active(self):
        current = await self.store.one(id=self.row["id"])
        active = current["state"] == "running" or (
            current["state"] == "waiting_user" and current["data"].get("reason") == "approval"
        )
        if not active or current["data"]["round"] != self.row["data"]["round"]:
            raise ValueError("该执行尝试已经结束")
        if current["data"].get("supplements") != self.row["data"].get("supplements"):
            raise ValueError("用户补充了要求，请先重新核对任务")
        return current

    async def budget_exhausted(self):
        """Record that the guard closed this round, so the run pauses instead of counting it as progress."""
        self.forced = True
        current = await self.store.one(id=self.row["id"])
        if (
            current["data"]["round"] == self.row["data"]["round"]
            and current["data"].get("budget_forced") != current["data"]["round"]
        ):
            moved = await self.store.move(
                current,
                current["state"],
                current["data"]["detail"],
                event_detail="已达到预算上限，本轮只能提交结论",
                budget_forced=current["data"]["round"],
            )
            if moved:
                self.row = moved

    async def request_details(self, question: str) -> str:
        """Pause when a required input, decision or capability is missing."""
        current = await self.active()
        if not await self.store.move(current, "waiting_user", question, reason="input"):
            raise ValueError("任务已经更新")
        return "等待用户答复"

    @staticmethod
    def requires_text_evidence(data):
        assets = data["request"].get("attachments", [])
        return (
            any(not a.get("model_media_type") for a in assets)
            if assets
            else bool(data.get("asset"))
        )

    async def run_managed_skill(self, name: str, domain: str = "") -> str:
        """Run the registered bibliometric report or presentation skill requested in this conversation."""
        current = await self.active()
        req = dict(current["data"]["request"])
        if (
            not req.get("conversation")
            or current["data"]["skills"]
            or len(req.get("attachments", [])) > 1
        ):
            raise ValueError("请核对已选技能和输入文件")
        req.update(
            skill_refs=[name],
            domain=domain,
            remote_consent=False,
            required_formats=formats(current["goal"]),
        )
        if name == PPT:
            req["report_parent"] = await report_parent(
                self.core, current["owner"], current["session_id"]
            )
            req["ppt_mode"] = (
                "outline"
                if req.get("asset")
                else ("full_text" if "全文" in current["goal"] else None)
            )
        try:
            skills = await self.core.pin_skills(self.ws, current["agent_id"], [name])
        except (HTTPException, ValueError) as exc:
            detail = str(exc.detail if isinstance(exc, HTTPException) else exc)
            await self.store.move(current, "failed", detail, request=req)
            return detail
        moved = await self.store.move(
            current, "queued", "已选择技能：" + name, request=req, skills=skills, reason=None
        )
        if not moved:
            raise ValueError("对话已更新")
        return "作业已登记，等待执行回执。"

    async def load_skill(self, name: str) -> str:
        """Load one equipped text skill and pin its version for this run."""
        current = await self.active()
        selected = dict(current["data"]["skills"])
        if name in selected:
            return selected[name]["markdown"]
        if not self.local or name in {REPORT, PPT} or current["data"].get("plan"):
            raise ValueError("该技能需要专用入口，或已确定验收步骤")
        selected.update(await self.core.pin_skills(self.ws, self.row["agent_id"], [name]))
        content = selected[name]["markdown"]
        moved = await self.store.move(
            current, current["state"], "已固定技能版本：" + name, skills=selected
        )
        if not moved:
            raise ValueError("任务已更新，请重新读取技能")
        self.row = moved
        return content

    async def plan_delivery(self, rules: list) -> str:
        """Pin applicable verbatim goal and skill requirements, in execution order."""
        current = await self.active()
        plan = DeliveryPlan(rules=rules)
        sources = {rule.source for rule in plan.rules}
        required = {f"skill/{name}/SKILL.md" for name in current["data"]["skills"]}
        if not required <= sources or not sources <= required | {"goal"}:
            raise ValueError("请引用已选技能及任务原文中的交付要求")
        for rule in plan.rules:
            if not rule.quote.strip() or rule.quote not in self.source_text(rule.source):
                raise ValueError("验收步骤与来源不符")
        payload = plan.model_dump()["rules"]
        if current["data"].get("plan") == payload:
            return "验收步骤已登记"
        if current["data"].get("plan"):
            raise ValueError("请按已登记的验收步骤执行")
        moved = await self.store.move(current, current["state"], "已登记技能验收步骤", plan=payload)
        if not moved:
            raise ValueError("任务已更新")
        self.row = moved
        return "已登记验收步骤"

    async def submit_conclusion(
        self,
        conclusion: str,
        evidence: list | None = None,
        limitations: str = "",
        checks: list | None = None,
        artifacts: list[str] | None = None,
    ) -> str:
        """Submit the final answer. Verbatim evidence and per-rule checks are required only for acceptance runs."""
        result = Conclusion(
            conclusion=conclusion,
            evidence=evidence or [],
            limitations=limitations or "",
            checks=checks or [],
            artifacts=artifacts or [],
        )
        current = await self.active()
        data = current["data"]
        strict = acceptance(data)
        sources = {}
        for item in result.evidence:
            content = self.source_text(item.source)
            if not item.quote.strip() or item.quote not in content:
                raise ValueError(f"引文未在材料中找到：{item.source}")
            sources[item.source] = hashlib.sha256(content.encode()).hexdigest()
        if strict:
            attachments = data["request"].get("attachments", [])
            text_sources = {
                "input" if i == 0 else f"input/{i + 1}"
                for i, a in enumerate(attachments)
                if not a.get("model_media_type")
            }
            if self.requires_text_evidence(data) and not (
                text_sources or {"input"}
            ).intersection(sources):
                raise ValueError("请引用输入材料")
            required = {f"skill/{name}/SKILL.md" for name in data["skills"]}
            if not required <= sources.keys():
                raise ValueError("请引用每个所选技能的实际交付规则")
        paths = list(result.artifacts)
        published = {}
        if self.conversation and "reporting" in data["skills"]:
            for source in sources:
                if not source.startswith("observation/"):
                    continue
                observation = self.observation(source)
                if observation["tool"] == "publish_report":
                    receipt = json.loads(observation["text"])
                    published[receipt["path"]] = receipt["sha256"]
            if not published:
                raise ValueError(
                    "报告需要实际发布，请引用 publish_report 成功返回的 observation/ 回执"
                )
            paths.extend(published)
        plan = data.get("plan", [])
        if strict and data["skills"] and not plan:
            raise ValueError("请先按已选技能登记验收步骤")
        rules = {check.rule for check in result.checks}
        if (strict and rules != set(range(1, len(plan) + 1))) or any(
            check.evidence_index > len(result.evidence) for check in result.checks
        ):
            raise ValueError("请逐项提交验收结果，并关联有效的材料引文序号")
        if strict:
            payload = dict(result.model_dump(), quality="complete", source_hashes=sources, plan=plan)
        else:
            payload = {
                "kind": "answer",
                "quality": "complete",
                "conclusion": result.conclusion,
                "limitations": result.limitations,
                **({"evidence": result.model_dump()["evidence"]} if result.evidence else {}),
                "source_hashes": sources,
            }
        if paths:
            if not self.local or not self.conversation:
                raise ValueError("工作区文件快照需要本地通用助手会话")
            files = await asyncio.to_thread(
                snapshot_outputs,
                Path(self.ws.workdir),
                paths,
                self.core.folder(current, "deliveries"),
            )
            if any(files[path] != key for path, key in published.items()):
                raise ValueError("已发布报告与原回执不一致")
            payload.update(kind="workspace", files=files, delivery=list(files))
        moved = await self.store.move(
            current,
            "verifying",
            "已校验引文，正在保存结论" if result.evidence else "正在保存回复",
            result=payload,
        )
        if not moved:
            raise ValueError("任务已经更新")
        return json.dumps({"accepted": True})
