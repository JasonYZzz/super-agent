from agentscope._utils._common import _describe_exception
from agentscope.app._service import WorkspaceService
from fastapi import APIRouter, Request
from pydantic import BaseModel


class AddMCPsRequest(BaseModel):
    mcp_ids: list[str]


def library_routes(storage, workspaces, allowed_stdio_commands):
    routes = APIRouter(prefix="/workspace")
    workspace_service = WorkspaceService(storage, workspaces, "")

    @routes.post("/mcp/from-library", status_code=201)
    async def add_mcps(
        request: Request,
        body: AddMCPsRequest,
        agent_id: str,
        session_id: str,
    ):
        owner = request.state.principal.owner
        workspace = await workspace_service.resolve(owner, agent_id, session_id)
        present = {
            client.name
            for client in await workspace.list_mcps(
                agent_id=agent_id,
                session_id=session_id,
            )
        }
        added = []
        failed = {}
        for mcp_id in body.mcp_ids:
            record = await storage.get_mcp(owner, mcp_id)
            if record is None:
                failed[mcp_id] = "Not in your library."
                continue
            if not record.enabled:
                failed[record.client.name] = "Enable it in your MCP library first."
                continue
            if record.client.name in present:
                continue
            config = record.client.mcp_config
            if (
                allowed_stdio_commands is not None
                and config.type == "stdio_mcp"
                and config.command not in allowed_stdio_commands
            ):
                failed[record.client.name] = (
                    f"Stdio MCP command {config.command!r} is not in "
                    "this service's allowed stdio commands."
                )
                continue
            try:
                await workspace.add_mcp(
                    record.client,
                    agent_id=agent_id,
                    session_id=session_id,
                )
            except Exception as exc:  # noqa: BLE001
                failed[record.client.name] = _describe_exception(exc)
                continue
            added.append(record.client.name)
        return {"added": added, "failed": failed}

    return routes
