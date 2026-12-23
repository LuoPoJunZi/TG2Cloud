"""Bounded monitoring reads and durable alert state on the shared task database."""
from __future__ import annotations

import json
import time
from collections.abc import Iterable
from contextlib import contextmanager

from tg2cloud.domain.budget import STREAM_WINDOW_WAIT
from tg2cloud.domain.states import FAILED_STATES

INCIDENTS_KEY = "system-incidents.v1"


class MonitoringStore:
    def __init__(self, connection, lock):
        self._conn = connection
        self._lock = lock

    def controls(self):
        with self._lock:
            row = self._conn.execute("SELECT value FROM service_meta WHERE key='schedule.controls'").fetchone()
            if row:
                try:
                    events = json.loads(row[0])
                    if isinstance(events, list):
                        return [(name, stamp) for name, stamp in events[-16:]
                                if name in ("手动暂停", "手动恢复", "网关保护暂停") and type(stamp) is int and 0 < stamp < 32503680000]
                except (TypeError, ValueError):
                    pass
            return []

    def record_control(self, name, now):
        events = self.controls()[-15:] + [(name, int(now))]
        self._conn.execute("INSERT OR REPLACE INTO service_meta(key,value) VALUES('schedule.controls',?)",
                           (json.dumps(events),))

    def gateway_state(self):
        with self._lock:
            row = self._conn.execute("SELECT value FROM service_meta WHERE key='gateway.guard'").fetchone()
            return json.loads(row[0]) if row else {}

    def repeated_upload_failure(self, since):
        """Only distinct failed writes since the last success, never Telegram download errors."""
        with self._lock:
            rows = self._conn.execute("""
                SELECT e.task_id,e.new_state,t.failure_kind,e.old_state,t.state
                FROM task_events e JOIN tasks t ON t.id=e.task_id
                WHERE e.happened_at>? AND e.new_state IN ('completed','upload_failed_retained','download_failed')
                ORDER BY e.id DESC LIMIT 64
            """, (since,))
            failed = set()
            for tid, state, kind, old, current in rows:
                if state == "completed":
                    break
                if state != current or kind not in {"authentication", "permission", "network", "server"}:
                    continue
                if state == "download_failed" and (old != "streaming" or kind not in {"authentication", "permission"}):
                    continue
                failed.add(tid)
                if len(failed) >= 3:
                    return True
            return False

    def pause_gateway(self, reason, now, previous):
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute("SELECT value FROM service_meta WHERE key='paused'").fetchone()
                if (row and row[0] == "1") or self.gateway_state() != previous:
                    self._conn.execute("ROLLBACK")
                    return False
                self._conn.execute("INSERT OR REPLACE INTO service_meta(key,value) VALUES('paused','1')")
                self._conn.execute("INSERT OR REPLACE INTO service_meta(key,value) VALUES('gateway.guard',?)",
                                   (json.dumps({**previous, "reason": reason, "since": now}),))
                self.record_control("网关保护暂停", now)
                self._conn.execute("COMMIT")
                return True
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def mark_gateway_alert(self, state):
        with self._lock:
            self._conn.execute("UPDATE service_meta SET value=? WHERE key='gateway.guard' AND value=?",
                               (json.dumps(dict(state, delivered=True)), json.dumps(state)))

    def _recoveries(self):
        row = self._conn.execute("SELECT value FROM service_meta WHERE key='transfer.recoveries'").fetchone()
        if row:
            try:
                rows = json.loads(row[0])
                if isinstance(rows, list):
                    return [(tid, kind, stamp, delay) for tid, kind, stamp, delay in rows[-64:]
                            if kind in ("监听限流", "网关网络", "网关服务")
                            and all(type(v) is int for v in (tid, stamp, delay))
                            and 0 < stamp < 32503680000]
            except (ValueError, TypeError):
                pass
        return []

    def record_recovery(self, task_id, kind, now, deadline):
        # Only called under the task transition's write transaction.
        events = self._recoveries()[-63:] + [(task_id, kind, int(now), max(0, round(deadline - now)))]
        self._conn.execute("INSERT OR REPLACE INTO service_meta(key,value) VALUES('transfer.recoveries',?)",
                           (json.dumps(events),))

    def recovery_summary(self, task_id, created_at):
        with self._lock:
            rows = [(kind, stamp, delay) for tid, kind, stamp, delay in self._recoveries()
                    if tid == task_id and stamp >= int(created_at)]
        return "".join(f"\n自动重试安排：{time.strftime('%m-%d %H:%M UTC', time.gmtime(stamp))}"
                       f" · {kind} · 至少等待 {delay} 秒" for kind, stamp, delay in rows[-2:])

    def has_due_transfer(self, now):
        with self._lock:
            return self._conn.execute(
                """SELECT 1 FROM tasks WHERE state IN ('queued','downloaded','waiting_upload')
                   AND cancel_requested=0 AND next_retry_at<=? LIMIT 1""", (now,)
            ).fetchone() is not None

    def queued_bytes(self):
        with self._lock:
            return self._conn.execute(
                "SELECT COALESCE(SUM(file_size),0) FROM tasks WHERE state='queued' AND cancel_requested=0"
            ).fetchone()[0]

    def day_flow(self, now):
        """Compute from durable records only on admin request, not on every scheduler tick."""
        bounds = (now - 86400, now)
        with self._lock:
            incoming = self._conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(file_size),0) FROM tasks WHERE created_at > ? AND created_at <= ?",
                bounds,
            ).fetchone()
            done = self._conn.execute(
                """SELECT COUNT(*), COALESCE(SUM(file_size),0) FROM tasks WHERE id IN (
                    SELECT task_id FROM task_events WHERE new_state='completed' AND happened_at>? AND happened_at<=?
                ) AND state='completed' AND verification_method IN ('size','hash')""", bounds,
            ).fetchone()
        return (*incoming, *done)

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
