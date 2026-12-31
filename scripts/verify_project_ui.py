"""Exercise the owner's actual project dialog with a throwaway Git tree and offline model."""

import argparse
import json
import os
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright
from verify_group_ui import synthetic_project

from super_agent.demo import server
from super_agent.identity import owner_id


def verify(ui, output):
    output.mkdir(exist_ok=True, parents=True)
    with (
        tempfile.TemporaryDirectory() as temp,
        synthetic_project(True) as project,
        server(
            Path(temp),
            web_ui=True,
            groups=True,
            local_rag=False,
            multi_bot=True,
            project_collaboration=True,
            ui_origin=ui,
        ) as api,
        sync_playwright() as driver,
    ):
        target = project / "fix.md"
        target.write_text("before")
        pid = api.post("/projects", json={"root": str(project)}).raise_for_status().json()["id"]
        home = api.post("/assistant").raise_for_status().json()
        cred = (
            api.post("/credential/", json={"data": {"type": "harness_demo", "name": "Offline"}})
            .raise_for_status()
            .json()
        )
        api.patch(
            "/sessions/" + home["session_id"],
            params={"agent_id": home["agent_id"]},
            json={
                "chat_model_config": {
                    "credential_id": cred["credential_id"],
                    "model": "demo",
                    "type": "harness_demo_model",
                    "parameters": {},
                }
            },
        ).raise_for_status()
        name = "联合环境检查 Long-English-Reviewer-with-a-long-name"
        aid = (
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
        )
        browser = driver.chromium.launch(executable_path=os.getenv("CHROME_BIN"))
        page = browser.new_page(locale="zh-CN", viewport={"width": 1440, "height": 900})
        page.set_default_timeout(12000)
        page.on("pageerror", lambda e: print(str(e)[:180]))
        page.on(
            "response", lambda r: print(r.status, r.url.split("?")[0]) if r.status >= 400 else None
        )

        def click(title):
            page.get_by_role("button", name=title, exact=True).first.click()

        try:
            page.goto(ui)
            page.locator("form input[type=url]").fill(str(api.base_url).rstrip("/"))
            page.locator("form input[type=text]").fill("operator")
            click("开始使用")
            page.locator(".app-rail").get_by_role("button", name="搜索对话").wait_for()
            page.goto(ui + "/assistants#roster")
            page.locator('[data-project-desk="all"]').first.press("Enter")
            page.locator("summary").filter(has_text="保护项目现场").press("Enter")
            page.get_by_label("授权路径，每行一个文件").fill("fix.md")
            click("预览选中范围")
            click("保护并核对所选文件")
            page.locator("summary").filter(has_text="角色与执行授权").press("Enter")
            page.get_by_label("选择成员", exact=True).select_option(aid)
            page.get_by_label("任务目标", exact=True).fill("镜湖文件差异")
            page.get_by_label("执行方式", exact=True).select_option("handoff")
            click("授权一小时")
            prompt = page.get_by_label("将这份分工复制").input_value()
            assert json.loads(prompt)["agent_id"] == aid
            page.screenshot(path=output / "grant.png")
            page.keyboard.press("Escape")
            chat = ui + "/chat/" + home["agent_id"] + "/" + home["session_id"]
            page.goto(chat)
            field = page.locator("#tour-chat-input textarea")
            field.fill("镜湖交还 " + prompt)
            with page.expect_response(
                lambda r: r.request.method == "POST" and r.url.endswith("/assistant/messages")
            ) as submit:
                field.press("Enter")
            rid = submit.value.json()["id"]
            page.get_by_role("button", name="批准此步骤").first.wait_for()
            assert target.read_text() == "before"
            replacement = (
                api.post(
                    "/agent/",
                    json={
                        "name": "改派检查员",
                        "chat_config": {
                            "invite_config": {"invitable": True, "invite_description": "check"}
                        },
                    },
                )
                .raise_for_status()
                .json()["agent_id"]
            )
            base = "/project-collaboration/" + pid
            channel = (
                api.post(
                    base + "/channels",
                    json={
                        "request_id": "channel",
                        "provider": "slack",
                        "organization": "fixture",
                        "resource": "room",
                        "external_user": "actor",
                        "handle": "bot",
                        "subject": owner_id("local", "development", "operator"),
                        "write": True,
                    },
                )
                .raise_for_status()
                .json()
            )
            api.post(
                base + "/channels/" + channel["id"] + "/events",
                json={
                    "request_id": "event",
                    "event": "fixture-thread",
                    "sequence": 1,
                    "organization": "fixture",
                    "resource": "room",
                    "actor": "actor",
                    "thread": "fixture-only",
                    "occurred": time.time(),
                    "action": "open",
                    "text": "仅做离线检查",
                },
            ).raise_for_status()
            initial = api.get(base + "/desk").raise_for_status().json()["grant"][0]
            grant = (
                api.post(
                    base + "/grants",
                    json={
                        "agent_id": replacement,
                        "mode": "handoff",
                        "request_id": "replacement",
                        "goal": "镜湖文件差异",
                        "baseline": initial["baseline"],
                        "paths": ["fix.md"],
                    },
                )
                .raise_for_status()
                .json()
            )
            page.get_by_label("请填写原因或补查要求").first.fill("更换复核成员")
            click("停止此项")
            page.get_by_role("button", name="改派", exact=True).first.wait_for()
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(chat + "#" + rid)
            page.reload()
            page.get_by_label("请填写原因或补查要求").first.fill("改派给复核员")
            page.get_by_label("改派", exact=True).first.select_option(replacement)
            page.get_by_label("改派或补查时填写新授权编号").first.fill(grant["id"])
            page.screenshot(path=output / "reassign-390.png")
            click("改派")
            page.get_by_role("button", name="批准此步骤").first.wait_for()
            assert not api.get(base + "/workers").json()
            page.get_by_label("请填写原因或补查要求").first.fill("批准离线样例")
            click("批准此步骤")
            for _ in range(120):
                row = api.get("/runs/" + rid).raise_for_status().json()
                if row["state"] == "succeeded":
                    break
                time.sleep(0.2)
            assert row["state"] == "succeeded", row.get("detail")
            step = row["collaboration"]["steps"][0]
            assert step["agent_id"] == replacement and step["attempt"] == 2
            assert target.read_text() == "before"
            page.reload()
            panel = page.locator('[data-delegation-run="' + rid + '"]').first
            panel.locator("summary").first.wait_for()
            if panel.get_attribute("open") is None:
                panel.locator("summary").first.press("Enter")
            panel.locator('[data-project-desk="' + pid + '"]').press("Enter")
            page.get_by_text("+reviewed patch", exact=False).first.wait_for()
            dialog = page.get_by_role("dialog").last
            assert dialog.evaluate("n=>n.scrollWidth<=n.clientWidth+1")
            page.screenshot(path=output / "patch-390.png")
            page.get_by_label("复核", exact=True).fill("只交还 fix.md")
            click("验收")
            review = dialog.locator("details").filter(
                has=page.locator("summary").filter(has_text="临时执行者")
            )
            review.get_by_label("fix.md", exact=True).check()
            click("准备交还选中项")
            assert target.read_text() == "before"
            page.get_by_label("撤回或核对的原因").fill("再次检查")
            click("撤回交还申请")
            review.get_by_label("fix.md", exact=True).check()
            click("准备交还选中项")
            assert target.read_text() == "before"
            click("确认写入原目录的选中文件")
            page.get_by_text("已交还", exact=False).first.wait_for()
            assert target.read_text() == "reviewed patch"
            page.locator("summary").filter(has_text="渠道任务与回执").press("Enter")
            page.get_by_label("要关联的项目任务 ID").fill(rid)
            click("关联当前线程")
            page.get_by_label("仅填写已核准的公开回复").fill("仅测试")
            page.get_by_role("button", name="批准此线程的一次回传").press("Enter")
            dialog.get_by_text("slack · approved", exact=True).wait_for()
            pending = api.get(base + "/outbound").raise_for_status().json()
            assert len(pending) == 1 and pending[0]["state"] == "approved"
            path = base + "/outbound/" + pending[0]["id"]
            receipt = (
                api.post(path + "/claim", json={"request_id": "offline-claim", "version": 1})
                .raise_for_status()
                .json()
            )
            assert receipt["text"] == "仅测试" and receipt["thread"] == "fixture-only"
            api.post(
                path + "/receipt",
                json={
                    "request_id": "offline-receipt",
                    "status": "unknown",
                    "version": 2,
                    "reference": "no network",
                },
            ).raise_for_status()
            dialog.get_by_role("button", name="重新加载", exact=True).first.click()
            page.get_by_label("外部消息编号或核对记录").fill("offline simulation")
            click("已核实拒收")
            dialog.get_by_text("slack · refused", exact=True).wait_for()
            assert dialog.evaluate("n=>n.scrollWidth<=n.clientWidth+1")
            page.screenshot(path=output / "channel-390.png")
            page.keyboard.press("Escape")
            assert rid in page.url
            print(
                "Grant, keyboard, approval, narrow reload, isolated patch, review, withdrawal, handoff, offline channel reconciliation and original deep link passed."
            )
        except Exception:
            page.screenshot(path=output / "error.png")
            print(page.locator("body").inner_text()[-900:])
            raise
        finally:
            browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ui", default="http://127.0.0.1:5173")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    verify(args.ui.rstrip("/"), args.output)
