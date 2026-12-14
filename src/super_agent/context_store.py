"""Session checkpoints: a summary of older work, relied on only once it is committed."""

from sqlalchemy import func, select, update

from .records import context_checkpoints, context_pointer, insert_once

META = (
    "generation",
    "parent",
    "revision",
    "cursor",
    "cursor_id",
    "messages",
    "blocks",
    "route",
    "policy_version",
    "tools",
    "skills",
    "estimates",
    "status",
    "created",
)


class Conflict(Exception):
    """Another writer moved the session's pointer first."""


class ContextStore:
    def __init__(self, engine):
        self.engine = engine

    async def pointer(self, conn, owner, session):
        return (
            await conn.execute(
                select(context_pointer.c.generation).filter_by(owner=owner, session=session)
            )
        ).scalar_one_or_none()

    async def latest(self, owner, session):
        """The checkpoint the session resumes from, with its summary."""
        async with self.engine.connect() as conn:
            generation = await self.pointer(conn, owner, session)
            if generation is None:
                return None
            row = (
                (
                    await conn.execute(
                        select(*context_checkpoints.c).filter_by(
                            owner=owner,
                            session=session,
                            generation=generation,
                            status="committed",
                        )
                    )
                )
                .mappings()
                .one_or_none()
            )
            return dict(row) if row else None

    async def history(self, owner, session, limit=5):
        """Checkpoint metadata only: no summary text."""
        async with self.engine.connect() as conn:
            rows = await conn.execute(
                select(*(context_checkpoints.c[name] for name in META))
                .filter_by(owner=owner, session=session)
                .order_by(context_checkpoints.c.generation.desc())
                .limit(limit)
            )
            return [dict(row) for row in rows.mappings()]

    async def open(self, values):
        """Register a candidate one generation after all the session has. It stays unread.

        A failed or abandoned candidate keeps its number, so a later attempt never collides
        with it and the pointer still moves only from the checkpoint it was read at.
        """
        async with self.engine.begin() as conn:
            owner, session = values["owner"], values["session"]
            parent = await self.pointer(conn, owner, session)
            last = (
                await conn.execute(
                    select(func.max(context_checkpoints.c.generation)).filter_by(
                        owner=owner, session=session
                    )
                )
            ).scalar_one_or_none()
            generation = max(parent or 0, last or 0) + 1
            row = {**values, "generation": generation, "parent": parent}
            accepted = await conn.execute(insert_once(context_checkpoints, row, conn.dialect.name))
            return generation if accepted.rowcount else None

    async def commit(self, owner, session, generation, *, parent, summary, estimates):
        """Make a candidate the session's checkpoint, unless the pointer moved since it was read."""
        try:
            async with self.engine.begin() as conn:
                changed = await conn.execute(
                    update(context_checkpoints)
                    .filter_by(
                        owner=owner, session=session, generation=generation, status="candidate"
                    )
                    .values(status="committed", summary=summary, estimates=estimates)
                )
                if not changed.rowcount:
                    raise Conflict
                moved = await conn.execute(
                    update(context_pointer)
                    .filter_by(owner=owner, session=session, generation=parent or 0)
                    .values(generation=generation)
                )
                if not moved.rowcount:
                    inserted = await conn.execute(
                        insert_once(
                            context_pointer,
                            {"owner": owner, "session": session, "generation": generation},
                            conn.dialect.name,
                        )
                    )
                    if not inserted.rowcount:
                        raise Conflict
        except Conflict:
            await self.fail(owner, session, generation)
            return False
        return True

    async def fail(self, owner, session, generation):
        async with self.engine.begin() as conn:
            await conn.execute(
                update(context_checkpoints)
                .filter_by(owner=owner, session=session, generation=generation, status="candidate")
                .values(status="failed")
            )

    async def recover(self, before):
        """Candidates no run is waiting for any more are closed before anything is dispatched."""
        async with self.engine.begin() as conn:
            await conn.execute(
                update(context_checkpoints)
                .filter(
                    context_checkpoints.c.status == "candidate",
                    context_checkpoints.c.created < before,
                )
                .values(status="failed")
            )
