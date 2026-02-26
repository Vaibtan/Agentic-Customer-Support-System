from __future__ import annotations

from types import SimpleNamespace

from src.services.webhooks import dispatch_run_webhooks


def test_dispatch_run_webhooks_success(monkeypatch) -> None:
    monkeypatch.setattr(
        "src.services.webhooks.list_webhook_endpoints_for_dispatch",
        lambda **_: [{"id": "wh-1", "endpoint_url": "https://example.com", "secret": "abc"}],
    )
    monkeypatch.setattr(
        "src.services.webhooks.replay_run_events",
        lambda **_: [
            SimpleNamespace(
                sse_id="run-1:1",
                event_id="e1",
                sequence=1,
                conversation_id="conv-1",
                run_id="run-1",
                timestamp="2026-01-01T00:00:00Z",
                author="agent",
                type="message",
                payload={"text": "hello"},
            )
        ],
    )
    monkeypatch.setattr(
        "src.services.webhooks.call_with_resilience_sync",
        lambda **kwargs: kwargs["fn"](
            url=kwargs["url"],
            payload=kwargs["payload"],
            secret=kwargs["secret"],
        ),
    )
    monkeypatch.setattr("src.services.webhooks._http_post", lambda **_: (200, "ok"))
    attempts: list[dict[str, object]] = []
    monkeypatch.setattr("src.services.webhooks.record_webhook_delivery_attempt", lambda **kwargs: attempts.append(kwargs))
    monkeypatch.setattr("src.services.webhooks.send_to_dead_letter", lambda **_: None)

    results = dispatch_run_webhooks(tenant_id="tenant-1", run_id="run-1")
    assert len(results) == 1
    assert results[0].success is True
    assert attempts[0]["success"] is True


def test_dispatch_run_webhooks_failure_to_dead_letter(monkeypatch) -> None:
    monkeypatch.setattr(
        "src.services.webhooks.list_webhook_endpoints_for_dispatch",
        lambda **_: [{"id": "wh-1", "endpoint_url": "https://example.com", "secret": "abc"}],
    )
    monkeypatch.setattr("src.services.webhooks.replay_run_events", lambda **_: [])
    monkeypatch.setattr(
        "src.services.webhooks.call_with_resilience_sync",
        lambda **kwargs: kwargs["fn"](
            url=kwargs["url"],
            payload=kwargs["payload"],
            secret=kwargs["secret"],
        ),
    )

    def fail_http_post(**_):  # type: ignore[no-untyped-def]
        raise RuntimeError("network down")

    monkeypatch.setattr("src.services.webhooks._http_post", fail_http_post)
    monkeypatch.setattr("src.services.webhooks.record_webhook_delivery_attempt", lambda **_: "attempt-1")
    dead_letters: list[dict[str, object]] = []
    monkeypatch.setattr("src.services.webhooks.send_to_dead_letter", lambda **kwargs: dead_letters.append(kwargs))

    results = dispatch_run_webhooks(tenant_id="tenant-1", run_id="run-1")
    assert len(results) == 1
    assert results[0].success is False
    assert dead_letters
