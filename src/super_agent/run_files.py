"""Freeze local skill inputs and validate research report deliveries."""

import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from fastapi import HTTPException

BRIEF_TEMPLATES = ("project-brief", "decision-review")
PPT = "research-landscape-ppt"
REPORT = "research-landscape-report"
EXCLUDED = {".venv", "__pycache__", ".git", "node_modules", ".DS_Store"}
MAX_PACKAGE = 64 * 1024 * 1024


def registered_versions(root, skill_name):
    """Additional package digests explicitly registered by this deployment's operator."""
    path = root / "registered-versions" / (skill_name + ".json")
    try:
        versions = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set()
    except (OSError, ValueError) as exc:
        raise HTTPException(503, f"无法读取 {skill_name} 的版本登记文件") from exc
    if not isinstance(versions, list) or not all(
        isinstance(v, str) and re.fullmatch(r"[a-f0-9]{64}", v) for v in versions
    ):
        raise HTTPException(503, f"{skill_name} 的版本登记文件需要 SHA-256 字符串数组")
    return set(versions)


def report_domain(text):
    goal = text.split("\nSkill to use: ", 1)[0]
    explicit = re.search(r"(?:研究领域|领域|研究方向)\s*[:：为是]\s*([^，。；;\n]{1,120})", goal)
    if explicit:
        return explicit[1].strip()
    named = re.search(
        r"(?:生成|撰写|制作|分析|针对|关于)\s*(?:一份\s*)?(?:关于\s*)?"
        r"([^，。；;：:\n]{1,80}?)\s*领域(?:的|[，。\s]|$)",
        goal,
    )
    return named[1].strip() if named else ""


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def declares_acceptance(markdown):
    """Whether a SKILL.md opts into the evidenced acceptance with ``acceptance: evidence``."""
    front = re.match(r"---\n(.*?)\n---", markdown, re.DOTALL)
    if front is None:
        return False
    return re.search(r"(?m)^acceptance:\s*[\"']?evidence[\"']?\s*(#.*)?$", front[1]) is not None


def inside(root, relative):
    value = Path(relative)
    if value.is_absolute() or not value.parts or ".." in value.parts:
        raise ValueError("请选择工作区内的相对路径")
    target = root.resolve().joinpath(value)
    if target.resolve() != target or not target.is_file():
        raise ValueError("文件缺失或路径包含符号链接")
    return target


def store_blob(folder, content):
    """Publish complete content-addressed bytes, including during concurrent retries."""
    folder.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(content).hexdigest()
    with tempfile.NamedTemporaryFile(dir=folder) as tmp:
        tmp.write(content)
        tmp.flush()
        try:
            os.link(tmp.name, folder / key)
        except FileExistsError:
            pass
    if digest(folder / key) != key:
        raise ValueError("交付快照校验失败")
    return key


def snapshot_outputs(workspace, paths, folder, receipt_roots=None):
    """Publish verified workspace outputs by content so a concurrent attempt cannot overwrite them."""
    files = {}
    remaining = MAX_PACKAGE
    for name in dict.fromkeys(paths):
        path = inside((receipt_roots or {}).get(name, workspace), name)
        if any(part.startswith(".") for part in Path(name).parts):
            raise ValueError("交付文件应位于工作区的公开输出目录")
        with path.open("rb") as src:
            content = src.read(remaining + 1)
        remaining -= len(content)
        if remaining < 0:
            raise ValueError("本次交付文件合计超过 64 MiB")
        files[name] = store_blob(folder, content)
    return files


def freeze(source, snapshots):
    """Content-addressed snapshots exclude runtime environments and never follow links."""
    snapshots.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=snapshots) as temp:
        copy = Path(temp) / "skill"
        copy.mkdir()
        hashes = {}
        total = 0
        for parent, dirs, files in os.walk(source, followlinks=False):
            root = Path(parent)
            dirs[:] = sorted(d for d in dirs if d not in EXCLUDED)
            if any((root / d).is_symlink() for d in dirs):
                raise ValueError("技能含链接目录")
            for name in sorted(files):
                if (
                    name in EXCLUDED
                    or name == ".env"
                    or name.startswith(".env.")
                    or name.endswith(".pyc")
                ):
                    continue
                key = str((root / name).relative_to(source))
                path = inside(source, key)
                total += path.stat().st_size
                if total > MAX_PACKAGE or len(hashes) >= 5000:
                    raise ValueError("技能包超出快照容量")
                out = copy / key
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, out)
                hashes[key] = digest(out)
        if "SKILL.md" not in hashes:
            raise ValueError("技能缺少 SKILL.md")
        key = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
        target = snapshots / key
        try:
            copy.rename(target)
        except OSError:
            if not target.is_dir():
                raise
        return key


def report_result(job_dir, required):
    output = job_dir / "output"
    status = json.loads(inside(output, "status.json").read_text())
    folder = output / "report"
    evidence = json.loads(inside(output, "report/evidence.json").read_text())
    launch = json.loads((job_dir / "job.json").read_text())
    if (
        status.get("phase") != "published"
        or status.get("status") not in {"completed", "completed_with_warnings"}
        or not status.get("run_id")
        or evidence.get("run_id") != status["run_id"]
        or evidence.get("schema_version") != 2
        or evidence.get("source_sha256") != launch["source_sha256"]
    ):
        raise ValueError("发布状态、运行标识、输入指纹或证据清单版本不匹配")
    declared = dict(evidence["files"])
    declared[evidence["report"]] = evidence["report_sha256"]
    for name, expected in declared.items():
        if digest(inside(folder, name)) != expected:
            raise ValueError("交付文件摘要不符：" + name)
    if not evidence.get("entries") or any(
        not entry.get("sha256") or declared.get(entry["path"]) != entry["sha256"]
        for entry in evidence["entries"]
    ):
        raise ValueError("证据条目未指向已登记文件")
    corpus = evidence.get("analysis_corpus_sha256", "")
    count = evidence["coverage"].get("n_analyzed")
    if not re.fullmatch("[a-f0-9]{64}", corpus) or not isinstance(count, int) or count <= 0:
        raise ValueError("缺少第九章语料指纹或覆盖数据")
    for title, field in (
        ("筛选后语料", "n_analyzed"),
        ("簇属性总表", "wp0.n"),
        ("四层战略坐标", "n"),
        ("关键词成熟度定位", "corpus_papers"),
        ("被引前5事实", "n_papers"),
    ):
        name = f"09_maturity/{title}-v1.json"
        if name not in declared:
            raise ValueError("缺少第九章证据：" + name)
        entry = json.loads(inside(folder, name).read_text())
        value = entry
        for key in field.split("."):
            value = value[key]
        if value != count or entry.get("analysis_corpus_sha256") != corpus:
            raise ValueError("第九章语料口径不一致：" + title)
    if any(evidence["validation"].get(key) != "passed" for key in ("structure", "metrics")):
        raise ValueError("报告结构或指标未通过验证")
    formats = evidence["reading_formats"]
    if any(not formats.get(key) for key in required):
        raise ValueError("缺少用户指定的必交格式")
    ordered = [formats[k] for k in ("html", "docx") if formats.get(k)]
    if any(name not in declared for name in ordered):
        raise ValueError("阅读版本未登记")
    declared["evidence.json"] = digest(inside(folder, "evidence.json"))
    return {
        "quality": "with_warnings" if status["status"] == "completed_with_warnings" else "complete",
        "conclusion": "科研态势报告已通过文件和证据校验。",
        "warnings": status.get("warnings", []),
        "limitations": evidence["limitations"],
        "validation": evidence["validation"],
        "coverage": evidence["coverage"],
        "files": declared,
        "delivery": [*ordered, evidence["report"], "evidence.json"],
    }


def job_progress(folder, previous):
    progress = dict(previous)
    status = folder / "output/status.json"
    if status.is_file():
        progress["phase"] = json.loads(status.read_text()).get("phase")
    path = folder / "output/work/run.log"
    if path.is_file():
        with path.open("rb") as source:
            source.seek(max(0, path.stat().st_size - 16384))
            counts = re.findall(rb"embedded (\d+) / (\d+)", source.read())
        if counts:
            progress["embedded"], progress["total"] = map(int, counts[-1])
    return progress


def resolve_local_skill(ws, skill):
    base = Path(ws.workdir).resolve()
    source = Path(skill.dir)
    source = source if source.is_absolute() else base / source
    if not source.resolve().is_relative_to(base) or source.resolve() != source:
        raise HTTPException(422, "技能目录超出当前工作区")
    return source


def delivery_path(core, row, path, expected):
    if row["data"]["result"].get("kind") == "workspace":
        return inside(core.folder(row, "deliveries"), expected)
    return inside(core.folder(row, "execute") / "output/report", path)
