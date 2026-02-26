# Agentic Customer Support - End-to-End Pipeline Diagram

This diagram reflects the current implementation-focused target architecture from `PLAN.md` (Next.js frontend + FastAPI + worker processes, with deployment concerns deferred).

## 1) Component Diagram

```mermaid
flowchart LR
    subgraph FE["Next.js Frontend App"]
        U[User Browser]
        F1[Chat UI + Dashboard UI]
        F2[Next.js Route Handlers (BFF)]
    end

    subgraph API["API Process (FastAPI)"]
        A1[Auth + Tenant Resolver]
        A2[Idempotency + Run Controller]
        A5[Queue Depth Guard\nXLEN watermark check]
        A3[SSE Gateway + Replay]
        A4[Correlation Middleware]
    end

    subgraph REDIS["Redis"]
        R1[(run_jobs_stream)]
        R2[(run_events_stream)]
        R3[(rate_limit windows)]
        R4[(replay buffer)]
        R5[(dead_letter_stream)]
    end

    subgraph WORKER["Agent Worker Process"]
        W1[Job Consumer\n(at-least-once)]
        W2[Run State Manager]
        W3[ADK Runner + Supervisor]
        W6[Model Router + Budget Guard\n(per-agent model, soft/hard caps)]
        W5[Dedupe + Retry Manager\n(event_id, run_id:sequence)]
        W4[Event Publisher]
    end

    subgraph LLM["LLM Gateway"]
        M1[LiteLLM Proxy]
        M2[(OpenAI Models\n(gpt-4o-mini / gpt-4o))]
    end

    subgraph TOOLS["Tool Layer"]
        T1[SQL Tool]
        T2[RAG Tool]
        T3[Web Search Tool]
        T4[SQL Validator\nsqlglot + allowlists]
    end

    subgraph INGEST["Ingestion Worker Process"]
        I1[PDF/Doc Parser + Chunker]
        I2[Embedding Generator]
        I3[Metadata Enricher\npage/section/category/version]
    end

    subgraph PG["PostgreSQL + pgvector"]
        P1[(tenants)]
        P2[(conversations)]
        P3[(messages\ncontent_redacted/content_encrypted/encryption_key_id)]
        P4[(runs\nstatus + idempotency_key + retry_count + failure_reason)]
        P5[(deletion_log)]
        P6[(t_docs)]
        P7[(t_docs_chunks + vectors)]
    end

    subgraph OBS["Observability"]
        O1[structlog]
        O2[OpenTelemetry]
        O3[Sentry]
        O4[LangFuse]
        O5[PostHog]
        O6[Prometheus]
        O7[Loki]
        O8[Tempo]
        O9[Grafana]
    end

    U --> F1
    F1 -->|POST /chat/messages| F2
    F2 -->|POST /v1/conversations,\nPOST /messages| A1
    A1 --> A2
    A2 --> A5
    A5 -->|persist| P2
    A5 -->|persist| P3
    A5 -->|create/update run| P4
    A5 -->|enqueue run job| R1
    A1 -->|rate limit| R3

    F1 -->|Open SSE stream| F2
    F2 <-->|SSE /messages stream| A3
    F2 -->|Last-Event-ID,\nIdempotency-Key| A3
    A3 -->|read/replay events| R2
    A3 -->|replay window| R4

    W1 -->|consume| R1
    W1 --> W2
    W2 -->|status transitions| P4
    W2 --> W3
    W3 --> W6
    W6 --> M1
    M1 --> M2
    W3 --> T1
    W3 --> T2
    W3 --> T3
    T1 --> T4
    T4 -->|read-only role + timeout| PG
    T2 -->|vector retrieval| P7
    T2 -->|doc metadata| P6
    W3 --> W5
    W5 --> W4
    W5 -->|bounded retry/backoff| R1
    W5 -->|poison job metadata| R5
    W4 -->|publish incremental events| R2

    I1 --> I2
    I2 --> I3
    I3 -->|upsert docs| P6
    I3 -->|upsert chunks + vectors| P7

    A4 -. tracing/log context .-> O1
    A4 -. spans .-> O2
    API -. errors .-> O3
    WORKER -. errors .-> O3
    WORKER -. LLM traces .-> O4
    API -. product events .-> O5
    API -. /metrics .-> O6
    WORKER -. /metrics .-> O6
    API -. JSON logs .-> O7
    WORKER -. JSON logs .-> O7
    O2 -. trace export .-> O8
    O6 --> O9
    O7 --> O9
    O8 --> O9
```

## 2) Request/Streaming Sequence

```mermaid
sequenceDiagram
    autonumber
    participant C as Browser Client
    participant FE as Next.js BFF
    participant API as FastAPI API
    participant DB as Postgres
    participant J as Redis run_jobs_stream
    participant W as Agent Worker
    participant E as Redis run_events_stream
    participant D as Redis dead_letter_stream

    C->>FE: POST /chat/messages
    FE->>API: POST /v1/conversations/{id}/messages\n(Idempotency-Key, server-side tenant API key)
    API->>API: Auth + tenant scope + idempotency check
    API->>J: Check XLEN(run_jobs_stream)
    alt Queue depth exceeds high watermark
        API-->>FE: 503 Service Unavailable + Retry-After
        FE-->>C: 503 Service Unavailable + Retry-After
    else Queue depth below watermark
        API->>DB: Insert message (redacted/encrypted) + create/update run(status=queued)
        API->>J: Enqueue run job(run_id, conversation_id, tenant_id)
        API-->>FE: 202 + run_id
        FE-->>C: 202 + run_id
    end

    C->>FE: Open SSE stream (Last-Event-ID optional)
    FE->>API: Open SSE stream (Last-Event-ID optional)
    API->>API: Parse Last-Event-ID (<run_id>:<sequence>)
    alt Last-Event-ID run_id mismatch
        API-->>FE: 409 Conflict
        FE-->>C: 409 Conflict
    else Last-Event-ID valid
        API->>E: Replay events after Last-Event-ID
        API-->>FE: replayed incremental events
        FE-->>C: replayed incremental events
    end

    W->>J: Consume run job
    W->>DB: run status -> running -> streaming
    W->>W: ADK supervisor routes to tools
    W->>W: Dedupe by (event_id, run_id:sequence) + bounded retry/backoff policy
    W->>E: Publish events (id=<run_id>:<sequence>, event_id, payload)
    API->>E: Read live events for run_id
    API-->>FE: Stream events
    FE-->>C: Stream events to browser

    alt Transient failure and retry_count < max
        W->>DB: run retry_count += 1
        W->>J: Requeue run job with backoff
    else No transient failure
        W->>W: Continue run execution
    end

    alt Cancel run
        C->>FE: DELETE /chat/runs/{run_id}
        FE->>API: DELETE /v1/conversations/{id}/runs/{run_id}
        API->>DB: run status -> cancelled
        W->>E: Publish terminal done(reason=cancelled)
        API-->>FE: Final done event
        FE-->>C: Final done event
    else Failure/timeout
        W->>DB: run status -> failed|timed_out
        W->>D: Write failure metadata (when retries exhausted / poison)
        W->>E: Publish terminal done(reason=failed|timed_out)
        API-->>FE: Final done event
        FE-->>C: Final done event
    else Normal completion
        W->>DB: run status -> done
        W->>E: Publish terminal done(reason=completed)
        API-->>FE: Final done event
        FE-->>C: Final done event
    end
```

## 3) Agent Orchestration Sequence (ADK Inner Loop -> SSE)

```mermaid
sequenceDiagram
    autonumber
    participant W as Agent Worker (ADK Runner)
    participant S as Supervisor/Triage Agent
    participant SQL as SQL Agent
    participant RAG as Knowledge Base Agent
    participant V as SQL Validator (sqlglot + allowlists)
    participant PG as Postgres (read-only role)
    participant L as LiteLLM Proxy
    participant E as Redis run_events_stream
    participant FE as Next.js BFF
    participant API as SSE Gateway
    participant C as Browser Client

    W->>S: Start run (conversation context + user message)
    S->>L: Route/plan call (mini model)

    alt SQL-heavy intent
        S->>E: Publish SSE event: agent_transfer(supervisor -> database_agent)
        S->>SQL: transfer_to_agent(database_agent)
        SQL->>E: Publish SSE event: tool_call(run_sql_queries)
        SQL->>V: Validate generated SQL AST + allowlist + LIMIT
        V->>PG: Execute validated SELECT (read-only, statement_timeout)
        PG-->>SQL: Rows
        SQL->>E: Publish SSE event: message(partial SQL findings)
        SQL->>S: transfer_back(result summary)
        S->>E: Publish SSE event: agent_transfer(database_agent -> supervisor)
    else KB/RAG-heavy intent
        S->>E: Publish SSE event: agent_transfer(supervisor -> knowledge_base_agent)
        S->>RAG: transfer_to_agent(knowledge_base_agent)
        RAG->>E: Publish SSE event: tool_call(retriever/reranker/sufficiency_checker)
        RAG->>L: Decompose/check/synthesize calls (model selected per step)
        RAG->>S: transfer_back(cited answer draft)
        S->>E: Publish SSE event: agent_transfer(knowledge_base_agent -> supervisor)
    end

    S->>L: Final synthesis/response call
    S->>E: Publish SSE event: message(final assistant response)
    S->>E: Publish SSE event: done(reason=completed)
    API->>E: Read live events
    API-->>FE: Stream tool_call / agent_transfer / message / done
    FE-->>C: Stream tool_call / agent_transfer / message / done
```
