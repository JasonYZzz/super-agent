"""Exercise the copied UI against a fresh local harness. Start scripts/start_web_ui.sh first.

The dev server is expected on http://127.0.0.1:5173; --ui points at one on another port, which
leaves a dev server that is already running alone.
"""

import argparse
import hashlib
import json
import os
import re
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright

from super_agent.demo import provision, server, wait_state

UI = "http://127.0.0.1:5173"


def open_composer_tools(page):
    page.get_by_role("button", name="添加文件与工具").click()
    page.get_by_role("menuitem", name="会话工具", exact=True).click()


def open_advanced_settings(page):
    page.get_by_role("button", name="设置", exact=True).click()
    page.get_by_role("tab", name="高级设置").click()


def verify_composer_model(page, api, ids, directory):
    composer = page.locator("#tour-chat-input")
    picker = composer.locator("#tour-llm-select")
    field = composer.locator("textarea")
    field.fill("未发送的草稿")
    picker.click()
    page.get_by_role("menuitem", name="凭证管理").click()
    settings = page.get_by_role("dialog", name="设置")
    assert settings.get_by_role("tab", name="凭证管理").get_attribute("aria-selected") == "true"
    settings.get_by_role("button", name="添加凭证", exact=True).click()
    form = page.get_by_role("dialog", name="添加凭证")
    form.get_by_role("combobox").click()
    page.get_by_role("option", name="DemoCredential", exact=True).click()
    form.locator("input").first.fill("模型切换验收")
    with page.expect_response(
        lambda r: r.request.method == "POST" and urlsplit(r.url).path == "/credential/"
    ) as created:
        form.get_by_role("button", name="创建", exact=True).click()
    cid = created.value.json()["credential_id"]
    settings.get_by_text("模型切换验收", exact=True).last.wait_for()
    settings.get_by_role("button", name="编辑", exact=True).click()
    edit = page.get_by_role("dialog", name="编辑凭证")
    edit.locator("input").first.fill("备用验收")
    edit.get_by_role("button", name="保存", exact=True).click()
    settings.get_by_text("备用验收", exact=True).last.wait_for()
    page.screenshot(path=directory / "credential-settings.png", animations="disabled")
    settings.get_by_role("button", name="Close", exact=True).click()
    assert field.input_value() == "未发送的草稿"
    field.fill("")

    def choose(name):
        picker.click()
        page.get_by_role("menuitem", name=name, exact=True).focus()
        page.keyboard.press("ArrowRight")
        with page.expect_response(
            lambda r: r.request.method == "PATCH" and "/sessions/" in r.url
        ) as saved:
            page.get_by_role("menuitem", name="本地项目简报验收", exact=True).click()
        assert saved.value.ok

    choose("备用验收")
    current = (
        api.get("/sessions/", params={"agent_id": ids["agent_id"]})
        .raise_for_status()
        .json()["sessions"]
    )
    assert (
        next(
            s["session"]["config"]["chat_model_config"]
            for s in current
            if s["session"]["id"] == ids["session_id"]
        )["credential_id"]
        == cid
    )
    page.reload()
    picker.filter(has_text="备用验收").wait_for()
    page.screenshot(path=directory / "composer-model.png", animations="disabled")
    choose("Offline")
    page.get_by_role("button", name="设置", exact=True).click()
    settings.get_by_role("tab", name="凭证管理").click()
    settings.get_by_role("button", name=re.compile("^备用验收")).click()
    settings.get_by_role("button", name="删除", exact=True).click()
    page.get_by_role("dialog", name=re.compile("删除.*备用验收")).get_by_role(
        "button", name="删除", exact=True
    ).click()
    settings.get_by_text("备用验收", exact=True).first.wait_for(state="hidden")
    settings.get_by_role("button", name="Close", exact=True).click()


def verify_folder_project(page, api, directory):
    """Simulate only the OS chooser. Use the actual API to persist the project."""
    first, second = directory / "Source A", directory / "调研项目"
    first.mkdir()
    second.mkdir()
    choices = iter([str(first), None, str(second), str(first)])

    def select_folder(route):
        route.fulfill(json={"root": next(choices)})

    pattern = "**/projects/choose-folder"
    page.route(pattern, select_folder)
    try:
        page.get_by_role("button", name="创建项目", exact=True).click()
        dialog = page.get_by_role("dialog", name="创建项目")
        name = dialog.get_by_role("textbox", name="项目名称")
        submit = dialog.get_by_role("button", name="创建项目")
        change = dialog.get_by_role("button", name="更换文件夹")
        dialog.get_by_role("button", name="添加", exact=True).wait_for()
        assert submit.is_disabled()
        page.keyboard.press("Enter")
        change.wait_for()
        assert name.input_value() == first.name
        change.click()
        change.wait_for()
        assert name.input_value() == first.name
        change.click()
        dialog.get_by_text(second.name, exact=True).wait_for()
        assert name.input_value() == second.name
        name.fill("保留自定义名称")
        change.click()
        dialog.get_by_text(first.name, exact=True).wait_for()
        assert name.input_value() == "保留自定义名称"
        name.fill("")
        submit.click()
        next_dialog = page.get_by_role("dialog", name="新建项目会话")
        next_dialog.wait_for()
        next_dialog.get_by_role("button", name="取消").click()
        projects = api.get("/projects").raise_for_status().json()
        assert any(p["root"] == str(first.resolve()) and p["name"] == first.name for p in projects)
    finally:
        page.unroute(pattern, select_folder)


def main():
    root = Path(".runtime/web-acceptance").resolve()
    root.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(dir=root))
    with server(directory, web_ui=True, ui_origin=UI) as api:
        ids = provision(api, directory)
        api_url = str(api.base_url).rstrip("/")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.getenv("CHROME_BIN"))
            try:
                context = browser.new_context(
                    locale="zh-CN",
                    timezone_id="Asia/Shanghai",
                    viewport={"width": 1440, "height": 900},
                )
                page = context.new_page()
                page.set_default_timeout(30000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                failed_requests = []
                page.on(
                    "response",
                    lambda r: (
                        failed_requests.append((r.request.method, urlsplit(r.url).path, r.status))
                        if r.status >= 400
                        else None
                    ),
                )
                page.goto(UI)
                page.locator("form input[type=url]").fill(api_url)
                page.locator("form input[type=text]").fill("operator")
                page.get_by_role("button", name="开始使用").click()
                page.locator('.app-rail a[href="/chat"]').click()
                home = api.post("/assistant").raise_for_status().json()
                home_url = f"{UI}/chat/{home['agent_id']}/{home['session_id']}"
                page.wait_for_url(home_url)
                page.locator('[data-slot="button"]').first.wait_for()
                design = page.evaluate(
                    """async () => {
                        await document.fonts.ready;
                        const root = getComputedStyle(document.documentElement);
                        const button = getComputedStyle(document.querySelector('[data-slot="button"]'));
                        const code = document.createElement('code');
                        document.body.appendChild(code);
                        const codeFont = getComputedStyle(code).fontFamily;
                        code.remove();
                        return {
                            primary: root.getPropertyValue('--primary').trim(),
                            canvas: root.getPropertyValue('--bg').trim(),
                            ink: root.getPropertyValue('--foreground').trim(),
                            inter: document.fonts.check('16px Inter'),
                            jetbrains: document.fonts.check('13px "JetBrains Mono"'),
                            codeFont,
                            buttonRadius: button.borderRadius,
                        };
                    }"""
                )
                assert "JetBrains Mono" in design["codeFont"], design
                del design["codeFont"]
                assert design == {
                    "primary": "#f54e00",
                    "canvas": "#f7f7f4",
                    "ink": "#26251e",
                    "inter": True,
                    "jetbrains": True,
                    "buttonRadius": "12px",
                }, design
                page.goto(f"{UI}/chat/{ids['agent_id']}/{ids['session_id']}")
                open_composer_tools(page)
                page.get_by_role("button", name="工作区报告").click()
                page.get_by_text("当前会话还没有已发布的报告。").wait_for()
                page.keyboard.press("Escape")

                # Two tabs requesting a fresh draft must land in the same session.
                second_tab = page.context.new_page()
                second_tab.goto(page.url)
                second_tab.get_by_role("button", name="新会话").wait_for()
                sessions_url = {"agent_id": ids["agent_id"]}
                previous_count = len(api.get("/sessions/", params=sessions_url).json()["sessions"])
                with page.context.expect_event(
                    "response",
                    predicate=lambda r: (
                        r.request.method == "POST" and urlsplit(r.url).path == "/sessions/"
                    ),
                ) as created:
                    click_at = time.time() * 1000 + 300
                    for tab in (page, second_tab):
                        tab.get_by_role("button", name="新会话").evaluate(
                            "(button, at) => { setTimeout(() => button.click(), at - Date.now()); }",
                            click_at,
                        )
                new_sid = created.value.json()["session_id"]
                for tab in (page, second_tab):
                    tab.wait_for_url("**/" + new_sid)
                second_tab.close()
                session_count = len(api.get("/sessions/", params=sessions_url).json()["sessions"])
                assert session_count == previous_count + 1
                new_chat = page.get_by_role("button", name="新会话")
                with page.expect_response(lambda r: "/messages?" in r.url and "limit=1" in r.url):
                    new_chat.dblclick()
                page.wait_for_function("!document.querySelector('#tour-create-session').disabled")
                assert page.url.endswith(new_sid)
                assert (
                    len(
                        api.get("/sessions/", params={"agent_id": ids["agent_id"]}).json()[
                            "sessions"
                        ]
                    )
                    == session_count
                )
                page.get_by_role("button", name="默认", exact=True).click()
                options = page.get_by_role("menuitem").all_text_contents()
                assert options == ["默认", "接受编辑", "只读探索", "全部允许", "后台执行"], options
                page.get_by_role("menuitem", name="只读探索").click()
                page.locator("#tour-permission-mode").filter(has_text="只读探索").wait_for()
                page.reload()
                page.get_by_role("button", name="设置", exact=True).click()
                dialog = page.get_by_role("dialog", name="设置")
                dialog.get_by_role("tab", name="模型设置").wait_for()
                assert page.url.endswith(new_sid)
                page.screenshot(path=directory / "session-settings.png", animations="disabled")
                page.keyboard.press("Escape")
                assert not page.get_by_role("button", name="工作区工具").count()
                page.locator("#tour-permission-mode").filter(has_text="只读探索").wait_for()
                page.get_by_role("button", name="添加文件与工具").click()
                page.wait_for_timeout(200)
                page.screenshot(path=directory / "composer-menu.png")
                page.keyboard.press("Escape")
                open_composer_tools(page)
                page.get_by_role("button", name="工作区根目录", exact=True).click()
                directory_dialog = page.get_by_role("dialog")
                directory_dialog.get_by_text("工作目录", exact=True).wait_for()
                directory_dialog.get_by_role("button", name="确认", exact=True).click()
                directory_dialog.wait_for(state="hidden")
                page.get_by_role("button", name="工作区报告", exact=True).wait_for()
                session_views = (
                    api.get("/sessions/", params={"agent_id": ids["agent_id"]})
                    .raise_for_status()
                    .json()["sessions"]
                )
                view = next(v["session"] for v in session_views if v["session"]["id"] == new_sid)
                assert view["state"]["permission_context"]["mode"] == "explore"
                assert view["config"]["chat_model_config"]["model"] == "demo"
                created_at = datetime.fromisoformat(view["created_at"])
                if created_at.tzinfo is None:
                    created_at = created_at.replace(tzinfo=UTC)
                expected = created_at.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%H:%M")
                row = page.locator('[data-slot="sidebar-menu-item"]').filter(
                    has=page.get_by_text("未命名会话", exact=True)
                )
                assert expected in row.inner_text()
                row.hover()
                row.get_by_role("button", name="会话操作").click()
                page.get_by_role("menuitem", name="重命名").click()
                page.get_by_role("dialog").locator("input").fill("验收临时会话")
                page.get_by_role("dialog").get_by_role("button", name="确认").click()
                row = page.locator('[data-slot="sidebar-menu-item"]').filter(
                    has=page.get_by_text("验收临时会话", exact=True)
                )
                row.hover()
                row.get_by_role("button", name="会话操作").click()
                page.get_by_role("menuitem", name="删除").click()
                page.get_by_role("dialog").get_by_role("button", name="删除", exact=True).click()
                page.wait_for_url("**/" + ids["session_id"])
                field = page.get_by_placeholder("输入消息...")
                verify_composer_model(page, api, ids, directory)
                attachment = page.locator('input[type="file"][multiple]:enabled').first
                assert "text/plain" in (attachment.get_attribute("accept") or "")
                attachment.set_input_files(
                    {"name": "验收附件.txt", "mimeType": "text/plain", "buffer": b"release-notes"}
                )
                page.get_by_text("验收附件.txt", exact=True).first.wait_for()
                field.fill("请将 release-notes 的会议材料整理成简报。")
                field.press("Enter")
                allow = page.get_by_role("button", name="1. 是")
                allow.wait_for()
                # Pressing Enter on another control must never approve a tool.
                open_composer_tools(page)
                reports = page.get_by_role("button", name="工作区报告")
                reports.focus()
                page.keyboard.press("Enter")
                page.get_by_role("dialog").wait_for()
                wait_state(api, ids, "awaiting_permission")
                page.keyboard.press("Escape")
                page.screenshot(path=directory / "approval.png")
                allow.click()
                wait_state(api, ids, "idle")
                page.get_by_text("本地验收结果：", exact=False).first.wait_for()
                page.get_by_text("验收附件.txt", exact=True).first.wait_for()
                allow.wait_for(state="hidden")
                page.locator('details[class*="group/activity"] > summary').last.click()
                page.locator("[data-tool-group]").first.click()
                page.wait_for_timeout(200)
                page.screenshot(path=directory / "tools.png")
                page.reload()
                result = page.get_by_text("本地验收结果：", exact=False).first
                result.wait_for()
                history = (
                    api.get(f"/sessions/{ids['session_id']}/messages", params=ids)
                    .raise_for_status()
                    .json()["messages"]
                )
                receipt_text = next(
                    block["text"]
                    for message in history
                    for block in message["content"]
                    if block["type"] == "text" and block["text"].startswith("本地验收结果：")
                )
                receipt = json.loads(receipt_text.split("本地验收结果：", 1)[1])
                open_composer_tools(page)
                page.get_by_role("button", name="工作区报告").click()
                dialog = page.get_by_role("dialog")
                dialog.get_by_text(Path(receipt["path"]).name, exact=True).wait_for()
                with page.expect_download() as pending_file:
                    dialog.get_by_role("button", name="下载").click()
                file = pending_file.value
                assert file.suggested_filename == Path(receipt["path"]).name
                data = file.path().read_bytes()
                assert hashlib.sha256(data).hexdigest() == receipt["sha256"]
                assert len(data) == receipt["size"] and "release-notes" in data.decode()
                page.keyboard.press("Escape")
                assert not page.get_by_role("button", name="1. 是").is_visible()
                assert not errors, errors
                page.screenshot(path=directory / "result.png")
                with page.expect_response(
                    lambda r: r.request.method == "POST" and urlsplit(r.url).path == "/sessions/"
                ) as denied:
                    page.get_by_role("button", name="新会话").click()
                denied_ids = {**ids, "session_id": denied.value.json()["session_id"]}
                page.wait_for_url("**/" + denied_ids["session_id"])
                page.get_by_text("我们从哪儿开始？", exact=True).wait_for()
                field.fill("生成本次待审阅的项目简报")
                field.press("Enter")
                wait_state(api, denied_ids, "awaiting_permission")
                reject = page.get_by_role("button", name=re.compile(r"\d+\. 否"))
                reject.wait_for()
                reject.focus()
                page.keyboard.press("ArrowUp")
                page.keyboard.press("ArrowDown")
                assert reject.evaluate("(el) => el === document.activeElement")
                page.keyboard.press("Enter")
                wait_state(api, denied_ids, "idle")
                reject.wait_for(state="hidden")
                open_composer_tools(page)
                reports.click()
                page.get_by_text("当前会话还没有已发布的报告。").wait_for()
                page.keyboard.press("Escape")
                schedule_title = "验收跨时区日程"
                schedule_id = (
                    api.post(
                        "/schedule/",
                        json={
                            "name": schedule_title,
                            "cron_expression": "0 0 * * *",
                            "timezone": "UTC",
                            "started_at": "2020-01-01T00:00:00Z",
                            "enabled": True,
                            "agent_id": ids["agent_id"],
                            "chat_model_config": view["config"]["chat_model_config"],
                        },
                    )
                    .raise_for_status()
                    .json()["schedule_id"]
                )
                for route, label in [
                    ("schedule", "日程"),
                    ("channel", "频道"),
                    ("credential", "凭证管理"),
                    ("mcp", "MCP 中心"),
                    ("skill", "技能中心"),
                    ("knowledge", "知识库"),
                    ("voice-profile", "语音配置"),
                ]:
                    page.set_viewport_size({"width": 1440, "height": 900})
                    page.goto(UI + "/" + route)
                    page.get_by_text(label, exact=True).first.wait_for()
                    if route == "credential":
                        page.get_by_role("button", name="添加凭证", exact=True).click()
                        form = page.get_by_role("dialog", name="添加凭证")
                        form.get_by_role("combobox").click()
                        page.get_by_role("option", name="DemoCredential", exact=True).click()
                        form.locator("input").first.fill("验收凭据")
                        form.get_by_role("button", name="创建", exact=True).click()
                        page.get_by_text("验收凭据", exact=True).last.wait_for()
                    elif route == "knowledge":
                        page.get_by_role("button", name="创建知识库").last.click()
                        kb = page.get_by_role("dialog", name="创建知识库")
                        kb.locator("input").first.fill("未提交的知识库")
                        kb.get_by_role("button", name="选择 Embedding 模型").click()
                        page.get_by_role("menuitem", name="凭证管理").click()
                        preferences = page.get_by_role("dialog", name="设置", exact=True)
                        preferences.get_by_role("tab", name="凭证管理").wait_for()
                        preferences.get_by_role("button", name="Close", exact=True).click()
                        assert kb.locator("input").first.input_value() == "未提交的知识库"
                        kb.get_by_role("button", name="取消", exact=True).click()
                    elif route == "voice-profile":
                        page.get_by_role("button", name="新建配置").click()
                        page.get_by_role("dialog").wait_for()
                        page.keyboard.press("Escape")
                    elif route in {"mcp", "skill"}:
                        hub_name = "GitHub MCP Registry" if route == "mcp" else "ClawHub"
                        page.get_by_role("button", name=re.compile(hub_name)).wait_for()
                        empty_label = "还没有 MCP 服务" if route == "mcp" else "还没有技能"
                        page.get_by_text(empty_label, exact=True).wait_for()
                    elif route == "channel":
                        page.get_by_text("当前服务未注册频道提供方。").wait_for()
                    elif route == "schedule":
                        page.get_by_role("heading", name=re.compile(r"年.+月")).wait_for()
                        page.set_viewport_size({"width": 1440, "height": 1200})
                        page.get_by_title("08:00 - " + schedule_title).first.wait_for()
                        page.get_by_text(
                            "本实例仅管理日程。自动执行需要启用调度器的服务实例。"
                        ).wait_for()
                        page.get_by_role("button", name="创建日程").click()
                        form = page.get_by_role("dialog")
                        form.get_by_placeholder("例如：每日报告").fill("验收单次日程")
                        form.get_by_role("combobox").filter(has_text="每天").click()
                        page.get_by_role("option", name="一次", exact=True).click()
                        form.get_by_role("button", name="选择模型").click()
                        page.get_by_role("menuitem", name="本地项目简报验收").click()
                        with page.expect_response(
                            lambda r: (
                                r.request.method == "POST" and urlsplit(r.url).path == "/schedule/"
                            )
                        ):
                            form.get_by_role("button", name="创建", exact=True).click()
                        form.wait_for(state="hidden")
                        once = next(
                            s
                            for s in api.get("/schedule/").raise_for_status().json()["schedules"]
                            if s["data"]["name"] == "验收单次日程"
                        )
                        window = datetime.fromisoformat(
                            once["data"]["ended_at"]
                        ) - datetime.fromisoformat(once["data"]["started_at"])
                        assert 0 < window.total_seconds() < 60
                        page.get_by_role("tab", name="列表").click()
                        page.get_by_text(schedule_title, exact=True).click()
                        page.get_by_role("button", name="删除", exact=True).click()
                        page.wait_for_timeout(500)
                        delete_dialog = page.get_by_role("dialog").last
                        delete_dialog.wait_for()
                        delete_dialog.get_by_role("button", name="确认", exact=True).click()
                        page.get_by_text(schedule_title, exact=True).first.wait_for(state="hidden")
                        page.get_by_role("tab", name="日历").click()
                        assert not page.get_by_title("08:00 - " + schedule_title).count()
                        schedules = api.get("/schedule/").raise_for_status().json()["schedules"]
                        assert all(s["id"] != schedule_id for s in schedules)
                    page.wait_for_timeout(400)
                    page.screenshot(path=directory / f"{route}.png")
                    assert not page.locator('[data-sonner-toast][data-type="error"]').count(), route
                assert not errors, errors
                page.set_viewport_size({"width": 1440, "height": 900})
                page.goto(home_url)
                assert not page.get_by_role("button", name="新任务", exact=True).count()
                field = page.get_by_placeholder("输入消息...")
                attachment = page.locator('input[type="file"][multiple]:enabled').first
                attachment.set_input_files(
                    {
                        "name": "sample.txt",
                        "mimeType": "text/plain",
                        "buffer": "浏览器恢复后仍可核对的材料。".encode(),
                    }
                )
                page.get_by_text("sample.txt", exact=True).wait_for()
                field.fill("使用 evidence-analysis 分析附件")
                with page.expect_response(
                    lambda r: (
                        r.request.method == "POST" and urlsplit(r.url).path == "/assistant/messages"
                    )
                ) as posted:
                    field.press("Enter")
                run_id = posted.value.json()["id"]
                assert page.url == home_url
                page.goto("about:blank")
                for _ in range(160):
                    if api.get("/runs/" + run_id).raise_for_status().json()["state"] == "succeeded":
                        break
                    page.wait_for_timeout(250)
                page.goto(home_url)
                turn = page.locator(f'[data-assistant-turn="{run_id}"]')
                turn.get_by_text(
                    "已核对的材料：浏览器恢复后仍可核对的材料。", exact=True
                ).wait_for()
                assert page.get_by_text("使用 evidence-analysis 分析附件", exact=True).count() == 1
                page.goto(UI + "/tasks/" + run_id)
                page.wait_for_url(home_url + "#" + run_id)
                turn.wait_for()
                trace = turn.locator('details[class*="group/activity"]')
                assert not trace.evaluate("el => el.open")
                assert "预算" not in trace.locator(":scope > summary").inner_text()

                # Ordinary chat ends with the model's own text, which stays on screen exactly once.
                field.fill("你好")
                with page.expect_response(
                    lambda r: (
                        r.request.method == "POST" and urlsplit(r.url).path == "/assistant/messages"
                    )
                ) as greeted:
                    field.press("Enter")
                chat_id = greeted.value.json()["id"]
                chat = api.get("/runs/" + chat_id).raise_for_status().json()
                for _ in range(80):
                    chat = api.get("/runs/" + chat_id).raise_for_status().json()
                    if chat["state"] == "succeeded":
                        break
                    page.wait_for_timeout(250)
                assert chat["state"] == "succeeded" and chat["round"] == 1, chat
                assert chat["result"]["origin"] == "reply", chat
                answer = page.get_by_text("你好！我可以帮你分析材料或执行技能。", exact=True)
                answer.wait_for()
                # The run list is polled, so wait for the delivered state to reach the page as well.
                page.wait_for_timeout(1500)
                assert answer.count() == 1
                answer_turn = answer.locator("xpath=ancestor::section[@data-assistant-turn]")
                assert answer_turn.get_by_text("此前的对话", exact=True).count() == 0
                summary = answer_turn.locator('details[class*="group/activity"] > summary')
                summary.wait_for()
                assert any(label in summary.inner_text() for label in ("已思考", "任务用时"))
                page.screenshot(path=directory / "answer.png")
                # No client-side switch is needed to continue or revise a published file.
                assert not page.get_by_role("button", name="交给助理跟进").count()
                open_advanced_settings(page)
                assert not page.get_by_role("checkbox", name="持续执行与交付验收").count()
                page.keyboard.press("Escape")
                for goal in ("整理本周项目进展并发布简报", "在简报里加一段摘要"):
                    field.fill(goal)
                    with page.expect_response(
                        lambda r: (
                            r.request.method == "POST" and r.url.endswith("/assistant/messages")
                        )
                    ) as submitted:
                        field.press("Enter")
                    current_id = submitted.value.json()["id"]
                    page.get_by_role("button", name="1. 是").click()
                    for _ in range(120):
                        rec = api.get("/runs/" + current_id).raise_for_status().json()
                        if rec["state"] == "succeeded":
                            break
                        page.wait_for_timeout(200)
                    assert rec["state"] == "succeeded", rec
                    page.locator(f'[id="{current_id}-answer"]').wait_for(state="attached")
                page.reload()
                preview = page.get_by_role("button", name=re.compile("预览.*项目进展简报"))
                preview.last.click()
                versions = page.get_by_role("combobox", name="查看历史版本")
                versions.wait_for()
                assert versions.locator("option").count() == 2
                reader = page.locator(".document-reader")
                reader.get_by_text("本周进展已整理。").wait_for()
                page.screenshot(path=directory / "conversation-revision.png")
                versions.select_option(index=1)
                reader.get_by_text("本周进展已整理。").wait_for(state="hidden")
                reader.get_by_text("整理本周项目进展并发布简报").wait_for()
                page.keyboard.press("Escape")
                assert page.locator(f'[data-assistant-turn="{run_id}"]').count() == 1
                # Copy and edit the question without deleting its original answer or later turns.
                context.grant_permissions(["clipboard-read", "clipboard-write"])
                prompt = answer_turn.locator('[data-role="user"]').first
                prompt.hover()
                prompt.get_by_role("button", name="复制", exact=True).click()
                assert page.evaluate("navigator.clipboard.readText()") == "你好"
                assert not answer_turn.get_by_role("button", name="来源", exact=True).count()
                prompt.get_by_role("button", name="编辑消息").click()
                editor = page.locator("[data-message-editor] textarea")
                assert editor.input_value() == "你好"
                editor.fill("   ")
                assert page.locator("[data-message-editor] button").last.is_disabled()
                editor.press("Escape")
                assert prompt.get_by_text("你好", exact=True).is_visible()
                revised = page.locator(f'[data-assistant-turn="{current_id}"]')
                sources = revised.get_by_role("button", name="来源", exact=True)
                sources.click()
                panel = page.locator("[data-source-drawer]")
                panel.get_by_text("项目进展简报", exact=True).wait_for()
                page.keyboard.press("Escape")
                panel.wait_for(state="hidden")
                prompt.hover()
                prompt.get_by_role("button", name="编辑消息").click()
                editor.fill("你好！")
                page.screenshot(path=directory / "message-edit.png")
                with page.expect_response(lambda r: r.url.endswith("/assistant/edits")) as edit:
                    editor.press("Control+Enter")
                fork = edit.value.json()
                assert fork["session_id"] != home["session_id"]
                page.wait_for_url("**/chat/*/" + fork["session_id"])
                page.locator("[data-assistant-turn]").get_by_text("你好！", exact=True).wait_for()
                assert not page.get_by_text("在简报里加一段摘要", exact=True).count()
                page.get_by_role("link", name="查看原对话").click()
                revised.wait_for()
                verify_folder_project(page, api, directory)
                # A second isolated server exercises the normal non-RAG configuration.
                plain = directory / "without-rag"
                plain.mkdir()
                with server(plain, web_ui=True, local_rag=False, ui_origin=UI) as without_rag:
                    mobile = browser.new_page(
                        locale="zh-CN", viewport={"width": 390, "height": 844}, is_mobile=True
                    )
                    mobile.on("pageerror", lambda e: errors.append(str(e)))
                    mobile.on(
                        "response",
                        lambda r: (
                            failed_requests.append(
                                (r.request.method, urlsplit(r.url).path, r.status)
                            )
                            if r.status >= 400
                            else None
                        ),
                    )
                    mobile.goto(UI)
                    mobile.locator("form input[type=url]").fill(str(without_rag.base_url))
                    mobile.locator("form input[type=text]").fill("operator")
                    mobile.get_by_role("button", name="开始使用").click()
                    mobile.locator('.app-rail a[href="/chat"]').click()
                    mobile.wait_for_url("**/chat**")
                    mobile.goto(UI + "/knowledge")
                    mobile.get_by_text("当前服务未启用知识库。").wait_for()
                    assert not mobile.get_by_role("button", name="创建知识库").count()
                    mobile.goto(UI + "/chat")
                    mobile.get_by_placeholder("输入消息...").wait_for()
                    mobile.keyboard.press("Escape")
                    mobile.wait_for_timeout(600)
                    mobile.screenshot(path=directory / "mobile.png")
                    assert mobile.evaluate(
                        "document.documentElement.scrollWidth <= window.innerWidth"
                    )
                    mobile.locator("#tour-chat-input #tour-llm-select").click()
                    mobile.get_by_role("menuitem", name="凭证管理").click()
                    assert "/chat/" in mobile.url
                    mobile.get_by_role("dialog", name="设置").get_by_role(
                        "tab", name="凭证管理"
                    ).wait_for()
                    mobile.get_by_role("button", name="添加凭证").click()
                    mobile_dialog = mobile.get_by_role("dialog", name="添加凭证")
                    mobile_dialog.wait_for()
                    bounds = mobile_dialog.bounding_box()
                    assert bounds is not None
                    assert bounds["x"] >= 0
                    assert bounds["x"] + bounds["width"] <= 390
                    assert bounds["y"] >= 0
                    assert bounds["y"] + bounds["height"] <= 844
                    mobile.wait_for_timeout(400)
                    mobile.screenshot(path=directory / "mobile-dialog.png")
                    mobile.close()
                assert not errors, errors
                assert not failed_requests, failed_requests
            finally:
                browser.close()
    result = {
        "view": "web_ui/frontend",
        **ids,
        "verified": [
            "connect",
            "project_folder_default_name_and_override",
            "cursor_design_tokens_fonts_and_timeline",
            "durable_task_disconnect_reconnect",
            "completed_activity_collapsed",
            "plain_answer_stays_on_screen_once",
            "prompt_copy_edit_and_per_answer_sources",
            "completed_answer_keeps_single_activity_disclosure",
            "assistant_conversational_revision_and_approval",
            "new_session",
            "model_inheritance",
            "composer_switch_persistence_and_credential_crud",
            "session_timezone",
            "permission_menu",
            "mode_persistence",
            "rename_delete_session",
            "empty_workspace",
            "model_card_and_text_attachment",
            "submit",
            "approve",
            "reload_history",
            "browser_download",
            "seven_management_pages",
            "create_demo_credential",
            "knowledge_and_voice_dialogs",
            "approval_keyboard_scope",
            "keyboard_deny_no_report",
            "calendar_timezone",
            "schedule_delete_sync",
            "create_one_time_schedule",
            "channel_without_providers",
            "mobile_disabled_knowledge",
        ],
        "receipt": receipt,
    }
    (directory / "acceptance.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print(directory / "acceptance.json")


def verify_team():
    """Create reusable roles, assemble a native team and reopen it from history."""
    with (
        tempfile.TemporaryDirectory() as temp_dir,
        server(Path(temp_dir), web_ui=True, local_rag=False, scheduler=True, multi_bot=True, ui_origin=UI) as api,
        sync_playwright() as playwright,
    ):
        home = api.post("/assistant").raise_for_status().json()
        api.post(
            "/credential/", json={"data": {"type": "harness_demo", "name": "Offline"}}
        ).raise_for_status()
        browser = playwright.chromium.launch(executable_path=os.getenv("CHROME_BIN"))
        try:
            page = browser.new_page(locale="zh-CN", viewport={"width": 1440, "height": 900})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.set_default_timeout(10000)
            site = UI
            page.goto(site)
            page.locator("form input[type=url]").fill(str(api.base_url).rstrip("/"))
            page.locator("form input[type=text]").fill("operator")
            page.get_by_role("button", name="开始使用").click()
            rail = page.locator(".app-rail")
            rail.get_by_role("button", name="搜索对话").wait_for()
            for label in ["知识库", "技能中心", "MCP 中心", "语音配置"]:
                assert rail.get_by_role("link", name=label, exact=True).is_visible()
            page.get_by_role("button", name="新建助理").click()
            dialog = page.get_by_role("dialog")
            picker = dialog.get_by_role("group", name="动物头像")
            picker.get_by_role("radio", name="鲸鱼").wait_for(state="attached")
            assert picker.get_by_role("radio").count() == 25
            for label in ["鲸鱼", "老虎", "猫", "豚鼠", "大熊猫"]:
                option = picker.get_by_role("radio", name=label, exact=True)
                tile = picker.get_by_title(label, exact=True)
                tile.click()
                assert option.is_checked()
                assert tile.locator("img").evaluate(
                    "async img => { await img.decode(); return img.naturalWidth > 0 }"
                )
            dialog.get_by_label("角色模板").select_option("research")
            dialog.locator('input[type="text"]').first.fill("资料研究员")
            dialog.get_by_role("checkbox", name="允许被邀请").check()
            dialog.get_by_role("button", name="创建", exact=True).click()
            role_link = page.get_by_role("link", name=re.compile("资料研究员"))
            role_link.locator('img[src$="/panda.webp"]').wait_for()
            page.reload()
            role_link.locator('img[src$="/panda.webp"]').wait_for()
            page.get_by_role("button", name="组建团队").click()
            dialog.get_by_label("团队名称").fill("内容策划组")
            dialog.get_by_label("协作目标").fill("核实依据并撰写简报")
            dialog.get_by_label("负责人").select_option(home["agent_id"])
            dialog.get_by_role("checkbox", name="资料研究员", exact=True).check()
            dialog.get_by_role("button", name="选择模型").click()
            page.get_by_role("menuitem", name="本地项目简报验收").click()
            override = dialog.get_by_role("checkbox", name="为 资料研究员 单独选择模型")
            override.check()
            dialog.get_by_role("checkbox", name="资料研究员", exact=True).uncheck()
            dialog.get_by_role("checkbox", name="资料研究员", exact=True).check()
            assert not override.is_checked()
            override.check()
            with page.expect_response(
                lambda r: r.request.method == "POST" and r.url.endswith("/workbench/teams")
            ) as response:
                dialog.get_by_role("button", name="创建并打开团队").click()
            assert response.value.ok, response.value.text()
            team = response.value.json()
            session_url = site + "/chat/" + home["agent_id"] + "/" + team["session_id"]
            page.wait_for_url(session_url)
            page.get_by_role("button", name="内容策划组", exact=True).last.click()
            member_id = team["data"]["members"][0]["agent_id"]
            payload = response.value.request.post_data_json
            assert payload["member_models"] == {member_id:payload["model"]}
            page.get_by_role("button", name="资料研究员", exact=True).last.click()
            page.wait_for_url(session_url + "/" + member_id)
            page.goto(site + "/assistants")
            page.reload()
            page.get_by_role("link", name=re.compile("内容策划组")).click()
            page.wait_for_url(session_url)
            # Exercise the normal entry on a user-defined role, including refresh and result lookup.
            role = (
                api.post(
                    "/sessions/",
                    json={
                        "agent_id": member_id,
                        "chat_model_config": team["data"].get("chat_model_config")
                        or api.get("/sessions/", params={"agent_id": home["agent_id"]}).json()[
                            "sessions"
                        ][0]["session"]["config"]["chat_model_config"],
                    },
                )
                .raise_for_status()
                .json()
            )
            page.goto(site + "/chat/" + member_id + "/" + role["session_id"])
            assert not page.get_by_role("button", name="交给助理跟进").count()
            field = page.locator("#tour-chat-input textarea")
            field.fill("请整理里程碑：客户端联调改到周五。")
            with page.expect_response(
                lambda r: r.request.method == "POST" and r.url.endswith("/assistant/messages")
            ) as submitted:
                field.press("Enter")
            run = submitted.value.json()
            assert submitted.value.ok and run["agent_id"] == member_id, run
            for _ in range(100):
                row = api.get("/runs/" + run["id"]).raise_for_status().json()
                if row["state"] == "succeeded":
                    break
                time.sleep(0.1)
            assert row["state"] == "succeeded", row
            page.goto(site + "/deliveries")
            page.reload()
            page.get_by_text(row["result"]["conclusion"], exact=True).first.wait_for()
            page.get_by_role("button", name="设为日程…").click()
            assert dialog.locator("textarea").input_value() == run["goal"]
            dialog.get_by_text("资料研究员", exact=True).wait_for()
            assert dialog.get_by_role("button", name="创建", exact=True).is_disabled()
            dialog.get_by_role("combobox").filter(has_text="每天").click()
            page.get_by_role("option", name="每周", exact=True).click()
            dialog.locator("input[type=time]").fill("03:17")
            dialog.get_by_role("button", name="选择模型").click()
            page.get_by_role("menuitem", name="本地项目简报验收").click()
            with page.expect_response(
                lambda r: r.request.method == "POST" and urlsplit(r.url).path == "/schedule/"
            ) as created:
                dialog.get_by_role("button", name="创建", exact=True).click()
            assert created.value.ok, created.value.text()
            dialog.wait_for(state="hidden")
            schedules = api.get("/schedule/").raise_for_status().json()["schedules"]
            saved = next(s for s in schedules if s["data"]["description"] == run["goal"])
            assert saved["agent_id"] == member_id and saved["data"]["permission_mode"] == "default"
            assert saved["data"]["cron_expression"].startswith("17 3 * * ")
            page.goto(site + "/chat/" + member_id + "/" + role["session_id"])
            page.locator(f'[data-assistant-turn="{run["id"]}"]').wait_for()
            assert not page.get_by_role("button", name="会话设置", exact=True).count()
            assert not page.get_by_role("button", name="修订这份交付").count()
            rail.get_by_role("button", name="设置", exact=True).click()
            dialog.get_by_role("tab", name="模型设置").wait_for()
            page.keyboard.press("Escape")
            field.fill("加上日期变更的说明")
            with page.expect_response(
                lambda r: r.request.method == "POST" and r.url.endswith("/assistant/messages")
            ) as edited:
                field.press("Enter")
            followup = edited.value.json()
            assert edited.value.ok and followup["session_id"] == run["session_id"], followup
            assert followup["goal"] == "加上日期变更的说明" and followup["id"] != run["id"]
            page.locator(f'[id="{followup["id"]}-answer"]').wait_for()
            assert page.locator(f'[id="{run["id"]}-answer"]').is_visible()
            page.goto(session_url)
            page.keyboard.press("Control+k")
            dialog.get_by_role("searchbox").fill("内容策划组")
            dialog.get_by_role("link", name=re.compile("内容策划组")).first.wait_for()
            dialog.get_by_role("searchbox").press("Enter")
            dialog.wait_for(state="hidden")
            page.goto(site + "/chat/" + home["agent_id"] + "/" + home["session_id"])
            page.locator("#tour-chat-input").wait_for()
            sidebar = page.locator('[data-slot="sidebar-wrapper"] [data-slot="sidebar"]').last
            bounds = sidebar.bounding_box()
            assert abs(bounds["y"] + bounds["height"] - 900) < 2, bounds
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(site + "/assistants")
            page.wait_for_url("**/assistants")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            rail.get_by_role("button", name="搜索对话").click()
            dialog.get_by_role("searchbox").fill("无此会话")
            dialog.get_by_text("没有找到对话。").wait_for()
            assert not errors, errors
            print(
                "Passed role creation, team navigation, role delivery, composer follow-up, weekly schedule, search and mobile layout."
            )
        finally:
            browser.close()


def verify_delegation(output, record=False):
    """Gate one member, reconnect on a narrow screen, approve and verify the original run."""
    output.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory() as temp_dir,
        server(Path(temp_dir), web_ui=True, local_rag=False, multi_bot=True, ui_origin=UI) as api,
        sync_playwright() as playwright,
    ):
        home = api.post("/assistant").raise_for_status().json()
        credential = (
            api.post("/credential/", json={"data": {"type": "harness_demo", "name": "Offline"}})
            .raise_for_status()
            .json()
        )
        api.patch(
            "/sessions/" + home["session_id"],
            params={"agent_id": home["agent_id"]},
            json={
                "chat_model_config": {
                    "credential_id": credential["credential_id"],
                    "model": "demo",
                    "type": "harness_demo_model",
                    "parameters": {},
                }
            },
        ).raise_for_status()
        ids = [
            api.post(
                "/agent/",
                json={
                    "name": name,
                    "chat_config": {
                        "invite_config": {"invitable": True, "invite_description": name}
                    },
                },
            )
            .raise_for_status()
            .json()["agent_id"]
            for name in ("战斗", "遭遇", "环境")
        ]
        browser = playwright.chromium.launch(executable_path=os.getenv("CHROME_BIN"))
        context = browser.new_context(
            locale="zh-CN",viewport={"width":1440,"height":900},
            record_video_dir=output if record else None,
            record_video_size={"width":1440,"height":900} if record else None,
        )
        page = context.new_page()
        page.set_default_timeout(25000)
        try:
            page.goto(UI)
            page.locator("form input[type=url]").fill(str(api.base_url).rstrip("/"))
            page.locator("form input[type=text]").fill("operator")
            page.get_by_role("button", name="开始使用").click()
            page.locator(".app-rail").get_by_role("button", name="搜索对话").wait_for()
            page.goto(UI + "/chat/" + home["agent_id"] + "/" + home["session_id"])
            field = page.locator("#tour-chat-input textarea")
            field.fill("镜湖离线演练 " + " ".join(ids))
            with page.expect_response(
                lambda r: r.request.method == "POST" and r.url.endswith("/assistant/messages")
            ) as submitted:
                field.press("Enter")
            rid = submitted.value.json()["id"]

            def read():
                return api.get("/runs/" + rid).raise_for_status().json()

            for _ in range(160):
                state = read()
                if state.get("collaboration", {}).get("accepted") == 2:
                    break
                time.sleep(0.15)
            assert state["state"] == "waiting_user" and not state["result"], state
            page.get_by_role("button", name="批准此步骤").first.wait_for()
            page.screenshot(path=output / "waiting.png")
            tasks = page.context.new_page()
            tasks.goto(UI + "/tasks")
            selector = f'[data-delegation-run="{rid}"][data-version="{state["version"]}"]'
            for tab in (page, tasks):
                panel = tab.locator(selector).first
                panel.wait_for()
                assert "2/3" in panel.locator("summary").first.inner_text()
                for step in state["collaboration"]["steps"]:
                    if step.get("session_id"):
                        link = panel.get_by_role("link", name=step["name"]).first
                        assert link.get_attribute("href").endswith(
                            f'/{step["agent_id"]}/{step["session_id"]}#{step["run_id"]}'
                        )
            tasks.screenshot(path=output / "task-center.png")
            # Hold the task-center request until the mobile chat has committed.
            held = []
            tasks.route("**/delegations/*/actions", lambda route: held.append(route))
            tasks.get_by_label("请填写原因或补查要求").first.fill("任务页批准")
            tasks.get_by_role("button", name="批准此步骤").first.click()
            for _ in range(100):
                if held:
                    break
                tasks.wait_for_timeout(50)
            assert len(held) == 1
            page.context.set_offline(True)
            page.set_viewport_size({"width": 390, "height": 844})
            page.context.set_offline(False)
            page.reload()
            page.get_by_placeholder("输入消息...").wait_for()
            page.keyboard.press("Escape")
            page.get_by_role("button", name="批准此步骤").first.wait_for()
            page.get_by_label("请填写原因或补查要求").first.fill("批准离线样例")
            page.get_by_role("button", name="批准此步骤").first.scroll_into_view_if_needed()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.screenshot(path=output / "narrow.png")
            with page.expect_response(lambda r:r.url.endswith("/actions") and r.request.method == "POST") as approved:
                page.get_by_role("button", name="批准此步骤").first.click()
            assert approved.value.status == 200
            with tasks.expect_response(lambda r:r.url.endswith("/actions") and r.request.method == "POST") as stale:
                held[0].continue_()
            assert stale.value.status == 409
            tasks.close()
            if record:
                tasks.video.path().replace(output / "tasks.webm")
            page.get_by_text("三份镜湖样例均已核对，尚未实测。", exact=True).first.wait_for()
            for _ in range(120):
                final = read()
                if final["state"] == "succeeded":
                    break
                time.sleep(0.1)
            assert final["state"] == "succeeded" and final["collaboration"]["accepted"] == 3, final
            page.get_by_text("取消执行", exact=True).first.wait_for(state="hidden")
            page.screenshot(path=output / "reviewed.png")
            evidence = {
                "states": [
                    { "state":snapshot["state"], "version":snapshot["version"],
                      "accepted":snapshot["collaboration"]["accepted"],
                      "required":snapshot["collaboration"]["required"],
                      "quality":(snapshot.get("result") or {}).get("quality") }
                    for snapshot in (state,final)
                ],
                "approval_status":[approved.value.status,stale.value.status],
            }
            (output/"verification.json").write_text(json.dumps(evidence,indent=2))
            audit = api.get("/runs/" + rid + "/collaboration/audit").raise_for_status().json()
            assert len(audit["reviews"]) == 1
            assert len([r for r in audit["revisions"] if r["action"] == "approve"]) == 1
            print("Passed one review, two approvals (200/409), task center, reconnect and narrow layout")
        except Exception:
            page.screenshot(path=output / "failure.png")
            raise
        finally:
            context.close()
            if record:
                page.video.path().replace(output / "chat.webm")
            browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--team", action="store_true")
    parser.add_argument("--multi-bot", action="store_true")
    parser.add_argument("--record",action="store_true")
    parser.add_argument("--output", type=Path, default=Path(".runtime/multi-bot/ui"))
    parser.add_argument("--ui", default=UI, help="where the dev server answers")
    options = parser.parse_args()
    UI = options.ui.rstrip("/")
    if options.multi_bot:
        verify_delegation(options.output, options.record)
    elif options.team:
        verify_team()
    else:
        main()
