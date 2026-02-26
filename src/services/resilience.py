from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass
from threading import Lock
from typing import Any, Awaitable, Callable, TypeVar

from tenacity import AsyncRetrying, Retrying, RetryError, retry_if_exception_type, stop_after_attempt, wait_exponential

from src.services.job_queue import get_redis_client


T = TypeVar("T")
_LOCAL_FAILURES: dict[str, int] = {}
_LOCAL_OPEN_UNTIL: dict[str, float] = {}
_LOCAL_BREAKER_LOCK = Lock()


@dataclass(frozen=True)
class CircuitBreakerConfig:
    failure_threshold: int
    open_seconds: int


def _breaker_config() -> CircuitBreakerConfig:
    return CircuitBreakerConfig(
        failure_threshold=int(os.getenv("CIRCUIT_BREAKER_FAILURE_THRESHOLD", "3")),
        open_seconds=int(os.getenv("CIRCUIT_BREAKER_OPEN_SECONDS", "30")),
    )


def _retry_attempts() -> int:
    return max(1, int(os.getenv("RETRY_ATTEMPTS", "3")))


def _retry_wait_min_seconds() -> float:
    return float(os.getenv("RETRY_WAIT_MIN_SECONDS", "0.2"))


def _retry_wait_max_seconds() -> float:
    return float(os.getenv("RETRY_WAIT_MAX_SECONDS", "2.0"))


def _failure_key(service_name: str) -> str:
    return f"cb:{service_name}:failures"


def _open_key(service_name: str) -> str:
    return f"cb:{service_name}:open_until"


def _is_open(service_name: str) -> bool:
    try:
        redis_client = get_redis_client()
        open_until = redis_client.get(_open_key(service_name))
        if not open_until:
            return False
        return time.time() < float(open_until)
    except Exception:
        with _LOCAL_BREAKER_LOCK:
            open_until = _LOCAL_OPEN_UNTIL.get(service_name, 0.0)
        return time.time() < open_until


def _record_success(service_name: str) -> None:
    try:
        redis_client = get_redis_client()
        redis_client.delete(_failure_key(service_name))
        redis_client.delete(_open_key(service_name))
    except Exception:
        with _LOCAL_BREAKER_LOCK:
            _LOCAL_FAILURES.pop(service_name, None)
            _LOCAL_OPEN_UNTIL.pop(service_name, None)


def _record_failure(service_name: str) -> None:
    config = _breaker_config()
    try:
        redis_client = get_redis_client()
        failures = int(redis_client.incr(_failure_key(service_name)))
        if failures == 1:
            redis_client.expire(_failure_key(service_name), max(60, config.open_seconds * 2))
        if failures >= config.failure_threshold:
            open_until = time.time() + config.open_seconds
            redis_client.set(_open_key(service_name), str(open_until), ex=config.open_seconds)
    except Exception:
        with _LOCAL_BREAKER_LOCK:
            failures = _LOCAL_FAILURES.get(service_name, 0) + 1
            _LOCAL_FAILURES[service_name] = failures
            if failures >= config.failure_threshold:
                _LOCAL_OPEN_UNTIL[service_name] = time.time() + config.open_seconds


def _raise_if_open(service_name: str, operation_name: str) -> None:
    if _is_open(service_name):
        raise RuntimeError(f"Circuit breaker open for {service_name}:{operation_name}")


def call_with_resilience_sync(
    *,
    service_name: str,
    operation_name: str,
    fn: Callable[..., T],
    retry_exceptions: tuple[type[BaseException], ...] = (Exception,),
    **kwargs: Any,
) -> T:
    _raise_if_open(service_name, operation_name)
    retrying = Retrying(
        stop=stop_after_attempt(_retry_attempts()),
        wait=wait_exponential(min=_retry_wait_min_seconds(), max=_retry_wait_max_seconds()),
        retry=retry_if_exception_type(retry_exceptions),
        reraise=True,
    )
    try:
        for attempt in retrying:
            with attempt:
                result = fn(**kwargs)
        _record_success(service_name)
        return result
    except RetryError as exc:
        _record_failure(service_name)
        raise RuntimeError(f"{service_name}:{operation_name} retries exhausted") from exc
    except Exception:
        _record_failure(service_name)
        raise


async def call_with_resilience_async(
    *,
    service_name: str,
    operation_name: str,
    fn: Callable[..., Awaitable[T]],
    retry_exceptions: tuple[type[BaseException], ...] = (Exception,),
    **kwargs: Any,
) -> T:
    _raise_if_open(service_name, operation_name)
    retrying = AsyncRetrying(
        stop=stop_after_attempt(_retry_attempts()),
        wait=wait_exponential(min=_retry_wait_min_seconds(), max=_retry_wait_max_seconds()),
        retry=retry_if_exception_type(retry_exceptions),
        reraise=True,
    )
    try:
        async for attempt in retrying:
            with attempt:
                result = await fn(**kwargs)
        _record_success(service_name)
        return result
    except RetryError as exc:
        _record_failure(service_name)
        raise RuntimeError(f"{service_name}:{operation_name} retries exhausted") from exc
    except Exception:
        _record_failure(service_name)
        raise


async def sleep_with_backoff(seconds: float) -> None:
    await asyncio.sleep(seconds)
