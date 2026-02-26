from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from google.adk import Runner
from google.genai import types as genai_types

from src.agent_team.rag_agent import init_rag_agent
from src.agent_team.sql_agent import init_sql_agent
from src.agent_team.support_agent import init_support_agent
from src.agent_team.web_agent import init_web_agent
from src.core.crypto import encrypt_text
from src.core.redaction import redact_pii
from src.logger import get_logger
from src.observability import observe_run_execution_duration, observe_tool_call_duration
from src.services.adk_event_mapper import map_adk_inner_event
from src.services.adk_session_service import build_text_event, get_adk_session_service, get_or_create_session
from src.services.agentic_rag import RagPipelineResult, run_agentic_rag
from src.services.budget import evaluate_budget
from src.services.guardrails import postprocess_output_text
from src.services.job_queue import publish_run_event, send_to_dead_letter
from src.services.run_state import (
    STATUS_CANCELLED,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_QUEUED,
    STATUS_RUNNING,
    STATUS_STREAMING,
    is_terminal,
)
from src.services.storage import create_escalation, get_run, increment_tenant_usage, insert_message, record_rag_evaluation, update_run_status
from src.services.webhooks import enqueue_webhook_job


log = get_logger(__name__)
ADK_APP_NAME = os.getenv("ADK_APP_NAME", "agentic_customer_support")
AGENTS_CONFIG_PATH = Path("config/agents.yml")
SCHEMA_CONFIG_PATH = Path("config/schema.yml")


@dataclass(frozen=True)
class AgentExecutionResult:
    agent_name: str
    tool_calls: list[dict[str, Any]]
    inner_events: list[dict[str, Any]]
    assistant_text: str
    rag_result: RagPipelineResult | None = None


def _load_agents_config() -> dict[str, Any]:
    if not AGENTS_CONFIG_PATH.exists():
        raise ValueError(f"Missing agent config at {AGENTS_CONFIG_PATH}")
    loaded = yaml.safe_load(AGENTS_CONFIG_PATH.read_text(encoding="utf-8")) or {}
    if not isinstance(loaded, dict):
        raise ValueError("Invalid config/agents.yml format")
    return loaded


def _load_schema_text() -> str:
    if not SCHEMA_CONFIG_PATH.exists():
        return "{}"
    return SCHEMA_CONFIG_PATH.read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def _build_adk_runner() -> Runner:
    config = _load_agents_config()
    agents = config.get("agents", {})
    if not isinstance(agents, dict):
        raise ValueError("config/agents.yml is missing `agents` mapping")

    rag_cfg = agents.get("rag_agent", {})
    sql_cfg = agents.get("sql_agent", {})
    web_cfg = agents.get("web_agent", {})
    support_cfg = agents.get("support_agent", {})
    if not all(isinstance(cfg, dict) for cfg in (rag_cfg, sql_cfg, web_cfg, support_cfg)):
        raise ValueError("Agent config entries must be mappings")

    schema_text = _load_schema_text()
    sql_prompt = str(sql_cfg.get("prompt", "")).format(schema=schema_text)

    rag_agent = init_rag_agent(
        name=str(rag_cfg.get("name", "knowledge_base_agent")),
        prompt=str(rag_cfg.get("prompt", "")),
    )
    sql_agent = init_sql_agent(
        name=str(sql_cfg.get("name", "database_agent")),
        prompt=sql_prompt,
    )
    web_agent = init_web_agent(
        name=str(web_cfg.get("name", "web_search_agent")),
        prompt=str(web_cfg.get("prompt", "")),
    )
    support_agent = init_support_agent(
        name=str(support_cfg.get("name", "customer_support_agent")),
        prompt=str(support_cfg.get("prompt", "")),
        sub_agents=[rag_agent, sql_agent, web_agent],
    )

    return Runner(
        app_name=ADK_APP_NAME,
        agent=support_agent,
        session_service=get_adk_session_service(),
    )


def _extract_adk_event_payloads(event: Any) -> tuple[list[dict[str, Any]], str, str]:
    payloads: list[dict[str, Any]] = []
    author = str(getattr(event, "author", "customer_support_agent"))
    text_fragments: list[str] = []

    actions = getattr(event, "actions", None)
    transfer_to_agent = getattr(actions, "transfer_to_agent", None) if actions is not None else None
    if transfer_to_agent:
        payloads.append(
            {
                "kind": "transfer",
                "author": author,
                "to_agent": str(transfer_to_agent),
            }
        )

    content = getattr(event, "content", None)
    parts = getattr(content, "parts", None) if content is not None else None
    if parts:
        for part in parts:
            text_value = getattr(part, "text", None)
            if text_value:
                text_fragments.append(str(text_value))
            function_call = getattr(part, "function_call", None)
            if function_call:
                payloads.append(
                    {
                        "kind": "tool",
                        "author": author,
                        "tool_name": str(getattr(function_call, "name", "unknown")),
                        "args": dict(getattr(function_call, "args", {}) or {}),
                    }
                )
    return payloads, "".join(text_fragments), author


def _run_adk_turn(*, tenant_id: str, conversation_id: str, user_text: str) -> AgentExecutionResult:
    runner = _build_adk_runner()
    message = genai_types.Content(role="user", parts=[genai_types.Part(text=user_text)])

    inner_events: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []
    response_fragments: list[str] = []
    assistant_author = "customer_support_agent"

    for event in runner.run(user_id=tenant_id, session_id=conversation_id, new_message=message):
        mapped_payloads, text_value, author = _extract_adk_event_payloads(event)
        if mapped_payloads:
            inner_events.extend(mapped_payloads)
            for payload in mapped_payloads:
                if payload.get("kind") == "tool":
                    tool_calls.append(
                        {
                            "name": str(payload.get("tool_name", "unknown")),
                            "args": payload.get("args", {}),
                        }
                    )
        if text_value:
            response_fragments.append(text_value)
            assistant_author = author

    assistant_text = "".join(response_fragments).strip()
    if not assistant_text:
        assistant_text = "I could not produce a response for this request."

    return AgentExecutionResult(
        agent_name=assistant_author,
        tool_calls=tool_calls,
        inner_events=inner_events,
        assistant_text=assistant_text,
    )


def _fallback_rag_turn(*, query: str) -> AgentExecutionResult:
    try:
        rag_result = run_agentic_rag(query=query, top_k=8, max_rounds=3)
        return AgentExecutionResult(
            agent_name="knowledge_base_agent",
            tool_calls=[{"name": "retriever_tool", "args": {"query": query}}],
            inner_events=[
                {"kind": "transfer", "author": "customer_support_agent", "to_agent": "knowledge_base_agent"},
                {"kind": "tool", "author": "knowledge_base_agent", "tool_name": "retriever_tool", "args": {"query": query}},
            ],
            assistant_text=rag_result.answer_text,
            rag_result=rag_result,
        )
    except Exception:
        return AgentExecutionResult(
            agent_name="customer_support_agent",
            tool_calls=[],
            inner_events=[],
            assistant_text="I could not process the request due to a temporary backend issue.",
            rag_result=None,
        )


async def execute_run(
    *,
    run_id: str,
    conversation_id: str,
    tenant_id: str,
    user_text: str,
) -> None:
    adk_session = None
    run_started = time.perf_counter()
    logical_sequence = 0

    def _publish_inner(*, kind: str, author: str, payload: dict[str, object]) -> None:
        nonlocal logical_sequence
        logical_sequence += 1
        mapped = map_adk_inner_event(
            run_id=run_id,
            sequence=logical_sequence,
            adk_event={
                "kind": kind,
                "author": author,
                **payload,
            },
        )
        publish_run_event(
            run_id=run_id,
            conversation_id=conversation_id,
            event_type=mapped.event_type,
            author=mapped.author,
            payload=mapped.payload,
            event_id=mapped.deterministic_event_id,
        )

    def _safe_enqueue_webhook() -> None:
        try:
            enqueue_webhook_job(tenant_id=tenant_id, run_id=run_id)
        except Exception as enqueue_exc:
            log.warning(
                "webhook_enqueue_failed",
                run_id=run_id,
                conversation_id=conversation_id,
                error=str(enqueue_exc),
            )

    try:
        run = get_run(run_id=run_id, conversation_id=conversation_id, tenant_id=tenant_id)
        if not run or run.status == STATUS_CANCELLED or is_terminal(run.status):
            return

        try:
            adk_session = await get_or_create_session(
                app_name=ADK_APP_NAME,
                user_id=tenant_id,
                session_id=conversation_id,
                initial_state={"run_id": run_id},
            )
            await get_adk_session_service().append_event(
                adk_session,
                build_text_event(author="user", text=user_text),
            )
        except Exception as session_exc:
            log.warning(
                "session_append_user_failed",
                run_id=run_id,
                conversation_id=conversation_id,
                error=str(session_exc),
            )

        if run.status == STATUS_QUEUED:
            update_run_status(run_id=run_id, next_status=STATUS_RUNNING)
        elif run.status not in {STATUS_RUNNING, STATUS_STREAMING}:
            return
        tool_started = time.perf_counter()

        try:
            execution = await asyncio.to_thread(
                _run_adk_turn,
                tenant_id=tenant_id,
                conversation_id=conversation_id,
                user_text=user_text,
            )
        except Exception as adk_exc:
            log.warning(
                "adk_turn_failed_fallback_rag",
                run_id=run_id,
                conversation_id=conversation_id,
                error=str(adk_exc),
            )
            execution = await asyncio.to_thread(_fallback_rag_turn, query=user_text)

        run = get_run(run_id=run_id, conversation_id=conversation_id, tenant_id=tenant_id)
        if not run or run.status == STATUS_CANCELLED:
            publish_run_event(
                run_id=run_id,
                conversation_id=conversation_id,
                event_type="done",
                author="system",
                payload={"reason": "cancelled"},
            )
            observe_run_execution_duration(status=STATUS_CANCELLED, duration_seconds=time.perf_counter() - run_started)
            return

        try:
            update_run_status(run_id=run_id, next_status=STATUS_STREAMING)
        except ValueError:
            pass
        if execution.inner_events:
            for inner_event in execution.inner_events:
                kind = str(inner_event.get("kind", "message"))
                author = str(inner_event.get("author", execution.agent_name))
                if kind == "transfer":
                    _publish_inner(
                        kind="transfer",
                        author=author,
                        payload={"to_agent": str(inner_event.get("to_agent", "unknown"))},
                    )
                elif kind == "tool":
                    _publish_inner(
                        kind="tool",
                        author=author,
                        payload={
                            "tool_name": str(inner_event.get("tool_name", "unknown")),
                            "args": inner_event.get("args", {}),
                        },
                    )

        rag_result = execution.rag_result
        if rag_result is not None:
            if not rag_result.sufficient or rag_result.confidence < 0.6:
                try:
                    escalation_id = create_escalation(
                        tenant_id=tenant_id,
                        conversation_id=conversation_id,
                        run_id=run_id,
                        reason="rag_low_confidence",
                        confidence=rag_result.confidence,
                        details={
                            "retrieval_rounds": rag_result.retrieval_rounds,
                            "decomposition": rag_result.decomposition,
                        },
                    )
                    _publish_inner(
                        kind="message",
                        author="system",
                        payload={"text": f"Escalation created for human review: {escalation_id}"},
                    )
                except Exception as escalation_exc:
                    log.warning(
                        "escalation_create_failed",
                        run_id=run_id,
                        conversation_id=conversation_id,
                        error=str(escalation_exc),
                    )
            try:
                record_rag_evaluation(
                    tenant_id=tenant_id,
                    conversation_id=conversation_id,
                    run_id=run_id,
                    precision_at_k=float(rag_result.metadata.get("precision_at_k", 0.0)),
                    recall_at_k=float(rag_result.metadata.get("recall_at_k", 0.0)),
                    mrr=float(rag_result.metadata.get("mrr", 0.0)),
                    faithfulness=float(rag_result.metadata.get("faithfulness", 0.0)),
                    relevance=float(rag_result.metadata.get("relevance", 0.0)),
                    metadata={
                        "retrieval_rounds": rag_result.retrieval_rounds,
                        "decomposition": rag_result.decomposition,
                        "confidence": rag_result.confidence,
                    },
                )
            except Exception as rag_eval_exc:
                log.warning(
                    "rag_eval_record_failed",
                    run_id=run_id,
                    conversation_id=conversation_id,
                    error=str(rag_eval_exc),
                )

        assistant_text_raw = execution.assistant_text
        budget = evaluate_budget(input_text=user_text, output_text=assistant_text_raw)
        if budget.hard_exceeded:
            capped_text = "Budget hard cap reached. Returning a best-effort response. Please escalate if needed."
            redacted_capped = redact_pii(postprocess_output_text(capped_text))
            encrypted_capped, key_id_capped = encrypt_text(capped_text)
            primary_tool = execution.tool_calls[0]["name"] if execution.tool_calls else "budget_cap"
            insert_message(
                conversation_id=conversation_id,
                tenant_id=tenant_id,
                sender="assistant",
                content_redacted=redacted_capped,
                content_encrypted=encrypted_capped,
                encryption_key_id=key_id_capped,
                role={"role": "assistant"},
                tokens=0,
                agent_name=execution.agent_name,
                tool_calls=[{"name": str(primary_tool)}],
            )
            publish_run_event(
                run_id=run_id,
                conversation_id=conversation_id,
                event_type="message",
                author="system",
                payload={"text": redacted_capped},
            )
            update_run_status(run_id=run_id, next_status=STATUS_DONE)
            publish_run_event(
                run_id=run_id,
                conversation_id=conversation_id,
                event_type="done",
                author="system",
                payload={"reason": "budget_hard_cap"},
            )
            _safe_enqueue_webhook()
            observe_run_execution_duration(status=STATUS_DONE, duration_seconds=time.perf_counter() - run_started)
            return

        if budget.soft_exceeded:
            publish_run_event(
                run_id=run_id,
                conversation_id=conversation_id,
                event_type="message",
                author="system",
                payload={"text": "Budget soft cap reached. Optional generation steps were skipped."},
            )

        assistant_text = postprocess_output_text(assistant_text_raw)
        redacted = redact_pii(assistant_text)
        encrypted, key_id = encrypt_text(assistant_text)

        insert_message(
            conversation_id=conversation_id,
            tenant_id=tenant_id,
            sender="assistant",
            content_redacted=redacted,
            content_encrypted=encrypted,
            encryption_key_id=key_id,
            role={"role": "assistant"},
            tokens=0,
            agent_name=execution.agent_name,
            tool_calls=execution.tool_calls or [{"name": "respond"}],
        )

        _publish_inner(kind="message", author=execution.agent_name, payload={"text": redacted})
        if execution.tool_calls:
            observe_tool_call_duration(
                agent_name=execution.agent_name,
                tool_name=str(execution.tool_calls[0].get("name", "unknown")),
                duration_seconds=time.perf_counter() - tool_started,
            )
        try:
            increment_tenant_usage(
                tenant_id=tenant_id,
                conversations_delta=0,
                tokens_delta=len(user_text) + len(assistant_text),
            )
        except Exception as usage_exc:
            log.warning(
                "tenant_usage_increment_failed",
                run_id=run_id,
                conversation_id=conversation_id,
                error=str(usage_exc),
            )

        if adk_session is not None:
            try:
                await get_adk_session_service().append_event(
                    adk_session,
                    build_text_event(author=execution.agent_name, text=redacted),
                )
            except Exception as session_exc:
                log.warning(
                    "session_append_assistant_failed",
                    run_id=run_id,
                    conversation_id=conversation_id,
                    error=str(session_exc),
                )

        update_run_status(run_id=run_id, next_status=STATUS_DONE)
        publish_run_event(
            run_id=run_id,
            conversation_id=conversation_id,
            event_type="done",
            author="system",
            payload={"reason": "completed"},
        )
        _safe_enqueue_webhook()
        observe_run_execution_duration(status=STATUS_DONE, duration_seconds=time.perf_counter() - run_started)
    except Exception as exc:
        run = get_run(run_id=run_id)
        if run and not is_terminal(run.status):
            update_run_status(run_id=run_id, next_status=STATUS_FAILED, failure_reason=str(exc))
        send_to_dead_letter(run_id=run_id, reason="run_execution_failure", metadata={"error": str(exc)})
        publish_run_event(
            run_id=run_id,
            conversation_id=conversation_id,
            event_type="error",
            author="system",
            payload={"message": str(exc)},
        )
        publish_run_event(
            run_id=run_id,
            conversation_id=conversation_id,
            event_type="done",
            author="system",
            payload={"reason": "failed"},
        )
        _safe_enqueue_webhook()
        observe_run_execution_duration(status=STATUS_FAILED, duration_seconds=time.perf_counter() - run_started)
