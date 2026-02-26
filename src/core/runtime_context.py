from __future__ import annotations

from contextvars import ContextVar, Token


_tenant_id_ctx: ContextVar[str | None] = ContextVar("tenant_id_ctx", default=None)


def set_current_tenant_id(tenant_id: str | None) -> Token[str | None]:
    return _tenant_id_ctx.set(tenant_id)


def reset_current_tenant_id(token: Token[str | None]) -> None:
    _tenant_id_ctx.reset(token)


def get_current_tenant_id() -> str | None:
    return _tenant_id_ctx.get()
