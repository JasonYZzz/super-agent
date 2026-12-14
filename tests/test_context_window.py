"""The context engine's pure parts: metering, the window projection, and a round's verdict."""

import json
import uuid

from agentscope.message import (
    AssistantMsg,
    Base64Source,
    DataBlock,
    HintBlock,
    SystemMsg,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
    UserMsg,
)
from agentscope.model import ModelCard

from super_agent.context_meter import CALIBRATION, Route, block_tokens, media_tokens, text_tokens
from super_agent.context_window import (
    CUT_MARK,
    HEAD,
    KEEP,
    Plan,
    Record,
    anchor_note,
    build,
    cut_down,
    problems,
    split,
    summary_input,
)
from super_agent.policy import (
    AUTONOMOUS,
    CAPPED,
    DELIVERED,
    INCOMPLETE,
    PARTIAL,
    STOPPED,
    assess_completion,
    join_segments,
    made_progress,
    pinned_policy,
    round_keys,
)
from super_agent.settings import Settings

RUNTIME = '{"label": "System", "sublabel": "Runtime State"}'


def call(name, arguments=None, state="finished"):
    return ToolCallBlock(
        id=uuid.uuid4().hex, name=name, input=json.dumps(arguments or {}), state=state
    )


def result(tool, text, state="success"):
    return ToolResultBlock(id=tool.id, name=tool.name, output=text, state=state)


def round_of(*blocks):
    return AssistantMsg(id=uuid.uuid4().hex, name="a", content=list(blocks))


def record(groups=12, size=3000):
    """One user turn that states a constraint, then as many Bash rounds with long results."""
    history = [UserMsg("user", "硬约束：文件必须命名为 report-final.md")]
    for index in range(groups):
        tool = call("Bash", {"command": f"echo step {index}"})
        history.append(
            round_of(TextBlock(text=f"step {index}"), tool, result(tool, "x" * size + f" {index}"))
        )
    return Record(SystemMsg(name="system", content="sys"), None, history, {})


def test_text_tokens_charge_each_script_what_its_tokenizer_does():
    assert text_tokens("汉字文本") == 4
    # Three ASCII characters a token, rounded up: over prose, close to JSON.
    assert text_tokens("abcd") == 2
    assert text_tokens("") == 0
    assert text_tokens("café") == 2


def test_a_route_takes_its_output_reserve_from_its_window():
    class Narrow:
        type = "narrow"

        def __init__(self, max_tokens=None):
            self.model = "narrow-1"
            self.context_size = 32000
            self.parameters = type("P", (), {"max_tokens": max_tokens})()

        @classmethod
        def list_models(cls, custom_yaml_dir=None):
            return [
                ModelCard(
                    name="narrow-1",
                    label="narrow",
                    status="active",
                    context_size=32000,
                    output_size=1024,
                    parameter_schema={},
                    parameters_overrides={},
                )
            ]

    cfg = Settings()
    route = Route.of(Narrow(), cfg)
    # The card's whole output, and a margin of a twentieth of the window, are held back.
    assert (route.window, route.output, route.margin, route.cap) == (32000, 1024, 1600, 29376)
    assert route.key == "narrow/narrow-1" and route.card
    # A limit the request itself names is in effect, whatever the card allows.
    assert Route.of(Narrow(max_tokens=4000), cfg).output == 4000

    class Unknown(Narrow):
        type = "unknown"

        @classmethod
        def list_models(cls, custom_yaml_dir=None):
            return []

    # A route without a card is assumed to need the deployment's output reserve.
    assert Route.of(Unknown(), cfg).output == cfg.context_unknown_output
    small = Route.of(Unknown(), Settings(context_unknown_window=8000, context_unknown_output=2000))
    assert (small.window, small.output, small.card) == (8000, 2000, False)


def test_a_message_splits_into_tool_rounds_with_their_results():
    first, second, parked = call("Read"), call("Bash"), call("Ask", state="asking")
    message = round_of(
        TextBlock(text="look"),
        first,
        second,
        result(first, "a"),
        result(second, "b"),
        TextBlock(text="then"),
        parked,
    )
    pieces = split(message)
    assert [(piece[1], piece[2]) for piece in pieces] == [("group", False), ("group", True)]
    assert [b.id for b in pieces[0][0]] == [
        message.content[0].id,
        first.id,
        second.id,
        first.id,
        second.id,
    ]
    rec = Record(SystemMsg(name="system", content="s"), None, [UserMsg("user", "hi"), message], {})
    assert [(i.kind, i.open, i.whole) for i in rec.items] == [
        ("user", False, True),
        ("group", False, False),
        ("group", True, False),
    ]
    assert [i.latest for i in rec.items] == [True, False, False]


def test_the_whole_record_is_sent_as_is_while_it_fits():
    rec = record()
    window = build(rec, Plan(), None)
    assert all(a is b for a, b in zip(window.messages[1:], rec.history))
    assert len(window.messages) == 1 + len(rec.history)
    assert not problems(window.messages, rec, 1)
    assert window.zones["Z5"] > window.zones["Z6"] > 0 and window.zones["Z4"] == 0
    assert window.total == sum(window.zones.values())


def test_old_results_are_cut_down_oldest_first_and_never_the_recent_ones():
    rec = record(groups=12)
    whole = rec.items[1].tokens
    plan = rec.light(Plan(), rec.saving(rec.items[1], HEAD, 400) + 1)
    assert plan.trimmed == {1, 2}
    everything = rec.light(Plan(), float("inf")).trimmed
    assert everything == frozenset(range(1, 10))  # the last three rounds stay whole

    def where(block):
        return "observation/" + "2" * 64  # the engine has saved the whole text by then

    window = build(rec, plan, None, where)
    first = window.messages[2].get_content_blocks("tool_result")[0]
    assert CUT_MARK in first.output[0].text and first.output[0].text.startswith("x" * HEAD)
    assert "observation/" + "2" * 64 in first.output[-1].text
    assert "read_source" in first.output[-1].text
    assert window.messages[-1].get_content_blocks("tool_result")[0].output.startswith("x" * 3000)
    # The same record and the same need give the same window, so a prefix stays cached.
    again = build(rec, rec.light(Plan(), rec.saving(rec.items[1], HEAD, 400) + 1), None)
    assert again.fingerprint == window.fingerprint != build(rec, Plan(), None).fingerprint
    assert rec.items[1].tokens == whole  # the record itself is untouched


def test_a_summary_replaces_old_rounds_but_never_a_user_turn():
    rec = record()
    # A budget of two rounds leaves exactly the last two whole, however many more would fit.
    cut = rec.choose_cut(0, 2 * rec.items[-1].tokens)
    assert cut == len(rec.items) - 2
    # With all the room in the world, six rounds at most stay whole behind a summary.
    assert rec.candidates(0, 10**6)[-1].index == len(rec.items) - 1 - KEEP
    assert rec.choose_cut(0, 10**6) == 1
    summary = "<system-info>summary of the early work</system-info>"
    window = build(rec, Plan(cut=cut), summary)
    # The user's own words stay word for word, right behind the summary.
    assert window.messages[1].get_text_content() == summary
    assert window.messages[2].get_text_content().startswith("硬约束")
    assert not problems(window.messages, rec, 2)
    assert window.zones["Z4"] > 0 and window.zones["Z5"] < build(rec, Plan(), None).zones["Z5"]
    # Behind the cut every round is still whole, in order, each with its call.
    kept = window.messages[3:]
    assert [m.get_content_blocks("tool_result")[0].output.rsplit(" ", 1)[-1] for m in kept] == [
        str(i) for i in range(cut - 1, 12)
    ]
    assert all(len(m.get_content_blocks("tool_call")) == 1 for m in kept)


def test_an_unfinished_round_and_the_latest_turn_are_protected():
    read = call("Read")
    pending = call("AskUser", state="asking")
    history = [
        UserMsg("user", "first"),
        round_of(read, result(read, "a")),
        UserMsg("user", "latest"),
        round_of(pending),
    ]
    rec = Record(SystemMsg(name="system", content="s"), None, history, {})
    assert rec.choose_cut(0, 0) is None  # too few closed rounds to summarize
    window = build(rec, Plan(), None)
    assert window.zones["Z6"] == rec.items[2].tokens + rec.items[3].tokens
    assert window.messages[-1].get_content_blocks("tool_call")[0].state == "asking"


def test_a_window_that_breaks_pairing_or_repeats_a_turn_is_refused():
    rec = record(groups=2)
    orphan = round_of(result(call("Read"), "x"))
    assert problems([SystemMsg(name="system", content="s"), orphan], rec, 1) == [
        "result without call " + orphan.content[0].id,
        "a user turn is missing",
    ]
    twice = [*build(rec, Plan(), None).messages, rec.history[0]]
    assert "repeated turn " + rec.history[0].id in problems(twice, rec, 1)


def test_stale_runtime_hints_and_old_images_leave_the_window():
    picture = DataBlock(name="a.png", source=Base64Source(media_type="image/png", data="AAAA"))
    read = call("Read")
    history = [
        UserMsg("user", [TextBlock(text="one"), picture]),
        UserMsg("user", "latest"),
        round_of(
            HintBlock(source=RUNTIME, hint="<context-length>Your current context"),
            HintBlock(source=RUNTIME, hint="<current-time>2026-01-01</current-time>"),
            read,
            result(read, "ok"),
        ),
    ]
    rec = Record(SystemMsg(name="system", content="s"), None, history, {})
    window = build(rec, Plan(), None, images=0)
    assert [b.type for b in window.messages[1].get_content_blocks()] == ["text", "text"]
    assert "图片已移出窗口" in window.messages[1].get_content_blocks()[1].text
    assert window.messages[2] is history[1]  # the latest turn is the framework's own object
    kinds = [b.type for b in window.messages[3].get_content_blocks()]
    assert kinds == ["hint", "tool_call", "tool_result"]
    assert "<current-time>" in window.messages[3].get_content_blocks()[0].hint
    # With room for the picture, and nothing else to change, the turn is the framework's own.
    assert build(rec, Plan(), None).messages[1] is history[0]


def test_a_cut_result_keeps_its_state_its_ends_and_where_to_read_it():
    tool = call("Bash")
    key = "0" * 64
    text = "HEAD" + "y" * 5000 + "TAIL"
    saved = ToolResultBlock(
        id=tool.id,
        name="Bash",
        output=text + "\n" + f"本次工具回执来源：observation/{key}",
        state="success",
    )
    cut = cut_down(saved, 600, 100)
    assert (cut.state, cut.id, cut.name) == ("success", tool.id, "Bash")
    assert cut.output[0].text.startswith("HEAD") and cut.output[0].text.endswith("TAIL")
    assert f"observation/{key}" in cut.output[-1].text and "read_source" in cut.output[-1].text
    assert block_tokens(cut) < block_tokens(saved) // 4
    # An error is short enough to stay whole, and is never cut by the engine's own rule.
    failed = saved.model_copy(update={"state": "error"})
    assert cut_down(failed, 600, 100).output[0].text.startswith("HEAD")


def test_the_summary_reads_shortened_results_and_keeps_missing_anchors():
    write = call("Write", {"file_path": "/w/out/report-final.md"})
    read = call("Read", {"file_path": "/w/out/report-final.md"})
    history = [
        UserMsg("user", "把报告写到 out 目录"),
        round_of(write, result(write, "z" * 9000)),
        round_of(read, result(read, "q" * 9000)),
        UserMsg("user", "继续"),
    ]
    rec = Record(SystemMsg(name="system", content="s"), None, history, {})
    messages = summary_input(rec, 0, 3, "earlier summary", "write the summary")
    assert messages[0].get_text_content().startswith("<previous-summary>")
    assert messages[1].get_text_content() == "把报告写到 out 目录"
    assert messages[-1].get_text_content() == "write the summary"
    cut = [b for m in messages[2:-1] for b in m.get_content_blocks("tool_result")]
    assert len(cut) == 2 and all(CUT_MARK in b.output[0].text for b in cut)
    key = "observation/" + "1" * 64
    note = anchor_note(["/w/out/report-final.md", key], "nothing here")
    assert "/w/out/report-final.md" in note and key in note
    assert anchor_note(["/w/out/report-final.md"], "see /w/out/report-final.md") == ""
    assert rec.anchors(0, 3) == ["/w/out/report-final.md"]


def test_media_is_metered_by_a_flat_profile():
    picture = DataBlock(name="a", source=Base64Source(media_type="image/png", data="AAAA"))
    document = DataBlock(
        name="d", source=Base64Source(media_type="application/pdf", data="A" * 400_000)
    )
    assert block_tokens(picture) == media_tokens(picture) == 2504
    assert block_tokens(document) == 4 + 2500 * 4


def test_calibration_only_raises_an_estimate():
    CALIBRATION.factors.clear()
    CALIBRATION.observe("r", 100, 50)
    assert CALIBRATION.factor("r") == 1.0
    CALIBRATION.observe("r", 100, 150)
    assert CALIBRATION.factor("r") == 1.25
    CALIBRATION.observe("r", 100, 100)
    assert CALIBRATION.factor("r") == 1.25
    CALIBRATION.shortfall("r", 1000, 100)
    assert CALIBRATION.factor("r") == 8.0  # the ceiling
    CALIBRATION.observe("r", 0, 10)
    assert CALIBRATION.factor("r") == 8.0
    CALIBRATION.factors.clear()


def test_a_new_run_is_pinned_to_a_policy():
    free = pinned_policy(Settings(), {"conversation": True})
    assert free == {
        "name": AUTONOMOUS,
        "version": 1,
        "stall_rounds": 3,
        "length_continuations": 2,
        "continuation_limit": 2,
    }
    # Evidence analysis, a request that names a limit, an operator's budget or a setting
    # all keep the capped rules.
    assert pinned_policy(Settings(), {"conversation": False})["name"] == CAPPED
    explicit = pinned_policy(Settings(), {"conversation": True, "token_limit": 5000})
    operator = pinned_policy(Settings(run_token_budget=5000), {"conversation": True})
    switched = pinned_policy(Settings(run_policy="capped"), {"conversation": True})
    assert [p["name"] for p in (explicit, operator, switched)] == [CAPPED] * 3


def test_an_autonomous_round_is_judged_by_delivery_and_new_work():
    policy = pinned_policy(Settings(), {"conversation": True})
    # The model's final text is the delivery of plain work.
    assert assess_completion(policy, "completed", owed=[], answer=True, progress=False) == DELIVERED
    # A reply stopped by the step limit is not a delivery: it goes on while there is new work.
    stepped = assess_completion(
        policy, "exceed_max_iters", owed=["submit"], progress=True, answer=True
    )
    assert stepped == ("continue", "iteration_cap", None)
    # A reply the step limit closed while it went in circles is returned as it stands.
    circles = {"owed": [], "answer": True, "progress": False}
    assert assess_completion(policy, "exceed_max_iters", **circles) == PARTIAL
    idle = {"owed": ["submit"], "progress": False, "answer": False}
    assert assess_completion(policy, "completed", **idle, idle=0) == INCOMPLETE
    assert assess_completion(policy, "completed", **idle, idle=1) == INCOMPLETE
    assert assess_completion(policy, "completed", **idle, idle=2) == STOPPED
    # An answer cut by the output limit is written on twice, then returned as it stands.
    cut = {"owed": [], "answer": True, "progress": False}
    assert assess_completion(policy, "length", **cut, segments=0).reason == "length"
    assert assess_completion(policy, "length", **cut, segments=1).reason == "length"
    assert assess_completion(policy, "length", **cut, segments=2) == PARTIAL
    # A cut in work that still owes an acceptance is not a partial answer.
    owed = {"owed": ["submit"], "answer": True, "progress": False, "idle": 2}
    assert assess_completion(policy, "length", **owed) == STOPPED


def test_a_capped_round_keeps_its_former_rules():
    policy = pinned_policy(Settings(run_token_budget=1000), {"conversation": True})
    assert assess_completion(policy, "completed", owed=[], answer=True, progress=True) == DELIVERED
    assert assess_completion(policy, "length", owed=[], answer=True, progress=False) == PARTIAL
    assert assess_completion(policy, "length", owed=[], answer=True, progress=True) == INCOMPLETE
    assert assess_completion(policy, "exceed_max_iters", owed=[], answer=True, progress=False) == (
        "delivered",
        None,
        "partial",
    )
    owed = {"owed": ["submit"], "answer": False, "progress": True}
    assert assess_completion(policy, "completed", **owed) == INCOMPLETE
    assert assess_completion(policy, "completed", **owed, repeats=3) == STOPPED
    assert assess_completion(policy, "completed", **owed, continuations=3) == STOPPED


def test_segments_join_without_repeating_the_seam():
    end = "这是第一段结尾处的同一句话。"
    assert join_segments([end, end + "这是第二段。"]) == end + "这是第二段。"
    assert join_segments(["前文", "后文"]) == "前文\n\n后文"
    same = "这是两段完全相同的一整个句子。"
    assert join_segments([same, same]) == same
    assert join_segments(["", "正文"]) == "正文"


def test_progress_is_a_call_no_earlier_round_made():
    def reply(pairs):
        blocks = []
        for name, arguments, state in pairs:
            tool = call(name, arguments)
            blocks += [tool, result(tool, "ok", state)]
        return round_of(*blocks)

    first = reply(
        [("Read", {"file_path": "a"}, "success"), ("Read", {"file_path": "b"}, "success")]
    )
    keys = round_keys(first)
    assert len(keys) == 2 and made_progress(keys, set())
    assert not made_progress(round_keys(first), set(keys))
    # The same call all round is a loop, not work, even the first time.
    loop = [("Read", {"file_path": "a"}, "success")] * 5
    assert not made_progress(round_keys(reply(loop)), set())
    # A failed call is not work.
    assert round_keys(reply([("Bash", {}, "error")])) == []
