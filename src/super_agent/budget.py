"""Weighted usage accounting and a budget guard that is checked before each model call."""

from agentscope.event import ModelCallEndEvent, ReplyStartEvent
from agentscope.message import AssistantMsg, HintBlock, Usage
from agentscope.middleware import MiddlewareBase
from agentscope.tool import ToolChoice

HINT_SOURCE = '{"label": "System", "sublabel": "Task Budget"}'
CALLS = "calls:"
FORCED = "forced:"
WARNED = "warned:"

TASK_FORCED = (
    "<system-reminder>本次任务的执行预算已用完，本轮不会再执行普通工具。"
    "任务已经完成就立即调用 submit_conclusion 提交最终回答；还没完成就不要再输出正文，"
    "只用不超过 200 字说明已完成的步骤和还差什么，然后结束。</system-reminder>"
)
CHAT_FORCED = (
    "<system-reminder>本次回复的执行预算已用完。"
    "请立即根据已有信息给出最终回答，不要再调用工具。</system-reminder>"
)
TASK_SOFT = (
    "<system-reminder>本次任务的执行预算已使用约 {percent}%。"
    "请优先完成核心交付，不要再重复输出或做无关的探索。</system-reminder>"
)
CHAT_SOFT = (
    "<system-reminder>本次回复的执行预算已使用约 {percent}%。请尽快给出最终回答。</system-reminder>"
)


def weighted(usage, cache_weight):
    """Billable-equivalent tokens: cache reads are discounted, everything else counts in full."""
    if not usage:
        return 0
    cached = min(usage.cache_input_tokens or 0, usage.input_tokens)
    return usage.input_tokens + usage.output_tokens - round(cached * (1 - cache_weight))


def _retire_hints(agent):
    """Drop hints this guard injected for an earlier reply, and messages that only carried one."""
    kept = []
    for message in agent.state.context:
        content = getattr(message, "content", None)
        if isinstance(content, list):
            content[:] = [
                block
                for block in content
                if not (isinstance(block, HintBlock) and block.source == HINT_SOURCE)
            ]
            if not content:
                continue
        kept.append(message)
    agent.state.context[:] = kept


class BudgetGuard(MiddlewareBase):
    """Count what each reply spends, and bound it only where a policy sets a limit.

    Every reply is metered in weighted tokens. With a limit, a run's is what is left of its task
    budget, so that budget is enforced before each model call instead of only between replies:
    past it the model may still call ``done_tools``, and a reply with none is closed with a
    text-only answer. Without one, as for an autonomous run, the counts are only reported.
"""

    def __init__(
        self,
        limit,
        cache_weight,
        soft_ratio,
        done_tools=(),
        task=False,
        on_forced=None,
    ):
        self.limit = limit
        self.cache_weight = cache_weight
        self.soft_ratio = soft_ratio
        self.soft = limit * soft_ratio if limit is not None else None
        self.done_tools = sorted(done_tools)
        self.task = task
        self.on_forced = on_forced

    @staticmethod
    def charge(agent, usage, cache_weight):
        """Add a model call made outside the reply loop, such as a summary, to this reply's cost."""
        if usage is None:
            return
        state = agent.state.middle_context.setdefault(BudgetGuard.__name__, {})
        state[agent.state.reply_id] = state.get(agent.state.reply_id, 0) + weighted(
            usage, cache_weight
        )
        state[CALLS] = state.get(CALLS, 0) + 1
        reply = agent.state.get_reply_message(agent.name)
        if reply is not None:
            reply.append_usage(
                Usage(
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                    cache_input_tokens=usage.cache_input_tokens or 0,
                    cache_creation_input_tokens=usage.cache_creation_input_tokens or 0,
                )
            )

    async def on_reply(self, agent, input_kwargs, next_handler):
        key = await self.get_middleware_key()
        async for event in next_handler(**input_kwargs):
            if isinstance(event, ReplyStartEvent):
                # A new reply starts afresh, so the previous reply's hints must not leak into it.
                _retire_hints(agent)
                agent.state.middle_context[key] = {event.reply_id: 0, CALLS: 0}
            elif isinstance(event, ModelCallEndEvent):
                state = agent.state.middle_context.setdefault(key, {})
                state[event.reply_id] = state.get(event.reply_id, 0) + weighted(
                    event, self.cache_weight
                )
                state[CALLS] = state.get(CALLS, 0) + 1
            yield event

    @staticmethod
    def _hint(agent, text):
        block = HintBlock(hint=text, source=HINT_SOURCE)
        context = agent.state.context
        if (
            context
            and context[-1].role == "assistant"
            and context[-1].name == agent.name
            and context[-1].id == agent.state.reply_id
        ):
            context[-1].content.append(block)
        else:
            context.append(
                AssistantMsg(id=agent.state.reply_id, name=agent.name, content=[block])
            )

    async def on_reasoning(self, agent, input_kwargs, next_handler):
        key = await self.get_middleware_key()
        reply_id = agent.state.reply_id
        state = agent.state.middle_context.setdefault(key, {})
        used = state.get(reply_id, 0)
        if self.limit is not None and used >= self.limit:
            if state.get(FORCED) != reply_id:
                state[FORCED] = reply_id
                self._hint(
                    agent,
                    TASK_FORCED if self.task else CHAT_FORCED,
                )
                if self.on_forced is not None:
                    await self.on_forced()
            input_kwargs["tool_choice"] = (
                ToolChoice(mode="auto", tools=self.done_tools)
                if self.done_tools
                else ToolChoice(mode="none")
            )
        elif self.soft is not None and used >= self.soft and state.get(WARNED) != reply_id:
            state[WARNED] = reply_id
            self._hint(
                agent,
                (TASK_SOFT if self.task else CHAT_SOFT).format(percent=round(self.soft_ratio * 100)),
            )
        async for event in next_handler(**input_kwargs):
            yield event
