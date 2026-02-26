# Agentic Customer Support

A multi-agent customer support system for technical support workflows.

## Current Stack

- Agent framework: **Google ADK** (`google.adk`)
- LLM adapter: **LiteLLM** via `src/models/litellm_model.py`
- Backend runtime: **FastAPI** (`src/api/app.py`)
- Data layer: **PostgreSQL + pgvector** and **Redis**
- Planned frontend: **Next.js dashboard + chat (BFF pattern)**

## Agent Team

- Knowledge Base Agent (RAG)
- Database Agent (SQL)
- Web Search Agent
- Support Supervisor Agent (routing)


## System Architecture

![Logging Example](https://raw.githubusercontent.com/AarnoStormborn/agentic-customer-support/d811efa1e7b6d6a3726566fdd422ac94b21aa28c/assets/sys-arch-acs.png)


## Development Focus

- Strong SQL and retrieval safety controls
- Streaming event protocol (SSE) and run lifecycle
- Observability and evaluation
- Next.js-based chat + operations dashboard

## Local Run (Phase 1)

1. Copy `.env.example` to `.env` and set secrets/API keys.
2. Start services:
   - `docker compose up --build`
3. API health checks:
   - `GET /healthz`
   - `GET /readyz`
4. Frontend (from `frontend/`):
   - `npm install`
   - `npm run dev`
