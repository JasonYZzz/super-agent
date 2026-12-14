"""Native directory browsing and receipt-filtered report downloads."""

import time
from pathlib import PurePosixPath

import jwt
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select

from .plugins import read_verified
from .records import receipt, reports


def export_routes(storage, workspaces, engine, secret):
    routes = APIRouter(prefix="/workspace")

    async def owned(owner, agent, session):
        record = await storage.get_session(owner, agent, session)
        if not record:
            raise HTTPException(404, "Session not found")
        return record

    @routes.get("/directories")
    async def directories(
        request: Request,
        agent_id: str,
        session_id: str,
        path: str = "",
        exports_only: bool = False,
    ):
        owner = request.state.principal.owner
        session = await owned(owner, agent_id, session_id)
        if not exports_only:
            ws = await workspaces.get_workspace(
                owner, agent_id, session_id, session.config.workspace_id
            )
            backend = ws.get_backend()
            target = backend.abspath(path, cwd=ws.workdir)
            entry = await backend.stat(target)
            if entry is None:
                raise HTTPException(404, "Directory not found")
            if not entry.is_dir:
                raise HTTPException(400, "Requested path is a file")
            return {
                "path": target,
                "entries": [
                    {
                        "name": item.name,
                        "is_dir": item.is_dir,
                        "size_bytes": item.size_bytes,
                        "updated_at": item.mtime,
                    }
                    for item in await backend.scandir(target)
                ],
            }
        root = f"artifacts/{session_id}"
        path = path.strip("/")
        if path in ("", "."):
            entries = [{"name": "artifacts", "is_dir": True}]
        elif path == "artifacts":
            entries = [{"name": session_id, "is_dir": True}]
        elif path == root:
            async with engine.connect() as conn:
                rows = (
                    await conn.execute(
                        select(reports)
                        .filter_by(owner=owner, session=session_id)
                        .order_by(reports.c.path)
                    )
                ).mappings()
                entries = [
                    {
                        "name": PurePosixPath(r["path"]).name,
                        "is_dir": False,
                        "size_bytes": r["size"],
                    }
                    for r in rows
                ]
        else:
            raise HTTPException(404, "Directory not exported")
        return {"path": path, "entries": entries}

    @routes.post("/files/download-token")
    async def mint(request: Request, agent_id: str, session_id: str, path: str):
        owner = request.state.principal.owner
        await owned(owner, agent_id, session_id)
        if not await receipt(engine, owner, session_id, path):
            raise HTTPException(404, "Report not published")
        expiry = int(time.time()) + 60
        token = jwt.encode(
            {
                "aud": "harness-download",
                "sub": owner,
                "agent": agent_id,
                "session": session_id,
                "path": path,
                "exp": expiry,
            },
            secret,
            algorithm="HS256",
        )
        return {"token": token, "expires_at": expiry}

    @routes.get("/files")
    async def download(
        request: Request,
        agent_id: str,
        session_id: str,
        path: str,
        token: str | None = None,
        download: bool = False,
    ):
        if token is not None:
            try:
                claims = jwt.decode(
                    token,
                    secret,
                    algorithms=["HS256"],
                    audience="harness-download",
                    options={"require": ["exp", "sub", "agent", "session", "path"]},
                )
                if (claims["agent"], claims["session"], claims["path"]) != (
                    agent_id,
                    session_id,
                    path,
                ):
                    raise jwt.InvalidTokenError()
            except jwt.PyJWTError as exc:
                raise HTTPException(401, "Download token invalid or expired") from exc
            owner = claims["sub"]
        else:
            owner = request.state.principal.owner
        session = await owned(owner, agent_id, session_id)
        record = await receipt(engine, owner, session_id, path)
        if record is None:
            raise HTTPException(404, "Report not published")
        ws = await workspaces.get_workspace(
            owner, agent_id, session_id, session.config.workspace_id
        )
        backend = ws.get_backend()
        try:
            data = await read_verified(backend, backend.join_path(ws.workdir, path), record)
        except (ValueError, OSError) as exc:
            raise HTTPException(409, "Committed report could not be verified") from exc
        return Response(
            data,
            media_type="text/plain; charset=utf-8"
            if path.endswith(".md")
            else "application/octet-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "ETag": f'"{record["digest"]}"',
                "Content-Disposition": f'attachment; filename="report{PurePosixPath(path).suffix}"'
                if download
                else "inline",
            },
        )

    return routes
