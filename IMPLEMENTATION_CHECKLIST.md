# Implementation Checklist (Derived from PLAN.md)

This checklist tracks concrete coding tasks phase-by-phase from `PLAN.md`.

## Phase 0 - Triage & Foundation Repair

- [x] Fix packaging/bootstrap:
  - [x] Validate `pyproject.toml` project metadata + dependencies
  - [x] Add dev dependencies and pytest config
  - [x] Create `.env.example`
  - [x] Implement non-empty `Dockerfile`
  - [x] Add app service to `docker-compose.yml` with health-aware startup
  - [x] Correct README stack description
- [x] SQL tool hardening:
  - [x] Add SQL AST validation (`sqlglot`) with SELECT-only and single-statement enforcement
  - [x] Add table/column allowlist checks
  - [x] Block unsafe system schemas/functions and risky constructs
  - [x] Enforce row limit when absent
  - [x] Add read-only DB connection path and statement timeout
- [x] RAG tool hardening:
  - [x] Replace f-string SQL with bound parameters
  - [x] Clamp `top_k` bounds
  - [x] Remove unsafe query interpolation of embedding vector
- [x] Exception handling and reliability:
  - [x] Remove all bare `except:` blocks in runtime code
  - [x] Improve exception logging with tracebacks
  - [x] Add pooled singleton SQLAlchemy engine factory (avoid per-call engine creation)
- [x] Guardrails dead-code cleanup:
  - [x] Remove or isolate `src/agent_team/guardrails/input_rails.py` OpenAI Agents SDK dependency path
- [x] DB migration bootstrap:
  - [x] Initialize Alembic scaffolding
  - [x] Add baseline migration placeholders for current schema
- [x] Test bootstrap:
  - [x] Convert script-style tests to discoverable pytest tests
  - [x] Add core unit tests for SQL/RAG hardening behavior

## Phase 1 - API, Auth, Persistence, Governance, Next.js Baseline

- [x] FastAPI app factory and v1 route scaffolding
- [x] Auth + tenant context dependency
- [x] SSE event contract implementation
- [x] Run lifecycle state machine persistence
- [x] Conversations/messages/runs schema and repository layer
- [x] ADK session-service spike + integration:
  - [x] Confirm `DatabaseSessionService` availability on pinned ADK runtime
  - [x] Implement SQLAlchemy-backed `BaseSessionService` fallback adapter
  - [x] Persist session events from run execution path
- [x] PII redact-before-store path
- [x] Encrypted content storage (`content_encrypted`, `encryption_key_id`)
- [x] Redis integration for rate limiting + replay buffer + job primitives
- [x] Queue backpressure guard (`XLEN` high-watermark -> 503 + Retry-After)
- [x] Health/readiness endpoints
- [x] Next.js baseline app:
  - [x] Chat page with SSE streaming/replay support
  - [x] Dashboard page for conversation/run status
  - [x] BFF route handlers (no browser API keys)

## Phase 2 - Test Coverage & Observability

- [x] Mock LiteLLM for deterministic tests
- [x] Unit tests for validators, state transitions, idempotency behavior
- [x] Integration tests with Postgres/Redis semantics
- [x] API tests for auth, tenant scoping, SSE contract, cancellation
- [x] OTel instrumentation and trace correlation IDs
- [x] Prometheus metrics wiring
- [x] Sentry integration
- [x] Frontend quality gates (typecheck/lint/component/E2E happy path)

## Phase 3 - LLM Gateway & Guardrails

- [x] Add LiteLLM Proxy service integration
- [x] Route model calls through proxy + trace propagation
- [x] Add per-agent model routing config
- [x] Add soft/hard budget enforcement hooks
- [x] Input guardrail middleware
- [x] Output PII post-processor
- [x] Prompt registry (`prompt_versions`) bootstrap
- [x] Circuit breakers/retry policy

## Phase 4 - Agentic RAG & Intelligence

- [x] Retrieval foundation (hybrid retrieval + metadata filter + citations contract)
- [x] Query decomposition + reranking
- [x] Bounded sufficiency loop (max iterations)
- [x] ADK inner-event to SSE mapping determinism
- [x] Stage-wise latency/cost instrumentation and limits
- [x] Evaluation metrics (precision@k, MRR, faithfulness, relevance)

## Phase 5 - Integrations & Human-in-Loop

- [x] Webhook delivery consumer with retry/dead-letter handling
- [x] Zendesk connector
- [x] Slack connector
- [x] Human escalation queue + transcript/reasoning visibility
- [x] Next.js dashboard v2 admin modules (incremental)

## Phase 6 - Multi-tenant Hardening & Scale

- [x] OAuth2/OIDC and RBAC roles
- [x] PostgreSQL RLS enforcement
- [x] Per-tenant quotas and model-tier controls
- [x] Immutable audit logs
- [x] Retention hardening + deletion proof/export
- [x] Load tests tied to defined latency metrics