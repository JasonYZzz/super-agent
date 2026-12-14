"""The model window as a projection of the session record.

The record keeps every turn and tool receipt. A window is what one request shows of it: the
system prompt, a summary of the work behind it, every user turn word for word, and the recent
tool rounds whole. Old results are cut down oldest first, and nothing is dropped that would
leave a tool result without its call or show a user turn twice.
"""

import hashlib
import re
from dataclasses import dataclass, field, replace

from agentscope.message import (
    DataBlock,
    HintBlock,
    SystemMsg,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
    UserMsg,
)

from .context_meter import FRAMING, block_tokens, is_image, text_tokens

HEAD, TAIL = 1200, 400
SHORT_HEAD, SHORT_TAIL = 600, 200
RESULT_FLOOR = 500
RECENT = 3
KEEP = 6
MAX_ANCHORS = 30
ZONES = ("Z0", "Z1", "Z2", "Z3", "Z4", "Z5", "Z6")
RUNTIME_SOURCE = '{"label": "System", "sublabel": "Runtime State"}'
OBSERVATION = re.compile(r"observation/[0-9a-f]{64}")
RECEIPT_NOTE = re.compile(r"\n?本次工具回执来源：(observation/[0-9a-f]{64})\s*$")
ANCHOR = re.compile(
    r"observation/[0-9a-f]{64}"
    r"|(?:skill|input|workspace|revision)/[\w./-]+"
    r"|(?<![\w:/])/(?:[\w.@+-]+/)+[\w.@+-]+"
)
CUT_MARK = "〔窗口所限"


def text_of(output):
    if isinstance(output, str):
        return output
    return "\n".join(part.text for part in output if isinstance(part, TextBlock))


@dataclass
class Item:
    """One stretch of the record that is kept or summarized as a whole."""

    index: int
    message: object
    role: str
    blocks: list
    kind: str  # user | group | text | hint
    open: bool = False
    tokens: int = 0
    latest: bool = False
    whole: bool = False  # the only item of its message

    @property
    def cursor(self):
        return self.blocks[-1].id

    @property
    def compressible(self):
        return self.role == "assistant" and not self.open


@dataclass
class Plan:
    """One way to build the window: what the summary covers and what is cut down."""

    cut: int = 0
    trimmed: frozenset = frozenset()
    level: int = 0


@dataclass
class Window:
    messages: list
    zones: dict = field(default_factory=dict)
    fingerprint: str = ""
    total: int = 0
    base: int = 0  # the same input before the route's receipts are applied
    history_at: int = 1  # where the record's own turns begin behind the summaries


class Record:
    """The session record split into items, with the size of each block counted once."""

    def __init__(self, system, legacy, history, sizes, prompt=None, protected=()):
        self.system = system
        self.legacy = legacy
        self.history = history
        self.sizes = sizes
        self.prompt = prompt
        self.protected = frozenset(protected)  # tools whose answers are never cut
        self.legacy_tokens = FRAMING + text_tokens(text_of(legacy.content)) if legacy else 0
        self.system_zones = {"Z0": FRAMING + text_tokens(text_of(system.content))}
        self.refresh()

    def forget(self, blocks):
        """Drop the cached sizes of blocks whose text just changed."""
        for block in blocks:
            self.sizes.pop(id(block), None)

    def refresh(self):
        """Split the record again: a reply appends blocks to its last message between requests."""
        self.items = []
        for message in self.history:
            pieces = split(message)
            for blocks, kind, open_ in pieces:
                item = Item(
                    len(self.items),
                    message,
                    message.role,
                    blocks,
                    kind,
                    open_,
                    whole=len(pieces) == 1,
                )
                item.tokens = sum(self.size(block) for block in blocks)
                self.items.append(item)
        last = max((i for i, item in enumerate(self.items) if item.role == "user"), default=-1)
        if last >= 0:
            self.items[last].latest = True
        ids = [block.id for message in self.history for block in message.get_content_blocks()]
        self.revision = hashlib.sha256("".join(ids).encode()).hexdigest()[:32]
        self.blocks = len(ids)

    def size(self, block):
        known = self.sizes.get(id(block))
        if known is None:
            known = self.sizes[id(block)] = block_tokens(block)
        return known

    def candidates(self, start, budget):
        """What a summary may cover from ``start``: everything but the last few closed rounds.

        Those stay whole: at least two, at most ``KEEP``, and only as many as fit ``budget``.
        """
        closed = [item for item in self.items if item.kind == "group" and not item.open]
        kept, used = 0, 0
        for item in reversed(closed[-KEEP:]):
            used += item.tokens
            if kept >= 2 and used > budget:
                break
            kept += 1
        ceiling = max(start, closed[-kept].index) if kept else start
        return [item for item in self.items[start:ceiling] if item.compressible]

    def choose_cut(self, start, budget):
        """The least cut from ``start`` whose remaining tail stays within ``budget`` tokens."""
        candidates = self.candidates(start, budget)
        if not candidates:
            return None
        tail = sum(item.tokens for item in self.items[start:])
        for item in candidates:
            if tail <= budget:
                return item.index
            tail -= item.tokens
        return candidates[-1].index + 1

    def coverable(self, start, budget):
        """How many tokens a summary could take over from ``start`` on."""
        return sum(item.tokens for item in self.candidates(start, budget))

    def saving(self, item, head, tail):
        """Tokens that cutting an item's long results down would save."""
        return sum(
            self.size(block) - cut_size(block, head, tail)
            for block in item.blocks
            if self.long(block)
        )

    def light(self, plan, need):
        """The plan extended by cutting down the oldest long results until ``need`` is saved."""
        closed = [item for item in self.items if item.kind == "group" and not item.open]
        recent = {item.index for item in closed[-RECENT:]}
        chosen, saved = set(plan.trimmed), 0
        for item in self.items[plan.cut :]:
            if saved >= need:
                break
            if item.kind != "group" or item.open or item.index in recent or item.index in chosen:
                continue
            gained = self.saving(item, HEAD, TAIL)
            if gained > 0:
                chosen.add(item.index)
                saved += gained
        return replace(plan, trimmed=frozenset(chosen))

    def long(self, block):
        """A result worth cutting down: a long success, but never a plugin's answer."""
        return _long(block) and block.name not in self.protected

    def blocks_at(self, cut):
        """How many blocks of the record the first ``cut`` items hold."""
        return sum(len(item.blocks) for item in self.items[:cut])

    def anchors(self, start, stop):
        """Paths and references the covered work used, to keep word for word."""
        found = []
        for item in self.items[start:stop]:
            if item.role != "assistant":
                continue
            for block in item.blocks:
                if isinstance(block, ToolCallBlock):
                    found.extend(ANCHOR.findall(block.input))
                elif isinstance(block, ToolResultBlock):
                    found.extend(OBSERVATION.findall(text_of(block.output)[-300:]))
        return list(dict.fromkeys(found))[-MAX_ANCHORS:]


def split(message):
    """The stretches of one message: its tool rounds, each with the text that led to them."""
    blocks = message.get_content_blocks()
    if not blocks:
        return []
    if message.role != "assistant":
        return [(blocks, "user", False)]
    items = []
    start = 0
    while start < len(blocks):
        end = start
        while end < len(blocks) and not isinstance(blocks[end], ToolCallBlock):
            end += 1
        if end == len(blocks):
            kind = "hint" if all(isinstance(b, HintBlock) for b in blocks[start:]) else "text"
            items.append((blocks[start:], kind, False))
            break
        calls, results = set(), set()
        while end < len(blocks) and not isinstance(blocks[end], ToolResultBlock):
            if isinstance(blocks[end], ToolCallBlock):
                calls.add(blocks[end].id)
            end += 1
        while end < len(blocks) and isinstance(blocks[end], ToolResultBlock):
            results.add(blocks[end].id)
            end += 1
        items.append((blocks[start:end], "group", not calls <= results))
        start = end
    return items


def _long(block):
    return (
        isinstance(block, ToolResultBlock)
        and block.state == "success"
        and bool(text_of(block.output))
    )


def _read_back(where):
    key = OBSERVATION.search(where)
    if key:
        return f"完整回执：{key[0]}，可用 read_source 分段读取。"
    return f"完整回执已保存：{where}，可用 Read 分段读取。"


def cut_down(result, head, tail, where=""):
    """A shorter copy of one tool result: its start, its end, and where the whole text is."""
    text = text_of(result.output)
    note = RECEIPT_NOTE.search(text)
    saved = ""
    if note:
        text, saved = text[: note.start()], note[1]
    omitted = len(text) - head - tail
    body = text[:head]
    if omitted > 0:
        body += f"\n…{CUT_MARK}，省略 {omitted} 字〕…\n" + text[len(text) - tail :]
    kept = [TextBlock(text=body)]
    if saved or where:
        kept.append(TextBlock(text=_read_back(saved or where)))
    if not isinstance(result.output, str) and any(
        isinstance(part, DataBlock) for part in result.output
    ):
        kept.append(TextBlock(text="〔回执中的附件未随窗口发送〕"))
    return result.model_copy(update={"output": kept})


def cut_size(block, head, tail):
    return block_tokens(cut_down(block, head, tail))


def build(record, plan, summary, where=None, images=5):
    """The window one request sends under a plan, with what each zone costs."""
    where = where or (lambda result: "")
    system, zones = record.prompt(plan.level) if record.prompt else (None, None)
    if system is None:
        system = text_of(record.system.content)
        zones = {"Z0": FRAMING + text_tokens(system)}
    zones = {zone: zones.get(zone, 0) for zone in ZONES}
    messages = [SystemMsg(name="system", content=system)]
    marks = [hashlib.sha256(system.encode()).hexdigest()]
    if record.legacy is not None:
        messages.append(record.legacy)
        zones["Z4"] += record.legacy_tokens
    if summary:
        messages.append(UserMsg(name="user", content=summary))
        zones["Z4"] += FRAMING + text_tokens(summary)
        marks.append("summary:" + hashlib.sha256(summary.encode()).hexdigest())
    window_history_at = 1 + (record.legacy is not None) + bool(summary)
    dropped = dropped_images(record, images)
    for item in record.items:
        if item.index < plan.cut and item.compressible:
            continue
        placed = []
        for block in item.blocks:
            placed.extend(_place(block, item, plan, record, where, dropped))
        if not placed:
            continue
        blocks = [b for b, _, _ in placed]
        if item.whole and all(new is old for new, old in zip(blocks, item.blocks)):
            # Nothing in this message changed: send the framework's own object.
            messages.append(item.message)
        else:
            messages.append(item.message.model_copy(update={"content": blocks}))
        zones["Z6" if item.latest or item.open else "Z5"] += sum(t for _, t, _ in placed)
        marks.extend(f"{block.id}{mark}" for block, _, mark in placed)
    digest = hashlib.sha256("|".join(marks).encode()).hexdigest()[:32]
    return Window(messages, zones, digest, sum(zones.values()), history_at=window_history_at)


def images_in(item):
    """The image blocks of an item, including those nested in its tool results."""
    for block in item.blocks:
        if is_image(block):
            yield block
        elif isinstance(block, ToolResultBlock) and not isinstance(block.output, str):
            yield from (part for part in block.output if is_image(part))


def dropped_images(record, images):
    """The oldest images beyond the limit, never one from the latest user turn."""
    placed = [(item, block) for item in record.items for block in images_in(item)]
    excess = len(placed) - images
    return {
        block.id
        for item, block in [pair for pair in placed if not pair[0].latest][: max(0, excess)]
    }


def _place(block, item, plan, record, where, dropped):
    """How one block of the record appears in the window: itself, a copy, or nothing."""
    if (
        isinstance(block, HintBlock)
        and block.source == RUNTIME_SOURCE
        and "<context-length>" in str(block.hint)
    ):
        return []
    if is_image(block):
        if block.id in dropped:
            return [(TextBlock(text="〔较早的图片已移出窗口〕"), FRAMING + 12, "i")]
        return [(block, record.size(block), "")]
    if isinstance(block, ToolResultBlock):
        if not isinstance(block.output, str) and any(
            is_image(part) and part.id in dropped for part in block.output
        ):
            copy = block.model_copy(
                update={"output": [part for part in block.output if part.id not in dropped]}
            )
            return [(copy, block_tokens(copy), "i")]
        if item.index in plan.trimmed and record.long(block):
            size = record.size(block)
            if size > RESULT_FLOOR:
                copy = cut_down(block, HEAD, TAIL, where(block))
                return [(copy, block_tokens(copy), "t")]
    return [(block, record.size(block), "")]


def problems(window, record, start=1):
    """Why a window may not be sent: an unpaired result, a lost or repeated user turn.

    ``start`` is where the record's own turns begin, after the system prompt and summaries.
    """
    found = []
    calls, seen_users = set(), set()
    if not window or window[0].role != "system":
        found.append("no system prompt first")
    for message in window[start:] if window else []:
        if not message.get_content_blocks():
            found.append("empty message")
        for block in message.get_content_blocks():
            if isinstance(block, ToolCallBlock):
                if block.id in calls:
                    found.append(f"repeated call {block.id}")
                calls.add(block.id)
            elif isinstance(block, ToolResultBlock) and block.id not in calls:
                found.append(f"result without call {block.id}")
        if message.role == "user":
            if message.id in seen_users:
                found.append(f"repeated turn {message.id}")
            seen_users.add(message.id)
    wanted = {message.id for message in record.history if message.role == "user"}
    if seen_users != wanted:
        found.append("a user turn is missing")
    return found


def summary_input(record, start, stop, previous, prompt, where=None):
    """What the summarizer reads: the covered turns and work, with long results shortened."""
    where = where or (lambda result: "")
    messages = []
    if previous:
        messages.append(
            UserMsg(name="user", content=f"<previous-summary>\n{previous}\n</previous-summary>")
        )
    for item in record.items[start:stop]:
        if item.open:
            continue
        if item.role != "assistant":
            messages.append(item.message.model_copy(update={"content": list(item.blocks)}))
            continue
        blocks = [
            cut_down(block, SHORT_HEAD, SHORT_TAIL, where(block))
            if record.long(block) and record.size(block) > RESULT_FLOOR
            else block
            for block in item.blocks
        ]
        messages.append(item.message.model_copy(update={"content": blocks}))
    messages.append(UserMsg(name="user", content=prompt))
    return messages


def anchor_note(anchors, summary):
    """The covered work's paths that the summary left out, word for word."""
    gaps = [anchor for anchor in anchors if anchor not in summary][-MAX_ANCHORS:]
    if not gaps:
        return ""
    listed = "\n".join(f"- {anchor}" for anchor in gaps)
    return (
        "\n<system-reminder>以下路径与标识来自已压缩的原始记录，保持原文：\n"
        f"{listed}\n</system-reminder>"
    )
