from agentscope.message import TextBlock
from test_core_runs import answer, assistant, send, wait
from test_service import running

from super_agent.demo_model import DemoModel
from super_agent.settings import Settings


async def test_resend_forks_before_original_without_replaying_later_context(tmp_path, monkeypatch):
    seen = []

    async def model(self, model_name, messages, **kwargs):
        seen.append([m.get_text_content() for m in messages if m.role == "user"])
        return answer(TextBlock(text="已收到你的问题"))

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path)) as (_, client):
        home = await assistant(client)
        project = (await client.post("/projects", json={"name": "研究"})).raise_for_status().json()
        sid = home["session_id"]
        (
            await client.post(
                "/projects/sessions/" + sid,
                json={"agent_id": home["agent_id"], "project_id": project["id"]},
            )
        ).raise_for_status()
        for text in ["前文", "原问题", "后续"]:
            row = await send(client, home, text, text)
            done = await wait(client, row["id"], {"succeeded"})
            if text == "原问题":
                original = done
        assert original["editable"]
        body = dict(
            **home,
            message_id=original["message_ids"][0],
            run_id=original["id"],
            text="修改后",
            request_id="edited",
        )
        url = "/assistant/edits"
        for invalid in [
            {"message_id": done["message_ids"][0]},
            {"text": "  "},
            {"agent_id": "other"},
        ]:
            assert (await client.post(url, json=body | invalid)).status_code in {404, 409, 422}
        created = (await client.post(url, json=body)).raise_for_status().json()
        assert created["session_id"] != sid
        assert created["edit_source"]["session_id"] == sid
        result = await wait(client, created["id"], {"succeeded"})
        assert seen[-1] == ["前文", "修改后"]
        assert (await client.post(url, json=body)).json()["id"] == result["id"]
        assert (await client.post(url, json=body | {"text": "冲突"})).status_code == 409
        assert len((await client.get("/runs", params={"session_id": sid})).json()) == 3
        assert len((await client.get("/projects")).json()[0]["sessions"]) == 2
