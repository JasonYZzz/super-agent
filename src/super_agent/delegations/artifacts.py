"""Owner-supplied test material. Only a reviewed delivery exposes immutable blobs."""

import asyncio
import base64
import hashlib
from typing import Literal

from fastapi import Request, Response
from pydantic import Field

from ..groups.store import digest
from ..run_credentials import contains_credential
from ..run_files import inside, store_blob
from .access import add, get, mutation, public_object, require, save, scope
from .sharing import visible
from .workspace import Revision, grant_for

LIMIT = 2 * 1024 * 1024


class Evidence(Revision):
    name: str = Field(pattern=r"^[^/\\\x00-\x1f]{1,120}\.(txt|log|json|png|jpg|md)$")
    kind: Literal["log", "report", "screenshot", "test"]
    coverage: Literal["code_review", "automated", "device", "human"]
    environment: str = Field(min_length=1, max_length=512)
    limitations: str = Field(default="", max_length=1000)
    content: str = Field(min_length=1, max_length=2800000)


def folder(core, p, wid):
    return core.cfg.data_dir.resolve() / "project-evidence" / p["id"] / wid


def validate(body):
    try:
        raw = base64.b64decode(body.content, validate=True)
        require(0 < len(raw) <= LIMIT, "invalid_size", 413)
        extension = body.name.rsplit(".", 1)[-1]
        if body.kind == "screenshot":
            require(
                (extension == "png" and raw.startswith(b"\x89PNG\r\n\x1a\n"))
                or (extension == "jpg" and raw.startswith(b"\xff\xd8\xff")),
                "not_image",
                422,
            )
        else:
            require(
                extension not in {"png", "jpg"} and not contains_credential(raw.decode()),
                "private_material",
                422,
            )
        require(
            not contains_credential(body.model_dump_json(exclude={"content"})),
            "private_material",
            422,
        )
        return raw
    except ValueError:
        require(False, "invalid_content", 422)


def load(core, p, wid, ref):
    try:
        path = inside(folder(core, p, wid), ref["sha256"])
        with path.open("rb") as stream:
            raw = stream.read(LIMIT + 1)
        require(
            len(raw) == ref["bytes"] and hashlib.sha256(raw).hexdigest() == ref["sha256"],
            "artifact_changed",
            409,
        )
        return raw
    except (ValueError, OSError):
        require(False, "artifact_unavailable", 409)


def routes(router, core):
    @router.post("/{pid}/workers/{wid}/evidence")
    async def attach(pid: str, wid: str, body: Evidence, request: Request):
        async with mutation(core, request, pid, body, "attach." + wid, "approve") as (
            conn,
            p,
            actor,
            _,
            old,
            result,
        ):
            w = await get(conn, p, "worker", wid)
            d = w["data"]
            await grant_for(conn, p["owner"], d["agent"], d["grant"])
            if old:
                return old
            require(
                w["state"] in {"reported", "returned"} and body.version == w["version"],
                "worker_changed",
                409,
            )
            raw = validate(body)
            refs = d.get("proofs", [])
            require(
                len(refs) < 20
                and sum(r["bytes"] for r in refs) + len(raw)
                <= min(core.cfg.group_snapshot_bytes, 10 * LIMIT),
                "evidence_quota",
                409,
            )
            sha = await asyncio.to_thread(store_blob, folder(core, p, wid), raw)
            ref = body.model_dump(exclude={"content", "request_id", "version"})
            ref.update(sha256=sha, bytes=len(raw), author=actor.owner, worker=wid)
            item = await add(conn, p, "artifact", ref, "verified")
            ref = dict(ref, id=item["id"])
            updated = await save(conn, w, "reported", proofs=[*refs, ref])
            result.update(public_object(item), worker_version=updated["version"])
            return result

    @router.get("/{pid}/deliveries/{key}/evidence/{eid}")
    async def download(pid: str, key: str, eid: str, request: Request):
        async with scope(core, request, pid, "download") as (conn, p, actor, g):
            r = await get(conn, p, "delivery", key)
            require(
                (not g or r["state"] == "accepted") and await visible(conn, p, actor, r, "download")
            )
            d = r["data"]
            await grant_for(conn, p["owner"], d["agent"], d["grant"])
            refs = d.get("proofs", [])
            require(d.get("proof_digest") == digest(refs), "evidence_changed", 409)
            ref = next((x for x in refs if x["id"] == eid), None)
            require(ref, "missing_evidence", 404)
            raw = await asyncio.to_thread(load, core, p, d["worker"], ref)
            return Response(
                raw,
                media_type="application/octet-stream",
                headers={
                    "Cache-Control": "private, no-store",
                    "X-Content-Type-Options": "nosniff",
                    "Content-Disposition": f'attachment; filename="{ref["sha256"]}"',
                },
            )
