"""Bounded monitoring reads and durable alert state on the shared task database."""
from __future__ import annotations

import json
from collections.abc import Iterable
from contextlib import contextmanager

from tg2cloud.domain.budget import STREAM_WINDOW_WAIT
from tg2cloud.domain.states import FAILED_STATES

INCIDENTS_KEY = "system-incidents.v1"


class MonitoringStore:
    def __init__(self, connection, lock):
        self._conn = connection
        self._lock = lock

    def queue_age(self, now):
        """Use the latest queue entry, never the last wait-reason refresh."""
        with self._lock:
            oldest = self._conn.execute(
                """SELECT MIN(COALESCE((SELECT happened_at FROM task_events e
                           WHERE e.task_id=t.id AND e.new_state='queued' ORDER BY e.id DESC LIMIT 1),
                           t.created_at)) FROM tasks t WHERE t.state='queued' AND t.cancel_requested=0"""
            ).fetchone()[0]
        return max(0, int(now - oldest)) if oldest is not None else 0

    def transfer_facts(self, task_ids: Iterable[int]) -> dict[int, dict]:
        """Read only the fields needed for transfer counters and speed samples."""
        ids = tuple(task_ids)
        result = {}
        with self._lock:
            for start in range(0, len(ids), 500):
                batch = ids[start:start + 500]
                placeholders = ",".join("?" for _ in batch)
                rows = self._conn.execute(
                    "SELECT id, sender_id, state, transfer_mode FROM tasks "  # nosec B608
                    f"WHERE id IN ({placeholders})",
                    batch,
                )
                result.update((row["id"], dict(row)) for row in rows)
        return result

    def listener_sample(self):
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM service_meta WHERE key='listener_account'"
            ).fetchone()
            account = json.loads(row[0]) if row else {"enabled": False}
            enabled = account.get("enabled")
            if type(enabled) is not bool:
                raise ValueError("监听状态不完整")
            if not enabled:
                return False, 0, []
            sources = self._conn.execute(
                "SELECT polled_at,next_retry,gap FROM listener_sources WHERE enabled=1 AND deleted=0 LIMIT 33"
            ).fetchall()
        return True, account.get("cooldown_until", 0), sources

    def task_alerts(self) -> tuple[bool, bool, bool]:
        """Let each indexed existence check stop at the first matching task."""
        with self._lock:
            review, auth, blocked = self._conn.execute(
                """
                SELECT EXISTS(SELECT 1 FROM tasks WHERE state IN (?, ?, ?)),
                       EXISTS(SELECT 1 FROM tasks WHERE state IN (?, ?, ?)
                              AND failure_kind IN ('authentication','permission')),
                       EXISTS(SELECT 1 FROM tasks WHERE state='queued' AND (
                              wait_reason LIKE '等待本地临时空间%' OR wait_reason LIKE '等待真实磁盘空间%'
                              OR wait_reason LIKE '等待个人并发额度%' OR wait_reason LIKE ?))
                """,
                (*FAILED_STATES, *FAILED_STATES, STREAM_WINDOW_WAIT + "%"),
            ).fetchone()
        return bool(review), bool(auth), bool(blocked)

    @contextmanager
    def incidents(self):
        """Commit changed incident records together before any network wait."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute(
                    "SELECT value FROM service_meta WHERE key=?", (INCIDENTS_KEY,)
                ).fetchone()
                previous = row[0] if row else "{}"
                records = json.loads(previous)
                yield records
                updated = json.dumps(records)
                if updated != previous:
                    self._conn.execute(
                        "INSERT INTO service_meta(key,value) VALUES(?,?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (INCIDENTS_KEY, updated),
                    )
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
