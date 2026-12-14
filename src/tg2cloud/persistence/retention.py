"""Owner-scoped retained copies. Reuse service_meta, task events and recovery history."""
from __future__ import annotations

import json
import secrets
import time
from dataclasses import asdict, dataclass

from tg2cloud.domain.states import RETAINED_FAILED_STATES

MODES = {"manual": "手动清理", "timed": "定时清理", "smart": "智能清理"}
REASONS = {"expired": "超过保留时间", "low": "磁盘可用不足 20%", "critical": "磁盘可用不足 10% 或触及安全线",
           "now": "手动批量清理"}
MANUAL_DROP = "正在按用户确认清理本地保留副本"
INTENTS = {key: "正在清理本地副本（" + label + "）" for key, label in REASONS.items()}
CLEANED = "本地副本已清理"


def drop_in_progress(task) -> bool:
    return bool(task["cancel_requested"] and task["wait_reason"] in (MANUAL_DROP, *INTENTS.values()))


@dataclass(frozen=True)
class Policy:
    mode: str = "manual"
    hours: int = 24
    notify: bool = True
    revision: str = "initial"

    def __post_init__(self):
        if (self.mode not in MODES or type(self.hours) is not int or not 1 <= self.hours <= 720
                or type(self.notify) is not bool or not isinstance(self.revision, str)):
            raise ValueError("失败保留设置无效")


class RetentionStore:
    def __init__(self, connection, lock):
        self.conn = connection
        self.lock = lock

    def policy(self, actor: int) -> Policy:
        with self.lock:
            row = self.conn.execute(
                "SELECT value FROM service_meta WHERE key=?", (f"retention.v1:{actor}",)
            ).fetchone()
            return Policy(**json.loads(row[0])) if row else Policy()

    def save(self, actor: int, expected: str, *, mode: str, hours: int, notify: bool) -> bool:
        policy = Policy(mode, hours, notify, secrets.token_hex(8))
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                if self.policy(actor).revision != expected:
                    self.conn.execute("ROLLBACK")
                    return False
                self.conn.execute("INSERT OR REPLACE INTO service_meta(key,value) VALUES(?,?)",
                                  (f"retention.v1:{actor}", json.dumps(asdict(policy))))
                self.conn.execute("COMMIT")
                return True
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    def pinned(self, task_id: int) -> bool:
        with self.lock:
            return self.conn.execute("SELECT 1 FROM service_meta WHERE key=?",
                                     (f"retention.pin:{task_id}",)).fetchone() is not None

    def protect(self, actor: int, task_id: int, revision: float, enabled: bool) -> bool:
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                changed = self.conn.execute(
                    "UPDATE tasks SET updated_at=? WHERE id=? AND sender_id=? AND updated_at=? "
                    "AND state IN (?,?) AND transfer_mode='local' AND cancel_requested=0 AND local_path IS NOT NULL",
                    (time.time(), task_id, actor, revision, *RETAINED_FAILED_STATES),
                ).rowcount
                if changed:
                    key = f"retention.pin:{task_id}"
                    if enabled:
                        self.conn.execute("INSERT OR REPLACE INTO service_meta VALUES(?, '1')", (key,))
                    else:
                        self.conn.execute("DELETE FROM service_meta WHERE key=?", (key,))
                self.conn.execute("COMMIT")
                return bool(changed)
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    def copies(self, actor: int):
        with self.lock:
            rows = self.conn.execute(
                """SELECT t.id,t.updated_at,t.file_name,t.file_size,t.state,t.local_path,t.failure_kind,
                          t.error,t.remote_path,t.remote_final_path,t.remote_temp_path,t.next_retry_at,
                          t.cancel_requested, p.key IS NOT NULL AS pinned,
                          COALESCE((SELECT happened_at FROM task_events e WHERE e.task_id=t.id
                                    AND e.new_state=t.state ORDER BY e.id DESC LIMIT 1),t.updated_at) AS failed_at
                   FROM tasks t LEFT JOIN service_meta p ON p.key='retention.pin:' || t.id
                   WHERE t.sender_id=? AND t.state IN (?,?) AND t.transfer_mode='local'
                     AND COALESCE(t.local_path,'')!=''
                   ORDER BY failed_at,t.id""", (actor, *RETAINED_FAILED_STATES),
            ).fetchall()
        return [dict(row) for row in rows]

    def history(self, actor: int, limit: int = 10):
        with self.lock:
            rows = self.conn.execute(
                """SELECT r.task_id,r.happened_at,r.previous FROM task_recoveries r
                   JOIN tasks t ON t.id=r.task_id WHERE t.sender_id=? AND r.operation='retention'
                   ORDER BY r.id DESC LIMIT ?""", (actor, limit),
            ).fetchall()
        return [(row[0], row[1], json.loads(row[2])["cleanup"]) for row in rows]
