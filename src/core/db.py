from __future__ import annotations

import os
from functools import lru_cache

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine


def _engine_options() -> dict[str, object]:
    return {
        "pool_pre_ping": True,
        "pool_size": int(os.getenv("DB_POOL_SIZE", "10")),
        "max_overflow": int(os.getenv("DB_MAX_OVERFLOW", "20")),
        "pool_timeout": int(os.getenv("DB_POOL_TIMEOUT_SECONDS", "30")),
    }


@lru_cache(maxsize=2)
def _build_engine(db_url: str) -> Engine:
    if not db_url:
        raise ValueError("Database connection string is not configured")
    return create_engine(db_url, **_engine_options())


def get_engine(*, readonly: bool = False) -> Engine:
    if readonly:
        db_url = os.getenv("DB_STRING_READONLY") or os.getenv("DB_STRING")
    else:
        db_url = os.getenv("DB_STRING")
    return _build_engine(db_url or "")


def check_db_ready() -> bool:
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
