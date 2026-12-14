"""Map ordinary chat turns onto the user's assistant, its pinned skills and durable replies."""

import json
import re

from fastapi import HTTPException

from .run_credentials import contains_credential, credential_requested
from .run_files import BRIEF_TEMPLATES, PPT, REPORT, report_domain
from .run_store import TERMINAL
from .runs import OPTIONAL_LIMITS, NewRun, body_hash


def formats(text):
    """Explicit reading formats in the user's message."""
    return [
        name
        for name, pattern in (("docx", r"\b(?:word|docx)\b"), ("html", r"\bhtml\b"))
        if re.search(pattern, text, re.IGNORECASE | re.ASCII)
    ]


async def report_parent(core, owner, session_id):
    cursor = None
    while True:
        history = await core.store.recent(owner, session_id, before=cursor)
        for row in history:
            if row["state"] == "succeeded" and REPORT in row["data"]["skills"]:
                return row["id"]
        if len(history) < 100:
            return None
        cursor = history[-1]["id"]


async def send_turn(core, owner, turn, *, edit_source=None, edit_hash=None):
    aid = turn.agent_id or core.assistant_id(owner)
    session = await core.storage.get_session(owner, aid, turn.session_id)
    if not session or session.agent_id != aid:
        raise HTTPException(404, "助理会话不存在")
    text = turn.text.strip()
    if contains_credential(text):
        raise HTTPException(422, "请使用当前回复中的密钥输入框。")
    if not text and not turn.attachments:
        raise HTTPException(422, "请输入消息或添加附件")
    for attachment in turn.attachments:
        if not (core.files / "inputs" / owner / attachment.asset).is_file():
            raise HTTPException(404, "附件不存在")
    payload = turn.model_dump()
    if turn.preview_ref is None:
        payload.pop("preview_ref")
    if turn.ppt_template is None:
        payload.pop("ppt_template")
    if aid == core.assistant_id(owner):
        payload.pop("agent_id", None)
    for field in OPTIONAL_LIMITS:
        if payload.get(field) is None:
            payload.pop(field, None)
    for attachment in payload["attachments"]:
        if attachment.get("model_media_type") is None:
            attachment.pop("model_media_type", None)
    for field in ("client_builtin_tools", "client_external_tools"):
        if not payload[field]:
            payload.pop(field)
    key = body_hash(payload)
    if turn.reply_to:
        row = await core.store.one(
            owner=owner, agent_id=aid, session_id=turn.session_id, id=turn.reply_to
        )
        if not row:
            raise HTTPException(404, "找不到对应的对话记录")
        if row["data"].get("commands", {}).get(turn.request_id) == key:
            return row
        if row["state"] in TERMINAL:
            raise HTTPException(409, "上一轮已结束，请重新发送")
        if row["data"].get("team"):
            return await core.teams.revise(row, turn, key)
        # Concurrent item comments target the same Run. Reload after a lost CAS only
        # while it is still the same ordinary conversation, never reapply consent.
        if row["data"].get("item_link") and not {PPT, REPORT}.intersection(row["data"]["skills"]):
            for _ in range(3):
                updated = await supplement(core, row, turn, key, retry=True)
                if updated:
                    return updated
                row = await core.store.one(
                    owner=owner, agent_id=aid, session_id=turn.session_id, id=turn.reply_to
                )
                if not row:
                    raise HTTPException(404, "找不到对应的对话记录")
                if row["data"].get("commands", {}).get(turn.request_id) == key:
                    return row
                if row["state"] in TERMINAL:
                    raise HTTPException(409, "上一轮已结束，请重新发送")
        return await supplement(core, row, turn, key)
    refs = []
    for line in text.splitlines():
        if line.startswith("Skill to use: "):
            name = json.loads(line.removeprefix("Skill to use: "))
            if not isinstance(name, str):
                raise ValueError("技能名称无效")
            refs.append(name)
    invocations = re.findall(
        r"(?:使用|用|按|调用|运行|执行|\buse|\brun)\s*[`$]*([a-zA-Z][a-zA-Z0-9_-]*)",
        text,
        re.IGNORECASE,
    )
    if invocations and not re.search(r"怎么用|如何使用|怎样使用|how to use", text, re.IGNORECASE):
        ws = await core.workspaces.get_workspace(
            owner, aid, turn.session_id, session.config.workspace_id
        )
        names = {s.name for s in await ws.list_skills(agent_id=aid)} | {
            REPORT,
            PPT,
            *BRIEF_TEMPLATES,
            *core.plugins,
        }
        refs.extend(name for name in invocations if name in names)
    if turn.ppt_template is not None:
        plugin = core.plugins.get("ppt-master")
        if plugin is None:
            raise HTTPException(409, "PPT 插件未启用")
        refs.append(plugin.id)
    refs = list(dict.fromkeys(refs))
    asset = turn.attachments[0] if turn.attachments else None
    if len(turn.attachments) > 1 and (REPORT in refs or PPT in refs):
        raise HTTPException(422, "此技能每次接收一个源文件")
    body = NewRun(
        conversation=True,
        preview_ref=turn.preview_ref,
        ppt_template=turn.ppt_template,
        client_builtin_tools=turn.client_builtin_tools,
        client_external_tools=turn.client_external_tools,
        goal=text or "请查看附件",
        request_id=turn.request_id,
        agent_id=aid,
        session_id=turn.session_id,
        attachments=turn.attachments,
        asset=asset.asset if asset else None,
        filename=asset.filename if asset else "input.txt",
        skill_refs=refs,
        required_formats=formats(text),
        token_limit=turn.token_limit,
        round_limit=turn.round_limit,
        timeout_seconds=turn.timeout_seconds,
    )
    if PPT in refs:
        body.report_parent = await report_parent(core, owner, turn.session_id)
        body.ppt_mode = "outline" if asset else ("full_text" if "全文" in text else None)
    return await core.submit(owner, body, admission_hash=edit_hash or key, edit_source=edit_source)


async def supplement(core, row, turn, key, *, retry=False):
    d = row["data"]
    if turn.request_id in d.get("commands", {}):
        raise HTTPException(409, "消息编号已使用")
    if row["state"] in {"waiting_reconciliation", "canceling"}:
        raise HTTPException(409, "请先核实或结清当前作业")
    req = dict(d["request"])
    req["preview_ref"] = turn.preview_ref
    for field in ("client_builtin_tools", "client_external_tools"):
        if field in turn.model_fields_set:
            req[field] = turn.model_dump(include={field})[field]
    text = turn.text.strip()
    additions = [a.model_dump() for a in turn.attachments]
    attachments = [*req.get("attachments", []), *additions]
    if len(attachments) > 12:
        raise HTTPException(422, "单次委托最多接收 12 个附件")
    state = row["state"]
    reason = d.get("reason")
    managed = bool({PPT, REPORT}.intersection(d["skills"]))
    if managed and additions and (len(attachments) > 1 or d.get("phase")):
        raise HTTPException(409, "此作业只接受一份输入，预检开始后不能替换")
    if REPORT in d["skills"]:
        if (
            state == "waiting_user"
            and reason == "consent"
            and not additions
            and re.fullmatch(
                r"我?同意本次远程处理(?:及可能产生的费用|并承担可能产生的费用)[。！!]?", text
            )
        ):
            updated = await core.store.move(
                row,
                state,
                "已记录本次远程授权",
                request={**req, "remote_consent": True},
                commands={**d.get("commands", {}), turn.request_id: key},
            )
            if not updated:
                raise HTTPException(409, "执行状态已更新，请重新发送")
            return updated
        if (
            credential_requested(row)
            and not additions
            and re.search(
                r"密钥|凭据|api[ _-]?key|siliconflow|怎么配置|如何配置", text, re.IGNORECASE
            )
        ):
            help_text = "在本条回复的 SiliconFlow 密钥框中填写并提交。密钥仅用于本次报告。"
            changed = await core.store.move(
                row,
                state,
                help_text,
                dialogue=[
                    *d.get("dialogue", []),
                    {"role": "user", "text": text},
                    {"role": "assistant", "text": help_text},
                ],
                commands={**d.get("commands", {}), turn.request_id: key},
            )
            if not changed:
                raise HTTPException(409, "执行状态已更新，请重新发送")
            return changed
        new_formats = formats(text)
        updated_domain = report_domain(text) or (
            text if reason == "domain" and not new_formats else ""
        )
        if updated_domain and (len(updated_domain) > 120 or d.get("phase")):
            raise HTTPException(422, "研究领域需在预检前确定，最多 120 字。")
        if text and not (new_formats or updated_domain or additions):
            raise HTTPException(422, "此报告可以补充研究领域或指定 Word、HTML 交付格式。")
        if updated_domain:
            req["domain"] = updated_domain
        req["required_formats"] = list(dict.fromkeys([*req["required_formats"], *new_formats]))
    elif PPT in d["skills"]:
        if d.get("phase") or (not additions and "全文" not in text):
            raise HTTPException(422, "请在执行前附上已复核的 JSON 大纲，或回复「全文导出」。")
        req["ppt_mode"] = "outline" if additions else "full_text"
    if additions:
        req["attachments"] = attachments
        req.update(asset=attachments[0]["asset"], filename=attachments[0]["filename"])
    if reason in {"input", "stalled", "domain", "outline", "file"} or state == "verifying":
        state = "verifying" if managed and state == "verifying" else "queued"
        reason = None
    line = " ".join(filter(None, [text, *[a["filename"] for a in additions]]))
    changed = await core.store.move(
        row,
        state,
        "已收到补充：" + line[:150],
        reason=reason,
        request=req,
        sent_attachments=d.get(
            "sent_attachments", len(d["request"].get("attachments", [])) if d["round"] else 0
        ),
        sent_notes=d.get("sent_notes", len(d.get("supplements", [])) if d["round"] else 0),
        asset=req.get("asset"),
        commands={**d.get("commands", {}), turn.request_id: key},
        supplements=[*d.get("supplements", []), line],
        schedule_draft=None,
        # A changed instruction can revoke or redirect the old write intent.
        # Require a fresh, verified read before revising after a supplement.
        revision_source=None,
        result=None,
        plan=[],
        repeats=0,
        continuations=0,
        continuation=None,
    )
    if not changed and not retry:
        raise HTTPException(409, "执行状态已更新，请重新发送")
    return changed
