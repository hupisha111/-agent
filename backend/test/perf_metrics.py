"""Lightweight, opt-in performance logging for local benchmarks(标准检查程序)."""

from __future__ import annotations

import logging
import os
from contextvars import ContextVar, Token
from time import perf_counter
from typing import Any


logger = logging.getLogger("perf")
_run_id: ContextVar[str] = ContextVar("perf_run_id", default="startup")


def perf_enabled() -> bool:
    return os.getenv("PERF_ENABLED", "0").lower() in {"1", "true", "yes", "on"}


def start_timer() -> float:
    return perf_counter()


def set_run_id(run_id: str) -> Token:
    return _run_id.set(run_id)


def reset_run_id(token: Token) -> None:
    _run_id.reset(token)


def log_duration(metric: str, started_at: float, **fields: Any) -> None:
    """Emit one parse-friendly duration line when PERF_ENABLED is enabled."""
    if not perf_enabled():
        return
    duration_ms = (perf_counter() - started_at) * 1000
    suffix = " ".join(f"{key}={_format_value(value)}" for key, value in fields.items())
    logger.info(
        "[PERF] run_id=%s metric=%s duration_ms=%.3f%s",
        _run_id.get(),
        metric,
        duration_ms,
        f" {suffix}" if suffix else "",
    )


def _format_value(value: Any) -> str:
    text = str(value).replace("\n", " ").replace("\r", " ").replace(" ", "_")
    return text if text else "-"
