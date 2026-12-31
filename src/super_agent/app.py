import asyncio
import os
import secrets
import tempfile
from contextlib import asynccontextmanager
from typing import Annotated

from agentscope.app import create_app
from agentscope.app._router._credential import list_credentials
from agentscope.app._router._model import list_models
from agentscope.app._router._schema import ListCredentialsResponse, ListModelsRequest
from agentscope.app._service import ResourceAccessService
from agentscope.app.deps import get_current_user_id, get_resource_access_service
from agentscope.app.hub import GitHubMCPHub
from agentscope.app.message_bus import InMemoryMessageBus, RedisMessageBus
from agentscope.credential import DashScopeCredential
from agentscope.middleware import TracingMiddleware
from fastapi import Depends, FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import ConnectionPool
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from .assistant_workspace import assistant_workspace_routes
from .avatars import avatar_routes
from .boundary import ServiceBoundary
from .composer import composer_routes
from .context_engine import ContextEngine
from .delegations import store as delegation_store
from .delegations.api import project_collaboration
from .demo_model import DemoCredential
from .exports import export_routes
from .groups.api import group_routes
from .groups.dispatch import Dispatcher
from .groups.store import initialize_schema, schema_ready
from .hubs import ClawSkillHub
from .identity import FileSharingPolicy, Identity
from .imports import import_routes
from .library import library_routes
from .memory import ScopedAgenticMemory
from .memory_api import memory_routes
from .model_catalog import DASHSCOPE_PROVIDER, CatalogResponse, dashscope_catalog
from .office_preview import office_routes
from .permissions import LivePermissions, SessionStorage
from .plugin_api import plugin_routes
from .plugin_host import PluginTools, load_plugins
from .plugins import WorkspaceTools
from .projects import execution, local_projects, project_routes
from .records import bindings, metadata, service_engine
from .run_api import run_routes
from .run_tools import RunTools
from .runs import CoreRuns
from .settings import Settings
from .workbench import workbench_routes
from .workspaces import BoundWorkspaces, make_manager


def signing_secret(cfg):
    if cfg.download_secret:
        return cfg.download_secret.get_secret_value()
    path = cfg.data_dir / "download.key"
    if not path.exists():
        # Publish a complete mode-0600 key even if two local processes start together.
        with tempfile.NamedTemporaryFile(dir=cfg.data_dir) as tmp:
            tmp.write(secrets.token_urlsafe(48).encode())
            tmp.flush()
            try:
                os.link(tmp.name, path)
            except FileExistsError:
                pass
    return path.read_text().strip()


def build_app(
    cfg: Settings | None = None,
    *,
    message_bus=None,
    mcp_hubs=None,
    skill_hubs=None,
    enable_demo=False,
) -> FastAPI:
    cfg = cfg or Settings()
    cfg.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    secret = signing_secret(cfg)
    engine = service_engine(cfg.sql_url)
    pool = None
    if message_bus is None:
        if cfg.redis_url:
            pool = ConnectionPool.from_url(cfg.redis_url.get_secret_value(), decode_responses=True)
            message_bus = RedisMessageBus(connection_pool=pool)
        else:
            message_bus = InMemoryMessageBus()
    storage = SessionStorage(
        cfg.sql_url, engine=engine, create_tables=cfg.environment == "local", message_bus=message_bus
    )
    manager = BoundWorkspaces(make_manager(cfg), engine, cfg.trusted_mcp_annotations)
    if mcp_hubs is None:
        mcp_hubs = (
            [
                GitHubMCPHub(
                    base_url=cfg.mcp_hub_base_url,
                    api_token=(cfg.mcp_hub_token.get_secret_value() if cfg.mcp_hub_token else None),
                    timeout=cfg.hub_timeout,
                )
            ]
            if cfg.mcp_hub
            else []
        )
    if skill_hubs is None:
        skill_hubs = (
            [
                ClawSkillHub(
                    base_url=cfg.skill_hub_base_url,
                    api_token=(
                        cfg.skill_hub_token.get_secret_value() if cfg.skill_hub_token else None
                    ),
                    timeout=cfg.hub_timeout,
                )
            ]
            if cfg.skill_hub
            else []
        )

    plugins = load_plugins(cfg)
    core = CoreRuns(cfg, engine, storage, manager, message_bus, secret, plugins)

    group_worker = Dispatcher(core)

    async def middlewares(user_id, agent_id, session_id, workspace):
        run = await core.store.one(owner=user_id, active_session=session_id)
        permissions = LivePermissions(storage, user_id, agent_id, session_id)
        trace = [TracingMiddleware()] if cfg.trace else []
        assistant = agent_id == core.assistant_id(user_id)
        if run and not run["data"]["request"].get("conversation"):
            # The legacy evidenced-analysis run keeps its restricted tool set and its own limits.
            tools = RunTools(run, core, workspace)
            return [permissions, tools, *trace, core.guard(run, tools)]
        tools = RunTools(run, core, workspace) if run else None
        if tools and tools.job:
            from .delegations.meter import MemberMeter
            window = [ContextEngine(core,run,tools,(user_id,agent_id,session_id))] if cfg.context_engine and not tools.job.get("cli") else []
            return [*window,tools,permissions,MemberMeter(core,run,tools),core.guard(run,tools,assistant)]
        if tools and tools.baseline:
            # Snapshot jobs get no plugin, agentic memory, or workspace tool middleware.
            return [tools, permissions, *trace, core.guard(run, tools, assistant)]
        chain = [WorkspaceTools(engine, user_id, session_id, workspace, tools.outputs if tools else None)]
        if cfg.agentic_memory:
            chain.append(ScopedAgenticMemory(engine, user_id, agent_id, cfg.memory_async_retrieval))
        chain.extend(trace)
        if tools:
            chain.insert(0, tools)
        if run and run["data"].get("delegation"):
            from .delegations.meter import MemberMeter

            chain.append(MemberMeter(core, run))
        elif run and (cfg.multi_bot_mode == "on" or run["data"].get("collaboration")):
            from .delegations.meter import CallMeter
            from .delegations.service import eligible

            if eligible(run):
                chain.append(CallMeter(core, run))
        if (
            plugins
            and run
            and run["data"]["request"].get("conversation")
            and not run["data"].get("team")
        ):
            # A plugin's cards are answered in the chat that owns the run.
            chain.insert(0, PluginTools(plugins, execution(workspace)))
        # Explicit member runs use the same checkpoint engine as the assistant. Each
        # isolated session owns its own window, and its summary calls share the quota.
        window = (
            [ContextEngine(core, run, tools, (user_id, agent_id, session_id))]
            if cfg.context_engine and (assistant or (run and run["data"].get("delegation")))
            else []
        )
        # Every interactive agent is metered the same way: a capped run's remaining budget bounds
        # its reply, a turn of another agent keeps a runaway ceiling, autonomous work has neither.
        return [*window, permissions, *chain, *trace, core.guard(run, tools, assistant)]

    knowledge_manager = blob_store = None
    if cfg.local_rag:
        from agentscope.app.rag.blob_store import LocalBlobStore
        from agentscope.app.rag.knowledge_base_manager import CollectionPerKbManager
        from agentscope.rag import QdrantStore

        knowledge_manager = CollectionPerKbManager(
            storage=storage, vector_store=QdrantStore(path=str(cfg.data_dir / "vectors"))
        )
        blob_store = LocalBlobStore(cfg.data_dir / "blobs")

    demo_enabled = enable_demo and cfg.environment == "local"
    native = create_app(
        storage=storage,
        message_bus=message_bus,
        workspace_manager=manager,
        mcp_hubs=mcp_hubs,
        skill_hubs=skill_hubs,
        extra_agent_middlewares=middlewares,
        download_secret=secret,
        allowed_stdio_commands=cfg.allowed_stdio_commands,
        enable_scheduler=cfg.scheduler,
        enable_channel_worker=False,
        knowledge_base_manager=knowledge_manager,
        blob_store=blob_store,
        enable_index_worker=cfg.local_rag,
        extra_credentials=[DemoCredential] if demo_enabled else [],
        resource_access_policy=FileSharingPolicy(cfg.grants_file) if cfg.grants_file else None,
    )

    @asynccontextmanager
    async def lifespan(app):
        try:
            async with native.router.lifespan_context(native):
                app.state.resource_access_service = native.state.resource_access_service
                if cfg.environment == "local":
                    async with engine.begin() as conn:
                        await conn.run_sync(metadata.create_all)
                        await initialize_schema(conn)
                        await delegation_store.initialize(conn)
                await core.start(native)
                try:
                    await group_worker.start()
                    yield
                finally:
                    await group_worker.close()
                    await core.stop()
        finally:
            if pool is not None:
                await pool.aclose()
            await engine.dispose()

    app = FastAPI(title="Super Agent Harness", lifespan=lifespan)

    @app.get("/readyz", include_in_schema=False)
    async def readiness():
        try:
            async with asyncio.timeout(2):
                async with engine.connect() as conn:
                    await conn.execute(select(bindings.c.workspace).limit(1))
                    if cfg.multi_bot_mode != "off" and not await delegation_store.ready(conn):
                        return Response(status_code=503)
                    if cfg.group_mode != "off" and not await schema_ready(conn):
                        return Response(status_code=503)
                await message_bus.is_locked("harness:readiness")
        except (TimeoutError, OSError, RedisError, SQLAlchemyError):
            return Response(status_code=503)
        return Response(status_code=200)

    @app.get("/credential/", response_model=ListCredentialsResponse)
    async def visible_credentials(
        user_id: Annotated[str, Depends(get_current_user_id)],
        access: Annotated[ResourceAccessService, Depends(get_resource_access_service)],
    ):
        result = await list_credentials(user_id, access)
        if demo_enabled:
            return result
        credentials = [c for c in result.credentials if c.data.get("type") != "harness_demo"]
        return ListCredentialsResponse(credentials=credentials, total=len(credentials))

    @app.get("/model/", response_model=CatalogResponse, tags=["model"])
    async def candidate_models(
        provider: str,
        user_id: Annotated[str, Depends(get_current_user_id)],
        access: Annotated[ResourceAccessService, Depends(get_resource_access_service)],
        credential_id: str | None = None,
    ):
        if provider == "harness_demo" and not demo_enabled:
            raise HTTPException(404, "Provider not found")
        result = await list_models(ListModelsRequest(provider=provider))
        models = result.models
        if provider == DASHSCOPE_PROVIDER and credential_id:
            record = await access.resolve_credential(user_id, credential_id)
            if record.data.get("type") != DASHSCOPE_PROVIDER:
                raise HTTPException(404, "DashScope credential not found")
            models = await dashscope_catalog(
                DashScopeCredential.model_validate(record.data), models
            )
        return CatalogResponse(models=models, total=len(models))

    app.include_router(group_routes(core, group_worker))
    app.include_router(avatar_routes(storage, engine))
    app.include_router(run_routes(core))
    app.include_router(office_routes())
    app.include_router(workbench_routes(core))
    app.include_router(assistant_workspace_routes(core))
    app.include_router(project_routes(core))
    app.include_router(project_collaboration(core))
    app.include_router(composer_routes(storage, manager, engine))
    app.include_router(export_routes(storage, manager, engine, secret))
    app.include_router(library_routes(storage, manager, cfg.allowed_stdio_commands))
    app.include_router(import_routes(storage, manager, engine, native.state.skill_hubs))
    if plugins:
        app.include_router(plugin_routes(storage, manager, plugins, core))
    if cfg.agentic_memory:
        app.include_router(memory_routes(engine))
    identity = Identity(cfg)
    app.add_middleware(
        ServiceBoundary,
        identity=identity,
        storage=storage,
        runs=core.store,
        session_modes=cfg.session_permission_modes,
        core=core,
    )
    if cfg.allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cfg.allowed_origins,
            allow_headers=["Authorization", "Content-Type", "X-User-ID", "Last-Event-ID"],
            allow_methods=["GET", "POST", "PATCH", "DELETE", "PUT"],
        )

    # Preserve upstream OpenAPI paths and component definitions for off-the-shelf clients.
    local_openapi = app.openapi

    def openapi():
        if app.openapi_schema is None:
            import copy

            local_schema = local_openapi()
            schema = copy.deepcopy(native.openapi())
            schema["paths"]["/model/"] = local_schema["paths"]["/model/"]
            for path, operations in local_schema["paths"].items():
                if path not in schema["paths"]:
                    schema["paths"][path] = operations
            schema["components"]["schemas"].update(local_schema["components"]["schemas"])
            schema["info"]["title"] = app.title
            schema["x-harness"] = {
                "live_permission_mode": True,
                "session_permission_modes": list(cfg.session_permission_modes),
                "workspace_exports": True,
                "projects": True,
                "local_projects": local_projects(cfg),
                "agentic_memory": cfg.agentic_memory,
                "library_import": True,
                "composer_references": True,
                "assistant_chat": True,
                "workbench": True,
                "workbench_tasks": True,
                "assistant_workspace": True,
                "group_protocol": 1,
                "core_runs": cfg.core_runs,
                "role_delegation": True,
                "conversation_outputs": True,
                "message_edits": True,
                "bot_avatars": True,
                "managed_report": bool(
                    cfg.report_skill_dir and cfg.report_python and cfg.workspace == "local"
                ),
                "scheduler_running_on_instance": cfg.scheduler,
                "knowledge_base_enabled": knowledge_manager is not None,
                "persistent_confirmation_rules": True,
                "plugins": sorted(plugins),
                "run_policy": cfg.run_policy,
                "context_engine": cfg.context_engine,
            }
            schema["paths"] = {
                p: v for p, v in schema["paths"].items() if not p.startswith("/sop/")
            }
            for path in ("/workspace/files/edit-access", "/workspace/files/text"):
                schema["paths"].pop(path, None)
            if cfg.oidc_issuer:
                schema["components"].setdefault("securitySchemes", {})["Bearer"] = {
                    "type": "http",
                    "scheme": "bearer",
                    "bearerFormat": "JWT",
                }
                schema["security"] = [{"Bearer": []}]
            for operations in schema["paths"].values():
                for operation in operations.values():
                    if "parameters" in operation:
                        operation["parameters"] = [
                            param
                            for param in operation["parameters"]
                            if param.get("name", "").lower() != "x-user-id"
                        ]
            for path in ("/workspace/files", "/workspace/files/download-token"):
                for op in schema["paths"][path].values():
                    op["description"] = (
                        "Only committed report exports for this session are available."
                    )
            directory_get = schema["paths"]["/workspace/directories"]["get"]
            directory_get["description"] = (
                "Browse session directories. Set exports_only=true to list committed reports."
            )
            directory_get["parameters"].append(
                {
                    "name": "exports_only",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "boolean",
                        "default": False,
                        "title": "Exports Only",
                    },
                }
            )
            app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = openapi
    app.mount("/", native)
    app.state.core_runs = core
    app.state.storage = storage
    app.state.workspaces = manager
    app.state.engine = engine
    app.state.identity = identity
    return app
