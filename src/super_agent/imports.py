"""Import resources into the viewer's library before installing them in any workspace."""

import re
from datetime import UTC, datetime
from typing import Annotated

import frontmatter
from agentscope.app._router._schema import AddSkillsFromLibraryRequest, MCPView, SkillView
from agentscope.app._router._workspace import add_skills_from_library
from agentscope.app._service import WorkspaceService
from agentscope.app._service._workspace import UploadManifest
from agentscope.app.hub import SkillArchive
from agentscope.app.storage import MCPRecord, SkillRecord
from agentscope.app.storage._sql._mappers import _from_record
from agentscope.app.storage._sql._tables import MCPRow, SkillRow
from agentscope.mcp import MCPClient
from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool
from yaml import YAMLError

from .records import skill_archives
from .skill_import import validate_library_manifest, zip_skill_parts


class UploadedSkills:
    """Archive source for the SDK's existing from-library installer."""

    def __init__(self, engine):
        self.engine = engine

    async def download(self, user_id, card_id, version=None):
        query = (
            select(skill_archives.c.archive)
            .join(SkillRow, SkillRow.id == skill_archives.c.skill_id)
            .where(SkillRow.id == card_id, SkillRow.user_id == user_id)
        )
        async with self.engine.connect() as conn:
            archive = (await conn.execute(query)).scalar_one_or_none()
        if archive is None:
            raise ValueError("Uploaded skill archive is missing.")

        async def stream():
            yield archive

        return SkillArchive("tar", stream())


def import_routes(storage, workspaces, engine, hubs):
    routes = APIRouter(tags=["library"])
    service = WorkspaceService(storage, workspaces, "")
    sources = {**hubs, "": UploadedSkills(engine)}

    @routes.post("/mcp/import", status_code=201)
    async def import_mcps(
        request: Request, clients: Annotated[list[MCPClient], Field(min_length=1, max_length=100)]
    ) -> list[MCPView]:
        owner = request.state.principal.owner
        now = datetime.now(UTC).replace(tzinfo=None)
        records = [
            MCPRecord(user_id=owner, client=c, created_at=now, updated_at=now) for c in clients
        ]
        try:
            async with AsyncSession(engine) as session, session.begin():
                session.add_all([_from_record(MCPRow, record) for record in records])
        except IntegrityError as exc:
            raise HTTPException(409, "Duplicate MCP name. No MCPs were imported.") from exc
        return [MCPView.from_record(record) for record in records]

    @routes.post("/skill/import", status_code=201)
    async def import_skill(
        request: Request,
        manifest: Annotated[str | None, Form()] = None,
        files: Annotated[list[UploadFile] | None, File()] = None,
        archive: Annotated[UploadFile | None, File()] = None,
    ) -> SkillView:
        try:
            if archive is not None:
                if manifest is not None or files is not None:
                    raise ValueError("Send a ZIP or a folder upload.")
                parsed, files = await run_in_threadpool(zip_skill_parts, archive.file)
            else:
                if manifest is None or files is None:
                    raise ValueError("Choose a ZIP, SKILL.md, or a skill folder.")
                parsed = UploadManifest.model_validate_json(manifest)
            skill_path = validate_library_manifest(parsed, len(files))
            paths = [entry.path for entry in parsed.entries]
            index = paths.index(skill_path)
            upload = files[index]
            raw = await upload.read(parsed.entries[index].size + 1)
            if len(raw) != parsed.entries[index].size:
                raise ValueError("SKILL.md size differs from its manifest.")
            markdown = raw.decode("utf-8-sig")
            post = frontmatter.loads(markdown)
            name, description = post.get("name"), post.get("description")
            if not isinstance(name, str) or not re.fullmatch(r"[\w-]{1,128}", name):
                raise ValueError(
                    "SKILL.md needs a name of 1–128 letters, digits, underscores or dashes."
                )
            if not isinstance(description, str) or not description.strip():
                raise ValueError("SKILL.md needs a description in its front matter.")
            await upload.seek(0)
            for entry in parsed.entries:
                entry.path = f"{name}/{entry.path.split('/', 1)[1]}"
            tar = bytearray()
            async for chunk in service.tar_stream(parsed, files):
                tar.extend(chunk)
        except (ValueError, YAMLError) as exc:
            raise HTTPException(422, str(exc)) from exc
        now = datetime.now(UTC).replace(tzinfo=None)
        record = SkillRecord(
            user_id=request.state.principal.owner,
            name=name,
            markdown=markdown,
            description=description.strip(),
            created_at=now,
            updated_at=now,
        )
        record.card_id = record.id
        try:
            async with AsyncSession(engine) as session, session.begin():
                session.add(_from_record(SkillRow, record))
                await session.flush()
                await session.execute(
                    skill_archives.insert().values(skill_id=record.id, archive=bytes(tar))
                )
        except IntegrityError as exc:
            raise HTTPException(409, "A skill with this name is already in your library.") from exc
        return SkillView.from_record(record)

    @routes.post("/workspace/skill/from-library", status_code=201)
    async def install_skills(
        request: Request, body: AddSkillsFromLibraryRequest, agent_id: str, session_id: str
    ):
        return await add_skills_from_library(
            body, agent_id, session_id, request.state.principal.owner, storage, service, sources
        )

    return routes
