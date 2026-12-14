"""Listener inbox operations on the shared plans connection.

The caller holds the plans transaction for writes. No Telegram requests here.
"""
from __future__ import annotations

import time

EVENT_LIMIT = 20_000
TRIM_BATCH = 1_000
GAP_STATUS = "超出补拉窗口，可能存在缺口；请核对历史"


def trim_events(conn, limit: int = EVENT_LIMIT, batch: int = TRIM_BATCH) -> int:
    """Reclaim old events without removing pending approvals."""
    if event_count(conn) < limit:
        return 0
    return _delete_old_events(conn, batch)


def event_count(conn):
    return conn.execute("SELECT count(*) FROM listener_events").fetchone()[0]


def event_room(conn):
    total = event_count(conn)
    if total >= EVENT_LIMIT:
        total -= _delete_old_events(conn, TRIM_BATCH)
    return max(0, EVENT_LIMIT - total)


def _delete_old_events(conn, batch):
    return conn.execute(
        """DELETE FROM listener_events WHERE rowid IN (
            SELECT e.rowid FROM listener_events e
            LEFT JOIN transfer_plans p ON p.id = e.plan
            WHERE e.plan IS NULL OR p.id IS NULL OR p.status != 'pending'
            ORDER BY e.created ASC LIMIT ?
        )""",
        (batch,),
    ).rowcount


class ListenerInbox:
    def __init__(self, connection):
        self.conn = connection

    def cursor(self, source):
        row = self.conn.execute(
            "SELECT cursor FROM listener_sources WHERE id=? AND revision=? AND account=? "
            "AND chat=? AND enabled=1 AND deleted=0",
            (source["id"], source["revision"], source["account"], source["chat"]),
        ).fetchone()
        return row[0] if row else None

    def seen(self, source, message_id):
        return self.conn.execute(
            "SELECT 1 FROM listener_events WHERE account=? AND chat=? AND message=?",
            (source["account"], source["chat"], message_id),
        ).fetchone() is not None

    def journal(self, source, message_id, result, attachment):
        self.conn.execute(
            "INSERT OR IGNORE INTO listener_events(account,chat,message,source,result,plan,created,is_attachment) "
            "VALUES(?,?,?,?,?,NULL,?,?)",
            (source["account"], source["chat"], message_id, source["id"], result, time.time(), int(attachment)),
        )

    def hold_plan(self, plan_id):
        self.conn.execute(
            "UPDATE listener_events SET result='等待额度或配置核对（待确认保留）' WHERE plan=?",
            (plan_id,),
        )

    def mark_gap(self, source, boundary):
        self.conn.execute(
            "UPDATE listener_sources SET cursor=MAX(cursor,?),gap=1,status=? WHERE id=? AND revision=?",
            (boundary, GAP_STATUS, source["id"], source["revision"]),
        )

    def advance(self, source, message_id, status):
        self.conn.execute(
            "UPDATE listener_sources SET cursor=?,status=? WHERE id=? AND revision=? AND cursor<?",
            (message_id, status, source["id"], source["revision"], message_id),
        )

    def finish(self, source):
        self.conn.execute(
            "UPDATE listener_sources SET polled_at=?,status=CASE WHEN gap=1 THEN ? ELSE '正常监听' END "
            "WHERE id=? AND revision=?",
            (time.time(), GAP_STATUS, source["id"], source["revision"]),
        )

    def fail(self, source, status, paused):
        self.conn.execute(
            "UPDATE listener_sources SET status=?,enabled=CASE WHEN ? THEN 0 ELSE enabled END,next_retry=? "
            "WHERE id=? AND revision=? AND deleted=0",
            (status, int(paused), time.time() + 60, source["id"], source["revision"]),
        )
