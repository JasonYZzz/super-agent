"""No provider credentials or real network. Exercise ingress signatures and actual HTTP bodies."""

import hashlib
import hmac
import json
import time

import httpx
import pytest
from fastapi import HTTPException

from super_agent.delegations.bridge import Gateway, dispatch, parse
from super_agent.delegations.channels import CAPABILITIES


def config(provider):
    return Gateway(
        api="http://localhost",
        project="a" * 32,
        link="b" * 32,
        provider=provider,
        organization="workspace",
        resource="demo/repo",
        external_user="alice",
        handle="help",
        bot_id="robot",
        token="demo",
        signing_key="key",
        callback="https://gateway.invalid/thread",
        status_ids={"resolved": "state-abc"},
    )


@pytest.mark.parametrize("provider", ["slack", "meeting", "google", "teams", "webhook"])
def test_verified_ingress(provider):
    cfg = config(provider)
    stamp = int(time.time())
    data = {
        "provider": provider,
        "event": "123",
        "sequence": 1,
        "organization": "workspace",
        "resource": "demo/repo",
        "actor": "alice",
        "thread": "123",
        "action": "open",
        "occurred": stamp,
        "text": "question",
    }
    if provider in ("meeting", "google"):
        data.update(authorized=True, action_items=["check report"], text="not shared")
    if provider == "slack":
        data = {
            "event_id": "123",
            "team_id": "workspace",
            "event_time": stamp,
            "event": {
                "type": "app_mention",
                "channel": "demo/repo",
                "user": "alice",
                "ts": "123.000000",
                "text": "<@robot> question",
            },
        }
    raw = json.dumps(data).encode()
    headers = {}
    with pytest.raises(HTTPException):
        parse(cfg, headers, raw, stamp)
    slack = provider == "slack"
    headers["x-slack-request-timestamp" if slack else "x-event-time"] = str(stamp)
    material = (("v0:" if slack else "") + str(stamp) + ":").encode() + raw
    headers["x-slack-signature" if slack else "x-event-signature"] = (
        "v0=" if slack else "sha256="
    ) + hmac.new(b"key", material, hashlib.sha256).hexdigest()
    result = parse(cfg, headers, raw, stamp)
    assert result == parse(cfg, headers, raw, stamp) and result["actor"] == "alice"
    assert "not shared" not in str(result)
    with pytest.raises(HTTPException):
        parse(cfg, headers, raw, stamp + 360)
    with pytest.raises(HTTPException):
        parse(cfg.model_copy(update={"external_user": "bob"}), headers, raw, stamp)


@pytest.mark.parametrize("provider", list(CAPABILITIES))
@pytest.mark.parametrize("fault", ["none", "lost", "forbidden"])
async def test_project_dispatch(provider, fault):
    cfg = config(provider)
    key = "f" * 32
    writes = []

    def stub(request):
        data = json.loads(request.content)
        if request.url.host == "localhost":
            if request.url.path.endswith("/claim"):
                assert not writes and data["channel"] == cfg.link
                return httpx.Response(
                    200,
                    json={
                        "provider": provider,
                        "organization": cfg.organization,
                        "channel": cfg.link,
                        "resource": cfg.resource,
                        "thread": "123",
                        "action": next(iter(CAPABILITIES[provider])),
                        "version": 2,
                        "id": key,
                        "text": "resolved",
                    },
                )
            return httpx.Response(200, json={"state": data["status"]})
        writes.append(data)
        assert len(writes) == 1 and request.headers.get("authorization")
        if provider in {"webhook", "teams"}:
            assert request.headers["Idempotency-Key"] == key
        if provider == "linear":
            assert data["variables"]["input"] == {"stateId": "state-abc"}
        if provider == "slack":
            assert data["thread_ts"] == "123" and data["channel"] == cfg.resource
        if provider == "github":
            assert request.url.path == "/repos/demo/repo/issues/123/comments"
        if fault == "lost":
            raise httpx.ReadTimeout("no receipt")
        if fault == "forbidden":
            return httpx.Response(403)
        return httpx.Response(
            200,
            json={
                "id": "out",
                "ok": True,
                "ts": "1",
                "channel": cfg.resource,
                "data": {"issueUpdate": {"success": True, "issue": {"id": "123"}}},
            },
        )

    async with httpx.AsyncClient(
        base_url="http://localhost", transport=httpx.MockTransport(stub)
    ) as client:
        with pytest.raises(ValueError):
            await dispatch(cfg, client, client, key, 1)
        cfg.send = True
        if not CAPABILITIES[provider]:
            with pytest.raises(ValueError):
                await dispatch(cfg, client, client, key, 1)
            assert not writes
            return
        result = await dispatch(cfg, client, client, key, 1)
        assert (
            len(writes) == 1
            and result["state"]
            == {"none": "delivered", "forbidden": "refused", "lost": "unknown"}[fault]
        )
