export type ConversationCreateResponse = {
  id: string;
  tenant_id: string;
  session_id: string;
  retention_expires_at: string;
  created_at: string;
};

export type MessageCreateResponse = {
  run_id: string;
  conversation_id: string;
  status: string;
};

export type ConversationRunSummary = {
  run_id: string | null;
  status: string | null;
  retry_count: number | null;
  failure_reason: string | null;
  created_at: string | null;
};

export type ConversationSummary = {
  id: string;
  tenant_id: string;
  session_id: string | null;
  status: string;
  metadata: Record<string, unknown>;
  retention_expires_at: string;
  created_at: string;
  updated_at: string;
  latest_run: ConversationRunSummary | null;
};

export type EscalationSummary = {
  id: string;
  conversation_id: string;
  run_id: string;
  reason: string;
  confidence: number | null;
  status: string;
  details: Record<string, unknown>;
  created_at: string;
  updated_at: string;
};

export type TenantQuota = {
  tenant_id: string;
  max_conversations_per_day: number;
  max_tokens_per_day: number;
  model_tier: string;
};

export type TenantQuotaUpdate = {
  max_conversations_per_day: number;
  max_tokens_per_day: number;
  model_tier: string;
};

export type TenantUsage = {
  usage_date: string;
  tenant_id: string;
  conversations_count: number;
  tokens_count: number;
};

export type WebhookEndpoint = {
  id: string;
  endpoint_url: string;
  is_active: boolean;
  created_at: string;
  updated_at: string;
};

const JSON_HEADERS: HeadersInit = {
  "Content-Type": "application/json"
};

async function ensureOk(response: Response): Promise<Response> {
  if (!response.ok) {
    const text = await response.text();
    throw new Error(`Request failed (${response.status}): ${text}`);
  }
  return response;
}

export async function createConversation(metadata: Record<string, unknown> = {}): Promise<ConversationCreateResponse> {
  const response = await fetch("/api/chat/conversations", {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ metadata })
  });
  await ensureOk(response);
  return (await response.json()) as ConversationCreateResponse;
}

export async function listConversations(limit = 20, offset = 0): Promise<ConversationSummary[]> {
  const query = new URLSearchParams({
    limit: String(limit),
    offset: String(offset)
  });
  const response = await fetch(`/api/chat/conversations?${query.toString()}`, {
    method: "GET"
  });
  await ensureOk(response);
  const body = (await response.json()) as { conversations: ConversationSummary[] };
  return body.conversations;
}

export async function createMessage(
  conversationId: string,
  content: string,
  idempotencyKey: string
): Promise<MessageCreateResponse> {
  const response = await fetch("/api/chat/messages", {
    method: "POST",
    headers: {
      ...JSON_HEADERS,
      "Idempotency-Key": idempotencyKey
    },
    body: JSON.stringify({ conversationId, content })
  });
  await ensureOk(response);
  return (await response.json()) as MessageCreateResponse;
}

export async function listEscalations(statusFilter?: string): Promise<EscalationSummary[]> {
  const query = new URLSearchParams();
  if (statusFilter) {
    query.set("status", statusFilter);
  }
  const response = await fetch(`/api/escalations?${query.toString()}`, { method: "GET" });
  await ensureOk(response);
  const body = (await response.json()) as { escalations: EscalationSummary[] };
  return body.escalations;
}

export async function updateEscalationStatus(escalationId: string, status: string): Promise<void> {
  const response = await fetch(`/api/escalations/${encodeURIComponent(escalationId)}`, {
    method: "PATCH",
    headers: JSON_HEADERS,
    body: JSON.stringify({ status })
  });
  await ensureOk(response);
}

export async function getTenantQuota(): Promise<TenantQuota> {
  const response = await fetch("/api/admin/quota", { method: "GET" });
  await ensureOk(response);
  return (await response.json()) as TenantQuota;
}

export async function updateTenantQuota(payload: TenantQuotaUpdate): Promise<TenantQuota> {
  const response = await fetch("/api/admin/quota", {
    method: "PUT",
    headers: JSON_HEADERS,
    body: JSON.stringify(payload)
  });
  await ensureOk(response);
  return (await response.json()) as TenantQuota;
}

export async function getTenantUsage(): Promise<TenantUsage> {
  const response = await fetch("/api/admin/usage", { method: "GET" });
  await ensureOk(response);
  return (await response.json()) as TenantUsage;
}

export async function listWebhookEndpoints(): Promise<WebhookEndpoint[]> {
  const response = await fetch("/api/admin/webhooks", { method: "GET" });
  await ensureOk(response);
  const body = (await response.json()) as { endpoints: WebhookEndpoint[] };
  return body.endpoints;
}

export async function createWebhookEndpoint(endpoint_url: string, secret: string): Promise<WebhookEndpoint> {
  const response = await fetch("/api/admin/webhooks", {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify({ endpoint_url, secret })
  });
  await ensureOk(response);
  return (await response.json()) as WebhookEndpoint;
}

export async function applyRlsPolicies(): Promise<string[]> {
  const response = await fetch("/api/admin/rls/apply", {
    method: "POST"
  });
  await ensureOk(response);
  const body = (await response.json()) as { tables_applied: string[] };
  return body.tables_applied;
}
