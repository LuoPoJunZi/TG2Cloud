from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from tg2cloud.domain.actors import task_actor
from tg2cloud.domain.errors import (
    DownloadStalledError,
    RemoteReviewRequired,
    StagingReview,
    failure_kind,
    safe_failure,
)
from tg2cloud.domain.naming import (
    safe_file_name,
)
from tg2cloud.domain.states import FAILED_STATES
from tg2cloud.storage.policies import policy_for
from tg2cloud.storage.rclone import MoveUncertainError
from tg2cloud.transfer.upload import (
    _reconcile_uncommitted_remote,
    _select_staging_temp,
    _written_size,
)
from tg2cloud.transfer.watchdog import DownloadGuard, retry_sleep


async def _finalize_stream_remote(
    self,
    task_id: int,
    task: dict[str, Any],
    remote_path: str,
    safe_name: str,
    local_path: Path | None = None,
) -> None:
    final_remote = remote_path
    move_completed = False
    if not policy_for(self.settings).direct_final and remote_path.startswith(".uploading-"):
        async with self._finalize_lock:
            from tg2cloud.transfer.recovery import _owned_unprotected_staging
            current = self.db.get(task_id) or task
            if not _owned_unprotected_staging(self, task_id, remote_path):
                raise RemoteReviewRequired("暂存路径归属变化")
            final_remote = str(current.get("remote_final_path") or "")
            if not final_remote:
                final_remote = await self._choose_remote_final(safe_name, task_id)
            elif self.db.remote_claimed(final_remote, task_id) or await self.rclone.exists(final_remote):
                raise RemoteReviewRequired("预留正式路径已经存在；保留数据，等待复核")
            self.db.transition(
                task_id,
                "finalizing",
                remote_path=final_remote,
                remote_temp_path=remote_path,
                remote_final_path=final_remote,
            )
            await self.rclone.move(remote_path, final_remote)
            move_completed = True
    try:
        final_size = (await _written_size(self, final_remote, int(task["file_size"]), final=True)
                      if move_completed else await self.rclone.remote_size(final_remote))
    except Exception as exc:
        if move_completed and policy_for(self.settings).direct_final:
            raise MoveUncertainError(
                "MOVE_UNCERTAIN: OpenList 改名后的目标文件暂时无法复验；"
                "已停止自动重试并保留文件供核对。"
            ) from exc
        raise
    if final_size != int(task["file_size"]):
        if move_completed and policy_for(self.settings).direct_final:
            raise MoveUncertainError(
                "MOVE_UNCERTAIN: OpenList 改名后的目标文件大小不符；"
                "已停止自动重试并保留文件供核对。"
            )
        raise RemoteReviewRequired(
            f"流式改名后远端大小错误：{final_size} != {task['file_size']}"
        )
    await self._complete_cloud_receive(
        task_id, task, local_path, final_remote
    )


async def _begin_remote_write(
    self,
    task_id: int,
    task: dict[str, Any],
    safe_name: str,
    state: str,
    remote_temp: str,
    **fields: Any,
) -> str:
    return await policy_for(self.settings).begin(
        self, task_id, task, safe_name, state, remote_temp, **fields,
    )




@task_actor
async def _stream_one(self, task_id: int) -> None:
    task = self.db.get(task_id)
    if not task:
        return
    safe_name = safe_file_name(task["file_name"], f"task-{task_id}.bin")
    remote_temp = self.db.staging_name(task_id, safe_name)
    stream = None
    last_failure = None
    try:
        from tg2cloud.listening.service import ListenerReadError, task_source
        source = task_source(self, task)
        attempts = int(task["download_retries"])
        deferred = (min(attempts, self.db.listener_deferrals(task_id))
                    if attempts and task.get("read_identity", "bot") != "bot" else 0)
        for attempt in range(attempts, self.settings.max_retries + deferred):
            try:
                if await self._resume_remote(task_id, task, None, safe_name):
                    return
                guard = DownloadGuard(self, task_id)
                message = await guard.run(source.get_messages(
                    int(task["chat_id"]), ids=int(task["message_id"])
                ))
                if not message or not message.media:
                    raise RuntimeError("Telegram 消息或文件已经不可访问")
                current = self.db.get(task_id) or task
                recorded = str(current.get("remote_temp_path") or "")
                candidate = await _select_staging_temp(self, task_id, remote_temp, safe_name, recorded, stream=True)
                remote_write = await self._begin_remote_write(
                    task_id, task, safe_name, "streaming", candidate,
                    transfer_mode="stream",
                    local_path=None,
                    downloaded_bytes=0,
                    uploaded_bytes=0,
                    download_retries=attempt,
                    error=None,
                    wait_reason=None,
                )
                stream = await self.rclone.open_upload_stream(
                    remote_write, int(task["file_size"])
                )
                last_progress_at = 0.0
                guard = DownloadGuard(self, task_id)

                def progress(received: int, total: int, *, guard=guard) -> None:
                    nonlocal last_progress_at
                    guard.advance(received)
                    now = time.monotonic()
                    if now - last_progress_at >= 1 or received >= total:
                        self.db.update(
                            task_id,
                            downloaded_bytes=int(received),
                            uploaded_bytes=int(received),
                        )
                        self._record_progress(task_id, "stream", int(received))
                        last_progress_at = now

                self._record_progress(task_id, "stream", 0, reset=True)
                await guard.run(source.download_media(
                    message,
                    file=guard.stream(stream),
                    progress_callback=progress,
                ))
                streamed_size = stream.tell()
                if streamed_size != int(task["file_size"]):
                    raise RuntimeError(
                        f"流式读取大小错误：{streamed_size} "
                        f"!= {task['file_size']}"
                    )
                await stream.finish()
                self.db.transition(task_id, "verifying")
                remote_size = await _written_size(self, remote_write, int(task["file_size"]))
                if remote_size != int(task["file_size"]):
                    raise RemoteReviewRequired(
                        f"流式远端大小错误：{remote_size} "
                        f"!= {task['file_size']}"
                    )
                await self._finalize_stream_remote(
                    task_id, task, remote_write, safe_name
                )
                return
            except asyncio.CancelledError:
                raise
            except ListenerReadError as exc:
                if stream is not None:
                    await stream.abort()
                current = self.db.get(task_id)
                if not current or current["cancel_requested"] or current["state"] not in {"reserved", "streaming"}:
                    return
                self.db.transition(task_id, "download_failed", local_path=None,
                                   error=str(exc), failure_kind=exc.failure_kind)
                if exc.failure_kind == "rate_limited":
                    await self._notify(f"⏳ 任务 #{task_id}：{exc}；流式远端现场已保留，请在冷却后核对恢复。")
                else:
                    await self._notify(f"⚠️ 任务 #{task_id} 未能读取监听附件：{exc}；已有远端现场保留供核对。")
                return
            except MoveUncertainError as exc:
                if stream is not None:
                    await stream.abort()
                self.db.transition(
                    task_id, "download_failed", error=safe_failure(exc), failure_kind="remote_conflict",
                    verification_method=None, verified_at=None,
                    wait_reason="OpenList 改名结果未确认；停止自动重试并保留远端现场",
                )
                await self._notify(
                    f"❌ OpenList 改名结果未确认，任务 #{task_id} 已停止自动重试。"
                    "请先核对远端临时文件与目标文件。"
                )
                return
            except Exception as exc:  # noqa: BLE001 - retry external I/O
                if stream is not None:
                    await stream.abort()
                    stream = None
                if (isinstance(exc, RemoteReviewRequired) and last_failure and not isinstance(exc, StagingReview)
                        and not policy_for(self.settings).direct_final):
                    exc = StagingReview("stall" if last_failure == str(DownloadStalledError()) else "interrupted")
                if await self._hold_transfer_failure(task_id, exc, stream=True):
                    return
                # Unknown remote results are reconciled on the next attempt;
                # never discard a possibly recoverable staging object here.
                self.recent_download_errors.append(time.time())
                self.recent_upload_errors.append(time.time())
                self.log.warning(
                    "任务 #%s 流式传输第 %s 次失败：%s",
                    task_id,
                    attempt + 1,
                    safe_failure(exc),
                )
                last_failure = last_failure or safe_failure(exc)
                self.db.update(
                    task_id,
                    download_retries=attempt + 1,
                    error=safe_failure(exc), failure_kind=failure_kind(exc),
                )
                network_attempt = attempt + 1 - deferred
                if network_attempt < self.settings.max_retries:
                    await retry_sleep(self, task_id, min(120, 3 ** network_attempt))
        current = self.db.get(task_id) or task
        retained_remote = str(current.get("remote_path") or "")
        extra = await _reconcile_uncommitted_remote(self, task_id, stream=True)
        staging_resume = getattr(self.db, "staging_resume", None)
        if (not extra.get("failure_kind") and current.get("remote_temp_path")
                and callable(staging_resume) and staging_resume(task_id)):
            extra = {
                **extra,
                "failure_kind": "remote_conflict",
                "error": safe_failure(RemoteReviewRequired("续传暂存重试次数已用完；保留现场等待核对")),
                "wait_reason": "已停止自动重试；请核对远端暂存或换名重传",
            }
        default_error = (
            "流式传输重试次数已经用完"
            + ("；" + last_failure if last_failure else "")
            + "；使用 /retry 可重新开始"
        )
        self.db.transition(
            task_id,
            "download_failed",
            local_path=None,
            remote_path=extra.pop("remote_path", retained_remote or None),
            error=extra.pop("error", default_error),
            wait_reason=extra.pop("wait_reason", None),
            **extra,
        )
        await self._notify(
            f"❌ 流式传输失败\n任务：#{task_id}\n"
            "大文件不会占用本地任务额度，可使用 /retry 重新开始。"
        )
    except asyncio.CancelledError:
        if stream is not None:
            await stream.abort()
        current = self.db.get(task_id)
        recorded_remote = (
            str(current.get("remote_path") or "") if current else ""
        )
        if current and current["state"] not in {
            "cancelled",
            "cleanup_pending",
            "completed",
            "confirmed",
            "queued",
            *FAILED_STATES,
        }:
            self.db.transition(
                task_id,
                "queued",
                local_path=None,
                remote_path=recorded_remote or None,
                downloaded_bytes=0,
                uploaded_bytes=0,
                wait_reason="流式任务已暂停并自动重新排队",
            )
        raise
    except Exception as exc:
        if stream is not None:
            await stream.abort()
        self.log.exception("任务 #%s 流式传输发生未处理异常", task_id)
        self.db.transition(
            task_id,
            "download_failed",
            local_path=None,
            error=safe_failure(exc),
        )
