"""Offline acceptance provider. It runs the native toolbox and HITL loop without API keys."""

import json
import re
import uuid
from typing import Literal

from agentscope.credential import CredentialBase
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import TextBlock, ToolCallBlock
from agentscope.model import ChatModelBase, ChatResponse, ChatUsage, ModelCard
from pydantic import BaseModel

GREETINGS = {"你好", "你好！", "hello"}


def _tokens(text):
    """Roughly how a tokenizer sees text: one token per CJK character, ~3.5 characters per token else."""
    cjk = sum("\u4e00" <= ch <= "\u9fff" for ch in text)
    return cjk + round((len(text) - cjk) / 3.5)


class DemoCredential(CredentialBase):
    type: Literal["harness_demo"] = "harness_demo"

    @classmethod
    def get_chat_model_class(cls):
        return DemoModel


class DemoModel(ChatModelBase):
    type = "harness_demo_model"

    class Parameters(BaseModel):
        # "realistic" reports usage in the magnitude of a hosted model, so budget paths can be exercised.
        usage: Literal["fixed", "realistic"] = "fixed"

    def __init__(self, credential, model, parameters=None):
        parameters = self.Parameters.model_validate(parameters or {})
        super().__init__(
            credential=credential,
            model=model,
            parameters=parameters,
            stream=False,
            context_size=32000,
        )
        self.formatter = OpenAIChatFormatter()

    @classmethod
    def list_models(cls, custom_yaml_dir=None):
        return [
            ModelCard(
                name="demo",
                label="本地工单验收",
                status="active",
                model_class=cls.type,
                context_size=32000,
                output_size=1024,
                parameter_schema=cls.Parameters.model_json_schema(),
                parameters_overrides={},
            )
        ]

    def _usage(self, functions, messages, item):
        if self.parameters.usage != "realistic":
            return ChatUsage(input_tokens=16, output_tokens=8, time=0)
        # A hosted model re-sends its whole prompt on every call: tools, system prompt and history.
        prompt = json.dumps(functions, ensure_ascii=False) + json.dumps(
            [m.model_dump(mode="json") for m in messages], ensure_ascii=False
        )
        tokens = _tokens(prompt)
        return ChatUsage(
            input_tokens=tokens,
            output_tokens=_tokens(item.text if isinstance(item, TextBlock) else item.input) + 60,
            cache_input_tokens=round(tokens * 0.75),
            time=0,
        )

    async def _call_api(self, model_name, messages, **kwargs):
        results = {}
        for msg in messages:
            if msg.role == "user" and msg.get_content_blocks("text"):
                results.clear()
            for block in msg.get_content_blocks("tool_result"):
                result = block.output
                if not isinstance(result, str):
                    result = " ".join(x.text for x in result if isinstance(x, TextBlock))
                results[block.name] = (block.state, result)

        def call(tool_name, **arguments):
            return ToolCallBlock(
                id=uuid.uuid4().hex, name=tool_name, input=json.dumps(arguments, ensure_ascii=False)
            )

        # Like a hosted model's adapter, only the schemas the tool choice allows are sent.
        only = getattr(kwargs.get("tool_choice"), "tools", None)
        functions = [
            tool.get("function", {})
            for tool in kwargs.get("tools") or []
            if not only or tool.get("function", {}).get("name") in only
        ]
        if any(
            b.text.startswith("ticket-review-v1/")
            for m in messages
            if m.role == "system"
            for b in m.get_content_blocks("text")
        ):
            from .ticket_review import demo_answer

            payload = json.loads(messages[-1].get_content_blocks("text")[0].text)
            item = TextBlock(text=demo_answer(payload))
        elif any(
            fn.get("name") == "generate_structured_output"
            and set(fn.get("parameters", {}).get("properties", {})) == {"title"}
            for fn in functions
        ):
            prompt = messages[-1].get_content_blocks("text")[0].text
            opening = prompt.partition("\n\n")[2] or prompt
            item = call("generate_structured_output", title=" ".join(opening.split())[:48])
        elif getattr(kwargs.get("tool_choice"), "mode", None) == "none":
            item = TextBlock(text="本轮工具调用已按预算结束。")
        elif any(fn.get("name") == "submit_conclusion" for fn in functions):
            prompt = "\n".join(
                b.text for m in messages if m.role == "system" for b in m.get_content_blocks("text")
            )
            source = "input" if "本次已上传 input" in prompt else "goal"
            skill = "skill/evidence-analysis/SKILL.md"
            rules = []
            if f"用户选定的技能材料 {skill}" in prompt:
                # Use only the three numbered rules belonging to this shipped offline fixture.
                rules = re.findall(
                    r"(?m)^\d+\. [^\n]+", prompt.split(f"用户选定的技能材料 {skill}", 1)[1]
                )[:3]
            tools = {fn.get("name") for fn in functions}
            question = next(
                (
                    b.text
                    for m in reversed(messages)
                    if m.role == "user"
                    for b in m.get_content_blocks("text")
                ),
                "",
            )
            if any(
                results.get(n, (None,))[0] == "success"
                for n in ("run_managed_skill", "submit_conclusion")
            ):
                item = TextBlock(text="离线验收结论已提交。")
            elif "read_source" not in tools and "read_source" not in results:
                # Past the budget only the conclusion can be submitted, and nothing was read yet.
                item = TextBlock(text="执行预算已用完，材料尚未读取。")
            elif question.strip() in GREETINGS:
                # Ordinary chat ends with the model's own final text.
                item = TextBlock(text="你好！我可以帮你分析材料或执行技能。")
            elif "run_managed_skill" in tools and question.startswith("生成科研态势报告"):
                item = call("run_managed_skill", name="research-landscape-report", domain="")
            elif "read_source" not in results:
                item = call("read_source", source=source)
            elif rules and "plan_delivery" not in results:
                item = call(
                    "plan_delivery", rules=[{"source": skill, "quote": rule} for rule in rules]
                )
            else:
                quotes = [
                    line[:120] for line in results["read_source"][1].splitlines() if line.strip()
                ][:5]
                material = [{"source": source, "quote": q} for q in quotes]
                item = call(
                    "submit_conclusion",
                    conclusion="已核对的材料：" + "；".join(quotes),
                    evidence=material + [{"source": skill, "quote": r} for r in rules],
                    checks=[
                        {"rule": i + 1, "finding": "已对照提供的原文核对。", "evidence_index": 1}
                        for i in range(len(rules))
                    ],
                    limitations="离线测试模型仅验证引文和执行流程。",
                )
        elif any(state != "success" for state, _ in results.values()):
            item = TextBlock(text="本轮操作未完成，请查看工具回执。")
        elif "TaskCreate" not in results:
            item = call(
                "TaskCreate",
                subject="核对工单并交付报告",
                description="查询工单、确认发布、核对回执。",
            )
        elif "lookup_ticket" not in results:
            item = call("lookup_ticket", number="DEMO-1")
        elif "publish_report" not in results:
            item = call("publish_report", text="# 工单核对报告\n\n" + results["lookup_ticket"][1])
        elif "TaskUpdate" not in results:
            task = re.search(r"id=(\d+)", results["TaskCreate"][1])
            if task is None:
                raise ValueError("Expected a task id from TaskCreate")
            item = call("TaskUpdate", task_id=task.group(1), status="completed")
        else:
            item = TextBlock(text="本地验收结果：" + results["publish_report"][1])
        return ChatResponse(content=[item], is_last=True, usage=self._usage(functions, messages, item))
