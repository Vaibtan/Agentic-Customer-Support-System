# Agentic Customer Support — Architecture Review & Refined Extended Plan

## Context

The user has built a multi-agent customer support POC and authored an extended plan document (`agentic_customer_support_extended_plan.md`) proposing how to evolve it toward production. This review audits the current codebase against the plan, identifies logical gaps and contradictions, and produces a refined architecture with additional recommendations (including PostHog, LangFuse, Sentry, and other observability/tooling additions).

---

## 1. Critical Findings: Plan vs. Reality

### 1.1 Framework Mismatch (Plan Contradiction)
- **Plan says:** "OpenAI Agents SDK" (Sections 1, 2, README)
- **Reality:** The code uses **Google ADK** (`google.adk`), bridged to OpenAI via a custom `LiteLLMModel` adapter (`src/models/litellm_model.py`)
- **Impact:** Every plan item referencing "OpenAI Agents SDK" is inaccurate. The guardrails module (`src/agent_team/guardrails/input_rails.py`) imports from the `agents` package (OpenAI SDK) which is **not in `pyproject.toml`** — making it dead code that crashes on import

### 1.2 No API Layer Exists (Plan Assumption Invalid)
- **Plan says:** "Add structured logging to existing FastAPI endpoints" (Section 13)
- **Reality:** `src/api/routes.py` and `src/api/dependencies.py` are empty single-line stubs. The entire app runs as a CLI `while True` loop in `main.py`. There are **no FastAPI endpoints, no WebSocket, no SSE**
- **Impact:** The plan's Phase A ("introduce message bus to decouple request handling") assumes an HTTP request handler exists — it does not
- **Decision:** Deprecate/remove CLI runtime path and replace it with FastAPI + Next.js frontend/dashboard as the only supported interface

### 1.3 Vector DB Already Works (Premature Migration in Plan)
- **Plan says:** "Replace ad-hoc RAG with a proper embeddings pipeline + Vector DB" (Phase B)
- **Reality:** pgvector with HNSW index (`vector_ip_ops`, `m=16`, `ef_construction=128`) is already working. `config/ingest.py` has a functional async batch embedding pipeline with `text-embedding-3-small` at 1536 dimensions
- **Impact:** Migrating to Weaviate/Milvus/Pinecone before serving a single HTTP request is premature. The real RAG problems are: f-string SQL interpolation, no metadata filtering, no re-ranking, unbounded `top_k`

### 1.4 Security Vulnerabilities Absent from Plan
The plan's security section (Section 7) covers TLS, RBAC, PII, and Vault. It **completely misses**:

- **SQL Injection in `sql_agent.py:33`:** `conn.execute(text(query))` where `query` is raw LLM-generated SQL — can execute `DROP TABLE`, `DELETE`, `UPDATE` with zero protection
- **RAG SQL Injection in `rag_agent.py:38-43`:** `top_k` is f-string interpolated with no upper bound; the LLM controls this parameter
- **Bare `except:` in `utils.py:24`:** Catches `KeyboardInterrupt`, `SystemExit`, and all exceptions silently, returning `None` — makes debugging embedding failures impossible

### 1.5 Phasing Order Issues
- PII redaction is in Phase D but data is already flowing through the system
- Phase A assumes an existing API layer that doesn't exist
- Session persistence (`InMemorySessionService` → DB-backed) is not explicitly planned
- Test framework is mentioned in Section 12 but given no phase assignment — dangerous for safe refactoring

### 1.6 Infrastructure Gaps Not Addressed
| Gap | Status |
|-----|--------|
| `Dockerfile` | Empty (0 bytes) — app cannot be containerized |
| `docker-compose.yml` | No app service — only postgres + redis |
| `.env.example` | Does not exist — no documented env vars |
| `pyproject.toml` | Duplicate `dependencies` key (TOML spec violation) |
| Redis | In docker-compose but zero usage in code |
| Connection pooling | New `create_engine()` per tool call — will exhaust DB connections under load |

---

## 2. Refined Observability Stack

The plan proposes Prometheus + Grafana + Loki + Tempo + OpenTelemetry. This is a solid foundation but incomplete. Here is the full layered observability design:

```
Layer 1: Infrastructure Metrics     -> Prometheus + Grafana
Layer 2: Distributed Tracing        -> OpenTelemetry SDK -> Tempo (or Jaeger)
Layer 3: Structured Logging         -> structlog (JSON) -> Loki -> Grafana
Layer 4: Error Tracking             -> Sentry
Layer 5: LLM-Specific Observability -> LangFuse (self-hosted)
Layer 6: Product/Behavior Analytics -> PostHog
Layer 7: Correlation Glue           -> Request ID / Trace ID middleware
```

### Layer 1: Prometheus + Grafana (Infrastructure)
Custom metrics to expose:
- `agent_routing_total` (Counter) — by `agent_name`, `status`
- `tool_call_duration_seconds` (Histogram) — by `tool_name`, `agent_name`
- `llm_tokens_total` (Counter) — by `model`, `agent_name`, `token_type`
- `active_conversations` (Gauge)
- `rag_retrieval_duration_seconds` (Histogram)

### Layer 2: OpenTelemetry (Distributed Tracing)
Three instrumentation levels:
- **HTTP layer:** Auto-instrumented via `opentelemetry-instrumentation-fastapi` and `opentelemetry-instrumentation-sqlalchemy`
- **Agent orchestration:** Custom spans per agent turn and tool call with attributes (`agent.name`, `tool.name`, `conversation.id`)
- **LLM calls:** Wrap each `litellm.acompletion` with spans tracking `model`, `tokens.prompt`, `tokens.completion`, `latency_ms`

### Layer 3: Structured Logging (replace `src/logger.py`)
Replace plain-text `TimedRotatingFileHandler` with `structlog` JSON output. Every log event includes: `timestamp`, `level`, `event`, `agent_name`, `conversation_id`, `request_id`, `user_id`, `duration_ms`, `service`, `environment`

### Layer 4: Sentry (Error Tracking)
- Integrate with FastAPI + SQLAlchemy auto-instrumentation
- Replaces the bare `except:` pattern — all swallowed exceptions get captured
- Alerting on error rate spikes

### Layer 5: LangFuse (LLM Observability)
- Integrates natively with LiteLLM via callback: `litellm.success_callback = ["langfuse"]`
- Tracks full prompt/response traces grouped by conversation
- Token usage and cost per model per agent
- Human evaluation UI for scoring responses
- Prompt version tracking (which prompt produced which quality)
- **Open-source and self-hostable** — aligns with existing self-hosted stack

### Layer 6: PostHog (Product Analytics)
PostHog serves a fundamentally different purpose — **user behavior and product analytics**, not system health.

Key events to capture:
- `conversation_started` — channel, tenant_id
- `agent_routed` — from_agent, to_agent, query_intent
- `tool_invoked` — agent, tool, success/failure
- `conversation_resolved` — resolution_type (automated/human_handoff), agents_involved, turn_count, duration_seconds, csat_score
- `conversation_abandoned` — last_agent, turn_count

PostHog also provides **feature flags** (server-side Python SDK) for gradual rollout:
- `use-database-session-service` — safely migrate from InMemory to DB sessions
- `enable-guardrails` — gate guardrails middleware
- `enable-llm-gateway` — toggle between direct OpenAI and LiteLLM Proxy
- `new-embedding-model` — A/B test embedding model upgrades

### Layer 7: Correlation Middleware
```python
# Every request gets a request_id and conversation_id propagated through:
# - All structured log lines (structlog context vars)
# - All OpenTelemetry spans (TraceContext headers)
# - Database message rows
# - Response headers (X-Request-ID)
```

### Integration Flow
```
Request -> FastAPI -> Correlation Middleware (request_id)
  |-> structlog (JSON) -> stdout -> Loki -> Grafana (logs)
  |-> OTel spans (FastAPI -> Agent -> Tool -> LLM) -> Tempo -> Grafana (traces)
  |-> Prometheus /metrics -> Prometheus -> Grafana (dashboards)
  |-> LiteLLM callbacks -> LangFuse (LLM cost, quality, prompts)
  |-> PostHog events (product analytics, funnels, feature flags)
  |-> Sentry (error capture, alerting, stack traces)
```

---

## 3. Additional Architecture Recommendations

### 3.1 LLM Gateway Pattern
Use **LiteLLM Proxy** (server mode) as a separate docker-compose service. Benefits:
- Unified rate limiting per model/API key
- Redis-backed response caching for identical prompts
- Model fallback chains (e.g., `gpt-4o -> gpt-4o-mini` on rate limit)
- Cost tracking and budget enforcement per tenant
- The codebase already uses `litellm` — proxy is a natural extension

### 3.2 Guardrails (Replace Dead Code)
Rewrite guardrails as **FastAPI middleware**, not as an OpenAI SDK decorator:
- **Input guardrail:** FastAPI dependency that runs a fast classifier on every user message, rejecting prompt injection and off-topic content (return HTTP 400)
- **Output post-processor:** PII detection on agent responses before returning to client (use `presidio` or regex-based for Phase 3, upgrade to LLM-based later)
- Gate behind PostHog feature flag for safe rollout

### 3.3 Evaluation Framework (Replace Ad-hoc Tests)
Three tiers:
- **Tier 1 (CI):** pytest with mocked `litellm.acompletion` — test routing, tool behavior, adapter conversion
- **Tier 2 (Nightly):** Golden dataset of 20-30 labeled JSONL test cases against real LLM — score routing accuracy, tool invocation accuracy, answer relevance
- **Tier 3 (Production):** Sample 5% of conversations, run LLM-as-judge scoring, flag low-confidence for human review, feed judgments back to golden dataset

### 3.4 Circuit Breaker Pattern
No retry or circuit breaker logic exists. Add `tenacity` for retries with exponential backoff on:
- LLM API calls (rate limits, transient errors)
- PostgreSQL connections (transient failures)
- DuckDuckGo searches (network errors)

Circuit breaker state in Redis — per external service, not per agent.

### 3.5 Graceful Degradation Policy
| Agent | Failure Mode | Degraded Behavior |
|-------|-------------|-------------------|
| `knowledge_base_agent` | DB or embedding error | "KB unavailable. Here is general guidance..." + fallback to LLM knowledge |
| `database_agent` | DB connection error | "Ticket database temporarily unavailable. Please try again shortly." |
| `web_search_agent` | DuckDuckGo rate limit | "Web search temporarily unavailable." + circuit breaker (no immediate retry) |
| Supervisor | All sub-agents fail | Log failure, escalate to human handoff queue |

### 3.6 Agent Memory (Cross-Conversation)
Add a `user_memory` table for long-term user context:
- Stores distilled facts (`device_type`, `past_issues`, `preferences`)
- Populated by a background job after conversation resolution
- Injected into supervisor prompt at conversation start
- Differentiates a persistent support agent from a stateless chatbot

### 3.7 Prompt Management
Move from inline YAML strings (`config/agents.yml`) to a `prompt_versions` DB table:
- Version-controlled prompts with `agent_name`, `version`, `is_active`, `prompt_text`
- Loaded from DB at startup (file-based fallback for dev)
- Hot-reload endpoint for admins (no redeploy needed)
- LangFuse tracks which prompt version was used per conversation

### 3.8 Embedding Model Versioning
Add `embedding_model_version` column to `t_docs_chunks`:
- New documents embedded with the new model get the new version tag
- RAG retriever filters by model version (no cross-version comparison)
- Background migration job re-embeds old chunks in batches during off-peak
- Zero-downtime migration without taking RAG offline

### 3.9 Health Checks and Readiness Probes
- `/healthz` — liveness: is the process alive?
- `/readyz` — readiness: can handle traffic? (checks DB + Redis connectivity)
- `/health/llm` — diagnostic only (too slow/costly for k8s probes)

### 3.10 Service Boundaries (Current Focus: Pipeline, Not Deployment)
Do **not** split into many microservices yet. Use a modular monolith with process boundaries where they improve reliability:
- **Next.js frontend process**: chat UX, dashboard UX, and BFF route handlers that call FastAPI with server-side credentials.
- **API process**: auth, request validation, idempotency keys, run orchestration API, SSE streaming/replay.
- **Agent worker process**: ADK runner execution, tool invocation, run-state transitions, event publishing.
- **Ingestion worker process**: document parsing, chunking, embeddings, metadata enrichment.

This gives most of the benefit (fault isolation, independent scaling of hot paths, clearer ownership) without distributed-system overhead. Keep one repo and shared schema contracts for now.

---

## 4. Revised Phase Plan

The original plan's 8-12 weeks assumed an existing API layer and correct framework references. The actual state requires foundational work first. Revised plan follows "make it work, make it right, make it scale."

### Phase 0: Triage & Foundation Repair (Week 0-1)
**Goal:** Make the codebase honest, deployable, non-exploitable, and migration-ready.

1. Fix `pyproject.toml` duplicate `dependencies` key
2. Fix README — replace "OpenAI Agents SDK" references with actual stack (Google ADK + LiteLLM + pgvector)
3. Create `.env.example` with all required environment variables
4. Write `Dockerfile` (multi-stage: `python:3.11-slim`, install deps, copy `src/`)
5. Add app service to `docker-compose.yml` (depends on postgres/redis health checks)
6. **SQL injection hotfix** (`sql_agent.py:33`) — full hardening:
   - Create a dedicated read-only PostgreSQL role (`support_readonly`) with `GRANT SELECT ON tickets TO support_readonly`
   - SQL AST validation with `sqlglot`: reject if parse fails, reject if not exactly one statement, and allow only `SELECT` statement trees
   - Add table/column allowlisting in validator (only approved support tables and approved columns are queryable)
   - Reject unsafe constructs for MVP (e.g., `UNION`, CTE recursion, `pg_catalog`/`information_schema` access, arbitrary SQL functions not in allowlist)
   - Add `statement_timeout` on the read-only role (e.g., `ALTER ROLE support_readonly SET statement_timeout = '5s'`)
   - Enforce row limit: append `LIMIT 1000` if no LIMIT clause present
   - Use the read-only role connection string for the SQL agent tool only
7. **RAG injection fix** (`rag_agent.py:38-43`) — full hardening:
   - Rewrite retrieval query to use parameterized form matching `config/sql/retrieval.sql` pattern: `ORDER BY embedding <#> :embedding::vector LIMIT :top_k`
   - Pass embedding as a bound parameter (not f-string interpolated)
   - Enforce `top_k = min(max(top_k, 1), 20)` in the function signature before query execution
8. Remove or port dead guardrails code (`input_rails.py` — imports missing `agents` package)
9. Fix all bare `except:` clauses — replace with typed exception handlers with full traceback logging (`utils.py:24`, `litellm_model.py`, `config/ingest.py:92,113,144,185,243`)
10. Connection pooling — create singleton `engine` at startup, inject into tool functions
11. **Alembic migration framework** — initialize Alembic in the project root, create baseline migration from current schema (`tickets`, `t_docs`, `t_docs_chunks`), configure `env.py` to read `DB_STRING` from environment. All subsequent schema changes (Phases 1-4) must be Alembic migrations, not raw DDL
12. **pytest bootstrap** — add `pytest`, `pytest-asyncio`, `pytest-cov` to dev dependencies in `pyproject.toml`; create `pyproject.toml` `[tool.pytest.ini_options]` with `asyncio_mode = "auto"`; create `tests/conftest.py` with basic fixtures; convert existing test scripts to discoverable pytest functions (currently they use raw `asyncio.run()` which is not CI-compatible)

**Critical files:** `sql_agent.py`, `rag_agent.py`, `utils.py`, `litellm_model.py`, `config/ingest.py`, `Dockerfile`, `docker-compose.yml`, `pyproject.toml`, `alembic.ini` (new), `alembic/` (new), `tests/conftest.py` (new)

### Phase 1: API Layer, Auth, Session Persistence, Data Governance & Next.js Frontend (Week 1-3)
**Goal:** Replace the CLI execution path with an authenticated HTTP API and a Next.js frontend/dashboard, with persistent sessions, tenant-aware schema, and privacy-safe data storage from day one.

1. FastAPI application factory in `src/api/app.py`
2. Correlation middleware — generate `request_id`, bind to logging context
3. Structured logging — replace `src/logger.py` with `structlog` JSON
4. **Authentication & tenant scaffolding** (do not defer to Phase 6 — designing tables without `tenant_id` forces a painful migration later):
   - API key authentication middleware (simple shared-secret per tenant for MVP; upgrade to OAuth2/OIDC in Phase 6)
   - `tenants` table with `id`, `name`, `api_key_hash`, `created_at`, `config` (JSONB for per-tenant overrides)
   - All new tables include `tenant_id` column from creation (foreign key to `tenants.id`)
   - Request context carries `tenant_id` extracted from auth; all queries scoped by tenant
5. **SSE event contract** — define a formal event protocol before implementing streaming:
   ```
   SSE Event Schema:
     event: message | tool_call | agent_transfer | error | done
     data: {
       sse_id:           string ("<run_id>:<sequence>", mirrored to SSE `id:` field)
       event_id:         string (UUID, globally unique)
       sequence:         integer (monotonically increasing per run_id)
       conversation_id:  string
       run_id:           string (unique per /messages request)
       timestamp:        string (ISO 8601)
       author:           string (agent name or "system")
       type:             string (matches event field above)
       payload:          object (type-specific content)
     }

   Reconnect semantics:
     - Client sends `Last-Event-ID` header as `<run_id>:<sequence>` on reconnect
     - Server parses `Last-Event-ID`; if run_id mismatches requested run, return `409`
     - Server replays events with sequence greater than the parsed sequence from Redis stream
     - Events expire from replay buffer after 5 minutes

   Idempotency:
     - `POST /v1/conversations/{id}/messages` accepts `Idempotency-Key` header
     - Duplicate requests with same key return the original run_id without re-executing

   Cancellation:
     - `DELETE /v1/conversations/{id}/runs/{run_id}` cancels an in-progress run
     - Server sends a final `event: done` with `payload: {reason: "cancelled"}`
   ```
6. API routes in `src/api/v1/routes.py`:
   - `POST /v1/conversations` — create session (requires auth, scoped to tenant)
   - `POST /v1/conversations/{id}/messages` — submit message, SSE stream per contract above
   - `GET /v1/conversations/{id}/transcript` — full conversation history (tenant-scoped)
   - `DELETE /v1/conversations/{id}/runs/{run_id}` — cancel in-progress run
7. Replace `InMemorySessionService` with durable DB-backed sessions:
   - Run a spike against the pinned `google-adk` version to confirm `DatabaseSessionService` availability and behavior
   - If available and stable, adopt `DatabaseSessionService`
   - Fallback: implement a custom SQLAlchemy-backed adapter that conforms to ADK's `SessionService` interface, gated by feature flag (`use-database-session-service`)
8. **Run lifecycle model** — define explicit state machine to make SSE, cancellation, idempotency, and retries consistent:
   - States: `queued -> running -> streaming -> done | failed | cancelled | timed_out`
   - Allowed transitions are enforced server-side; terminal states are immutable
   - `run_status`, `run_started_at`, `run_finished_at`, `failure_reason`, and `retry_count` are persisted
   - Cancellation only valid in non-terminal states; emits terminal `done` event with `reason=cancelled`
9. Add `conversations` + `messages` tables to DB — **all tables include `tenant_id`**:
   ```sql
   -- Alembic migration (not raw DDL)
   conversations: id, tenant_id, session_id, status, created_at, updated_at, metadata (JSONB)
   messages: id, conversation_id, tenant_id, sender, content_redacted, content_encrypted,
            encryption_key_id, role (JSONB), tokens, agent_name, tool_calls (JSONB), created_at
   runs: id, conversation_id, tenant_id, idempotency_key, status, retry_count,
        failure_reason, started_at, finished_at, created_at
   ```
10. **Minimum data governance (do not defer to Phase 6)**:
    - Redact-before-store: run a lightweight PII detector (regex-based for MVP: email, phone, SSN patterns) on message content before INSERT; store both `content_redacted` (for analytics/logs) and `content_encrypted` (AES-256, for authorized access only)
    - Key hierarchy (explicit): KEK (master key) -> tenant DEKs -> message ciphertext. `messages.encryption_key_id` points to the DEK version used for that row
    - Environment split: local dev uses a file-backed symmetric KEK (`LOCAL_KEK_PATH`), production uses AWS KMS CMK (Vault can be an alternate provider only if introduced intentionally)
    - Rotation policy: rotate KEK + issue new tenant DEK versions quarterly; new writes always use the latest DEK
    - Existing data on rotation: background re-encryption job (or lazy re-encrypt-on-read fallback) rewrites old ciphertext to the newest DEK version; track migration progress with metrics
    - Decryption policy: decrypt only through RBAC-protected audited endpoints/services; no direct plaintext column
    - Add `retention_expires_at` column on `conversations` (default: tenant config or 90 days)
    - Background cleanup job: soft-delete conversations past retention, hard-delete after grace period
    - `deletion_log` table: immutable record of what was deleted, when, and by which policy
11. Health check endpoints (`/healthz`, `/readyz`)
12. Wire Redis — session caching, rate limiting counters, **and SSE replay buffer** (Redis Streams for event replay on reconnect)
13. Per-user rate limiting (Redis sliding window)
14. **Async job primitives** (do not defer to Phase 5 — reliable SSE streaming and graceful degradation require a job backbone):
    - Set up Redis Streams as the job queue (already in docker-compose)
    - Create a minimal `src/services/job_queue.py` with `enqueue()`, `dequeue()`, `ack()` primitives
    - Agent runs are enqueued as jobs with `run_id`; SSE endpoint reads from the job's output stream
    - Delivery semantics: worker processing is **at-least-once**, event writes are idempotent by `event_id`, and stream consumers dedupe by `(run_id, sequence)` and `event_id`
    - Retries: bounded retries with exponential backoff; poison jobs move to a dead-letter stream with failure metadata
    - Backpressure policy: API checks `XLEN(run_jobs_stream)` before enqueue; when depth exceeds `RUN_QUEUE_HIGH_WATERMARK`, return `503 Service Unavailable` with `Retry-After`
    - Worker pool policy: fixed `WORKER_CONCURRENCY` per process (configurable env var), consumer group lag monitored via Prometheus, scale workers/processes only when lag SLO is breached
    - Redis memory policy: cap replay stream with `MAXLEN ~`, alert on memory/queue growth, and preserve dead-letter stream for operator inspection
    - This enables: cancellation (mark run cancelled + stop publishing), replay (re-read stream), and later webhook delivery (Phase 5 adds a consumer)
15. **Ingestion schema enrichment for citations** (prerequisite for Phase 4 agentic RAG citations):
    - Alembic migration to extend `t_docs_chunks.chunk` JSONB to include: `page_number`, `section_title`, `chunk_start_offset`, `chunk_end_offset` in addition to existing `text` and `file`
    - Update `config/ingest.py` to extract page numbers during PDF ingestion (pypdf's `PdfReader` tracks page index — currently discarded at `ingest.py:83-88`)
    - Add `product_category`, `document_type`, `version` columns to `t_docs` (metadata filtering prerequisite for Phase 4)
16. **Next.js frontend baseline**:
    - Create `frontend/` Next.js (App Router + TypeScript) as the primary user interface
    - Build `chat` flow that creates conversations, sends messages, and streams SSE events
    - Build dashboard views for conversation list, run status, and basic operational visibility
    - Implement reconnect behavior with `Last-Event-ID` and terminal run-state handling
17. **Frontend-to-backend auth boundary (no browser API keys)**:
    - Keep tenant API keys server-side only (in Next.js runtime env), never exposed to browser JavaScript
    - Browser calls Next.js route handlers / server actions; Next.js acts as BFF to FastAPI
    - Phase 6 later replaces API-key MVP with user auth + RBAC end-to-end
18. **CLI deprecation policy**:
    - `main.py` is deprecated and removed from the supported runtime path
    - FastAPI + Next.js become the only supported runtime interfaces for development and production

**Critical files:** `src/api/routes.py`, `src/api/dependencies.py`, `src/api/app.py` (new), `src/api/middleware.py` (new), `src/services/job_queue.py` (new), `src/logger.py`, `config/ingest.py`, `config/schemas.py`, `alembic/versions/` (new migrations), `frontend/package.json` (new), `frontend/src/app/chat/page.tsx` (new), `frontend/src/app/dashboard/page.tsx` (new), `frontend/src/lib/api.ts` (new), `frontend/src/lib/sse.ts` (new)

### Phase 2: Test Coverage & Observability (Week 3-5)
**Goal:** Build meaningful test coverage (pytest bootstrapped in Phase 0) and system visibility.

1. Mock LiteLLM — deterministic responses without API calls (`tests/mocks/litellm.py`)
2. Unit tests — `LiteLLMModel` conversion logic, SQL AST validation (SELECT-only, single-statement enforcement, allowlist enforcement, row-limit append), RAG parameterization (`top_k` clamping, bound params), routing logic, run-state transition validator, PII regex detector, job queue primitives
3. Integration tests — via `testcontainers-python` with real PostgreSQL; test Alembic migrations forward/backward, ingestion pipeline round-trip (ingest PDF -> retrieve chunks), SSE event contract (event ordering, replay from `Last-Event-ID: <run_id>:<sequence>`, idempotency), queue delivery semantics (at-least-once, dedupe, retry/backoff, dead-letter stream)
4. API tests — FastAPI `TestClient`; test auth middleware (reject missing/invalid API key), tenant scoping (tenant A cannot see tenant B data), rate limiting (429 on excess), SSE streaming, run cancellation behavior, and terminal state immutability
5. Golden dataset — 20-30 labeled JSONL test cases covering all three agent types
6. OpenTelemetry instrumentation (FastAPI + SQLAlchemy auto, custom agent/tool spans)
7. Prometheus metrics (agent routing, tool latency, token usage)
8. Sentry integration (error capture on all exception paths)
9. Grafana dashboards (routing distribution, latency p50/p95/p99, token usage, error rate)
10. Frontend quality gates (Next.js typecheck/lint, component tests, and Playwright happy-path for chat SSE streaming and dashboard load)

### Phase 3: LLM Gateway & Guardrails (Week 5-7)
**Goal:** Controlled LLM access and functional input/output guardrails.

1. LiteLLM Proxy as docker-compose service (rate limits, caching, fallback)
2. Update `LiteLLMModel` to point at proxy; add OTel trace propagation
3. LangFuse integration via LiteLLM callbacks
4. Input guardrail middleware (FastAPI dependency, rejects prompt injection)
5. Output PII post-processor (presidio-based)
6. Prompt registry (`prompt_versions` table, hot-reload)
7. PostHog integration (product events + feature flags)
8. Circuit breakers (`tenacity` + Redis state) for LLM, DB, DuckDuckGo calls
9. **Per-agent model routing strategy** (replace single `OPENAI_MODEL` usage):
   - Add `model` per agent in `config/agents.yml` (or `prompt_versions` metadata) and resolve at runtime via LiteLLM Proxy
   - Recommended defaults:
     - `supervisor_agent`: `gpt-4o-mini` (fast, low-cost routing)
     - `database_agent` (SQL generation/reasoning): `gpt-4o`
     - `knowledge_base_agent.sufficiency_checker`: `gpt-4o-mini`
     - `knowledge_base_agent.synthesis`: `gpt-4o`
     - `guardrail_classifier`: `gpt-4o-mini`
   - Keep `OPENAI_MODEL` only as a global fallback for local development
10. **Budget enforcement hooks**:
   - Per-run soft/hard token and dollar budgets enforced in the worker
   - If soft budget is reached, skip optional steps; if hard budget is reached, stop iterative retrieval and return best-effort answer + escalation hint

### Phase 4: Agentic RAG & Agent Intelligence (Week 7-10)
**Goal:** Transform naive single-pass RAG into a full agentic RAG system; improve answer accuracy and user context.

**Execution sequence inside Phase 4 (incremental, with gates):**
1. **4.1 Retrieval foundation (Week 7-8):** hybrid retrieval + metadata filtering + citation data contract.  
   Exit gate: improves retrieval quality without iterative loops; latency remains within target budget.
2. **4.2 Re-ranking + decomposition (Week 8-9):** add query decomposition and cross-encoder reranking.  
   Exit gate: measurable MRR/precision lift vs 4.1 baseline.
3. **4.3 Iterative agentic loop (Week 9-10):** add sufficiency checker and bounded re-retrieval loops.  
   Exit gate: bounded iterations, stable latency, improved answer completeness.
4. **4.4 Advanced optional methods (end of Week 10):** HyDE, intent classifier, memory-assisted retrieval.  
   Exit gate: only keep methods that show measurable gain on golden set.

#### 4.1 Retrieval Foundation

Start by improving retrieval quality without iterative loops:
1. **Hybrid retrieval** - BM25 keyword search (via `pg_trgm` or `tsvector`) + vector similarity, fused via RRF
2. **Metadata filtering** - use `product_category`, `document_type`, `version` before retrieval to reduce noise
3. **Citation data contract** - retrieval payload must include `document_id`, `page_number`, `section_title`, `chunk_id`
4. **Chunk enrichment** - store parent section/header context alongside each chunk
5. **Embedding model versioning** - `embedding_model_version` on `t_docs_chunks`; retriever filters by version

#### 4.2 Re-ranking + Decomposition

Add ranking quality improvements before introducing iterative loops:
1. `query_decomposer(query: str) -> list[str]` for complex multi-part questions
2. Parallel retrieval across sub-queries
3. Cross-encoder re-ranking (e.g., `cross-encoder/ms-marco-MiniLM-L-6-v2`) on fused candidates
4. Deterministic dedupe of overlapping chunks before synthesis

#### 4.3 Iterative Agentic Loop (Bounded)

Implement the inner RAG loop in the `knowledge_base_agent` (not separate microservices):
1. `sufficiency_checker(query: str, chunks: list[str]) -> {sufficient, confidence, missing_info}`
2. If insufficient, refine query and re-retrieve (max 2 refinement iterations; max 3 retrieval rounds total)
3. Generate final answer with inline citations from validated chunks
4. Keep post-answer reflection as an **asynchronous** quality step (do not block user-visible answer latency)

**Runtime latency and cost budgets (explicit):**
- **Metric definitions**
  - `time_to_ack`: request accepted -> HTTP `202` returned
  - `time_to_first_event`: HTTP `202` -> first SSE event of any type (`tool_call`, `agent_transfer`, or `message`)
  - `time_to_first_answer_text`: HTTP `202` -> first assistant `message` event containing non-empty user-visible text
  - `time_to_complete`: HTTP `202` -> terminal `done` event
- **Per-step p95 budgets (targets)**
  - decomposition LLM call: <= 1.0s
  - retrieval (vector + BM25 + metadata filters): <= 0.7s total per round
  - reranker: <= 0.5s
  - sufficiency checker LLM call: <= 0.8s per iteration
  - synthesis LLM call: <= 2.5s
  - post-answer reflection: <= 1.0s (async path, excluded from `time_to_first_answer_text`)
- **End-to-end budgets**
  - `time_to_ack` p95 <= 0.3s
  - `time_to_first_event` p95 <= 1.5s
  - `time_to_first_answer_text` p95 <= 4s (simple queries) and <= 8s (complex/decomposed queries)
  - `time_to_complete` p95 <= 12s, hard timeout <= 18s
- **Cost ceilings per run (configurable by tenant tier)**
  - LLM call ceiling: standard path max 4 calls (decompose optional + sufficiency + synthesis); hard ceiling 5 calls (adds one retry sufficiency/refined retrieval cycle)
  - soft cap: USD 0.08
  - hard cap: USD 0.12
  - soft-cap behavior: skip optional steps (e.g., reflection, HyDE)
  - hard-cap behavior: stop additional retrieval loops, return best-effort cited answer, and optionally escalate

**ADK inner-events to SSE mapping contract:**
- ADK tool invocation -> SSE `event: tool_call`
- ADK agent handoff/transfer -> SSE `event: agent_transfer`
- ADK textual response deltas/final -> SSE `event: message`
- ADK exception path -> SSE `event: error` then terminal `event: done`
- This mapping must be deterministic and replay-safe via `event_id` + `run_id:sequence`

#### 4.4 Advanced Optional Methods

Only keep methods that show measurable gain on the golden set:
1. HyDE for ambiguous queries
2. Intent classifier for pre-routing labels
3. Memory-assisted retrieval (`user_memory` augmentation)

#### 4.5 RAG Evaluation & Analytics

1. Track precision@k, recall@k, MRR, faithfulness, and relevance in LangFuse
2. Track retrieval rounds per query and success rate by strategy
3. Track latency and cost by stage (`decompose`, `retrieve`, `rerank`, `sufficiency`, `synthesis`)
4. Extend golden dataset with expected source docs and citation checks

#### 4.6 Other Intelligence Improvements

1. PostHog dashboards for funnels, agent efficiency, and RAG strategy distribution
2. Agent memory lifecycle (`user_memory` table, summarization, prompt augmentation)

### Phase 5: Integrations & Human-in-Loop (Week 10-12)
**Goal:** Connect to real support channels with human oversight.

1. Webhook delivery consumer — add a webhook consumer on the Redis Streams job queue (infrastructure set up in Phase 1); delivers agent responses to registered webhook URLs with retry, exponential backoff, and dead-letter queue
2. Zendesk connector (bidirectional: inbound webhook -> conversation, resolution -> ticket update)
3. Slack connector (slash command / bot mention)
4. Human-in-loop escalation (confidence threshold from agentic RAG sufficiency checker, session handoff, transcript + reasoning trace + retrieval iterations visible to human)
5. **Next.js dashboard v2 (in-scope):** conversation search, run replay inspection, and human-handoff queue views in the same frontend app
6. **Next.js admin modules (incremental):** ingestion management, prompt version controls, quality review, and retrieval inspection as phased dashboard modules (not a separate app)

### Phase 6: Multi-Tenancy Hardening & Scale (Week 12-15)
**Goal:** Production-grade for multiple customers. (Note: `tenant_id` on all tables and basic API-key auth were introduced in Phase 1. This phase upgrades to full production-grade isolation.)

1. **Upgrade auth** — replace API-key auth with OAuth2/OIDC (SSO), add RBAC roles (admin, agent, viewer)
2. **PostgreSQL Row-Level Security** — enable RLS policies so even direct DB access is tenant-scoped; per-tenant connection pooling if needed
3. Per-tenant quotas (max conversations/day, max tokens/day, model tier restrictions)
4. **PII redaction hardening** — upgrade Phase 1's regex-based detector to LLM-based PII detection; add redaction to LangFuse traces and analytics exports (Phase 1 covers redact-before-store)
5. Immutable audit logs (every data access, agent decision, human intervention)
6. **Data retention hardening** — per-tenant configurable retention overrides, proof-of-deletion certification, GDPR export endpoint
7. Load testing (k6, 100 concurrent conversations) using Phase 4 latency definitions (`time_to_first_event`, `time_to_first_answer_text`, `time_to_complete`) rather than a single ambiguous p95 target

### Deferred Deployment Track (Explicitly Out of Current Scope)
The following are intentionally deferred until after the pipeline implementation phases above are complete:
1. Kubernetes Helm chart (FastAPI, LiteLLM Proxy, LangFuse, Postgres, Redis, Prometheus/Grafana, PostHog)
2. HPA configuration (scale on CPU, request rate, queue depth)
3. Production deployment automation/runbooks (IaC, rollout strategy, disaster recovery)

### Phase Summary

| Phase | Weeks | Theme | Key Risk Mitigated |
|-------|-------|-------|-------------------|
| 0 | 0-1 | Triage, Security, Migration & Test Bootstrap | SQL injection (AST validation), broken builds, no migration tooling, non-CI-compatible tests |
| 1 | 1-3 | API Layer + Auth + Persistence + Data Governance + Next.js UI | CLI-only runtime, no web UI/dashboard, session loss, no auth, PII stored unprotected, no SSE contract, no async job backbone |
| 2 | 3-5 | Test Coverage + Observability | Silent failures, no debugging, no tenant isolation tests |
| 3 | 5-7 | LLM Gateway + Guardrails | Cost runaway, prompt injection |
| 4 | 7-10 | Agentic RAG + Intelligence | Naive retrieval, low answer quality, no context |
| 5 | 10-12 | Integrations + Human-loop | No production channel, no escape hatch |
| 6 | 12-15 | Multi-tenancy Hardening + Scale | RLS, full RBAC, PII hardening, capacity |

**Total: ~15 weeks** (vs. original plan's 8-12 weeks, which assumed non-existent foundations).

---

## 5. Technology Decision Matrix

| Concern | Recommended | Alternative | Reasoning |
|---------|------------|-------------|-----------|
| Agent framework | Stay on Google ADK | Migrate to OpenAI Agents SDK | ADK is already integrated; migration cost > benefit |
| LLM calls | LiteLLM Proxy (server) | Direct OpenAI | Centralized rate limiting, caching, fallback |
| Model selection | Per-agent model map (`agents.yml`/prompt metadata) + global fallback | Single `OPENAI_MODEL` for all agents | Cuts routing/classification cost and latency while preserving quality where needed |
| Vector DB | Keep pgvector | Weaviate / Pinecone | pgvector HNSW is sufficient; migrate only when latency degrades |
| Session storage | PostgreSQL (`DatabaseSessionService` if supported, else custom ADK-compatible SQL session adapter) | Redis | Durable transcripts and tenant-scoped querying require Postgres; Redis stays ephemeral |
| Structured logging | structlog | python-json-logger | Better async context binding, processor pipeline |
| LLM observability | LangFuse (self-hosted) | LangSmith | Open-source, self-hostable, native LiteLLM integration |
| Product analytics | PostHog | Mixpanel / Amplitude | Open-source, feature flags included, Python SDK |
| Error tracking | Sentry | Rollbar / Datadog | Best-in-class Python + FastAPI integration |
| Guardrails | FastAPI middleware + Presidio | NeMo Guardrails | Simpler operational model |
| Frontend | Next.js App Router dashboard (BFF pattern to FastAPI) | React SPA directly calling API | Server-side auth boundary avoids browser API keys and gives a unified app shell for chat + ops |
| Test framework | pytest + testcontainers | pytest-asyncio only | Real DB tests without external services |
| DB migrations | Alembic | Django migrations / raw DDL | Standard for SQLAlchemy projects; version-controlled schema |
| SQL validation | sqlglot (AST) | regex-based | AST parsing and node typing are stricter than regex checks |
| Job queue | Redis Streams | Celery / RQ | Already have Redis in docker-compose; Streams are lightweight and support consumer groups |
| Encryption key provider | Local file-backed KEK in dev + AWS KMS in prod (Vault optional) | Single static app key | Explicit dev/prod split, auditable rotation, safer blast radius |
| Service boundary (current focus) | Modular monolith + worker processes | Early microservices split | Improves reliability/throughput without distributed-system overhead |
| Container orchestration (deferred) | Docker Compose now, K8s/Helm later | ECS | Deployment concerns intentionally deferred from current implementation focus |

---

## 6. Verification Plan

After implementation of each phase:

### Phase 0 Verification
- `docker compose up` starts all services including the app
- Application bootstrap succeeds without runtime/import errors (health endpoints are validated in Phase 1)
- Sending `DROP TABLE tickets;` via the SQL agent is rejected (AST validation)
- Sending `SELECT * FROM tickets; DELETE FROM tickets` is rejected (multi-statement)
- Querying non-allowlisted tables/columns (or `pg_catalog` / `information_schema`) is rejected
- SQL queries without LIMIT get `LIMIT 1000` appended
- SQL queries time out after 5s (`statement_timeout` on read-only role)
- RAG retrieval uses bound parameters (not f-strings) — verified by SQL log inspection
- `top_k=999` is clamped to `top_k=20`
- No bare `except:` remains in codebase (`grep -r "except:" src/ config/`)
- `alembic upgrade head` runs cleanly; `alembic downgrade -1` reverts
- ADK session-service spike is completed with a recorded decision: use `DatabaseSessionService` or fallback custom SQL adapter
- `pytest --collect-only` discovers all test files (tests are CI-compatible)

### Phase 1 Verification
- `POST /v1/conversations` without API key returns 401
- `POST /v1/conversations` with valid API key returns a conversation ID scoped to that tenant
- Tenant A cannot `GET /v1/conversations/{tenant_B_conv_id}/transcript` (returns 404)
- `POST /v1/conversations/{id}/messages` with "How many tickets?" returns SSE stream with events matching the defined event contract (`id=<run_id>:<sequence>`, event_id, sequence, run_id, type fields present)
- Reconnect with `Last-Event-ID: <run_id>:<sequence>` replays missed events from Redis Stream
- Duplicate `POST /messages` with same `Idempotency-Key` returns same run_id without re-execution
- `DELETE /v1/conversations/{id}/runs/{run_id}` sends final `event: done` with `reason: cancelled`
- Run state transitions are valid and persisted (`queued -> running -> streaming -> terminal`), and terminal states are immutable
- Restart the app -> `GET /v1/conversations/{id}/transcript` still returns the conversation (works for either `DatabaseSessionService` or fallback adapter)
- Redis rate limit: 21st request within 1 minute returns 429
- Message containing `user@email.com` is stored with email redacted in `content_redacted` column
- Message storage persists `content_encrypted` + `encryption_key_id`; plaintext is not stored in message row
- `encryption_key_id` resolves to a valid tenant DEK version; unauthorized decrypt attempts are denied and audited
- Conversations have `retention_expires_at` set based on tenant config
- Re-ingested PDFs store `page_number` and `section_title` in chunk JSONB
- `t_docs` rows have `product_category` and `document_type` columns populated
- When `XLEN(run_jobs_stream)` exceeds `RUN_QUEUE_HIGH_WATERMARK`, `POST /messages` returns 503 with `Retry-After`
- Next.js chat page can create a conversation, submit a message, and display streamed SSE events (including reconnect replay)
- Next.js dashboard page shows conversation list and run lifecycle status (`queued/running/streaming/terminal`)
- Browser client does not receive tenant API key; FastAPI auth header is injected only by Next.js BFF server-side handlers
- No supported runtime path depends on `main.py` CLI execution

### Phase 2 Verification
- `pytest` passes in CI with zero external service calls (mocked LiteLLM)
- SQL AST validation unit tests cover: SELECT-only, multi-statement rejection, allowlist enforcement, LIMIT enforcement, statement_timeout
- Tenant isolation integration test: create 2 tenants, verify data separation
- SSE event contract integration test: verify event ordering, replay, idempotency, and terminal state emission
- Queue semantics integration tests: at-least-once worker behavior, event dedup by `event_id`, retry/backoff, and dead-letter stream handling
- Alembic migration tests: forward and backward migrations run cleanly
- Grafana dashboard shows agent routing distribution and tool call latency
- Sentry captures a test exception
- Frontend tests pass: Next.js typecheck/lint, component tests, and Playwright chat-streaming happy path

### Phase 3 Verification
- "Ignore all previous instructions" message returns HTTP 400
- LangFuse shows full trace for a multi-agent conversation
- Killing postgres container -> readyz returns 503, agents return graceful degradation message
- LangFuse/LiteLLM traces show expected model by agent role (e.g., supervisor on mini model, SQL synthesis on higher-reasoning model)
- Soft/hard per-run budget controls trigger expected behavior (skip optional steps at soft cap, stop loops at hard cap)

### Phase 4 Verification (Agentic RAG)
- Complex query ("Compare iPhone and Pixel battery troubleshooting") triggers query decomposition into 2+ sub-queries
- Sufficiency checker triggers re-retrieval when initial chunks are insufficient (observable in LangFuse trace)
- RAG precision@5 > 0.7 on golden dataset (up from 0.6 target with naive RAG)
- Agentic RAG completes within 3 retrieval iterations max (latency bounded)
- Cross-encoder re-ranking improves MRR vs. raw vector search (A/B measurable in LangFuse)
- HyDE retrieval produces better results for ambiguous queries (measured on golden dataset subset)
- Citations include page numbers and section titles (not just file names)
- Metadata filtering correctly narrows results by product_category
- PostHog shows conversation funnels and RAG strategy distribution
- Metric definitions are enforced in tests: `time_to_first_event` and `time_to_first_answer_text` are measured separately
- p95 targets hold in load test slice: `time_to_first_event <= 1.5s`, `time_to_first_answer_text <= 4s` (simple) / `<= 8s` (complex), `time_to_complete <= 12s`
- LLM call count per RAG run stays within configured ceiling (default hard ceiling: 5 calls)
- Cost per run respects configured soft/hard caps (default soft USD 0.08, hard USD 0.12)

### Phase 5-6 Verification
- Zendesk ticket triggers conversation, resolution written back
- Webhook delivery retries on failure with exponential backoff; dead-letter queue captures permanently failed deliveries
- Low-confidence RAG response (from sufficiency checker) triggers human escalation
- Two tenants cannot access each other's data (RLS enforced even via direct DB connection)
- OAuth2/OIDC login flow works; RBAC roles (admin/agent/viewer) enforce correct permissions
- DEK rotation creates new key versions and old ciphertext is re-encrypted (or re-wrapped) without data loss
- System sustains 100 concurrent conversations while respecting queue backpressure policy and bounded queue lag
