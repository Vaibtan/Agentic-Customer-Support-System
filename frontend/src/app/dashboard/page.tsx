"use client";

import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";

import {
  applyRlsPolicies,
  ConversationSummary,
  createWebhookEndpoint,
  EscalationSummary,
  getTenantQuota,
  getTenantUsage,
  listConversations,
  listEscalations,
  listWebhookEndpoints,
  TenantQuota,
  TenantUsage,
  updateEscalationStatus,
  updateTenantQuota
} from "@/lib/api";

type TranscriptMessage = {
  id: string;
  sender: string;
  content_redacted: string;
  created_at: string;
  agent_name: string | null;
};

const ESCALATION_STATUSES = ["open", "in_progress", "resolved", "dismissed"];

export default function DashboardPage() {
  const [conversationId, setConversationId] = useState<string>("");
  const [messages, setMessages] = useState<TranscriptMessage[]>([]);
  const [error, setError] = useState<string>("");
  const [conversationRows, setConversationRows] = useState<ConversationSummary[]>([]);
  const [loadingConversations, setLoadingConversations] = useState<boolean>(false);

  const [escalationStatusFilter, setEscalationStatusFilter] = useState<string>("open");
  const [escalations, setEscalations] = useState<EscalationSummary[]>([]);
  const [loadingEscalations, setLoadingEscalations] = useState<boolean>(false);

  const [quota, setQuota] = useState<TenantQuota | null>(null);
  const [usage, setUsage] = useState<TenantUsage | null>(null);
  const [webhookUrl, setWebhookUrl] = useState<string>("");
  const [webhookSecret, setWebhookSecret] = useState<string>("");
  const [webhookRows, setWebhookRows] = useState<Array<{ id: string; endpoint_url: string; is_active: boolean }>>([]);
  const [adminMessage, setAdminMessage] = useState<string>("");

  const canSaveQuota = useMemo(() => {
    if (!quota) {
      return false;
    }
    return quota.max_conversations_per_day > 0 && quota.max_tokens_per_day > 0 && quota.model_tier.trim().length > 0;
  }, [quota]);

  async function refreshConversations(): Promise<void> {
    setLoadingConversations(true);
    try {
      const rows = await listConversations(25, 0);
      setConversationRows(rows);
    } catch (refreshError) {
      setError(refreshError instanceof Error ? refreshError.message : "Failed to load conversations");
    } finally {
      setLoadingConversations(false);
    }
  }

  const refreshEscalations = useCallback(async (): Promise<void> => {
    setLoadingEscalations(true);
    try {
      const rows = await listEscalations(escalationStatusFilter);
      setEscalations(rows);
    } catch (refreshError) {
      setError(refreshError instanceof Error ? refreshError.message : "Failed to load escalations");
    } finally {
      setLoadingEscalations(false);
    }
  }, [escalationStatusFilter]);

  async function refreshAdminData(): Promise<void> {
    try {
      const [quotaData, usageData, endpoints] = await Promise.all([
        getTenantQuota(),
        getTenantUsage(),
        listWebhookEndpoints()
      ]);
      setQuota(quotaData);
      setUsage(usageData);
      setWebhookRows(endpoints.map((endpoint) => ({ id: endpoint.id, endpoint_url: endpoint.endpoint_url, is_active: endpoint.is_active })));
    } catch (refreshError) {
      setError(refreshError instanceof Error ? refreshError.message : "Failed to load admin modules");
    }
  }

  useEffect(() => {
    void refreshConversations();
    void refreshAdminData();
  }, []);

  useEffect(() => {
    void refreshEscalations();
  }, [refreshEscalations]);

  async function onLoadTranscript(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setMessages([]);
    if (!conversationId.trim()) {
      return;
    }

    const response = await fetch(`/api/chat/transcript/${conversationId.trim()}`);
    if (!response.ok) {
      setError(`Failed to fetch transcript (${response.status})`);
      return;
    }
    const body = (await response.json()) as { messages: TranscriptMessage[] };
    setMessages(body.messages);
  }

  async function onUpdateEscalation(escalationId: string, status: string): Promise<void> {
    try {
      await updateEscalationStatus(escalationId, status);
      await refreshEscalations();
    } catch (updateError) {
      setError(updateError instanceof Error ? updateError.message : "Failed to update escalation");
    }
  }

  async function onSaveQuota(): Promise<void> {
    if (!quota || !canSaveQuota) {
      return;
    }
    try {
      const updated = await updateTenantQuota({
        max_conversations_per_day: quota.max_conversations_per_day,
        max_tokens_per_day: quota.max_tokens_per_day,
        model_tier: quota.model_tier
      });
      setQuota(updated);
      setAdminMessage("Quota updated");
    } catch (saveError) {
      setError(saveError instanceof Error ? saveError.message : "Failed to update quota");
    }
  }

  async function onCreateWebhook(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    if (!webhookUrl.trim() || !webhookSecret.trim()) {
      return;
    }
    try {
      await createWebhookEndpoint(webhookUrl.trim(), webhookSecret.trim());
      setWebhookUrl("");
      setWebhookSecret("");
      await refreshAdminData();
      setAdminMessage("Webhook endpoint created");
    } catch (createError) {
      setError(createError instanceof Error ? createError.message : "Failed to create webhook endpoint");
    }
  }

  async function onApplyRls(): Promise<void> {
    try {
      const applied = await applyRlsPolicies();
      setAdminMessage(`RLS policies applied to ${applied.length} tables`);
    } catch (applyError) {
      setError(applyError instanceof Error ? applyError.message : "Failed to apply RLS policies");
    }
  }

  return (
    <main className="card" style={{ padding: "1rem", display: "grid", gap: "1rem" }}>
      <section>
        <h2 style={{ marginTop: 0 }}>Conversation Dashboard</h2>
        <p style={{ color: "var(--muted)" }}>Inspect runs, escalate low-confidence answers, and administer tenant controls.</p>
      </section>

      {error ? (
        <div className="card" style={{ padding: "0.75rem", color: "#b91c1c" }}>
          {error}
        </div>
      ) : null}
      {adminMessage ? (
        <div className="card" style={{ padding: "0.75rem", color: "#166534" }}>
          {adminMessage}
        </div>
      ) : null}

      <section style={{ display: "grid", gap: "0.5rem" }}>
        <h3 style={{ margin: 0 }}>Conversations</h3>
        <button
          type="button"
          onClick={() => void refreshConversations()}
          style={{ border: "none", borderRadius: 10, padding: "0.55rem 0.9rem", background: "var(--brand)", color: "white", cursor: "pointer", width: "fit-content" }}
        >
          {loadingConversations ? "Refreshing..." : "Refresh Conversations"}
        </button>
        {conversationRows.map((conversation) => (
          <article key={conversation.id} className="card" style={{ padding: "0.65rem 0.75rem" }}>
            <div style={{ fontSize: "0.8rem", color: "var(--muted)" }}>{conversation.id}</div>
            <div>
              <strong>Conversation status:</strong> {conversation.status}
            </div>
            <div>
              <strong>Latest run:</strong> {conversation.latest_run?.status ?? "no runs yet"}
            </div>
          </article>
        ))}
      </section>

      <section style={{ display: "grid", gap: "0.5rem" }}>
        <h3 style={{ margin: 0 }}>Human Escalation Queue</h3>
        <div style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
          <label htmlFor="status-filter">Status:</label>
          <select
            id="status-filter"
            value={escalationStatusFilter}
            onChange={(event) => setEscalationStatusFilter(event.target.value)}
            style={{ borderRadius: 8, padding: "0.4rem 0.5rem" }}
          >
            {ESCALATION_STATUSES.map((status) => (
              <option key={status} value={status}>
                {status}
              </option>
            ))}
          </select>
          <button
            type="button"
            onClick={() => void refreshEscalations()}
            style={{ border: "none", borderRadius: 8, padding: "0.45rem 0.7rem", background: "var(--accent)", color: "#0f172a", cursor: "pointer" }}
          >
            {loadingEscalations ? "Refreshing..." : "Refresh"}
          </button>
        </div>
        {escalations.map((escalation) => (
          <article key={escalation.id} className="card" style={{ padding: "0.65rem 0.75rem", display: "grid", gap: "0.35rem" }}>
            <div style={{ fontSize: "0.8rem", color: "var(--muted)" }}>
              {escalation.id} - run {escalation.run_id}
            </div>
            <div>
              <strong>Reason:</strong> {escalation.reason}
            </div>
            <div>
              <strong>Confidence:</strong> {escalation.confidence ?? "n/a"}
            </div>
            <div>
              <strong>Status:</strong> {escalation.status}
            </div>
            <div style={{ display: "flex", gap: "0.5rem" }}>
              <button type="button" onClick={() => void onUpdateEscalation(escalation.id, "in_progress")}>In Progress</button>
              <button type="button" onClick={() => void onUpdateEscalation(escalation.id, "resolved")}>Resolve</button>
              <button type="button" onClick={() => void onUpdateEscalation(escalation.id, "dismissed")}>Dismiss</button>
            </div>
          </article>
        ))}
      </section>

      <section style={{ display: "grid", gap: "0.5rem" }}>
        <h3 style={{ margin: 0 }}>Transcript Inspector</h3>
        <form onSubmit={onLoadTranscript} style={{ display: "flex", gap: "0.5rem" }}>
          <input
            value={conversationId}
            onChange={(e) => setConversationId(e.target.value)}
            placeholder="conversation id"
            style={{ flex: 1, borderRadius: 10, border: "1px solid #cbd5e1", padding: "0.65rem 0.75rem" }}
          />
          <button type="submit">Load</button>
        </form>
        <section style={{ display: "grid", gap: "0.5rem" }}>
          {messages.map((message) => (
            <article key={message.id} className="card" style={{ padding: "0.65rem 0.75rem" }}>
              <div style={{ fontSize: "0.8rem", color: "var(--muted)" }}>
                {message.sender} {message.agent_name ? `- ${message.agent_name}` : ""} - {message.created_at}
              </div>
              <div>{message.content_redacted}</div>
            </article>
          ))}
        </section>
      </section>

      <section style={{ display: "grid", gap: "0.6rem" }}>
        <h3 style={{ margin: 0 }}>Admin Modules</h3>
        <article className="card" style={{ padding: "0.75rem", display: "grid", gap: "0.5rem" }}>
          <strong>Quota and Usage</strong>
          {quota ? (
            <>
              <label>
                Max Conversations / Day
                <input
                  type="number"
                  value={quota.max_conversations_per_day}
                  onChange={(event) =>
                    setQuota((current) => (current ? { ...current, max_conversations_per_day: Number(event.target.value) } : current))
                  }
                />
              </label>
              <label>
                Max Tokens / Day
                <input
                  type="number"
                  value={quota.max_tokens_per_day}
                  onChange={(event) =>
                    setQuota((current) => (current ? { ...current, max_tokens_per_day: Number(event.target.value) } : current))
                  }
                />
              </label>
              <label>
                Model Tier
                <input
                  value={quota.model_tier}
                  onChange={(event) => setQuota((current) => (current ? { ...current, model_tier: event.target.value } : current))}
                />
              </label>
              <button type="button" onClick={() => void onSaveQuota()} disabled={!canSaveQuota}>
                Save Quota
              </button>
            </>
          ) : (
            <span style={{ color: "var(--muted)" }}>Loading quota...</span>
          )}
          {usage ? (
            <div style={{ color: "var(--muted)" }}>
              Usage: {usage.conversations_count} conversations, {usage.tokens_count} tokens
            </div>
          ) : null}
        </article>

        <article className="card" style={{ padding: "0.75rem", display: "grid", gap: "0.5rem" }}>
          <strong>Webhook Endpoints</strong>
          <form onSubmit={(event) => void onCreateWebhook(event)} style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
            <input
              placeholder="https://your-webhook"
              value={webhookUrl}
              onChange={(event) => setWebhookUrl(event.target.value)}
              style={{ flex: 1, minWidth: 220 }}
            />
            <input
              placeholder="secret"
              value={webhookSecret}
              onChange={(event) => setWebhookSecret(event.target.value)}
              style={{ flex: 1, minWidth: 160 }}
            />
            <button type="submit">Add Webhook</button>
          </form>
          {webhookRows.map((webhook) => (
            <div key={webhook.id} style={{ fontSize: "0.9rem", color: "var(--muted)" }}>
              {webhook.endpoint_url} ({webhook.is_active ? "active" : "inactive"})
            </div>
          ))}
        </article>

        <article className="card" style={{ padding: "0.75rem", display: "grid", gap: "0.5rem" }}>
          <strong>RLS Controls</strong>
          <button type="button" onClick={() => void onApplyRls()} style={{ width: "fit-content" }}>
            Apply Tenant RLS Policies
          </button>
        </article>
      </section>
    </main>
  );
}
