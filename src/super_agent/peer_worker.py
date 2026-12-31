"""Run on the receiving device. Bind an approved local inbox to one host pairing."""

import asyncio
import hashlib
import json
import logging
import re
import sys

import httpx
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .channel_bridge import Bridge
from .groups.remote import Peer


class Worker(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PEER_", extra="ignore")
    local_url: str
    inbox: str = Field(pattern="^[0-9a-f]{32}$")
    key: SecretStr = Field(min_length=32)
    local_token: SecretStr | None = None
    host_url: str | None = None
    project_id: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")
    host_token: SecretStr | None = None
    pairing: str | None = Field(default=None, pattern="^[0-9a-f]{32}$")

    @field_validator("local_url", "host_url")
    @classmethod
    def endpoint(cls, v):
        return Bridge.endpoint(v)


async def identify(local, inbox):
    links = (await local.get("/workbench/links")).raise_for_status().json()
    item = next(
        (
            x
            for x in links
            if x["id"] == inbox
            and x["kind"] == "inbox"
            and x["state"] == "active"
            and x["available"]
        ),
        None,
    )
    if not item:
        raise RuntimeError("Enable a local peer inbox first.")
    peer = {k: item["config"][k] for k in ("protocol", "device", "home", "bot")}
    bot = (await local.get("/workbench/bots/" + peer["bot"])).raise_for_status().json()
    if (
        bot["preferences"].get("home") != peer["home"]
        or bot["name"] != item["config"]["title"]
        or bot["global_pause"]
        or bot["preferences"].get("paused")
    ):
        raise RuntimeError("Check local bot, name, pause and private home binding.")
    return Peer.model_validate(peer).model_dump()


async def tick(local, host, inbox, pairing, project_id=None):
    identity = await identify(local, inbox)
    base = "/workbench/devices/" + pairing
    batch = (await host.post(base + "/poll", json=identity)).raise_for_status().json()
    for q in batch["questions"]:
        if q.get("project_id") != project_id:
            raise ValueError("Unexpected peer project")
        if not q.get("can_answer", True):
            continue
        if not re.fullmatch("[0-9a-f]{64}", q["id"]):
            raise ValueError("Invalid question")
        response = await local.post(
            "/workbench/peer-inbox/" + inbox,
            json={**identity, "request_id": q["id"], "text": q["text"], "expires": q["expires"]},
        )
        result = response.raise_for_status().json()
        if result["state"] in ("answered", "declined"):
            answer = {
                **identity,
                "receipt": q["receipt"],
                "text": result["text"],
                "decision": "answer" if result["state"] == "answered" else "decline",
            }
            (await host.post(base + "/answer/" + q["id"], json=answer)).raise_for_status()


def client(url, token, **headers):
    if token:
        headers["Authorization"] = "Bearer " + token.get_secret_value()
    return httpx.AsyncClient(base_url=url, headers=headers, timeout=15, trust_env=False)


async def main():
    cfg = Worker()
    async with client(cfg.local_url, cfg.local_token) as local:
        if "--identity" in sys.argv:
            peer = await identify(local, cfg.inbox)
            print(
                json.dumps(
                    {
                        **peer,
                        "proof": hashlib.sha256(cfg.key.get_secret_value().encode()).hexdigest(),
                    }
                )
            )
            return
        if not cfg.host_url or not cfg.pairing:
            raise RuntimeError("Set PEER_HOST_URL and PEER_PAIRING")
        async with client(
            cfg.host_url, cfg.host_token, **{"X-Pair-Key": cfg.key.get_secret_value()}
        ) as host:
            while True:
                try:
                    await tick(local, host, cfg.inbox, cfg.pairing, cfg.project_id)
                except httpx.TransportError:
                    logging.getLogger(__name__).warning("Peer unavailable. Will reconnect.")
                await asyncio.sleep(4)


if __name__ == "__main__":
    asyncio.run(main())
