"""Approved knowledge is isolated from other rooms and scoped to current membership."""

import json

from agentscope.message import TextBlock
from test_collaboration import post
from test_core_runs import answer
from test_groups import key, make, path, send, wait
from test_service import running

from super_agent.demo_model import DemoModel
from super_agent.settings import Settings


async def test_review_replay_replace_revoke_and_scope(tmp_path, monkeypatch):
    cfg = Settings(
        data_dir=tmp_path, group_mode="on", multi_bot_mode="on", multi_bot_knowledge=True
    )

    async def model(self, model_name, messages, **kwargs):
        data = json.loads(messages[-1].get_content_blocks("text")[0].text)
        return answer(
            TextBlock(
                text=",".join(d["text"] for d in data.get("reviewed_decisions", [])) or "none"
            )
        )

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(cfg) as (_, c):
        group = await make(c)
        p = await send(c, group, "讨论")
        await wait(c, group, p, ["completed"])
        url = path(group) + "/decisions"
        data = {"post": p["post_id"], "topic": "model", "text": "版本一", "revision": 1}
        proposal = await post(c, url, **data)
        assert proposal == await post(c, url, **data)
        assert (await c.get(url)).json()["active"] == []
        target = url + "/" + proposal["id"]
        await post(c, target, action="approve", version=1)

        async def check(g, want):
            (turn,) = await wait(c, g, await send(c, g, "回顾"), ["completed"])
            assert turn["text"] == want

        await check(group, "版本一")
        await check(await make(c), "none")
        new = await post(c, url, **{**data, "text": "版本二", "previous": proposal["id"]})
        target = url + "/" + new["id"]
        await post(c, target, action="approve", version=1)
        await check(group, "版本二")
        assert (
            await c.post(target, json={"version": 1, "action": "approve", "request_id": key()})
        ).status_code == 409
        await post(c, target, action="revoke", version=2)
        await check(group, "none")
