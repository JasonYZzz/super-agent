"""A stand-in for a plugin's skill: the same command surface, with none of the presentation runtime.

It keeps its answers in ``fake_state.json`` inside a project and checks what the real skill
checks: a receipt the host signed off on, a confirmed project before any preview, and a
whole-deck review before an export.
"""

from pathlib import Path

SKILL = """---
name: ppt-master
description: Offline stand-in for the PPT Master skill, used by the plugin tests.
---

# ppt-master

The offline stand-in. Its commands answer from `fake_state.json` inside the project.
"""

PLAYBOOK = "# Host playbook\n\n1. Confirm the plan on the card before any page is made.\n"

CLI = """
import hashlib
import json
import os
import sys
from pathlib import Path

PAGES = 3
REVIEW_ID = "review-1"


def answer(ok, body):
    print(json.dumps(body, ensure_ascii=False))
    return 0 if ok else 3


def served(data):
    return answer(True, {"ok": True, "data": data})


def refuse(code, message, status=409):
    return answer(False, {"ok": False, "error": {"code": code, "message": message, "status": status}})


def pages_of(project):
    folder = project / "svg_output"
    folder.mkdir(parents=True, exist_ok=True)
    for index in range(1, PAGES + 1):
        page = folder / ("slide-%02d.svg" % index)
        if not page.is_file():
            page.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 540">'
                "<text x='40' y='80'>Slide %d</text></svg>" % index
            )
    return sorted(folder.glob("*.svg"))


def revision_of(project):
    digest = hashlib.sha256()
    for page in pages_of(project):
        digest.update(page.read_bytes())
    return "rev-" + digest.hexdigest()[:12]


def deck_of(project):
    return project / "exports" / (project.name + ".pptx")


def host_receipt(request):
    receipt = (request.get("evidence") or {}).get("receipt")
    return receipt if isinstance(receipt, str) and receipt.startswith("dsh-answer/") else None


def confirm_view(request, project, state):
    return {
        "stage": 1,
        "lang": "zh",
        "project": str(project),
        "project_name": project.name,
        "revision": "r1",
        "projection_ok": True,
        "projection_error": None,
        "model": {"stage": 1, "prose": [], "template": {
            "mode": "free_design", "featured": [], "explicit": [], "counts": {},
            "preselected_keys": [],
        }},
        "draft": None,
        # What the host supplied, repeated back so a test can see it arrived.
        "host": {
            "cover_library": os.environ.get("PPT_MASTER_DSH_COVER_LIBRARY"),
            "design_version": request.get("design_version"),
            "cwd": os.getcwd(),
            # The protocol's own way in: the request on stdin, where its length has no limit.
            "stdin": len(sys.argv) == 1,
        },
    }


def confirm_submit(request, project, state):
    receipt = host_receipt(request)
    if receipt is None:
        return refuse("rejected", "缺少宿主回执：确认只能由宿主卡片提交")
    selection = request.get("selection")
    if not isinstance(selection, dict):
        return refuse("bad_request", "selection must be an object", 400)
    if request.get("design_version") != 3:
        return refuse("version_mismatch", "此草稿含新版设置，请更新桌面插件后继续", 409)
    state.update(confirmed=True, receipt=receipt, selection=selection)
    return {
        "status": "confirmed",
        "stage": 1,
        "via": request.get("via", "host"),
        "result": {"canvas": selection.get("canvas", "16:9")},
        "next": "install the selected templates",
    }


def catalog_covers(request, project, state):
    return {"kind": "templates", "query": "", "offset": 0, "limit": 24, "total": 0, "items": []}


def preview_slides(request, project, state):
    if not state.get("confirmed"):
        return refuse("rejected", "项目尚未确认，先完成确认卡")
    pages = pages_of(project)
    return {
        "slides": [
            {"index": i + 1, "file": page.name, "mtime": int(page.stat().st_mtime), "ok": True}
            for i, page in enumerate(pages)
        ],
        "revision": revision_of(project),
        "review_id": REVIEW_ID,
        "approved": state.get("approved") == revision_of(project),
        "confirmed_style": None,
        "assets": [],
        "review_drafts": {},
        "purpose": request.get("purpose"),
        "delivered": request.get("delivered"),
    }


def preview_slide(request, project, state):
    names = request.get("names") or []
    slides = []
    for index, page in enumerate(pages_of(project)):
        if page.name not in names:
            continue
        svg = page.read_text()
        openable = None
        if request.get("write"):
            published = project / "preview" / page.name
            published.parent.mkdir(parents=True, exist_ok=True)
            published.write_text(svg)
            cwd = request.get("cwd")
            openable = os.path.relpath(published, cwd) if cwd else None
        slides.append(
            {
                "index": index + 1,
                "file": page.name,
                "svg": svg,
                "bytes": len(svg),
                "warnings": [],
                "openable": openable,
                "cwd": request.get("cwd"),
            }
        )
    return {"slides": slides, "budget_s": request.get("budget_s")}


def preview_approve(request, project, state):
    if host_receipt({"evidence": {"receipt": request.get("receipt")}}) is None:
        return refuse("rejected", "缺少桌面终审答复")
    if request.get("revision") != revision_of(project):
        return refuse("review", "当前版本或审阅范围已变更，请重新审阅整稿")
    if request.get("review_id") != REVIEW_ID:
        return refuse("review", "另一次终审已开始，请返回当前审阅")
    state["approved"] = revision_of(project)
    return {"approved": True, "revision": state["approved"]}


def publish(request, project, state):
    approved = state.get("approved")
    if approved != revision_of(project):
        return refuse("review", "整稿尚未通过终审，不能导出")
    if request.get("revision") != approved:
        return refuse("review", "已审阅版本发生变化，请检查当前版本")
    deck = deck_of(project)
    deck.parent.mkdir(parents=True, exist_ok=True)
    deck.write_bytes(b"PK\\x03\\x04offline deck")
    return {
        "path": str(deck),
        "filename": deck.name,
        "status": "passed",
        "warnings": [],
        "options": request.get("publish") or {},
    }


def status(request, project, state):
    approved = state.get("approved") == revision_of(project)
    deck = deck_of(project)
    published = approved and deck.is_file()
    return {
        "project": str(project),
        "project_name": project.name,
        "confirm": {"status": "confirmed" if state.get("confirmed") else "pending", "stage": 1},
        "delivery": {
            "next": "delivered" if published else "export" if approved else None,
            "publication": {"path": str(deck)} if published else None,
        },
        "drafts": [],
        "slides": [{"file": page.name, "ok": True} for page in pages_of(project)],
        "exports": [deck.name] if deck.is_file() else [],
    }


def draft_read(request, project, state):
    target = project / "drafts" / ((request.get("key") or "single") + ".json")
    return json.loads(target.read_text()) if target.is_file() else None


def draft_write(request, project, state):
    kind = request.get("kind") or "confirm"
    (project / "drafts").mkdir(parents=True, exist_ok=True)
    key = request.get("kind", "") + "-" + (request.get("key") or "single")
    previous = [int((target.stem.rsplit("-", 1)[1])) for target in (project / "drafts").glob(key + "-*.json")]
    version = (max(previous) + 1) if previous else 1
    saved = {"kind": kind, "version": version, "draft": request.get("draft") or {}}
    (project / "drafts" / f"{key}-{version}.json").write_text(json.dumps(saved, ensure_ascii=False))
    return {"kind": kind, "key": request.get("key"), "version": version}


def draft_read(request, project, state):
    for target in sorted((project / "drafts").glob("*.json")):
        saved = json.loads(target.read_text())
        if saved.get("kind") == request.get("kind") and request.get("key") in (None, saved.get("key")):
            return saved
    return None


def draft_clear(request, project, state):
    folder = project / "drafts"
    if folder.is_dir():
        for target in folder.glob("*.json"):
            target.unlink()
    return {"cleared": True}


NAMES = {
    "confirm.view": confirm_view, "confirm.submit": confirm_submit, "catalog.covers": catalog_covers,
    "preview.slides": preview_slides, "preview.slide": preview_slide, "preview.approve": preview_approve,
    "delivery.publish": publish, "status": status, "draft.read": draft_read,
    "draft.write": draft_write, "draft.clear": draft_clear,
}


def main():
    if sys.argv[1:] == ["--version"]:
        print(json.dumps({"protocol": 1}))
        return 0
    request = json.loads(sys.argv[1]) if len(sys.argv) > 1 else json.loads(sys.stdin.read())
    cmd = request.get("cmd")
    if cmd not in NAMES:
        print("unknown command", file=sys.stderr)
        return 1
    if not request.get("project"):
        return refuse("bad_project", "project 是必填的", 400)
    project = Path(request["project"]).resolve()
    project.mkdir(parents=True, exist_ok=True)
    path = project / "fake_state.json"
    state = json.loads(path.read_text()) if path.is_file() else {}
    result = NAMES[cmd](request, project, state)
    if isinstance(result, int):
        return result
    path.write_text(json.dumps(state))
    return served(result)


raise SystemExit(main())
"""


def install(root):
    """Write the stand-in skill under ``root`` and return its directory."""
    skill = Path(root) / "skill"
    for folder in ("scripts/surface", "assets/template-covers", "references"):
        (skill / folder).mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text(SKILL, encoding="utf-8")
    (skill / "references" / "host-playbooks.md").write_text(PLAYBOOK, encoding="utf-8")
    (skill / "scripts" / "surface" / "cli.py").write_text(CLI, encoding="utf-8")
    return skill
