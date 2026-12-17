from __future__ import annotations

from pathlib import Path
from typing import Any

from tg2cloud.domain.actors import current_user
from tg2cloud.domain.errors import (
    STAGING_PATTERN,
    DownloadStalledError,
    RemoteReviewRequired,
    SourceTemporaryError,
    StagingReview,
    needs_review,
)
from tg2cloud.domain.states import FAILED_STATES
from tg2cloud.persistence.retention import drop_in_progress
from tg2cloud.storage.policies import policy_for


def _owned_unprotected_staging(service: Any, task_id: int, remote_path: str) -> bool:
    match = STAGING_PATTERN.fullmatch(remote_path)
    if not match or int(match[1]) != task_id:
        return False
    protected = getattr(service.db, "protected_remote", None)
    if callable(protected) and protected(remote_path):
        return False
    claimed = getattr(service.db, "remote_claimed", None)
    return not (callable(claimed) and claimed(remote_path, task_id))


async def _resume_remote(
    self, task_id: int, task: dict[str, Any], local_path: Path | None,
    safe_name: str,
) -> bool:
    current = self.db.get(task_id) or task
    from tg2cloud.domain.classification import check_scope
    try:
        check_scope(current, self.settings)
    except ValueError as exc:
        raise RemoteReviewRequired("WebDAV 基础目录变化，需人工核对") from exc
    legacy = str(current.get("remote_path") or "")
    final = str(current.get("remote_final_path") or
                (legacy if legacy and not legacy.startswith(".uploading-") else ""))
    temp = str(current.get("remote_temp_path") or
               (legacy if legacy.startswith(".uploading-") else ""))
    if final and await self.rclone.exists(final):
        if self.db.remote_claimed(final, task_id):
            raise RemoteReviewRequired("正式路径受保护或已被其他任务占用")
        if await self.rclone.remote_size(final) != int(task["file_size"]):
            raise RemoteReviewRequired("记录的正式文件大小不符；停止覆盖并保留本地数据")
        await self._complete_cloud_receive(task_id, task, local_path, final)
        return True
    resume_only = bool(temp and self.db.staging_resume(task_id))
    if temp and await self.rclone.exists(temp):
        policy = policy_for(self.settings)
        if not policy.allow_legacy_temp_resume:
            raise RemoteReviewRequired(
                "检测到旧版 OpenList 临时文件；不会自动改名或覆盖，请先人工核对"
            )
        if not _owned_unprotected_staging(self, task_id, temp):
            raise RemoteReviewRequired("临时文件归属待核对")
        size = await self.rclone.remote_size(temp)
        if size == int(task["file_size"]):
            if current["state"] == "streaming" and current.get("error"):
                raise RemoteReviewRequired("中断后暂存等大，需确认后继续")
            await self._finalize_stream_remote(task_id, task, temp, safe_name, local_path)
            return True
        if resume_only:
            raise StagingReview("staging")
        if (
            (local_path is not None or (
                current.get("state") == "streaming" and current.get("remote_temp_path") == temp
                and current.get("error") in (str(DownloadStalledError()), *SourceTemporaryError.MESSAGES.values())
                and 0 <= size < int(task["file_size"])
            ))
            and not final
            and not policy.direct_final
        ):
            return False
        raise RemoteReviewRequired("远端临时文件不完整；保留现场，请确认换名重传")
    if resume_only:
        raise RemoteReviewRequired("待复验的临时文件已变化，停止恢复")
    return False

def _local_complete(self, task: dict[str, Any]) -> bool:
    if not task.get("local_path"):
        return False
    path = Path(task["local_path"])
    try:
        return (not self.settings.download_dir.is_symlink() and path.parent.resolve() == self.settings.download_dir.resolve()
                and not path.is_symlink() and path.is_file()
                and not path.name.endswith(".part") and path.stat().st_size == task["file_size"])
    except OSError:
        return False

def _retry_task(self, task: dict[str, Any]) -> bool:
    task_id = int(task["id"])
    if (task_id in getattr(self, "_cancelling", set())
            or task_id in self.download_tasks or task_id in self.upload_tasks):
        return False
    task = self.db.get(task_id) or task
    actor = current_user(self.settings.allowed_user_id)
    staging_resume = getattr(self.db, "staging_resume", None)
    if (task.get("sender_id") != actor or needs_review(task)
            or (task.get("remote_temp_path") and callable(staging_resume) and staging_resume(task_id))):
        return False
    state = task["state"]
    if task.get("cancel_requested"):
        if drop_in_progress(task):
            return False
        if state in FAILED_STATES:
            return self.db.requeue(
                task_id, sender_id=actor,
                expected_updated_at=task["updated_at"],
                local_complete=self._local_complete(task),
                clear_cancel=True,
            )
        # Non-failed state interrupted by cancel_requested: withdraw cancellation intent cleanly.
        self.db.update(task_id, cancel_requested=0)
        self.db.recover(self.settings.download_dir, task_id=task_id)
        task = self.db.get(task_id) or task
        state = task["state"]
    if state in FAILED_STATES:
        return self.db.requeue(
            task_id, sender_id=actor,
            expected_updated_at=task["updated_at"], local_complete=self._local_complete(task),
        )
    return state in {"queued", "waiting_upload"}
