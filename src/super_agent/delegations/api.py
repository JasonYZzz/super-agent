"""Authenticated collaboration operations, scoped to an existing project."""

from fastapi import APIRouter

from . import artifacts, channels, handoff, operations, roles, sharing, workspace


def project_collaboration(core):
    router = APIRouter(prefix="/project-collaboration", tags=["project collaboration"])
    workspace.routes(router, core)
    artifacts.routes(router, core)
    handoff.routes(router, core)
    sharing.routes(router, core)
    roles.routes(router, core)
    channels.routes(router, core)
    operations.routes(router, core)
    return router
