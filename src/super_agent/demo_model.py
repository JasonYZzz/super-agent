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
DECK = "projects/demo-deck"
# How long the offline deck's stage preview waits for a look before it carries on.
STAGE_BUDGET = 45


def _deck(call, results, seen):
    """The offline deck, step by step: read the plugin's skill, confirm, look, export, deliver."""

    def data(name):
        # A server tool's receipt is followed by the note naming its saved observation.
        try:
            return json.JSONDecoder().raw_decode(results[name][1])[0]
        except (KeyError, TypeError, ValueError):
            return None

    if "load_skill" not in results:
        return call("load_skill", name="ppt-master")
    if "ppt_master_status" not in results:
        return call("ppt_master_status", project=DECK)
    if "ppt_master_confirm" not in results:
        return call("ppt_master_confirm", project=DECK)
    confirm = data("ppt_master_confirm") or {}
    if confirm.get("status") != "confirmed":
        # What the user typed instead of the card is honoured in words, and the turn ends there
        # until they come back: the skill's playbook has a pending confirmation end the turn.
        if confirm.get("user_note"):
            return TextBlock(text=f"已记下你的备注：{confirm['user_note']}。回来说继续时再确认方案。")
        return TextBlock(text="演示方案没有得到确认，离线验收到此结束。")
    looks = seen.get("ppt_master_preview", 0)
    if looks == 0:
        return call(
            "ppt_master_preview", project=DECK, purpose="stage", pages="1-2", budget_s=STAGE_BUDGET
        )
    if looks == 1:
        return call("ppt_master_preview", project=DECK, purpose="final", pages="all")
    look = data("ppt_master_preview") or {}
    publication = (data("ppt_master_publish") or {}).get("publication") or {}
    if looks == 2:
        if "ppt_master_publish" in results:
            if not publication.get("path"):
                return TextBlock(text="导出没有成功，离线验收到此结束。")
            return call(
                "ppt_master_preview",
                project=DECK,
                purpose="delivered",
                delivered=publication["path"],
            )
        approved = (
            look.get("status") == "reviewed"
            and look.get("export_allowed")
            and look.get("revision")
        )
        if not approved:
            return TextBlock(text="整稿没有通过终审，离线验收不导出。")
        return call(
            "ppt_master_publish",
            project=DECK,
            revision=look["revision"],
            publish={"speaker_notes": False},
        )
    # Delivery takes a path relative to the workspace; the skill reports an absolute one.
    exported = publication.get("path", "").replace("\\", "/").split(DECK + "/", 1)
    if look.get("status") != "closed" or len(exported) != 2:
        return TextBlock(text="成稿没有正常结束查看，离线验收不交付。")
    return call(
        "submit_conclusion",
        conclusion="离线验收：演示稿已按确认的方案导出。",
        artifacts=[f"{DECK}/{exported[1]}"],
    )


def _summary(messages):
    """A continuation summary of what it is given, as the offline model writes one."""
    calls = [b.name for m in messages for b in m.get_content_blocks("tool_call")]
    asks = [
        b.text
        for m in messages[:-1]
        if m.role == "user"
        for b in m.get_content_blocks("text")
        if not b.text.startswith("<previous-summary>")
    ]
    return {
        "task_overview": (asks[-1][:400] if asks else "（记录中没有用户请求）"),
        "current_state": "已调用的工具：" + "、".join(dict.fromkeys(calls))
        if calls
        else "尚无工具调用",
        "important_discoveries": "离线测试模型的摘要只汇总工具名称和用户原文。",
        "next_steps": "继续尚未完成的步骤。",
        "context_to_preserve": "用户原文：" + (asks[-1][:400] if asks else "（无）"),
    }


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
                label="本地项目简报验收",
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
        # How many times each tool answered since the user's last message.
        seen = {}
        for msg in messages:
            if msg.role == "user" and msg.get_content_blocks("text"):
                results.clear()
                seen = {}
            for block in msg.get_content_blocks("tool_result"):
                result = block.output
                if not isinstance(result, str):
                    result = " ".join(x.text for x in result if isinstance(x, TextBlock))
                results[block.name] = (block.state, result)
                seen[block.name] = seen.get(block.name, 0) + 1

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
        offered = {f.get("name") for f in functions}
        last = next((msg.get_text_content() for msg in reversed(messages) if msg.role=="user"),"")
        if "delegate_work" in offered and last.startswith("镜湖交还 "):
            if "delegate_work" in results:
                item=TextBlock(text="正在等待验收。")
            else:
                item=call("delegate_work",tasks=[json.loads(last.split(" ",1)[1])])
        elif "report_work" in offered and last.startswith("镜湖文件"):
            if "read_project_file" not in results:
                item=call("read_project_file",path="fix.md")
            elif "edit_project_file" not in results and "edit_project_file" in offered:
                item=call("edit_project_file",path="fix.md",text="reviewed patch")
            elif "report_work" not in results:
                item=call("report_work",decision="answer",text="镜湖文件已核对",limitations="未实测")
            else:
                item=TextBlock(text="完成文件检查。")
        elif "delegate_work" in offered and last.startswith("请复核以下成员回执") and "镜湖文件" in last:
            item=TextBlock(text="已核对镜湖文件的差异，未实测。")
        elif "delegate_work" in offered and last.startswith("镜湖离线演练 "):
            if "delegate_work" in results:
                item=TextBlock(text="已分派，正在等待三位成员。")
            else:
                item=call("delegate_work",tasks=[
                    {"agent_id":aid,"goal":"镜湖样例 "+str(i),"requires_approval":i==2}
                    for i,aid in enumerate(last.split()[1:])])
        elif "report_work" in offered and last.startswith("镜湖样例 "):
            if "report_work" in results:
                item=TextBlock(text="已提交样例检查。")
            else:
                item=call("report_work",decision="answer",text=last+" 核对完成。",
                          evidence="离线样本",limitations="尚未实测")
        elif "delegate_work" in offered and last.startswith("请复核以下成员回执") and "镜湖样例" in last:
            item=TextBlock(text="三份镜湖样例均已核对，尚未实测。")
        elif messages and messages[0].get_text_content().startswith("group-discussion-v1"):
            payload = json.loads(messages[-1].get_content_blocks("text")[0].text)
            request = payload["request"]
            if payload["answer"]:
                item = TextBlock(text="已收到补充：" + payload["answer"])
            elif payload.get("evidence") is not None:
                item = TextBlock(
                    text="汇总："
                    + "；".join(r["name"] + " " + r["text"][:150] for r in payload["evidence"])
                )
            elif payload.get("kind") == "ask":
                decline = "拒绝" in request
                item = call(
                    "reply_peer",
                    decision="decline" if decline else "answer",
                    text="资料不足。" if decline else "已核对同伴请求。",
                )
            elif payload.get("kind") == "receipt":
                item = TextBlock(text="同伴回执：" + payload["trigger"][:500])
            elif payload.get("kind"):
                item = TextBlock(text="已核对同伴请求。")
            elif payload.get("peers") and "请教" in request:
                item = call(
                    "request_peer", name=payload["peers"][0], kind="ask", text="请核对进度。"
                )
            elif payload.get("peers") and "接力" in request:
                item = TextBlock(text="@" + payload["peers"][0] + " 请核对进度。")
            elif "发布" in request:
                item = call("publish_group_note", text="# 群组简报\n\n" + request)
            elif "提问" in request:
                item = call("ask_group_user", text="请补充本次讨论的时间范围。")
            else:
                item = TextBlock(
                    text="已收到："
                    + (request or "图片")
                    + "。可参考的群记录 "
                    + str(len(payload["quoted_history"]))
                    + " 条。"
                )
        elif any(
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
        elif any(
            fn.get("name") == "generate_structured_output"
            and "task_overview" in fn.get("parameters", {}).get("properties", {})
            for fn in functions
        ):
            # The context engine's summary request for the work behind a checkpoint.
            item = call("generate_structured_output", **_summary(messages))
        elif getattr(kwargs.get("tool_choice"), "mode", None) == "none":
            item = TextBlock(text="本轮工具调用已按预算结束。")
        elif any(fn.get("name") == "submit_conclusion" for fn in functions):
            prompt = "\n".join(
                b.text for m in messages if m.role == "system" for b in m.get_content_blocks("text")
            )
            source = "input" if "本次已上传 input" in prompt else "goal"
            if source == "goal" and "来源标识为 revision/material" in prompt:
                source = "revision/material"
            selected = re.search(
                r"用户选定的技能材料 (skill/(?:evidence-analysis|project-brief|decision-review)/SKILL.md)",
                prompt,
            )
            skill = selected[1] if selected else "skill/evidence-analysis/SKILL.md"
            rules = []
            if f"用户选定的技能材料 {skill}" in prompt:
                # The offline provider exercises the three numbered rules in the selected fixture.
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
            elif "ppt_master_confirm" in tools and question.startswith("演示 ppt-master"):
                item = _deck(call, results, seen)
            elif "read_source" not in tools and "read_source" not in results:
                # Past the budget only the conclusion can be submitted, and nothing was read yet.
                item = TextBlock(text="执行预算已用完，材料尚未读取。")
            elif question in {
                "请将 release-notes 的会议材料整理成简报。",
                "生成本次待审阅的项目简报",
                "整理本周项目进展并发布简报",
                "在简报里加一段摘要",
            }:
                revision = question == "在简报里加一段摘要"
                ref = re.search(r'"source": "(output/[a-f0-9]+)"', prompt)
                if any(state != "success" for state, _ in results.values()):
                    item = TextBlock(text="本轮操作未完成，请查看工具回执。")
                elif revision and not ref:
                    item = TextBlock(text="没有已发布的简报。")
                elif revision and "read_source" not in results:
                    item = call("read_source", source=ref[1], for_revision=True)
                elif "publish_report" not in results:
                    if revision:
                        item = call(
                            "publish_report", source=ref[1],
                            text=results["read_source"][1] + "\n\n## 摘要\n本周进展已整理。",
                        )
                    else:
                        item = call("publish_report", text="# 项目进展简报\n\n" + question)
                else:
                    published, _ = json.JSONDecoder().raw_decode(results["publish_report"][1])
                    if revision:
                        item = TextBlock(text="已在简报中补充摘要，原版仍可在预览里查看。")
                    elif question.startswith("整理本周"):
                        item = TextBlock(text="项目进展简报已整理完成。")
                    else:
                        item = TextBlock(text="本地验收结果：" + json.dumps(published))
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
                subject="整理会议材料并交付简报",
                description="整理原文、确认发布、核对回执。",
            )
        elif "publish_report" not in results:
            note = next(
                (
                    b.text
                    for m in reversed(messages)
                    if m.role == "user"
                    for b in m.get_content_blocks("text")
                    if b.text.strip()
                ),
                "尚未提供会议记录。",
            )
            item = call("publish_report", text="# 项目进展简报\n\n用户提供的材料：\n" + note)
        elif "TaskUpdate" not in results:
            task = re.search(r"id=(\d+)", results["TaskCreate"][1])
            if task is None:
                raise ValueError("Expected a task id from TaskCreate")
            item = call("TaskUpdate", task_id=task.group(1), status="completed")
        else:
            item = TextBlock(text="本地验收结果：" + results["publish_report"][1])
        return ChatResponse(
            content=[item], is_last=True, usage=self._usage(functions, messages, item)
        )
