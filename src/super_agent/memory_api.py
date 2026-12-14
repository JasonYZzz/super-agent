from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from .memory import Body, Description, Kind, MemoryNotebook, Revision, Topic


class NoteInput(BaseModel):
    kind: Kind
    description: Description
    body: Body
    expected_revision: Revision | None = None


def memory_routes(engine):
    routes = APIRouter(prefix="/agents/{agent_id}/memory", tags=["memory"])

    async def notebook(request: Request, agent_id: str):
        viewer = request.state.principal.owner
        access = request.app.state.resource_access_service
        await access.resolve_agent(viewer, agent_id)
        return MemoryNotebook(engine, viewer, agent_id)

    Book = Annotated[MemoryNotebook, Depends(notebook)]

    @routes.get("")
    async def list_notes(book: Book, after: Topic | None = None):
        return await book.list_memories(after)

    @routes.get("/{topic}/history")
    async def versions(book: Book, topic: Topic):
        from sqlalchemy import select

        from .records import memory_history

        async with book.engine.connect() as conn:
            saved = list(
                await conn.scalars(
                    select(memory_history.c.snapshot)
                    .filter_by(**book.scope, topic=topic)
                    .order_by(memory_history.c.modified.desc())
                )
            )

        if not saved:
            try:
                saved = [await book.note_details(topic)]
            except FileNotFoundError:
                pass
        return saved

    @routes.post("/{topic}/restore")
    async def restore(book: Book, topic: Topic, revision: Revision, expected_revision: Revision):
        from sqlalchemy import select

        from .records import memory_history

        async with book.engine.connect() as conn:
            past = await conn.scalar(
                select(memory_history.c.snapshot).filter_by(
                    **book.scope, topic=topic, revision=revision
                )
            )
        if not past:
            raise HTTPException(404, "Memory version not found.")
        return await save_note(book, topic, NoteInput(**past, expected_revision=expected_revision))

    @routes.get("/{topic}")
    async def get_note(book: Book, topic: Topic):
        try:
            return await book.note_details(topic)
        except FileNotFoundError as exc:
            raise HTTPException(404, "Memory topic not found.") from exc

    @routes.put("/{topic}")
    async def save_note(book: Book, topic: Topic, note: NoteInput):
        try:
            revision = await book.save_memory(topic=topic, **note.model_dump())
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"revision": revision}

    @routes.delete("/{topic}", status_code=204)
    async def delete_note(book: Book, topic: Topic, expected_revision: Revision):
        try:
            await book.forget_memory(topic, expected_revision)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    return routes
