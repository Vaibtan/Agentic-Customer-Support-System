# Agentic Customer Support - End-to-End Pipeline Diagram

This diagram reflects the current implementation-focused target architecture from `PLAN.md` (modular monolith + worker processes, deferred deployment concerns).

## 1) Component Diagram

```mermaid
flowchart LR
    U[User / React Frontend]

    subgraph API["API Process (FastAPI)"]
        A1[Auth + Tenant Resolver]
        A2[Idempotency + Run Controller]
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
        W1[Job Consumer]
        W2[Run State Manager]
        W3[ADK Runner + Supervisor]
        W4[Event Publisher]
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
        P3[(messages\ncontent_redacted/content_encrypted)]
        P4[(runs\nstatus + idempotency_key)]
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
    end

    U -->|POST /v1/conversations,\nPOST /messages| A1
    A1 --> A2
    A2 -->|persist| P2
    A2 -->|persist| P3
    A2 -->|create/update run| P4
    A2 -->|enqueue run job| R1
    A1 -->|rate limit| R3

    U <-->|SSE /messages stream| A3
    U -->|Last-Event-ID,\nIdempotency-Key| A3
    A3 -->|read/replay events| R2
    A3 -->|replay window| R4

    W1 -->|consume| R1
    W1 --> W2
    W2 -->|status transitions| P4
    W2 --> W3
    W3 --> T1
    W3 --> T2
    W3 --> T3
    T1 --> T4
    T4 -->|read-only role + timeout| PG
    T2 -->|vector retrieval| P7
    T2 -->|doc metadata| P6
    W3 --> W4
    W4 -->|publish incremental events| R2
    W4 -->|failed retries| R5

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
```

## 2) Request/Streaming Sequence

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant API as FastAPI API
    participant DB as Postgres
    participant J as Redis run_jobs_stream
    participant W as Agent Worker
    participant E as Redis run_events_stream

    C->>API: POST /v1/conversations/{id}/messages\n(Idempotency-Key, API key)
    API->>API: Auth + tenant scope + idempotency check
    API->>DB: Insert message (redacted/encrypted) + create/update run(status=queued)
    API->>J: Enqueue run job(run_id, conversation_id, tenant_id)
    API-->>C: 202 + run_id

    C->>API: Open SSE stream (Last-Event-ID optional)
    API->>E: Replay events after Last-Event-ID
    API-->>C: replayed incremental events

    W->>J: Consume run job
    W->>DB: run status -> running -> streaming
    W->>W: ADK supervisor routes to tools
    W->>E: Publish events (id=<run_id>:<sequence>, event_id, payload)
    API->>E: Read live events for run_id
    API-->>C: Stream events to client

    alt Cancel run
        C->>API: DELETE /v1/conversations/{id}/runs/{run_id}
        API->>DB: run status -> cancelled
        W->>E: Publish terminal done(reason=cancelled)
        API-->>C: Final done event
    else Normal completion
        W->>DB: run status -> done
        W->>E: Publish terminal done(reason=completed)
        API-->>C: Final done event
    end
```

