"""The context engine: the one installer of the model window in the assistant's sessions.

The framework compresses by replacing the session record with a summary of its own. Here the
record stays whole. Every request is sent a window built from it: the system prompt, a summary
of the older work, each user turn word for word, and the recent tool rounds whole. A summary is
relied on only behind a committed checkpoint, and the provider's own receipts raise the
estimate when it ran low.
"""

import asyncio
import hashlib
import inspect
import json
import logging
import re
import time
from dataclasses import replace
from datetime import datetime
from functools import partial

from agentscope.message import SystemMsg, ToolResultBlock
from agentscope.middleware import MiddlewareBase
from sqlalchemy.exc import SQLAlchemyError

from .budget import BudgetGuard
from .context_meter import CALIBRATION, ESTIMATE_METHOD, FRAMING, Route, text_tokens
from .context_window import (
    CUT_MARK,
    HEAD,
    OBSERVATION,
    RESULT_FLOOR,
    SHORT_HEAD,
    SHORT_TAIL,
    TAIL,
    ZONES,
    Plan,
    Record,
    anchor_note,
    build,
    cut_down,
    problems,
    summary_input,
    text_of,
)
from .policy import POLICY_VERSION

log = logging.getLogger("uvicorn.error.context")

SUMMARY_ROLE = (
    "你在为同一位助手整理它较早的工作，供它在之后的请求中续接。只依据给出的记录：不要继续执行任务，"
    "也不要写入记录之外的内容。用户提出的要求和约束、文件路径、命令、标识符、数字与已得出的结论保持原文；"
    "写清哪些步骤已完成、哪些尝试失败及原因、接下来要做什么。摘要必须明显短于原记录。"
)
SUMMARY_OUTPUT = 4096
SUMMARY_SHARE = 0.08
# What providers say when a request is larger than the route takes.
OVERFLOW = re.compile(
    r"context[_ ]length|context window|maximum context|max[_ ]context|too many tokens"
    r"|prompt is too long|input is too long|range of input length"
    r"|exceeds the maximum number of tokens|exceeds the (model'?s )?(maximum )?context"
    r"|input length and .?max_tokens|token count.*exceed",
    re.IGNORECASE,
)
# What they say when the account, not the request, is the problem.
QUOTA = re.compile(
    r"insufficient_quota|exceeded your current quota|credit balance|balance is (?:too )?low"
    r"|余额不足|欠费|额度不足|arrear|allocationquota",
    re.IGNORECASE,
)
REFUSED = {
    "overflow": "模型因超出上下文窗口拒绝了本次请求",
    "quota": "模型服务商的账户额度或余额不足",
}


def _chain(exc):
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def classify(exc):
    """Why a provider refused a request: its size, the account's credit, or something else."""
    text = " ".join(str(part)[:600] for part in _chain(exc))
    if OVERFLOW.search(text):
        return "overflow"
    if QUOTA.search(text):
        return "quota"
    return None


def context_prefix(agent, count):
    """A digest of the first ``count`` blocks of the live record."""
    ids = []
    for message in agent.state.context:
        for block in message.get_content_blocks():
            ids.append(block.id)
            if len(ids) == count:
                return hashlib.sha256("".join(ids).encode()).hexdigest()[:32]
    return None


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()[:32]


class ContextEngine(MiddlewareBase):
    """Meters, and when needed shrinks, the window of every model call in one chat run."""

    def __init__(self, core, run, tools, scope):
        self.cfg = core.cfg
        self.core = core
        self.run = run
        self.tools = tools
        self.owner, self.agent_id, self.session_id = scope
        self.store = core.context
        self.sizes = {}
        self.saved = {}
        self.record = None
        self.route = None
        self.images = 5
        self.tool_tokens = 0
        self.tools_digest = ""
        self.skills_digest = ""
        self.cut = 0
        self.text = None
        self.generation = 0  # the session's pointer: what the next checkpoint is committed against
        self.checkpoint = 0  # the checkpoint whose summary the window relies on
        self.tried = set()
        self.retried = False
        self.manifest = {}
        self.committed = None
        self.spent = {"summary_calls": 0, "summary_input_tokens": 0, "summary_output_tokens": 0}

    # ---------------------------------------------------------------- framework hooks
    async def on_reply(self, agent, input_kwargs, next_handler):
        try:
            async for event in next_handler(**input_kwargs):
                yield event
        finally:
            # The run reports the window its last request was sent in, summarized or not.
            if self.manifest:
                try:
                    await self.note(context=self.manifest | {"spent": dict(self.spent)})
                except asyncio.CancelledError:
                    pass

    async def on_compress_context(self, agent, input_kwargs, next_handler):
        # The window is installed where the final messages are known: at the model call.
        # Leaving the framework's compressor out keeps one writer of summaries per session.
        return

    async def on_model_call(self, agent, input_kwargs, next_handler):
        model = input_kwargs["current_model"]
        route = Route.of(model, self.cfg)
        messages, tools = input_kwargs["messages"], input_kwargs["tools"]
        self.retried = False
        window = await self.prepare(agent, model, route, messages, tools)
        try:
            result = await next_handler(**{**input_kwargs, "messages": window.messages})
        except Exception as exc:  # noqa: BLE001 - adapters raise their own exception types
            result = await self.rejected(
                agent, model, route, window, input_kwargs, next_handler, exc
            )
        if not inspect.isasyncgen(result):
            self.observed(route, window, getattr(result, "usage", None))
            return result
        return self.followed(agent, model, route, window, input_kwargs, next_handler, result)

    async def refused(self, agent, model, route, exc, messages, tools, window):
        """Note why a request was refused, and return one smaller window if that is allowed."""
        kind = classify(exc)
        if kind is None:
            return None
        error = self.error(kind)
        if kind != "overflow" or self.retried:
            await self.note(context_error=error, event_detail=REFUSED[kind])
            return None
        self.retried = True  # this request's retry is spent whether or not it is made
        fresh = await self.prepare(agent, model, route, messages, tools, force=True)
        smaller = fresh.total < window.total and fresh.fingerprint != window.fingerprint
        await self.note(
            context_error=error,
            event_detail=REFUSED[kind] + ("，已缩小后重试" if smaller else ""),
        )
        if not smaller:
            # Nothing new to send: the same request would only be refused again.
            self.retried = False
            return None
        CALIBRATION.shortfall(route.key, route.cap, window.base)
        return fresh

    async def rejected(self, agent, model, route, window, input_kwargs, next_handler, exc):
        messages, tools = input_kwargs["messages"], input_kwargs["tools"]
        fresh = await self.refused(agent, model, route, exc, messages, tools, window)
        if fresh is None:
            raise exc
        try:
            return await next_handler(**{**input_kwargs, "messages": fresh.messages})
        except Exception as again:
            # One retry is all a request gets: the refusal is noted, then the error stands.
            await self.refused(agent, model, route, again, messages, tools, fresh)
            raise

    async def followed(self, agent, model, route, window, input_kwargs, next_handler, stream):
        """The provider's stream; a refusal before its first chunk gets the one smaller retry."""
        active = stream
        try:
            while True:
                while True:
                    try:
                        chunk = await active.__anext__()
                    except StopAsyncIteration:
                        return
                    except Exception as error:  # noqa: BLE001 - adapters raise their own types
                        failure = error
                        break
                    if chunk.is_last and chunk.usage:
                        self.observed(route, window, chunk.usage)
                    yield chunk
                fresh = await self.refused(
                    agent,
                    model,
                    route,
                    failure,
                    input_kwargs["messages"],
                    input_kwargs["tools"],
                    window,
                )
                if fresh is None:
                    raise failure
                window = fresh
                active = await next_handler(**{**input_kwargs, "messages": fresh.messages})
        finally:
            await active.aclose()

    # ---------------------------------------------------------------- prepare_request
    @staticmethod
    def parts(agent, messages):
        """The record behind a request: the framework's summary if it left one, then the turns."""
        legacy = messages[1] if agent.state.summary else None
        return legacy, messages[2:] if legacy is not None else messages[1:]

    async def attach(self, agent, messages, tools):
        """Read the route's tools and the session's checkpoint once per run."""
        legacy, history = self.parts(agent, messages)
        system = text_of(messages[0].content)
        self.images = agent.context_config.max_image_num
        schemas = json.dumps(tools or [], ensure_ascii=False)
        self.tool_tokens = FRAMING + text_tokens(schemas)
        self.tools_digest = _digest(
            sorted(tool.get("function", {}).get("name") for tool in tools or [])
        )
        skills = (self.run or {}).get("data", {}).get("skills") or {}
        self.skills_digest = _digest(sorted((name, s["digest"]) for name, s in skills.items()))
        prompt = partial(self.reduced, system) if self.tools is not None else None
        self.record = Record(
            messages[0], legacy, history, self.sizes, prompt, protected=self.core.card_tools
        )
        try:
            checkpoint = await self.store.latest(self.owner, self.session_id)
        except SQLAlchemyError:
            log.exception("Checkpoint of session %s could not be read", self.session_id)
            return
        if checkpoint:
            self.generation = checkpoint["generation"]
            cut = next(
                (
                    item.index + 1
                    for item in self.record.items
                    if item.cursor == checkpoint["cursor_id"]
                ),
                None,
            )
            if cut:
                self.cut, self.text, self.checkpoint = cut, checkpoint["summary"], self.generation
            else:
                # The record no longer holds what the summary covered: it is not used.
                log.info(
                    "Checkpoint %s of session %s no longer matches the record",
                    checkpoint["generation"],
                    self.session_id,
                )

    def reduced(self, system, level):
        return self.tools.window_prompt(level, system)

    async def prepare(self, agent, model, route, messages, tools, *, force=False):
        """The window one request sends: the record itself while it fits, else a projection."""
        if self.record is None:
            await self.attach(agent, messages, tools)
        else:
            # The reply may have added turns or finished a tool round since the last request.
            _, history = self.parts(agent, messages)
            if len(history) != len(self.record.history):
                self.record.history = history
            self.record.refresh()
        self.route = route
        cap = route.cap
        plan = Plan(cut=self.cut)
        window = self.measure(plan, self.text)
        limit = cap * (self.cfg.context_target_ratio if force else self.cfg.context_trim_ratio)
        if window.total <= limit:
            return await self.finish(plan, window)
        # Long results go first, oldest first, until the request is back under the line.
        plan = await self.cut_back(agent, plan, window.total - limit)
        window = self.measure(plan, self.text)
        if not force and window.total <= cap * self.cfg.context_compress_ratio:
            return await self.finish(plan, window)
        window, plan = await self.compress(agent, model, plan, window, cap, force)
        return await self.finish(plan, window)

    def measure(self, plan, summary=None):
        """The window under a plan, with each zone raised by what the provider has been charging."""
        window = build(self.record, plan, summary, self.where, self.images)
        factor = CALIBRATION.factor(self.route.key)
        window.base = window.total + self.tool_tokens
        window.zones = {zone: round(tokens * factor) for zone, tokens in window.zones.items()}
        window.zones["Z1"] = round(self.tool_tokens * factor)
        window.total = sum(window.zones.values())
        return window

    def where(self, block):
        return self.saved.get(block.id, "")

    async def cut_back(self, agent, plan, need):
        """Cut down old results until ``need`` tokens are saved, keeping their whole text readable."""
        plan = self.record.light(plan, need / CALIBRATION.factor(self.route.key))
        for item in self.record.items:
            if item.index in plan.trimmed:
                await self.keep(agent, item.blocks)
        return plan

    async def keep(self, agent, blocks):
        """Save the whole text of each long result that has no readable copy yet."""
        for block in blocks:
            if (
                not isinstance(block, ToolResultBlock)
                or not self.record.long(block)
                or self.record.size(block) <= RESULT_FLOOR
                or not text_of(block.output)
                or block.id in self.saved
                or OBSERVATION.search(text_of(block.output)[-300:])
            ):
                continue
            try:
                self.saved[block.id] = await self.store_text(agent, block)
            except OSError:
                log.warning("A long tool result of session %s could not be saved", self.session_id)
                self.saved[block.id] = ""

    async def store_text(self, agent, block):
        """Where a result's whole text stays readable: by digest in the run, or in the workspace."""
        if self.tools is not None:
            key = await asyncio.to_thread(
                self.tools.save_observation, block.name, text_of(block.output), None
            )
            return f"observation/{key}"
        if agent is not None and agent.offloader is not None:
            return await agent.offloader.offload_tool_result(self.session_id, block)
        return ""

    async def finish(self, plan, window):
        found = problems(window.messages, self.record, window.history_at)
        if found:
            # A window that breaks a pairing is never sent: the record is the last legal input.
            log.error("Window of session %s is not sendable: %s", self.session_id, found)
            window.messages = self.original()
            rules = (self.record.prompt(0)[1] if self.record.prompt else None) or {}
            window.zones = dict.fromkeys(ZONES, 0)
            window.zones["Z0"] = rules.get("Z0", self.record.system_zones["Z0"])
            window.zones["Z1"] = self.tool_tokens
            window.zones["Z5"] = max(0, window.base - window.zones["Z0"] - self.tool_tokens)
        self.manifest = {
            "policy_version": POLICY_VERSION,
            "method": ESTIMATE_METHOD,
            "route": {
                "key": self.route.key,
                "window": self.route.window,
                "output": self.route.output,
                "margin": self.route.margin,
                "cap": self.route.cap,
                "card": self.route.card,
            },
            "factor": round(CALIBRATION.factor(self.route.key), 3),
            "zones": window.zones,
            "input_tokens": window.total,
            "ratio": round(window.total / self.route.cap, 3),
            "generation": self.checkpoint,
            "covered": self.cut,
            "trimmed": len(plan.trimmed),
            "level": plan.level,
            "retry": self.retried,
            "at": time.time(),
        }
        if self.committed:
            generation, before, after, size = self.committed
            await self.note(
                context=self.manifest | {"spent": dict(self.spent)},
                event_detail=f"上下文已压缩：检查点 {generation}，约 {before} → {after} tokens（摘要 {size}）",
            )
            self.committed = None
        return window

    def original(self):
        return [
            self.record.system,
            *([self.record.legacy] if self.record.legacy else []),
            *self.record.history,
        ]

    # ---------------------------------------------------------------- ensure_context
    async def compress(self, agent, model, plan, window, cap, force):
        """Summarize the older work behind a checkpoint; what is left is only cut down."""
        record = self.record
        start = plan.cut
        key = (record.revision, start)
        factor = CALIBRATION.factor(self.route.key)
        # A summary is a model call: it is made only where it can free a worthwhile share
        # of the window, once per record at one cut. A repeated input is diagnosed, not retried.
        worth = (
            force or record.coverable(start, self.tail_room(cap)) * factor >= cap * SUMMARY_SHARE
        )
        if worth and key not in self.tried:
            self.tried.add(key)
            summary, cut = await self.summarize(agent, model, start, cap, window)
            if summary is not None:
                plan = Plan(cut=cut)
                window = self.measure(plan, summary)
                await self.compact(agent, start, cut)
        limit = cap * (self.cfg.context_target_ratio if force else self.cfg.context_compress_ratio)
        if window.total > limit:
            plan = await self.cut_back(agent, plan, window.total - limit)
            window = self.measure(plan, self.text)
        for level in (1, 2):
            if window.total <= limit:
                break
            if level == 2:
                plan = await self.cut_back(agent, plan, float("inf"))
            plan = replace(plan, level=level)
            window = self.measure(plan, self.text)
        return window, plan

    async def summarize(self, agent, model, start, cap, window):
        """One summary of the work from ``start`` on, committed before a request relies on it."""
        record, config = self.record, agent.context_config
        cut = record.choose_cut(start, self.tail_room(cap))
        if cut is None:
            return None, start
        covered = sum(item.tokens for item in record.items[start:cut] if item.compressible)
        # The summary request must fit the same window beside its own answer.
        size = (
            2 * FRAMING
            + text_tokens(SUMMARY_ROLE)
            + text_tokens(config.compression_prompt)
            + (FRAMING + text_tokens(self.text) if self.text else 0)
        )
        room = model.context_size - SUMMARY_OUTPUT - self.route.margin
        fitting = None
        for item in record.items[start:cut]:
            if item.open:
                continue
            size += item.tokens - record.saving(item, SHORT_HEAD, SHORT_TAIL)
            if size > room:
                break
            fitting = item.index + 1
        if fitting is None:
            return None, start
        cut = fitting
        count = record.blocks_at(cut)
        digest = context_prefix(agent, count)
        generation = await self.store.open(
            {
                "owner": self.owner,
                "session": self.session_id,
                "revision": record.revision,
                "cursor": cut,
                "cursor_id": record.items[cut - 1].cursor,
                "messages": list(
                    dict.fromkeys(
                        item.message.id for item in record.items[start:cut] if item.compressible
                    )
                ),
                "blocks": count,
                "route": self.route.key,
                "policy_version": POLICY_VERSION,
                "tools": self.tools_digest,
                "skills": self.skills_digest,
                "summary": "",
                "estimates": {"before": window.total},
                "status": "candidate",
                "created": time.time(),
            }
        )
        if generation is None:
            return None, start

        async def generate():
            return await model.generate_structured_output(
                messages=[
                    SystemMsg(name="system", content=SUMMARY_ROLE),
                    *summary_input(record, start, cut, self.text, self.prompt(config)),
                ],
                structured_model=config.summary_schema,
            )

        try:
            if self.run and self.run["data"].get("delegation"):
                from .delegations.meter import worker_call

                response = await worker_call(
                    self.core, self.run, "context-summary", str(generation),
                    model.context_size, generate,
                )
            else:
                response = await generate()
            summary = config.summary_template.format(**response.content)
        except asyncio.CancelledError:
            await self.store.fail(self.owner, self.session_id, generation)
            raise
        except Exception as exc:  # noqa: BLE001 - the summarizer is the same provider adapter
            await self.store.fail(self.owner, self.session_id, generation)
            log.info("Summary for session %s failed: %s", self.session_id, type(exc).__name__)
            return None, start
        if response.usage is not None:
            BudgetGuard.charge(agent, response.usage, self.cfg.run_cache_weight)
            self.spent["summary_calls"] += 1
            self.spent["summary_input_tokens"] += response.usage.input_tokens
            self.spent["summary_output_tokens"] += response.usage.output_tokens
        summary += anchor_note(record.anchors(start, cut), summary)
        fresh = self.measure(Plan(cut=cut), summary)
        intact = context_prefix(agent, count) == digest
        if not intact:
            # Work arrived while the summary was written: the next request starts from a new snapshot.
            await self.store.fail(self.owner, self.session_id, generation)
            return None, start
        # A summary must stand clearly for more text than it takes, or it is not kept.
        size = text_tokens(summary)
        valid = bool(summary.strip()) and size < covered / 2 and size <= max(1500, cap * 0.25)
        committed = valid and await self.store.commit(
            self.owner,
            self.session_id,
            generation,
            parent=self.generation,
            summary=summary,
            estimates={
                "before": window.total,
                "after": fresh.total,
                "summary": size,
            },
        )
        if not committed:
            await self.store.fail(self.owner, self.session_id, generation)
            return None, start
        self.cut, self.text = cut, summary
        self.generation = self.checkpoint = generation
        self.committed = (generation, window.total, fresh.total, size)
        return summary, cut

    def tail_room(self, cap, fixed=None):
        """Base tokens the tail may keep behind a summary, for the window to land on target."""
        fixed = (self.fixed() if fixed is None else fixed) + self.tool_tokens
        share = cap * self.cfg.context_target_ratio / CALIBRATION.factor(self.route.key)
        return share - fixed - min(3000, cap * SUMMARY_SHARE)

    def fixed(self):
        zones = self.record.prompt(0)[1] if self.record.prompt else None
        return sum((zones or self.record.system_zones).values()) + self.record.legacy_tokens

    @staticmethod
    def prompt(config):
        return config.compression_prompt.replace(
            "{current_time}", datetime.now().strftime("%Y-%m-%d %H:%M")
        )

    async def compact(self, agent, start, cut):
        """Shorten the summarized rounds' long results in the record itself, once each is saved."""
        record = self.record
        for item in record.items[start:cut]:
            if not item.compressible:
                continue
            for block in item.blocks:
                if not isinstance(block, ToolResultBlock):
                    continue
                text = text_of(block.output)
                # A plugin's answer is state the model resumes by: it is never cut.
                if (
                    not record.long(block)
                    or record.size(block) <= RESULT_FLOOR
                    or not text
                    or CUT_MARK in text
                ):
                    continue
                if block.id not in self.saved and OBSERVATION.search(text[-300:]) is None:
                    try:
                        self.saved[block.id] = await self.store_text(agent, block)
                    except OSError:
                        continue
                block.output = cut_down(block, HEAD, TAIL, self.saved.get(block.id, "")).output
                record.forget([block])
                item.tokens = sum(record.size(part) for part in item.blocks)

    # ---------------------------------------------------------------- accounting
    def observed(self, route, window, usage):
        """A provider that reports no tokens says nothing about the estimate."""
        CALIBRATION.observe(route.key, window.base, getattr(usage, "input_tokens", None) or 0)

    def error(self, kind):
        return {
            "kind": kind,
            "round": self.run["data"]["round"] if self.run else None,
            "at": time.time(),
            "route": self.route.key,
            "zones": self.manifest.get("zones", {}),
            "input_tokens": self.manifest.get("input_tokens"),
            "cap": self.route.cap,
        }

    async def note(self, **changes):
        if self.run is None:
            return
        try:
            await self.core.context_note(self.run["id"], **changes)
        except SQLAlchemyError:
            # A note is for the record; it must not fail the request it describes.
            log.exception("Context note for run %s could not be written", self.run["id"])
