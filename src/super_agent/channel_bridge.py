"""An operator-run bridge per connector. No channel listeners run in the API process."""

import base64
import hashlib
import hmac
import json
import re
import time
from datetime import datetime
from email.message import EmailMessage
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, HTTPException, Request
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .groups.channels import Event, Provider
from .run_credentials import contains_credential


class Bridge(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BRIDGE_", extra="ignore")
    api: str
    api_token: SecretStr | None = None
    link: str = Field(pattern="^[a-f0-9]{32}$")
    provider: Provider
    organization: str
    resource: str
    handle: str
    bot_id: str
    signing_key: SecretStr | None = None
    token: SecretStr | None = None
    callback: str | None = None

    @field_validator("api", "callback")
    @classmethod
    def endpoint(cls, v):
        if v:
            parsed = urlparse(v)
            if (
                not parsed.hostname
                or parsed.username
                or parsed.password
                or (
                    parsed.scheme != "https"
                    and (
                        parsed.scheme != "http"
                        or parsed.hostname not in ("127.0.0.1", "localhost", "::1")
                    )
                )
            ):
                raise ValueError("Use HTTPS or a loopback test endpoint")
        return v

    @property
    def path(self):
        return "/workbench/channels/" + self.link

    def service(self):
        headers = (
            {"Authorization": "Bearer " + self.api_token.get_secret_value()}
            if self.api_token
            else {}
        )
        return httpx.AsyncClient(base_url=self.api, headers=headers, timeout=10, trust_env=False)


def verify(cfg, headers, raw, now):
    if not cfg.signing_key or cfg.provider == "google":
        raise HTTPException(403, "disabled")
    key = cfg.signing_key.get_secret_value().encode()
    if not key:
        raise HTTPException(403, "disabled")
    name, prefix, material = "linear-signature", "", raw
    if cfg.provider == "github":
        name, prefix = "x-hub-signature-256", "sha256="
    if cfg.provider in ("slack", "webhook"):
        slack = cfg.provider == "slack"
        stamp = headers.get("x-slack-request-timestamp" if slack else "x-event-time", "")
        if (
            not stamp.isascii()
            or not stamp.isdigit()
            or len(stamp) > 12
            or abs(now - int(stamp)) > 300
        ):
            raise HTTPException(403, "expired")
        name, prefix = ("x-slack-signature", "v0=") if slack else ("x-event-signature", "sha256=")
        material = (("v0:" if slack else "") + stamp + ":").encode() + raw
    expected = prefix + hmac.new(key, material, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), headers.get(name, "").encode()):
        raise HTTPException(403, "invalid_signature")


def normalize(cfg, data, now):
    channel = cfg.provider
    if channel == "slack":
        ev = data["event"]
        if ev.get("subtype") or ev.get("bot_id") or ev["type"] not in ("message", "app_mention"):
            return None
        if ev["type"] == "app_mention":
            if "<@" + cfg.bot_id + ">" not in ev["text"]:
                return None
            trigger = "mention"
        elif ev.get("channel_type") == "im":
            trigger = "direct"
        elif ev.get("thread_ts") and "<@" + cfg.bot_id + ">" not in ev["text"]:
            trigger = "followup"
        else:
            return None
        actor = ev["user"]
        resource, org = ev["channel"], data["team_id"]
        eid, thread = data["event_id"], ev.get("thread_ts", ev["ts"])
        stamp, text, source = float(data["event_time"]), ev["text"], ""
    elif channel == "github":
        issue = data.get("issue") or data["pull_request"]
        entry = data.get("comment") or issue
        actor = str(data["sender"]["id"])
        if data["sender"].get("type") != "User":
            return None
        org, resource = str(data["installation"]["id"]), data["repository"]["full_name"]
        text = entry.get("body") or issue.get("title", "")
        if data["action"] in ("closed", "edited"):
            trigger = data["action"]
        elif data["action"] in ("created", "opened") and re.search(
            r"(?<![\w@])@" + re.escape(cfg.handle) + r"(?![\w-])", text, re.IGNORECASE
        ):
            trigger = "mention"
        else:
            return None
        stamp = datetime.fromisoformat(entry["updated_at"]).timestamp()
        thread, source = str(issue["number"]), entry["html_url"]
        eid = f"{trigger}:{entry['id']}:{stamp}"
    elif channel == "linear":
        if abs(now - float(data["webhookTimestamp"]) / 1000) > 60:
            raise HTTPException(403, "expired")
        actor = data["actor"]["id"]
        if data["actor"].get("type") not in ("user", "User"):
            return None
        entry = data["data"]
        issue = entry if data["type"] == "Issue" else entry["issue"]
        org, resource = data["organizationId"], issue["projectId"]
        thread = issue["id"]
        stamp = float(data["webhookTimestamp"]) / 1000
        source = data.get("url", "")
        text = entry.get("body") or entry.get("description") or issue.get("title", "")
        old = set(data.get("updatedFrom", {}).get("labelIds", []))
        label = next(
            (x for x in entry.get("labels", []) if x.get("name") == "bot:" + cfg.handle), None
        )
        if data["action"] == "remove":
            trigger = "removed"
        elif label and (
            data["action"] == "create"
            or ("labelIds" in data.get("updatedFrom", {}) and label["id"] not in old)
        ):
            trigger = "label"
        elif data["action"] == "create" and re.search(
            r"@(?:Orca\s+)?" + re.escape(cfg.handle) + r"(?![\w-])", text, re.IGNORECASE
        ):
            trigger = "mention"
        else:
            return None
        eid = f"{trigger}:{entry['id']}:{entry['updatedAt']}"
    elif channel == "webhook":
        return Event.model_validate({**data, "provider": "webhook", "trigger": "event"})
    else:
        raise HTTPException(403, "disabled")
    if actor == cfg.bot_id:
        return None
    return Event(
        provider=channel,
        actor=actor,
        thread=thread,
        request_id=eid,
        organization=org,
        resource=resource,
        occurred=stamp,
        trigger=trigger,
        text=text,
        source=source,
    )


def create_app():
    cfg = Bridge()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/events")
    async def ingress(request: Request):
        raw = bytearray()
        async for part in request.stream():
            if len(raw) + len(part) > 1024 * 1024:
                raise HTTPException(413, "too_large")
            raw.extend(part)
        now = time.time()
        verify(cfg, request.headers, bytes(raw), now)
        try:
            data = json.loads(raw)
            if cfg.provider == "slack" and data.get("type") == "url_verification":
                return {"challenge": data["challenge"]}
            event = normalize(cfg, data, now)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
            raise HTTPException(422, "unsupported_event") from exc
        if not event:
            return {"ignored": True}
        if (event.organization, event.resource) != (cfg.organization, cfg.resource):
            raise HTTPException(403, "source_denied")
        async with cfg.service() as api:
            r = await api.post(cfg.path + "/events", json=event.model_dump())
            if not r.is_success:
                raise HTTPException(r.status_code, "not_accepted")
            return {"id": r.json()["id"]}

    return app


async def google(client, cfg, job, headers):
    action = job["action"]
    drive = "https://www.googleapis.com/drive/v3"
    mail = "https://gmail.googleapis.com/gmail/v1/users/me"
    if action in ("search", "read"):
        about = await client.get(
            drive + "/about", params={"fields": "user(emailAddress)"}, headers=headers
        )
        account = about.raise_for_status().json()["user"]["emailAddress"]
    else:
        profile = await client.get(mail + "/profile", headers=headers)
        account = profile.raise_for_status().json()["emailAddress"]
    if account.casefold() != cfg.organization.casefold():
        raise ValueError("google_account_mismatch")
    if action == "search":
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", cfg.resource):
            raise ValueError("invalid_folder")
        query = job["text"].replace("\\", "\\\\").replace("'", "\\'")
        return await client.get(
            drive + "/files",
            params={
                "q": f"'{cfg.resource}' in parents and trashed=false and name contains '{query}'",
                "fields": "files(id,name)",
                "pageSize": 10,
            },
            headers=headers,
        )
    if action == "read" and re.fullmatch(r"[a-zA-Z0-9_-]+", cfg.resource):
        async with client.stream(
            "GET",
            drive + "/files/" + cfg.resource,
            params={"alt": "media"},
            headers={**headers, "Range": "bytes=0-4095"},
        ) as r:
            r.raise_for_status()
            if not r.headers.get("content-type", "").startswith("text/"):
                raise ValueError("text_only")
            data = bytearray()
            async for chunk in r.aiter_bytes(chunk_size=4096):
                data.extend(chunk)
                break
            return httpx.Response(200, json={"text": data.decode(errors="replace")})
    if action == "draft" and job["recipient"] == cfg.resource:
        msg = EmailMessage()
        msg["To"] = job["recipient"]
        msg["Subject"] = job["text"].splitlines()[0][:140]
        msg.set_content(job["text"])
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        return await client.post(mail + "/drafts", json={"message": {"raw": raw}}, headers=headers)
    if action == "send" and re.fullmatch(r"[a-zA-Z0-9_-]+", cfg.resource):
        return await client.post(mail + "/drafts/send", json={"id": cfg.resource}, headers=headers)
    raise ValueError("invalid_scope")


async def perform(client, cfg, job):
    if not cfg.token or (job["provider"], job["organization"], job["resource"]) != (
        cfg.provider,
        cfg.organization,
        cfg.resource,
    ):
        raise ValueError("binding_mismatch")
    token = cfg.token.get_secret_value()
    headers = {"Authorization": "Bearer " + token}
    text = job["text"]
    if cfg.provider == "google":
        return await google(client, cfg, job, headers)
    if job["action"] != "reply":
        raise ValueError("action_denied")
    thread = job["thread"]
    if cfg.provider == "slack":
        return await client.post(
            "https://slack.com/api/chat.postMessage",
            headers=headers,
            json={
                "channel": cfg.resource,
                "thread_ts": thread,
                "text": text,
                "mrkdwn": False,
                "unfurl_links": False,
                "unfurl_media": False,
            },
        )
    if (
        cfg.provider == "github"
        and thread.isdecimal()
        and re.fullmatch(r"[\w.-]+/[\w.-]+", cfg.resource)
    ):
        return await client.post(
            f"https://api.github.com/repos/{cfg.resource}/issues/{thread}/comments",
            headers=headers,
            json={"body": text},
        )
    if cfg.provider == "linear":
        return await client.post(
            "https://api.linear.app/graphql",
            headers={"Authorization": token},
            json={
                "query": "mutation Add($input: CommentCreateInput!) { commentCreate(input: $input) { success comment { id } } }",
                "variables": {"input": {"issueId": thread, "body": text}},
            },
        )
    if cfg.provider == "webhook" and cfg.callback:
        return await client.post(
            cfg.callback,
            headers={**headers, "Idempotency-Key": job["id"]},
            json={"thread": thread, "text": text, "id": job["id"]},
        )
    raise ValueError("reply_denied")


async def deliver(cfg, api, client):
    """One claim. Never retry a write when the provider may already have accepted it."""
    job = (await api.post(cfg.path + "/claim")).raise_for_status().json()
    if not job:
        return False
    state, receipt, result = "unknown", "", None
    try:
        response = await perform(client, cfg, job)
        if 400 <= response.status_code < 500 and response.status_code != 408:
            state = "failed"
        elif response.is_success:
            payload = response.json() if response.content else {}
            if cfg.provider == "slack" and payload.get("ok") is False:
                state = "failed"
            elif cfg.provider == "linear":
                comment = payload["data"]["commentCreate"]
                if comment["success"]:
                    state, receipt = "sent", comment["comment"]["id"]
            elif job["action"] in ("search", "read"):
                result = json.dumps(payload, ensure_ascii=False)[:8000]
                if contains_credential(result):
                    state, result = "failed", None
                else:
                    state = "sent"
            elif cfg.provider == "webhook" or payload.get("id") or payload.get("ts"):
                state, receipt = (
                    "sent",
                    str(payload.get("id") or payload.get("ts") or response.status_code),
                )
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        state = "unknown"
    (
        await api.post(
            cfg.path + "/events/" + job["id"],
            json={
                "action": state,
                "lease": job["lease"],
                "request_id": job["lease"],
                "receipt": receipt[:240],
                "result": result,
            },
        )
    ).raise_for_status()
    return True


async def main():
    import asyncio

    cfg = Bridge()
    async with cfg.service() as api, httpx.AsyncClient(timeout=30, trust_env=False) as client:
        while True:
            if not await deliver(cfg, api, client):
                await asyncio.sleep(3)


if __name__ == "__main__":
    import asyncio

    asyncio.run(main())
