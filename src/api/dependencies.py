from __future__ import annotations

import os
from datetime import UTC, datetime
from functools import lru_cache

from fastapi import Depends, Header, HTTPException, Request, status
from redis import Redis
from structlog.contextvars import bind_contextvars

from src.core.runtime_context import set_current_tenant_id
from src.services.job_queue import get_redis_client
from src.services.authz import ActorContext, require_role, resolve_actor_context
from src.services.storage import TenantContext, get_tenant_quota, get_tenant_usage, resolve_tenant_by_id


def get_actor_context(
    request: Request,
    authorization: str | None = Header(default=None, alias="Authorization"),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
    x_user_role: str | None = Header(default=None, alias="X-User-Role"),
) -> ActorContext:
    actor = resolve_actor_context(
        authorization_header=authorization,
        x_api_key=x_api_key,
        x_user_id=x_user_id,
        x_user_role=x_user_role,
    )
    if not actor:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    existing_token = getattr(request.state, "tenant_context_token", None)
    if existing_token is None:
        request.state.tenant_context_token = set_current_tenant_id(actor.tenant_id)
    else:
        set_current_tenant_id(actor.tenant_id)
    bind_contextvars(tenant_id=actor.tenant_id, actor_id=actor.subject, actor_role=actor.role)
    return actor


def get_tenant_context(actor: ActorContext = Depends(get_actor_context)) -> TenantContext:
    tenant = resolve_tenant_by_id(actor.tenant_id)
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid tenant",
        )
    return tenant


def _rate_limit_key(*, tenant_id: str, actor_id: str) -> str:
    current_minute = datetime.now(tz=UTC).strftime("%Y%m%d%H%M")
    return f"rl:{tenant_id}:{actor_id}:{current_minute}"


def enforce_rate_limit(
    tenant: TenantContext = Depends(get_tenant_context),
    actor: ActorContext = Depends(get_actor_context),
) -> None:
    limit = int(os.getenv("RATE_LIMIT_PER_MINUTE", "20"))
    redis_client: Redis = get_redis_client()
    actor_id = actor.subject
    key = _rate_limit_key(tenant_id=tenant.tenant_id, actor_id=actor_id)

    count = int(
        redis_client.eval(
            """
            local c = redis.call('INCR', KEYS[1])
            if c == 1 then
              redis.call('EXPIRE', KEYS[1], ARGV[1])
            end
            return c
            """,
            1,
            key,
            60,
        )
    )
    if count > limit:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
        )


@lru_cache(maxsize=1)
def get_queue_high_watermark() -> int:
    return int(os.getenv("RUN_QUEUE_HIGH_WATERMARK", "2000"))


def enforce_operator_role(actor: ActorContext = Depends(get_actor_context)) -> None:
    """Gate for cluster-wide / cross-tenant operations (RLS DDL, global webhook drain)."""
    try:
        require_role(actor, {"operator"})
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


def enforce_admin_role(actor: ActorContext = Depends(get_actor_context)) -> None:
    try:
        require_role(actor, {"admin"})
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


def enforce_agent_or_admin_role(actor: ActorContext = Depends(get_actor_context)) -> None:
    try:
        require_role(actor, {"admin", "agent"})
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


def enforce_tenant_quota(tenant: TenantContext = Depends(get_tenant_context)) -> None:
    try:
        quota = get_tenant_quota(tenant.tenant_id)
        usage = get_tenant_usage(tenant_id=tenant.tenant_id)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Unable to evaluate tenant quota: {exc}",
        ) from exc

    if int(usage.get("conversations_count", 0)) >= int(quota.get("max_conversations_per_day", 1000)):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Daily conversation quota exceeded for tenant",
        )
    if int(usage.get("tokens_count", 0)) >= int(quota.get("max_tokens_per_day", 1000000)):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Daily token quota exceeded for tenant",
        )
