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
