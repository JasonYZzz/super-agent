"""One chat entry point, original report receipts, targeted follow-up and scheduled drafts."""

from agentscope.message import TextBlock
from test_core_runs import answer, assistant, invoke, receipts, send, system_prompt, wait
from test_service import running

from super_agent.demo_model import DemoModel
from super_agent.settings import Settings


async def test_conversation_revises_exact_publication_and_keeps_original(tmp_path, monkeypatch):
    stage = "first"
    ref = ""
    seen = []

    async def model(self, model_name, messages, **kwargs):
        prompt = system_prompt(messages)
        seen.append(prompt)
        calls = {b.name for b in receipts(messages[messages_index(messages) :])}
        if stage == "ask":
            return answer(TextBlock(text="原文只确认了五项。"))
        if stage == "draft":
            if "draft_schedule" not in calls:
                return answer(
                    invoke(
                        "draft_schedule",
                        goal="核实公告",
                        frequency="weekly",
                        time="09:00",
                        weekday=1,
                    )
                )
            return answer(TextBlock(text="请确认草稿"))
        if stage == "clarify" and "用户补充" not in prompt:
            return answer(invoke("request_details", question="盘点还是清单？"))
        if stage in {"revise", "clarify", "unchanged", "missing"} and "read_source" not in calls:
            return answer(invoke("read_source", source="output/" + ref, for_revision=True))
        if stage == "missing":
            return answer(TextBlock(text="无法读取指定文件"))
        if "publish_report" not in calls:
            if stage == "first":
                return answer(invoke("publish_report", text="# 盘点\n五项"))
            if stage == "other":
                return answer(invoke("publish_report", text="# 清单\n内容"))
            body = {
                "revise": "# 新标题\n已修改",
                "unchanged": "# 盘点\n五项",
                "clarify": "# 摘要\n第二次改动",
            }[stage]
            return answer(invoke("publish_report", text=body, source="output/" + ref))
        return answer(TextBlock(text="完成"))

    def messages_index(messages):
        return max(i for i, msg in enumerate(messages) if msg.role == "user")

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path, scheduler=True)) as (_, client):
        home = await assistant(client)
        sid = home["session_id"]
        url = "/projects/outputs/" + sid

        async def files():
            return (await client.get(url, params=home)).raise_for_status().json()["files"]

        async def turn(text, **extra):
            row = await send(client, home, stage, text, **extra)
            return await wait(client, row["id"], {"succeeded"})

        (
            await client.patch("/sessions/" + sid, params=home, json={"permission_mode": "bypass"})
        ).raise_for_status()
        first = await turn("盘点")
        assert "delivery" not in first["result"]
        (original,) = await files()
        ref = original["ref"]
        stage = "ask"
        await turn("为什么？", preview_ref=ref)
        assert "发送时可见预览" in seen[-1]
        assert await files() == [original]
        stage = "revise"
        await turn("把五项单列")
        revised, old = await files()
        assert old == original
        assert revised["version"] == 2 and revised["parent_ref"] == ref
        assert revised["document_id"] == original["document_id"]
        stage = "other"
        await turn("再给一份清单")
        stage = "clarify"
        row = await send(client, home, stage, "加摘要")
        await wait(client, row["id"], {"waiting_user"})
        reply = await send(client, home, "choose", "盘点原版", reply_to=row["id"])
        assert reply["id"] == row["id"] and reply["supplements_received"] == 1
        completed = await wait(client, row["id"], {"succeeded"})
        assert completed["supplements_sent"] == 1
        branch, other, v2, v1 = await files()
        assert branch["version"] == 3 and branch["parent_ref"] == ref
        assert other["document_id"] != original["document_id"]
        assert [v2, v1] == [revised, original]
        stage = "unchanged"
        await turn("原文已满足要求")
        assert len(await files()) == 4
        stage = "draft"
        scheduled = await turn("每周一 9 点检查公告")
        assert scheduled["schedule_draft"]["weekday"] == 1
        assert not (await client.get("/schedule/")).json()["schedules"]
        result = await client.get(
            "/workbench/records", params={"view": "deliveries", "results_only": True}
        )
        assert len(result.json()["items"]) == 4
        data = await client.get("/workspace/files", params={**home, "path": original["path"]})
        assert data.text == "# 盘点\n五项"
        stage = "missing"
        ref = "0" * 24
        assert "无法读取" in (await turn("读取其它会话的报告"))["result"]["conclusion"]
