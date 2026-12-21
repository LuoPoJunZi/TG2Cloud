"""Opt-in maintenance of the administrator's failed local transfers."""
from __future__ import annotations

import asyncio
import shutil
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from tg2cloud.domain.naming import safe_file_name
from tg2cloud.persistence.retention import REVIEW_REASONS, Policy, review_reason
from tg2cloud.transfer.actions import _validate_download_candidate

INTERVAL = 30 * 60
BATCH = 50
SCOPES = {"normal": "普通失败副本", "review": "待核对副本", "all": "全部可释放副本"}


@dataclass(frozen=True)
class Copy:
    task_id: int
    revision: float
    failed_at: float
    name: str
    size: int
    identity: tuple
    blocked: str
    failure_kind: str = ""

    @property
    def category(self):
        if not self.blocked:
            return "normal"
        if self.blocked in REVIEW_REASONS:
            return "review"
        return "pinned" if self.blocked == "永久保留" else "busy"


def selected(item, scope):
    return item.category in {"normal", "review"} and (scope == "all" or item.category == scope)


def preview(items, scope):
    if scope not in SCOPES:
        raise ValueError("清理范围无效")
    batch = []
    for item in items:
        if selected(item, scope):
            batch.append(item)
            if len(batch) >= BATCH:
                break
    return tuple(batch)


def summary(items, policy, level, now):
    groups = {key: {"count": 0, "size": 0} for key in ("normal", "review", "busy", "pinned")}
    expired = 0
    for item in items:
        group = groups[item.category]
        group["count"] += 1
        group["size"] += item.size
        if due(item, policy, level, now):
            expired += item.size
    return {"count": sum(g["count"] for g in groups.values()), "size": sum(g["size"] for g in groups.values()),
            "due": expired, "groups": groups, "pinned": groups["pinned"]["count"]}


def pressure(settings):
    usage = shutil.disk_usage(settings.download_dir)
    if usage.free <= settings.min_free_disk_bytes or usage.free * 10 < usage.total:
        return "critical"
    if usage.free * 5 < usage.total:
        return "low"
    return ""


def due(copy: Copy, policy: Policy, level: str, now: float) -> str:
    if policy.mode == "manual":
        return ""
    age = now - copy.failed_at
    if copy.category == "review":
        return "review_due" if policy.review_auto and age >= policy.review_hours * 3600 else ""
    if copy.blocked:
        return ""
    if age >= policy.hours * 3600:
        return "expired"
    if policy.mode == "smart":
        if level == "critical" and age >= 3600:
            return level
        if level == "low" and age >= 6 * 3600:
            return level
    return ""


def _busy(owner, task_id):
    return (task_id in owner.download_tasks or task_id in owner.upload_tasks
            or task_id in getattr(owner, "_cancelling", ()))


def _blocked(owner, task, size, now):
    if task["pinned"]:
        return "永久保留"
    if task["cancel_requested"] or task["next_retry_at"] > now or _busy(owner, task["id"]):
        return "处理中或等待重试"
    return review_reason(task, size)


def _file(owner, task):
    base = owner.settings.download_dir
    name = safe_file_name(task["file_name"], str(task["id"]))
    expected = base / f"{task['id']}-{name}"
    if not task["local_path"] or Path(task["local_path"]) != expected or base.is_symlink():
        return None
    path = _validate_download_candidate(expected, base, "本地保留文件")
    if path is None:
        return None
    info = path.stat()
    if info.st_nlink != 1:
        return None
    return path, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def copies(owner, now):
    actor = owner.settings.allowed_user_id
    for task in owner.db.retention.copies(actor):
        try:
            found = _file(owner, task)
        except (OSError, ValueError):
            continue
        if found:
            _, identity = found
            size = identity[2]
            yield Copy(task["id"], task["updated_at"], task["failed_at"], task["file_name"],
                       size, identity, _blocked(owner, task, size, now), task.get("failure_kind") or "")


def _remove(owner, copy, policy, reason):
    db = owner.db
    actor = owner.settings.allowed_user_id
    if _busy(owner, copy.task_id):
        return False
    task = db.claim_drop_retained_local(
        copy.task_id, sender_id=actor, expected_updated_at=copy.revision,
        cleanup_reason=reason, policy_revision=policy.revision,
        local_size=copy.size,
    )
    if not task:
        return False
    removed = False
    try:
        found = _file(owner, task)
        if not found or found[1] != copy.identity or db.local_path_shared(task["local_path"], copy.task_id):
            return False
        found[0].unlink()
        removed = True
        # Leave the durable intent in place on commit failure. Startup will finish it.
        return db.finish_drop_retained_local(copy.task_id, sender_id=actor, removed_bytes=copy.size)
    finally:
        if not removed:
            db.abort_drop_retained_local(copy.task_id, sender_id=actor, reason="本地副本未清理，请核对文件或目录权限")


@dataclass
class Result:
    count: int = 0
    size: int = 0
    skipped: int = 0
    reasons: tuple[str, ...] = ()


async def clean(owner, policy: Policy, *, confirmed=None, scope="normal", now=None) -> Result:
    """A manual run may only consume the exact copies in the confirmed preview."""
    result = Result()
    if confirmed is None and policy.mode == "manual":
        return result
    now = time.time() if now is None else now
    items = copies(owner, now) if confirmed is None else confirmed
    for index, copy in enumerate(items):
        if result.count >= BATCH:
            break
        if index and index % 10 == 0:
            await asyncio.sleep(0)
            if owner.db.retention.policy(owner.settings.allowed_user_id) != policy:
                if confirmed is not None:
                    result.skipped += len(confirmed) - index
                break
        if confirmed is not None:
            if scope not in SCOPES or not selected(copy, scope):
                continue
            reason = "review_now" if copy.category == "review" else "now"
        elif copy.blocked:
            # A protected or not-yet-due review must not hide younger ordinary failures.
            reason = due(copy, policy, "", now)
            if not reason:
                continue
        else:
            level = pressure(owner.settings) if policy.mode == "smart" else ""
            reason = due(copy, policy, level, now)
            if not reason:
                # Review copies never have a shorter deadline than ordinary ones.
                break
        try:
            if not _remove(owner, copy, policy, reason):
                result.skipped += 1
                continue
        except OSError as exc:
            owner.log.warning("保留清理 #%s 未完成：%s (errno=%s)", copy.task_id, type(exc).__name__, exc.errno)
            result.skipped += 1
            continue
        except sqlite3.Error:
            owner.log.warning("保留清理 #%s 数据库写入未完成，请检查磁盘和任务状态", copy.task_id)
            result.skipped += len(confirmed) - index if confirmed is not None else 1
            break
        result.count += 1
        result.size += copy.size
        if reason not in result.reasons:
            result.reasons += (reason,)
    return result


async def tick(owner):
    actor = owner.settings.allowed_user_id
    policy = owner.db.retention.policy(actor)
    if policy.mode == "manual":
        return
    result = await clean(owner, policy)
    if policy.notify and (result.count or result.skipped):
        from tg2cloud.telegram.retention import notify
        await asyncio.wait_for(notify(owner, result), timeout=15)


async def run(owner):
    while not owner._stop.is_set():
        try:
            await asyncio.wait_for(owner._stop.wait(), timeout=INTERVAL)
        except asyncio.TimeoutError:
            try:
                await tick(owner)
            except Exception:  # noqa: BLE001 - maintenance is independent of the transfer queue
                owner.log.warning("失败保留清理未完成，下轮重试。")
