import hashlib
import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from agentscope.app.workspace_manager import (
    DockerWorkspaceManager,
    IsolationPolicy,
    K8sWorkspaceManager,
    LocalWorkspaceManager,
    WorkspaceManagerBase,
)
from agentscope.mcp import HttpMCPConfig, MCPClient
from sqlalchemy import select

from .projects import project_workspace
from .records import bindings, insert_once
from .run_files import BRIEF_TEMPLATES
from .settings import Settings

log = logging.getLogger(__name__)


def make_manager(cfg: Settings):
    mcps = (
        [
            MCPClient(
                name="enterprise",
                mcp_config=HttpMCPConfig(url=cfg.mcp_url),
                is_stateful=False,
                trust_annotations="enterprise" in cfg.trusted_mcp_annotations,
            )
        ]
        if cfg.mcp_url
        else []
    )
    options = {
        "ttl": cfg.workspace_ttl,
        "default_mcps": mcps,
        "skill_paths": [
            str(Path(__file__).parent / "skills" / name)
            for name in ("reporting", "evidence-analysis", *BRIEF_TEMPLATES)
        ],
    }
    root = str((cfg.workspace_dir or cfg.data_dir / "workspaces").resolve())
    if cfg.workspace == "local":
        return LocalWorkspaceManager(root, isolation=IsolationPolicy.PER_AGENT, **options)
    if cfg.workspace == "docker":
        return DockerWorkspaceManager(
            root, isolation=IsolationPolicy.PER_SESSION, base_image=cfg.sandbox_image, **options
        )
    return K8sWorkspaceManager(
        isolation=IsolationPolicy.PER_SESSION,
        namespace=cfg.sandbox_namespace,
        image=cfg.sandbox_image,
        service_account=cfg.sandbox_service_account,
        storage_size=cfg.sandbox_storage_size,
        storage_class=cfg.sandbox_storage_class,
        resources={
            "requests": {"cpu": "100m", "memory": "256Mi"},
            "limits": {"cpu": "1", "memory": "1Gi"},
        },
        delete_pvc_on_close=False,
        **options,
    )


class BoundWorkspaces(WorkspaceManagerBase):
    """Verify a volume marker against SQL before returning an existing binding."""

    def __init__(self, native, engine, trusted_mcp_annotations=()):
        super().__init__()
        self.native = native
        self.engine = engine
        self.trusted_mcp_annotations = frozenset(trusted_mcp_annotations)

    def bind_storage(self, storage):
        self.native.bind_storage(storage)

    async def assign_workspace_id(self, **kwargs):
        return await self.native.assign_workspace_id(**kwargs)

    async def __aenter__(self):
        await self.native.__aenter__()
        return self

    async def __aexit__(self, *exc):
        await self.native.__aexit__(*exc)

    async def close(self, workspace_id):
        await self.native.close(workspace_id)

    async def close_all(self):
        await self.native.close_all()

    def workspace_agent(self,agent_id,session_id,workspace_id):
        # The local SDK resolves its root from agent_id even for separate session IDs.
        if isinstance(self.native, LocalWorkspaceManager) and workspace_id and workspace_id.startswith("job-"):
            if workspace_id!="job-"+session_id or len(session_id)!=32 or any(c not in "0123456789abcdef" for c in session_id):
                raise PermissionError("Invalid job workspace binding")
            return workspace_id
        return agent_id

    async def get_workspace(self, user_id, agent_id, session_id, workspace_id=None):
        ws = await self.native.get_workspace(user_id, self.workspace_agent(agent_id,session_id,workspace_id), session_id, workspace_id)
        verified = await self._verify_workspace(ws, user_id, agent_id, session_id)
        return await project_workspace(self.engine, verified, user_id, session_id)

    @asynccontextmanager
    async def lease_workspace(self, user_id, agent_id, session_id, workspace_id=None):
        async with self.native.lease_workspace(
            user_id=user_id,
            agent_id=self.workspace_agent(agent_id,session_id,workspace_id),
            session_id=session_id,
            workspace_id=workspace_id,
        ) as ws:
            verified = await self._verify_workspace(ws, user_id, agent_id, session_id)
            yield await project_workspace(self.engine, verified, user_id, session_id)

    async def _verify_workspace(self, ws, user_id, agent_id, session_id):
        wid = ws.workspace_id
        backend = ws.get_backend()
        suffix = hashlib.sha256(wid.encode()).hexdigest()
        path = backend.join_path(ws.workdir, ".harness", suffix)
        async with self.engine.begin() as conn:
            # Existing workspaces use a read-only fast path, including concurrent API replicas.
            query = select(bindings).filter_by(workspace=wid)
            row = (await conn.execute(query)).mappings().one_or_none()
            if row is None:
                marker = secrets.token_hex(32)
                stmt = insert_once(
                    bindings,
                    {"workspace": wid, "owner": user_id, "marker": marker},
                    conn.dialect.name,
                ).returning(bindings.c.workspace)
                if (await conn.execute(stmt)).scalar_one_or_none() is not None:
                    await backend.write_file(path, marker.encode())
                    return await self._apply_mcp_policy(ws, agent_id, session_id)
                row = (await conn.execute(query)).mappings().one()
            if row["owner"] != user_id:
                raise PermissionError("Workspace owner mismatch")
            if (
                not await backend.file_exists(path)
                or await backend.read_file(path) != row["marker"].encode()
            ):
                log.error("Workspace mount identity mismatch workspace=%s", wid)
                raise RuntimeError("Workspace storage unavailable: restore the original volume")
        return await self._apply_mcp_policy(ws, agent_id, session_id)

    async def _apply_mcp_policy(self, ws, agent_id, session_id):
        for client in await ws.list_mcps(agent_id=agent_id, session_id=session_id):
            client.trust_annotations = client.name in self.trusted_mcp_annotations
        return ws
