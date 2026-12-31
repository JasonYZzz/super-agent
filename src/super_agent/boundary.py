"""Authenticate before all native routes. Treat session bindings and pending calls as server state."""

import json
import logging

from agentscope.event import ExternalExecutionResultEvent, UserConfirmResultEvent
from agentscope.message import Msg
from agentscope.permission import PermissionMode
from fastapi import HTTPException
from pydantic import ValidationError
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from .runs import ClientTools

log = logging.getLogger("uvicorn.error.harness")


class ServiceBoundary(BaseHTTPMiddleware):
    def __init__(self, app, identity, storage, session_modes, runs, core):
        super().__init__(app)
        self.runs = runs
        self.core = core
        self.identity = identity
        self.storage = storage
        self.session_modes = session_modes

    async def dispatch(self, request, call_next):
        path = request.scope["path"].rstrip("/")
        # Canonical paths keep the protected export routes ahead of the upstream mount.
        if path in {
            "/workspace/files",
            "/workspace/files/download-token",
            "/workspace/directories",
        }:
            request.scope["path"] = path
        if path == "/readyz" and request.method == "GET":
            return await call_next(request)
        try:
            if (
                request.method == "GET"
                and path == "/workspace/files"
                and "token" in request.query_params
            ):
                return await call_next(request)
            from .groups.remote import device_principal
            principal = await device_principal(self.core,request)
            if principal is None:
                principal = await self.identity.authenticate(request)
            elif not self.identity.keys:
                # A pairing never relaxes local-mode Host, Origin or peer checks.
                await self.identity.authenticate(request)
            request.state.principal = principal
            headers = [(k, v) for k, v in request.scope["headers"] if k.lower() != b"x-user-id"]
            request.scope["headers"] = [*headers, (b"x-user-id", principal.owner.encode())]
            if path == "/sop" or path.startswith("/sop/"):
                raise HTTPException(404, "Feature not enabled")
            if path in {
                "/workspace/files/edit-access",
                "/workspace/files/text",
            }:
                raise HTTPException(404, "Workspace file editing is not enabled")
            if (
                path.startswith(
                    (
                        "/channels",
                        "/credential",
                        "/schedule",
                        "/realtime",
                        "/voice-profile",
                    )
                )
                and request.method not in {"GET", "HEAD"}
                and not principal.admin
            ):
                raise HTTPException(403, "Administrative scope required")
            if (
                request.method in {"POST", "PATCH", "PUT"}
                and (
                    path == "/sessions"
                    or path.startswith(("/sessions/", "/chat/queue"))
                    or path == "/chat"
                )
                and not path.endswith("/interrupt")
            ):
                raw = await request.body()
                body = json.loads(raw)
                if not isinstance(body, dict):
                    raise ValueError()
                if body.get("workspace_id") is not None:
                    raise HTTPException(403, "Workspace assigned by service")
                if (
                    body.get("permission_mode") is not None
                    and body["permission_mode"] not in self.session_modes
                ):
                    raise HTTPException(403, "Unsupported permission mode")
                if (
                    request.method == "PATCH"
                    and path.startswith("/sessions/")
                    and path.count("/") == 2
                    and set(body) == {"permission_mode"}
                    and body["permission_mode"] is not None
                ):
                    agent_id = request.query_params.get("agent_id")
                    if not agent_id:
                        raise HTTPException(422, "Missing agent_id")
                    changed = await self.storage.set_permission_mode(
                        principal.owner, agent_id, path.rsplit("/", 1)[1],
                        PermissionMode(body["permission_mode"]),
                    )
                    if changed is None:
                        raise HTTPException(404, "Session not found")
                    record, parked = changed
                    if parked:
                        self.core.recheck(principal.owner, agent_id, record.id, parked)
                    return JSONResponse(record.model_dump(mode="json"))
                if path == "/chat" or path.startswith("/chat/queue"):
                    await self.validate_chat(body, principal.owner)
                    tools = ClientTools.model_validate(body)
                    if tools.client_builtin_tools or tools.client_external_tools:
                        await self.core.remember_client_tools(body["session_id"], tools.model_dump())
            if path == "/workspace/status" and request.query_params.get("cwd"):
                raise HTTPException(403, "Workspace root is managed by the service")
        except (ValueError, TypeError, KeyError, ValidationError):
            return JSONResponse({"detail": "Invalid request"}, status_code=422)
        except HTTPException as exc:
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        return await call_next(request)

    async def validate_chat(self, body, owner):
        for field in ("agent_id", "session_id"):
            if not isinstance(body.get(field), str) or not body[field]:
                raise HTTPException(422, "Missing or invalid session identifiers")
        session = await self.storage.get_session(owner, body["agent_id"], body["session_id"])
        if not session or session.agent_id != body["agent_id"]:
            raise HTTPException(404, "Session not found")
        value = body.get("input")
        if value is not None and not (isinstance(value,dict) and value.get("type") in {"USER_CONFIRM_RESULT","EXTERNAL_EXECUTION_RESULT"}):
            from .groups.bots import check_active
            await check_active(self.core, owner, body["agent_id"])
        if (
            not isinstance(value, dict)
            or value.get("type") not in {"USER_CONFIRM_RESULT", "EXTERNAL_EXECUTION_RESULT"}
        ) and await self.runs.one(owner=owner, active_session=session.id):
            raise HTTPException(409, "该会话正在执行任务，请在当前对话补充要求")
        if isinstance(value, dict) and value.get("type") == "USER_CONFIRM_RESULT":
            event = UserConfirmResultEvent.model_validate(value)
            if not session.state or event.reply_id != session.state.reply_id:
                raise HTTPException(409, "Stale reply")
            # Only the exact tool and arguments proposed by the agent may be confirmed.
            pending = {
                b.id: b
                for msg in session.state.context
                for b in msg.get_content_blocks("tool_call")
                if b.state == "asking"
            }
            seen = set()
            for result in event.confirm_results:
                given = result.tool_call
                expected = pending.get(given.id)
                if (
                    not expected
                    or any(
                        rule not in (expected.suggested_rules or []) for rule in result.rules or []
                    )
                    or given.id in seen
                    or (given.name, given.input) != (expected.name, expected.input)
                ):
                    raise HTTPException(409, "Confirmation does not match pending tool call")
                seen.add(given.id)
            if not seen:
                raise HTTPException(422, "Missing decision")
            log.info(
                "confirmation.received owner=%s session=%s reply=%s decisions=%s",
                owner,
                session.id,
                event.reply_id,
                [(r.tool_call.id, r.confirmed) for r in event.confirm_results],
            )
        elif isinstance(value, dict) and value.get("type") == "EXTERNAL_EXECUTION_RESULT":
            event = ExternalExecutionResultEvent.model_validate(value)
            if not session.state or event.reply_id != session.state.reply_id:
                raise HTTPException(409, "Stale reply")
            submitted = {
                (b.id, b.name)
                for msg in session.state.context
                for b in msg.get_content_blocks("tool_call")
                if b.state == "submitted"
            }
            received = [(r.id, r.name) for r in event.execution_results]
            if (
                not received
                or len(set(received)) != len(received)
                or not set(received) <= submitted
            ):
                raise HTTPException(409, "Execution result does not match pending call")
        elif value is not None:
            for msg in value if isinstance(value, list) else [value]:
                user_msg = Msg.model_validate(msg)
                if user_msg.role != "user" or any(
                    b.type not in {"text", "data"} for b in user_msg.get_content_blocks()
                ):
                    raise HTTPException(422, "Expected a user message")
