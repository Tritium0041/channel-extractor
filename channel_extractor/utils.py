from __future__ import annotations

from datetime import datetime, timezone
import re


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def timestamp_now() -> str:
    return utc_now().replace(microsecond=0).isoformat()


def safe_slug(value: str, *, max_length: int = 64) -> str:
    normalized = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower())
    normalized = re.sub(r"-{2,}", "-", normalized).strip("-")
    if not normalized:
        normalized = "job"
    return normalized[:max_length]


def format_seconds(value: float | int | None) -> str:
    if value is None:
        return "00:00"
    total_seconds = max(0, int(value))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"
