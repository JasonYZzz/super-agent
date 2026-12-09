"""Keep the session's permission mode current across running tools and stale checkpoints."""

from agentscope.app._bus_ops import publish_session_event
from agentscope.app.message_bus import MessageBusKeys
from agentscope.app.storage import AsyncSQLAlchemyStorage
from agentscope.app.storage._sql._tables import SessionRow
from agentscope.event import CustomEvent
from agentscope.middleware import MiddlewareBase
from agentscope.permission import PermissionMode
from sqlalchemy import select


class SessionStorage(AsyncSQLAlchemyStorage):
    def __init__(self, *args, message_bus, **kwargs):
        super().__init__(*args, **kwargs)
        self.bus = message_bus

    def _write_lock(self, session_id):
        return self.bus.acquire_lock(f"harness:session-write:{session_id}")

    async def permission_mode(self, user_id, agent_id, session_id):
        mode = SessionRow.payload["state"]["permission_context"]["mode"].as_string()
        async with self._session() as db:
            row = (
                await db.execute(
                    select(mode).filter_by(id=session_id, user_id=user_id, agent_id=agent_id)
                )
            ).one()
        return PermissionMode(row[0] or "default")

    async def set_permission_mode(self, user_id, agent_id, session_id, mode):
        async with (
            self.bus.acquire_lock(MessageBusKeys.session_config_lock(session_id)),
            self._write_lock(session_id),
        ):
            record = await self.get_session(user_id, agent_id, session_id)
            if record is None or record.agent_id != agent_id:
                return None
            record.state.permission_context.mode = mode
            await super().update_session_state(user_id, agent_id, session_id, record.state)
        await publish_session_event(
            self.bus,
            session_id,
            CustomEvent(name="session_updated", value={}).model_dump(mode="json"),
            require_live_delivery=False,
        )
        return record

    async def update_session_state(self, user_id, agent_id, session_id, state):
        async with self._write_lock(session_id):
            # A worker may have started before the user changed modes. Keep all
            # its new messages and rules, but never roll back the user's choice.
            mode = await self.permission_mode(user_id, agent_id, session_id)
            context = state.permission_context.model_copy(update={"mode": mode})
            snapshot = state.model_copy(update={"permission_context": context})
            await super().update_session_state(user_id, agent_id, session_id, snapshot)

    async def upsert_session(
        self, user_id, agent_id, config, state=None, session_id=None, *args, **kwargs
    ):
        # Native config-only writes (including auto-naming) also rewrite the JSON payload.
        if session_id is None:
            return await super().upsert_session(
                user_id, agent_id, config, state, session_id, *args, **kwargs
            )
        async with self._write_lock(session_id):
            return await super().upsert_session(
                user_id, agent_id, config, state, session_id, *args, **kwargs
            )


class LivePermissions(MiddlewareBase):
    def __init__(self, storage, user_id, agent_id, session_id):
        self.storage = storage
        self.scope = (user_id, agent_id, session_id)

    async def on_check_permission(self, agent, input_kwargs, next_handler):
        agent.state.permission_context.mode = await self.storage.permission_mode(*self.scope)
        return await next_handler(**input_kwargs)
