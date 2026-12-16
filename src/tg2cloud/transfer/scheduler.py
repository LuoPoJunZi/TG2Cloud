from __future__ import annotations

import asyncio
import shutil
import time
from collections import deque

from tg2cloud.domain.budget import STREAM_WINDOW_WAIT, requires_stream
from tg2cloud.domain.errors import needs_review
from tg2cloud.domain.states import SCHEDULING_STATES
from tg2cloud.monitoring.observations import local_usage
from tg2cloud.monitoring.progress import transfer_facts


def _sample_fresh(self) -> bool:
    if not self.snapshot:
        return False
    monotonic_at = getattr(self.snapshot, "monotonic_at", None)
    window = max(10, self.settings.control_interval * 3)
    if monotonic_at is not None:
        return 0 <= time.monotonic() - monotonic_at <= window
    return 0 <= time.time() - self.snapshot.sampled_at <= window


def _destination_ready(self) -> bool:
    window = self.settings.remote_health_interval + 45
    checked_mono = getattr(self, "_destination_checked_monotonic", None)
    checked_wall = getattr(self, "_destination_checked_wall", None)
    if checked_mono is not None and checked_wall == self.destination_last_checked:
        return self.destination_healthy and 0 <= time.monotonic() - checked_mono <= window
    return (
        self.destination_healthy
        and 0 <= time.time() - self.destination_last_checked <= window
    )


def _stream_count(self, tasks=None) -> int:
    if tasks is None:
        tasks = transfer_facts(self.db, self.download_tasks)
    return sum(1 for task_id in self.download_tasks
               if (tasks.get(task_id) or {}).get("transfer_mode") == "stream")


def _errors_in_last_minute(self, errors: deque[float]) -> int:
    cutoff = time.time() - 60
    while errors and errors[0] < cutoff:
        errors.popleft()
    return len(errors)


async def _enforce_disk_emergency(self) -> None:
    if (
        not self.snapshot
        or self.snapshot.disk_free > self.settings.min_free_disk_bytes
        or not self.download_tasks
    ):
        return
    tasks = transfer_facts(self.db, self.download_tasks)
    active = [
        (tid, t)
        for tid, t in self.download_tasks.items()
        if (tasks.get(tid) or {}).get("transfer_mode") != "stream"
    ]
    if not active:
        return
    self.log.error(
        "磁盘已触及安全线，暂停 %s 个下载并清理不完整文件",
        len(active),
    )
    for _, task in active:
        task.cancel()
    await asyncio.gather(
        *(task for _, task in active),
        return_exceptions=True,
    )
    requeued = 0
    for task_id, _ in active:
        current = self.db.get(task_id)
        if current and current["state"] == "queued":
            self.db.update(
                task_id,
                downloaded_bytes=0,
                wait_reason="磁盘触及安全线，已自动暂停并重新排队",
            )
            requeued += 1
    if requeued:
        await self._notify(
            f"⚠️ 磁盘触及安全线，已暂停 {requeued} 个下载并重新排队；"
            "空间恢复后会自动继续。"
        )


async def _resource_loop(self) -> None:
    while not self._stop.is_set():
        try:
            self.snapshot = self.monitor.sample()
            await self._enforce_disk_emergency()
            counts = self.db.counts(states=SCHEDULING_STATES)
            usage = local_usage(self)
            streams = self._stream_count()
            download_demand = bool(
                self.download_tasks
                or counts.get("queued")
                or counts.get("reserved")
                or counts.get("downloading")
                or counts.get("streaming")
            )
            upload_demand = bool(
                self.upload_tasks
                or counts.get("downloaded")
                or counts.get("waiting_upload")
                or counts.get("cleanup_pending")
                or counts.get("uploading")
                or counts.get("verifying")
                or counts.get("finalizing")
                or streams
            )
            self.download_window.update(
                self.snapshot,
                recent_errors=self._errors_in_last_minute(
                    self.recent_download_errors
                ),
                destination_healthy=self._destination_ready(),
                demand_present=download_demand,
                throughput=self._stage_rate("download") + self._stage_rate("stream"),
                active_count=len(self.download_tasks),
                # Retained copies consume budget, but are not pending uploads.
                backlog_pressure=usage.active_bytes >= self.settings.local_budget_bytes * 0.8,
            )
            self.upload_window.update(
                self.snapshot,
                recent_errors=self._errors_in_last_minute(
                    self.recent_upload_errors
                ),
                destination_healthy=self._destination_ready(),
                demand_present=upload_demand,
                throughput=self._stage_rate("upload") + self._stage_rate("stream"),
                active_count=len(self.upload_tasks) + streams,
            )
            (self.settings.data_dir / "resource-heartbeat").touch()
            try:
                from tg2cloud.monitoring.readiness import publish
                publish(self, counts, used_local_bytes=usage.used_bytes)
            except Exception:  # noqa: BLE001 - optional diagnostics must not change scheduling decisions
                # A diagnostic export must never change scheduling decisions.
                if not getattr(self, "_readiness_warning", False):
                    self.log.warning("业务就绪观察记录暂不可用；不影响原调度逻辑")
                self._readiness_warning = True
            else:
                self._readiness_warning = False
        except Exception:
            self.snapshot = None
            self.log.exception("资源控制循环异常")
        await asyncio.sleep(self.settings.control_interval)


async def _scheduler_loop(self) -> None:
    while not self._stop.is_set():
        try:
            # Drain retained files first; streaming also consumes upload slots.
            await self._start_uploads()
            await self._start_downloads()
            (self.settings.data_dir / "heartbeat").touch()
        except Exception:
            self.log.exception("调度循环异常")
        await asyncio.sleep(1)


def _queued_batches(self, states: tuple[str, ...]):
    after_id = 0
    while True:
        batch = self.db.list_states(
            states,
            limit=200,
            ready_only=True,
            after_id=after_id,
        )
        if not batch:
            return
        # A bounded listener backlog must not jump ahead of manual transfers
        # in the same existing keyset page. Preserve the original cursor.
        after_id = int(batch[-1]["id"])
        yield sorted(batch, key=lambda task: (task.get("read_identity", "bot") != "bot", task["id"]))


async def _start_downloads(self) -> None:
    if not self.destination_healthy or not self._sample_fresh() or not self._destination_ready():
        self._resource_pause_reason = "等待目的端检查或资源采样就绪；未开始下载"
        return
    if self.db.is_paused():
        self._resource_pause_reason = "调度已暂停；恢复后继续处理排队任务"
        return
    if self.snapshot.memory_available < self.settings.memory_hard_min_bytes:
        self._resource_pause_reason = "可用内存低于下载保护门槛；等待内存恢复"
        return
    if self.snapshot.filesystems and any(free <= self.settings.min_free_disk_bytes
                                        for _, free in self.snapshot.filesystems):
        self._resource_pause_reason = "暂存/数据库/日志/配置所在文件系统触及安全线；暂停新下载"
        return
    self._resource_pause_reason = ""
    available_slots = self.download_window.value - len(self.download_tasks)
    listener_active = None
    retained_usage_fn = getattr(self.db, "retained_failure_usage", None)
    if available_slots <= 0:
        self._resource_pause_reason = "等待下载并发窗口；请查看内存、目的端与活动任务"
        return
    for batch in self._queued_batches(("queued",)):
        await asyncio.sleep(0)
        if not self._sample_fresh() or not self._destination_ready() or self.db.is_paused():
            return
        # A page has no awaits. Refresh after yielding or admitting a new download.
        stream_slot_open = None
        retained_used_bytes: int | None = None
        for task in batch:
            if available_slots <= 0:
                return
            task_id = int(task["id"])
            if task_id in self.download_tasks:
                continue
            if task.get("read_identity", "bot") != "bot":
                from tg2cloud.listening.account import state as listener_state
                listener = getattr(self, "listener", None)
                account_state = listener_state(self.db)
                if (listener is None or listener.client is None or not account_state["enabled"]
                        or account_state.get("cooldown_until", 0) > time.time()):
                    self.db.set_wait_reason(task_id, "等待监听账号授权、连接或冷却结束；手动任务继续调度", states=("queued",))
                    continue
                backoff = getattr(listener, "download_backoff", None)
                if backoff is not None:
                    allowed = backoff.allowed(self.download_window.value)
                    if allowed < self.download_window.value:
                        if listener_active is None:
                            listener_active = sum(
                                (self.db.get(active_id) or {}).get("read_identity", "bot") != "bot"
                                for active_id in self.download_tasks
                            )
                        if listener_active >= allowed:
                            self.db.set_wait_reason(task_id, "监听下载限速，等待并发名额恢复；手动任务继续调度", states=("queued",))
                            continue
            explicit_stream = requires_stream(task, self.settings.local_budget_bytes)
            if stream_slot_open is None:
                upload_window = getattr(self, "upload_window", None)
                stream_slot_open = (
                    upload_window is None
                    or len(self.upload_tasks) + self._stream_count() < upload_window.value
                )
            if explicit_stream and not stream_slot_open:
                self.db.set_wait_reason(task_id, STREAM_WINDOW_WAIT, states=("queued",))
                continue
            reserve_kwargs: dict[str, object] = {}
            if not stream_slot_open:
                reserve_kwargs["stream_slot_available"] = False
            if not explicit_stream and callable(retained_usage_fn):
                if retained_used_bytes is None:
                    retained_used_bytes, _ = retained_usage_fn(
                        download_dir=self.settings.download_dir
                    )
                reserve_kwargs["retained_used_bytes"] = retained_used_bytes
            reserved, reason = self.db.reserve(
                task_id,
                budget_bytes=self.settings.local_budget_bytes,
                current_free_bytes=min(self.snapshot.disk_free, shutil.disk_usage(self.settings.download_dir).free),
                minimum_free_bytes=self.settings.min_free_disk_bytes,
                download_dir=self.settings.download_dir,
                **reserve_kwargs,
            )
            if not reserved:
                self.log.debug("任务 #%s 暂不放行：%s", task_id, reason)
                continue
            async_task = asyncio.create_task(
                self._download_one(task_id), name=f"download-{task_id}"
            )
            self.download_tasks[task_id] = async_task
            stream_slot_open = None
            if listener_active is not None and task.get("read_identity", "bot") != "bot":
                listener_active += 1
            async_task.add_done_callback(
                lambda done, tid=task_id: _download_finished(self, tid, done)
            )
            available_slots -= 1


def _download_finished(self, task_id, done):
    if self.download_tasks.get(task_id) is done:
        self.download_tasks.pop(task_id)
        if task_id not in self.upload_tasks:
            self._progress.pop(task_id, None)


async def _start_uploads(self) -> None:
    if not self.destination_healthy or not self._sample_fresh() or not self._destination_ready():
        return
    available_slots = self.upload_window.value - len(self.upload_tasks) - self._stream_count()
    if available_slots <= 0:
        return
    states = ("cleanup_pending",) if self.db.is_paused() else ("cleanup_pending", "waiting_upload", "downloaded")
    for batch in self._queued_batches(states):
        await asyncio.sleep(0)
        if not self._sample_fresh() or not self._destination_ready():
            return
        for task in batch:
            if available_slots <= 0:
                return
            task_id = int(task["id"])
            current = self.db.get(task_id)
            if not current or current.get("cancel_requested") or needs_review(current) or current["state"] not in states:
                continue
            if self.db.is_paused() and task["state"] != "cleanup_pending":
                continue
            if task_id in self.upload_tasks or task_id in self.download_tasks:
                continue
            admit = getattr(self.db, "admit_upload", None)
            if admit and not admit(task_id):
                self.db.set_wait_reason(task_id, "等待个人并发额度", states=("waiting_upload", "downloaded"))
                continue
            async_task = asyncio.create_task(
                self._upload_one(task_id), name=f"upload-{task_id}"
            )
            self.upload_tasks[task_id] = async_task
            async_task.add_done_callback(
                lambda _, tid=task_id: self.upload_tasks.pop(tid, None)
            )
            async_task.add_done_callback(lambda _, tid=task_id: self._progress.pop(tid, None))
            available_slots -= 1
