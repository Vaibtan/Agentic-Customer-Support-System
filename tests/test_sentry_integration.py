from __future__ import annotations

import sys
import types

import pytest

import src.observability.sentry as sentry_module


def test_init_sentry_bootstraps_when_dsn_present(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_init(**kwargs: object) -> None:
        captured.update(kwargs)

    fake_sentry_sdk = types.ModuleType("sentry_sdk")
    fake_sentry_sdk.init = fake_init  # type: ignore[attr-defined]

    fastapi_module = types.ModuleType("sentry_sdk.integrations.fastapi")
    sqlalchemy_module = types.ModuleType("sentry_sdk.integrations.sqlalchemy")

    class _FastApiIntegration:
        pass

    class _SqlalchemyIntegration:
        pass

    fastapi_module.FastApiIntegration = _FastApiIntegration  # type: ignore[attr-defined]
    sqlalchemy_module.SqlalchemyIntegration = _SqlalchemyIntegration  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "sentry_sdk", fake_sentry_sdk)
    monkeypatch.setitem(sys.modules, "sentry_sdk.integrations.fastapi", fastapi_module)
    monkeypatch.setitem(sys.modules, "sentry_sdk.integrations.sqlalchemy", sqlalchemy_module)
    monkeypatch.setenv("SENTRY_DSN", "https://examplePublicKey@o0.ingest.sentry.io/0")
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "0.2")
    sentry_module._SENTRY_INITIALIZED = False

    sentry_module.init_sentry()

    assert captured["dsn"] == "https://examplePublicKey@o0.ingest.sentry.io/0"
    assert captured["traces_sample_rate"] == 0.2
    assert isinstance(captured["integrations"], list)
