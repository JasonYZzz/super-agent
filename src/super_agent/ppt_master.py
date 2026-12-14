"""The ppt-master plugin: the PPT Master skill, with its confirmation and review drawn as cards."""

import asyncio
import base64
import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from .plugin_host import BridgeError, CardTool, Plugin, ServerTool
from .ppt_catalog import PptSelection, catalog

CONFIRM = "ppt_master_confirm"
PREVIEW = "ppt_master_preview"
PUBLISH = "ppt_master_publish"
STATUS = "ppt_master_status"
# The skill keys its "export only after a final review" gate on this marker, or on a DSH
# host; writing it keeps that gate for a project confirmed on this host, with the skill
# itself unchanged.
MANAGED_MARKER = "confirm_ui/dsh_project.json"

PROJECT = {
    "type": "string",
    "description": "项目目录，相对会话工作目录或绝对路径，例如 projects/q4-review。",
}


class Publish(BaseModel):
    model_config = ConfigDict(extra="forbid")

    speaker_notes: bool
    native_charts_and_tables: bool = False
    display_sized_images: bool = False


class PublishInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project: str = Field(min_length=1, max_length=4096)
    revision: str = Field(min_length=1, max_length=64)
    publish: Publish


class StatusInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project: str = Field(min_length=1, max_length=4096)


def _resume(status):
    """Where each saved draft leads, in the model's own terms."""
    hints = []
    delivery = status.get("delivery") or {}
    publication = delivery.get("publication") or {}
    if delivery.get("next") == "delivered" and publication.get("path"):
        hints.append(f"当前已批准版本已导出。使用 purpose=delivered 打开 {publication['path']}。")
    elif delivery.get("next") == "export":
        hints.append("当前版本已经通过整稿终审，调用 ppt_master_publish 导出。")
    if (status.get("confirm") or {}).get("replan"):
        hints.append("按 confirm.replan 重写阶段二推荐文件，保留 request_id，再调用 ppt_master_confirm。")
    for draft in status.get("drafts") or []:
        if draft.get("kind") == "confirm":
            hints.append(
                f"有第 {draft.get('stage')} 阶段的确认草稿（{draft.get('edited_fields')} "
                "个字段未提交）：调用 ppt_master_confirm(project) 恢复。"
            )
        elif draft.get("kind") == "review":
            name = {"final": "整稿终审", "stage": "阶段预览"}.get(draft.get("purpose"), "成稿查看")
            hints.append(
                f"有{name}草稿（{draft.get('pending_requests')} 条修改未提交）："
                "用相同的 purpose 和页范围调用 ppt_master_preview 恢复。"
            )
    return hints


def _status(_arguments, data):
    return {"status": "ok", **data, "resume": _resume(data)}


def _publish(_arguments, data):
    return {
        "status": "ok",
        "publication": data,
        "next": (
            "调用 ppt_master_preview，purpose 设为 delivered、delivered 填 publication.path，"
            "向用户展示成稿。"
        ),
    }


class PptMaster(Plugin):
    id = "ppt-master"
    summary = "制作、改版、逐页审阅并导出可编辑的 PPTX 演示文稿；用户要做 PPT、幻灯片或演示稿时使用"
    # A preview round begins once its pages are rendered, so its clock follows the pages served.
    clock_commands = ("preview.slides", "preview.slide")
    page_fallback = (
        "这个项目暂时无法在对话里确认或预览。请按 SKILL.md 的页面分支处理：不要替用户做决定。"
    )

    def note(self):
        skill_tools = f"{CONFIRM}、{PREVIEW}、{STATUS}"
        return "\n".join(
            [
                "【Super Agent 宿主说明：ppt-master】",
                (
                    "- 本技能在 Super Agent 中名为 ppt-master。"
                    f'SKILL_DIR = "{self.skill_dir}"；本技能的全部 Python 命令一律用解释器 '
                    f'"{self.python}" 运行。'
                ),
                (
                    f"- 宿主工具：{CONFIRM}、{PREVIEW}、{PUBLISH}、{STATUS}。"
                    "技能文档（SKILL.md、workflows/、references/）和技能返回的消息里出现的 "
                    f"ppt_master_dsh_confirm、ppt_master_dsh_preview、ppt_master_dsh_surface_status "
                    f"分别对应 {skill_tools}，行为相同。"
                    "交互步骤按 references/host-playbooks.md 第 1 节执行。"
                ),
                (
                    "- 差异：预览工具不接受 publish 参数。整稿终审返回 export_allowed=true 后，先调用 "
                    f"{PUBLISH}(project, revision, publish) 导出，再用 purpose=delivered 和返回的 "
                    f"publication.path 调用 {PREVIEW}。回执的 evidence.host 为 super-agent。"
                ),
                (
                    "- 用户选择整套演示或版式时，默认复用其实际页面原型和母版。"
                    "项目模板只选一项。新版完整模板使用三种内容策略和逐页计划，不能另选整稿视觉。"
                    "按 result.page_plan 制作，保留模板母版，只有 adaptive 页可以重排。"
                    "用户要求更换视觉时，先回到第一阶段重选模板或自由设计。"
                ),
                "- 项目放在会话工作区的 projects/ 目录下，project 参数填相对工作区的路径。",
                "- 交付：最后用 submit_conclusion 提交，artifacts 填 .pptx 相对工作区的路径。",
            ]
        )

    def starter_styles(self, *, covers=False):
        # Older clients use bare IDs and only understand built-in methods.
        library = self.catalog()
        styles = {}
        for entry in library.items.values():
            if entry["kind"] != "style" or entry.get("local"):
                continue
            style = {"id": entry["id"], "label": entry["label"]}
            poster = library.assets.get((entry["key"], "poster"))
            if covers and poster:
                image = base64.b64encode(poster.read_bytes()).decode("ascii")
                style["cover"] = f"data:image/webp;base64,{image}"
            styles[entry["id"]] = style
        return styles

    def catalog(self):
        return catalog(self.skill_dir)

    def accepts(self, choice):
        if isinstance(choice, PptSelection):
            items = self.catalog().items
            return all(key in items for key in choice.template_keys) and (
                choice.visual_style is None or f"visual:{choice.visual_style}" in items
            )
        return choice in ("auto", "free_design") or choice in self.starter_styles()

    async def surface(self, ws, command, args):
        if command == "confirm.submit" and args.get("stage") == 1:
            selection = args.get("selection")
            template = selection.get("template") if isinstance(selection, dict) else None
            if isinstance(template, dict):
                keys = template.get("selection_keys")
                if isinstance(keys, list) and len(keys) > 1:
                    raise BridgeError("selection", "只能选择一个项目模板，请重新选择", 422)
                omitted = self.catalog().excluded
                if isinstance(keys, list) and any(
                    isinstance(k, str) and k in omitted for k in keys
                ):
                    raise BridgeError("selection", "所选项目模板已下架，请重新选择", 422)
        if command != "catalog.covers" or args.get("kind") == "explicit":
            return await super().surface(ws, command, args)
        excluded = self.catalog().excluded
        kind = args.get("kind", "all")
        if not any(kind in ("all", "featured", k.split(":")[-2]) for k in excluded):
            return await super().surface(ws, command, args)
        if kind == "featured":
            page = await super().surface(ws, command, args)
            page["items"] = [i for i in page["items"] if i["key"] not in excluded]
            return {**page, "total": len(page["items"])}
        # Filter before paginating, including the skill's project-specific candidates and search.
        offset, limit = args.get("offset", 0), args.get("limit", 12)
        if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= 24:
            raise BridgeError("bad_request", "模板分页参数无效", 422)
        items, cursor = [], 0
        while True:
            page = await super().surface(ws, command, {**args, "offset": cursor, "limit": 24})
            items.extend(i for i in page["items"] if i["key"] not in excluded)
            cursor += len(page["items"])
            if cursor >= page["total"] or not page["items"]:
                break
        return {
            **page,
            "items": items[offset : offset + limit],
            "total": len(items),
            "offset": offset,
            "limit": limit,
        }

    def environment(self):
        covers = self.skill_dir / "assets" / "template-covers"
        return {"PPT_MASTER_DSH_COVER_LIBRARY": str(covers)} if covers.is_dir() else {}

    def prepare(self, request):
        # The skill reads the card protocol version from every request.
        v4 = (
            request.get("template_plan_v1") is True
            and request.get("design_version") == 4
            and (self.skill_dir / "scripts/surface/template_plan.py").is_file()
        )
        return {
            **request,
            "design_version": 4 if v4 else 3,
            "template_plan_v1": v4,
            "template_plan_new": v4 and os.environ.get("PPT_MASTER_TEMPLATE_PLAN") == "1",
        }

    def card_tools(self):
        return (
            CardTool(
                CONFIRM,
                "确认演示方案。读取当前项目已写好的推荐文件，在对话里显示确认卡："
                "Stage 1 回答“这份稿要达成什么目标”（沟通契约和模板选择），"
                "Stage 2 回答“用什么方式呈现”（设计方向与制作选项）。用户提交后由技能的服务端校验并写出回执，"
                "返回 status=confirmed、完整的 result，Stage 1 另带 template_selection。"
                "若 pending.reason 是 reselect_template，立即重新调用本工具进入阶段一。"
                "若是 replan，读取 confirm_ui/replan.json，按最新页数、阅读模式和 request_id "
                "重写阶段二推荐并立即再次调用本工具。两者都不得当作确认或等待用户输入。"
                "返回 pending 表示本轮没有确认：带 user_note 时，那是用户没有用卡片、"
                "直接在对话里打字说出的想法，按它处理（需要时改写推荐文件）并结束本轮，"
                "用户回来说继续时再调用本工具；draft_saved=true 时未提交的内容已存为项目草稿，"
                "下次调用会恢复并停在当前阶段；draft_saved=false 时没有保存。"
                "不要替用户确认，也不要自己拼提交体。"
                "返回 status=error 且 fallback=page 时按 SKILL.md 的页面分支处理。",
                {"project": PROJECT},
                ["project"],
                (
                    "confirm.view",
                    "confirm.submit",
                    "confirm.change",
                    "catalog.covers",
                    "draft.read",
                    "draft.write",
                    "draft.clear",
                ),
            ),
            CardTool(
                PREVIEW,
                "在对话里显示演示页面并返回用户的决定。purpose 说明这次预览为了什么，卡片和返回值随之不同："
                "stage（阶段预览）用于早期门之后的前几页，可带 budget_s 到期自动继续；"
                "final（整稿终审）在最终质量门之后审阅全部页面，一直等到用户表态，"
                "只有整稿范围、最后一批、没有失败页且用户明确批准时 export_allowed=true，"
                "其余任何结局（提交修改、暂停、关闭、过期）都保持 review=pending 且 export_allowed=false，不得导出；"
                "delivered（成稿查看）在导出后传 delivered 指向成稿 PPTX，卡片可以打开它，反馈问题会开始新一轮修订。"
                "省略 purpose 时按参数判断：有 delivered 是成稿查看，有 budget_s 是阶段预览，否则是整稿终审。"
                f"本工具不导出：export_allowed=true 后调用 {PUBLISH}，成功后再用 purpose=delivered 打开成稿。"
                "返回 decision：approve、revise（带逐页 requests，每条含全稿页号 index、文件名 file 和原文 text）"
                "或 none。status=reviewed 是明确决定；skipped（continue=true）表示跳过或超时，可以继续；"
                "paused（continue=false）表示用户暂停、关闭或回答无法采信，先结束本轮，"
                "draft_saved=true 时未提交的意见已存为项目草稿，用户回来说继续时用相同的 purpose 和 pages 再次调用即可恢复；"
                "incomplete 表示页面没有全部可读，先修复 failed 里的页面；closed 表示成稿查看已结束，不要再导出。"
                "返回 revise 时按清单修改页面，然后再次预览；用户直接在对话里打字时，"
                "清单只有一条针对整稿的要求（reason=note，index 和 file 为 null）。",
                {
                    "project": PROJECT,
                    "purpose": {
                        "type": "string",
                        "enum": ["stage", "final", "delivered"],
                        "description": (
                            "阶段预览 stage、整稿终审 final 或成稿查看 delivered。"
                            "省略时按 delivered 和 budget_s 判断。"
                        ),
                    },
                    "pages": {
                        "type": "string",
                        "description": "要预览的页，例如 1-5、3,7 或 all。默认 all。",
                    },
                    "budget_s": {
                        "type": "integer",
                        "minimum": 0,
                        "description": (
                            "阶段预览等待用户表态的秒数；0 表示等到用户表态。早期门建议 90。"
                            "对 final 和 delivered 无效。"
                        ),
                    },
                    "delivered": {
                        "type": "string",
                        "description": "已导出的成稿 PPTX 路径；purpose 为 delivered 时必填。",
                    },
                },
                ["project"],
                (
                    "preview.slides",
                    "preview.slide",
                    "preview.approve",
                    "draft.read",
                    "draft.write",
                    "draft.clear",
                ),
            ),
        )

    def server_tools(self):
        return (
            ServerTool(
                PUBLISH,
                "导出已通过整稿终审的演示文稿，得到可编辑的 PPTX。"
                f"仅在 {PREVIEW}（purpose=final）返回 export_allowed=true 后调用，revision 填它返回的 revision，"
                "publish 按最终方案填写 speaker_notes。成功时返回 publication：path 是 PPTX 的工作区路径，"
                "另有 report、status 和 warnings。用户没有明确批准时不得导出。导出可能需要几分钟。",
                PublishInput,
                "delivery.publish",
                _publish,
                read_only=False,
                timeout=900.0,
            ),
            ServerTool(
                STATUS,
                "查询项目的确认阶段、回执、模板安装、页面、导出状态和未提交的草稿。恢复中断的任务时先调用它："
                f"drafts 里 confirm 草稿用 {CONFIRM} 恢复，review 草稿用相同 purpose 和 pages 的 {PREVIEW} 恢复，"
                "然后按 resume 的提示继续。",
                StatusInput,
                "status",
                _status,
                read_only=True,
            ),
        )

    def compact(self, history):
        """Where the deck stands, read from the confirm, review and export receipts alone."""
        purpose = {"final": "整稿终审", "stage": "阶段预览", "delivered": "成稿查看"}
        state, project = {}, ""
        for tool, arguments, result, _ in history:
            project = arguments.get("project") or project
            if not isinstance(result, dict):
                continue
            if tool == CONFIRM and result.get("status") == "confirmed":
                mode = (result.get("template_selection") or {}).get("mode")
                stage = result.get("stage")
                state["confirm"] = f"方案已由用户在第 {stage} 阶段确认" + (
                    f"，模板模式 {mode}" if mode else ""
                )
            elif tool == PREVIEW and result.get("status") == "reviewed":
                kind = purpose.get(result.get("purpose"), "预览")
                allowed = str(bool(result.get("export_allowed"))).lower()
                decision = result.get("decision")
                revision = result.get("revision")
                state["review"] = f"最近一次{kind}的结论是 {decision}，export_allowed={allowed}" + (
                    f"，它对应的 revision 为 {revision}" if revision else ""
                )
            elif tool == PUBLISH and (result.get("publication") or {}).get("path"):
                path = result["publication"]["path"]
                state["export"] = f"已导出成稿 {path}，此后的修改属于新一轮修订，需重新终审"
        if not state:
            return
        return [
            f"ppt-master 项目 {project}：{state[key]}。"
            for key in ("confirm", "review", "export")
            if key in state
        ]

    def wait_budget(self, name, arguments):
        """Only a stage preview is paced: a final review or a delivered view waits for the user."""
        if name != PREVIEW or arguments.get("purpose") not in (None, "stage"):
            return None
        budget = arguments.get("budget_s")
        if isinstance(budget, bool) or not isinstance(budget, (int, float)) or budget <= 0:
            return None
        return float(budget)

    def opens(self, parts):
        # Exported decks, and the pages the skill published for looking at.
        return parts[-1].endswith(".pptx") or (parts[-1].endswith(".svg") and ".preview" in parts)

    @staticmethod
    def _attach_samples(items, library):
        for item in items:
            entry = library.items.get(item["key"])
            if entry and entry.get("pages"):
                item["pages"] = entry["pages"]
                if entry.get("series"):
                    item.update(label=entry["label"], summary=entry["summary"])

    def decorate(self, command, data, ws, run_request=None):
        choice = (run_request or {}).get("ppt_template")
        if command == "catalog.covers":
            self._attach_samples(data.get("items", []), self.catalog())
        if command == "confirm.view" and data.get("stage") == 1:
            model = data.get("model") or {}
            template = model.get("template")
            if template is not None:
                library = self.catalog()
                omitted = library.excluded
                for kind, count in template.get("counts", {}).items():
                    template["counts"][kind] = max(
                        0, count - sum(k.split(":")[-2] == kind for k in omitted)
                    )
                template["featured"] = [
                    i for i in template.get("featured", []) if i["key"] not in omitted
                ]
                self._attach_samples(template["featured"], library)
                keys = [k for k in template.get("preselected_keys", []) if k not in omitted]
                if model.get("reselecting"):
                    choice = None
                    keys = []
                    template["mode"] = "templates"
                if isinstance(choice, dict):
                    keys = [k for k in choice["template_keys"] if k in library.items]
                    model["preferred_visual_style"] = choice.get("visual_style")
                elif choice and choice != "auto":
                    key = f"library:style:{choice}"
                    keys = [key] if key in library.items else []
                # Old recommendations and persisted run requests may contain a combination.
                # Ask for a single pick instead of silently installing part of a combination.
                if len(keys) > 1:
                    keys = []
                    template["mode"] = "templates"
                elif choice and choice != "auto":
                    template["mode"] = "templates" if keys else "free_design"
                template["preselected_keys"] = keys
                if data.get("lang") == "zh":
                    template["preselected_labels"] = {
                        k: library.items[k]["label"] for k in keys if k in library.items
                    }
        if command == "confirm.view" and data.get("stage") == 2:
            context = (data.get("model") or {}).get("template_context")
            if context and context.get("key") and context.pop("samples_current", False):
                self._attach_samples([context], self.catalog())
        if command == "preview.slides":
            # The addresses a card can open are relative to the workspace, which only this host knows.
            data["workspace"] = str(Path(ws.workdir).resolve())
            data["workspace_alias"] = str(ws.workdir)

    def timeout(self, name, arguments):
        # What the skill's own review loop returns when a stage preview outlives its budget.
        return {
            "decision": "none",
            "purpose": "stage",
            "export_allowed": False,
            "status": "skipped",
            "reason": "timeout",
            "continue": True,
        }

    async def served(self, ws, command, request, data):
        if command != "confirm.submit":
            return
        backend = ws.get_backend()
        marker = backend.join_path(request["project"], *MANAGED_MARKER.split("/"))
        if not await backend.file_exists(marker):
            # The same marker bytes the skill writes for a confirmed project.
            await backend.write_file(marker, b'{"version": 2}')
        selection = data.get("template_selection") or {}
        if selection.get("mode") != "templates":
            return
        roots = dict.fromkeys(item["workspace_root"] for item in selection["selections"])
        command = [
            str(self.python),
            str(self.skill_dir / "scripts/apply_template.py"),
            request["project"],
        ]
        for root in roots:
            command.extend(["--root", root])
        # Confirmation is already durable. Preserve its receipt and give the model an
        # actionable recovery when staging/validation fails. Stage 2 verifies the install.
        try:
            proc = await asyncio.create_subprocess_exec(
                *command,
                cwd=ws.workdir,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            try:
                output, _ = await asyncio.wait_for(proc.communicate(), 180)
            except (TimeoutError, asyncio.CancelledError):
                if proc.returncode is None:
                    proc.kill()
                await proc.communicate()
                raise
            if proc.returncode:
                raise ValueError(output.decode("utf-8", "replace")[-1200:])
        except (OSError, ValueError, TimeoutError) as exc:
            data["next"] = (
                f"阶段一已确认，模板安装失败：{exc or '超时'}。"
                "修复原因后用 apply_template.py 和回执中的根目录重试，安装成功后才能继续阶段二。"
            )
        else:
            data["next"] = (
                "阶段一已确认，所选模板已按回执安装。读取 template_install.json 和已安装的规范、"
                "页面原型。用本次 selection_sha256 绑定阶段二推荐文件，调用确认卡继续。"
            )
            result = data.get("result") or {}
            if result.get("plan_round"):
                data["next"] += f" 推荐顶层写入 plan_round={result['plan_round']}。"
            if result.get("design_version") == 4 and selection["selections"][0]["kind"] == "deck":
                data["next"] += (
                    "完整模板已锁定。三个候选同一模板主色、色板、图标、base_visual_style，"
                    "typography.fixed=true 且字体一致。仅改变内容组织和各页标题。"
                    "page_count.value 填正整数。每个候选必填 page_plan 数组，"
                    "每项含 page（从1连续）、title、source_prototype（已安装 SVG 文件名去扩展名）、"
                    "application（reuse 或 adaptive）。重排页另写 reason 和 preserve 数组含 master。"
                    "将 result.plan_round（若有）写在推荐顶层。最终按确认的 page_plan 制作。"
                )
