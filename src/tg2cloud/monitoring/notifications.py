"""Optional administrator alerts. Observe existing probes, never make another one."""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from tg2cloud.monitoring.observations import BACKLOG_SECONDS, idle_minutes
from tg2cloud.persistence.monitoring import INCIDENTS_KEY as KEY

__all__ = ["EVENTS", "KEY", "observations", "run", "tick"]

EVENTS = {
    "disk": ("磁盘空间不足", "新任务可能暂停", "释放受管暂存空间并检查磁盘容量"),
    "authentication": ("WebDAV 认证或权限失败", "新的上传任务无法完成", "检查 WebDAV 用户名、密码和目录权限"),
    "destination": ("WebDAV 持续不可用或限流", "上传与调度可能等待", "检查网关健康状态、网络及限流冷却"),
    "review": ("任务需要人工处理", "部分文件已停止自动重试", "查看自己的失败任务和恢复提示，不要直接删除远端文件"),
    "blocked": ("资源受限或排队时间过长", "部分任务仍在等待", "运行 /doctor 查看最长排队、监听限速和暂存预算"),
}


def observations(service, now: float, *, prefs=None) -> dict[str, bool | None]:
    snapshot = getattr(service, "snapshot", None)
    if prefs is None:
        prefs = service.db.feature_settings()
    threshold = max(service.settings.min_free_disk_bytes, prefs["disk_threshold_bytes"])
    fresh = snapshot and 0 <= now - snapshot.sampled_at <= max(10, service.settings.control_interval * 3)
    free = min([snapshot.disk_free, *(free for _, free in snapshot.filesystems)]) if fresh else None
    destination_fresh = 0 < service.destination_last_checked <= now and now - service.destination_last_checked <= max(
        1000, service.settings.remote_health_interval + 45)
    kind = getattr(service, "destination_failure_kind", "")
    review, task_auth, blocked = service.db.monitoring.task_alerts()
    listener = getattr(service, "listener", None)
    if getattr(listener, "inbox", None) is not None:
        from tg2cloud.persistence.inbox import QUEUE_STATES
        blocked = blocked or service.db.count_states(QUEUE_STATES) * 100 >= listener.inbox.limits()[1] * 85
    blocked = not service.db.is_paused() and (
        blocked or idle_minutes(service) >= 15 or service.db.monitoring.queue_age(now) >= BACKLOG_SECONDS
    )
    return {"disk": None if free is None else free <= threshold,
            "authentication": True if task_auth else None if not destination_fresh else kind in {"unauthorized", "authentication", "permission"},
            "destination": None if not destination_fresh or kind in {"unauthorized", "authentication", "permission"}
            else not service.destination_healthy,
            "review": review, "blocked": blocked}


def _next_notice(records, pending, prefs, now):
    """Advance unchanged or delayed observations together, reserving one send at a time."""
    if not isinstance(records, dict) or set(records) - set(EVENTS):
        raise ValueError("故障记录无法确认")
    for key, active in pending:
        if active is None:
            continue
        old = records.get(key, {})
        if not active and old and not old.get("active"):
            continue
        first = old.get("since", now) if old.get("active") else now
        delay = 0
        if key == "destination":
            delay = prefs["sustained_seconds"]
        elif key == "blocked":
            delay = prefs["blocked_seconds"]
        attempt = old.get("attempt", 0)
        emit = active and now - first >= delay and now - attempt >= prefs["cooldown_seconds"]
        recovery = not active and old.get("active") and old.get("delivered") and prefs["recovery_notifications"]
        records[key] = {
            "active": active, "since": first, "attempt": now if emit or recovery else attempt,
            "delivered": bool(active and old.get("delivered")),
        }
        if emit or recovery:
            return key, recovery, first
    return None


async def tick(service, *, now: float | None = None) -> None:
    now = time.time() if now is None else now
    prefs = service.db.feature_settings()
    if not prefs["notifications"]:
        return
    pending = iter(observations(service, now, prefs=prefs).items())
    store = service.db.monitoring
    while True:
        # Reserve only the next attempt. Cancellation cannot consume another alert.
        with store.incidents() as records:
            notice = _next_notice(records, pending, prefs, now)
        if notice is None:
            return
        key, recovery, first = notice
        reason, impact, advice = EVENTS[key]
        label = "恢复通知" if recovery else "异常通知"
        text = (f"{'✅' if recovery else '⚠️'} TG2Cloud · {label}\n\n"
                f"📦 服务：{service.destination_label}\n"
                f"{'✅ 已恢复：' if recovery else '🔍 原因：'}{reason}\n"
                + ("" if recovery else f"📋 影响：{impact}\n💡 建议：{advice}\n")
                + "🕐 检测时间：" + datetime.fromtimestamp(now, timezone.utc if prefs["timezone"] == "UTC"
                                                       else ZoneInfo(prefs["timezone"])).strftime("%H:%M"))
        try:
            await asyncio.wait_for(service.client.send_message(service.settings.allowed_user_id, text), timeout=10)
        except Exception:  # noqa: BLE001 - Telegram is best-effort; never expose raw errors
            service.log.warning("管理员通知发送未确认；已保留冷却，不输出原始错误")
            continue
        if not recovery:
            with store.incidents() as records:
                current = records.get(key)
                if current and current["active"] and current["since"] == first and current["attempt"] == now:
                    current["delivered"] = True


async def run(service) -> None:
    while not service._stop.is_set():
        try:
            await tick(service)
        except Exception:  # noqa: BLE001 - optional alerts must not interrupt transfers
            service.log.warning("主动通知暂不可用；不影响任务和原有状态查询")
        try:
            await asyncio.wait_for(service._stop.wait(), timeout=15)
        except TimeoutError:
            pass
