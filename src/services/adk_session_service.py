from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from uuid import uuid4

from google.adk.events import Event
from google.adk.sessions import BaseSessionService, InMemorySessionService, Session, State, _session_util
from google.adk.sessions.base_session_service import GetSessionConfig, ListSessionsResponse
from google.genai import types as genai_types
from sqlalchemy import text

from src.core.db import get_engine
from src.logger import get_logger


log = get_logger(__name__)


@dataclass(frozen=True)
class SessionServiceSpikeResult:
    database_session_service_available: bool
    selected_backend: str
    rationale: str


def _resolve_database_session_service_class() -> type[Any] | None:
    try:
        from google.adk.sessions import DatabaseSessionService  # type: ignore[attr-defined]

        return DatabaseSessionService
    except Exception:
        return None


def get_session_service_spike_result() -> SessionServiceSpikeResult:
    db_class = _resolve_database_session_service_class()
    if db_class is not None:
        return SessionServiceSpikeResult(
            database_session_service_available=True,
            selected_backend="adk_database_session_service",
            rationale="google.adk provides DatabaseSessionService in this runtime",
        )

    configured = os.getenv("ADK_SESSION_SERVICE", "auto").strip().lower()
    if configured == "in_memory":
        return SessionServiceSpikeResult(
            database_session_service_available=False,
            selected_backend="in_memory",
            rationale="ADK DatabaseSessionService unavailable; explicit in-memory override selected",
        )
    return SessionServiceSpikeResult(
        database_session_service_available=False,
        selected_backend="sqlalchemy_fallback",
        rationale="ADK DatabaseSessionService unavailable; using durable SQLAlchemy fallback adapter",
    )


class SqlAlchemySessionService(BaseSessionService):
    """
    Durable ADK SessionService fallback.

    This adapter mirrors the core BaseSessionService contract using PostgreSQL
    tables managed by `initialize_phase1_schema`.
    """

    async def create_session(
        self,
        *,
        app_name: str,
        user_id: str,
        state: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> Session:
        normalized_session_id = session_id.strip() if session_id else ""
        final_session_id = normalized_session_id or str(uuid4())

        existing = await self.get_session(app_name=app_name, user_id=user_id, session_id=final_session_id)
        if existing:
            raise ValueError(f"Session already exists: {final_session_id}")

        state_deltas = _session_util.extract_state_delta(state or {})
        app_state_delta = state_deltas["app"]
        user_state_delta = state_deltas["user"]
        session_state_delta = state_deltas["session"]

        def _persist() -> Session:
            with get_engine().begin() as conn:
                if app_state_delta:
                    for key, value in app_state_delta.items():
                        conn.execute(
                            text(
                                """
                                INSERT INTO adk_app_state (app_name, key, value)
                                VALUES (:app_name, :key, CAST(:value AS JSONB))
                                ON CONFLICT (app_name, key)
                                DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()
                                """
                            ),
                            {"app_name": app_name, "key": key, "value": _json_dump(value)},
                        )
                if user_state_delta:
                    for key, value in user_state_delta.items():
                        conn.execute(
                            text(
                                """
                                INSERT INTO adk_user_state (app_name, user_id, key, value)
                                VALUES (:app_name, :user_id, :key, CAST(:value AS JSONB))
                                ON CONFLICT (app_name, user_id, key)
                                DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()
                                """
                            ),
                            {
                                "app_name": app_name,
                                "user_id": user_id,
                                "key": key,
                                "value": _json_dump(value),
                            },
                        )

                conn.execute(
                    text(
                        """
                        INSERT INTO adk_sessions (app_name, user_id, session_id, state, events, last_update_time)
                        VALUES (
                            :app_name,
                            :user_id,
                            :session_id,
                            CAST(:state AS JSONB),
                            CAST(:events AS JSONB),
                            :last_update_time
                        )
                        """
                    ),
                    {
                        "app_name": app_name,
                        "user_id": user_id,
                        "session_id": final_session_id,
                        "state": _json_dump(session_state_delta),
                        "events": _json_dump([]),
                        "last_update_time": time.time(),
                    },
                )

            session = Session(
                app_name=app_name,
                user_id=user_id,
                id=final_session_id,
                state=dict(session_state_delta),
                events=[],
                last_update_time=time.time(),
            )
            return self._merge_state(app_name=app_name, user_id=user_id, session=session)

        return await asyncio.to_thread(_persist)

    async def get_session(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
        config: GetSessionConfig | None = None,
    ) -> Session | None:
        def _load() -> Session | None:
            with get_engine().connect() as conn:
                row = conn.execute(
                    text(
                        """
                        SELECT state, events, last_update_time
                        FROM adk_sessions
                        WHERE app_name = :app_name
                          AND user_id = :user_id
                          AND session_id = :session_id
                        LIMIT 1
                        """
                    ),
                    {"app_name": app_name, "user_id": user_id, "session_id": session_id},
                ).mappings().first()
            if not row:
                return None

            state_payload = row["state"] if isinstance(row["state"], dict) else {}
            events_payload = row["events"] if isinstance(row["events"], list) else []
            events = [Event.model_validate(item) for item in events_payload]

            session = Session(
                app_name=app_name,
                user_id=user_id,
                id=session_id,
                state=dict(state_payload),
                events=events,
                last_update_time=float(row["last_update_time"] or 0.0),
            )
            if config:
                if config.num_recent_events:
                    session.events = session.events[-config.num_recent_events :]
                if config.after_timestamp:
                    session.events = [event for event in session.events if event.timestamp >= config.after_timestamp]
            return self._merge_state(app_name=app_name, user_id=user_id, session=session)

        return await asyncio.to_thread(_load)

    async def list_sessions(self, *, app_name: str, user_id: str | None = None) -> ListSessionsResponse:
        params: dict[str, Any] = {"app_name": app_name}
        where = "app_name = :app_name"
        if user_id is not None:
            where += " AND user_id = :user_id"
            params["user_id"] = user_id

        def _list() -> ListSessionsResponse:
            with get_engine().connect() as conn:
                rows = conn.execute(
                    text(
                        f"""
                        SELECT app_name, user_id, session_id, state, last_update_time
                        FROM adk_sessions
                        WHERE {where}
                        ORDER BY last_update_time DESC
                        """
                    ),
                    params,
                ).mappings().all()

            sessions: list[Session] = []
            for row in rows:
                session = Session(
                    app_name=row["app_name"],
                    user_id=row["user_id"],
                    id=row["session_id"],
                    state=row["state"] if isinstance(row["state"], dict) else {},
                    events=[],
                    last_update_time=float(row["last_update_time"] or 0.0),
                )
                sessions.append(self._merge_state(app_name=row["app_name"], user_id=row["user_id"], session=session))
            return ListSessionsResponse(sessions=sessions)

        return await asyncio.to_thread(_list)

    async def delete_session(self, *, app_name: str, user_id: str, session_id: str) -> None:
        def _delete() -> None:
            with get_engine().begin() as conn:
                conn.execute(
                    text(
                        """
                        DELETE FROM adk_sessions
                        WHERE app_name = :app_name
                          AND user_id = :user_id
                          AND session_id = :session_id
                        """
                    ),
                    {"app_name": app_name, "user_id": user_id, "session_id": session_id},
                )

        await asyncio.to_thread(_delete)

    async def append_event(self, session: Session, event: Event) -> Event:
        if event.partial:
            return event

        app_name = session.app_name
        user_id = session.user_id
        session_id = session.id

        await super().append_event(session=session, event=event)
        session.last_update_time = event.timestamp

        def _persist() -> None:
            with get_engine().begin() as conn:
                row = conn.execute(
                    text(
                        """
                        SELECT state, events
                        FROM adk_sessions
                        WHERE app_name = :app_name
                          AND user_id = :user_id
                          AND session_id = :session_id
                        LIMIT 1
                        """
                    ),
                    {"app_name": app_name, "user_id": user_id, "session_id": session_id},
                ).mappings().first()
                if not row:
                    log.warning(
                        "adk_session_append_missing",
                        app_name=app_name,
                        user_id=user_id,
                        session_id=session_id,
                    )
                    return

                state_payload = row["state"] if isinstance(row["state"], dict) else {}
                events_payload = row["events"] if isinstance(row["events"], list) else []
                events_payload.append(event.model_dump(mode="json", by_alias=True, exclude_none=True))

                if event.actions and event.actions.state_delta:
                    state_deltas = _session_util.extract_state_delta(event.actions.state_delta)
                    app_state_delta = state_deltas["app"]
                    user_state_delta = state_deltas["user"]
                    session_state_delta = state_deltas["session"]

                    if app_state_delta:
                        for key, value in app_state_delta.items():
                            conn.execute(
                                text(
                                    """
                                    INSERT INTO adk_app_state (app_name, key, value)
                                    VALUES (:app_name, :key, CAST(:value AS JSONB))
                                    ON CONFLICT (app_name, key)
                                    DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()
                                    """
                                ),
                                {"app_name": app_name, "key": key, "value": _json_dump(value)},
                            )
                    if user_state_delta:
                        for key, value in user_state_delta.items():
                            conn.execute(
                                text(
                                    """
                                    INSERT INTO adk_user_state (app_name, user_id, key, value)
                                    VALUES (:app_name, :user_id, :key, CAST(:value AS JSONB))
                                    ON CONFLICT (app_name, user_id, key)
                                    DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()
                                    """
                                ),
                                {
                                    "app_name": app_name,
                                    "user_id": user_id,
                                    "key": key,
                                    "value": _json_dump(value),
                                },
                            )
                    if session_state_delta:
                        state_payload.update(session_state_delta)

                conn.execute(
                    text(
                        """
                        UPDATE adk_sessions
                        SET state = CAST(:state AS JSONB),
                            events = CAST(:events AS JSONB),
                            last_update_time = :last_update_time,
                            updated_at = NOW()
                        WHERE app_name = :app_name
                          AND user_id = :user_id
                          AND session_id = :session_id
                        """
                    ),
                    {
                        "state": _json_dump(state_payload),
                        "events": _json_dump(events_payload),
                        "last_update_time": event.timestamp,
                        "app_name": app_name,
                        "user_id": user_id,
                        "session_id": session_id,
                    },
                )

        await asyncio.to_thread(_persist)

        return event

    def _merge_state(self, *, app_name: str, user_id: str, session: Session) -> Session:
        with get_engine().connect() as conn:
            app_rows = conn.execute(
                text(
                    """
                    SELECT key, value
                    FROM adk_app_state
                    WHERE app_name = :app_name
                    """
                ),
                {"app_name": app_name},
            ).mappings().all()
            user_rows = conn.execute(
                text(
                    """
                    SELECT key, value
                    FROM adk_user_state
                    WHERE app_name = :app_name AND user_id = :user_id
                    """
                ),
                {"app_name": app_name, "user_id": user_id},
            ).mappings().all()

        for row in app_rows:
            session.state[f"{State.APP_PREFIX}{row['key']}"] = row["value"]
        for row in user_rows:
            session.state[f"{State.USER_PREFIX}{row['key']}"] = row["value"]
        return session


@lru_cache(maxsize=1)
def get_adk_session_service() -> BaseSessionService:
    spike = get_session_service_spike_result()
    configured = os.getenv("ADK_SESSION_SERVICE", "auto").strip().lower()
    if configured == "in_memory":
        log.warning("adk_session_service_selected", backend="in_memory", rationale=spike.rationale)
        return InMemorySessionService()

    if spike.selected_backend == "adk_database_session_service":
        db_class = _resolve_database_session_service_class()
        if db_class is not None:
            try:
                instance = db_class()
                log.info("adk_session_service_selected", backend="adk_database_session_service")
                return instance
            except Exception as exc:
                log.warning(
                    "adk_database_session_service_init_failed",
                    error=str(exc),
                    fallback_backend="sqlalchemy_fallback",
                )

    log.info("adk_session_service_selected", backend="sqlalchemy_fallback", rationale=spike.rationale)
    return SqlAlchemySessionService()


def clear_adk_session_service_cache() -> None:
    get_adk_session_service.cache_clear()


async def get_or_create_session(
    *,
    app_name: str,
    user_id: str,
    session_id: str,
    initial_state: dict[str, Any] | None = None,
) -> Session:
    service = get_adk_session_service()
    existing = await service.get_session(app_name=app_name, user_id=user_id, session_id=session_id)
    if existing:
        return existing
    return await service.create_session(
        app_name=app_name,
        user_id=user_id,
        session_id=session_id,
        state=initial_state or {},
    )


def build_text_event(*, author: str, text: str) -> Event:
    role = "user" if author == "user" else "model"
    return Event(
        author=author,
        content=genai_types.Content(
            role=role,
            parts=[genai_types.Part(text=text)],
        ),
    )


def _json_dump(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=True)
