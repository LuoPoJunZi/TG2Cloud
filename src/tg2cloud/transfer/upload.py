from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from tg2cloud.domain.actors import task_actor
from tg2cloud.domain.errors import (
    STAGING_PATTERN,
    RemoteReviewRequired,
    StagingReview,
    failure_kind,
    needs_review,
    safe_failure,
)
from tg2cloud.domain.naming import (
    safe_file_name,
)
from tg2cloud.domain.states import FAILED_STATES
from tg2cloud.storage.policies import policy_for
from tg2cloud.storage.rclone import MoveUncertainError
from tg2cloud.transfer.recovery import _owned_unprotected_staging


async def _reconcile_uncommitted_remote(service, task_id: int, *, stream: bool = False) -> dict[str, Any]:
    """Reconcile an unmaterialized reserved final path before entering failure."""
    current = service.db.get(task_id)
    if not current or needs_review(current):
        return {}
    if current.get("failure_kind") in {"authentication", "permission", "rate_limited"}:
        return {}
    final_path = str(current.get("remote_final_path") or "")
    legacy_path = str(current.get("remote_path") or "")
    target = final_path or (
        legacy_path
        if legacy_path and not STAGING_PATTERN.fullmatch(legacy_path.rsplit("/", 1)[-1])
        else ""
    )
    if not target:
        return {}
    try:
        exists = await service.rclone.exists(target)
    except Exception:  # noqa: BLE001 - preserve target when remote state cannot be verified
        return {}
    if not exists:
        return {"remote_path": None, "remote_final_path": None}
    if stream:
        return {}
    return {
        "failure_kind": "remote_conflict",
        "error": safe_failure(RemoteReviewRequired("远端预留正式路径已存在文件；保留现场等待核对")),
        "wait_reason": "已停止自动重试；请核对远端文件",
    }


async def _choose_remote_final(self, file_name: str, task_id: int) -> str:
    from tg2cloud.domain.classification import check_scope, safe_directory
    task = self.db.get(task_id) or {}
    check_scope(task, self.settings)
    directory = safe_directory(task.get("target_directory", ""))
    if directory:
        await self.rclone.ensure_directory(directory)
    def in_directory(name):
        return directory + "/" + name if directory else name
    def claimed(path: str) -> bool:
        check = getattr(getattr(self, "db", None), "remote_claimed", None)
        return bool(check and check(path, task_id))

    if not claimed(in_directory(file_name)) and not await self.rclone.exists(in_directory(file_name)):
        return in_directory(file_name)
    path = Path(file_name)
    candidate = in_directory(f"{path.stem} (task-{task_id}){path.suffix}")
    suffix = 2
    while claimed(candidate) or await self.rclone.exists(candidate):
        candidate = in_directory(f"{path.stem} (task-{task_id}-{suffix}){path.suffix}")
        suffix += 1
    return candidate


async def _select_staging_temp(
    service: Any,
    task_id: int,
    base_temp: str,
    safe_name: str,
    recorded_temp: str,
    *,
    stream: bool = False,
) -> str:
    if policy_for(service.settings).direct_final:
        return base_temp
    recorded_exists = bool(recorded_temp) and (stream or await service.rclone.exists(recorded_temp))
    prefix = (
        base_temp[: -len(safe_name)]
        if base_temp.startswith(f".uploading-{task_id}-") and base_temp.endswith(safe_name)
        else f".uploading-{task_id}-"
    )
    candidates = (base_temp, *(f"{prefix}u{idx}-{safe_name}" for idx in range(2, 34)))
    for candidate in candidates:
        if recorded_exists and candidate == recorded_temp:
            continue
        if not _owned_unprotected_staging(service, task_id, candidate):
            continue
        if not await service.rclone.exists(candidate):
            return candidate
    raise RemoteReviewRequired("远端同名暂存文件过多；保留现场等待核对")


async def _written_size(service, path: str, expected: int, *, final: bool = False) -> int:
    """Only replay metadata reads after a successful write, never PUT/MOVE."""
    size = await service.rclone.remote_size(path)
    if policy_for(service.settings).direct_final:
        return size
    for delay in (2, 5, 10):
        if size == expected:
            return size
        if not 0 <= size < expected:
            break
        await asyncio.sleep(delay)
        size = await service.rclone.remote_size(path)
    if size != expected:
        raise StagingReview("final" if final else "staging")
    return size


async def _hold_transfer_failure(self, task_id: int, exc: Exception, *, stream: bool = False) -> bool:
    kind = failure_kind(exc)
    if kind not in {"remote_conflict", "authentication", "permission", "rate_limited"}:
        return False
    self.db.transition(
        task_id, "download_failed" if stream else "upload_failed_retained",
        error=safe_failure(exc), failure_kind=kind,
        verification_method=None, verified_at=None,
        wait_reason="已停止自动重试；请查看任务详情选择恢复操作", next_retry_at=0,
    )
    await self._notify(f"⚠️ 任务 #{task_id} 需要处理\n{safe_failure(exc)}\n使用 /task {task_id} 查看详情。")
    return True


def _local_identity(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _log_cleanup_failure(service, task_id: int, exc: OSError) -> None:
    # OSError text can include the full local path.
    service.log.warning(
        "任务 #%s 的本地副本清理失败：%s (errno=%s)", task_id, type(exc).__name__, exc.errno
    )


async def _complete_cloud_receive(
    self,
    task_id: int,
    task: dict[str, Any],
    local_path: Path | None,
    final_remote: str,
) -> None:
    current = self.db.get(task_id) or task
    temp = str(current.get("remote_temp_path") or "")
    if temp and temp != final_remote and await self.rclone.exists(temp):
        if (not _owned_unprotected_staging(self, task_id, temp)
                or await self.rclone.remote_size(temp) != int(task["file_size"])):
            raise RemoteReviewRequired("改名后仍有状态异常的暂存文件")
        await self.rclone.remove(temp)
        if await self.rclone.exists(temp):
            raise RuntimeError("改名后临时文件仍存在；保留本地副本等待安全清理")
    if local_path is not None and "_upload_identity" in task:
        identity = _local_identity(local_path)
        if identity is not None and (
            identity != task["_upload_identity"] or identity[2] != task["file_size"]
            or self.db.local_path_shared(str(local_path), task_id)
        ):
            self.db.transition(task_id, "verification_failed_retained", failure_kind="remote_conflict",
                               error="REMOTE_REVIEW: 远端文件归属待核对；保留本地与远端文件",
                               wait_reason="上传期间本地文件发生变化，未删除，请核对本地与远端副本",
                               verification_method=None, verified_at=None)
            return
    # Persist the verified remote result before deleting the local copy.
    # A restart between these operations can then resume cleanup without
    # re-uploading or creating a duplicate remote file.
    self.db.transition(
        task_id,
        "cleanup_pending",
        remote_path=final_remote,
        remote_final_path=final_remote,
        remote_temp_path=None,
        uploaded_bytes=int(task["file_size"]),
        verification_method="size", verified_at=time.time(), failure_kind=None,
        error=None,
        wait_reason="远端文件已校验，正在清理 VPS 本地副本",
        next_retry_at=0,
    )
    if local_path is not None:
        try:
            local_path.unlink(missing_ok=True)
        except OSError as exc:
            self.db.update(
                task_id,
                error="远端已接收，但 VPS 本地文件暂时无法清理",
                wait_reason="远端已接收；等待自动重试清理 VPS 本地副本",
                next_retry_at=time.time() + 60,
            )
            _log_cleanup_failure(self, task_id, exc)
            return
    self.db.transition(
        task_id,
        "completed",
        local_path=None,
        error=None,
        wait_reason=None,
        next_retry_at=0,
    )
    await self._notify(
        f"✅ Bot 传输已完成，{self.destination_label} 已接收\n"
        f"任务：#{task_id}\n"
        f"文件：{task['file_name']}\n"
        f"{self.destination_label} 路径：{final_remote}\n"
        "WebDAV 远端大小已经复验，本地临时文件已经清理。"
    )


@task_actor
async def _upload_one(self, task_id: int) -> None:
    try:
        await _execute_upload_one(self, task_id)
    finally:
        release = getattr(self.db, "release_upload_slot", None)
        if callable(release):
            release(task_id)


async def _execute_upload_one(self, task_id: int) -> None:
    task = self.db.get(task_id)
    if not task or task.get("cancel_requested") or task.get("state") in {"completed", "confirmed", "cancelled"}:
        return
    if task.get("state") == "waiting_upload" and task.get("next_retry_at", 0) > time.time():
        return
    from tg2cloud.domain.classification import check_scope
    from tg2cloud.domain.states import can_transition
    try:
        check_scope(task, self.settings)
    except ValueError:
        # In particular, never re-check a cleanup_pending file in a different
        # base directory and then delete the only retained local copy.
        failed = "verification_failed_retained" if can_transition(task["state"], "verification_failed_retained") else "download_failed"
        self.db.transition(task_id, failed, failure_kind="remote_conflict",
                           error="任务接收后 WebDAV 基础目录变化；保留文件并停止自动恢复，请核对配置",
                           wait_reason="需要人工核对原任务目标目录", verification_method=None, verified_at=None)
        return
    local_path = Path(task["local_path"]) if task.get("local_path") else None
    if local_path and (self.settings.download_dir.is_symlink() or local_path.is_symlink()
                       or local_path.parent.resolve() != self.settings.download_dir.resolve()
                       or self.db.local_path_shared(str(local_path), task_id)):
        failed = "verification_failed_retained" if task["state"] == "cleanup_pending" else "upload_failed_retained"
        if not can_transition(task["state"], failed):
            failed = "download_failed"
        self.db.transition(task_id, failed, failure_kind="remote_conflict",
                           error="REMOTE_REVIEW: 远端文件归属待核对；保留本地与远端文件",
                           wait_reason="本地副本位置异常或被其他任务引用，请核对下载目录",
                           verification_method=None, verified_at=None)
        return
    if local_path:
        task["_upload_identity"] = _local_identity(local_path)
    if (task.get("state") == "waiting_upload" and task.get("next_retry_at")
            and task.get("failure_kind") in {"server", "network"}
            and not self.db.deferred_upload_matches(task_id, task.get("_upload_identity"))):
        await self._hold_transfer_failure(task_id, RemoteReviewRequired("网关等待期间本地文件已变化"))
        return
    if task.get("state") == "downloaded":
        self.db.transition(task_id, "waiting_upload")
        identity = task.get("_upload_identity")
        task = self.db.get(task_id) or task
        if identity is not None:
            task["_upload_identity"] = identity
    if task.get("state") == "cleanup_pending":
        recorded_remote = str(task.get("remote_path") or "")
        try:
            present = recorded_remote and await self.rclone.exists(recorded_remote)
            if present and await self.rclone.remote_size(recorded_remote) != int(task["file_size"]):
                self.db.transition(
                    task_id, "verification_failed_retained",
                    error=safe_failure(RemoteReviewRequired("changed after verification")),
                    failure_kind="remote_conflict", verification_method=None, verified_at=None,
                    wait_reason=None,
                )
                return
            if present:
                await self._complete_cloud_receive(
                    task_id, task, local_path, recorded_remote
                )
                return
        except Exception as exc:  # noqa: BLE001 - retry external I/O
            self.db.update(
                task_id,
                error="检查已接收的远端文件失败：" + safe_failure(exc),
                verification_method=None, verified_at=None,
                wait_reason=(
                    f"等待 {self.destination_label} 恢复后继续本地清理"
                ),
                next_retry_at=time.time() + 60,
            )
            return
        if local_path is None or not local_path.is_file():
            if task.get("transfer_mode") == "stream":
                self.db.transition(
                    task_id,
                    "queued",
                    local_path=None,
                    downloaded_bytes=0,
                    uploaded_bytes=0,
                    verification_method=None, verified_at=None,
                    wait_reason=(
                        "流式任务的远端文件无法确认，已自动重新排队"
                    ),
                    next_retry_at=0,
                )
                return
            self.db.transition(
                task_id,
                "verification_failed_retained",
                local_path=None,
                error="远端正式文件和 VPS 本地副本都无法确认，已停止自动操作",
                failure_kind="remote_conflict", verification_method=None, verified_at=None,
                wait_reason=None,
            )
            return
        self.db.transition(
            task_id,
            "waiting_upload",
            remote_path=None,
            remote_final_path=None,
            error="远端正式文件不存在，保留本地副本并重新上传",
            verification_method=None, verified_at=None,
            wait_reason=None,
            next_retry_at=0,
        )
        task = (self.db.get(task_id) or task) | {"_upload_identity": task["_upload_identity"]}
    staging_resume = getattr(self.db, "staging_resume", None)
    if (task.get("remote_temp_path") and callable(staging_resume) and staging_resume(task_id)
            and (not self._local_complete(task) or self.settings.storage_backend != "clouddrive2")):
        await self._hold_transfer_failure(task_id, RemoteReviewRequired("暂存复验条件已变化"))
        return
    if local_path is None or not local_path.is_file():
        self.db.transition(
            task_id,
            "queued",
            local_path=None,
            downloaded_bytes=0,
            download_retries=0,
            upload_retries=0,
            error="数据库记录的本地完整文件不存在",
            wait_reason="本地文件不存在，已自动重新排队下载",
            next_retry_at=0,
        )
        return
    actual_local_size = local_path.stat().st_size
    if _local_identity(local_path) != task["_upload_identity"]:
        await self._hold_transfer_failure(task_id, RemoteReviewRequired("本地副本已替换"))
        return
    if actual_local_size != int(task["file_size"]):
        error = (
            f"本地文件大小错误：{actual_local_size} != {task['file_size']}"
        )
        try:
            local_path.unlink()
        except OSError as exc:
            self.db.transition(
                task_id,
                "verification_failed_retained",
                error=f"{error}；且无法清理本地文件",
            )
            _log_cleanup_failure(self, task_id, exc)
            return
        self.db.transition(
            task_id,
            "queued",
            local_path=None,
            downloaded_bytes=0,
            download_retries=0,
            upload_retries=0,
            error=error,
            wait_reason="本地文件不完整，已自动重新排队下载",
            next_retry_at=0,
        )
        await self._notify(
            f"⚠️ 本地文件校验失败，已自动重新下载\n任务：#{task_id}"
        )
        return
    safe_name = safe_file_name(task["file_name"], f"task-{task_id}.bin")
    remote_temp = self.db.staging_name(task_id, safe_name)
    try:
        for attempt in range(
            int(task["upload_retries"]), self.settings.max_retries
        ):
            if not (task.get("next_retry_at") and task.get("state") == "waiting_upload"
                    and attempt == task["upload_retries"]):
                self.db.update(task_id, upload_retries=attempt, error=None, wait_reason=None)
            try:
                if _local_identity(local_path) != task["_upload_identity"]:
                    raise RemoteReviewRequired("本地副本发生变化")
                if await self._resume_remote(task_id, task, local_path, safe_name):
                    return
                current = self.db.get(task_id) or task
                legacy = str(current.get("remote_path") or "")
                recorded_temp = str(
                    current.get("remote_temp_path")
                    or (legacy if legacy.startswith(".uploading-") else "")
                )
                candidate_temp = await _select_staging_temp(
                    self, task_id, remote_temp, safe_name, recorded_temp,
                )
                remote_write = await self._begin_remote_write(
                    task_id, task, safe_name, "uploading", candidate_temp,
                    next_retry_at=0, failure_kind=None, error=None, wait_reason=None,
                )
                self._record_progress(task_id, "upload", 0, reset=True)

                # Per-attempt cache only: persist the first observation, every
                # byte change (including restart/reset), and keep speed samples live.
                last_persisted = None

                def progress(count: int, speed: float | None) -> None:
                    nonlocal last_persisted
                    uploaded = min(count, int(task["file_size"]))
                    if uploaded != last_persisted:
                        self.db.update(task_id, uploaded_bytes=uploaded)
                        last_persisted = uploaded
                    self._record_progress(task_id, "upload", count, speed)

                await self.rclone.upload(local_path, remote_write, progress=progress)
                self.db.transition(task_id, "verifying")
                remote_size = await _written_size(self, remote_write, int(task["file_size"]))
                if remote_size != int(task["file_size"]):
                    raise RemoteReviewRequired(
                        f"远端大小错误：{remote_size} != {task['file_size']}"
                    )
                await self._finalize_stream_remote(
                    task_id, task, remote_write, safe_name, local_path
                )
                return
            except asyncio.CancelledError:
                raise
            except MoveUncertainError as exc:
                self.db.transition(
                    task_id, "upload_failed_retained", error=safe_failure(exc), failure_kind="remote_conflict",
                    verification_method=None, verified_at=None,
                    wait_reason="OpenList 改名结果未确认；保留本地和远端文件",
                )
                await self._notify(
                    f"❌ OpenList 改名结果未确认，任务 #{task_id} 已停止自动重试。"
                    "本地文件已保留，请先核对远端临时文件与目标文件。"
                )
                return
            except Exception as exc:  # noqa: BLE001 - retry external I/O
                if await self._hold_transfer_failure(task_id, exc):
                    return
                self.recent_upload_errors.append(time.time())
                current = self.db.get(task_id) or task
                if (current.get("state") == "waiting_upload"
                        and not any(current.get(k) for k in ("remote_path", "remote_temp_path", "remote_final_path"))
                        and failure_kind(exc) in {"network", "server"} and isinstance(exc, (RuntimeError, OSError))
                        and not isinstance(exc, PermissionError) and attempt + 1 < self.settings.max_retries):
                    # Only the read-only preflight failed. No remote write has been reserved.
                    delay = min(900, 60 * 3 ** min(attempt, 3))
                    self.db.transition(task_id, "waiting_upload", upload_retries=attempt + 1,
                                       deferred_identity=task["_upload_identity"],
                                       next_retry_at=time.time() + delay, failure_kind=failure_kind(exc),
                                       error=safe_failure(exc), wait_reason="上传前检查失败，等待网关恢复")
                    self.log.warning("任务 #%s 上传前检查失败，%s 秒后待网关就绪再试：%s",
                                     task_id, delay, safe_failure(exc))
                    return
                self.log.warning(
                    "任务 #%s 上传第 %s 次失败：%s", task_id, attempt + 1, safe_failure(exc)
                )
                self.db.update(
                    task_id,
                    upload_retries=attempt + 1,
                    error=safe_failure(exc), failure_kind=failure_kind(exc),
                )
                if attempt + 1 < self.settings.max_retries:
                    await asyncio.sleep(min(120, 3 ** (attempt + 1)))
        extra = await _reconcile_uncommitted_remote(self, task_id)
        current = self.db.get(task_id) or task
        staging_resume = getattr(self.db, "staging_resume", None)
        if (not extra.get("failure_kind") and current.get("remote_temp_path")
                and callable(staging_resume) and staging_resume(task_id)):
            extra = {
                **extra,
                "failure_kind": "remote_conflict",
                "error": safe_failure(RemoteReviewRequired("续传暂存重试次数已用完；保留现场等待核对")),
                "wait_reason": "已停止自动重试；请核对远端暂存或换名重传",
            }
        failed_state = "upload_failed_retained" if can_transition(current["state"], "upload_failed_retained") else "download_failed"
        self.db.transition(
            task_id,
            failed_state,
            error=extra.pop("error", current.get("error") or "上传重试次数已经用完；本地完整文件已保留"),
            next_retry_at=0,
            **extra,
        )
        await self._notify(
            f"❌ 上传失败但本地文件已保留\n任务：#{task_id}\n"
            f"修复 {self.destination_label} 后使用 /retry 重试。"
        )
    except asyncio.CancelledError:
        current = self.db.get(task_id)
        if current and current["state"] not in {
            "cancelled",
            "cleanup_pending",
            "completed",
            "confirmed",
            "queued",
            "waiting_upload",
            *FAILED_STATES,
        }:
            self.db.transition(task_id, "waiting_upload")
        raise
    except Exception as exc:
        self.log.exception("任务 #%s 上传发生未处理异常", task_id)
        current = self.db.get(task_id) or task
        failed_state = "upload_failed_retained" if can_transition(current["state"], "upload_failed_retained") else "download_failed"
        extra: dict[str, Any] = {}
        staging_resume = getattr(self.db, "staging_resume", None)
        if current.get("remote_temp_path") and callable(staging_resume) and staging_resume(task_id):
            extra = {
                "failure_kind": "remote_conflict",
                "error": safe_failure(RemoteReviewRequired("续传暂存发生异常；保留现场等待核对")),
                "wait_reason": "已停止自动重试；请核对远端暂存或换名重传",
            }
        self.db.transition(
            task_id,
            failed_state,
            error=extra.pop("error", safe_failure(exc)),
            **extra,
        )
