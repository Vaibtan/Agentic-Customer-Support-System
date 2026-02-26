from __future__ import annotations

from datetime import date, datetime
from typing import Any
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ConversationCreateRequest(BaseModel):
    metadata: dict[str, Any] = Field(default_factory=dict)


class ConversationCreateResponse(BaseModel):
    id: str
    tenant_id: str
    session_id: str
    retention_expires_at: datetime
    created_at: datetime


class ConversationRunSummary(BaseModel):
    run_id: str | None = None
    status: str | None = None
    retry_count: int | None = None
    failure_reason: str | None = None
    created_at: datetime | None = None


class ConversationSummary(BaseModel):
    id: str
    tenant_id: str
    session_id: str | None = None
    status: str
    metadata: dict[str, Any]
    retention_expires_at: datetime
    created_at: datetime
    updated_at: datetime
    latest_run: ConversationRunSummary | None = None


class ConversationListResponse(BaseModel):
    conversations: list[ConversationSummary]


class MessageCreateRequest(BaseModel):
    content: str = Field(min_length=1, max_length=12000)


class MessageCreateResponse(BaseModel):
    run_id: str
    conversation_id: str
    status: str


class RunStatusResponse(BaseModel):
    run_id: str
    conversation_id: str
    status: str
    retry_count: int
    failure_reason: str | None = None


class RunCancelRequest(BaseModel):
    status: Literal["cancelled"] = "cancelled"


class TranscriptMessage(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    sender: str
    content_redacted: str
    role: dict[str, Any]
    tokens: int
    agent_name: str | None
    tool_calls: list[dict[str, Any]]
    created_at: datetime


class TranscriptResponse(BaseModel):
    conversation_id: str
    messages: list[TranscriptMessage]


class PromptRegistryReloadResponse(BaseModel):
    tenant_id: str
    seeded_prompts: int


class EscalationSummary(BaseModel):
    id: str
    conversation_id: str
    run_id: str
    reason: str
    confidence: float | None = None
    status: str
    details: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class EscalationListResponse(BaseModel):
    escalations: list[EscalationSummary]


class EscalationStatusUpdateRequest(BaseModel):
    status: str = Field(min_length=1)


class EscalationStatusUpdateResponse(BaseModel):
    escalation_id: str
    status: str
    updated: bool


class WebhookEndpointCreateRequest(BaseModel):
    endpoint_url: str = Field(min_length=1)
    secret: str = Field(min_length=1, max_length=2048)


class WebhookEndpointResponse(BaseModel):
    id: str
    endpoint_url: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class WebhookEndpointListResponse(BaseModel):
    endpoints: list[WebhookEndpointResponse]


class ConnectorZendeskTestRequest(BaseModel):
    subject: str = Field(min_length=1)
    comment: str = Field(min_length=1)
    external_id: str = Field(min_length=1)


class ConnectorSlackTestRequest(BaseModel):
    channel: str = Field(min_length=1)
    text: str = Field(min_length=1)


class ConnectorTestResponse(BaseModel):
    ok: bool
    status_code: int | None = None
    response_body: str | None = None
    error_message: str | None = None


class TenantQuotaResponse(BaseModel):
    tenant_id: str
    max_conversations_per_day: int
    max_tokens_per_day: int
    model_tier: str


class TenantQuotaUpdateRequest(BaseModel):
    max_conversations_per_day: int = Field(ge=1)
    max_tokens_per_day: int = Field(ge=1)
    model_tier: str = Field(min_length=1)


class TenantUsageResponse(BaseModel):
    usage_date: datetime | date
    tenant_id: str
    conversations_count: int
    tokens_count: int


class RBACRoleAssignRequest(BaseModel):
    subject: str = Field(min_length=1)
    role: str = Field(min_length=1)


class RBACRoleAssignResponse(BaseModel):
    record_id: str
    tenant_id: str
    subject: str
    role: str


class AuditLogEntry(BaseModel):
    id: str
    actor_id: str
    actor_role: str
    action: str
    resource_type: str
    resource_id: str | None = None
    payload: dict[str, Any]
    previous_hash: str | None = None
    entry_hash: str
    created_at: datetime


class AuditLogListResponse(BaseModel):
    entries: list[AuditLogEntry]


class RetentionPurgeResponse(BaseModel):
    tenant_id: str
    deleted_conversation_ids: list[str]


class DeletionProofSummary(BaseModel):
    id: str
    conversation_id: str | None = None
    proof_hash: str
    deleted_at: datetime
    metadata: dict[str, Any]


class DeletionProofListResponse(BaseModel):
    proofs: list[DeletionProofSummary]


class TenantExportResponse(BaseModel):
    tenant_id: str
    conversations: list[dict[str, Any]]
    messages: list[dict[str, Any]]


class RLSApplyResponse(BaseModel):
    tables_applied: list[str]


class WebhookConsumeResponse(BaseModel):
    processed: int
