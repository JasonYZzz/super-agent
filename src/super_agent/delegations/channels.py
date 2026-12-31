"""Project handoffs to authenticated bridges. No network I/O in request transactions."""

import time
from typing import Literal

from fastapi import HTTPException, Request
from pydantic import Field

from ..groups.routing import Command
from ..groups.store import digest, one
from ..identity import Principal
from ..records import runs
from ..run_credentials import contains_credential
from .access import (
    add,
    audit,
    authorize,
    get,
    mutation,
    public_object,
    records,
    require,
    save,
    scope,
)
from .store import objects
from .workspace import Revision

Provider = Literal["slack", "teams", "github", "linear", "webhook", "google", "meeting"]
CAPABILITIES = {
    "slack": {"reply"},
    "teams": {"reply"},
    "github": {"comment"},
    "linear": {"status"},
    "webhook": {"reply"},
    "google": set(),
    "meeting": set(),
}


class Binding(Command):
    provider: Provider
    organization: str = Field(min_length=1, max_length=160)
    resource: str = Field(min_length=1, max_length=300)
    external_user: str = Field(min_length=1, max_length=160)
    subject: str
    handle: str = Field(min_length=1, max_length=160)
    write: bool = False
    ttl: int = Field(default=86400, ge=1, le=2592000)


class Inbound(Command):
    event: str = Field(min_length=1, max_length=200)
    sequence: int = Field(ge=1)
    organization: str
    resource: str
    actor: str
    bot: bool = False
    thread: str = Field(min_length=1, max_length=200)
    occurred: float
    action: Literal["open", "edit", "delete", "close", "unassign", "followup"]
    text: str = Field(default="", max_length=8000)


class Link(Revision):
    root: str


class Approve(Revision):
    text: str = Field(min_length=1, max_length=4000)
    action: Literal["reply", "comment", "status"]
    thread: str
    attachments: list[str] = Field(default_factory=list, max_length=10)
    ttl: int = Field(default=300, ge=1, le=3600)


class Claim(Revision):
    channel: str | None = None


class Receipt(Revision):
    status: Literal["delivered", "unknown", "refused"]
    reference: str = Field(min_length=1, max_length=160)


def enabled(cfg, name):
    return cfg.multi_bot_channels and (
        (name == "teams" and cfg.multi_bot_teams)
        or (name == "meeting" and cfg.multi_bot_meetings)
        or name in cfg.group_connectors
    )


async def active(conn, p, core, key):
    link = await get(conn, p, "channel", key, state="active")
    d = link["data"]
    require(enabled(core.cfg, d["provider"]) and time.time() < d["expires"], "channel_disabled")
    person = Principal(d["subject"], False, d["tenant"])
    grant = await authorize(conn, p, person, "dispatch", shared=core.cfg.multi_bot_sharing)
    require((grant["id"] if grant else None) == d["access"], "identity_changed")
    return link


async def progress(conn, p, item):
    rid = item["data"].get("root")
    if not rid:
        return None
    r = await one(conn, runs, id=rid, owner=p["owner"])
    require(r and r["data"].get("collaboration"), "root_unavailable", 409)
    plan = r["data"]["collaboration"]
    require(any(s.get("project") == p["id"] for s in plan["steps"]), "project_mismatch")
    from .workspace import grant_for

    for step in plan["steps"]:
        if step.get("project") == p["id"] and step["state"] == "accepted":
            await grant_for(conn, p["owner"], step["agent_id"], step["grant"])
    return {
        "id": rid,
        "version": r["version"],
        "state": r["state"],
        "phase": plan["phase"],
        "accepted": sum(
            x["state"] == "accepted" for x in plan["steps"] if x.get("project") == p["id"]
        ),
    }


async def cancel_outbound(conn, p, item):
    for out in await records(conn, p, "outbound"):
        if out["data"]["request"] == item["id"] and out["state"] in {"approved", "claimed"}:
            await save(conn, out, "unknown" if out["state"] == "claimed" else "revoked")


def routes(router, core):
    @router.post("/{pid}/channels")
    async def connect(pid: str, body: Binding, request: Request):
        async with mutation(core, request, pid, body, "channel.connect") as (
            conn,
            p,
            actor,
            _,
            old,
            result,
        ):
            require(actor.admin and enabled(core.cfg, body.provider))
            require(
                body.external_user != body.handle
                and (not body.write or CAPABILITIES[body.provider])
            )
            if old:
                return old
            person = Principal(body.subject, False, actor.tenant)
            access = await authorize(conn, p, person, "dispatch", shared=core.cfg.multi_bot_sharing)
            identity = digest([body.provider, body.organization, body.resource, body.external_user])
            require(
                not any(
                    x["data"]["identity"] == identity and x["data"]["expires"] > time.time()
                    for x in await records(conn, p, "channel", state="active")
                ),
                "binding_exists",
                409,
            )
            link = await add(
                conn,
                p,
                "channel",
                dict(
                    **body.model_dump(exclude={"request_id"}),
                    identity=identity,
                    tenant=actor.tenant,
                    expires=time.time() + body.ttl,
                    access=access["id"] if access else None,
                ),
                "active",
            )
            result.update(
                public_object(link),
                capabilities=sorted(CAPABILITIES[body.provider]) if body.write else [],
            )
            return result

    @router.post("/{pid}/channels/{key}/revoke")
    async def revoke(pid: str, key: str, body: Revision, request: Request):
        async with mutation(core, request, pid, body, "channel.revoke" + key, drain=True) as (
            conn,
            p,
            _actor,
            _,
            old,
            result,
        ):
            if old:
                return old
            link = await get(conn, p, "channel", key, state="active")
            require(body.version == link["version"], "channel_changed", 409)
            for item in await records(conn, p, "request"):
                if item["data"]["channel"] == key:
                    await cancel_outbound(conn, p, item)
                    await save(conn, item, "revoked")
            result.update(public_object(await save(conn, link, "revoked")))
            return result

    @router.post("/{pid}/channels/{key}/events")
    async def receive(pid: str, key: str, body: Inbound, request: Request):
        async with mutation(core, request, pid, body, "channel.event" + key) as (
            conn,
            p,
            actor,
            _,
            old,
            result,
        ):
            require(actor.admin)
            d = (await active(conn, p, core, key))["data"]
            require(
                not body.bot
                and body.actor != d["handle"]
                and (body.organization, body.resource, body.actor)
                == (d["organization"], d["resource"], d["external_user"])
            )
            require(time.time() - 86400 <= body.occurred <= time.time() + 60, "expired", 409)
            require(not contains_credential(body.text), "private_material", 422)
            if old:
                return old
            eid = digest([pid, key, body.event])
            fp = digest(body.model_dump(exclude={"request_id"}))
            prior = await one(conn, objects, id=eid)
            if prior:
                require(prior["data"]["fingerprint"] == fp, "event_conflict", 409)
                await save(
                    conn, prior, prior["state"], duplicates=prior["data"].get("duplicates", 0) + 1
                )
                result.update(prior["data"]["result"])
                return result
            identity = digest([pid, key, body.thread])
            item = await one(conn, objects, id=identity)
            closed = body.action in {"close", "delete", "unassign"}
            if not item:
                require(body.action == "open" and body.text.strip(), "thread_unknown", 409)
                item = await add(
                    conn,
                    p,
                    "request",
                    {
                        "channel": key,
                        "thread": body.thread,
                        "sequence": body.sequence,
                        "text": body.text,
                        "subject": d["subject"],
                        "provider": d["provider"],
                    },
                    "incoming",
                    identity,
                )
            else:
                require(
                    item["state"] not in {"closed", "revoked", "redacted"}
                    and item["data"]["sequence"] < body.sequence
                    and body.action != "open",
                    "stale_event",
                    409,
                )
                await cancel_outbound(conn, p, item)
                item = await save(
                    conn,
                    item,
                    "closed" if closed else "updated",
                    sequence=body.sequence,
                    text="" if closed else body.text,
                )
            result.update(public_object(item))
            await add(
                conn,
                p,
                "inbound",
                {"fingerprint": fp, "result": result, "subject": d["subject"], "channel": key},
                "received",
                eid,
            )
            return result

    @router.get("/{pid}/requests")
    async def requests(pid: str, request: Request):
        async with scope(core, request, pid, "view") as (conn, p, actor, g):
            result = []
            for item in await records(conn, p, "request"):
                d = item["data"]
                if item["state"] in {"revoked", "redacted"} or (g and d["subject"] != actor.owner):
                    continue
                try:
                    binding = await active(conn, p, core, d["channel"])
                    current = await progress(conn, p, item)
                except HTTPException:
                    continue
                result.append(
                    dict(
                        public_object(item),
                        text=d["text"],
                        thread=d["thread"],
                        provider=d["provider"],
                        progress=current,
                        organization=binding["data"]["organization"],
                        resource=binding["data"]["resource"],
                        actions=sorted(CAPABILITIES[d["provider"]])
                        if binding["data"]["write"] and not g
                        else [],
                    )
                )
            return result

    @router.post("/{pid}/requests/{key}/link")
    async def link_root(pid: str, key: str, body: Link, request: Request):
        async with mutation(core, request, pid, body, "channel.link" + key) as (
            conn,
            p,
            _actor,
            _,
            old,
            result,
        ):
            if old:
                return old
            r = await get(conn, p, "request", key)
            await active(conn, p, core, r["data"]["channel"])
            require(
                r["version"] == body.version and r["state"] in {"incoming", "updated"},
                "request_changed",
                409,
            )
            require(
                not r["data"].get("root") or r["data"]["root"] == body.root, "root_changed", 409
            )
            item = await save(conn, r, "linked", root=body.root)
            result.update(public_object(item), progress=await progress(conn, p, item))
            return result

    @router.post("/{pid}/requests/{key}/approve")
    async def approve(pid: str, key: str, body: Approve, request: Request):
        async with mutation(core, request, pid, body, "channel.approve" + key, "approve") as (
            conn,
            p,
            actor,
            _,
            old,
            result,
        ):
            item = await get(conn, p, "request", key)
            d = item["data"]
            link = await active(conn, p, core, d["channel"])
            require(link["data"]["write"] and body.action in CAPABILITIES[d["provider"]])
            require(
                d["thread"] == body.thread
                and not body.attachments
                and not contains_credential(body.text)
            )
            if old:
                return old
            require(
                item["version"] == body.version and item["state"] == "linked",
                "request_changed",
                409,
            )
            current = await progress(conn, p, item)
            require(current["state"] == "succeeded", "delivery_incomplete", 409)
            item = await save(conn, item, "approved")
            out = await add(
                conn,
                p,
                "outbound",
                {
                    "request": key,
                    "revision": item["version"],
                    "root": current,
                    "action": body.action,
                    "text": body.text,
                    "expires": time.time() + body.ttl,
                    "channel": link["id"],
                    "approver": actor.owner,
                },
                "approved",
            )
            result.update(public_object(out))
            return result

    @router.get("/{pid}/outbound")
    async def outbox(pid: str, request: Request):
        # Even with a provider disabled, the owner can reconcile a claimed
        # operation. Never return the body, credentials or private transcript.
        async with scope(core, request, pid) as (conn, p, actor, _):
            require(actor.admin)
            result = []
            for item in await records(conn, p, "outbound"):
                if item["state"] == "redacted":
                    continue
                data = item["data"]
                channel = await get(conn, p, "channel", data["channel"])
                result.append(
                    dict(
                        public_object(item),
                        provider=channel["data"]["provider"],
                        request=data["request"],
                        root=data["root"]["id"],
                        action=data["action"],
                        expires=data["expires"],
                        receipt=data.get("receipt"),
                    )
                )
            return result

    @router.post("/{pid}/outbound/{key}/claim")
    async def claim(pid: str, key: str, body: Claim, request: Request):
        async with scope(core, request, pid, write=True) as (conn, p, actor, _):
            require(actor.admin)
            r = await get(conn, p, "outbound", key, state="approved")
            d = r["data"]
            link = await active(conn, p, core, d["channel"])
            require(not body.channel or body.channel == link["id"], "wrong_channel")
            item = await get(conn, p, "request", d["request"], state="approved")
            require(
                r["version"] == body.version
                and item["version"] == d["revision"]
                and time.time() < d["expires"]
                and await progress(conn, p, item) == d["root"],
                "approval_expired",
                409,
            )
            r = await save(conn, r, "claimed", claimed=time.time())
            await audit(conn, p, actor.owner, "channel.claim", r, root=d["root"]["id"])
            return dict(
                public_object(r),
                channel=link["id"],
                provider=link["data"]["provider"],
                organization=link["data"]["organization"],
                resource=link["data"]["resource"],
                thread=item["data"]["thread"],
                action=d["action"],
                text=d["text"],
                idempotency_key=key,
            )

    @router.post("/{pid}/outbound/{key}/receipt")
    async def receipt(pid: str, key: str, body: Receipt, request: Request):
        async with mutation(core, request, pid, body, "channel.receipt" + key, drain=True) as (
            conn,
            p,
            actor,
            _,
            old,
            result,
        ):
            require(actor.admin)
            if old:
                return old
            require(
                body.reference.strip() and not contains_credential(body.reference),
                "invalid_reference",
                422,
            )
            r = await get(conn, p, "outbound", key)
            require(
                r["version"] == body.version and r["state"] in {"claimed", "unknown"},
                "not_claimed",
                409,
            )
            result.update(
                public_object(await save(conn, r, body.status, receipt=digest(body.reference)))
            )
            return result
