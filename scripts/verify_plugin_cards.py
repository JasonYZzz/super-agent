"""Browser regression for the ppt-master plugin: its cards, and the chat that carries them.

The cards are driven the way the chat drives them: one parked call, a bridge that serves one
skill command per request, and a result handed back when the user decides. The skill is the
real one, so every receipt and every refusal in here is the skill's own.

    uv run --frozen --with playwright==1.58.0 python scripts/verify_plugin_cards.py \\
        --skill-dir /path/to/ppt-master-dsh --python /path/to/ppt-master-dsh/.venv/bin/python

Both paths also come from HARNESS_PLUGINS, the service's own setting. With --chat the script
instead starts a throwaway service and dev server and runs the whole offline deck inside the
real chat, on the test suite's stand-in skill: that needs no skill checkout, and covers what
surrounds the cards, from the parked call to the deck in the user's downloads. The chat runs in
Chinese unless --lang en is given. Each part
starts what it needs on spare ports and stops it afterwards. Add --output DIR to keep
screenshots; the summary names every check that failed.
"""

import argparse
import asyncio
import http.server
import json
import os
import posixpath
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from super_agent.plugin_host import BridgeError, ToolError, invoke, resolve_project
from super_agent.ppt_master import PptMaster
from super_agent.ppt_sample import sample_svg
from super_agent.settings import PluginSettings, Settings

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "web_ui" / "frontend"

# The canonical recommendation shapes, as the skill's own confirm documentation defines them
# and as its browser regression writes them (docs/tools/confirm_ui.md, MIT).
STAGE1 = {
    "stage": "stage1",
    "lang": "zh",
    "primary_language": "zh-CN",
    "recommend": {"canvas": "ppt169"},
    "audience": {"value": "公司管理层，包括财务与产品负责人"},
    "communication_intent": {"value": "先汇报进展并暴露交付风险，再推动管理层决定下一阶段投入"},
    "audience_outcome": {"value": "管理层能比较三个选项并选定一条路径"},
    "core_message": {"value": "现在为方案 B 增加投入能守住发布时间"},
    "delivery_context": {"value": "主要为有主讲的 20 分钟评审"},
    "artifact_afterlife": {"value": "作为审批记录与交接依据"},
    "content_divergence": {"value": ""},
    "template_options": {
        "schema_version": 1,
        "phase": "template",
        "lang": "zh",
        "default_mode": "free_design",
        "explicit_workspace_roots": [],
    },
}
PALETTES = [
    {
        "background": "#FFFFFF",
        "secondary_bg": "#F4F6F8",
        "primary": "#1A3A6B",
        "accent": "#E8A317",
        "secondary_accent": "#4A7BB5",
        "body_text": "#1D2430",
    },
    {
        "background": "#0F172A",
        "secondary_bg": "#1E293B",
        "primary": "#F8FAFC",
        "accent": "#38BDF8",
        "secondary_accent": "#A78BFA",
        "body_text": "#E2E8F0",
    },
    {
        "background": "#FAFAF7",
        "secondary_bg": "#EFEFEA",
        "primary": "#111111",
        "accent": "#FF4D00",
        "secondary_accent": "#111111",
        "body_text": "#222222",
    },
]


def direction(index):
    """One design direction, with an explicit base style on the first."""
    return {
        "id": f"direction-{index + 1}",
        "name": ["稳妥专业", "清晰有力", "大胆简洁"][index],
        "note": f"方案 {index + 1} 的摘要",
        "mode": "custom",
        "mode_behavior": f"金字塔基底，{index + 1} 道结论闸门。",
        "visual_style": "custom",
        "visual_style_behavior": [
            "由 editorial 负责文字。",
            "以 dark-tech 为唯一基底",
            "以swiss-minimal为基底",
        ][index],
        **({"base_visual_style": "ink-wash"} if index == 0 else {}),
        "icons": "tabler-outline",
        "color": {"name": "冷静专业", "palette": PALETTES[index]},
        "typography": {
            "name": "微软雅黑 + Arial",
            "heading": {"primary": "Microsoft YaHei", "english": "Arial", "css": "Georgia, serif"},
            "body": {"primary": "Microsoft YaHei", "english": "Arial", "css": "Georgia, serif"},
            "body_size": 20 + index * 4,
        },
        "image_strategy": {
            "name": "证据插画",
            "rendering": "custom",
            "visual": "简化矢量",
            "mood": "审慎",
            "behavior": "矢量负责轮廓。",
        },
    }


def stage2(digest):
    return {
        "stage": "stage2",
        "selection_sha256": digest,
        "lang": "zh",
        "recommend": {
            "delivery_purpose": "balanced",
            "mode": "custom",
            "visual_style": "custom",
            "image_strategy": "custom",
            "image_usage": ["ai", "provided"],
            "image_ai_path": "auto",
            "generation_mode": "continuous",
        },
        "page_count": {"value": "12-15"},
        "image_notes": {"value": "封面用 AI 主视觉"},
        "proactive_speaker_notes": {"value": True},
        "proactive_custom_animations": {"value": False},
        "proactive_narration_audio": {"value": False},
        "refine_spec": {"value": False},
        "design_spec_depth": {"value": "brief"},
        "design_directions": {"selected": 1, "candidates": [direction(i) for i in range(3)]},
    }


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def start_vite(port):
    """The frontend's dev server on a spare port; the one on :5173 is never touched."""
    return subprocess.Popen(
        [
            str(FRONTEND / "node_modules" / ".bin" / "vite"),
            "--port",
            str(port),
            "--strictPort",
            "--host",
            "127.0.0.1",
        ],
        cwd=FRONTEND,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )


def stop(process):
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def wait_http(url, process=None, timeout=90):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            reason = process.communicate()[1] or b""
            raise SystemExit(f"Stopped while {url} was expected: {reason[-800:]!r}")
        try:
            urllib.request.urlopen(url, timeout=2)
            return
        except OSError:
            time.sleep(0.2)
    raise SystemExit(f"{url} did not answer in time")


class Checks:
    def __init__(self):
        self.passed = 0
        self.failures = []

    def ok(self, condition, what):
        if condition:
            self.passed += 1
        else:
            self.failures.append(what)
            print(f"  FAIL  {what}")


class Deck:
    """The workspace, the plugin and the bridge's stand-in: what a card talks to."""

    def __init__(self, skill_dir, python):
        from agentscope.workspace import LocalWorkspace

        os.environ["PPT_MASTER_TEMPLATE_PLAN"] = "1"
        self.plugin = PptMaster(skill_dir, python)
        problem = self.plugin.problems()
        if problem:
            raise SystemExit(problem)
        self.root = Path(tempfile.mkdtemp(prefix="ppt-master-cards-"))
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.ws = LocalWorkspace(workdir=str(self.workspace))
        self.run_requests = {}
        self.calls = []
        self.lock = threading.Lock()

    def project(self, name):
        return self.workspace / "projects" / name

    def new_project(self, name, recommendation=STAGE1):
        project = self.project(name)
        write_json(project / "confirm_ui" / ("recommendations.stage1.json"), recommendation)
        return project

    def serve(self, command, arguments):
        """One request as the service's bridge handles it, without its session checks."""
        arguments = dict(arguments)
        arguments["project"] = str(resolve_project(arguments["project"], self.workspace))
        # Keep the pre-v4 combined-style project in the compatibility matrix.
        if Path(arguments["project"]).name == "launcher":
            arguments.pop("template_plan_v1", None)
        if command == "preview.slide":
            arguments.setdefault("cwd", str(self.workspace))

        async def run():
            return await self.plugin.surface(self.ws, command, arguments)

        try:
            data = asyncio.run(run())
        except BridgeError as exc:
            outcome = exc.code
            # Raise after the record below: the card must still hear the refusal.
            error = exc
        else:
            outcome = "served"
            error = None
            if isinstance(data, dict):
                self.plugin.decorate(
                    command, data, self.ws, self.run_requests.get(arguments["project"])
                )
            asyncio.run(self.plugin.served(self.ws, command, arguments, data))
        with self.lock:
            self.calls.append((command, outcome))
        if error is not None:
            raise error
        return data

    def skill(self, command, **arguments):
        """A command the model's tools would run, straight through the same launcher."""
        request = invoke(self.ws, self.plugin, {"cmd": command, **arguments})
        # The browser driver holds this thread's event loop, so the command runs beside it.
        with ThreadPoolExecutor(1) as worker:
            return worker.submit(asyncio.run, request).result()


class Surface(http.server.BaseHTTPRequestHandler):
    deck = None

    def do_OPTIONS(self):
        self.send_response(204)
        self.cors()
        self.end_headers()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        try:
            response = {"ok": True, "data": self.deck.serve(body["cmd"], body.get("args") or {})}
        except (BridgeError, ToolError) as exc:
            response = {
                "ok": False,
                "error": {
                    "code": exc.code,
                    "message": exc.message,
                    "status": getattr(exc, "status", 400),
                    "details": getattr(exc, "details", None),
                },
            }
        payload = json.dumps(response, ensure_ascii=False).encode()
        self.send_response(200)
        self.cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")

    def log_message(self, *_args):
        pass


class Harness:
    """The harness page: mount a card, read back what it sent."""

    def __init__(self, page, url):
        self.page = page
        page.goto(url)
        page.wait_for_function("window.__harness && window.__harness.ready", timeout=30000)

    def mount(self, view, wait=True, **arguments):
        self.page.evaluate(
            "([view, input]) => window.__harness.mount(view, input)", [view, arguments]
        )
        if wait:
            self.page.wait_for_selector(
                f"{CARD} [data-ppt-master-submit], {CARD} [data-ppt-master-requests], "
                f"{CARD} [data-ppt-master-error]",
                state="attached",
                timeout=60000,
            )
        return self.page.locator(CARD)

    def unmount(self):
        self.page.evaluate("() => window.__harness.unmount()")
        for name in ("answers", "opened", "held", "calls"):
            self.page.evaluate("name => window.__harness[name].splice(0)", name)

    def answer(self, count=1):
        """The results the cards handed back, once `count` of them arrived."""
        self.page.wait_for_function(
            "count => window.__harness.answers.length >= count", arg=count, timeout=60000
        )
        return self.page.evaluate("() => window.__harness.answers.splice(0)")

    def take(self, name):
        return self.page.evaluate("name => window.__harness[name].splice(0)", name)

    def compose(self, text):
        """What the chat does with text sent from its composer: give it to the card, or send it on."""
        return self.page.evaluate("text => window.__harness.compose(text)", text)


CARD = ".ppt-master"

# What the chat makes of a finished plugin call, per language the chat check can run in: the
# group of tool calls opens through its label, and each row reads as the decision the user took.
CHAT_LANG = {
    "zh": {
        "locale": "zh-CN",
        "echo": "已记下你的备注",
        "pending": "演示方案待确认",
        "rows": [
            "已确认演示方案 · 第 1 阶段",
            "已跳过预览 · 阶段预览",
            "已批准整稿 · 整稿终审",
            "已结束查看 · 成稿查看",
        ],
    },
    "en": {
        "locale": "en-US",
        "echo": "已记下你的备注",
        "pending": "Presentation plan pending",
        "rows": [
            "Presentation plan confirmed · Stage 1",
            "Preview skipped · Stage preview",
            "Approved the whole deck · Final review",
            "View ended · Delivered deck",
        ],
    },
}


def stage_one(page, h, c, deck, project, shots):
    """The first card: what the deck is for, and how it is made."""
    core = page.locator("#ppt-master-prose-core_message")
    h.mount("confirm", project=f"projects/{project.name}")
    c.ok(
        "这份稿要达成什么目标" in page.locator(f"{CARD} h2").inner_text(),
        "stage 1 asks its question",
    )
    c.ok(core.input_value() == STAGE1["core_message"]["value"], "the recommendation is prefilled")
    page.locator(f"{CARD} summary", has_text="补充设置").click()
    c.ok(
        page.get_by_role("radio", name="PPT 16:9").get_attribute("aria-checked") == "true",
        "the recommended canvas is chosen",
    )
    page.locator(f"{CARD} summary", has_text="补充设置").click()
    # The featured templates come from the skill's own cover library.
    page.get_by_role("button", name="使用已有模板").click()
    c.ok(
        page.get_by_role("button", name=re.compile("浏览全部模板")).first.is_visible(),
        "the whole catalog is one step away",
    )
    page.get_by_role("button", name="选用此模板").first.click()
    picked = page.locator(f"{CARD} [data-ppt-master-selected-kind='deck']")
    c.ok(
        "中国电信" in picked.inner_text(), f"the chosen template is named: {picked.inner_text()!r}"
    )
    c.ok(
        "已选" in page.locator(f"{CARD} [data-ppt-master-template-summary]").inner_text(),
        "the summary follows the choice",
    )
    shots("stage-1-template")
    page.get_by_role("button", name=re.compile("浏览全部模板")).first.click()
    page.locator("[data-ppt-master-kind-select]").select_option("layout")
    layouts = page.locator('[data-ppt-master-view="gallery"][data-ppt-master-kind="layout"]')
    layouts.wait_for()
    c.ok(
        layouts.locator('[data-ppt-master-template="library:layout:editorial_bleed"]').count() == 0,
        "an image-only layout without artwork is not offered",
    )
    layouts.locator('[data-ppt-master-template="library:layout:presentation_core"]').click()
    samples = page.locator(".ppt-master-detail img")
    samples.first.scroll_into_view_if_needed()
    page.wait_for_function("document.querySelector('.ppt-master-detail img')?.naturalWidth > 0")
    c.ok(
        samples.count() == 3,
        "Stage 1 shows the same three populated sample slides as the launcher",
    )
    page.locator("[data-choose-template]").click()
    page.locator("[data-ppt-master-use-selected]").click()
    page.locator('[data-ppt-master-selected-kind="layout"]').wait_for()
    c.ok(
        page.locator("[data-ppt-master-selected-kind]").count() == 1 and picked.count() == 0,
        "choosing a layout replaces the deck in Stage 1",
    )
    page.locator(f"{CARD} [data-use-free]").click()
    c.ok(
        page.locator(f"{CARD} [data-ppt-master-selected-kind]").count() == 0,
        "free design drops the templates",
    )
    c.ok(
        page.locator(f"{CARD} [data-ppt-master-save]").inner_text() == "保存并稍后继续",
        "leaving is named",
    )
    shots("stage-1")
    core.fill("改写后的核心信息：先保住发布时间")
    page.locator(f"{CARD} [data-ppt-master-submit]").click()
    [answer] = h.answer()
    c.ok(
        (answer["status"], answer["stage"], answer["via"]) == ("confirmed", 1, "host"),
        "stage 1 confirmed",
    )
    c.ok(
        answer["template_selection"]["mode"] == "free_design",
        "the template choice is the skill's receipt",
    )
    # Only the skill writes a receipt, and it names the card round that carried the decision.
    evidence = read_json(project / "confirm_ui" / "confirmation.json")["evidence"]
    c.ok(evidence["host"] == "super-agent", "the receipt names this host")
    c.ok(
        re.fullmatch(r"dsh-answer/session/call-\d+/[0-9a-f-]{36}", evidence["receipt"]) is not None,
        f"the receipt is scoped to the call and round: {evidence['receipt']}",
    )
    c.ok(evidence["surface"] == "card:confirm:stage1", "the receipt names the card")
    result = read_json(project / "confirm_ui" / "result.json")
    c.ok(
        "改写后的核心信息" in json.dumps(result, ensure_ascii=False),
        "what the user typed reached the plan",
    )
    c.ok((project / "confirm_ui" / "dsh_project.json").is_file(), "a confirmed project is managed")
    c.ok(
        [call for call in deck.calls if call[0] == "confirm.submit"]
        == [("confirm.submit", "served")],
        "one submit reached the skill, and was served",
    )
    return answer


def stale_recommendation(page, h, c, deck, shots):
    """A recommendation that moved on under the card: nothing is lost, nothing is forced."""
    project = deck.new_project("stale")
    before = len(deck.calls)
    h.mount("confirm", project="projects/stale")
    page.locator("#ppt-master-prose-core_message").fill("用户在卡片上写下的核心信息")
    moved = json.loads(json.dumps(STAGE1))
    moved["core_message"]["value"] = "推荐文件里改过的另一条核心信息"
    write_json(project / "confirm_ui" / "recommendations.stage1.json", moved)
    page.locator(f"{CARD} [data-ppt-master-submit]").click()
    page.wait_for_selector(f"{CARD} [data-ppt-master-error]")
    error = page.locator(f"{CARD} [data-ppt-master-error]").inner_text()
    c.ok(
        "没有提交" in error or "过期" in error,
        f"the card says the submit did not go through: {error!r}",
    )
    c.ok(
        page.locator("#ppt-master-prose-core_message").input_value()
        == "用户在卡片上写下的核心信息",
        "what the user typed survives the refusal",
    )
    c.ok(h.take("answers") == [], "a refused submit ends nothing")
    shots("stale-view")
    page.locator(f"{CARD} [data-ppt-master-submit]").click()
    [answer] = h.answer()
    c.ok(
        answer["status"] == "confirmed", "the second submit goes through on the new recommendation"
    )
    c.ok(
        deck.calls[before:]
        == [
            ("confirm.view", "served"),
            ("confirm.submit", "stale_view"),
            ("confirm.view", "served"),
            ("confirm.submit", "served"),
        ],
        f"the skill refused the stale submit, and the card re-read before trying again: {deck.calls[before:]}",
    )


def save_and_resume(page, h, c, deck, shots):
    """Leaving is saving: the typed fields wait in the project for whoever comes back."""
    deck.new_project("resume")
    h.mount("confirm", project="projects/resume")
    page.locator("#ppt-master-prose-audience").fill("只给财务负责人看")
    page.locator(f"{CARD} [data-ppt-master-save]").click()
    [answer] = h.answer()
    c.ok((answer["status"], answer["draft_saved"]) == ("pending", True), "leaving saved the draft")
    c.ok("ppt_master_confirm" in answer["resume"], "the model is told how to come back")
    status = deck.skill("status", project="projects/resume")
    c.ok([draft["kind"] for draft in status["drafts"]] == ["confirm"], "the skill holds the draft")
    h.unmount()
    h.mount("confirm", project="projects/resume")
    c.ok(
        page.locator(f"{CARD} [data-ppt-master-restored]").is_visible(), "the draft is offered back"
    )
    c.ok(
        page.locator("#ppt-master-prose-audience").input_value() == "只给财务负责人看",
        "and the typed field is on the card",
    )
    c.ok(
        page.evaluate(
            "document.activeElement && document.activeElement.hasAttribute('data-ppt-master-focus')"
        ),
        "focus lands on the restored draft",
    )
    shots("restored-draft")
    h.unmount()


def stage_two(page, h, c, deck, project, digest, shots):
    """The second card: how the deck looks and how it is produced."""
    write_json(project / "confirm_ui" / "recommendations.stage2.json", stage2(digest))
    h.mount("confirm", project=f"projects/{project.name}")
    card = page.locator(CARD)
    c.ok(card.get_attribute("data-ppt-master-stage") == "2", "stage 2 is shown")
    c.ok("用什么方式呈现" in card.locator("h2").inner_text(), "stage 2 asks its question")
    c.ok(
        page.get_by_role("radio", name="清晰有力").get_attribute("aria-checked") == "true",
        "the recommended direction is chosen",
    )
    page.get_by_role("radio", name="大胆简洁").click()
    shots("stage-2")
    card.locator("[data-ppt-master-submit]").click()
    [answer] = h.answer()
    c.ok((answer["status"], answer["stage"]) == ("confirmed", 2), "stage 2 confirmed")
    # The skill records a direction by what it says: the third one's gates and palette.
    plan = read_json(project / "confirm_ui" / "result.json")
    c.ok(
        plan["mode_behavior"] == "金字塔基底，3 道结论闸门。"
        and plan["color"]["palette"]["background"] == PALETTES[2]["background"],
        "the chosen direction is the plan",
    )
    c.ok(
        deck.skill("status", project=f"projects/{project.name}")["drafts"] == [],
        "the draft closed with the receipt",
    )


def add_pages(project):
    """Three sound pages and a broken one, as a half-finished deck would have."""
    folder = project / "svg_output"
    folder.mkdir(parents=True, exist_ok=True)
    for position, color in enumerate(("#1A3A6B", "#E8A317", "#4A7BB5"), start=1):
        (folder / f"P0{position}.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720" width="1280" height="720">'
            f'<rect width="1280" height="720" fill="{color}"/>'
            f'<text x="80" y="140" font-size="72" fill="#fff">第 {position} 页</text></svg>',
            encoding="utf-8",
        )
    (folder / "P04.svg").write_text("<svg><broken", encoding="utf-8")


def whole_deck_review(page, h, c, deck, project, shots):
    """The final review: a broken page blocks approval; a sound deck is approved in so many words."""
    add_pages(project)
    card = h.mount("preview", project=f"projects/{project.name}", purpose="final", pages="all")
    c.ok("审阅整份演示稿" in card.locator("h2").inner_text(), "the review is named")
    c.ok(card.locator("[data-ppt-master-slide]").count() == 3, "the sound pages are on the card")
    approve = card.locator("[data-ppt-master-approve]")
    c.ok(approve.is_disabled(), "a broken page keeps the deck from being approved")
    c.ok("P04.svg" in card.inner_text(), "and the card names it")
    shots("review-broken-page")
    h.unmount()

    (project / "svg_output" / "P04.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720"><rect width="1280" '
        'height="720" fill="#111"/><text x="80" y="140" font-size="72" fill="#fff">第 4 页</text></svg>',
        encoding="utf-8",
    )
    (project / "spec_lock.md").write_text(
        """## canvas
- viewBox: 0 0 1280 720
- format: ppt169

## typography
- font_family: Arial
- title_family: Arial
- body_family: Arial
- body: 20
- title: 72

## colors
- bg: #FFFFFF
- primary: #224466
- accent: #EE9900
- text: #222222

## pptx_structure
- mode: flat

## communication
- primary_language: zh-CN
""",
        encoding="utf-8",
    )
    subprocess.run(
        [
            deck.plugin.python,
            deck.plugin.skill_dir / "scripts/svg_quality_checker.py",
            project,
            "--canonical-authoring",
            "--stage",
            "final",
            "--json",
        ],
        check=True,
    )
    card = h.mount("preview", project=f"projects/{project.name}", purpose="final", pages="all")
    # A change request is bound to the page on screen and blocks the way forward until it is sent.
    card.locator("[data-ppt-master-add]").click()
    card.locator("[data-ppt-master-request] textarea").fill("标题太长，改成“三季度风险”")
    c.ok(
        approve.is_disabled() or card.locator("[data-ppt-master-approve]").is_disabled(),
        "a typed request holds approval",
    )
    c.ok(len(h.take("held")) == 0, "an untimed review has no clock to hold")
    card.locator("[data-ppt-master-revise]").click()
    [answer] = h.answer()
    c.ok(
        (answer["status"], answer["decision"]) == ("reviewed", "revise"),
        "the requests go back as a revision",
    )
    c.ok(
        answer["requests"]
        == [{"index": 1, "file": "P01.svg", "text": "标题太长，改成“三季度风险”"}],
        "each request names its page and file",
    )
    c.ok(
        answer["export_allowed"] is False and answer["review"] == "pending",
        "a revision never permits export",
    )
    h.unmount()

    card = h.mount("preview", project=f"projects/{project.name}", purpose="final", pages="all")
    c.ok(card.locator("[data-ppt-master-slide]").count() == 4, "every page is previewable")
    approve = card.locator("[data-ppt-master-approve]")
    page.wait_for_function("() => !document.querySelector('[data-ppt-master-approve]').disabled")
    shots("review-ready")
    approve.click()
    [answer] = h.answer()
    c.ok(
        (answer["status"], answer["decision"], answer["export_allowed"])
        == ("reviewed", "approve", True),
        "the whole deck is approved",
    )
    c.ok(
        answer["covers_deck"] is True and answer["next"] == "export",
        "and that is what permits export",
    )
    review = read_json(project / "confirm_ui" / "final_review.json")
    c.ok(
        review["receipt"].startswith("dsh-answer/session/"),
        "the skill recorded the approval under the card's receipt",
    )
    c.ok(
        re.fullmatch(r"[0-9a-f]{64}", answer["revision"]) is not None,
        "the approved revision travels with the answer",
    )
    shots("review-approved")
    h.unmount()
    return answer["revision"]


def staged_look(page, h, c, deck, project, shots):
    """A stage preview is paced: writing freezes it, a look that outlives its budget just carries on."""
    card = h.mount(
        "preview", project=f"projects/{project.name}", purpose="stage", pages="1-2", budget_s=4
    )
    countdown = card.locator("[data-ppt-master-countdown]")
    c.ok("秒后自动继续" in countdown.inner_text(), "the card counts down")
    c.ok(card.locator("[data-ppt-master-save]").is_visible(), "the look can be saved and left")
    card.locator("[data-ppt-master-add]").click()
    c.ok("倒计时已暂停" in countdown.inner_text(), "writing freezes the countdown")
    c.ok(len(h.take("held")) == 1, "and tells the service to keep waiting")
    shots("stage-paused")
    card.locator("[data-ppt-master-approve]").click()
    [answer] = h.answer()
    c.ok(
        (answer["status"], answer["reason"], answer["continue"]) == ("skipped", "skipped", True),
        "continuing production skips the look",
    )
    c.ok(
        answer["batch"] == {"from": 1, "to": 2, "of": 2} and answer["export_allowed"] is False,
        "the answer names its batch",
    )
    h.unmount()

    started = time.monotonic()
    h.mount("preview", project=f"projects/{project.name}", purpose="stage", pages="1", budget_s=2)
    [answer] = h.answer()
    c.ok(
        (answer["status"], answer["reason"], answer["continue"]) == ("skipped", "timeout", True),
        "a look nobody answers ends by itself",
    )
    c.ok(answer["shown"] == 1 and answer["total"] == 4, "with what was shown")
    c.ok(time.monotonic() - started < 12, "and not long after its budget")
    h.unmount()


def delivered_deck(page, h, c, deck, project, shots):
    """Open and inspect the PPTX released for the approved revision."""
    release = deck.skill(
        "delivery.publish",
        project=str(project),
        revision=read_json(project / "confirm_ui/final_review.json")["revision"],
        publish={"speaker_notes": False},
    )
    deck_path = Path(release["path"])
    with zipfile.ZipFile(deck_path) as package:
        slides = [p for p in package.namelist() if re.fullmatch(r"ppt/slides/slide[0-9]+\.xml", p)]
        c.ok(len(slides) == 4 and package.testzip() is None, "release contains four intact slides")
        c.ok(all(b"<a:t>" in package.read(p) for p in slides), "all four slides have editable text")
    card = h.mount(
        "preview",
        project=f"projects/{project.name}",
        purpose="delivered",
        delivered=str(deck_path),
    )
    c.ok("成稿已导出" in card.locator("h2").inner_text(), "the card says the deck is ready")
    c.ok(deck_path.name in card.inner_text(), "and names the file")
    shots("delivered")
    card.locator("[data-ppt-master-open-deck]").click()
    opened = h.take("opened")
    c.ok(
        opened == [f"projects/{project.name}/exports/{deck_path.name}"],
        f"opening hands the deck to the user by its workspace path: {opened}",
    )
    page.evaluate("() => { window.__harness.services.openFail = true; }")
    card.locator("[data-ppt-master-open-deck]").click()
    page.wait_for_selector(f"{CARD} [data-ppt-master-retry]")
    c.ok("没有下载成功" in card.inner_text(), "a download that fails says so and offers a retry")
    page.evaluate("() => { window.__harness.services.openFail = false; }")
    card.locator("[data-ppt-master-close]").click()
    [answer] = h.answer()
    c.ok(
        (answer["status"], answer["decision"], answer["next"]) == ("closed", "none", "none"),
        "ending the view exports nothing again",
    )
    h.unmount()
    return deck_path


def theme_delivery(h, checks, deck):
    """Confirm both theme families with real native receipts when installed."""
    library = deck.plugin.catalog()
    for name in ("dashi-01", "brand-google"):
        key = f"library:local:deck:{name}"
        if key not in library.items:
            continue
        entry = library.items[key]
        project = deck.new_project(name)
        deck.run_requests[str(project.resolve())] = {"ppt_template": {"template_keys": [key]}}
        card = h.mount("confirm", project=f"projects/{name}")
        checks.ok(
            entry["label"] in card.locator("[data-ppt-master-selected-kind]").inner_text(),
            f"{name} preselected by name",
        )
        card.locator("[data-ppt-master-submit]").click()
        [answer] = h.answer()
        selected = answer["template_selection"]
        install = read_json(project / "template_install.json")
        checks.ok(
            [i["id"] for i in selected["selections"]] == [name]
            and install["selection_sha256"] == selected["selection_sha256"]
            and len(list((project / "templates").glob("*.svg"))) == len(entry["pages"]) == 5,
            f"{name} installs exactly its five previewed layouts",
        )
        h.unmount()

        locked_plan(h, checks, deck, project, selected, entry)


def locked_plan(h, checks, deck, project, selected, entry):
    """Three content strategies, one template. Use actual native prototype identities."""
    rec = stage2(selected["selection_sha256"])
    rec["page_count"] = {"value": "5"}
    rec["template_application"] = {"value": "保留模板母版，第 4 页重排。"}
    google = project.name == "brand-google"
    primary = "#1967D2" if google else "#5B8DEF"
    rec["recommend"]["image_usage"] = ["none"]
    names = ["证据优先", "叙事导读", "速查手册"]
    titles = ["关键指标", "本季发生了什么变化？", "季度数据速查"]
    originals = sorted((project / "templates").glob("*.svg"))
    for i, candidate in enumerate(rec["design_directions"]["candidates"]):
        candidate.update(
            name=names[i],
            note=["先展示指标，再说明原因。", "从一次交付延迟讲起。", "按责任部门组织数据。"][i],
            base_visual_style="soft-rounded",
            visual_style_behavior="沿用模板及固定配色。",
            color={"name": entry["label"], "palette": {**PALETTES[0], "primary": primary}},
            page_plan=[
                {
                    "page": j,
                    "title": title,
                    "source_prototype": originals[j - 1].stem,
                    "application": "adaptive" if j == 4 else "reuse",
                    **(
                        {"reason": "季度柱图不适合分组说明", "preserve": ["master", "footer"]}
                        if j == 4
                        else {}
                    ),
                }
                for j, title in enumerate(
                    ["季度复盘", titles[i], "进度与风险", "问题原因", "下一步"], 1
                )
            ],
        )
        candidate["typography"]["fixed"] = True
    write_json(project / "confirm_ui/recommendations.stage2.json", rec)
    card = h.mount("confirm", project=f"projects/{project.name}")
    checks.ok(
        card.locator(".ppt-master-cover-fan").count() == 0
        and card.get_by_text(re.compile("全部风格")).count() == 0,
        "no style gallery in locked deck",
    )
    sample = card.locator(".ppt-plan-image img")
    checks.ok(
        sample.get_attribute("src").endswith(entry["pages"][0]), "same catalog sample at stage 2"
    )
    card.locator(".ppt-plan-image").click()
    card.locator("dialog").get_by_role("button", name="下一个模板").click()
    checks.ok(
        card.locator("dialog img").get_attribute("src").endswith(entry["pages"][1]),
        "ordered samples",
    )
    h.page.keyboard.press("Escape")
    card.get_by_role("button", name="上一个模板").click()
    for i in [2, 1, 0]:
        card.locator(f'[data-ppt-master-direction="{i}"]').click()
        checks.ok(
            titles[i] in card.locator("[data-page-plan]").inner_text(), "plan follows strategy"
        )
    if google:
        card.locator("#ppt-master-page-count").fill("7")
        checks.ok(
            "重新规划" in card.locator("[data-ppt-master-submit]").inner_text(),
            "page count change cannot directly confirm",
        )
        card.locator("[data-ppt-master-submit]").click()
        [request] = h.answer()
        checks.ok(request.get("reason") == "replan", "replan is distinct from pausing")
        h.unmount()
        pending = read_json(project / "confirm_ui/replan.json")
        rec["request_id"] = pending["request_id"]
        rec["page_count"]["value"] = "7"
        for c in rec["design_directions"]["candidates"]:
            c["page_plan"].extend(
                {**c["page_plan"][1], "page": n, "title": f"补充材料 {n}"} for n in (6, 7)
            )
        write_json(project / "confirm_ui/recommendations.stage2.json", rec)
        card = h.mount("confirm", project=f"projects/{project.name}")
        checks.ok(card.locator(".ppt-plan-line").count() == 7, "only new plan is ready")
        card.get_by_role("button", name="更换模板").click()
        card.get_by_role("button", name="沿用模板").click()
        checks.ok(card.locator("[data-page-plan]").is_visible(), "cancel keeps plan")
        card.get_by_role("button", name="更换模板").click()
        card.get_by_role("alert").get_by_role("button", name="更换模板").click()
        [answer] = h.answer()
        checks.ok(answer.get("reason") == "reselect_template", "explicitly return to Stage 1")
        h.unmount()
        card = h.mount("confirm", project=f"projects/{project.name}")
        card.locator("[data-use-free]").click()
        card.locator("[data-ppt-master-submit]").click()
        [answer] = h.answer()
        h.unmount()
        free = stage2(answer["template_selection"]["selection_sha256"])
        free["plan_round"] = answer["result"]["plan_round"]
        for candidate in free["design_directions"]["candidates"]:
            candidate["base_visual_style"] = "soft-rounded"
        write_json(project / "confirm_ui/recommendations.stage2.json", free)
        card = h.mount("confirm", project=f"projects/{project.name}")
        checks.ok(card.locator(".ppt-master-cover-fan img").count() == 1, "deduplicated sample")
        card.get_by_role("button", name=re.compile("全部风格")).click()
        card.locator('[data-ppt-style="ink-wash"]').click()
        card.locator("[data-ppt-master-submit]").click()
        [answer] = h.answer()
        result = answer["result"]
        checks.ok(
            result.get("presentation_mode") == "free_design"
            and result.get("visual_style_override") == "ink-wash"
            and "page_plan" not in result,
            "free design uses the chosen style after reselect",
        )
        h.unmount()
        return
    if deck.output:
        for size in (320, 390, 768, 1440):
            h.page.set_viewport_size({"width": size, "height": 1200})
            checks.ok(card.evaluate("e=>e.scrollWidth<=e.clientWidth+1"), f"plan fits {size}px")
            card.screenshot(path=str(deck.output / f"locked-{size}.png"))
        h.page.set_viewport_size({"width": 860, "height": 1400})
    card.get_by_role("radio", name=re.compile("近读")).click()
    card.locator("[data-ppt-master-save]").click()
    h.answer()
    h.unmount()
    rec["design_directions"]["candidates"].reverse()
    write_json(project / "confirm_ui/recommendations.stage2.json", rec)
    card = h.mount("confirm", project=f"projects/{project.name}")
    checks.ok(titles[0] in card.locator("[data-page-plan]").inner_text(), "restored by strategy id")
    card.locator("[data-ppt-master-submit]").click()
    [answer] = h.answer()
    result = answer["result"]
    checks.ok(
        result.get("direction_id") == "direction-1"
        and not result.get("visual_style_override")
        and result["page_plan"][3]["application"] == "adaptive"
        and result["template_id"] == "dashi-01"
        and result["delivery_purpose"] == "text",
        "locked result contains selected plan and template",
    )
    h.unmount()


def template_delivery(h, checks, deck, output, shots):
    """Use one real receipt through installation, Stage 2, review and native export."""
    project = deck.new_project("launcher")
    deck.run_requests[str(project.resolve())] = {
        "ppt_template": {
            "template_keys": ["library:deck:中国电信"],
            "visual_style": "ink-wash",
        }
    }
    card = h.mount("confirm", project="projects/launcher")
    checks.ok(
        "中国电信" in card.locator("[data-ppt-master-selected-kind]").inner_text(),
        "only the launcher deck is selected on Stage 1",
    )
    card.locator("[data-ppt-master-submit]").click()
    [answer] = h.answer()
    selected = answer["template_selection"]
    checks.ok(
        {i["id"] for i in selected["selections"]} == {"中国电信"}
        and answer["result"]["preferred_visual_style"] == "ink-wash",
        "the skill recorded the deck and visual preference",
    )
    install = read_json(project / "template_install.json")
    checks.ok(
        install["selection_sha256"] == selected["selection_sha256"]
        and install["active_roster"]["kind"] == "deck",
        "installed roster matches the receipt",
    )
    h.unmount()
    design = stage2(selected["selection_sha256"])
    design["design_directions"]["candidates"][1]["color"] = {
        "name": "中国电信品牌红",
        "palette": {**PALETTES[0], "primary": "#C00000", "accent": "#C00000"},
    }
    design["template_application"] = {"value": "沿用中国电信母版与封面版式，展示本季度经营数据。"}
    write_json(project / "confirm_ui/recommendations.stage2.json", design)
    card = h.mount("confirm", project="projects/launcher")
    checks.ok(
        "水墨" in card.locator(".ppt-master-direction-info").inner_text(),
        "Stage 2 reopened the preferred visual sample",
    )
    gallery = card.get_by_role("button", name=re.compile("全部风格"))
    enlarge = card.get_by_role("button", name="放大样张")
    gallery.click()
    checks.ok(
        card.locator('[data-ppt-style="ink-wash"]').get_attribute("aria-pressed") == "true"
        and h.page.get_by_role("dialog").count() == 0,
        "inline gallery highlights the inherited style",
    )
    shots("inline-styles")
    card.locator('[data-ppt-style="blueprint"]').click()
    checks.ok(
        "蓝图" in card.locator(".ppt-master-direction-info").inner_text()
        and gallery.get_attribute("aria-expanded") == "false"
        and h.take("answers") == [],
        "choosing a style updates the draft and keeps confirmation pending",
    )
    enlarge.click()
    checks.ok(
        card.locator(".ppt-master-inline-sample").is_visible()
        and h.page.get_by_role("dialog").count() == 0,
        "sample enlargement stays inside the same card",
    )
    card.locator(".ppt-master-style-panel").get_by_role("button", name="收起样张").click()
    gallery.click()
    checks.ok(
        card.locator('[data-ppt-style="blueprint"]').get_attribute("aria-pressed") == "true",
        "reopening the gallery shows the revised draft",
    )
    card.locator('[data-ppt-style="ink-wash"]').click()
    shots("template-design")
    card.locator("[data-ppt-master-submit]").click()
    [decision] = h.answer()
    checks.ok(
        decision["stage"] == 2
        and decision["result"]["visual_style_override"] == "ink-wash"
        and decision["result"]["color"]["palette"]["primary"] == "#C00000"
        and decision["result"]["template_application"] == design["template_application"]["value"],
        "template application persisted in final plan",
    )
    h.unmount()
    prototype = (project / "templates/01_cover.svg").read_text()
    for key, value in {
        "TITLE": "季度经营复盘",
        "SUBTITLE": "政企服务与交付进展",
        "AUTHOR": "经营分析组",
        "DATE": "2026",
    }.items():
        prototype = prototype.replace("{{" + key + "}}", value)
    (project / "svg_output").mkdir()
    (project / "svg_output/P01.svg").write_text(prototype)
    # Apply the confirmed motif as editable paths inside the content area, retaining
    # the template's Master, Layout, fixed atoms and placeholder topology.
    body = (project / "templates/04_content.svg").read_text()
    for key, value in {
        "SECTION_NAME": "经营复盘",
        "PAGE_TITLE": "本季交付偏差集中在验收环节",
        "CONTENT_AREA": "偏差分析",
        "SOURCE": "示例数据 · 政企项目交付复盘",
        "PAGE_NUM": "02",
    }.items():
        body = body.replace("{{" + key + "}}", value)
    style_id = decision["result"]["visual_style_override"]
    sample = (
        deck.plugin.skill_dir / "scripts/confirm_ui/static/style_previews" / (style_id + ".svg")
    )
    paths = ET.parse(sample).getroot().findall("{http://www.w3.org/2000/svg}path")
    ET.register_namespace("", "http://www.w3.org/2000/svg")
    brushwork = "".join(ET.tostring(path, encoding="unicode") for path in paths)
    notes = """
      <g id="variance-analysis" data-pptx-bounds="110 225 462 240" font-family="Microsoft YaHei, Arial" fill="#2B2F33">
        <text x="118" y="286" font-size="48" font-weight="700">3 / 12</text>
        <text x="118" y="335" font-size="24">三个项目晚于计划完成验收</text>
        <text x="118" y="410" font-size="20">共同原因是验收材料补交。</text>
        <text x="118" y="450" font-size="20">下季试行交付前一周预审。</text>
      </g>"""
    ink = f'<g id="ink-wash-brushwork" data-pptx-bounds="590 265 475 310" transform="translate(90 70) scale(0.82)">{brushwork}</g>'
    (project / "svg_output/P02.svg").write_text(body.replace("</svg>", notes + ink + "</svg>"))
    (project / "design_spec.md").write_text("""- **Visual style**: ink-wash

## IX. Content Outline

#### Slide 01 - 季度经营复盘
- **Audience move**: 明确复盘对象与范围。
- **Relationships**: 封面引入本季的交付复盘。

#### Slide 02 - 交付偏差
- **Audience move**: 判断是否试行验收预审。
- **Relationships**: 从延期数量追溯到材料补交，提出预审措施。
""")
    (project / "spec_lock.md").write_text("""## canvas
- viewBox: 0 0 1280 720
- format: ppt169
## communication
- primary_language: zh-CN
- audience: 政企项目管理层
- objective: 确认验收预审试点
- core_message: 材料补交拖延验收，建议交付前一周预审。
## visual_style
- visual_style: ink-wash
## typography
- font_family: Microsoft YaHei, Arial
- title_family: Microsoft YaHei, Arial
- body_family: Microsoft YaHei, Arial
- title: 42
- body: 18
## colors
- bg: #FFFFFF
- primary: #C00000
- accent: #C00000
- text: #111827
## pptx_structure
- mode: structured
- template_adherence: strict
- template_reuse_scope: layout
## pptx_masters
- china_telecom_brand_master: China Telecom Brand
- china_telecom_content_master: China Telecom Content
## pptx_layouts
- cover: china_telecom_brand_master | Cover | template:01_cover
- content: china_telecom_content_master | Title and Content | template:04_content
## page_pptx_layouts
- P01: cover
- P02: content
## page_layouts
- P01: 01_cover
- P02: 04_content
""")
    subprocess.run(
        [
            deck.plugin.python,
            deck.plugin.skill_dir / "scripts/svg_quality_checker.py",
            project,
            "--canonical-authoring",
            "--stage",
            "final",
            "--json",
        ],
        check=True,
    )
    card = h.mount("preview", project="projects/launcher", purpose="final", pages="all")
    card.locator('[data-ppt-master-slide="P02.svg"]').click()
    shots("template-final-review")
    card.locator("[data-ppt-master-approve]").click()
    [review] = h.answer()
    checks.ok(review.get("export_allowed") is True, "template deck revision passed final review")
    release = deck.skill(
        "delivery.publish",
        project=str(project),
        revision=review["revision"],
        publish={"speaker_notes": False},
    )
    path = Path(release["path"])
    with zipfile.ZipFile(path) as pptx:
        slide = pptx.read("ppt/slides/slide1.xml")
        checks.ok(
            pptx.testzip() is None
            and "季度经营复盘".encode() in slide
            and slide.count(b"<p:ph ") == 4,
            "export has four editable template placeholders",
        )

        def parent_part(part, kind):
            folder, file = posixpath.split(part)
            rels = ET.fromstring(pptx.read(f"{folder}/_rels/{file}.rels"))
            target = next(r.attrib["Target"] for r in rels if r.attrib["Type"].endswith("/" + kind))
            return posixpath.normpath(posixpath.join(folder, target))

        layout = parent_part("ppt/slides/slide1.xml", "slideLayout")
        master = parent_part(layout, "slideMaster")
        checks.ok(
            b"China Telecom Brand" in pptx.read(master) and b'name="Cover"' in pptx.read(layout),
            "the exported slide references the selected layout and its native master",
        )
        body_slide = pptx.read("ppt/slides/slide2.xml")
        checks.ok(
            b"custGeom" in body_slide
            and "三个项目".encode() in body_slide
            and b"Title and Content"
            in pptx.read(parent_part("ppt/slides/slide2.xml", "slideLayout")),
            "the content layout carries editable ink paths and operating review text",
        )
        media = {pptx.read(name) for name in pptx.namelist() if name.startswith("ppt/media/")}
        checks.ok(
            (project / "images/logo.png").read_bytes() in media,
            "the exported brand logo matches the template bytes",
        )
    if output:
        shutil.copyfile(path, output / "template-reviewed.pptx")
    h.unmount()


def failures(page, h, c, deck, shots):
    """What cannot be done on a card ends the call with the skill's own reason."""
    h.mount("confirm", project="../outside", wait=False)
    [answer] = h.answer()
    c.ok(
        answer["status"] == "error" and answer["error"]["code"] == "project_outside_workspace",
        "a project outside the workspace is refused",
    )
    c.ok(
        answer["fallback"] == "page" and "页面分支" in answer["note"],
        "with the page as the way out",
    )
    # The card says why it ended, for as long as the reply takes to take over.
    page.wait_for_selector(f"{CARD} .ppt-master-note-error")
    c.ok(
        "不在当前会话工作目录内" in page.locator(CARD).inner_text(), "and the card says so in words"
    )
    h.unmount()
    h.mount("confirm", project="projects/never-made", wait=False)
    [answer] = h.answer()
    c.ok(answer["error"]["code"] == "not_found", "a missing project is named by the skill")
    c.ok(
        answer["fallback"] is None,
        "a missing project is the skill's own refusal, not a reason to leave for the page",
    )
    page.wait_for_selector(f"{CARD} .ppt-master-note-error")
    c.ok("does not exist" in page.locator(CARD).inner_text(), "shown in the skill's words")
    shots("failure")


def typed_instead(page, h, c, deck, project, shots):
    """Text sent from the composer while a card waits is the user's answer in their own words."""
    note = "受众改成一线销售团队"
    c.ok(h.compose(note) == "message", "with no card waiting, the composer's text stays a message")
    deck.new_project("typed")
    before = len(deck.calls)
    h.mount("confirm", project="projects/typed")
    c.ok(h.compose("   ") == "message", "nor does an empty one reach the card")
    c.ok(h.compose(note) == "taken", "the waiting card takes it")
    [answer] = h.answer()
    c.ok(
        (answer["status"], answer["user_note"], answer["draft_saved"]) == ("pending", note, False),
        f"and hands it back as why nothing was confirmed: {answer}",
    )
    c.ok(answer["stage"] == 1 and "ppt_master_confirm" in answer["resume"], "with the way back")
    c.ok(
        [call for call in deck.calls[before:] if call[0] == "confirm.submit"] == [],
        "and nothing submitted to the skill on the card's behalf",
    )
    page.wait_for_selector(f"{CARD} [data-ppt-master-submit]", state="detached")
    c.ok(h.compose(note) == "message", "once answered, the text is a message again")
    shots("note-taken")
    h.unmount()

    before = len(deck.calls)
    h.mount("preview", project=f"projects/{project.name}", purpose="final", pages="all")
    page.wait_for_function("() => !document.querySelector('[data-ppt-master-approve]').disabled")
    c.ok(h.compose(note) == "taken", "a waiting review takes it too")
    [answer] = h.answer()
    c.ok(
        (answer["status"], answer["decision"], answer["reason"], answer["export_allowed"])
        == ("reviewed", "revise", "note", False),
        f"and reads it as a request on the whole deck: {answer}",
    )
    c.ok(
        answer["requests"] == [{"index": None, "file": None, "text": note}],
        "one request, bound to no page",
    )
    c.ok(
        [call for call in deck.calls[before:] if call[0] == "preview.approve"] == [],
        "and nothing approved on the card's behalf",
    )
    h.unmount()


def cards(options, checks, errors):
    """The cards on a harness page, against the real skill."""
    from playwright.sync_api import sync_playwright

    deck = Deck(options.plugin.skill_dir.expanduser(), options.plugin.python.expanduser())
    deck.output = options.output
    Surface.deck = deck
    server = http.server.ThreadingHTTPServer(("127.0.0.1", free_port()), Surface)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    bridge = f"http://127.0.0.1:{server.server_address[1]}"
    vite_port = free_port()
    dev = start_vite(vite_port)
    try:
        page_url = f"http://127.0.0.1:{vite_port}/src/plugins/harness/index.html"
        wait_http(page_url, dev)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.getenv("CHROME_BIN"))
            page = browser.new_page(viewport={"width": 860, "height": 1400})
            page.set_default_timeout(20000)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on(
                "console",
                lambda message: errors.append(message.text) if message.type == "error" else None,
            )
            try:
                # This stand-in serves the bridge only. Route catalog requests to the same
                # registered sample files and prototype renderer as the service.
                library = deck.plugin.catalog()

                def sample_route(route):
                    query = parse_qs(urlsplit(route.request.url).query)
                    key, role = query["key"][0], query["role"][0]
                    path = library.assets[key, role]
                    if role.startswith("page-"):
                        entry = library.items[key]
                        subject = entry.get("subject") or entry["label"]
                        body = sample_svg(
                            path, subject, int(role[5:]), key, library.examples.get(key)
                        )
                        route.fulfill(content_type="image/svg+xml", body=body)
                    else:
                        route.fulfill(path=path)

                page.route("**/plugins/ppt-master/catalog/image?*", sample_route)
                h = Harness(page, f"{page_url}?surface={bridge}")

                def shots(name):
                    if options.output:
                        options.output.mkdir(parents=True, exist_ok=True)
                        page.locator(CARD).screenshot(path=str(options.output / f"{name}.png"))

                project = deck.new_project("demo")
                stage_one(page, h, checks, deck, project, shots)
                selection = read_json(project / "confirm_ui" / "template_selection.json")
                h.unmount()
                stale_recommendation(page, h, checks, deck, shots)
                h.unmount()
                save_and_resume(page, h, checks, deck, shots)
                stage_two(page, h, checks, deck, project, selection["selection_sha256"], shots)
                h.unmount()
                whole_deck_review(page, h, checks, deck, project, shots)
                staged_look(page, h, checks, deck, project, shots)
                pptx = delivered_deck(page, h, checks, deck, project, shots)
                if options.output:
                    shutil.copyfile(pptx, options.output / "reviewed-deck.pptx")
                theme_delivery(h, checks, deck)
                template_delivery(h, checks, deck, options.output, shots)
                typed_instead(page, h, checks, deck, project, shots)
                failures(page, h, checks, deck, shots)
            finally:
                browser.close()
    finally:
        stop(dev)
        server.shutdown()
        shutil.rmtree(deck.root, ignore_errors=True)


def chat(checks, errors, output, lang):
    """The whole offline deck inside the real chat, on a throwaway service and dev server."""
    sys.path.insert(0, str(ROOT / "tests"))
    from plugin_fixture import install

    data = Path(tempfile.mkdtemp(prefix="ppt-master-chat-"))
    skill = install(data / "skill")
    spec = skill / "templates/styles/academic-research/templates/design_spec.md"
    spec.parent.mkdir(parents=True)
    spec.write_text("---\nkind: style\nstyle_id: academic-research\n---\n# Research")
    write_json(skill / "templates/styles/styles_index.json", {"academic-research": {}})
    write_json(
        skill / "assets/template-covers/style/posters.json",
        {"academic-research": {"label": "学术研究"}},
    )
    brand = skill / "templates/brands/google/templates"
    brand.mkdir(parents=True)
    (brand / "design_spec.md").write_text("---\nkind: brand\nbrand_id: google\n---")
    write_json(skill / "templates/brands/brands_index.json", {"google": {}})
    api_port, vite_port = free_port(), free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HARNESS_", "OTEL_"))}
    env.update(
        HARNESS_DATA_DIR=str(data / "service"),
        HARNESS_PLUGINS=json.dumps(
            {"ppt-master": {"skill_dir": str(skill), "python": sys.executable}}
        ),
        HARNESS_ALLOWED_ORIGINS=json.dumps([f"http://127.0.0.1:{vite_port}"]),
    )
    keep = False
    log = data / "api.log"
    api = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "super_agent.demo:build_demo_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(api_port),
            "--no-proxy-headers",
            "--no-access-log",
        ],
        cwd=ROOT,
        env=env,
        stdout=log.open("w"),
        stderr=subprocess.STDOUT,
    )
    dev = start_vite(vite_port)
    base, site = f"http://127.0.0.1:{api_port}", f"http://127.0.0.1:{vite_port}"
    try:
        wait_http(base + "/health", api)
        wait_http(site + "/", dev)
        drive_chat(checks, errors, output, base, site, data, lang)
    except BaseException:
        # Whatever went wrong, the service's own account of it comes first.
        keep = True
        print(log.read_text(errors="replace")[-3000:])
        print(f"kept {data}")
        raise
    finally:
        stop(dev)
        stop(api)
        if not keep:
            shutil.rmtree(data, ignore_errors=True)


def drive_chat(checks, errors, output, base, site, data, lang):
    import httpx
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright

    ui = CHAT_LANG[lang]
    with httpx.Client(base_url=base, trust_env=False, timeout=30) as client:
        home = client.post("/assistant").raise_for_status().json()
        credential = (
            client.post("/credential/", json={"data": {"type": "harness_demo", "name": "Offline"}})
            .raise_for_status()
            .json()["credential_id"]
        )
        client.patch(
            f"/sessions/{home['session_id']}",
            params={"agent_id": home["agent_id"]},
            json={
                "chat_model_config": {
                    "credential_id": credential,
                    "model": "demo",
                    "type": "harness_demo_model",
                    "parameters": {},
                }
            },
        ).raise_for_status()

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.getenv("CHROME_BIN"))
            context = browser.new_context(
                viewport={"width": 1440, "height": 1000},
                accept_downloads=True,
                locale=ui["locale"],
            )
            page = context.new_page()
            page.set_default_timeout(30000)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on(
                "console",
                lambda message: errors.append(message.text) if message.type == "error" else None,
            )

            def shots(name):
                if output:
                    output.mkdir(parents=True, exist_ok=True)
                    page.screenshot(
                        path=str(output / f"chat-{lang}-{name}.png"), animations="disabled"
                    )

            try:
                page.goto(site)
                page.locator("form input[type=url]").fill(base)
                page.locator("form input[type=text]").fill("operator")
                page.locator("form input[type=text]").press("Enter")
                # The page keeps the address only once the service has answered its health check.
                page.wait_for_function(
                    "base => localStorage.getItem('server_url') === base", arg=base
                )
                page.goto(f"{site}/chat/{home['agent_id']}/{home['session_id']}")
                field = page.locator("#tour-chat-input textarea")
                params = {"session_id": home["session_id"]}

                def parked(what):
                    """The run is waiting on the card that is showing, and stays waiting."""
                    deadline, since = time.monotonic() + 15, None
                    run = {}
                    while time.monotonic() < deadline:
                        run = client.get("/runs", params=params).raise_for_status().json()[0]
                        if run["state"] == "waiting_user" and run["reason"] == "approval":
                            # Past the service's own polling interval: a reply still moving would
                            # have been recorded as running again.
                            since = since or time.monotonic()
                            if time.monotonic() - since > 1.5:
                                return checks.ok(True, what)
                        else:
                            since = None
                        time.sleep(0.25)
                    checks.ok(False, f"{what}: {run.get('state')}, {run.get('reason')}")

                confirm = page.locator(f'{CARD}[data-ppt-master-view="confirm"]')

                # A card can be answered without being touched: what the composer sends while it
                # waits is the user's word to the card, and never a message of its own.
                note = "受众改成一线销售团队"
                page.get_by_role("button", name="PPT", exact=True).click()
                gallery = page.get_by_role("region", name=re.compile("模板库|Template gallery"))
                entry = gallery.locator('[data-ppt-entry="library:style:academic-research"]')
                field.fill("演示 ppt-master")
                composer = page.locator("#tour-chat-input")
                dimensions = "el => [el.offsetWidth, el.offsetHeight]"
                initial_size = composer.evaluate(dimensions)
                brand_tile = gallery.locator('[data-ppt-entry="library:brand:google"]')
                brand_tile.click()
                preview = entry.locator("..").get_by_role("button").last
                preview.click()
                checks.ok(
                    gallery.locator(".ppt-template-preview").is_visible()
                    and page.get_by_role("dialog").count() == 0,
                    "template preview stays in the launcher",
                )
                page.keyboard.press("Escape")
                checks.ok(entry.get_attribute("aria-pressed") == "false", "dismiss keeps selection")
                checks.ok(brand_tile.get_attribute("aria-pressed") == "true", "preview keeps pick")
                preview.click()
                checks.ok(
                    gallery.locator(".ppt-template-preview [aria-pressed]").count() == 0
                    and gallery.locator(".ppt-template-pages img").count() == 1,
                    "only the slide sample is shown",
                )
                gallery.locator("[data-ppt-use]").click()
                checks.ok(
                    brand_tile.get_attribute("aria-pressed") == "false"
                    and entry.get_attribute("aria-pressed") == "true",
                    "use replaces the previous pick across categories",
                )
                brand_tile.click()
                entry.click()
                checks.ok(
                    gallery.locator("[data-ppt-entry][aria-pressed=true]").count() == 1,
                    "direct picks are also exclusive",
                )
                checks.ok(
                    entry.get_attribute("aria-pressed") == "true", "explicit gallery selection"
                )
                checks.ok(field.input_value() == "演示 ppt-master", "selection preserves the topic")
                checks.ok(composer.evaluate(dimensions) == initial_size, "stable composer geometry")
                shots("launcher")
                field.press("Enter")
                confirm.wait_for(state="visible", timeout=60000)
                parked("the confirmation parks the reply")
                field.fill(note)
                field.press("Enter")
                confirm.wait_for(state="detached", timeout=60000)
                typed = finished_run(client, params)
                checks.ok(
                    typed["state"] == "succeeded", f"the turn ends on the note: {typed['state']}"
                )
                said = user_texts(client, home["agent_id"], home["session_id"])
                checks.ok(said == ["演示 ppt-master"], f"the note never became a message: {said}")
                heard = page.get_by_text(f"{ui['echo']}：{note}", exact=False)
                try:
                    heard.first.wait_for(timeout=15000)
                except PlaywrightTimeout:
                    pass
                checks.ok(heard.count() >= 1, "the model was given the note")
                shots("note")

                # Each card waits above the composer until the user has decided on it.
                field.fill("演示 ppt-master")
                field.press("Enter")
                confirm.wait_for(state="visible", timeout=60000)
                checks.ok(
                    confirm.locator("[data-ppt-master-submit]").inner_text() == "确认需求",
                    "the chat shows the confirmation card",
                )
                parked("the confirmation parks the reply")
                shots("confirm")
                confirm.locator("[data-ppt-master-submit]").click()

                page.get_by_role("button", name="继续制作").wait_for(timeout=60000)
                checks.ok(
                    page.locator(f"{CARD} [data-ppt-master-countdown]").count() == 1,
                    "then the paced stage preview",
                )
                parked("the stage preview parks the reply")
                shots("stage")
                page.get_by_role("button", name="继续制作").click()

                approve = page.get_by_role("button", name="批准整稿并导出")
                approve.wait_for(timeout=60000)
                page.wait_for_function(
                    "() => !document.querySelector('[data-ppt-master-approve]').disabled"
                )
                parked("the final review parks the reply")
                shots("review")
                approve.click()

                # The export is the model's own tool; the finished deck opens on a last card.
                deck = page.get_by_role("button", name="下载 PPTX 成稿")
                deck.wait_for(timeout=60000)
                parked("the delivered view parks the reply")
                shots("delivered")
                with page.expect_download(timeout=30000) as arrived:
                    deck.click()
                download = arrived.value
                saved = data / "deck.pptx"
                download.save_as(saved)
                checks.ok(
                    download.suggested_filename == "demo-deck.pptx", "the deck keeps its name"
                )
                checks.ok(
                    saved.read_bytes() == b"PK\x03\x04offline deck",
                    "and arrives whole, through the service",
                )
                page.get_by_role("button", name="结束查看").click()

                page.locator(CARD).wait_for(state="detached", timeout=60000)
                run = finished_run(client, params)
                checks.ok(run["state"] == "succeeded", f"the run ends: {run['state']}")
                checks.ok(
                    (run["result"] or {}).get("delivery")
                    == ["projects/demo-deck/exports/demo-deck.pptx"],
                    f"with the deck delivered: {(run['result'] or {}).get('delivery')}",
                )

                turn = page.locator(f'[data-assistant-turn="{run["id"]}"]')
                turn.locator("article").wait_for()
                traces = page.locator('[data-assistant-turn] details[class*="group/activity"]')
                checks.ok(
                    all(not el.evaluate("e => e.open") for el in traces.all()),
                    "completed traces fold away",
                )
                shots("completed")
                for trace in traces.all():
                    trace.locator(":scope > summary").click()
                turn.locator("[data-tool-group]").first.wait_for()
                # Each turn's tool calls are folded into a group: open each to read its rows.
                for group in page.locator("[data-tool-group]").all():
                    if group.get_attribute("data-state") == "closed":
                        group.locator('[aria-expanded="false"]').first.click()
                page.wait_for_timeout(500)
                transcript = page.locator("body").inner_text()
                for line in ui["rows"]:
                    checks.ok(line in transcript, f"the transcript keeps '{line}'")
                # The note stays on the row of the call it answered, as what that call was given.
                rows = page.get_by_text(ui["pending"], exact=True)
                checks.ok(
                    rows.count() == 1 and note in rows.first.locator("xpath=..").inner_text(),
                    f"and keeps the note on that confirmation's row: {rows.count()}",
                )
                rows.first.scroll_into_view_if_needed()
                shots("note-row")
                page.get_by_text(ui["rows"][-1], exact=False).first.scroll_into_view_if_needed()
                shots("transcript")
                said = user_texts(client, home["agent_id"], home["session_id"])
                checks.ok(
                    said == ["演示 ppt-master", "演示 ppt-master"],
                    f"the second turn's only message is its own: {said}",
                )
            except Exception:
                # What the page showed when the check gave up.
                page.screenshot(path=str(data / "page.png"), animations="disabled")
                print(page.locator("body").inner_text()[:3000])
                raise
            finally:
                browser.close()


def user_texts(client, agent_id, session_id):
    """Every message the user sent in a session, as the service kept it."""
    page = (
        client.get(f"/sessions/{session_id}/messages", params={"agent_id": agent_id, "limit": 200})
        .raise_for_status()
        .json()
    )
    said = []
    for message in page["messages"]:
        if message.get("role") != "user":
            continue
        for block in message.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text":
                said.append(block["text"])
    return said


def finished_run(client, params, timeout=30):
    """The session's latest run, once it has reached one of its end states."""
    deadline = time.monotonic() + timeout
    while True:
        run = client.get("/runs", params=params).raise_for_status().json()[0]
        if run["state"] in {"succeeded", "failed", "canceled"} or time.monotonic() > deadline:
            return run
        time.sleep(0.3)


def run(options):
    checks, errors = Checks(), []
    if options.chat:
        chat(checks, errors, options.output, options.lang)
    else:
        cards(options, checks, errors)
    for error in sorted(set(errors)):
        print(f"  PAGE   {error[:300]}")
    print(
        f"{checks.passed} checks passed, {len(checks.failures)} failed, {len(set(errors))} page errors"
    )
    return 1 if checks.failures or errors else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--skill-dir", type=Path, help="the ppt-master-dsh checkout")
    parser.add_argument("--python", type=Path, help="an interpreter with the skill's requirements")
    parser.add_argument("--output", type=Path, help="where to keep screenshots")
    parser.add_argument(
        "--chat",
        action="store_true",
        help="run the offline deck inside the real chat instead; needs no skill checkout",
    )
    parser.add_argument(
        "--lang",
        choices=sorted(CHAT_LANG),
        default="zh",
        help="language of the chat for --chat (default: zh)",
    )
    options = parser.parse_args()
    if not options.chat:
        configured = Settings().plugins.get("ppt-master")
        if not (options.skill_dir and options.python) and configured is None:
            parser.error("give --skill-dir and --python, or set HARNESS_PLUGINS")
        options.plugin = PluginSettings(
            skill_dir=options.skill_dir or configured.skill_dir,
            python=options.python or configured.python,
        )
    raise SystemExit(run(options))


if __name__ == "__main__":
    main()
