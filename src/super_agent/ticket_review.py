"""Versioned input and acceptance contract for the ticket-review team."""

import csv
import hashlib
import html
import io
import json
import re
from collections import Counter
from decimal import Decimal

from fastapi import HTTPException

PROFILE = "ticket-review-v1"
ROLES = {"evidence": ("证据助理", "owl-4"), "accounting": ("核算助理", "squirrel")}
COLUMNS = {
    "ticket_id": "工单号",
    "expected": "应付金额",
    "actual": "实付金额",
    "evidence": "凭据",
}
MAX_BYTES = 64 * 1024
MAX_ROWS = 100


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def read_tickets(core, owner, attachments):
    if len(attachments) != 1 or not attachments[0]["filename"].lower().endswith(".csv"):
        raise HTTPException(422, "请上传一个工单 CSV，列为 ticket_id,expected,actual,evidence")
    item = attachments[0]
    with (core.files / "inputs" / owner / item["asset"]).open("rb") as f:
        raw = f.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise HTTPException(422, "工单 CSV 最大 64 KiB")
    if hashlib.sha256(raw).hexdigest() != item["asset"]:
        raise HTTPException(409, "工单输入摘要不匹配")
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        header = next(reader, [])
        aliases = {v: k for k, v in COLUMNS.items()}
        keys = [aliases.get(k.strip(), k.strip()) for k in header]
        if set(keys) != set(COLUMNS) or len(keys) != len(COLUMNS):
            raise ValueError("CSV 表头需包含 ticket_id,expected,actual,evidence 或对应中文列")
        rows = []
        for record, values in enumerate(reader, 1):
            if len(values) != len(keys):
                raise ValueError(f"第 {record} 条记录的列数不符")
            row = dict(zip(keys, (v.strip() for v in values)))
            if not row["ticket_id"] or len(row["ticket_id"]) > 120 or len(row["evidence"]) > 1000:
                raise ValueError(f"第 {record} 条记录的工单号或凭据不符合要求")
            for key in ("expected", "actual"):
                if not re.fullmatch(r"-?\d{1,12}(?:\.\d{1,2})?", row[key]):
                    raise ValueError(f"第 {record} 条记录的 {key} 需要最多两位小数的金额")
            rows.append(dict(row, record=record))
        if not 1 <= len(rows) <= MAX_ROWS:
            raise ValueError(f"工单 CSV 需包含 1–{MAX_ROWS} 条记录")
        return rows
    except (UnicodeError, ValueError, csv.Error) as exc:
        raise HTTPException(422, f"工单 CSV 无法读取：{exc}") from exc


def material(rows, role):
    keys = ("evidence",) if role == "evidence" else ("expected", "actual")
    return [{k: row[k] for k in ("record", "ticket_id", *keys)} for row in rows]


INSTRUCTIONS = {
    "evidence": '逐条核对凭据。返回 JSON 数组，每项为 {"record":序号,"quote":"凭据原文",'
    '"sufficient":布尔值,"assessment":"结合用户要求的简短评估"}。'
    "引用原文，说明是否足以支持判断。凭据缺失时 quote 为空且 sufficient 为 false。",
    "accounting": '逐条复算实际金额减应付金额。返回 JSON 数组，每项为 {"record":序号,'
    '"difference":"差额（十进制）","assessment":"简短说明"}。',
}


def validate(role, rows, text):
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    results = json.loads(text)
    if not isinstance(results, list) or len(results) != len(rows):
        raise ValueError("工作包未覆盖每一条记录")
    index = {
        x["record"]: x for x in results if isinstance(x, dict) and type(x.get("record")) is int
    }
    verified = []
    for row in rows:
        item = index.get(row["record"], {})
        note = item.get("assessment")
        if not isinstance(note, str) or not 1 <= len(note.strip()) <= 500:
            raise ValueError(f"第 {row['record']} 条缺少有效评估")
        if role == "evidence":
            if item.get("quote") != row["evidence"]:
                raise ValueError(f"第 {row['record']} 条引文与原始凭据不符")
            supported = item.get("sufficient")
            if type(supported) is not bool or (supported and not row["evidence"]):
                raise ValueError(f"第 {row['record']} 条凭据充分性判断无效")
        else:
            amount = str(item.get("difference", ""))
            if not re.fullmatch(r"-?\d{1,14}(?:\.\d{1,2})?", amount) or (
                Decimal(amount) != Decimal(row["actual"]) - Decimal(row["expected"])
            ):
                raise ValueError(f"第 {row['record']} 条金额复算不符")
        verified.append(
            {
                "assessment": note.strip(),
                **({"sufficient": supported} if role == "evidence" else {}),
            }
        )
    return verified


def escape_cell(value):
    # Model notes and CSV values are literal evidence in the Markdown table.
    return re.sub(
        r"([\\|\[\]*_`~])", r"\\\1", html.escape(" ".join(value.splitlines()), quote=False)
    )


def report(rows, findings, source, revision):
    counts = Counter(r["ticket_id"] for r in rows)
    lines = [
        "# 工单核查报告",
        "",
        f"输入 SHA-256：{source} · 修订 {revision}",
        "",
        "| 记录 | 工单 | 凭据原文 | 应付 | 实付 | 差额 | 核查结果 | 成员评估 |",
        "| --- | --- | --- | ---: | ---: | ---: | --- | --- |",
    ]
    anomalies = 0
    for i, row in enumerate(rows):
        delta = Decimal(row["actual"]) - Decimal(row["expected"])
        flags = []
        if counts[row["ticket_id"]] > 1:
            flags.append("工单号重复")
        if not row["evidence"]:
            flags.append("缺少凭据")
        elif not findings["evidence"][i]["sufficient"]:
            flags.append("凭据不足，待人工核实")
        if delta:
            flags.append("金额不符")
        anomalies += bool(flags)
        cells = [
            str(i + 1),
            row["ticket_id"],
            row["evidence"] or "—",
            row["expected"],
            row["actual"],
            f"{delta:.2f}",
            "、".join(flags) or "基础检查通过",
            " / ".join(findings[k][i]["assessment"] for k in ROLES),
        ]
        lines.append("| " + " | ".join(escape_cell(c) for c in cells) + " |")
    summary = f"核查 {len(rows)} 条记录，基础检查发现 {anomalies} 条异常。"
    return summary, ("\n".join([*lines, "", summary, ""])).encode()


def demo_answer(payload):
    rows, role = payload["records"], payload["role"]
    items = []
    for r in rows:
        if role == "evidence":
            item = {
                "quote": r["evidence"],
                "sufficient": bool(r["evidence"]),
                "assessment": "已定位原文" if r["evidence"] else "缺少凭据",
            }
        else:
            diff = Decimal(r["actual"]) - Decimal(r["expected"])
            item = {"difference": str(diff), "assessment": "存在差额" if diff else "金额一致"}
        items.append({"record": r["record"], **item})
    return json.dumps(items, ensure_ascii=False)
