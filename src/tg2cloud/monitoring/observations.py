"""Bounded, non-secret listener and transient-error observations; stdlib only."""

from __future__ import annotations

import math
import sqlite3
import time
from collections import deque

from tg2cloud.deployment.readiness import (
    EVENT_LABELS,
    PER_KIND,
    listener_line,
    unknown_listener,
    validate_events,
    validate_listener,
)
from tg2cloud.domain.budget import LocalUsage

__all__ = [
    "EVENT_LABELS",
    "listener_line",
    "listener_observation",
    "local_usage",
    "recent_events",
    "record_event",
    "unknown_listener",
    "validate_events",
    "validate_listener",
]

WINDOW = 86400
BACKLOG_SECONDS = 6 * 3600


def sample_queue(service, depth):
    minute = int(time.monotonic() // 60)
    samples = getattr(service, "_queue_samples", None)
    if samples is None:
        samples = service._queue_samples = deque(maxlen=61)
    if not samples or samples[-1][0] != minute:
        samples.append((minute, depth))


def queue_summary(service):
    age = service.db.monitoring.queue_age(time.time())
    minute = int(time.monotonic() // 60)
    depth = service.db.count_states(("queued",))
    samples = getattr(service, "_queue_samples", ())
    trend = next((f" · 近 {minute-at} 分钟净变化 {depth-value:+d} 项"
                  for at, value in samples if 0 < minute-at <= 60), "")
    warning = "⚠️ 队列积压 · " if age >= BACKLOG_SECONDS else ""
    return f"{warning}最长排队 {age//3600} 小时 {(age//60)%60} 分{trend}"


def local_usage(service) -> LocalUsage:
    """One sample per refresh, including compatibility with total-only repositories."""
    db = service.db
    directory = getattr(service.settings, "download_dir", None)
    sample = getattr(db, "local_usage", None)
    if callable(sample):
        return sample(download_dir=directory)
    effective = getattr(db, "effective_local_bytes", None)
    total = effective(download_dir=directory) if callable(effective) else db.used_local_bytes()
    retained_usage = getattr(db, "retained_failure_usage", None)
    if callable(retained_usage):
        retained, count = retained_usage(download_dir=directory)
        return LocalUsage(total - retained, retained, count)
    return LocalUsage(active_bytes=total)


def poll_stale(polled_at, next_retry, now, enabled_count):
    age = now - polled_at
    return next_retry <= now and (polled_at <= 0 or age < 0 or age > max(180, enabled_count * 12))


def listener_observation(service, *, now=None):
    now = time.time() if now is None else now
    value = unknown_listener()
    try:
        listener = service.listener
        enabled, cooldown, sources = service.db.monitoring.listener_sample()
        value["enabled"] = enabled
        if not enabled:
            return value | {"state": "disabled"}
        if len(sources) > 32:
            return unknown_listener()
        value["sources"] = len(sources)
        ages = [now - row[0] if row[0] > 0 else -1 for row in sources]
        if any(not math.isfinite(age) for age in ages):
            return unknown_listener()
        value["poll_age_seconds"] = max((int(age) for age in ages), default=-1)
        value["stale_sources"] = sum(poll_stale(row[0], row[1], now, len(sources)) for row in sources)
        value["gap_sources"] = sum(bool(row[2]) for row in sources)
        value["retrying_sources"] = sum(row[1] > now for row in sources)
        tick = getattr(listener, "_last_loop_at", None)
        loop_age = time.monotonic() - tick if tick is not None else -1
        if not math.isfinite(loop_age) or tick is not None and loop_age < 0:
            return unknown_listener()
        value["loop_age_seconds"] = max(-1, int(loop_age))
        if type(cooldown) not in {int, float} or not math.isfinite(cooldown):
            return unknown_listener()
        value["cooldown_seconds"] = max(0, int(cooldown - now))
        client = listener.client
        if loop_age > 90:
            state = "stale"
        elif tick is None or not client or not client.is_connected():
            state = "cooldown" if value["cooldown_seconds"] else "connecting"
        elif value["cooldown_seconds"]:
            state = "cooldown"
        elif value["stale_sources"]:
            state = "stale"
        elif value["gap_sources"] or value["retrying_sources"]:
            state = "partial"
        else:
            state = "healthy"
        value["state"] = state
        return validate_listener(value) or unknown_listener()
    except (AttributeError, KeyError, TypeError, ValueError, OSError, sqlite3.Error):
        return unknown_listener()


def record_event(service, kind):
    if kind not in EVENT_LABELS:
        return
    records = getattr(service, "_diagnostic_events", None)
    if not isinstance(records, dict):
        records = service._diagnostic_events = {}
    entry = records.setdefault(kind, {"times": deque(maxlen=PER_KIND), "evicted_at": 0})
    if len(entry["times"]) == PER_KIND:
        entry["evicted_at"] = entry["times"][0]
    entry["times"].append(time.time())


def recent_events(service, *, now=None):
    now = time.time() if now is None else now
    result = {}
    for key, entry in getattr(service, "_diagnostic_events", {}).items():
        if key not in EVENT_LABELS:
            continue
        times = [stamp for stamp in entry["times"] if 0 <= now - stamp <= WINDOW]
        if times:
            result[key] = {
                "count": len(times),
                "last_at": max(times),
                "bounded": 0 <= now - entry["evicted_at"] <= WINDOW,
            }
    return result
