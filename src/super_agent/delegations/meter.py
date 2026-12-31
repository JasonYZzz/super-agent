"""One reservation per adapter invocation, including retries and failed calls."""

import inspect
import re
import time
from contextvars import ContextVar
from decimal import Decimal

from agentscope.middleware import MiddlewareBase
from sqlalchemy import func, insert, select, update

from ..budget import weighted
from ..groups.store import digest, one
from ..records import insert_once, runs
from . import store

_worker = ContextVar("delegated_worker", default=None)


async def reserve(engine, child, reply, ordinal, window, *, worker=None):
    ref = child["data"]["delegation"]
    owner = child["owner"]
    if type(window) is not int or not 0 < window < 2**31:
        window = None
    ids = [child["id"], reply, ordinal]
    key = digest([*ids, worker] if worker else ids)
    async with engine.begin() as conn:
        row = await store.lock(conn, {"id": ref["root"], "owner": owner})
        if row["state"] not in {"running", "waiting_user"}:
            return None
        attempt = await one(conn, store.attempts, owner=owner, child=child["id"], **ref)
        if not attempt or attempt["state"] != "running":
            return None
        current = await one(conn, runs, id=child["id"], owner=owner)
        if not current or current["state"] != "running" or current["data"].get("delegation") != ref:
            return None
        if current["data"].get("project_job"):
            from .sharing import knowledge
            from .workspace import grant_for

            job = current["data"]["project_job"]
            p, _ = await grant_for(conn, owner, child["agent_id"], job["grant"], lock=True)
            approved = {
                (n["id"], n["version"]) for n in await knowledge(conn, p, child["agent_id"])
            }
            if any(tuple(pair) not in approved for pair in job.get("decisions", [])):
                return None
        scope = store.scope(row)
        if await one(conn, store.calls, id=key, **scope):
            return None
        plan = row["data"]["collaboration"]
        limit = plan.get("member_call_limit", 0)
        cap = plan.get("member_token_limit", 0)
        if limit or cap:
            calls = store.calls
            used, tokens, known = (
                await conn.execute(
                    select(func.count(), func.sum(calls.c.tokens), func.count(calls.c.tokens))
                    .select_from(calls)
                    .filter_by(**scope)
                    .where(calls.c.child != calls.c.root)
                )
            ).one()
            if limit and used >= limit:
                return None
            # Reserve the entire advertised input+output window, never an input estimate.
            # Missing legacy reservations must not free a slot in a limited plan.
            if cap and (used != known or not window or (tokens or 0) + window > cap):
                return None
        await conn.execute(
            insert(store.calls).values(
                **scope,
                id=key,
                child=child["id"],
                state="reserved",
                tokens=window,
                usage={"worker": worker} if worker else {},
            )
        )
    return key, plan.get("cache_weight")


def actual_cost(usage):
    """Only import explicit billed amounts. Never store arbitrary provider metadata."""
    metadata = getattr(usage, "metadata", None)
    fee = metadata.get("actual_cost") if isinstance(metadata, dict) else None
    if isinstance(fee, dict):
        amount, currency = fee.get("amount"), fee.get("currency")
        if (
            isinstance(currency, str)
            and re.fullmatch("[A-Z]{3}", currency)
            and isinstance(amount, str)
            and re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,12})?", amount)
        ):
            return {"currency": currency, "amount": amount}
    return None


async def settle(engine, child, key, usage, weight, *, worker=None, elapsed=None):
    # Missing usage retains the entire reservation, even across a restart.
    values = {"state": "unknown", "usage": {"cost": actual_cost(usage)}}
    if elapsed is not None and child["data"].get("project_job"):
        values["usage"]["seconds"] = round(elapsed, 6)
    if worker:
        values["usage"]["worker"] = worker
    if (
        usage
        and usage.input_tokens >= 0
        and usage.output_tokens >= 0
        and (usage.input_tokens or usage.output_tokens)
        and 0 <= (usage.cache_input_tokens or 0) <= usage.input_tokens
    ):
        values.update(state="settled", tokens=weighted(usage, weight))
        values["usage"].update(
            input=usage.input_tokens,
            output=usage.output_tokens,
            cache=usage.cache_input_tokens or 0,
        )
    async with engine.begin() as conn:
        changed = await conn.execute(
            update(store.calls)
            .filter_by(
                owner=child["owner"],
                root=child["data"].get("delegation", {}).get("root", child["id"]),
                child=child["id"],
                id=key,
                state="reserved",
            )
            .values(**values)
        )
        return bool(changed.rowcount)


async def worker_call(core, child, worker_id, call_id, window, invoke):
    """Run one non-streaming adapter call for a server-owned worker under a live member.

    The caller supplies stable server-side IDs. Never expose this as a model tool.
    Retries require distinct call IDs. Replaying a call cannot invoke the adapter twice.
    """
    if _worker.get() is not None or not worker_id or not call_id:
        raise ValueError("Worker 不能再次转派，且须提供执行与调用编号")
    worker = digest([child["id"], worker_id])
    engine = core.store.engine
    reservation = await reserve(engine, child, call_id, 1, window, worker=worker)
    if not reservation:
        raise ValueError("Worker 调用重复、超限或委托已失效")
    key, weight = reservation
    if weight is None:
        weight = core.cfg.run_cache_weight
    token = _worker.set(worker)
    usage = None
    try:
        result = await invoke()
        usage = getattr(result, "usage", None)
        return result
    finally:
        _worker.reset(token)
        await settle(engine, child, key, usage, weight, worker=worker)


async def totals(conn, row, *, leader=False):
    counted = {
        "reserved": 0,
        "settled": 0,
        "unknown": 0,
        "tokens": 0,
        "held_tokens": 0,
        "cost": None,
    }
    c = store.calls.c
    result = await conn.execute(
        select(c.state, c.tokens, c.usage)
        .filter_by(**store.scope(row))
        .where(c.child == c.root if leader else c.child != c.root)
    )
    fees = {}
    missing = False
    for state, tokens, usage in result:
        counted[state] += 1
        field = "tokens" if state == "settled" else "held_tokens"
        if counted[field] is not None:
            counted[field] = None if tokens is None else counted[field] + tokens
        fee = (usage or {}).get("cost")
        if not fee:
            missing = True
        else:
            c = fee["currency"]
            fees[c] = fees.get(c, Decimal(0)) + Decimal(fee["amount"])
    if fees and not missing:
        counted["cost"] = {k: format(v, "f") for k, v in fees.items()}
    return counted


class CallMeter(MiddlewareBase):
    """Meter the leader's initial request and review separately from its member quota."""

    def __init__(self, core, child, tools=None):
        self.tools = tools
        self.core = core
        self.child = child

    async def admission(self, engine, reply, ordinal, window):
        key = digest([self.child["id"], reply, ordinal])
        values = dict(**store.scope(self.child), id=key, child=self.child["id"], state="reserved")
        async with engine.begin() as conn:
            stmt = insert_once(store.calls, values, conn.dialect.name).returning(store.calls.c.id)
            if not (await conn.execute(stmt)).scalar_one_or_none():
                raise ValueError("负责人本次调用已登记，不能重复执行")
        return key, self.core.cfg.run_cache_weight

    async def on_model_call(self, agent, input_kwargs, next_handler):
        cli = self.child["data"].get("project_job", {}).get("cli")
        if cli:
            current = await self.core.store.one(id=self.child["id"])
            if current["data"].get("member_report"):
                from agentscope.message import TextBlock
                from agentscope.model import ChatResponse

                return ChatResponse(content=[TextBlock(text="已登记运行代理回执")], is_last=True)
        reply = agent.state.reply_id
        counter = agent.state.middle_context.setdefault("member_calls", {})
        ordinal = counter.get(reply, 0) + 1
        window = getattr(input_kwargs["current_model"], "context_size", None)
        engine = self.core.store.engine
        reservation = await self.admission(engine, reply, ordinal, window)
        counter[reply] = ordinal
        key, weight = reservation
        if weight is None:
            weight = self.core.cfg.run_cache_weight

        start = time.monotonic()

        async def finish(usage):
            await settle(engine, self.child, key, usage, weight, elapsed=time.monotonic() - start)

        try:
            if cli:
                from .adapter import run_project

                result = await run_project(self.core, self.child, self.tools)
            else:
                result = await next_handler(**input_kwargs)
        except BaseException:
            await finish(None)
            raise
        if inspect.isasyncgen(result):
            return self.stream(result, finish)
        await finish(getattr(result, "usage", None))
        return result

    @staticmethod
    async def stream(source, finish):
        settled = False
        try:
            async for chunk in source:
                if chunk.is_last and not settled:
                    await finish(chunk.usage)
                    settled = True
                yield chunk
        finally:
            try:
                if not settled:
                    await finish(None)
            finally:
                await source.aclose()


class MemberMeter(CallMeter):
    async def on_compress_context(self, agent, input_kwargs, next_handler):
        # The framework compressor calls a model outside on_model_call. Do not allow
        # implicit, unmetered requests in an isolated delegation session.
        return

    async def admission(self, engine, reply, ordinal, window):
        reservation = await reserve(engine, self.child, reply, ordinal, window)
        if not reservation:
            current = await self.core.store.one(id=self.child["id"])
            if current["state"] == "running":
                await self.core.store.move(current, "canceling", "成员调用额度不足或委托已失效")
            raise ValueError("成员调用额度不足或委托已失效")
        return reservation
