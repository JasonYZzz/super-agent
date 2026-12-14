"""The context engine inside real sessions: what each request was sent, and what a run reported."""

import asyncio
import json
import re
import time
from pathlib import Path

import pytest
from agentscope.message import TextBlock
from agentscope.model import ChatResponse, ChatUsage, FinishedReason, ModelCard
from sqlalchemy import update
from test_core_runs import answer, assistant, details, invoke, offered, receipts, send, wait
from test_service import running

from super_agent import context_engine
from super_agent.context_meter import CALIBRATION, _card
from super_agent.context_window import CUT_MARK
from super_agent.demo_model import DemoModel
from super_agent.identity import owner_id
from super_agent.policy import join_segments
from super_agent.records import context_checkpoints
from super_agent.settings import Settings

ORIGINAL = DemoModel._call_api
OWNER = owner_id("local", "development", "operator")
CONSTRAINT = "硬约束：文件必须命名为 report-final.md"
GOAL = CONSTRAINT + "。分步记录，最后把文件写到工作区。"
SUMMARY = "<system-info>Here is a summary"
COMPRESSED = "上下文已压缩：检查点"


@pytest.fixture(autouse=True)
def uncalibrated():
    """What a provider charged for one test's requests says nothing about the next test's."""
    _card.cache_clear()  # Each test may replace the demo card's output size.
    CALIBRATION.factors.clear()
    yield
    _card.cache_clear()  # Each test may replace the demo card's output size.
    CALIBRATION.factors.clear()


def window_of(monkeypatch, window, output=256):
    """Give the offline model a window of its own, so the engine has something to keep."""

    def cards(cls, custom_yaml_dir=None):
        return [
            ModelCard(
                name="demo",
                label="offline",
                status="active",
                model_class=cls.type,
                context_size=window,
                output_size=output,
                input_types=["text/plain", "image/*"],
                parameter_schema=cls.Parameters.model_json_schema(),
                parameters_overrides={},
            )
        ]

    monkeypatch.setattr(DemoModel, "list_models", classmethod(cards))


def structured(kwargs):
    """Whether a request asks the model for structured output: a summary, or a session's title."""
    return any(
        tool.get("function", {}).get("name") == "generate_structured_output"
        for tool in kwargs.get("tools") or []
    )


def text_of(output):
    if isinstance(output, str):
        return output
    return "".join(part.text for part in output)


def shape(messages):
    """What a request carried: its size, its user turns, its summaries, its shortened results."""
    users = [m.get_text_content() for m in messages if m.role == "user"]
    system = "\n".join(block.text for block in messages[0].get_content_blocks("text"))
    return {
        "chars": sum(
            len(text_of(b.output)) if hasattr(b, "output") else len(getattr(b, "text", "") or "")
            for m in messages
            for b in m.get_content_blocks()
        ),
        "turns": [text for text in users if not text.startswith("<")],
        "summaries": sum(text.startswith(SUMMARY) for text in users),
        "cut": sum(
            CUT_MARK in text_of(b.output)
            for m in messages
            for b in m.get_content_blocks("tool_result")
        ),
        "results": sum(len(m.get_content_blocks("tool_result")) for m in messages),
        "plugin": sum(
            b.name.startswith("ppt_master_")
            for m in messages
            for b in m.get_content_blocks("tool_result")
        ),
        "deck": [line for line in system.splitlines() if line.startswith("ppt-master 项目")],
    }


def too_large():
    return RuntimeError("Error code: 400 - {'error': {'code': 'context_length_exceeded'}}")


class Worker:
    """A model that runs so many shell calls with long outputs, then writes the named file.

    Asked for text with no tools, as a step limit does before it closes a reply, it says where
    it is. ``refuse`` is a provider stricter than the estimate: it raises for a request it
    dislikes.
    """

    def __init__(self, calls, workdir, *, size=2500, parallel=2, realistic=False):
        self.left, self.workdir, self.size, self.parallel = calls, workdir, size, parallel
        self.realistic, self.seen, self.refuse = realistic, [], None

    def install(self, monkeypatch):
        async def call(model, model_name, messages, **kwargs):
            return await self.reply(model, model_name, messages, **kwargs)

        monkeypatch.setattr(DemoModel, "_call_api", call)

    async def reply(self, model, model_name, messages, **kwargs):
        if structured(kwargs):
            return await ORIGINAL(model, model_name, messages, **kwargs)
        self.seen.append(shape(messages))
        if self.refuse:
            self.refuse(len(self.seen) - 1, self.seen[-1])
        wrote = any(b.name == "Write" and b.state == "success" for b in receipts(messages))
        finished = not self.left and wrote
        if getattr(kwargs.get("tool_choice"), "mode", None) == "none" or finished:
            content = [TextBlock(text="全部完成。" if finished else "还没做完，先让出一步。")]
        elif self.left:
            content = [
                invoke("Bash", command=f"python3 -c \"print('x' * {self.size})\"  # {n}")
                for n in range(self.left - min(self.parallel, self.left), self.left)
            ]
            self.left -= len(content)
        else:
            content = [invoke("Write", file_path=self.workdir + "/report-final.md", content="done")]
        if not self.realistic:
            return answer(*content)
        return ChatResponse(
            content=content,
            is_last=True,
            usage=model._usage(offered(kwargs), messages, content[0]),
        )


async def ready(client, **parameters):
    home = await assistant(client, **parameters)
    (
        await client.patch(
            "/sessions/" + home["session_id"],
            params={"agent_id": home["agent_id"]},
            json={"permission_mode": "bypass"},
        )
    ).raise_for_status()
    return home


async def workdir_of(client, home):
    return (await client.get("/workspace/status", params=home)).raise_for_status().json()["workdir"]


async def context_report(client, rid):
    return (await client.get(f"/runs/{rid}/context")).raise_for_status().json()


async def record_of(app, home):
    session = await app.state.storage.get_session(OWNER, home["agent_id"], home["session_id"])
    return session.state.context


def compacted(record):
    return [
        text_of(b.output)
        for m in record
        for b in m.get_content_blocks("tool_result")
        if CUT_MARK in text_of(b.output)
    ]


def committed(report):
    return [c for c in report["checkpoints"] if c["status"] == "committed"]


async def test_a_long_task_with_a_roomy_window_is_neither_capped_nor_cut(tmp_path, monkeypatch):
    """Eighteen replies past the old budgets, every request carrying the whole record."""
    window_of(monkeypatch, 400_000)
    calls, steps = 72, 4
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        home = await ready(client, usage="realistic")
        workdir = await workdir_of(client, home)
        # Four tool rounds to a reply, as a small step limit gives: 18 replies for 72 rounds.
        record = await app.state.storage.get_agent(OWNER, home["agent_id"])
        record.data.chat_config.react_config.max_iters = steps
        await app.state.storage.upsert_agent(OWNER, record)
        worker = Worker(calls, workdir, size=6000, parallel=1, realistic=True)
        worker.install(monkeypatch)
        row = await send(client, home, "long", GOAL)
        done = await wait(client, row["id"], {"succeeded"}, timeout=180)
        report = await context_report(client, row["id"])
        trail = await details(client, row["id"])

    assert done["state"] == "succeeded" and done["round"] == calls // steps + 1 == 19
    assert (Path(workdir) / "report-final.md").read_text() == "done"
    assert done["policy"] == "autonomous" and done["limits"] == {"rounds": None, "tokens": None}
    # Past the old 16 replies and 600,000 weighted tokens without a pause or an added budget.
    assert (done["usage"]["tool_calls"], done["usage"]["model_calls"]) == (calls + 1, 92)
    assert done["tokens"] > 600_000
    assert not [d for d in trail if "预算" in d or COMPRESSED in d]
    assert sum("次续跑以完成交付" in d for d in trail) == 18
    # Each request carried every result so far: nothing was shortened, none was summarized.
    seen = worker.seen
    assert [s["results"] for s in seen] == [
        steps * (i // (steps + 1)) + i % (steps + 1) for i in range(91)
    ] + [calls + 1]
    assert not any(s["cut"] or s["summaries"] for s in seen)
    assert all(s["turns"] == [GOAL] for s in seen)
    latest = report["latest"]
    assert (latest["covered"], latest["trimmed"], latest["generation"]) == (0, 0, 0)
    assert latest["route"]["window"] == 400_000 and latest["factor"] < 1.1
    assert not report["checkpoints"] and report["error"] is None


async def test_pressure_cuts_old_results_first_and_keeps_the_users_words(tmp_path, monkeypatch):
    """Long results are cut down before anything is summarized; the user's words never leave."""
    window_of(monkeypatch, 24_000)
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        home = await ready(client)
        workdir = await workdir_of(client, home)
        worker = Worker(40, workdir)
        worker.install(monkeypatch)
        row = await send(client, home, "pressure", GOAL)
        done = await wait(client, row["id"], {"succeeded"}, timeout=180)
        report = await context_report(client, row["id"])
        trail = await details(client, row["id"])
        saved = compacted(await record_of(app, home))
        # The report lists a session's latest checkpoints; the chain is read in full here.
        report["checkpoints"] = await app.state.core_runs.context.history(
            OWNER, home["session_id"], limit=50
        )

    seen = worker.seen
    assert done["state"] == "succeeded" and done["round"] == 1
    assert (Path(workdir) / "report-final.md").read_text() == "done"
    assert len(seen) == 22
    # Every single request showed the user's turn once: word for word, never twice.
    assert all(s["turns"] == [GOAL] for s in seen)
    # Results were being cut down before the first summary was asked for.
    first = next(i for i, s in enumerate(seen) if s["summaries"])
    assert seen[first - 1]["cut"] >= 2 and not any(s["summaries"] for s in seen[:first])
    # The window stayed a fraction of the record it was built from: 40 results of 2500 characters.
    assert max(s["chars"] for s in seen) < 45_000 < 40 * 2500
    checkpoints = committed(report)  # newest first
    assert [c["generation"] for c in checkpoints] == list(range(len(checkpoints), 0, -1))
    assert [c["parent"] for c in checkpoints[:-1]] == [c["generation"] for c in checkpoints[1:]]
    assert checkpoints[-1]["parent"] is None
    assert checkpoints[-1]["route"] == "harness_demo_model/demo" and checkpoints[-1]["blocks"] > 0
    assert [
        int(d.split("检查点 ")[1].split("，")[0]) for d in trail if d.startswith(COMPRESSED)
    ] == [c["generation"] for c in checkpoints][::-1]
    # The report holds numbers and metadata only: no summary, no user text.
    assert "summary" not in checkpoints[0] and CONSTRAINT not in json.dumps(
        report, ensure_ascii=False
    )
    latest = report["latest"]
    assert latest["generation"] == checkpoints[0]["generation"] and latest["covered"] > 0
    assert set(latest["zones"]) == {"Z0", "Z1", "Z2", "Z3", "Z4", "Z5", "Z6"}
    assert latest["input_tokens"] <= latest["route"]["cap"] == 24_000 - 256 - 1200
    # What a summary covered is shortened in the record too, each pointing at its whole text.
    keys = re.findall(r"observation/[0-9a-f]{64}", "".join(saved))
    assert len(saved) >= 2 and len(keys) == len(saved)


async def test_a_committed_checkpoint_is_reused_after_a_restart_and_its_receipts_stay_readable(
    tmp_path, monkeypatch
):
    """A committed summary survives a restart; what it covered can still be read back in full."""
    window_of(monkeypatch, 24_000)
    cfg = Settings(data_dir=tmp_path)
    order, read = [], []

    async with running(cfg) as (app, client):
        home = await ready(client)
        worker = Worker(36, await workdir_of(client, home))
        worker.install(monkeypatch)
        row = await send(client, home, "first", GOAL)
        done = await wait(client, row["id"], {"succeeded"}, timeout=180)
        assert done["state"] == "succeeded"
        first = await context_report(client, row["id"])
        saved = compacted(await record_of(app, home))
        key = re.search(r"observation/([0-9a-f]{64})", saved[-1])[1]
        history = app.state.core_runs.context.history
        kept = [
            c["generation"]
            for c in await history(OWNER, home["session_id"], 50)
            if c["status"] == "committed"
        ]
        assert len(kept) >= 2
        # A summary a crashed process never finished stays behind as a candidate.
        await app.state.core_runs.context.open(
            {
                "owner": OWNER,
                "session": home["session_id"],
                "revision": "0" * 32,
                "cursor": 1,
                "cursor_id": "abandoned",
                "messages": [],
                "blocks": 1,
                "route": "harness_demo_model/demo",
                "policy_version": 1,
                "tools": "",
                "skills": "",
                "summary": "",
                "estimates": {},
                "status": "candidate",
                "created": time.time() - 700,
            }
        )

    async def reader(model, model_name, messages, **kwargs):
        if structured(kwargs):
            return await ORIGINAL(model, model_name, messages, **kwargs)
        order.append("request")
        seen.append(shape(messages))
        if len(order) > 1:
            read.extend(text_of(b.output) for b in receipts(messages) if b.name == "read_source")
            return answer(TextBlock(text="已读回。"))
        return answer(invoke("read_source", source=f"observation/{key}"))

    seen = []
    monkeypatch.setattr(DemoModel, "_call_api", reader)
    summarize = context_engine.ContextEngine.summarize

    async def spy(self, *args, **kwargs):
        order.append("summary")
        return await summarize(self, *args, **kwargs)

    monkeypatch.setattr(context_engine.ContextEngine, "summarize", spy)
    async with running(cfg) as (app, client):
        home = {"agent_id": home["agent_id"], "session_id": home["session_id"]}
        row = await send(client, home, "second", "把最早那条被压缩的回执读回来。")
        done = await wait(client, row["id"], {"succeeded"}, timeout=120)
        report = await context_report(client, row["id"])
        turns = [m.get_text_content() for m in await record_of(app, home) if m.role == "user"]
        rows = await app.state.core_runs.context.history(OWNER, home["session_id"], 50)

    assert done["state"] == "succeeded" and done["round"] == 1
    # The first request of the new run went out behind the stored summary, before any new one.
    assert order[0] == "request" and seen[0]["summaries"] == 1
    assert seen[0]["turns"] == [GOAL, "把最早那条被压缩的回执读回来。"]
    assert report["latest"]["generation"] == committed(first)[0]["generation"]
    # The abandoned candidate was closed at startup and nothing ever relied on it.
    assert [c["generation"] for c in rows if c["status"] == "committed"] == kept
    assert [c["status"] for c in rows if c["cursor_id"] == "abandoned"] == ["failed"]
    # The whole text is still there, by digest, in a later run of the same session.
    assert len(read) == 1 and read[0].strip() == "x" * 2500
    assert turns == [GOAL, "把最早那条被压缩的回执读回来。"]


async def test_a_turn_sent_while_a_summary_is_written_is_refused_then_delivered_once(
    tmp_path, monkeypatch
):
    """Nothing joins a record while its reply owns the session; a refused turn can be sent again."""
    window_of(monkeypatch, 24_000)
    started, release = asyncio.Event(), asyncio.Event()
    structured_output = DemoModel.generate_structured_output

    async def slow(self, messages, structured_model, **kwargs):
        if messages[0].get_text_content() == context_engine.SUMMARY_ROLE and not started.is_set():
            started.set()
            await release.wait()
        return await structured_output(self, messages, structured_model, **kwargs)

    monkeypatch.setattr(DemoModel, "generate_structured_output", slow)
    note = "补充：再检查一遍文件名。"
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        home = await ready(client)
        worker = Worker(40, await workdir_of(client, home))
        worker.install(monkeypatch)
        row = await send(client, home, "first", GOAL)
        await asyncio.wait_for(started.wait(), 90)
        refused = await client.post(
            "/assistant/messages",
            json={"session_id": home["session_id"], "request_id": "meanwhile", "text": note},
        )
        assert (refused.status_code, refused.json()["detail"]) == (
            409,
            "此会话还有未结束的回复",
        )
        release.set()
        done = await wait(client, row["id"], {"succeeded"}, timeout=180)
        later = Worker(0, "")
        later.install(monkeypatch)
        row = await send(client, home, "again", note)
        again = await wait(client, row["id"], {"succeeded"}, timeout=120)
        turns = [m.get_text_content() for m in await record_of(app, home) if m.role == "user"]

    assert done["state"] == "succeeded" and again["state"] == "succeeded"
    assert any(s["summaries"] for s in worker.seen)
    assert later.seen[0]["turns"] == turns == [GOAL, note] and later.seen[0]["summaries"] == 1


async def test_a_summary_whose_record_moved_meanwhile_is_not_relied_on(tmp_path, monkeypatch):
    """A summary is kept only if the record it covered stood still while it was written."""
    window_of(monkeypatch, 24_000)
    stamps = iter(range(10_000))
    # What the engine reads of the covered record before and after the summary never agrees.
    monkeypatch.setattr(
        context_engine, "context_prefix", lambda agent, count: str(next(stamps) % 2)
    )
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        home = await ready(client)
        worker = Worker(40, await workdir_of(client, home))
        worker.install(monkeypatch)
        row = await send(client, home, "moving", GOAL)
        done = await wait(client, row["id"], {"succeeded"}, timeout=180)
        report = await context_report(client, row["id"])
        trail = await details(client, row["id"])
        saved = compacted(await record_of(app, home))

    assert done["state"] == "succeeded"
    assert report["checkpoints"] and not committed(report)
    assert {c["status"] for c in report["checkpoints"]} == {"failed"}
    # Nothing relied on a summary: every request was built from the record, cut down only.
    assert not any(s["summaries"] for s in worker.seen) and COMPRESSED not in "".join(trail)
    assert all(s["turns"] == [GOAL] for s in worker.seen)
    assert not saved


async def test_a_refused_request_is_sent_once_more_and_smaller(tmp_path, monkeypatch):
    """The provider is the last judge of size: a refusal gets one smaller retry, never a loop."""
    window_of(monkeypatch, 24_000)
    async with running(Settings(data_dir=tmp_path)) as (_, client):
        home = await ready(client)
        worker = Worker(30, await workdir_of(client, home))
        refused = []

        def strict(index, current):
            if current["chars"] > 19_000:
                refused.append(index)
                raise too_large()

        worker.refuse = strict
        worker.install(monkeypatch)
        row = await send(client, home, "strict", GOAL)
        done = await wait(client, row["id"], {"succeeded"}, timeout=180)
        report = await context_report(client, row["id"])
        trail = await details(client, row["id"])

    seen = worker.seen
    assert (
        refused
        and done["state"] == "succeeded"
        and (Path(worker.workdir) / "report-final.md").is_file()
    )
    # Each retry was smaller than what was refused, and no request was refused twice in a row.
    assert all(seen[i + 1]["chars"] < seen[i]["chars"] for i in refused)
    assert not set(refused) & {i + 1 for i in refused}
    assert all(s["turns"] == [GOAL] for s in seen)
    assert report["error"]["kind"] == "overflow" and report["error"]["round"] == done["round"]
    assert report["latest"]["factor"] > 1  # the estimate now charges what the provider did
    assert trail.count("模型因超出上下文窗口拒绝了本次请求，已缩小后重试") == len(refused)
    assert report["error"]["cap"] == 24_000 - 256 - 1200


async def test_a_request_refused_again_once_shrunk_fails_with_the_reason(tmp_path, monkeypatch):
    window_of(monkeypatch, 24_000)
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        home = await ready(client)
        worker = Worker(30, await workdir_of(client, home))
        refused = []

        def strict(index, current):
            if index >= 8 and len(refused) < 2:
                refused.append(current["chars"])
                raise too_large()

        worker.refuse = strict
        worker.install(monkeypatch)
        row = await send(client, home, "narrower", GOAL)
        done = await wait(client, row["id"], {"failed"}, timeout=120)
        report = await context_report(client, row["id"])
        trail = await details(client, row["id"])
        turns = [m.get_text_content() for m in await record_of(app, home) if m.role == "user"]

    # One retry, smaller; then the refusal is reported rather than sent a third time.
    assert len(worker.seen) == 10 and refused[1] < refused[0]
    assert "模型拒绝了超出上下文窗口的请求" in done["detail"] and done["result"] is None
    assert report["error"]["kind"] == "overflow"
    assert [d for d in trail if d.startswith("模型因超出上下文窗口")][-1].endswith("拒绝了本次请求")
    # The user's turn is in the record once, as it was sent, for the next attempt.
    assert turns == [GOAL] and all(s["turns"] == [GOAL] for s in worker.seen)


async def test_an_account_out_of_credit_fails_at_once_without_a_retry(tmp_path, monkeypatch):
    seen = []

    async def model(self, model_name, messages, **kwargs):
        seen.append(shape(messages))
        raise RuntimeError("Error code: 429 - You exceeded your current quota, check your plan")

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path)) as (_, client):
        home = await assistant(client)
        row = await send(client, home, "quota", "生成回答")
        done = await wait(client, row["id"], {"failed"}, timeout=60)
        report = await context_report(client, row["id"])
        trail = await details(client, row["id"])

    assert "账户额度或余额不足" in done["detail"] and len(seen) == 1
    assert report["error"]["kind"] == "quota" and report["error"]["input_tokens"] > 0
    assert "模型服务商的账户额度或余额不足" in trail


async def test_cancelling_while_a_summary_is_written_leaves_no_checkpoint(tmp_path, monkeypatch):
    window_of(monkeypatch, 24_000)
    started = asyncio.Event()
    structured_output = DemoModel.generate_structured_output

    async def stuck(self, messages, structured_model, **kwargs):
        if messages[0].get_text_content() == context_engine.SUMMARY_ROLE:
            started.set()
            await asyncio.sleep(60)
        return await structured_output(self, messages, structured_model, **kwargs)

    monkeypatch.setattr(DemoModel, "generate_structured_output", stuck)
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        home = await ready(client)
        worker = Worker(40, await workdir_of(client, home))
        worker.install(monkeypatch)
        row = await send(client, home, "cancel", GOAL)
        await asyncio.wait_for(started.wait(), 90)
        current = (await client.get("/runs/" + row["id"])).raise_for_status().json()
        (
            await client.post(
                f"/runs/{row['id']}/cancel",
                json={"request_id": "stop", "version": current["version"]},
            )
        ).raise_for_status()
        canceled = await wait(client, row["id"], {"canceled"}, timeout=60)
        report = await context_report(client, row["id"])
        assert await app.state.core_runs.context.latest(OWNER, home["session_id"]) is None
        # The session goes on from its whole record: the turn is neither lost nor shown twice.
        monkeypatch.setattr(DemoModel, "generate_structured_output", structured_output)
        later = Worker(0, "")
        later.install(monkeypatch)
        row = await send(client, home, "after", "换一个做法再来。")
        done = await wait(client, row["id"], {"succeeded"}, timeout=120)
        again = await context_report(client, row["id"])

    assert canceled["state"] == "canceled" and done["state"] == "succeeded"
    assert [c["status"] for c in report["checkpoints"]] == ["failed"]
    assert later.seen[0]["turns"] == [GOAL, "换一个做法再来。"]
    assert not again["checkpoints"] or all(
        c["status"] in {"committed", "failed"} for c in again["checkpoints"]
    )


async def test_switching_to_a_smaller_window_summarizes_the_old_work_not_the_turns(
    tmp_path, monkeypatch
):
    """The same session on a model with a sixteenth of the window keeps every turn."""
    window_of(monkeypatch, 400_000)
    later = "换成小窗口的模型，继续。"
    async with running(Settings(data_dir=tmp_path)) as (_, client):
        home = await ready(client)
        worker = Worker(24, await workdir_of(client, home), size=12_000, parallel=1)
        worker.install(monkeypatch)
        row = await send(client, home, "wide", GOAL)
        done = await wait(client, row["id"], {"succeeded"}, timeout=180)
        assert not (await context_report(client, row["id"]))["checkpoints"]

        window_of(monkeypatch, 24_000)
        narrow = Worker(0, "")
        narrow.install(monkeypatch)
        row = await send(client, home, "narrow", later)
        done = await wait(client, row["id"], {"succeeded"}, timeout=120)
        report = await context_report(client, row["id"])

    assert done["state"] == "succeeded" and len(narrow.seen) == 1
    # Both turns are still there, once each, and the old work was summarized to make room.
    assert narrow.seen[0]["turns"] == [GOAL, later] and narrow.seen[0]["summaries"] == 1
    assert len(committed(report)) == 1 and report["latest"]["route"]["window"] == 24_000
    assert narrow.seen[0]["results"] < 24


async def test_a_decks_progress_outlives_the_receipts_it_is_read_from(tmp_path, monkeypatch):
    """Once a deck's own rounds are summarized, the prompt still says where the deck stands."""
    import test_plugins as flow

    # The deck is made with a roomy window; the long check that follows runs in a narrow one.
    window_of(monkeypatch, 400_000)
    async with running(flow.configured(tmp_path)) as (app, client):
        home = await flow.assistant(client)
        row, cards = await flow.confirm_plan(app, client, home)
        call, reply = await flow.parked(app, home, "ppt_master_preview", cards)
        await flow.answer(client, home, call, reply, flow.SKIPPED)
        call, reply = await flow.parked(app, home, "ppt_master_preview", cards)
        live = flow.scope(home, call, reply)
        listing = await flow.bridge(client, live, "preview.slides", purpose="final")
        approval = await flow.bridge(
            client,
            live,
            "preview.approve",
            revision=listing["data"]["revision"],
            pages=[1, 2, 3],
            review_id=listing["data"]["review_id"],
            receipt="dsh-answer/s/c/final",
        )
        assert approval["ok"], approval
        await flow.answer(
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
        call, reply = await flow.parked(app, home, "ppt_master_preview", cards)
        await flow.answer(client, home, call, reply, flow.CLOSED)
        deck = await flow.settled(client, row["id"], {"succeeded"})
        assert deck["result"]["delivery"]

        window_of(monkeypatch, 24_000)
        (
            await client.patch(
                "/sessions/" + home["session_id"],
                params={"agent_id": home["agent_id"]},
                json={"permission_mode": "bypass"},
            )
        ).raise_for_status()
        worker = Worker(40, str(await flow.workspace(app, home)))
        worker.install(monkeypatch)
        row = await flow.send(client, home, "checks", GOAL)
        done = await wait(client, row["id"], {"succeeded"}, timeout=180)
        report = await context_report(client, row["id"])

    assert done["state"] == "succeeded" and committed(report)
    # No request needs the deck's own receipts any more once they are behind a summary...
    summarized = [s for s in worker.seen if s["summaries"]]
    assert summarized and summarized[-1]["plugin"] == 0
    # ...yet each of them says where the deck stands, in the part of the prompt that never shrinks.
    for current in summarized:
        deck_state = "".join(current["deck"])
        assert len(current["deck"]) == 3
        assert "方案已由用户在第 1 阶段确认" in deck_state
        assert "整稿终审的结论是 approve，export_allowed=true" in deck_state
        assert "已导出成稿" in deck_state and ".pptx" in deck_state
    assert all(s["turns"] == ["演示 ppt-master", GOAL] for s in worker.seen)


async def test_an_answer_cut_by_the_length_limit_is_written_on_and_shown_once(
    tmp_path, monkeypatch
):
    """A cut answer is continued from its own end; the run returns it whole, written once."""
    parts = ["这是第一段，写到一半被截断", "，接着是第二段。", "最后一句。"]
    written = []

    async def model(self, model_name, messages, **kwargs):
        index = len(written)
        if index == 0:
            written.append(parts[0])
        else:
            # A continuation picks up from the tail the run handed over, not from the start.
            written.append(parts[index])
        return ChatResponse(
            content=[TextBlock(text=written[-1])],
            is_last=True,
            finished_reason=FinishedReason.LENGTH if index < 2 else FinishedReason.COMPLETED,
            usage=ChatUsage(input_tokens=4, output_tokens=1, time=0),
        )

    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path)) as (_, client):
        home = await assistant(client)
        row = await send(client, home, "cut", "写一篇长文")
        done = await wait(client, row["id"], {"succeeded"}, timeout=60)
        trail = await details(client, row["id"])

    assert written == parts and done["round"] == 3
    assert done["result"] == {
        "kind": "answer",
        "quality": "complete",
        "conclusion": join_segments(parts),
        "origin": "assembled",
    }
    assert "回答因长度上限中断，第 1 次续写" in trail and "回答因长度上限中断，第 2 次续写" in trail


async def test_a_summary_that_fails_once_leaves_the_next_one_free_to_commit(tmp_path, monkeypatch):
    """A failed candidate keeps its number: the next attempt takes another and commits there."""
    window_of(monkeypatch, 24_000)
    attempts = []
    structured_output = DemoModel.generate_structured_output

    async def flaky(self, messages, structured_model, **kwargs):
        if messages[0].get_text_content() == context_engine.SUMMARY_ROLE:
            attempts.append(1)
            if len(attempts) == 1:
                raise RuntimeError("Error code: 502 - Bad Gateway")
        return await structured_output(self, messages, structured_model, **kwargs)

    monkeypatch.setattr(DemoModel, "generate_structured_output", flaky)
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        home = await ready(client)
        worker = Worker(40, await workdir_of(client, home))
        worker.install(monkeypatch)
        row = await send(client, home, "flaky", GOAL)
        done = await wait(client, row["id"], {"succeeded"}, timeout=180)
        report = await context_report(client, row["id"])
        trail = await details(client, row["id"])
        rows = await app.state.core_runs.context.history(OWNER, home["session_id"], limit=50)

    assert done["state"] == "succeeded" and len(attempts) >= 2
    assert [c["generation"] for c in rows if c["status"] == "failed"] == [1]
    kept = [c for c in rows if c["status"] == "committed"]  # newest first
    assert [c["generation"] for c in kept] == list(range(len(rows), 1, -1))
    assert kept[-1]["parent"] is None and "检查点 2，" in "".join(trail)
    assert report["latest"]["generation"] == kept[0]["generation"]


async def test_an_input_that_cannot_fit_its_window_is_reported_not_shortened(tmp_path, monkeypatch):
    """Where even the rules and the tools overflow the window, the run says so and keeps the turn."""
    window_of(monkeypatch, 6000)
    latest = GOAL + "必须按这个名称交付，不要改写。" * 60

    async def model(self, model_name, messages, **kwargs):
        if structured(kwargs):
            return await ORIGINAL(self, model_name, messages, **kwargs)
        seen.append(shape(messages))
        raise too_large()

    seen = []
    monkeypatch.setattr(DemoModel, "_call_api", model)
    async with running(Settings(data_dir=tmp_path)) as (app, client):
        home = await assistant(client)
        row = await send(client, home, "cramped", latest)
        done = await wait(client, row["id"], {"failed"}, timeout=60)
        report = await context_report(client, row["id"])
        trail = await details(client, row["id"])
        turns = [m.get_text_content() for m in await record_of(app, home) if m.role == "user"]

    # Nothing could be taken out to make the request smaller, so it was sent once.
    assert len(seen) == 1 and seen[0]["turns"] == turns == [latest]
    assert "模型拒绝了超出上下文窗口的请求" in done["detail"]
    assert report["error"]["kind"] == "overflow" and report["error"]["input_tokens"] > 0
    # What fills the window is named: the tools' own definitions, which no run can drop.
    zones = report["error"]["zones"]
    assert max(zones, key=zones.get) == "Z1" and zones["Z1"] > report["error"]["cap"]
    assert trail.count("模型因超出上下文窗口拒绝了本次请求") == 1
    assert "已缩小后重试" not in "".join(trail)


def heavy():
    """A model whose every call reports far more than the implicit ceiling of weighted tokens."""
    seen = []

    async def call(self, model_name, messages, **kwargs):
        if structured(kwargs):
            return await ORIGINAL(self, model_name, messages, **kwargs)
        answered = any(m.get_content_blocks("tool_result") for m in messages)
        seen.append((getattr(kwargs.get("tool_choice"), "mode", None), answered))
        content = [TextBlock(text="完成。")] if answered else [invoke("read_source", source="goal")]
        return ChatResponse(
            content=content,
            is_last=True,
            usage=ChatUsage(input_tokens=3_000_000, output_tokens=10, time=0),
        )

    return seen, call


@pytest.mark.parametrize(
    ("settings", "forced"),
    [
        ({}, False),
        # Turning the policy off brings back no ceiling the operator did not write out.
        ({"run_policy": "capped"}, False),
        ({"run_policy": "capped", "token_budget": 1_000}, True),
    ],
)
async def test_the_assistants_own_turn_is_bounded_only_by_a_written_out_ceiling(
    tmp_path, monkeypatch, settings, forced
):
    seen, call = heavy()
    monkeypatch.setattr(DemoModel, "_call_api", call)
    async with running(Settings(data_dir=tmp_path, **settings)) as (_, client):
        home = await assistant(client)
        (
            await client.post(
                "/chat/",
                json={
                    **home,
                    "client_builtin_tools": ["AskUser"],
                    "input": {
                        "role": "user",
                        "name": "user",
                        "content": [{"type": "text", "text": "核对原生聊天入口"}],
                    },
                },
            )
        ).raise_for_status()
        for _ in range(300):
            state = (
                (
                    await client.get(
                        f"/sessions/{home['session_id']}/status",
                        params={"agent_id": home["agent_id"]},
                    )
                )
                .raise_for_status()
                .json()["status"]
            )
            if len(seen) == 2 and state == "idle":
                break
            await asyncio.sleep(0.05)
        else:
            pytest.fail(f"The native turn never finished: {state}, {seen}")

    # The tool round, then the answer: whether the ceiling closed the tools is the test.
    assert [answered for _, answered in seen] == [False, True]
    assert [mode for mode, _ in seen] == [None, "none" if forced else None]


async def test_a_checkpoint_that_no_longer_matches_the_record_is_not_used(tmp_path, monkeypatch):
    """A summary is relied on only while the record still holds what it covered."""
    window_of(monkeypatch, 24_000)
    cfg = Settings(data_dir=tmp_path)
    async with running(cfg) as (app, client):
        home = await ready(client)
        worker = Worker(28, await workdir_of(client, home))
        worker.install(monkeypatch)
        row = await send(client, home, "first", GOAL)
        done = await wait(client, row["id"], {"succeeded"}, timeout=180)
        first = await context_report(client, row["id"])
        stale = committed(first)[0]["generation"]
        # The covered turns are edited away, as an older session's cleanup might do.
        async with app.state.engine.begin() as conn:
            await conn.execute(
                update(context_checkpoints)
                .where(
                    context_checkpoints.c.owner == OWNER,
                    context_checkpoints.c.session == home["session_id"],
                )
                .values(cursor_id="no-longer-in-the-record")
            )

    later = Worker(0, "")
    later.install(monkeypatch)
    async with running(cfg) as (app, client):
        home = {"agent_id": home["agent_id"], "session_id": home["session_id"]}
        row = await send(client, home, "second", "接着做。")
        done = await wait(client, row["id"], {"succeeded"}, timeout=60)
        report = await context_report(client, row["id"])
        rows = await app.state.core_runs.context.history(OWNER, home["session_id"], 50)

    assert done["state"] == "succeeded" and later.seen[0]["turns"] == [GOAL, "接着做。"]
    # The record no longer fitted behind the stale summary, so a new one was written and
    # committed against the pointer as it stood: nothing relied on what no longer exists.
    newest = next(c for c in rows if c["status"] == "committed")
    assert newest["generation"] > stale and newest["parent"] == stale
    assert report["latest"]["generation"] == newest["generation"]


async def test_switching_the_engine_off_leaves_the_record_to_the_framework(tmp_path, monkeypatch):
    """Off, nothing is cut or checkpointed and the service says so; rollback needs no migration."""
    window_of(monkeypatch, 24_000)
    async with running(Settings(data_dir=tmp_path, context_engine=False)) as (_, client):
        home = await ready(client)
        worker = Worker(24, await workdir_of(client, home))
        worker.install(monkeypatch)
        row = await send(client, home, "off", GOAL)
        done = await wait(client, row["id"], {"succeeded"}, timeout=120)
        report = await context_report(client, row["id"])
        schema = (await client.get("/openapi.json")).json()["x-harness"]

    assert done["state"] == "succeeded" and schema["context_engine"] is False
    assert not any(s["cut"] for s in worker.seen)
    assert report["latest"] is None and not report["checkpoints"]
