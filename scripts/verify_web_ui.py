"""Exercise the copied UI against a fresh local harness. Start scripts/start_web_ui.sh first."""

import argparse
import hashlib
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

from super_agent.demo import provision, server, wait_state


def open_composer_tools(page):
    page.get_by_role("button", name="添加文件与工具").click()
    page.get_by_role("menuitem", name="会话工具", exact=True).click()


def main():
    root = Path(".runtime/web-acceptance").resolve()
    root.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(dir=root))
    with server(directory, web_ui=True) as api:
        ids = provision(api, directory)
        api_url = str(api.base_url).rstrip("/")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.getenv("CHROME_BIN"))
            try:
                page = browser.new_page(
                    locale="zh-CN",
                    timezone_id="Asia/Shanghai",
                    viewport={"width": 1440, "height": 900},
                )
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
                page.goto("http://127.0.0.1:5173")
                page.locator("form input[type=url]").fill(api_url)
                page.locator("form input[type=text]").fill("operator")
                page.get_by_role("button", name="开始使用").click()
                home = api.post("/assistant").raise_for_status().json()
                home_url = f"http://127.0.0.1:5173/chat/{home['agent_id']}/{home['session_id']}"
                page.wait_for_url(home_url)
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
                    "buttonRadius": "8px",
                }, design
                page.goto(f"http://127.0.0.1:5173/chat/{ids['agent_id']}/{ids['session_id']}")
                open_composer_tools(page)
                page.get_by_role("button", name="工作区报告").click()
                page.get_by_text("当前会话还没有已发布的报告。").wait_for()
                page.keyboard.press("Escape")

                # Exercise the mode picker on a new session, then reload the persisted state.
                with page.expect_response(
                    lambda r: r.request.method == "POST" and urlsplit(r.url).path == "/sessions/"
                ) as created:
                    page.get_by_role("button", name="新会话").click()
                new_sid = created.value.json()["session_id"]
                page.wait_for_url("**/" + new_sid)
                page.get_by_role("button", name="默认", exact=True).click()
                options = page.get_by_role("menuitem").all_text_contents()
                assert options == ["默认", "接受编辑", "只读探索", "全部允许", "后台执行"], options
                page.get_by_role("menuitem", name="只读探索").click()
                page.locator("#tour-permission-mode").filter(has_text="只读探索").wait_for()
                page.reload()
                page.get_by_role("button", name="显示高级设置").click()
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
                page.get_by_role("button", name="本地工单验收", exact=True).wait_for()
                attachment = page.locator('input[type="file"][multiple]').first
                assert "text/plain" in (attachment.get_attribute("accept") or "")
                attachment.set_input_files(
                    {"name": "验收附件.txt", "mimeType": "text/plain", "buffer": b"DEMO-1"}
                )
                page.get_by_text("验收附件.txt", exact=True).first.wait_for()
                field.fill("核对本地工单 DEMO-1 并生成报告。")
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
                page.get_by_text("[File: 验收附件.txt]", exact=False).first.wait_for()
                allow.wait_for(state="hidden")
                page.locator("[data-tool-group]").first.click()
                page.wait_for_timeout(200)
                page.screenshot(path=directory / "tools.png")
                page.reload()
                result = page.get_by_text("本地验收结果：", exact=False).first
                result.wait_for()
                history = api.get(
                    f"/sessions/{ids['session_id']}/messages", params=ids
                ).raise_for_status().json()["messages"]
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
                assert len(data) == receipt["size"] and "DEMO-1" in data.decode()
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
                field.fill("生成待拒绝的工单报告")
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
                    ("credential", "凭证"),
                    ("mcp", "MCP 中心"),
                    ("skill", "技能中心"),
                    ("knowledge", "知识库"),
                    ("voice-profile", "语音配置"),
                ]:
                    page.set_viewport_size({"width": 1440, "height": 900})
                    page.goto("http://127.0.0.1:5173/" + route)
                    page.get_by_text(label, exact=True).first.wait_for()
                    if route == "credential":
                        page.get_by_text("DemoCredential", exact=True).last.click()
                        form = page.get_by_role("dialog")
                        form.locator("input").first.fill("验收凭据")
                        form.get_by_role("button", name="创建", exact=True).click()
                        page.get_by_text("验收凭据", exact=True).last.wait_for()
                    elif route == "knowledge":
                        page.get_by_role("button", name="创建知识库").last.click()
                        page.get_by_role("dialog").wait_for()
                        page.keyboard.press("Escape")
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
                        page.get_by_role("menuitem", name="本地工单验收").click()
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
                attachment = page.locator('input[type="file"][multiple]').first
                attachment.set_input_files(
                    {
                        "name": "sample.txt",
                        "mimeType": "text/plain",
                        "buffer": "浏览器恢复后仍可核对的材料。".encode(),
                    }
                )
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
                page.goto("http://127.0.0.1:5173/tasks/" + run_id)
                page.wait_for_url(home_url + "#" + run_id)
                turn.wait_for()
                # Spending is visible in the activity record rather than only once the budget runs out.
                assert "预算" in turn.locator("summary").filter(has_text="执行记录").inner_text()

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
                answer_turn.locator("summary").filter(has_text="执行记录").wait_for()
                done_stage = answer_turn.locator('[data-timeline-stage="done"]').first
                done_stage.wait_for()
                assert done_stage.evaluate("el => getComputedStyle(el).color") == "rgb(31, 138, 101)"
                page.screenshot(path=directory / "answer.png")
                # The same built-in agent can use the native queue and its approval flow.
                page.get_by_role("button", name="显示高级设置").click()
                page.get_by_role("button", name="聊天面板").click()
                toggle = page.get_by_role("menuitemcheckbox", name="持续执行与交付验收")
                assert toggle.get_attribute("aria-checked") == "true"
                toggle.click()
                page.reload()
                page.get_by_role("button", name="显示高级设置").click()
                page.get_by_role("button", name="聊天面板").click()
                assert toggle.get_attribute("aria-checked") == "false"
                page.keyboard.press("Escape")
                field.fill("核对工单 DEMO-1 并发布报告")
                with page.expect_response(
                    lambda r: r.request.method == "POST" and urlsplit(r.url).path == "/chat/"
                ) as native:
                    field.press("Enter")
                assert native.value.json()["queue_item_id"]
                page.get_by_role("button", name="1. 是").click()
                wait_state(api, home, "idle")
                page.get_by_text("本地验收结果：", exact=False).first.wait_for()
                assert page.locator(f'[data-assistant-turn="{run_id}"]').count() == 1
                # A second isolated server exercises the normal non-RAG configuration.
                plain = directory / "without-rag"
                plain.mkdir()
                with server(plain, web_ui=True, local_rag=False) as without_rag:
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
                    mobile.goto("http://127.0.0.1:5173")
                    mobile.locator("form input[type=url]").fill(str(without_rag.base_url))
                    mobile.locator("form input[type=text]").fill("operator")
                    mobile.get_by_role("button", name="开始使用").click()
                    mobile.wait_for_url("**/chat**")
                    mobile.goto("http://127.0.0.1:5173/knowledge")
                    mobile.get_by_text("当前服务未启用知识库。").wait_for()
                    assert not mobile.get_by_role("button", name="创建知识库").count()
                    mobile.goto("http://127.0.0.1:5173/chat")
                    mobile.get_by_placeholder("输入消息...").wait_for()
                    mobile.keyboard.press("Escape")
                    mobile.wait_for_timeout(600)
                    mobile.screenshot(path=directory / "mobile.png")
                    assert mobile.evaluate(
                        "document.documentElement.scrollWidth <= window.innerWidth"
                    )
                    mobile.goto("http://127.0.0.1:5173/credential")
                    mobile.get_by_role("button", name="添加凭证").click()
                    mobile_dialog = mobile.get_by_role("dialog")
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
            "cursor_design_tokens_fonts_and_timeline",
            "durable_task_disconnect_reconnect",
            "budget_usage_in_activity_record",
            "plain_answer_stays_on_screen_once",
            "completed_answer_keeps_single_activity_disclosure",
            "same_assistant_native_queue_and_approval",
            "new_session",
            "model_inheritance",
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
    """Exercise team admission, persisted artwork and mobile publication against the live UI."""
    sample = Path(__file__).resolve().parents[1] / "examples/ticket-review.csv"
    with (
        tempfile.TemporaryDirectory() as temp_dir,
        server(Path(temp_dir), web_ui=True, local_rag=False, team_runs=True) as api,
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
                    "model": "demo",
                    "credential_id": credential["credential_id"],
                    "type": "harness_demo_model",
                    "parameters": {},
                }
            },
        ).raise_for_status()
        browser = playwright.chromium.launch(executable_path=os.getenv("CHROME_BIN"))
        try:
            page = browser.new_page(locale="zh-CN", viewport={"width": 1440, "height": 900})
            page.set_default_timeout(12000)
            page.route("**/*ipaslogo.com/**", lambda route: route.abort())
            page.goto("http://127.0.0.1:5173")
            page.locator("form input[type=url]").fill(str(api.base_url).rstrip("/"))
            page.locator("form input[type=text]").fill("operator")
            page.get_by_role("button", name="开始使用").click()
            page.wait_for_url("**/" + home["session_id"])
            page.locator("#tour-create-agent").click()
            dialog = page.get_by_role("dialog")
            assert dialog.get_by_role("radio").count() == 20
            dialog.locator("input[type=text]").first.fill("头像验收")
            radio = dialog.get_by_role("radio", name="柴犬", exact=True)
            radio.focus()
            page.keyboard.press("ArrowRight")
            assert dialog.get_by_role("radio", name="猫头鹰", exact=True).is_checked()
            with page.expect_response(
                lambda r: r.request.method == "POST" and "/bot-avatars/" in r.url
            ) as saved:
                dialog.get_by_role("button", name="创建", exact=True).click()
            agent_id = urlsplit(saved.value.url).path.split("/")[-1]
            assert saved.value.ok
            page.goto(f"http://127.0.0.1:5173/chat/{agent_id}")
            page.get_by_role("button", name="头像验收", exact=True).locator(
                "img[src$='owl-4.webp']"
            ).wait_for()
            page.get_by_role("button", name="头像验收", exact=True).locator("..").get_by_role(
                "button"
            ).last.click()
            page.get_by_role("menuitem", name="设置", exact=True).click()
            assert dialog.get_by_role("radio", name="猫头鹰", exact=True).is_checked()
            owl = dialog.get_by_role("radio", name="猫头鹰", exact=True)
            owl.focus()
            page.keyboard.press("ArrowRight")
            assert dialog.get_by_role("radio", name="松鼠", exact=True).is_checked()
            dialog.get_by_role("button", name="保存", exact=True).click()
            dialog.wait_for(state="hidden")
            page.reload()
            page.get_by_role("button", name="头像验收", exact=True).locator(
                "img[src$='squirrel.webp']"
            ).wait_for()
            page.goto(f"http://127.0.0.1:5173/chat/{home['agent_id']}/{home['session_id']}")
            advanced = page.get_by_role("button", name="显示高级设置")
            if advanced.is_visible():
                advanced.click()
            page.get_by_role("button", name="聊天面板").click()
            page.get_by_role("menuitemcheckbox", name="工单核查团队（CSV）").click()
            page.keyboard.press("Escape")
            page.locator('input[type="file"][multiple]').first.set_input_files(sample)
            page.get_by_text(sample.name, exact=True).first.wait_for()
            field = page.get_by_placeholder("输入消息...")
            field.fill("逐条核查工单")
            field.press("Enter")
            page.get_by_role("button", name="查看报告草稿").wait_for()
            page.get_by_role("button", name="聊天面板").click()
            panel_toggle = page.get_by_role("menuitemcheckbox", name="团队", exact=True)
            if panel_toggle.get_attribute("aria-checked") != "true":
                panel_toggle.click()
            page.keyboard.press("Escape")
            for role, avatar in [("证据助理", "owl-4"), ("核算助理", "squirrel")]:
                page.get_by_role("button", name=re.compile(role)).locator(
                    f"img[src$='{avatar}.webp']"
                ).wait_for()
            page.get_by_role("button", name="查看报告草稿").click()
            page.get_by_text("工单核查报告", exact=True).first.wait_for()
            page.reload()
            page.get_by_role("button", name="批准发布").wait_for()
            mobile = browser.new_context(
                storage_state=page.context.storage_state(),
                locale="zh-CN",
                viewport={"width": 390, "height": 844},
                is_mobile=True,
                has_touch=True,
            )
            page = mobile.new_page()
            page.goto(f"http://127.0.0.1:5173/chat/{home['agent_id']}/{home['session_id']}")
            # Resuming a desktop layout on a phone can open the dock and sidebar sheets.
            # Wait for the approval to be actionable and dismiss each visible sheet in turn.
            page.locator("[data-assistant-turn]").first.wait_for()
            approve = page.get_by_role("button", name="批准发布")
            for _ in range(5):
                try:
                    approve.click(trial=True, timeout=1500)
                    break
                except PlaywrightTimeout:
                    page.keyboard.press("Escape")
            with page.expect_response(
                lambda r: r.url.endswith("/approve") and r.request.method == "POST"
            ) as published:
                approve.click(timeout=5000)
            assert published.value.ok
            row = published.value.json()
            assert row["usage"]["model_calls"] == 2
            report = (
                api.get("/runs/" + row["id"] + "/files", params={"path": "ticket-review.md"})
                .raise_for_status()
                .text
            )
            assert "基础检查发现 3 条异常" in report
            print(
                "Browser passed: 20 bundled avatars, keyboard selection, persisted edit form, team CSV, draft, mobile approval, report"
            )
        finally:
            browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--team", action="store_true")
    if parser.parse_args().team:
        verify_team()
    else:
        main()
