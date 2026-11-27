import asyncio
import json
from types import SimpleNamespace

import pytest
from agentscope.message import TextBlock, ToolCallBlock
from agentscope.model import ChatResponse, ChatUsage
from test_service import create, running, status

from super_agent.demo_model import DemoModel
from super_agent.identity import owner_id
from super_agent.memory import ScopedAgenticMemory
from super_agent.settings import Settings


async def test_memory_scope_revisions_and_lifecycle(tmp_path):
    cfg = Settings(data_dir=tmp_path)
    async with running(cfg) as (app, client):
        first = (await create(client))["agent_id"]
        second = (await create(client))["agent_id"]
        memory = ScopedAgenticMemory(app.state.engine, "viewer", first, True)
        book = memory.notebook
        args = ("format", "feedback", "工单报告格式", "先列差异表")
        revision = await book.save_memory(*args)
        assert "format.md" in await memory.on_system_prompt(None, "")
        with pytest.raises(ValueError):
            await book.save_memory(*args)

        class Selector:
            async def generate_structured_output(self, messages, structured_model):
                assert "工单报告格式" in messages[-1].get_text_content()
                return SimpleNamespace(content={"selected_files": ["format.md"]})

        assert args[-1] in await memory._retrieve_relevant_files(
            SimpleNamespace(model=Selector()), "怎么写报告"
        )
        for owner, agent in [("other", first), ("viewer", second)]:
            other = ScopedAgenticMemory(app.state.engine, owner, agent, False)
            assert "format.md" not in await other.on_system_prompt(None, "")
            assert not (await other.notebook.list_memories())["topics"]
            with pytest.raises(FileNotFoundError):
                await other.notebook.read_memory("format")
            with pytest.raises(ValueError):
                await other.notebook.forget_memory("format", revision)

        changed = await asyncio.gather(
            book.save_memory(*args[:3], "先列摘要", revision),
            book.save_memory(*args[:3], "先列结论", revision),
            return_exceptions=True,
        )
        assert sum(isinstance(result, ValueError) for result in changed) == 1
        current = next(result for result in changed if isinstance(result, str))
        with pytest.raises(ValueError):
            await book.forget_memory("format", revision)
        await book.forget_memory("format", current)
        assert "format.md" not in await memory.on_system_prompt(None, "")
        with pytest.raises(FileNotFoundError):
            await book.read_memory("format")
        await book.save_memory(*args)
        await app.state.storage.delete_agent(owner_id("local", "development", "operator"), first)
        assert not (await book.list_memories())["topics"]


async def test_chat_remembers_after_confirmation_and_restart(tmp_path, monkeypatch):
    cfg = Settings(data_dir=tmp_path)
    original = DemoModel._call_api
    observed = asyncio.Event()

    async def scripted(self, model_name, messages, **kwargs):
        names = {tool["function"]["name"] for tool in kwargs.get("tools") or []}
        if "generate_structured_output" in names:
            return await original(self, model_name, messages, **kwargs)
        assert {"save_memory", "read_memory", "list_memories", "forget_memory"} <= names
        results = [b for m in messages for b in m.get_content_blocks("tool_result")]
        if results:
            assert results[-1].state == "success"
            if results[-1].name == "read_memory":
                assert "先给差异表" in str(results[-1].output)
                observed.set()
            block = TextBlock(text="完成")
        elif any("记住报告格式" in m.get_text_content() for m in messages if m.role == "user"):
            block = ToolCallBlock(
                id="remember",
                name="save_memory",
                input=json.dumps(
                    {
                        "topic": "report",
                        "kind": "user",
                        "description": "报告格式",
                        "body": "先给差异表",
                    }
                ),
            )
        else:
            assert "report.md" in messages[0].get_text_content()
            assert "先给差异表" not in messages[0].get_text_content()
            block = ToolCallBlock(id="recall", name="read_memory", input='{"topic":"report"}')
        return ChatResponse(
            content=[block], is_last=True, usage=ChatUsage(input_tokens=10, output_tokens=3, time=0)
        )

    async def send(client, ids, text):
        (
            await client.post(
                "/chat/",
                json={
                    **ids,
                    "input": {
                        "role": "user",
                        "name": "operator",
                        "content": [{"type": "text", "text": text}],
                    },
                },
            )
        ).raise_for_status()

    monkeypatch.setattr(DemoModel, "_call_api", scripted)
    owner = owner_id("local", "development", "operator")
    async with running(cfg) as (app, client):
        ids = await create(client)
        await send(client, ids, "记住报告格式")
        await status(client, ids, "awaiting_permission")
        record = await app.state.storage.get_session(owner, ids["agent_id"], ids["session_id"])
        book = ScopedAgenticMemory(app.state.engine, owner, ids["agent_id"], False).notebook
        assert not (await book.list_memories())["topics"]
        pending = next(
            b
            for m in record.state.context
            for b in m.get_content_blocks("tool_call")
            if b.state == "asking"
        )
        assert pending.name == "save_memory"
        (
            await client.post(
                "/chat/",
                json={
                    **ids,
                    "input": {
                        "type": "USER_CONFIRM_RESULT",
                        "reply_id": record.state.reply_id,
                        "confirm_results": [
                            {"confirmed": True, "tool_call": pending.model_dump(mode="json")}
                        ],
                    },
                },
            )
        ).raise_for_status()
        await status(client, ids, "idle")
        assert "先给差异表" in await book.read_memory("report")

    async with running(cfg) as (_, client):
        session = (
            (
                await client.post(
                    "/sessions/",
                    json={
                        "agent_id": ids["agent_id"],
                        "name": "New chat",
                        "chat_model_config": record.config.chat_model_config.model_dump(
                            mode="json"
                        ),
                    },
                )
            )
            .raise_for_status()
            .json()
        )
        ids["session_id"] = session["session_id"]
        await send(client, ids, "报告格式是什么")
        await asyncio.wait_for(observed.wait(), 8)
        await status(client, ids, "idle")


async def test_web_and_agent_share_versioned_notes(tmp_path):
    cfg = Settings(data_dir=tmp_path)
    async with running(cfg) as (app, client):
        aid = (await create(client))["agent_id"]
        url = f"/agents/{aid}/memory"
        topic = url + "/style"
        book = ScopedAgenticMemory(
            app.state.engine, owner_id("local", "development", "operator"), aid, False
        ).notebook
        note = {"kind": "user", "description": "Report style", "body": "Use a table."}
        revision = (await client.put(topic, json=note)).raise_for_status().json()["revision"]
        assert note["body"] in await book.read_memory("style")
        assert (await client.get(url)).json()["topics"] == [
            {"topic": "style", "description": "Report style"}
        ]
        current = await book.save_memory(
            "style", "user", "Report style", "Summarize first.", revision
        )
        assert (await client.get(topic)).json()["body"] == "Summarize first."
        assert (
            await client.put(topic, json={**note, "expected_revision": revision})
        ).status_code == 409
        assert (
            await client.delete(topic, params={"expected_revision": revision})
        ).status_code == 409
        assert (
            await client.delete(topic, params={"expected_revision": current})
        ).status_code == 204
        assert (await client.get(topic)).status_code == 404
        assert (await client.get("/agents/missing/memory")).status_code == 404


async def test_disabled_memory_has_no_management_routes(tmp_path):
    async with running(Settings(data_dir=tmp_path, agentic_memory=False)) as (_, client):
        schema = (await client.get("/openapi.json")).json()
        assert not schema["x-harness"]["agentic_memory"]
        assert "/agents/{agent_id}/memory" not in schema["paths"]
        assert (await client.get("/agents/missing/memory")).status_code == 404
