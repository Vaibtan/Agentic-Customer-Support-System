from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

import jwt

from src.services.storage import get_rbac_role, resolve_tenant_by_api_key, resolve_tenant_by_id


@dataclass(frozen=True)
class ActorContext:
    tenant_id: str
    subject: str
    role: str
    auth_type: str


VALID_ROLES = {"operator", "admin", "agent", "viewer"}


def decode_oidc_token(token: str) -> dict[str, Any]:
    audience = os.getenv("OIDC_AUDIENCE", "agentic-cs")
    issuer = os.getenv("OIDC_ISSUER", "agentic-cs-local")
    algorithm = os.getenv("OIDC_SIGNING_ALG", "RS256").strip().upper() or "RS256"
    if algorithm.startswith("HS"):
        secret = os.getenv("OIDC_JWT_SECRET", "").strip()
        if not secret:
            raise ValueError("OIDC_JWT_SECRET is required for HS* token verification")
        key: str | bytes = secret
    else:
        jwks_url = os.getenv("OIDC_JWKS_URL", "").strip()
        if not jwks_url:
            raise ValueError("OIDC_JWKS_URL is required for asymmetric OIDC token verification")
        signing_key = jwt.PyJWKClient(jwks_url).get_signing_key_from_jwt(token)
        key = signing_key.key

    options = {"verify_signature": True, "verify_aud": bool(audience), "verify_iss": bool(issuer)}
    return jwt.decode(
        token,
        key,
        algorithms=[algorithm],
        audience=audience if audience else None,
        issuer=issuer if issuer else None,
        options=options,
    )


def resolve_actor_context(
    *,
    authorization_header: str | None,
    x_api_key: str | None,
    x_user_id: str | None = None,
    x_user_role: str | None = None,
) -> ActorContext | None:
    if authorization_header and authorization_header.lower().startswith("bearer "):
        token = authorization_header.split(" ", 1)[1].strip()
        try:
            claims = decode_oidc_token(token)
            tenant_id = str(claims.get("tenant_id", "")).strip()
            subject = str(claims.get("sub", claims.get("subject", ""))).strip()
            claimed_role = str(claims.get("role", "viewer")).strip() or "viewer"
            role_from_db = get_rbac_role(tenant_id=tenant_id, subject=subject) if tenant_id and subject else None
            role = role_from_db or claimed_role
            if role not in VALID_ROLES:
                role = "viewer"
            if tenant_id and subject:
                if resolve_tenant_by_id(tenant_id) is None:
                    return None
                return ActorContext(
                    tenant_id=tenant_id,
                    subject=subject,
                    role=role,
                    auth_type="oidc",
                )
        except Exception:
            return None

    if not x_api_key:
        return None
    tenant = resolve_tenant_by_api_key(x_api_key)
    if not tenant:
        return None

    subject = x_user_id or tenant.tenant_id
    # Do not trust client-supplied role headers for authorization decisions.
    role = get_rbac_role(tenant_id=tenant.tenant_id, subject=subject) or "viewer"
    if role not in VALID_ROLES:
        role = "viewer"
    return ActorContext(
        tenant_id=tenant.tenant_id,
        subject=subject,
        role=role,
        auth_type="api_key",
    )


def require_role(actor: ActorContext, allowed_roles: set[str]) -> None:
    if actor.role not in allowed_roles:
        raise PermissionError(f"Role '{actor.role}' not allowed. Expected one of {sorted(allowed_roles)}")
