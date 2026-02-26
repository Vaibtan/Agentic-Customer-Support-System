from __future__ import annotations

from src.services.authz import resolve_actor_context


def test_resolve_actor_context_from_api_key(monkeypatch) -> None:
    monkeypatch.setattr(
        "src.services.authz.resolve_tenant_by_api_key",
        lambda _: type(
            "Tenant",
            (),
            {"tenant_id": "tenant-1", "tenant_name": "Tenant", "api_key_hash": "hash", "config": {}},
        )(),
    )
    monkeypatch.setattr("src.services.authz.get_rbac_role", lambda **_: "agent")

    actor = resolve_actor_context(
        authorization_header=None,
        x_api_key="key",
        x_user_id="user-1",
        x_user_role=None,
    )
    assert actor is not None
    assert actor.tenant_id == "tenant-1"
    assert actor.subject == "user-1"
    assert actor.role == "agent"


def test_resolve_actor_context_from_bearer_token(monkeypatch) -> None:
    monkeypatch.setattr(
        "src.services.authz.decode_oidc_token",
        lambda _: {"tenant_id": "tenant-1", "sub": "oidc-user", "role": "viewer"},
    )
    monkeypatch.setattr(
        "src.services.authz.resolve_tenant_by_id",
        lambda _: type(
            "Tenant",
            (),
            {"tenant_id": "tenant-1", "tenant_name": "Tenant", "api_key_hash": "hash", "config": {}},
        )(),
    )
    monkeypatch.setattr("src.services.authz.get_rbac_role", lambda **_: None)

    actor = resolve_actor_context(
        authorization_header="Bearer token",
        x_api_key=None,
        x_user_id=None,
        x_user_role=None,
    )
    assert actor is not None
    assert actor.auth_type == "oidc"
    assert actor.subject == "oidc-user"
