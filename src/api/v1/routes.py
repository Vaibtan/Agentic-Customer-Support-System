from __future__ import annotations

import asyncio
import json
import os
from typing import AsyncGenerator
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi.responses import JSONResponse, StreamingResponse

from src.api.dependencies import (
    enforce_admin_role,
    enforce_agent_or_admin_role,
    enforce_operator_role,
    enforce_rate_limit,
    enforce_tenant_quota,
    get_actor_context,
    get_queue_high_watermark,
    get_tenant_context,
)
from src.api.schemas import (
    AuditLogEntry,
    AuditLogListResponse,
    ConnectorSlackTestRequest,
    ConnectorTestResponse,
    ConnectorZendeskTestRequest,
    ConversationListResponse,
    ConversationCreateRequest,
    ConversationCreateResponse,
    ConversationRunSummary,
    ConversationSummary,
    DeletionProofListResponse,
    DeletionProofSummary,
    EscalationListResponse,
    EscalationStatusUpdateRequest,
    EscalationStatusUpdateResponse,
    EscalationSummary,
    MessageCreateRequest,
    MessageCreateResponse,
    RBACRoleAssignRequest,
    RBACRoleAssignResponse,
    RLSApplyResponse,
    RetentionPurgeResponse,
    PromptRegistryReloadResponse,
    RunCancelRequest,
    RunStatusResponse,
    TenantExportResponse,
    TenantQuotaResponse,
    TenantQuotaUpdateRequest,
    TenantUsageResponse,
    TranscriptMessage,
    TranscriptResponse,
    WebhookConsumeResponse,
    WebhookEndpointCreateRequest,
    WebhookEndpointListResponse,
    WebhookEndpointResponse,
)
from src.core.crypto import encrypt_text
from src.core.redaction import redact_pii
from src.services.authz import ActorContext
from src.services.connectors import send_to_slack, send_to_zendesk
from src.services.guardrails import evaluate_input_guardrail
from src.services.job_queue import (
    enqueue_run_job,
    publish_run_event,
    queue_depth,
    read_new_events,
    replay_run_events,
)
from src.services.prompt_registry import bootstrap_prompt_registry_for_tenant
from src.services.rls import apply_tenant_rls_policies
from src.services.run_state import STATUS_CANCELLED, is_terminal
from src.services.storage import (
    TenantContext,
    append_audit_log,
    consume_conversation_quota,
    create_conversation,
    create_webhook_endpoint,
    create_or_get_run,
    export_tenant_data,
    get_conversation,
    get_run,
    get_tenant_quota,
    get_tenant_usage,
    insert_message,
    list_audit_logs,
    list_conversations_with_latest_run,
    list_deletion_proofs,
    list_escalations,
    list_messages_for_conversation,
    list_webhook_endpoints,
    purge_expired_conversations,
    set_rbac_role,
    set_tenant_quota,
    update_run_status,
    update_escalation_status,
)
from src.services.webhooks import consume_webhook_jobs

import structlog

_log = structlog.get_logger(__name__)

router = APIRouter(prefix="/v1", tags=["v1"])

ALLOWED_ESCALATION_STATUSES = {"open", "in_progress", "resolved", "dismissed"}


def _audit(
    *,
    tenant_id: str,
    actor: ActorContext,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    payload: dict[str, object] | None = None,
) -> None:
    try:
        append_audit_log(
            tenant_id=tenant_id,
            actor_id=actor.subject,
            actor_role=actor.role,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            payload=payload,
        )
    except Exception:
        _log.warning(
            "audit_log_write_failed",
            tenant_id=tenant_id,
            actor_id=actor.subject,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            exc_info=True,
        )


def _parse_last_event_id(last_event_id: str | None, run_id: str) -> int:
    if not last_event_id:
        return 0
    try:
        parsed_run_id, parsed_seq = last_event_id.split(":", 1)
        if parsed_run_id != run_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Last-Event-ID run_id mismatch",
            )
        return int(parsed_seq)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid Last-Event-ID format. Expected <run_id>:<sequence>",
        ) from exc


def _event_to_payload(event: object) -> dict[str, object]:
    return {
        "sse_id": getattr(event, "sse_id"),
        "event_id": getattr(event, "event_id"),
        "sequence": getattr(event, "sequence"),
        "conversation_id": getattr(event, "conversation_id"),
        "run_id": getattr(event, "run_id"),
        "timestamp": getattr(event, "timestamp"),
        "author": getattr(event, "author"),
        "type": getattr(event, "type"),
        "payload": getattr(event, "payload"),
    }


def _format_sse(event_type: str, data: dict[str, object], sse_id: str) -> str:
    return f"id: {sse_id}\nevent: {event_type}\ndata: {json.dumps(data)}\n\n"


async def _stream_run_events(
    *,
    run_id: str,
    conversation_id: str,
    after_sequence: int,
) -> AsyncGenerator[str, None]:
    max_stream_seconds = float(os.getenv("SSE_STREAM_MAX_SECONDS", "300"))
    stream_started = asyncio.get_running_loop().time()
    replayed = replay_run_events(run_id=run_id, after_sequence=after_sequence)
    for event in replayed:
        payload = _event_to_payload(event)
        yield _format_sse(event.type, payload, event.sse_id)
        if event.type == "done":
            return

    last_stream_id = "0-0"
    while True:
        elapsed_seconds = asyncio.get_running_loop().time() - stream_started
        if elapsed_seconds >= max_stream_seconds:
            timeout_payload = {
                "message": "SSE stream timeout reached; reconnect with Last-Event-ID to resume",
                "run_id": run_id,
                "conversation_id": conversation_id,
            }
            synthetic_id = f"{run_id}:stream-timeout"
            yield _format_sse("error", timeout_payload, synthetic_id)
            return

        events, last_stream_id = await asyncio.to_thread(
            read_new_events,
            run_id=run_id,
            last_stream_id=last_stream_id,
            block_ms=1000,
        )
        if not events:
            run = get_run(run_id=run_id, conversation_id=conversation_id)
            if run and is_terminal(run.status):
                return
            continue

        for event in events:
            payload = _event_to_payload(event)
            yield _format_sse(event.type, payload, event.sse_id)
            if event.type == "done":
                return


@router.post("/conversations", response_model=ConversationCreateResponse)
def create_conversation_endpoint(
    request: ConversationCreateRequest,
    actor: ActorContext = Depends(get_actor_context),
    tenant: TenantContext = Depends(get_tenant_context),
    _: None = Depends(enforce_rate_limit),
    __: None = Depends(enforce_tenant_quota),
) -> ConversationCreateResponse:
    if not consume_conversation_quota(tenant_id=tenant.tenant_id):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Daily conversation quota exceeded for tenant",
        )
    conversation = create_conversation(tenant_id=tenant.tenant_id, metadata=request.metadata)
    _audit(
        tenant_id=tenant.tenant_id,
        actor=actor,
        action="conversation.create",
        resource_type="conversation",
        resource_id=conversation["id"],
        payload={"metadata_keys": sorted(list(request.metadata.keys()))},
    )
    return ConversationCreateResponse(**conversation)


@router.post("/admin/prompt-registry/reload", response_model=PromptRegistryReloadResponse)
def reload_prompt_registry_endpoint(
    actor: ActorContext = Depends(get_actor_context),
    tenant: TenantContext = Depends(get_tenant_context),
    _: None = Depends(enforce_admin_role),
) -> PromptRegistryReloadResponse:
    seeded = bootstrap_prompt_registry_for_tenant(tenant.tenant_id)
    _audit(
        tenant_id=tenant.tenant_id,
        actor=actor,
        action="prompt_registry.reload",
        resource_type="prompt_registry",
        payload={"seeded_prompts": seeded},
    )
    return PromptRegistryReloadResponse(tenant_id=tenant.tenant_id, seeded_prompts=seeded)


@router.get("/conversations", response_model=ConversationListResponse)
def list_conversations_endpoint(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    tenant: TenantContext = Depends(get_tenant_context),
) -> ConversationListResponse:
    rows = list_conversations_with_latest_run(tenant_id=tenant.tenant_id, limit=limit, offset=offset)
    items: list[ConversationSummary] = []
    for row in rows:
        latest_run = None
        if row.get("latest_run_id"):
            latest_run = ConversationRunSummary(
                run_id=row["latest_run_id"],
                status=row.get("latest_run_status"),
                retry_count=row.get("latest_run_retry_count"),
                failure_reason=row.get("latest_run_failure_reason"),
                created_at=row.get("latest_run_created_at"),
            )
        items.append(
            ConversationSummary(
                id=row["id"],
                tenant_id=row["tenant_id"],
                session_id=row.get("session_id"),
                status=row["status"],
                metadata=row.get("metadata") if isinstance(row.get("metadata"), dict) else {},
                retention_expires_at=row["retention_expires_at"],
                created_at=row["created_at"],
                updated_at=row["updated_at"],
                latest_run=latest_run,
            )
        )
    return ConversationListResponse(conversations=items)


@router.get("/conversations/{conversation_id}/transcript", response_model=TranscriptResponse)
def get_transcript_endpoint(
    conversation_id: str,
    tenant: TenantContext = Depends(get_tenant_context),
) -> TranscriptResponse:
    conversation = get_conversation(conversation_id=conversation_id, tenant_id=tenant.tenant_id)
    if not conversation:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")

    messages = list_messages_for_conversation(conversation_id=conversation_id, tenant_id=tenant.tenant_id)
    transcript_messages = [TranscriptMessage(**message) for message in messages]
    return TranscriptResponse(conversation_id=conversation_id, messages=transcript_messages)


@router.post("/conversations/{conversation_id}/messages")
def create_message_endpoint(
    conversation_id: str,
    request: MessageCreateRequest,
    stream: bool = Query(default=True),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    actor: ActorContext = Depends(get_actor_context),
    tenant: TenantContext = Depends(get_tenant_context),
    _: None = Depends(enforce_rate_limit),
    __: None = Depends(enforce_tenant_quota),
):
    conversation = get_conversation(conversation_id=conversation_id, tenant_id=tenant.tenant_id)
    if not conversation:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")

    guardrail = evaluate_input_guardrail(request.content)
    if not guardrail.allowed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Input rejected by guardrail policy",
        )

    if queue_depth() > get_queue_high_watermark():
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Run queue is saturated. Retry later."},
            headers={"Retry-After": "5"},
        )

    effective_idempotency_key = idempotency_key or str(uuid4())
    run_record, created = create_or_get_run(
        conversation_id=conversation_id,
        tenant_id=tenant.tenant_id,
        idempotency_key=effective_idempotency_key,
    )

    if created:
        redacted = redact_pii(request.content)
        encrypted, key_id = encrypt_text(request.content)
        insert_message(
            conversation_id=conversation_id,
            tenant_id=tenant.tenant_id,
            sender="user",
            content_redacted=redacted,
            content_encrypted=encrypted,
            encryption_key_id=key_id,
            role={"role": "user"},
            tokens=0,
            agent_name="user",
            tool_calls=[],
        )

        enqueue_run_job(
            run_id=run_record.run_id,
            conversation_id=conversation_id,
            tenant_id=tenant.tenant_id,
            user_text=request.content,
        )
        _audit(
            tenant_id=tenant.tenant_id,
            actor=actor,
            action="run.enqueue",
            resource_type="run",
            resource_id=run_record.run_id,
            payload={"conversation_id": conversation_id, "idempotency_key": effective_idempotency_key},
        )

    if not stream:
        return MessageCreateResponse(
            run_id=run_record.run_id,
            conversation_id=conversation_id,
            status=run_record.status,
        )

    after_sequence = _parse_last_event_id(last_event_id, run_record.run_id)
    return StreamingResponse(
        _stream_run_events(
            run_id=run_record.run_id,
            conversation_id=conversation_id,
            after_sequence=after_sequence,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


@router.get("/conversations/{conversation_id}/runs/{run_id}/events")
def stream_run_events_endpoint(
    conversation_id: str,
    run_id: str,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    tenant: TenantContext = Depends(get_tenant_context),
):
    run = get_run(run_id=run_id, conversation_id=conversation_id, tenant_id=tenant.tenant_id)
    if not run:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")

    after_sequence = _parse_last_event_id(last_event_id, run_id)
    return StreamingResponse(
        _stream_run_events(
            run_id=run_id,
            conversation_id=conversation_id,
            after_sequence=after_sequence,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


@router.patch("/conversations/{conversation_id}/runs/{run_id}", response_model=RunStatusResponse)
def cancel_run_endpoint(
    conversation_id: str,
    run_id: str,
    request: RunCancelRequest,
    actor: ActorContext = Depends(get_actor_context),
    tenant: TenantContext = Depends(get_tenant_context),
) -> RunStatusResponse:
    if request.status != STATUS_CANCELLED:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Only status='cancelled' is supported")

    run = get_run(run_id=run_id, conversation_id=conversation_id, tenant_id=tenant.tenant_id)
    if not run:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run not found")

    if not is_terminal(run.status):
        updated = update_run_status(run_id=run_id, next_status=STATUS_CANCELLED)
        publish_run_event(
            run_id=run_id,
            conversation_id=conversation_id,
            event_type="done",
            author="system",
            payload={"reason": "cancelled"},
        )
    else:
        updated = run

    _audit(
        tenant_id=tenant.tenant_id,
        actor=actor,
        action="run.cancel",
        resource_type="run",
        resource_id=run_id,
        payload={"conversation_id": conversation_id, "status": updated.status},
    )

    return RunStatusResponse(
        run_id=updated.run_id,
        conversation_id=updated.conversation_id,
        status=updated.status,
        retry_count=updated.retry_count,
        failure_reason=updated.failure_reason,
    )


@router.delete("/conversations/{conversation_id}/runs/{run_id}", response_model=RunStatusResponse)
def cancel_run_endpoint_legacy(
    conversation_id: str,
    run_id: str,
    actor: ActorContext = Depends(get_actor_context),
    tenant: TenantContext = Depends(get_tenant_context),
) -> RunStatusResponse:
    return cancel_run_endpoint(
        conversation_id=conversation_id,
        run_id=run_id,
        request=RunCancelRequest(status=STATUS_CANCELLED),
        actor=actor,
        tenant=tenant,
    )


@router.get("/escalations", response_model=EscalationListResponse)
def list_escalations_endpoint(
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    _: None = Depends(enforce_agent_or_admin_role),
    tenant: TenantContext = Depends(get_tenant_context),
) -> EscalationListResponse:
    rows = list_escalations(tenant_id=tenant.tenant_id, status_filter=status_filter, limit=limit)
    return EscalationListResponse(escalations=[EscalationSummary(**row) for row in rows])


@router.patch("/escalations/{escalation_id}", response_model=EscalationStatusUpdateResponse)
def update_escalation_endpoint(
    escalation_id: str,
    request: EscalationStatusUpdateRequest,
    actor: ActorContext = Depends(get_actor_context),
    tenant: TenantContext = Depends(get_tenant_context),
    _: None = Depends(enforce_agent_or_admin_role),
) -> EscalationStatusUpdateResponse:
    if request.status not in ALLOWED_ESCALATION_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid escalation status '{request.status}'",
        )

    updated = update_escalation_status(
        tenant_id=tenant.tenant_id,
        escalation_id=escalation_id,
        status_value=request.status,
    )
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Escalation not found")

    _audit(
        tenant_id=tenant.tenant_id,
        actor=actor,
        action="escalation.update_status",
        resource_type="escalation",
        resource_id=escalation_id,
        payload={"status": request.status},
    )
    return EscalationStatusUpdateResponse(escalation_id=escalation_id, status=request.status, updated=True)


@router.post("/admin/webhooks", response_model=WebhookEndpointResponse)
def create_webhook_endpoint_api(
    request: WebhookEndpointCreateRequest,
    actor: ActorContext = Depends(get_actor_context),
    tenant: TenantContext = Depends(get_tenant_context),
    _: None = Depends(enforce_admin_role),
) -> WebhookEndpointResponse:
    endpoint_id = create_webhook_endpoint(
        tenant_id=tenant.tenant_id,
        endpoint_url=request.endpoint_url,
        secret=request.secret,
    )
    rows = list_webhook_endpoints(tenant_id=tenant.tenant_id, active_only=False)
    endpoint = next((row for row in rows if row["id"] == endpoint_id), None)
    if not endpoint:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to create webhook endpoint")
    _audit(
        tenant_id=tenant.tenant_id,
        actor=actor,
        action="webhook.create",
        resource_type="webhook_endpoint",
        resource_id=endpoint_id,
        payload={"endpoint_url": request.endpoint_url},
    )
    return WebhookEndpointResponse(**endpoint)


@router.get("/admin/webhooks", response_model=WebhookEndpointListResponse)
def list_webhook_endpoints_endpoint(
    active_only: bool = Query(default=True),
    _: None = Depends(enforce_admin_role),
    tenant: TenantContext = Depends(get_tenant_context),
) -> WebhookEndpointListResponse:
    rows = list_webhook_endpoints(tenant_id=tenant.tenant_id, active_only=active_only)
    return WebhookEndpointListResponse(endpoints=[WebhookEndpointResponse(**row) for row in rows])


@router.post("/admin/webhooks/consume-once", response_model=WebhookConsumeResponse)
def consume_webhook_jobs_endpoint(
    max_messages: int = Query(default=10, ge=1, le=200),
    actor: ActorContext = Depends(get_actor_context),
    tenant: TenantContext = Depends(get_tenant_context),
    _: None = Depends(enforce_operator_role),
) -> WebhookConsumeResponse:
    processed = consume_webhook_jobs(max_messages=max_messages)
    _audit(
        tenant_id=tenant.tenant_id,
        actor=actor,
        action="webhook.consume_once",
        resource_type="webhook_job",
        payload={"max_messages": max_messages, "processed": processed},
    )
    return WebhookConsumeResponse(processed=processed)


@router.post("/admin/connectors/zendesk/test", response_model=ConnectorTestResponse)
def test_zendesk_connector_endpoint(
    request: ConnectorZendeskTestRequest,
    actor: ActorContext = Depends(get_actor_context),
    tenant: TenantContext = Depends(get_tenant_context),
    _: None = Depends(enforce_admin_role),
) -> ConnectorTestResponse:
    result = send_to_zendesk(
        subject=request.subject,
        comment=request.comment,
        external_id=request.external_id,
    )
    _audit(
        tenant_id=tenant.tenant_id,
        actor=actor,
        action="connector.zendesk.test",
        resource_type="connector",
        payload={"ok": result.ok, "status_code": result.status_code},
    )
    return ConnectorTestResponse(
        ok=result.ok,
        status_code=result.status_code,
        response_body=result.response_body,
        error_message=result.error_message,
    )


@router.post("/admin/connectors/slack/test", response_model=ConnectorTestResponse)
def test_slack_connector_endpoint(
    request: ConnectorSlackTestRequest,
    actor: ActorContext = Depends(get_actor_context),
    tenant: TenantContext = Depends(get_tenant_context),
    _: None = Depends(enforce_admin_role),
) -> ConnectorTestResponse:
    result = send_to_slack(channel=request.channel, text=request.text)
    _audit(
        tenant_id=tenant.tenant_id,
        actor=actor,
        action="connector.slack.test",
        resource_type="connector",
        payload={"ok": result.ok, "status_code": result.status_code},
    )
    return ConnectorTestResponse(
        ok=result.ok,
        status_code=result.status_code,
        response_body=result.response_body,
        error_message=result.error_message,
    )


@router.get("/admin/quota", response_model=TenantQuotaResponse)
def get_quota_endpoint(
    _: None = Depends(enforce_admin_role),
    tenant: TenantContext = Depends(get_tenant_context),
) -> TenantQuotaResponse:
    return TenantQuotaResponse(**get_tenant_quota(tenant.tenant_id))


@router.put("/admin/quota", response_model=TenantQuotaResponse)
def set_quota_endpoint(
    request: TenantQuotaUpdateRequest,
    actor: ActorContext = Depends(get_actor_context),
    tenant: TenantContext = Depends(get_tenant_context),
    _: None = Depends(enforce_admin_role),
) -> TenantQuotaResponse:
    set_tenant_quota(
        tenant_id=tenant.tenant_id,
        max_conversations_per_day=request.max_conversations_per_day,
        max_tokens_per_day=request.max_tokens_per_day,
        model_tier=request.model_tier,
    )
    _audit(
        tenant_id=tenant.tenant_id,
        actor=actor,
        action="quota.update",
        resource_type="tenant_quota",
        resource_id=tenant.tenant_id,
        payload={
            "max_conversations_per_day": request.max_conversations_per_day,
            "max_tokens_per_day": request.max_tokens_per_day,
            "model_tier": request.model_tier,
        },
    )
    return TenantQuotaResponse(**get_tenant_quota(tenant.tenant_id))


@router.get("/admin/usage", response_model=TenantUsageResponse)
def get_usage_endpoint(
    _: None = Depends(enforce_admin_role),
    tenant: TenantContext = Depends(get_tenant_context),
) -> TenantUsageResponse:
    return TenantUsageResponse(**get_tenant_usage(tenant_id=tenant.tenant_id))


@router.put("/admin/rbac/roles", response_model=RBACRoleAssignResponse)
def set_rbac_role_endpoint(
    request: RBACRoleAssignRequest,
    actor: ActorContext = Depends(get_actor_context),
    tenant: TenantContext = Depends(get_tenant_context),
    _: None = Depends(enforce_admin_role),
) -> RBACRoleAssignResponse:
    role_value = request.role.strip().lower()
    if role_value not in {"admin", "agent", "viewer"}:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid role")
    record_id = set_rbac_role(tenant_id=tenant.tenant_id, subject=request.subject, role=role_value)
    _audit(
        tenant_id=tenant.tenant_id,
        actor=actor,
        action="rbac.assign_role",
        resource_type="rbac_user",
        resource_id=request.subject,
        payload={"role": role_value},
    )
    return RBACRoleAssignResponse(record_id=record_id, tenant_id=tenant.tenant_id, subject=request.subject, role=role_value)


@router.get("/admin/audit-logs", response_model=AuditLogListResponse)
def list_audit_logs_endpoint(
    limit: int = Query(default=100, ge=1, le=1000),
    _: None = Depends(enforce_admin_role),
    tenant: TenantContext = Depends(get_tenant_context),
) -> AuditLogListResponse:
    rows = list_audit_logs(tenant_id=tenant.tenant_id, limit=limit)
    return AuditLogListResponse(entries=[AuditLogEntry(**row) for row in rows])


@router.post("/admin/retention/purge", response_model=RetentionPurgeResponse)
def purge_retention_endpoint(
    actor: ActorContext = Depends(get_actor_context),
    tenant: TenantContext = Depends(get_tenant_context),
    _: None = Depends(enforce_admin_role),
) -> RetentionPurgeResponse:
    deleted_conversation_ids = purge_expired_conversations(tenant_id=tenant.tenant_id)
    _audit(
        tenant_id=tenant.tenant_id,
        actor=actor,
        action="retention.purge",
        resource_type="conversation",
        payload={"deleted_count": len(deleted_conversation_ids)},
    )
    return RetentionPurgeResponse(tenant_id=tenant.tenant_id, deleted_conversation_ids=deleted_conversation_ids)


@router.get("/admin/deletion-proofs", response_model=DeletionProofListResponse)
def list_deletion_proofs_endpoint(
    limit: int = Query(default=100, ge=1, le=1000),
    _: None = Depends(enforce_admin_role),
    tenant: TenantContext = Depends(get_tenant_context),
) -> DeletionProofListResponse:
    rows = list_deletion_proofs(tenant_id=tenant.tenant_id, limit=limit)
    return DeletionProofListResponse(proofs=[DeletionProofSummary(**row) for row in rows])


@router.get("/admin/export", response_model=TenantExportResponse)
def export_tenant_endpoint(
    conversation_id: str | None = Query(default=None),
    actor: ActorContext = Depends(get_actor_context),
    tenant: TenantContext = Depends(get_tenant_context),
    _: None = Depends(enforce_admin_role),
) -> TenantExportResponse:
    export = export_tenant_data(tenant_id=tenant.tenant_id, conversation_id=conversation_id)
    _audit(
        tenant_id=tenant.tenant_id,
        actor=actor,
        action="tenant.export",
        resource_type="tenant",
        resource_id=tenant.tenant_id,
        payload={"conversation_id": conversation_id},
    )
    return TenantExportResponse(**export)


@router.post("/admin/rls/apply", response_model=RLSApplyResponse)
def apply_rls_endpoint(
    actor: ActorContext = Depends(get_actor_context),
    tenant: TenantContext = Depends(get_tenant_context),
    _: None = Depends(enforce_operator_role),
) -> RLSApplyResponse:
    result = apply_tenant_rls_policies()
    _audit(
        tenant_id=tenant.tenant_id,
        actor=actor,
        action="rls.apply",
        resource_type="database",
        payload={"tables_applied": result.tables_applied},
    )
    return RLSApplyResponse(tables_applied=result.tables_applied)
