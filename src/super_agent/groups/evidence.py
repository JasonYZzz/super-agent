"""Reproducible, source-addressed group evidence for different model windows."""

from .store import digest, one, turns


async def valid_sources(conn, row, turn):
    detail = turn["detail"]
    selected = detail["selected"]
    reports = detail["evidence"]
    if len(reports) != len(selected):
        return False
    members = {m["id"] for m in row["config"]["members"] if not m["paused"]}
    for report, reference in zip(reports, selected, strict=True):
        original = await one(
            conn,
            turns,
            id=reference["id"],
            post=turn["post"],
            owner=turn["owner"],
            version=reference["version"],
            state="completed",
        )
        if (
            not original
            or original["session"] not in members
            or original["text"] != report["text"]
            or original["member"]["name"] != report["name"]
            or reference.get("digest") != digest(original["text"])
            or reference.get("length") != len(original["text"])
            or any(report.get(k) != v for k, v in reference.items())
        ):
            return False
    return True


def excerpts(reports, width):
    """Always derive excerpts from the original, including after a model switch."""
    result = []
    for report in reports:
        text = report["text"]
        n = len(text)
        if n <= width * 3:
            result.append(report)
            continue
        mid = (n - width) // 2
        ranges = [(0, width), (mid, mid + width), (n - width, n)]
        result.append(
            {
                **{k: v for k, v in report.items() if k != "text"},
                "quotes": [{"start": a, "end": b, "text": text[a:b]} for a, b in ranges],
                "omitted": [(width, mid), (mid + width, n - width)],
            }
        )
    return result


def transcript(detail, *, analyzed=False):
    """Lossless fallback or appendix. Quotes can always be verified against this."""
    sections = [
        "模型仅分析了窗口可容纳的摘录，未覆盖段落请核对以下分段原文。"
        if analyzed
        else "模型窗口不足，以下为分段原文，未生成综合判断。"
    ]
    if detail.get("missing"):
        import json

        sections.append("缺失项 " + json.dumps(detail["missing"], ensure_ascii=False))
    for report in detail["evidence"]:
        text = report["text"]
        if digest(text) != report.get("digest"):
            return None
        for start in range(0, len(text), 2000):
            end = min(start + 2000, len(text))
            sections.append(
                f"{report['name']} [{report['id']} v{report['version']} {start}:{end}]\n{text[start:end]}"
            )
    return "\n\n".join(sections)
