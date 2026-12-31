"""Per-binding project gateway. Read-only unless an operator explicitly enables dispatch."""

import json
import re
import time
from uuid import uuid4

import httpx
from fastapi import FastAPI, HTTPException, Request
from pydantic import Field, ValidationError
from pydantic_settings import SettingsConfigDict

from .. import channel_bridge
from ..groups.store import digest
from .channels import CAPABILITIES, Inbound, Provider


class Gateway(channel_bridge.Bridge):
    model_config = SettingsConfigDict(env_prefix="PROJECT_BRIDGE_", extra="ignore")
    provider: Provider
    project: str = Field(pattern="^[0-9a-f]{32}$")
    send: bool = False
    status_ids: dict[str, str] = Field(default_factory=dict)
    external_user: str

    @property
    def path(self):
        return "/project-collaboration/" + self.project


def parse(cfg, headers, raw, now):
    # Teams and approved calendar/minutes exports arrive via an organization's
    # authenticated gateway. Do not treat arbitrary requests as vendor webhooks.
    wrapped = cfg.provider in {"meeting", "google", "teams", "webhook"}
    channel_bridge.verify(
        cfg.model_copy(update={"provider": "webhook"}) if wrapped else cfg, headers, raw, now
    )
    data = json.loads(raw)
    if wrapped:
        if data.pop("provider", None) != cfg.provider:
            raise HTTPException(403, "binding_mismatch")
        if cfg.provider in {"meeting", "google"}:
            if data.pop("authorized", False) is not True:
                raise HTTPException(403, "consent_required")
            items = data.pop("action_items")
            if not isinstance(items, list) or not all(isinstance(s, str) for s in items):
                raise HTTPException(422, "action_items_required")
            data["text"] = "\n".join(items)
        payload = data
    else:
        provider = cfg.provider
        if provider == "slack" and data.get("type") == "url_verification":
            return {"challenge": str(data["challenge"])[:512]}
        action = None
        if provider == "slack":
            ev = data["event"]
            if ev.get("subtype") in {"message_deleted", "message_changed"}:
                action = "delete" if ev["subtype"] == "message_deleted" else "edit"
                message = ev["previous_message"] if action == "delete" else ev["message"]
                if message.get("bot_id") or message.get("subtype"):
                    return None
                data["event"] = {**message, "channel": ev["channel"], "channel_type": "im"}
        if provider == "linear" and data.get("type") == "Issue" and data.get("action") == "update":
            changed = data.get("updatedFrom", {})
            issue = data["data"]
            if "assigneeId" in changed or (
                "labelIds" in changed
                and not any(l.get("name") == "bot:" + cfg.handle for l in issue.get("labels", []))
            ):
                action = "unassign"
                data["action"] = "remove"
        event = channel_bridge.normalize(cfg, data, now)
        if not event:
            return None
        payload = event.model_dump(exclude={"provider", "source", "trigger", "request_id"})
        payload.update(
            action=action
            or {
                "followup": "followup",
                "closed": "close",
                "edited": "edit",
                "removed": "delete",
            }.get(event.trigger, "open"),
            sequence=int(event.occurred * 1000000),
            event=event.request_id,
        )
        if provider == "slack":
            ts = str(ev.get("event_ts") or ev.get("ts") or "")
            if re.fullmatch(r"[0-9]{1,12}\.[0-9]{6}", ts):
                payload["sequence"] = int(ts.replace(".", ""))
    if (payload["organization"], payload["resource"], payload["actor"]) != (
        cfg.organization,
        cfg.resource,
        cfg.external_user,
    ) or payload["actor"] == cfg.bot_id:
        raise HTTPException(403, "binding_mismatch")
    return Inbound.model_validate(
        {**payload, "request_id": digest([cfg.link, payload["event"]])}
    ).model_dump()


def create_app():
    cfg = Gateway()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/events")
    async def accept(request: Request):
        raw = bytearray()
        async for part in request.stream():
            if len(raw) + len(part) > 256000:
                raise HTTPException(413)
            raw.extend(part)
        try:
            item = parse(cfg, request.headers, bytes(raw), time.time())
        except (KeyError, ValueError, TypeError, AttributeError, ValidationError):
            raise HTTPException(422, "invalid_event") from None
        if not item or "challenge" in item:
            return item or {"ignored": True}
        async with cfg.service() as api:
            response = await api.post(cfg.path + "/channels/" + cfg.link + "/events", json=item)
            if not response.is_success:
                raise HTTPException(response.status_code, "event_rejected")
        return {"accepted": True}

    return app


async def perform(cfg, client, job):
    provider = cfg.provider
    if (
        not cfg.send
        or not cfg.token
        or job["action"] not in CAPABILITIES[provider]
        or (job["provider"], job["organization"], job["resource"], job["channel"])
        != (provider, cfg.organization, cfg.resource, cfg.link)
    ):
        raise ValueError("binding_mismatch")
    if provider == "teams":
        if not cfg.callback:
            raise ValueError("missing_callback")
        return await client.post(
            cfg.callback,
            headers={
                "Authorization": "Bearer " + cfg.token.get_secret_value(),
                "Idempotency-Key": job["id"],
            },
            json={key: job[key] for key in ["organization", "resource", "thread", "text", "id"]},
        )
    if provider == "linear":
        state = cfg.status_ids.get(job["text"])
        if not state:
            raise ValueError("status_not_allowed")
        return await client.post(
            "https://api.linear.app/graphql",
            headers={"Authorization": cfg.token.get_secret_value()},
            json={
                "query": "mutation Change($id: String!, $input: IssueUpdateInput!) { issueUpdate(id:$id, input:$input) { success issue { id } } }",
                "variables": {"id": job["thread"], "input": {"stateId": state}},
            },
        )
    return await channel_bridge.perform(client, cfg, dict(job, action="reply"))


async def dispatch(cfg, api, client, key, version):
    if (
        not cfg.send
        or not cfg.token
        or not CAPABILITIES[cfg.provider]
        or not re.fullmatch(r"[a-f0-9]{32}", key)
    ):
        raise ValueError("dispatch_disabled")
    path = cfg.path + "/outbound/" + key
    job = (
        (
            await api.post(
                path + "/claim",
                json={"version": version, "channel": cfg.link, "request_id": uuid4().hex},
            )
        )
        .raise_for_status()
        .json()
    )
    status, ref = "unknown", "missing_receipt"
    try:
        response = await perform(cfg, client, job)
        if response.status_code in {400, 401, 403, 404, 422}:
            status, ref = "refused", str(response.status_code)
        elif response.is_success:
            d = response.json()
            if cfg.provider == "linear":
                update = d["data"]["issueUpdate"]
                if update["success"] and update["issue"]["id"] == job["thread"]:
                    status, ref = "delivered", update["issue"]["id"]
            elif cfg.provider == "slack":
                if d.get("ok") and d.get("channel") == job["resource"] and d.get("ts"):
                    status, ref = "delivered", d["ts"]
                elif d.get("ok") is False:
                    status, ref = "refused", "provider_rejected"
            elif d.get("id"):
                status, ref = "delivered", str(d["id"])
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return (
        (
            await api.post(
                path + "/receipt",
                json={
                    "version": job["version"],
                    "status": status,
                    "reference": str(ref)[:160],
                    "request_id": uuid4().hex,
                },
            )
        )
        .raise_for_status()
        .json()
    )
