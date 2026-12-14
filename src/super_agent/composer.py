"""Resources the chat composer can reference in an owned session."""

import json
from typing import Annotated

from agentscope.app._service import WorkspaceService
from fastapi import APIRouter, HTTPException, Query, Request

from .plugins import WorkspaceTools
from .projects import execution

# Run in the workspace's filesystem, including when the workspace is remote.
# Never follow links out of a selected directory or present links as references.
_LIST_DIRECTORY = """
import json
import sys
from pathlib import Path

root = Path(sys.argv[1]).resolve()
directory = root
for part in sys.argv[2].split("/") if sys.argv[2] else ():
    directory = directory / part
    if directory.is_symlink():
        break
else:
    if directory.resolve().is_relative_to(root) and directory.is_dir():
        query = sys.argv[3].casefold()
        entries = []
        for entry in directory.iterdir():
            if (
                entry.name == ".harness"
                or entry.name.startswith(".skill-staging-")
                or query not in entry.name.casefold()
                or entry.is_symlink()
            ):
                continue
            is_dir = entry.is_dir()
            if is_dir or entry.is_file():
                entries.append({"name": entry.name, "is_dir": is_dir})
        entries.sort(key=lambda entry: (not entry["is_dir"], entry["name"].casefold()))
        print(json.dumps({
            "path": str(directory),
            "entries": entries[:100],
            "truncated": len(entries) > 100,
        }))
        sys.exit(0)
sys.exit(3)
"""


def composer_routes(storage, workspaces, engine):
    routes = APIRouter(prefix="/workspace/composer", tags=["workspace"])
    service = WorkspaceService(storage, workspaces, "")

    @routes.get("/directory")
    async def list_directory(
        request: Request,
        agent_id: str,
        session_id: str,
        path: Annotated[str, Query(max_length=4096)] = "",
        q: Annotated[str, Query(max_length=512)] = "",
    ):
        if path and (
            "\\" in path
            or "\x00" in path
            or any(
                part in {"", ".", "..", ".harness"} or part.startswith(".skill-staging-")
                for part in path.split("/")
            )
        ):
            raise HTTPException(422, "Select a directory inside this workspace.")
        ws = await service.resolve(request.state.principal.owner, agent_id, session_id)
        ws = execution(ws)
        backend = ws.get_backend()
        result = await backend.exec_shell(
            [ws._python_command, "-c", _LIST_DIRECTORY, ws.workdir, path, q], timeout=5
        )
        if result.exit_code == 3:
            raise HTTPException(404, "Directory not found.")
        if not result.ok():
            raise HTTPException(503, "The workspace directory is unavailable.")
        return json.loads(result.stdout)

    @routes.get("/tools")
    async def list_tools(request: Request, agent_id: str, session_id: str):
        owner = request.state.principal.owner
        ws = await service.resolve(owner, agent_id, session_id)
        tools = await WorkspaceTools(engine, owner, session_id, ws).list_tools()
        return [{"name": tool.name, "description": tool.description} for tool in tools]

    return routes
