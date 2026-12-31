"""P0, P1 and P2 group acceptance against a temporary service and an existing Vite server."""

import argparse
import hashlib
import os
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from super_agent.demo import server


@contextmanager
def synthetic_project(enabled):
    if not enabled:
        yield None
        return
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp)

        def git(*args):
            subprocess.run(
                ["git", "-C", temp, *args], check=True,
                env={"PATH": os.environ["PATH"], "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
            )

        git("init", "-q", "--template=")
        (path / "role.md").write_text("baseline")
        git("add", "role.md")
        git("-c", "user.name=Test", "-c", "user.email=demo@example.com", "commit", "-qm", "base")
        (path / "role.md").write_text("reviewed")
        git("add", "role.md")
        (path / "role.md").write_text("working")
        index = (path / ".git/index").read_bytes()
        yield path
        assert (path / "role.md").read_text() == "working"
        assert (path / ".git/index").read_bytes() == index


def verify(ui, output, collaboration=False, extensions=False):
    output.mkdir(exist_ok=True, parents=True)
    with (
        tempfile.TemporaryDirectory() as temp,
        synthetic_project(collaboration) as project,
        server(
            Path(temp),
            snapshot_source=project,
            web_ui=True,
            local_rag=False,
            ui_origin=ui,
            groups=True,
            multi_bot=collaboration,
            extensions=extensions,
        ) as api,
        sync_playwright() as driver,
    ):
        cred = (
            api.post("/credential/", json={"data": {"type": "harness_demo", "name": "Offline"}})
            .raise_for_status()
            .json()
        )
        agent_ids = []
        for name in ("编辑", "研究员", "审稿人"):
            bot = (
                api.post(
                    "/agent/",
                    json={
                        "name": name,
                        "system_prompt": "核对公开材料。",
                        "chat_config": {
                            "invite_config": {"invitable": True, "invite_description": name}
                        },
                    },
                )
                .raise_for_status()
                .json()
            )
            agent_ids.append(bot["agent_id"])
        team = (
            api.post(
                "/workbench/teams",
                json={
                    "request_id": str(uuid4()),
                    "leader": agent_ids[0],
                    "members": agent_ids[1:],
                    "name": "原团队",
                    "model": {
                        "type": "harness_demo_model",
                        "model": "demo",
                        "credential_id": cred["credential_id"],
                        "parameters": {},
                    },
                },
            )
            .raise_for_status()
            .json()
        )
        browser = driver.chromium.launch(executable_path=os.getenv("CHROME_BIN"))
        context = browser.new_context(locale="zh-CN", viewport={"width": 1360, "height": 860})
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(10000)

        def click(label):
            page.get_by_role("button", name=label, exact=True).first.click()

        def send(value):
            page.get_by_label("群消息", exact=True).fill(value)
            click("发送")

        try:
            page.goto(ui)
            page.locator("form input[type=url]").fill(str(api.base_url).rstrip("/"))
            page.locator("form input[type=text]").fill("operator")
            click("开始使用")
            page.locator(".app-rail").get_by_role("link", name="群聊", exact=True).click()
            click("新建群聊")
            dialog = page.get_by_role("dialog")
            dialog.get_by_label("复制团队名册").select_option(team["id"])
            expect(dialog.get_by_label("群名称")).to_have_value("原团队")
            dialog.get_by_label("群名称").fill("发布周报")
            click("选择模型")
            page.get_by_role("menuitem", name="本地项目简报验收").click()
            for name in ("编辑", "研究员", "审稿人"):
                expect(dialog.get_by_role("checkbox", name=name, exact=True)).to_be_checked()
            if collaboration:
                dialog.get_by_label("允许 Bot 点名").check()
            started = time.monotonic()
            dialog.get_by_role("button", name="新建群聊", exact=True).click()
            page.get_by_label("群消息", exact=True).wait_for()
            print("Created and rendered in seconds", round(time.monotonic() - started, 3))
            assert api.get("/workbench/teams").json()[0]["id"] == team["id"]
            expect(page.locator("article")).to_have_count(0)
            if extensions:
                click("群协作管理")
                click("群日程")
                dialog.get_by_label("计划名称").fill("每周进度核对")
                dialog.get_by_label("发布到此讨论的任务正文").fill("核实本次进度")
                dialog.get_by_label("重复规则").select_option("weekdays")
                dialog.get_by_label("时区").fill("Asia/Shanghai")
                click("预览未来三次")
                expect(dialog.locator("li")).to_have_count(3)
                page.screenshot(path=output / "plan.png")
                click("保存草稿")
                dialog.get_by_text("每周进度核对", exact=True).wait_for()
                links = api.get("/workbench/links").raise_for_status().json()
                assert len(links) == 1 and links[0]["state"] == "draft"
                click("启用")
                click("立即运行一次")
                dialog.get_by_text("查看原帖", exact=True).first.wait_for()
                url = "/workbench/links/" + links[0]["id"]
                assert len(api.get(url + "/history").json()["events"]) == 1
                click("暂停")
                dialog.get_by_text("群日程 · 已暂停", exact=False).wait_for()
                assert api.get("/workbench/links").json()[0]["state"] == "paused"
                page.set_viewport_size({"width": 390, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.screenshot(path=output / "history.png")
                click("撤销")
                click("确认撤销")
                dialog.get_by_text("群日程 · 已撤销", exact=False).wait_for()
                page.keyboard.press("Escape")
                page.locator("article").get_by_text("已收到：核实本次进度", exact=False).wait_for()
                expect(page.locator("article")).to_have_count(1)
                click("更多协作")
                click("连接器")
                dialog.get_by_label("组织、安装 ID").fill("org")
                dialog.get_by_label("频道、仓库").fill("channel")
                dialog.get_by_label("Bot 短名称").fill("handle")
                dialog.get_by_label("允许的来源身份").fill("user")
                click("保存")
                dialog.get_by_text("slack · channel", exact=True).wait_for()
                assert api.get("/workbench/links").json()[0]["state"] == "draft"
                page.keyboard.press("Escape")
                # A loopback peer only. Compare the preview with the authenticated delivery.
                group_path = "/workbench/groups/" + links[0]["room"]
                room = api.get(group_path).raise_for_status().json()
                peer = {
                    "protocol": 1,
                    "bot": uuid4().hex,
                    "home": uuid4().hex,
                    "device": uuid4().hex,
                }
                secret = uuid4().hex
                device = (
                    api.post(
                        "/workbench/rooms/" + room["id"] + "/devices",
                        json={
                            **peer,
                            "request_id": uuid4().hex,
                            "name": "远端审校",
                            "revision": room["revision"],
                            "member_id": room["members"][0]["id"],
                            "proof": hashlib.sha256(secret.encode()).hexdigest(),
                        },
                    )
                    .raise_for_status()
                    .json()
                )
                dest = "/workbench/devices/" + device["id"]
                headers = {"X-Pair-Key": secret}
                api.post(dest + "/poll", json=peer, headers=headers).raise_for_status()
                desktop = page.context.new_page()
                desktop.set_viewport_size({"width": 1360, "height": 860})
                desktop.goto(page.url)
                desktop.locator("article").first.wait_for(timeout=10000)
                click("更多协作")
                dialog.get_by_label("@远端审校").check()
                dialog.get_by_placeholder("向远程成员提问").fill("核实下周安排")
                click("预览跨机发送")
                dialog.get_by_text("核实下周安排", exact=False).last.wait_for()
                click("确认向远程发送")
                dialog.get_by_role("button", name="预览跨机发送").wait_for()
                page.keyboard.press("Escape")
                (q,) = (
                    api.post(dest + "/poll", json=peer, headers=headers)
                    .raise_for_status()
                    .json()["questions"]
                )
                assert q["text"] == "核实下周安排"
                api.post(
                    dest + "/answer/" + q["id"],
                    json={
                        **peer,
                        "receipt": q["receipt"],
                        "decision": "answer",
                        "text": "下周一确认",
                    },
                    headers=headers,
                ).raise_for_status()
                for tab in (page, desktop):
                    expect(
                        tab.locator("article").get_by_text("下周一确认", exact=True)
                    ).to_have_count(1, timeout=10000)
                    assert tab.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.get_by_text("待送达", exact=True).first.wait_for(state="hidden")
                page.screenshot(path=output / "remote.png")
                desktop.close()
                assert not errors, errors
                print(
                    "Passed P2 plan, preview, activation, fire, history, pause, revoke, connector draft, remote preview, desktop and mobile reply"
                )
                return
            if collaboration:
                click("新建话题")
                dialog.get_by_label("话题名称").fill("进度核查")
                click("保存")
                page.get_by_role("heading", name="进度核查").first.wait_for()
                send("请教一个问题")
                page.get_by_text("同伴回执：", exact=False).first.wait_for()
                click("汇总")
                dialog.get_by_role("button", name="汇总", exact=True).click()
                page.get_by_text("汇总：", exact=False).first.wait_for()
                click("群内决策")
                dialog.get_by_label("决策主题").fill("本周范围")
                dialog.get_by_label("决策内容").fill("本周仅验收离线样例")
                dialog.get_by_role("button", name="提交提议").click()
                dialog.get_by_role("button", name="批准提议").click()
                dialog.get_by_role("button", name="撤销决策").wait_for()
                page.reload()
                click("群内决策")
                dialog.get_by_text("本周仅验收离线样例", exact=True).wait_for()
                page.screenshot(path=output / "decision.png")
                dialog.get_by_role("button", name="撤销决策").click()
                dialog.get_by_text("本周范围 · 已撤销", exact=True).wait_for()
                page.keyboard.press("Escape")
                click("交办")
                dialog.get_by_label("任务目标").fill("你好")
                dialog.get_by_label("验收标准").fill("回复问候")
                dialog.get_by_label("项目材料", exact=True).select_option("files")
                dialog.get_by_label("只读授权有效分钟数", exact=False).fill("15")
                dialog.get_by_label("每行一个相对路径", exact=False).fill("role.md")
                click("预览所选变更")
                dialog.get_by_text("工作树 · 内容变更", exact=False).wait_for()
                dialog.get_by_text("暂存区 · 内容变更", exact=False).wait_for()
                click("保存并核验选定文件")
                expect(dialog.locator('input[name="baseline"]')).not_to_have_value("")
                page.screenshot(path=output / "selected-files.png")
                dialog.get_by_role("button", name="交办", exact=True).click()
                page.get_by_text("已完成", exact=True).first.wait_for(timeout=25000)
                page.locator("summary").filter(has_text="你好").first.click()
                page.get_by_label("填写评论").fill("问候任务已完成")
                click("发布摘要")
                page.get_by_text("新交付 · 问候任务已完成").wait_for()
                page.screenshot(path=output / "topic.png")
                page.goto(ui + "/bots/" + agent_ids[0])
                page.get_by_role("heading", name="运行偏好").wait_for()
                click("选择模型")
                page.get_by_role("menuitem", name="本地项目简报验收").click()
                click("保存")
                page.get_by_text("偏好已保存").wait_for()
                page.screenshot(path=output / "bot.png")
                click("打开主聊")
                page.wait_for_url("**/chat/**")
                click("@ 邀请 Bot")
                dialog.get_by_label("@研究员").check()
                dialog.get_by_placeholder("任务目标").fill("只共享这个问题")
                if dialog.get_by_role("button", name="选择模型").count():
                    dialog.get_by_role("button", name="选择模型").click()
                    page.get_by_role("menuitem", name="本地项目简报验收").click()
                dialog.locator('input[type="file"]').set_input_files(
                    {"name": "chosen.md", "mimeType": "text/markdown", "buffer": b"selected"}
                )
                click("发起咨询")
                page.locator("article").get_by_role("button", name="chosen.md").wait_for()
                page.get_by_text("已收到：只共享这个问题", exact=False).wait_for()
                page.set_viewport_size({"width": 390, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert not errors, errors
                print(
                    "Passed P1 topic, handoff, summary, work item, publication, profile and invite"
                )
                return
            send("@研究员，@审稿人 分别核对进度和风险")
            expect(page.get_by_text("已回复", exact=True)).to_have_count(2)
            send("@编辑 请发布本周简报")
            page.get_by_text("批准发布", exact=True).wait_for()
            page.reload()
            page.get_by_text("批准发布", exact=True).wait_for()
            page.screenshot(path=output / "desktop.png")
            click("批准发布")
            click("note.md")
            expect(page.get_by_text("下载文件")).to_be_visible()
            page.keyboard.press("Escape")
            click("搜索本群消息与附件")
            page.get_by_placeholder("搜索本群消息与附件").fill("核对进度")
            expect(page.locator("article")).to_have_count(1)
            click("搜索本群消息与附件")
            page.set_viewport_size({"width": 390, "height": 844})
            send("@编辑 提问")
            page.get_by_label("补充并继续", exact=True).fill("过去七天")
            click("补充并继续")
            page.get_by_text("已收到补充：过去七天").wait_for()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.screenshot(path=output / "mobile.png")
            click("群聊设置")
            dialog.get_by_label("未点名时").select_option("mentions")
            click("保存")
            expect(dialog).to_have_count(0)
            send("仅供参考")
            page.locator("article").get_by_text("仅记录，不唤醒成员").wait_for()
            rid = page.url.split("/groups/")[1].split("?")[0]
            prefix = f"/workbench/rooms/{rid}"
            page.locator('input[type="file"]').last.set_input_files(
                {"name": "scope.md", "mimeType": "text/markdown", "buffer": b"Only in this room."}
            )
            click("scope.md")
            page.get_by_text("Only in this room.").wait_for()
            page.keyboard.press("Escape")
            click("选择回复者")
            page.get_by_role("option", name="研究员").click()
            click("发送")
            page.locator("article").get_by_role("button", name="scope.md").wait_for()
            assert (
                api.get("/workbench/group-search", params={"q": "scope.md"}).json()["items"][0][
                    "room"
                ]
                == rid
            )
            page.set_viewport_size({"width": 1360, "height": 860})
            page.keyboard.press("Control+k")
            page.get_by_role("searchbox").fill("scope.md")
            page.get_by_role("dialog").get_by_role("link").first.click()
            expect(page.locator("article")).to_have_count(1)
            click("返回完整群聊")
            latest = api.get(prefix + "/posts").json()["group"]["water"]
            # The other window writes while this one is offline. Reconnect from the old water mark.
            page.context.set_offline(True)
            draft = {
                "text": "离线期间的消息",
                "group_revision": api.get("/workbench/groups/" + rid).json()["revision"],
            }
            route = api.post(prefix + "/preview", json=draft).raise_for_status().json()
            api.post(
                prefix + "/posts",
                json={**draft, "request_id": "offline", "route_digest": route["route_digest"]},
            ).raise_for_status()
            with api.stream(
                "GET", prefix + "/events", headers={"Last-Event-ID": str(latest)}
            ) as response:
                assert (
                    next(line for line in response.iter_lines() if line.startswith("id:"))
                    == f"id: {latest + 1}"
                )
            page.context.set_offline(False)
            expect(page.get_by_text("离线期间的消息", exact=True)).to_have_count(1, timeout=20000)
            composer = page.get_by_label("群消息", exact=True)
            composer.fill("@编")
            composer.press("Tab")
            expect(composer).to_have_value("@编辑 ")
            composer.fill("@编辑 更新前的草稿")
            send_button = page.get_by_role("button", name="发送", exact=True)
            expect(send_button).to_be_enabled()
            composer.dispatch_event("keydown", {"key": "Enter", "isComposing": True})
            expect(composer).to_have_value("@编辑 更新前的草稿")
            api.post(
                prefix + "/stop",
                json={"request_id": "other-window", "group_revision": draft["group_revision"]},
            ).raise_for_status()
            confirm = page.get_by_role("button", name="确认收件人", exact=True)
            expect(confirm).to_be_visible()
            expect(send_button).to_be_disabled()
            expect(composer).to_have_value("@编辑 更新前的草稿")
            confirm.click()
            send_button.click()
            expect(composer).to_have_value("")
            page.on("dialog", lambda dialog: dialog.accept())
            click("群聊设置")
            click("归档群聊")
            expect(composer).to_have_count(0)
            click("群聊设置")
            click("恢复群聊")
            expect(composer).to_be_visible()
            revision = api.get("/workbench/groups/" + rid).json()["revision"]
            for index in range(41):
                draft = {"group_revision": revision, "text": f"分页检查 {index}"}
                route = api.post(prefix + "/preview", json=draft).raise_for_status().json()
                api.post(
                    prefix + "/posts",
                    json={
                        **draft,
                        "request_id": f"history-{index}",
                        "route_digest": route["route_digest"],
                    },
                ).raise_for_status()
            page.reload()
            expect(page.locator("article")).to_have_count(40)
            click("加载较早的消息")
            total = len(api.get(prefix + "/posts", params={"limit": 100}).json()["items"])
            expect(page.locator("article")).to_have_count(total)
            expect(page.get_by_text("分页检查 0", exact=True)).to_have_count(1)
            print("JS heap bytes", page.evaluate("performance.memory?.usedJSHeapSize"))
            assert not errors, errors
            print(
                "Passed group setup, mentions, publication, search, mobile question and silent post"
            )
        finally:
            page.screenshot(path=output / "last.png")
            print(errors)
            browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ui", default="http://127.0.0.1:5173")
    parser.add_argument("--output", type=Path, default=Path(".runtime/orca-p0/ui"))
    parser.add_argument("--collaboration", action="store_true")
    parser.add_argument("--extensions", action="store_true")
    args = parser.parse_args()
    verify(args.ui, args.output, args.collaboration, args.extensions)
