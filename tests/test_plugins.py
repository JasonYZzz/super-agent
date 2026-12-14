import asyncio
import json
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

import pytest
from agentscope.message import TextBlock, ToolCallState, ToolResultState
from plugin_fixture import install
from test_service import running

from super_agent import demo_model
from super_agent.identity import owner_id
from super_agent.plugin_host import load_plugins
from super_agent.run_tools import RunTools
from super_agent.settings import PluginSettings, Settings

OWNER = owner_id("local", "development", "operator")
DECK = demo_model.DECK
SKIPPED = {
    "status": "skipped",
    "decision": "none",
    "purpose": "stage",
    "reason": "skipped",
    "continue": True,
    "export_allowed": False,
}
CONFIRMED = {"status": "confirmed", "stage": 1, "result": {"canvas": "16:9"}}
CLOSED = {"status": "closed", "decision": "none", "purpose": "delivered", "reason": "ended"}
TIMED_OUT = "插件卡片等待到期，无人表态，已按超时继续"


def configured(root, **options):
    skill = install(root)
    plugin = PluginSettings(skill_dir=skill, python=Path(sys.executable))
    return Settings(data_dir=Path(root) / "data", plugins={"ppt-master": plugin}, **options)


def text_of(block):
    """What a tool answered, whichever way the result was carried."""
    if isinstance(block.output, str):
        return block.output
    return next(part.text for part in block.output if isinstance(part, TextBlock))


def system_prompt(messages):
    return "\n".join(
        block.text
        for message in messages
        if message.role == "system"
        for block in message.get_content_blocks("text")
    )


async def assistant(client):
    """The built-in assistant's first session, set to the offline model."""
    home = (await client.post("/assistant")).raise_for_status().json()
    cid = (
        (
            await client.post(
                "/credential/", json={"data": {"type": "harness_demo", "name": "Offline"}}
            )
        )
        .raise_for_status()
        .json()["credential_id"]
    )
    (
        await client.patch(
            "/sessions/" + home["session_id"],
            params={"agent_id": home["agent_id"]},
            json={
                "chat_model_config": {
                    "credential_id": cid,
                    "model": "demo",
                    "type": "harness_demo_model",
                    "parameters": {},
                }
            },
        )
    ).raise_for_status()
    return home


async def send(client, home, key, text):
    return (
        (
            await client.post(
                "/assistant/messages",
                json={"session_id": home["session_id"], "request_id": key, "text": text},
            )
        )
        .raise_for_status()
        .json()
    )


async def settled(client, rid, expected, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        row = (await client.get("/runs/" + rid)).raise_for_status().json()
        if row["state"] in expected:
            return row
        if row["state"] in {"failed", "canceled", "waiting_reconciliation"}:
            pytest.fail(json.dumps(row, ensure_ascii=False))
        await asyncio.sleep(0.15)
    pytest.fail(json.dumps(row, ensure_ascii=False))


async def session_of(app, home):
    return await app.state.storage.get_session(OWNER, home["agent_id"], home["session_id"])


async def calls_of(app, home, name, state=ToolCallState.SUBMITTED):
    """The calls of one tool the conversation holds, in the given state or in any state."""
    session = await session_of(app, home)
    return [
        block
        for message in session.state.context or []
        for block in message.get_content_blocks("tool_call")
        if block.name == name and state in (None, block.state)
    ]


async def parked(app, home, name, seen, timeout=30):
    """Wait until the reply is parked on a call of this card tool that was not taken yet.

    The call a card just answered stays pending for a moment, so `seen` tells calls apart.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        calls = [block for block in await calls_of(app, home, name) if block.id not in seen]
        if calls:
            session = await session_of(app, home)
            seen.add(calls[-1].id)
            return calls[-1], session.state.reply_id
        await asyncio.sleep(0.1)
    pytest.fail(f"The reply never parked on {name}")


async def followed_by(app, rid, call_id, timeout=10):
    """The run once it follows the given parked call; it looks again about once a second."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        row = await app.state.core_runs.store.one(id=rid)
        if (row["data"].get("plugin_wait") or {}).get("call") == call_id:
            return row
        await asyncio.sleep(0.1)
    pytest.fail(f"The run never followed call {call_id}")


def scope(home, call, reply):
    return {
        "agent_id": home["agent_id"],
        "session_id": home["session_id"],
        "call_id": call.id,
        "reply_id": reply,
    }


async def bridge(client, live, cmd, **args):
    """One request as a card makes it."""
    response = await client.post(
        "/plugins/ppt-master/surface", json={**live, "cmd": cmd, "args": args}
    )
    return response.json() if response.status_code == 200 else {"status": response.status_code}


async def answer(client, home, call, reply, result):
    """Return a card's result the way the browser does."""
    now = datetime.now(UTC).isoformat()
    event = {
        "type": "EXTERNAL_EXECUTION_RESULT",
        "id": uuid.uuid4().hex,
        "created_at": now,
        "reply_id": reply,
        "execution_results": [
            {
                "type": "tool_result",
                "id": call.id,
                "name": call.name,
                "output": json.dumps(result, ensure_ascii=False),
                "state": "success",
                "created_at": now,
                "finished_at": now,
            }
        ],
    }
    response = await client.post(
        "/chat/",
        json={"agent_id": home["agent_id"], "session_id": home["session_id"], "input": event},
    )
    response.raise_for_status()


async def workspace(app, home):
    session = await session_of(app, home)
    ws = await app.state.workspaces.get_workspace(
        OWNER, home["agent_id"], home["session_id"], session.config.workspace_id
    )
    return Path(ws.workdir)


async def confirm_plan(app, client, home):
    """Start the offline deck and confirm it on its card."""
    row = await send(client, home, "deck", "演示 ppt-master")
    seen = set()
    call, reply = await parked(app, home, "ppt_master_confirm", seen)
    done = await bridge(
        client,
        scope(home, call, reply),
        "confirm.submit",
        selection={"canvas": "16:9"},
        evidence={"host": "super-agent", "receipt": "dsh-answer/s/c/n"},
    )
    assert done["ok"], done
    await answer(client, home, call, reply, done["data"])
    return row, seen


@pytest.mark.parametrize("from_group", [False, True])
async def test_deck_passes_through_its_cards_and_is_delivered(tmp_path, monkeypatch, from_group):
    prompts = []
    original = demo_model.DemoModel._call_api

    async def spy(self, model_name, messages, **kwargs):
        prompts.append(system_prompt(messages))
        return await original(self, model_name, messages, **kwargs)

    monkeypatch.setattr(demo_model.DemoModel, "_call_api", spy)
    async with running(configured(tmp_path, group_mode="on" if from_group else "off")) as (
        app,
        client,
    ):
        if from_group:
            from test_collaboration import current, post
            from test_groups import key, make
            from test_groups import send as post_message

            g = await make(client, mode="mentions")
            origin = await post_message(client, g, "制作幻灯片")
            item = await post(
                client,
                "/workbench/posts/" + origin["post_id"] + "/assign",
                revision=g["revision"],
                goal="演示 ppt-master",
                member_id=g["members"][0]["id"],
                skill="ppt-master",
            )
            job = await current(client, item["id"], {"running", "queued", "waiting_user"})
            home = {"agent_id": job["agent"], "session_id": job["session"]}
            row = {"id": job["run"]}
        else:
            home = await assistant(client)
            row = await send(client, home, "deck", "演示 ppt-master")
        seen = set()
        plugin = next(iter(app.state.core_runs.plugins.values()))
        ws = await workspace(app, home)
        project = ws / DECK
        call, reply = await parked(app, home, "ppt_master_confirm", seen)
        live = scope(home, call, reply)

        # The skill runs where the session's files are, with what the host supplies.
        view = await bridge(client, live, "confirm.view")
        assert view["ok"], view
        assert view["data"]["host"] == {
            "cover_library": str(plugin.skill_dir / "assets" / "template-covers"),
            "design_version": 3,
            "cwd": str(ws),
            # The skill's own way in: the request on stdin, where its length has no limit.
            "stdin": True,
        }
        assert (project / "fake_state.json").is_file()
        # A draft is as long as what the user typed; it is never cut off by a command line.
        note = "把第 3 页的标题改短。" * 200
        saved = await bridge(
            client, live, "draft.write", kind="confirm", draft={"fields": {"core_message": note}}
        )
        assert (saved["ok"], saved["data"]["version"]) == (True, 1)
        stored = await bridge(client, live, "draft.read", kind="confirm")
        assert stored["data"]["draft"]["fields"]["core_message"] == note
        assert len(list((project / "drafts").iterdir())) == 1
        # A card may only run the commands it was given...
        assert await bridge(client, live, "status") == {"status": 403}
        assert await bridge(client, live, "delivery.publish") == {"status": 403}
        # ...for a project inside the session's workspace...
        refused = await bridge(client, live, "confirm.view", project=str(tmp_path / "away"))
        assert (refused["ok"], refused["error"]["code"]) == (False, "project_outside_workspace")
        assert refused["error"]["status"] == 400
        assert not (tmp_path / "away").exists()
        # ...and only while its own call is the pending one.
        assert await bridge(client, {**live, "call_id": "another-call"}, "confirm.view") == {
            "status": 409
        }
        assert await bridge(client, {**live, "reply_id": "another-reply"}, "confirm.view") == {
            "status": 409
        }
        # The skill, not the browser, judges what is submitted.
        unsigned = await bridge(client, live, "confirm.submit", selection={"canvas": "16:9"})
        assert (unsigned["ok"], unsigned["error"]["code"]) == (False, "rejected")
        assert not (project / "confirm_ui").exists()
        done = await bridge(
            client,
            live,
            "confirm.submit",
            selection={"canvas": "16:9"},
            evidence={"host": "super-agent", "receipt": "dsh-answer/s/c/n"},
        )
        assert done["data"]["status"] == "confirmed"
        # A project confirmed on a card may only export after its final review.
        marker = project / "confirm_ui" / "dsh_project.json"
        assert json.loads(marker.read_text()) == {"version": 2}
        await answer(client, home, call, reply, done["data"])

        call, reply = await parked(app, home, "ppt_master_preview", seen)
        live = scope(home, call, reply)
        listing = await bridge(client, live, "preview.slides", purpose="stage", pages="1-2")
        assert [slide["index"] for slide in listing["data"]["slides"]] == [1, 2, 3]
        page = await bridge(
            client, live, "preview.slide", names=["slide-01.svg"], write=True, max_dimension=1280
        )
        # The bridge supplies the workspace, so the card gets a path it can open.
        assert page["data"]["slides"][0]["cwd"] == str(ws)
        assert page["data"]["slides"][0]["openable"] == f"{DECK}/preview/slide-01.svg"
        await answer(client, home, call, reply, SKIPPED)

        call, reply = await parked(app, home, "ppt_master_preview", seen)
        live = scope(home, call, reply)
        listing = await bridge(client, live, "preview.slides", purpose="final")
        approval = await bridge(
            client,
            live,
            "preview.approve",
            revision=listing["data"]["revision"],
            pages=[1, 2, 3],
            review_id=listing["data"]["review_id"],
            receipt="dsh-answer/s/c/final",
        )
        assert approval["ok"], approval
        await answer(
            client,
            home,
            call,
            reply,
            {
                "status": "reviewed",
                "decision": "approve",
                "purpose": "final",
                "export_allowed": True,
                "revision": listing["data"]["revision"],
            },
        )

        # The export is the model's own tool; the finished deck then opens on a last card.
        call, reply = await parked(app, home, "ppt_master_preview", seen)
        live = scope(home, call, reply)
        deck = project / "exports" / "demo-deck.pptx"
        assert deck.read_bytes().startswith(b"PK")
        assert (await bridge(client, live, "preview.slides", purpose="delivered"))["ok"]
        files = "/plugins/ppt-master/files"
        download = await client.get(files, params={**live, "path": str(deck)})
        assert (download.status_code, download.content) == (200, b"PK\x03\x04offline deck")
        assert download.headers["content-disposition"].endswith(quote(deck.name))
        assert download.headers["x-content-type-options"] == "nosniff"
        relative = await client.get(
            files, params={**live, "path": f"{DECK}/exports/demo-deck.pptx"}
        )
        assert relative.status_code == 200
        for hidden in (
            f"{DECK}/fake_state.json",
            f"{DECK}/preview/slide-01.svg",
            f"{DECK}/exports/../../demo-deck.pptx",
            f"{DECK}/../../outside.pptx",
            str(tmp_path / "outside.pptx"),
            f"{DECK}/.preview/live/notes.txt",
        ):
            assert (await client.get(files, params={**live, "path": hidden})).status_code == 404
        # A page the skill published for looking at downloads too.
        published = project / ".preview" / "live" / "P01.svg"
        published.parent.mkdir(parents=True)
        published.write_text("<svg/>")
        (published.parent / "notes.txt").write_text("not for the card")
        page = await client.get(files, params={**live, "path": f"{DECK}/.preview/live/P01.svg"})
        assert (page.status_code, page.text) == (200, "<svg/>")
        await answer(client, home, call, reply, CLOSED)

        run = await settled(client, row["id"], {"succeeded"})
        assert run["result"]["delivery"] == [f"{DECK}/exports/demo-deck.pptx"]
        assert run["skill_versions"] == {"ppt-master": plugin.digest}

        # An answered call is closed: the bridge only ever serves the call that is pending.
        assert await bridge(client, live, "preview.slides") == {"status": 409}
        assert (await client.get(files, params={**live, "path": str(deck)})).status_code == 409

        # The model was told the plugin exists, then read its skill with the host's note.
        assert "可用的交互式插件：ppt-master" in prompts[0]
        if from_group:
            job = await current(client, item["id"], {"succeeded"})
            body = {
                "action": "publish",
                "version": job["version"],
                "run_id": job["run"],
                "request_id": key(),
                "note": "已确认演示稿",
            }
            url = "/workbench/items/" + item["id"]
            for _ in range(2):
                (await client.patch(url, json=body)).raise_for_status()
            job = await current(client, item["id"], {"succeeded"})
            (receipt,) = job["publications"]
            assert receipt["files"] == run["result"]["files"]
        else:
            assert "用户选定的技能材料" not in prompts[0]
        assert "用户选定的技能材料 skill/ppt-master/SKILL.md" in prompts[-1]
        assert "Super Agent 宿主说明：ppt-master" in prompts[-1]
        assert "ppt_master_dsh_confirm" in prompts[-1]
        session = await session_of(app, home)
        receipts = {
            block.name: json.JSONDecoder().raw_decode(text_of(block))[0]
            for message in session.state.context
            for block in message.get_content_blocks("tool_result")
            if block.name.startswith("ppt_master_")
        }
        assert receipts["ppt_master_status"]["delivery"]["next"] is None
        assert receipts["ppt_master_status"]["resume"] == []
        assert receipts["ppt_master_publish"]["publication"]["filename"] == "demo-deck.pptx"
        assert (
            "ppt_master_preview，purpose 设为 delivered" in receipts["ppt_master_publish"]["next"]
        )
        # Every card receipt the model saw is one of the answers given above.
        looks = [
            json.loads(text_of(block))
            for message in session.state.context
            for block in message.get_content_blocks("tool_result")
            if block.name == "ppt_master_preview"
        ]
        assert [look["status"] for look in looks] == ["skipped", "reviewed", "closed"]


async def test_a_stage_preview_nobody_looks_at_ends_by_itself(tmp_path, monkeypatch):
    monkeypatch.setattr(demo_model, "STAGE_BUDGET", 1)
    async with running(configured(tmp_path)) as (app, client):
        home = await assistant(client)
        row, seen = await confirm_plan(app, client, home)
        call, reply = await parked(app, home, "ppt_master_preview", seen)
        live = scope(home, call, reply)
        # The card opened and rendered its pages: the clock starts from there.
        assert (await bridge(client, live, "preview.slides", purpose="stage"))["ok"]
        assert (await bridge(client, live, "preview.slide", names=["slide-01.svg"]))["ok"]

        # Nothing answers. The next park is the whole-deck review the model opens afterwards.
        review, review_reply = await parked(app, home, "ppt_master_preview", seen)
        assert review.id != call.id
        assert json.loads(review.input)["purpose"] == "final"
        assert review_reply == reply
        [result] = [
            block
            for block in (await session_of(app, home)).state.context
            for block in block.get_content_blocks("tool_result")
            if block.id == call.id
        ]
        assert json.loads(text_of(result)) == {
            "decision": "none",
            "purpose": "stage",
            "export_allowed": False,
            "status": "skipped",
            "reason": "timeout",
            "continue": True,
        }
        events = (await client.get(f"/runs/{row['id']}/events")).json()
        assert [event["detail"] for event in events].count(TIMED_OUT) == 1
        # The review that follows has no clock: only the user ends it.
        current = await followed_by(app, row["id"], review.id)
        assert current["data"]["plugin_wait"] == {
            "call": review.id,
            "budget": None,
            "since": pytest.approx(time.time(), abs=120),
            "held": False,
        }
        # A call the clock answered is closed to its card.
        assert await bridge(client, live, "preview.slides") == {"status": 409}
        assert (await client.post("/plugins/ppt-master/hold", json=live)).status_code == 409


async def test_a_timed_preview_waits_while_its_user_is_still_on_it(tmp_path, monkeypatch):
    monkeypatch.setattr(demo_model, "STAGE_BUDGET", 1)
    async with running(configured(tmp_path)) as (app, client):
        home = await assistant(client)
        row, seen = await confirm_plan(app, client, home)
        call, reply = await parked(app, home, "ppt_master_preview", seen)
        live = scope(home, call, reply)
        assert (await bridge(client, live, "preview.slides", purpose="stage"))["ok"]
        # The user starts writing a request: the budget freezes, even past its last second.
        (await client.post("/plugins/ppt-master/hold", json=live)).raise_for_status()
        # The look had one second; the service allows five more before it ends a wait.
        await asyncio.sleep(8)
        assert [block.id for block in await calls_of(app, home, "ppt_master_preview")] == [call.id]
        current = await app.state.core_runs.store.one(id=row["id"])
        assert current["data"]["plugin_wait"]["held"] is True
        assert current["data"]["plugin_wait"]["call"] == call.id
        # The hold is for this call only, and the card still works.
        assert (await bridge(client, live, "preview.slide", names=["slide-02.svg"]))["ok"]
        await answer(client, home, call, reply, SKIPPED)
        review, _ = await parked(app, home, "ppt_master_preview", seen)
        assert review.id != call.id
        # The hold ended with the call it held.
        current = await followed_by(app, row["id"], review.id)
        assert current["data"]["plugin_wait"] == {
            "call": review.id,
            "budget": None,
            "since": pytest.approx(time.time(), abs=120),
            "held": False,
        }


async def test_a_card_tool_follows_the_session_permission_mode(tmp_path):
    async with running(configured(tmp_path)) as (app, client):
        home = await assistant(client)
        (
            await client.patch(
                "/sessions/" + home["session_id"],
                params={"agent_id": home["agent_id"]},
                json={"permission_mode": "explore"},
            )
        ).raise_for_status()
        row = await send(client, home, "deck", "演示 ppt-master")
        # Read-only work still runs; nothing may open a card or write in this mode.
        run = await settled(client, row["id"], {"succeeded"})
        assert run["result"]["conclusion"] == "演示方案没有得到确认，离线验收到此结束。"
        # The call was refused before any card could open, so nothing reached the skill.
        [refused] = await calls_of(app, home, "ppt_master_confirm", None)
        assert refused.state == ToolCallState.FINISHED
        results = [
            block
            for block in (await session_of(app, home)).state.context
            for block in block.get_content_blocks("tool_result")
            if block.id == refused.id
        ]
        assert [block.state for block in results] == [ToolResultState.DENIED]


async def test_a_parked_card_is_still_there_after_a_restart(tmp_path):
    cfg = configured(tmp_path)
    async with running(cfg) as (app, client):
        home = await assistant(client)
        row = await send(client, home, "deck", "演示 ppt-master")
        call, reply = await parked(app, home, "ppt_master_confirm", set())
        live = scope(home, call, reply)
        await settled(client, row["id"], {"waiting_user"})
    async with running(cfg) as (app, client):
        # The parked call and its run both come back: the card is answered on the new process.
        current = await settled(client, row["id"], {"waiting_user"})
        assert current["reason"] == "approval"
        assert (await bridge(client, live, "confirm.view"))["ok"]
        done = await bridge(
            client,
            live,
            "confirm.submit",
            selection={"canvas": "16:9"},
            evidence={"host": "super-agent", "receipt": "dsh-answer/s/c/n"},
        )
        await answer(client, home, call, reply, done["data"])
        look, _ = await parked(app, home, "ppt_master_preview", {call.id})
        assert json.loads(look.input)["purpose"] == "stage"


async def test_launcher_pins_plugin_and_preselects_the_confirm_card(tmp_path):
    cfg = configured(tmp_path)
    root = cfg.plugins["ppt-master"].skill_dir
    library = root / "templates/styles"
    spec = library / "operating-review/templates/design_spec.md"
    spec.parent.mkdir(parents=True)
    spec.write_text("---\nkind: style\nstyle_id: operating-review\n---\n# Method")
    (library / "styles_index.json").write_text('{"operating-review": {}}')
    covers = root / "assets/template-covers/style"
    covers.mkdir()
    (covers / "posters.json").write_text('{"operating-review": {"label": "经营复盘"}}')
    async with running(cfg) as (app, client):
        home = await assistant(client)
        styles = (await client.get("/plugins/ppt-master/styles")).raise_for_status().json()
        assert styles == [{"id": "operating-review", "label": "经营复盘"}]
        body = {
            "session_id": home["session_id"],
            "request_id": "launcher",
            "text": "演示 ppt-master",
        }
        assert (
            await client.post("/assistant/messages", json={**body, "ppt_template": "gone"})
        ).status_code == 422
        run = (
            (
                await client.post(
                    "/assistant/messages", json={**body, "ppt_template": styles[0]["id"]}
                )
            )
            .raise_for_status()
            .json()
        )
        assert list(run["skill_versions"]) == ["ppt-master"]
        call, reply = await parked(app, home, "ppt_master_confirm", set())
        view = await bridge(client, scope(home, call, reply), "confirm.view")
        template = view["data"]["model"]["template"]
        assert template["mode"] == "templates"
        assert template["preselected_keys"] == ["library:style:operating-review"]


async def test_naming_the_plugin_in_a_message_selects_its_skill(tmp_path, monkeypatch):
    prompts = []
    original = demo_model.DemoModel._call_api

    async def spy(self, model_name, messages, **kwargs):
        prompts.append(system_prompt(messages))
        return await original(self, model_name, messages, **kwargs)

    monkeypatch.setattr(demo_model.DemoModel, "_call_api", spy)
    async with running(configured(tmp_path)) as (app, client):
        home = await assistant(client)
        plugin = next(iter(app.state.core_runs.plugins.values()))
        row = await send(client, home, "named", "使用 ppt-master 做一份季度复盘")
        run = (await client.get("/runs/" + row["id"])).raise_for_status().json()
        assert run["skill_versions"] == {"ppt-master": plugin.digest}
        await settled(client, row["id"], {"succeeded"})
        assert "用户选定的技能材料 skill/ppt-master/SKILL.md" in prompts[0]
        assert "Super Agent 宿主说明：ppt-master" in prompts[0]
        # The skill's other files are readable as material, straight from where it is installed.
        core = app.state.core_runs
        ws = await app.state.workspaces.get_workspace(
            OWNER,
            home["agent_id"],
            home["session_id"],
            (await session_of(app, home)).config.workspace_id,
        )
        tools = RunTools(await core.store.one(id=row["id"]), core, ws)
        playbook = tools.source_text("skill/ppt-master/references/host-playbooks.md")
        assert playbook.startswith("# Host playbook")
        with pytest.raises(ValueError):
            tools.source_text("skill/ppt-master/../../../etc/hosts")


async def test_registration_is_checked_and_advertised(tmp_path):
    skill = install(tmp_path)
    python = Path(sys.executable)
    with pytest.raises(ValueError, match="未知的交互式插件"):
        load_plugins(
            Settings(
                data_dir=tmp_path, plugins={"other": PluginSettings(skill_dir=skill, python=python)}
            )
        )
    with pytest.raises(ValueError, match="无法读取"):
        load_plugins(
            Settings(
                data_dir=tmp_path,
                plugins={"ppt-master": PluginSettings(skill_dir=tmp_path / "gone", python=python)},
            )
        )
    with pytest.raises(ValueError, match="本地工作区"):
        load_plugins(
            Settings(
                data_dir=tmp_path,
                workspace="docker",
                plugins={"ppt-master": PluginSettings(skill_dir=skill, python=python)},
            )
        )
    assert load_plugins(Settings(data_dir=tmp_path)) == {}
    async with running(configured(tmp_path)) as (_, client):
        schema = (await client.get("/openapi.json")).json()
        assert schema["x-harness"]["plugins"] == ["ppt-master"]
        assert "/plugins/{plugin_id}/surface" in schema["paths"]


async def test_catalog_keeps_local_identity_and_filters_before_pagination(tmp_path, monkeypatch):
    from super_agent.plugin_host import BridgeError, Plugin
    from super_agent.ppt_catalog import PptSelection

    cfg = configured(tmp_path)
    plugin = load_plugins(cfg)["ppt-master"]
    root = plugin.skill_dir
    for local in (False, True):
        layer = root / "templates" / ("local/brands" if local else "brands")
        folder = layer / "shared/templates"
        folder.mkdir(parents=True)
        (layer / "brands_index.json").write_text('{"shared": {}}')
        spec = "---\nkind: brand\nbrand_id: shared\n---\n"
        source = "Bundled original logo" if local else "Every value here is an approximation"
        (folder / "design_spec.md").write_text(spec + f"| Sources | {source} |")
    key, local_key = "library:brand:shared", "library:local:brand:shared"
    lib = plugin.catalog()
    assert key in lib.excluded and local_key in lib.items
    assert not plugin.accepts(PptSelection(template_keys=[key]))
    assert plugin.accepts(PptSelection(template_keys=[local_key]))
    assert lib.items[local_key]["cover"] is None
    with pytest.raises(BridgeError, match="下架"):
        await plugin.surface(
            None,
            "confirm.submit",
            {"stage": 1, "selection": {"template": {"mode": "templates", "selection_keys": [key]}}},
        )

    async def page(self, ws, command, args):
        rows = [{"key": k} for k in [key, local_key, "explicit:digest:brand"]]
        start = args["offset"]
        return {"items": rows[start : start + args["limit"]], "total": len(rows)}

    monkeypatch.setattr(Plugin, "surface", page)
    result = await plugin.surface(None, "catalog.covers", {"kind": "all", "offset": 1, "limit": 1})
    assert result["total"] == 2 and result["items"] == [{"key": "explicit:digest:brand"}]


async def test_template_preview_uses_ordered_originals_and_template_owned_art(tmp_path):
    cfg = configured(tmp_path)
    root = load_plugins(cfg)["ppt-master"].skill_dir / "templates/decks"
    folder = root / "sample/templates"
    folder.mkdir(parents=True)
    (root / "decks_index.json").write_text('{"sample": {}}')
    (folder / "design_spec.md").write_text(
        "---\nkind: deck\ndeck_id: sample\ncanvas_width: 800\ncanvas_height: 600\n---"
    )
    art = folder.parent / "images"
    art.mkdir()
    (art / "logo.png").write_bytes(b"logo")
    (root / "other.png").write_bytes(b"unrelated")
    source = (
        '<svg xmlns="http://www.w3.org/2000/svg"><text>{{TITLE}} {{KPI_2}}</text>'
        '<image href="../images/logo.png"/><image href="../../other.png"/></svg>'
    )
    (folder / "2_cover.svg").write_text(source)
    (folder / "10_next.svg").write_text(source.replace("{{TITLE}}", "{{PAGE_NUM}}"))
    async with running(cfg) as (_, client):
        library = (await client.get("/plugins/ppt-master/catalog")).raise_for_status().json()
        item = next(e for e in library if e["key"] == "library:deck:sample")
        assert item["page_ratio"] == 4 / 3
        first, second = item["pages"]
        res = (await client.get(first)).raise_for_status()
        assert res.headers["content-type"] == "image/svg+xml"
        assert "sample 86%" in res.text and "data:image/png;base64,bG9nbw==" in res.text
        assert "other.png" not in res.text and "dW5yZWxhdGVk" not in res.text
        assert "2 86%" in (await client.get(second)).raise_for_status().text
        assert (await client.get(first.replace("page-1", "page-3"))).status_code == 404
    assert (folder / "2_cover.svg").read_text() == source


async def test_project_templates_are_single_select_across_kinds(tmp_path):
    from pydantic import ValidationError

    from super_agent.plugin_host import BridgeError
    from super_agent.ppt_catalog import PptSelection

    plugin = load_plugins(configured(tmp_path))["ppt-master"]
    keys = ["library:deck:中国电信", "library:layout:presentation_core"]
    with pytest.raises(ValidationError):
        PptSelection(template_keys=keys)
    assert PptSelection(template_keys=keys[:1], visual_style="ink-wash").visual_style == "ink-wash"
    with pytest.raises(BridgeError, match="只能选择一个"):
        await plugin.surface(
            None,
            "confirm.submit",
            {"stage": 1, "selection": {"template": {"mode": "templates", "selection_keys": keys}}},
        )
    template = {"preselected_keys": keys, "mode": "templates"}
    plugin.decorate("confirm.view", {"stage": 1, "model": {"template": template}}, None)
    assert template["mode"] == "templates" and template["preselected_keys"] == []


async def test_catalog_lists_populated_samples_and_preserves_local_namesakes(tmp_path):
    from xml.etree import ElementTree as ET

    from super_agent.ppt_catalog import SAMPLE_ROOT

    cfg = configured(tmp_path)
    plugin = load_plugins(cfg)["ppt-master"]
    root = plugin.skill_dir / "templates"
    for layer in (root, root / "local"):
        layouts = layer / "layouts"
        names = ["editorial_bleed", "presentation_core"]
        for name in names:
            folder = layouts / name / "templates"
            folder.mkdir(parents=True)
            (folder / "design_spec.md").write_text(f"---\nkind: layout\nlayout_id: {name}\n---")
            (folder / "07_blank.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
            (folder / "01_title_slide.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" data-pptx-layout="title_slide">'
                "<text>{{TITLE}}</text></svg>"
            )
        (layouts / "layouts_index.json").write_text(json.dumps({name: {} for name in names}))
    for kind in ("style", "brand"):
        layer = root / (kind + "s")
        names = [path.stem for path in (SAMPLE_ROOT / kind).glob("*.svg")]
        for name in names:
            folder = layer / name / "templates"
            folder.mkdir(parents=True)
            (folder / "design_spec.md").write_text(f"---\nkind: {kind}\n{kind}_id: {name}\n---")
        (layer / f"{kind}s_index.json").write_text(json.dumps({name: {} for name in names}))
    async with running(cfg) as (_, client):
        items = (await client.get("/plugins/ppt-master/catalog")).raise_for_status().json()
        by_key = {item["key"]: item for item in items}
        assert "library:layout:editorial_bleed" not in by_key
        assert "library:local:layout:editorial_bleed" in by_key
        layout = by_key["library:layout:presentation_core"]
        [sample] = layout["pages"]
        assert "门店补货试点进展" in (await client.get(sample)).raise_for_status().text
        assert len(by_key["library:local:layout:presentation_core"]["pages"]) == 2
        examples = [item for item in items if item["kind"] in ("brand", "style")]
        assert len(examples) == 22
        for item in examples:
            [url] = item["pages"]
            response = (await client.get(url)).raise_for_status()
            assert response.headers["content-type"].startswith("image/svg+xml")
            svg = ET.fromstring(response.content)
            assert svg.get("viewBox") == "0 0 1280 720"
            assert "{{" not in response.text and "样张" in response.text
        featured = {"items": [{"key": layout["key"]}]}
        plugin.decorate("catalog.covers", featured, None)
        assert featured["items"][0]["pages"] == [sample]


async def test_local_theme_replaces_preset_and_renders_per_page_copy(tmp_path):
    cfg = configured(tmp_path)
    plugin = load_plugins(cfg)["ppt-master"]
    root = plugin.skill_dir / "templates"
    brands = root / "brands"
    folder = brands / "google/templates"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "design_spec.md").write_text("---\nkind: brand\nbrand_id: google\n---")
    (brands / "brands_index.json").write_text('{"google": {}}')
    decks = root / "local/decks"
    folder = decks / "brand-google/templates"
    folder.mkdir(parents=True)
    (decks / "decks_index.json").write_text('{"brand-google": {}}')
    (folder / "design_spec.md").write_text("---\nkind: deck\ndeck_id: brand-google\n---")
    examples = {}
    for i in range(1, 6):
        name = f"0{i}_slide.svg"
        examples[name] = {"TITLE": f"第 {i} 页", "TEXT_02": "A & B"}
        (folder / name).write_text(
            '<svg xmlns="http://www.w3.org/2000/svg"><text>{{TITLE}} {{TEXT_02}}</text></svg>'
        )
    manifest = folder.parent / "super_agent.json"
    manifest.write_text(
        json.dumps(
            {
                "provider": "super-agent",
                "label": "Google",
                "series": "brandTheme",
                "examples": examples,
            }
        )
    )
    key = "library:local:deck:brand-google"
    async with running(cfg) as (_, client):
        items = (await client.get("/plugins/ppt-master/catalog")).raise_for_status().json()
        by_key = {item["key"]: item for item in items}
        assert "library:brand:google" not in by_key
        assert by_key[key]["series"] == "brandTheme"
        assert len(by_key[key]["pages"]) == 5
        for i, url in enumerate(by_key[key]["pages"], 1):
            response = (await client.get(url)).raise_for_status()
            assert f"第 {i} 页 A &amp; B" in response.text
    (folder / "06_unfinished.svg").write_text("<svg/>")
    library = plugin.catalog()
    assert key in library.excluded and "library:brand:google" in library.items


def test_template_plan_negotiation_and_rollback(tmp_path, monkeypatch):
    from super_agent.ppt_master import PptMaster

    plugin = PptMaster(tmp_path, tmp_path / "python")
    request = {"design_version": 4, "template_plan_v1": True}
    monkeypatch.setenv("PPT_MASTER_TEMPLATE_PLAN", "1")
    assert plugin.prepare(request)["design_version"] == 3
    capability = tmp_path / "scripts/surface/template_plan.py"
    capability.parent.mkdir(parents=True)
    capability.touch()
    assert plugin.prepare({"design_version": 3})["design_version"] == 3
    assert plugin.prepare(request)["template_plan_new"] is True
    monkeypatch.setenv("PPT_MASTER_TEMPLATE_PLAN", "0")
    rolled_back = plugin.prepare({**request, "template_plan_new": True})
    assert rolled_back["template_plan_new"] is False
    assert rolled_back["design_version"] == 4 and rolled_back["template_plan_v1"]
