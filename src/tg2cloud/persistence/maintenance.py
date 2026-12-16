"""Local docker-exec control requests, using the current schema and retention rules."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import shutil
import threading
import time
from dataclasses import asdict
from types import SimpleNamespace

from tg2cloud.config import Settings
from tg2cloud.domain.states import SCHEDULING_STATES
from tg2cloud.persistence.retention import RetentionStore
from tg2cloud.persistence.sqlite import TaskDB
from tg2cloud.transfer import retention


class ControlDB(TaskDB):
    """Borrow control.main's schema-checked connection. Never initialize or migrate."""

    def __init__(self, connection):
        self._conn = connection
        self._lock = threading.RLock()
        self.retention = RetentionStore(connection, self._lock)


def listener(connection):
    row = connection.execute("SELECT value FROM service_meta WHERE key='listener_account'").fetchone()
    account = json.loads(row[0]) if row else {}
    sources = connection.execute(
        "SELECT enabled,gap,next_retry FROM listener_sources WHERE deleted=0 AND account=?",
        (account.get("account"),),
    ).fetchall()
    enabled = [s for s in sources if s["enabled"]]
    now = time.time()
    return {"authorized": bool(account.get("account")), "enabled": bool(account.get("enabled")),
            "total": len(sources), "active": len(enabled),
            "issues": sum(bool(s["gap"] or s["next_retry"] > now) for s in enabled)}


def overview(db, settings):
    counts = db.counts(states=SCHEDULING_STATES)
    usage = shutil.disk_usage(settings.download_dir)
    size, number = db.retained_failure_usage(download_dir=settings.download_dir)
    return {"downloading": counts.get("downloading", 0),
            "waiting": counts.get("downloaded", 0) + counts.get("waiting_upload", 0),
            "uploading": sum(counts.get(k, 0) for k in ("streaming", "uploading", "verifying", "finalizing", "cleanup_pending")),
            "queued": counts.get("queued", 0) + counts.get("reserved", 0),
            "total": usage.total, "free": usage.free, "budget": settings.local_budget_bytes,
            "size": size, "retained": number}


def handle(connection, admin, request):
    action = request["action"]
    if action == "listener-summary":
        return {"listener": listener(connection)}
    settings = Settings.from_env(create_directories=False)
    if settings.allowed_user_id != admin:
        raise ValueError("实例管理员不匹配")
    db = ControlDB(connection)
    if action == "overview":
        return {"overview": overview(db, settings)}
    store = db.retention
    policy = store.policy(admin)
    if action == "retention-save":
        return {"changed": store.save(admin, request["revision"], mode=request["mode"],
                                      hours=request["hours"], notify=request["notify"],
                                      review_auto=request.get("review_auto", False))}
    if action == "retention-history":
        return {"history": store.history(admin)}
    # Only persisted terminal failures are candidates. The worker and this process
    # serialize retries, pins and cleanup through the same atomic SQLite claim.
    owner = SimpleNamespace(db=db, settings=settings, download_tasks={}, upload_tasks={},
                            log=logging.getLogger(__name__))
    now = time.time()
    copies = list(retention.copies(owner, now))
    if action == "retention-summary":
        level = retention.pressure(settings) if policy.mode == "smart" else ""
        return {"policy": asdict(policy), **retention.summary(copies, policy, level, now)}
    if action == "retention-files":
        offset = request["offset"]
        if type(offset) is not int or offset < 0:
            raise ValueError("无效页码")
        return {"count": len(copies), "files": [
            {"id": c.task_id, "name": c.name[:100], "size": c.size, "revision": c.revision,
             "hours": max(0, int((now - c.failed_at) / 3600)), "blocked": c.blocked}
            for c in copies[offset:offset + 5]]}
    if action == "retention-pin":
        enabled = request["enabled"]
        if type(enabled) is not bool:
            raise ValueError("无效保留状态")
        return {"changed": store.protect(admin, request["id"], request["revision"], enabled)}
    if action not in ("retention-preview", "retention-clean"):
        raise ValueError("未知保留操作")
    scope = request.get("scope", "normal")
    batch = retention.preview(copies, scope)
    # Only the digest crosses the command line. Rebuild exact file identities
    # on confirmation; a changed preview cannot authorize replacement files.
    token = hashlib.sha256(json.dumps([admin, policy.revision, scope, [asdict(c) for c in batch]],
                                      sort_keys=True).encode()).hexdigest()
    if action == "retention-preview":
        return {"token": token, "scope": scope, "ids": [c.task_id for c in batch],
                "review": sum(c.category == "review" for c in batch), "size": sum(c.size for c in batch)}
    if not batch or token != request["token"]:
        return {"changed": False}
    result = asyncio.run(retention.clean(owner, policy, confirmed=batch, scope=scope))
    return {"changed": True, "count": result.count, "size": result.size, "skipped": result.skipped}
