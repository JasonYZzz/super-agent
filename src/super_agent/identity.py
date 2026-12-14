import asyncio
import hashlib
import ipaddress
import json
from dataclasses import dataclass
from urllib.parse import urlparse

import jwt
from agentscope.app.access import ResourceAccessPolicyBase, ResourceKind, ResourceRef
from fastapi import HTTPException
from starlette.requests import Request

from .settings import Settings


def owner_id(issuer: str, tenant: str, subject: str) -> str:
    principal = json.dumps([issuer, tenant, subject], separators=(",", ":"))
    return hashlib.sha256(principal.encode()).hexdigest()


@dataclass(frozen=True)
class Principal:
    owner: str
    admin: bool
    tenant: str | None = None


class Identity:
    def __init__(self, cfg: Settings):
        self.cfg = cfg
        self.keys = jwt.PyJWKClient(cfg.oidc_jwks_url, timeout=5) if cfg.oidc_jwks_url else None

    async def authenticate(self, request: Request) -> Principal:
        if not self.keys:
            # Check the peer as well as browser Host/Origin in unauthenticated mode.
            try:
                peer_is_local = (
                    request.client and ipaddress.ip_address(request.client.host).is_loopback
                )
            except ValueError:
                peer_is_local = False
            local_hosts = {"localhost", "127.0.0.1", "::1"}
            origin = request.headers.get("origin")
            if not peer_is_local or request.url.hostname not in local_hosts:
                raise HTTPException(403, "Local mode requires loopback")
            if (
                origin
                and urlparse(origin).hostname not in local_hosts
                and origin not in self.cfg.allowed_origins
            ):
                raise HTTPException(403, "Origin is not allowed")
            return Principal(owner_id("local", "development", "operator"), True)
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token or len(token) > 16384:
            raise HTTPException(401, "Bearer token required")
        try:
            key = await asyncio.to_thread(self.keys.get_signing_key_from_jwt, token)
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                issuer=self.cfg.oidc_issuer,
                audience=self.cfg.oidc_audience,
                options={"require": ["exp", "iss", "aud", "sub", self.cfg.tenant_claim]},
            )
        except jwt.PyJWKClientConnectionError as exc:
            raise HTTPException(503, "Identity provider unavailable") from exc
        except (jwt.PyJWTError, ValueError) as exc:
            raise HTTPException(401, "Invalid access token") from exc
        tenant = claims[self.cfg.tenant_claim]
        if not isinstance(tenant, str) or not tenant or not isinstance(claims["sub"], str):
            raise HTTPException(401, "Invalid tenant or subject")
        scopes = claims.get("scope", "")
        return Principal(
            owner_id(claims["iss"], tenant, claims["sub"]),
            isinstance(scopes, str) and "harness.admin" in scopes.split(),
            owner_id(claims["iss"],tenant,""),
        )


class FileSharingPolicy(ResourceAccessPolicyBase):
    """Operator-managed grants keyed by verified owner IDs. Read on use for revocation."""

    def __init__(self, path):
        self.path = path

    async def list_accessible(self, viewer_id, kind: ResourceKind, storage):
        grants = json.loads(await asyncio.to_thread(self.path.read_text, encoding="utf-8"))
        refs = [ResourceRef.model_validate(value) for value in grants.get(viewer_id, [])]
        return [ref for ref in refs if ref.kind == kind and ref.owner_id != viewer_id]
