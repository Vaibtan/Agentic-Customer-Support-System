"use client";

import { FormEvent, useMemo, useState } from "react";

import { createConversation, createMessage } from "@/lib/api";
import { StreamEvent, streamRunEvents } from "@/lib/sse";

type TimelineItem = {
  id: string;
  eventType: string;
  author: string;
  text: string;
};

export default function ChatPage() {
  const [conversationId, setConversationId] = useState<string>("");
  const [input, setInput] = useState<string>("");
  const [status, setStatus] = useState<string>("idle");
  const [lastEventId, setLastEventId] = useState<string>("");
  const [timeline, setTimeline] = useState<TimelineItem[]>([]);

  const canSend = useMemo(() => input.trim().length > 0 && status !== "streaming", [input, status]);

  async function ensureConversationId(): Promise<string> {
    if (conversationId) {
      return conversationId;
    }
    const created = await createConversation({ channel: "nextjs_chat" });
    setConversationId(created.id);
    return created.id;
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSend) {
      return;
    }

    setStatus("submitting");
    const content = input.trim();
    setInput("");

    try {
      const convId = await ensureConversationId();
      const idempotencyKey = crypto.randomUUID();
      const run = await createMessage(convId, content, idempotencyKey);
      setStatus("streaming");
      let runCheckpoint = "";

      await streamRunEvents(convId, run.run_id, null, {
        onEvent: (eventType: string, envelope: StreamEvent) => {
          const text =
            typeof envelope.payload.text === "string"
              ? envelope.payload.text
              : JSON.stringify(envelope.payload);
          setTimeline((prev) => {
            if (prev.some((item) => item.id === envelope.event_id)) {
              return prev;
            }
            return [
              ...prev,
              {
                id: envelope.event_id,
                eventType,
                author: envelope.author,
                text
              }
            ];
          });
          runCheckpoint = envelope.sse_id;
          setLastEventId(runCheckpoint);
          if (eventType === "done") {
            setStatus("idle");
          }
        },
        onCheckpoint: (checkpoint: string) => {
          runCheckpoint = checkpoint;
          setLastEventId(checkpoint);
        },
        onError: () => setStatus("error"),
        onDone: () => setStatus("idle")
      });
    } catch (error) {
      setStatus("error");
      const message = error instanceof Error ? error.message : "Unknown error";
      setTimeline((prev) => [
        ...prev,
        {
          id: crypto.randomUUID(),
          eventType: "error",
          author: "system",
          text: message
        }
      ]);
    }
  }

  return (
    <main className="card" style={{ padding: "1rem" }}>
      <div style={{ marginBottom: "0.75rem" }}>
        <strong>Conversation:</strong>{" "}
        <span style={{ color: "var(--muted)" }}>{conversationId || "not created yet"}</span>
      </div>
      <div style={{ marginBottom: "0.75rem", color: "var(--muted)", fontSize: "0.85rem" }}>
        Last SSE checkpoint: {lastEventId || "none"}
      </div>
      <div style={{ marginBottom: "0.75rem" }}>
        <span className="badge">{status}</span>
      </div>

      <form onSubmit={onSubmit} style={{ display: "flex", gap: "0.5rem", marginBottom: "1rem" }}>
        <input
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Ask a support question..."
          style={{
            flex: 1,
            borderRadius: 10,
            border: "1px solid #cbd5e1",
            padding: "0.65rem 0.75rem"
          }}
        />
        <button
          type="submit"
          disabled={!canSend}
          style={{
            border: "none",
            borderRadius: 10,
            padding: "0.65rem 1rem",
            background: canSend ? "var(--brand)" : "#94a3b8",
            color: "white",
            cursor: canSend ? "pointer" : "not-allowed"
          }}
        >
          Send
        </button>
      </form>

      <section style={{ display: "grid", gap: "0.5rem" }}>
        {timeline.map((item) => (
          <article key={item.id} className="card" style={{ padding: "0.6rem 0.75rem" }}>
            <div style={{ fontSize: "0.8rem", color: "var(--muted)" }}>
              {item.eventType} - {item.author}
            </div>
            <div>{item.text}</div>
          </article>
        ))}
      </section>
    </main>
  );
}
