export type StreamEvent = {
  sse_id: string;
  event_id: string;
  sequence: number;
  conversation_id: string;
  run_id: string;
  timestamp: string;
  author: string;
  type: string;
  payload: Record<string, unknown>;
};

export type SSEHandlers = {
  onEvent: (eventType: string, event: StreamEvent) => void;
  onError?: (error: Error) => void;
  onDone?: () => void;
  onCheckpoint?: (lastEventId: string) => void;
};

export async function streamRunEvents(
  conversationId: string,
  runId: string,
  lastEventId: string | null,
  handlers: SSEHandlers
): Promise<void> {
  const maxReconnects = 5;
  let reconnectAttempt = 0;
  let checkpoint = lastEventId;
  while (reconnectAttempt <= maxReconnects) {
    const url = new URL(`/api/chat/events/${conversationId}/${runId}`, window.location.origin);
    if (checkpoint) {
      url.searchParams.set("lastEventId", checkpoint);
    }
    try {
      const response = await fetch(url.toString(), {
        method: "GET",
        headers: {
          Accept: "text/event-stream"
        }
      });
      if (!response.ok || !response.body) {
        throw new Error(`SSE connect failed (${response.status})`);
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (true) {
        const { done, value } = await reader.read();
        if (done) {
          throw new Error("SSE stream closed before terminal event");
        }
        buffer += decoder.decode(value, { stream: true });
        const chunks = buffer.split("\n\n");
        buffer = chunks.pop() ?? "";

        for (const chunk of chunks) {
          const lines = chunk.split("\n");
          let eventType = "message";
          let data = "";
          for (const line of lines) {
            if (line.startsWith("event: ")) {
              eventType = line.slice(7).trim();
            } else if (line.startsWith("data: ")) {
              data += line.slice(6);
            }
          }
          if (!data) {
            continue;
          }
          const parsed = JSON.parse(data) as StreamEvent;
          checkpoint = parsed.sse_id;
          handlers.onCheckpoint?.(checkpoint);
          handlers.onEvent(eventType, parsed);
          if (eventType === "done") {
            handlers.onDone?.();
            return;
          }
        }
      }
    } catch (error) {
      reconnectAttempt += 1;
      if (reconnectAttempt > maxReconnects) {
        handlers.onError?.(error as Error);
        throw error;
      }
      const delayMs = Math.min(3000, 200 * 2 ** reconnectAttempt);
      await new Promise((resolve) => window.setTimeout(resolve, delayMs));
    }
  }
}
