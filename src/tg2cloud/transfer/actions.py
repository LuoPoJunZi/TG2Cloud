"""Existing guarded task operations; extracted without changing eligibility or order."""
from __future__ import annotations

import asyncio
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any, Protocol

from tg2cloud.domain.actors import current_user
from tg2cloud.domain.errors import (
    STAGING_PATTERN,
    StagingScan,
    needs_review,
    safe_failure,
)
from tg2cloud.persistence.retention import drop_in_progress

ORPHAN_CLEANUP_LIMIT = 100
FAILED_CLEANUP_LIMIT = 100
ACTION_CONFIRM_TTL_SECONDS = 5 * 60
RETAINED_FAILED_STATES = {"upload_failed_retained", "verification_failed_retained"}
TERMINAL_TASK_STATES = {"completed", "confirmed", "cancelled"}
_HEX_TOKEN_CHARS = frozenset("0123456789abcdefABCDEF")


def _matching_hex_token(expected: str, provided: str) -> bool:
    if (
        not expected
        or not provided
        or len(provided) != len(expected)
        or not provided.isascii()
        or any(ch not in _HEX_TOKEN_CHARS for ch in provided)
    ):
        return False
    return secrets.compare_digest(expected.encode("ascii"), provided.encode("ascii"))

class ReplySink(Protocol):
    async def reply(self, text: str, **kwargs) -> Any: ...

def _is_orphan_staging(self, task_id: int, remote_path: str) -> bool:
    match = STAGING_PATTERN.fullmatch(remote_path)
    if not match or int(match[1]) != task_id or self.db.protected_remote(remote_path):
        return False
    task = self.db.get(task_id)
    if task is None:
        return True
    recorded_paths = {
        str(task.get("remote_temp_path") or ""),
        str(task.get("remote_final_path") or ""),
        str(task.get("remote_path") or ""),
    }
    if remote_path in recorded_paths:
        return False
    # Any non-terminal task with the same id may be about to claim its
    # deterministic staging name. Keep it even when the path is not yet saved.
    return task["state"] in TERMINAL_TASK_STATES

async def _find_orphan_staging(self) -> list[tuple[int, str]]:
    self._last_staging_scan = StagingScan(complete=False, reason="未取得完整清单")
    inspect_staging = getattr(self.rclone, "list_staging_objects", None)
    if not callable(inspect_staging):
        raise NotImplementedError
    objects = await asyncio.wait_for(inspect_staging(), timeout=45)
    scan = objects if isinstance(objects, StagingScan) else StagingScan(objects, len(objects), len(objects))
    self._last_staging_scan = scan
    if not scan.complete:
        raise RuntimeError("扫描未完成；禁止生成或执行清理计划")
    scan.groups.clear()
    candidates = []
    for task_id, path in scan.objects:
        size = scan.sizes.get(path)
        if self._is_orphan_staging(task_id, path):
            label = "疑似遗留"
            candidates.append((task_id, path))
        elif self.db.protected_remote(path):
            label = "已保护"
        else:
            task = self.db.get(task_id)
            if not task or task["state"] not in {"download_failed", *RETAINED_FAILED_STATES}:
                label = "任务占用或待核对"
            elif size is None or path != task.get("remote_temp_path"):
                label = "失败待核对"
            elif size == task["file_size"]:
                label = "失败等大"
            elif size < task["file_size"]:
                label = "失败未传完"
            else:
                label = "失败超出预期"
        count, total, unknown = scan.groups.get(label, (0, 0, 0))
        scan.groups[label] = (count + 1, total + (size or 0), unknown + int(size is None))
    return candidates

async def _confirm_orphan_cleanup(
    self, event: ReplySink, token: str
) -> None:
    plan = getattr(self, "_orphan_cleanup_plan", None)
    if not plan or time.monotonic() > float(plan["expires_at"]):
        self._orphan_cleanup_plan = None
        await event.reply(
            "清理结果\n\n执行状态：没有执行\n"
            "失败原因：确认码不存在或已过期\n"
            "后续操作：请重新发送 /orphans clean"
        )
        return
    if not _matching_hex_token(str(plan["token"]), token):
        await event.reply(
            "清理结果\n\n执行状态：没有执行\n"
            "失败原因：清理确认码不正确\n"
            "安全处理：未删除任何内容"
        )
        return
    # Consume before any mutation so retries cannot replay a partially used plan.
    self._orphan_cleanup_plan = None
    try:
        current = set(await self._find_orphan_staging())
    except Exception as exc:  # noqa: BLE001 - fail closed on rescan
        self.log.warning("清理前重新巡检远端临时文件失败：%s", type(exc).__name__)
        await event.reply(
            "清理结果\n\n执行状态：清理中止\n"
            "失败原因：清理前重新巡检失败\n"
            "安全处理：未删除任何内容，请重新发起巡检"
        )
        return
    deleted = 0
    protected = 0
    for task_id, remote_path in plan["objects"]:
        if ((task_id, remote_path) not in current or not self._is_orphan_staging(task_id, remote_path)
                or self.db.remote_claimed(remote_path, task_id)
                or plan["sizes"].get(remote_path) != self._last_staging_scan.sizes.get(remote_path)):
            protected += 1
            continue
        try:
            await asyncio.wait_for(self.rclone.remove(remote_path), timeout=60)
            if await asyncio.wait_for(self.rclone.exists(remote_path), timeout=45):
                raise RuntimeError("远端文件删除后仍然存在")
        except Exception as exc:  # noqa: BLE001 - fail closed on remote cleanup
            self.log.warning("远端遗留临时文件清理失败：%s", type(exc).__name__)
            await event.reply(
                "清理结果\n\n"
                f"执行状态：清理在删除 {deleted} 个后停止\n"
                "失败原因：无法确认下一项已经安全删除\n"
                f"跳过数量：{protected} 个已消失或受任务保护\n"
                "后续操作：请重新执行 /orphans 巡检"
            )
            return
        deleted += 1
    await event.reply(
        "清理结果\n\n"
        "执行状态：清理完成\n"
        f"删除数量：已删除并复查 {deleted} 个遗留临时文件\n"
        f"跳过数量：跳过 {protected} 个已消失或受任务保护的文件"
    )

async def _reply_or_edit(
    service: Any, event: Any, text: str, *, buttons: Any = None, edit: bool = False,
) -> None:
    if edit:
        await service._edit_callback(event, text, buttons)
    elif buttons is not None:
        await event.reply(text, buttons=buttons)
    else:
        await event.reply(text)


async def _offer_drop_local(
    self, event: Any, task_id: int, *, edit: bool = False,
) -> None:
    from telethon import Button

    task = self.db.get(task_id)
    actor = current_user(self.settings.allowed_user_id)
    if task and task["sender_id"] != actor:
        await _reply_or_edit(
            self,
            event,
            "没有找到这个任务。",
            buttons=self._secondary_buttons(b"queue:1") if edit else None,
            edit=edit,
        )
        return
    if (
        not task
        or task["state"] not in RETAINED_FAILED_STATES
        or task.get("transfer_mode") == "stream"
        or task.get("cancel_requested")
        or (task.get("next_retry_at") or 0) > time.time()
        or self.db.retention.pinned(task_id)
        or task_id in getattr(self, "_cancelling", set())
        or task_id in self.download_tasks
        or task_id in self.upload_tasks
    ):
        text = "当前任务不支持清理。永久保留须先解除，处理中或等待重试的任务请稍后再试。"
        buttons = self._task_buttons(task) if edit else None
        await _reply_or_edit(self, event, text, buttons=buttons, edit=edit)
        return
    token = secrets.token_hex(6)
    plans = getattr(self, "_drop_local_confirmations", {})
    now = time.monotonic()
    for stale_id in [k for k, v in list(plans.items()) if float(v.get("expires", 0)) < now]:
        plans.pop(stale_id, None)
    try:
        identity = _local_snapshot(self, task)
    except OSError:
        identity = None  # An unsafe preview can never authorize a later replacement.
    plans[task_id] = {
        "token": token,
        "expires": time.monotonic() + ACTION_CONFIRM_TTL_SECONDS,
        "revision": task["updated_at"],
        "identity": identity,
        "actor": actor,
    }
    self._drop_local_confirmations = plans
    text = (
        f"确认放弃本地保留副本 · #{task_id}\n\n"
        "操作影响：仅删除 VPS 本地保留副本并将任务标为已取消，立即释放本地临时空间额度。\n"
        "安全说明：网盘上已有或待核对的远端文件将完整保留并受保护，绝不会自动删除。\n"
        f"确认命令：/cancel {task_id} local {token}\n"
        "有效时间：请在 5 分钟内确认。"
    )
    buttons = [[
        Button.inline("确认放弃本地", data=f"task:drop_local_yes:{task_id}:{token}".encode()),
        Button.inline("返回详情", data=f"task:view:{task_id}".encode()),
    ]]
    await _reply_or_edit(self, event, text, buttons=buttons, edit=edit)


def _local_snapshot(owner, task):
    base = owner.settings.download_dir
    if base.is_symlink():
        raise OSError("下载目录为符号链接，拒绝删除")
    paths = [base / f"{task['id']}.part"]
    if task.get("local_path"):
        paths.append(Path(task["local_path"]))
    result = {}
    for raw in paths:
        path = _validate_download_candidate(raw, base, "本地文件")
        if path is None:
            continue
        if owner.db.local_path_shared(str(raw), task["id"]):
            raise OSError("其他任务仍在使用此文件")
        stat = path.stat()
        if stat.st_nlink != 1:
            raise OSError("文件存在多个链接")
        result[path] = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    return result


def _validate_download_candidate(path: Path, download_dir: Path, label: str) -> Path | None:
    if path.is_symlink():
        raise OSError(f"{label}为符号链接，拒绝删除")
    if not path.exists():
        return None
    if path.is_dir():
        raise OSError(f"{label}是目录而非普通文件，拒绝删除")
    if not path.is_file():
        raise OSError(f"{label}不是普通文件，拒绝删除")
    resolved = path.resolve()
    if not resolved.is_relative_to(download_dir.resolve()):
        raise OSError(f"{label}超出下载目录范围，拒绝删除")
    return resolved


async def _confirm_drop_local(
    self, event: Any, task_id: int, token: str, *, edit: bool = False,
) -> None:
    plans = getattr(self, "_drop_local_confirmations", {})
    plan = plans.get(task_id)
    task = self.db.get(task_id)
    actor = current_user(self.settings.allowed_user_id)
    if task and task["sender_id"] != actor:
        await _reply_or_edit(
            self,
            event,
            "没有找到这个任务。",
            buttons=self._secondary_buttons(b"queue:1") if edit else None,
            edit=edit,
        )
        return
    if not plan or time.monotonic() > float(plan["expires"]):
        if plan:
            plans.pop(task_id, None)
        await _reply_or_edit(
            self,
            event,
            "确认已失效或不存在；任务和本地副本保持不变，请重新查看任务详情或运行 /cancel 编号 local。",
            buttons=self._task_buttons(task) if edit else None,
            edit=edit,
        )
        return
    if (
        plan.get("actor", self.settings.allowed_user_id) != actor
        or not _matching_hex_token(str(plan["token"]), token)
    ):
        await _reply_or_edit(
            self,
            event,
            "清理确认码不正确；未删除任何本地副本。",
            buttons=self._task_buttons(task) if edit else None,
            edit=edit,
        )
        return
    plans.pop(task_id, None)
    if not hasattr(self, "_cancelling"):
        self._cancelling = set()
    if task_id in self._cancelling or task_id in self.download_tasks or task_id in self.upload_tasks:
        await _reply_or_edit(
            self,
            event,
            "这个任务正在执行或清理中，请等待结果。",
            buttons=self._task_buttons(self.db.get(task_id)) if edit else None,
            edit=edit,
        )
        return
    self._cancelling.add(task_id)
    claimed = None
    finished = False
    aborted = False
    local_deleted = False
    try:
        claimed = self.db.claim_drop_retained_local(
            task_id, sender_id=actor, expected_updated_at=plan["revision"],
        )
        if claimed is None:
            current = self.db.get(task_id)
            await _reply_or_edit(
                self,
                event,
                self._format_operation_result(
                    status="没有执行",
                    operation="放弃本地副本",
                    note="任务状态已变化，未删除任何内容；请刷新后重试",
                    task=current,
                ),
                buttons=self._task_buttons(current) if edit else None,
                edit=edit,
            )
            return
        try:
            if _local_snapshot(self, claimed) != plan.get("identity"):
                raise OSError("预览后的文件已经变化，请重新确认")
            local_raw = claimed.get("local_path")
            if local_raw:
                local_shared = getattr(self.db, "local_path_shared", None)
                if callable(local_shared) and local_shared(str(local_raw), task_id):
                    raise OSError("本地路径正被其他任务引用，拒绝删除")
            part_target = _validate_download_candidate(
                self.settings.download_dir / f"{task_id}.part",
                self.settings.download_dir,
                "下载临时文件",
            )
            local_target = (
                _validate_download_candidate(
                    Path(str(local_raw)),
                    self.settings.download_dir,
                    "本地保留文件",
                )
                if local_raw
                else None
            )
            if part_target is not None:
                part_target.unlink()
            if local_target is not None:
                local_target.unlink()
                local_deleted = True
        except OSError as exc:
            aborted = True
            reason_msg = (
                exc.args[0]
                if exc.errno is None and exc.args
                else (exc.strerror or "文件系统拒绝删除")
            )
            self.db.abort_drop_retained_local(
                task_id, sender_id=actor, reason=f"无法安全清理本地保留文件：{reason_msg}",
            )
            current = self.db.get(task_id)
            await _reply_or_edit(
                self,
                event,
                self._format_operation_result(
                    status="清理中止",
                    operation="放弃本地副本",
                    note=f"无法安全删除本地文件：{reason_msg}",
                    task=current,
                ),
                buttons=self._task_buttons(current) if edit else None,
                edit=edit,
            )
            return
        try:
            finished = self.db.finish_drop_retained_local(task_id, sender_id=actor)
        except sqlite3.Error as exc:
            self.log.warning("放弃任务 #%s 本地副本后提交数据库失败：%s", task_id, type(exc).__name__)
            finished = False
        if not finished:
            if local_deleted:
                current = self.db.get(task_id)
                await _reply_or_edit(
                    self,
                    event,
                    self._format_operation_result(
                        status="清理未完成",
                        operation="放弃本地副本",
                        note="本地保留副本已移除但数据库提交失败，已保留归档意图与远端保护；重启服务后将自动完成归档并释放额度",
                        task=current,
                    ),
                    buttons=self._task_buttons(current) if edit else None,
                    edit=edit,
                )
                return
            aborted = True
            self.db.abort_drop_retained_local(
                task_id, sender_id=actor, reason="放弃本地副本状态未确认；请核对后重试",
            )
            current = self.db.get(task_id)
            await _reply_or_edit(
                self,
                event,
                self._format_operation_result(
                    status="清理中止",
                    operation="放弃本地副本",
                    note="数据库状态未完成提交，请刷新后重试",
                    task=current,
                ),
                buttons=self._task_buttons(current) if edit else None,
                edit=edit,
            )
            return
        updated = self.db.get(task_id)
        await _reply_or_edit(
            self,
            event,
            self._format_operation_result(
                status="操作成功",
                operation="放弃本地副本",
                note="VPS 本地保留副本已清理并释放额度；原远端路径继续保留受保护",
                task=updated,
            ),
            buttons=self._task_buttons(updated) if edit else None,
            edit=edit,
        )
    finally:
        if claimed is not None and not finished and not aborted and not local_deleted:
            self.db.abort_drop_retained_local(
                task_id, sender_id=actor, reason="本地保留副本清理中断；请重新确认操作",
            )
        self._cancelling.discard(task_id)


async def _handle_cancel_failed(self, event: ReplySink, parts: list[str]) -> None:
    if len(parts) not in {2, 3}:
        await event.reply("使用说明\n\n准备清理：/cancel failed\n确认清理：/cancel failed <确认码>")
        return
    actor = current_user(self.settings.allowed_user_id)
    plans = getattr(self, "_failed_cleanup_plans", {})
    if len(parts) == 2:
        candidates = [
            t for t in self.db.list_cleanable_download_failures(
                limit=FAILED_CLEANUP_LIMIT, sender_id=actor,
            )
            if int(t["id"]) not in self.download_tasks
            and int(t["id"]) not in self.upload_tasks
            and int(t["id"]) not in getattr(self, "_cancelling", set())
        ]
        if not candidates:
            await event.reply("失败清理\n\n查询结果：没有可安全归档的纯下载失败任务（不会触碰保留本地或远端文件）")
            return
        token = secrets.token_hex(4)
        plans[actor] = {
            "token": token,
            "expires": time.monotonic() + ACTION_CONFIRM_TTL_SECONDS,
            "tasks": tuple((int(t["id"]), float(t["updated_at"])) for t in candidates),
        }
        self._failed_cleanup_plans = plans
        shown = "、".join(f"#{int(t['id'])}" for t in candidates[:20])
        suffix = "（仅显示前 20 项）" if len(candidates) > 20 else ""
        await event.reply(
            "清理确认\n\n"
            f"待清数量：{len(candidates)} 个纯下载失败任务（本次最多 {FAILED_CLEANUP_LIMIT} 个）\n"
            f"任务编号：{shown}{suffix}\n"
            "安全说明：仅归档无本地副本、无远端记录、非待核对的 download_failed 任务\n"
            "有效时间：5 分钟\n"
            f"确认命令：/cancel failed {token}"
        )
        return
    plan = plans.get(actor)
    if not plan or time.monotonic() > float(plan["expires"]):
        if plan:
            plans.pop(actor, None)
        await event.reply(
            self._format_operation_result(
                status="没有执行",
                operation="批量归档失败任务",
                note="确认码不存在或已过期，请重新发送 /cancel failed",
            )
        )
        return
    if not _matching_hex_token(str(plan["token"]), parts[2]):
        await event.reply(
            self._format_operation_result(
                status="没有执行",
                operation="批量归档失败任务",
                note="清理确认码不正确，未修改任何任务",
            )
        )
        return
    plans.pop(actor, None)
    if not hasattr(self, "_cancelling"):
        self._cancelling = set()
    if not hasattr(self, "_cancelling_failed"):
        self._cancelling_failed = set()
    if actor in self._cancelling_failed:
        await event.reply("正在批量归档失败任务，请等待结果。")
        return
    self._cancelling_failed.add(actor)
    try:
        cleaned = 0
        skipped = 0
        for tid, revision in plan["tasks"]:
            if (
                tid in self.download_tasks
                or tid in self.upload_tasks
                or tid in self._cancelling
            ):
                skipped += 1
                continue
            self._cancelling.add(tid)
            archived = False
            try:
                archived = self.db.cancel_clean_download_failure(
                    tid, sender_id=actor, expected_updated_at=revision,
                )
            finally:
                self._cancelling.discard(tid)
            if not archived:
                skipped += 1
                continue
            cleaned += 1
            part = self.settings.download_dir / f"{tid}.part"
            try:
                part_target = _validate_download_candidate(
                    part, self.settings.download_dir, "下载临时文件",
                )
                if part_target is not None:
                    part_target.unlink()
            except OSError as exc:
                self.log.warning("归档任务 #%s 后清理残留 .part 失败：%s", tid, exc.strerror or type(exc).__name__)
        await event.reply(
            self._format_operation_result(
                status="操作成功",
                operation="批量归档失败任务",
                note=f"已归档 {cleaned} 个，跳过 {skipped} 个已变更或不适用任务",
            )
        )
    finally:
        self._cancelling_failed.discard(actor)


async def _command_cancel(
    self, event: ReplySink, parts: list[str]
) -> None:
    if len(parts) >= 2 and parts[1].lower() == "failed":
        await _handle_cancel_failed(self, event, parts)
        return
    if len(parts) in {3, 4} and parts[2].lower() == "local":
        try:
            task_id = int(parts[1].lstrip("#"))
        except ValueError:
            task_id = None
        if task_id is None or not 0 < task_id < 2**63:
            await event.reply("使用说明\n\n仅清失败本地：/cancel <任务编号> local")
            return
        if len(parts) == 3:
            await _offer_drop_local(self, event, task_id, edit=False)
        else:
            await _confirm_drop_local(self, event, task_id, parts[3], edit=False)
        return
    task_id = self._parse_task_id(parts)
    if not hasattr(self, "_cancelling"):
        self._cancelling: set[int | None] = set()
    if task_id in self._cancelling:
        await event.reply("这个任务正在取消清理，请等待结果。")
        return
    self._cancelling.add(task_id)
    try:
        await self._cancel_task_command(event, parts)
    finally:
        self._cancelling.discard(task_id)

def _hold_cancel_conflict(db, task):
    from tg2cloud.domain.states import FAILED_STATES, can_transition
    state = task["state"]
    if state not in FAILED_STATES:
        state = "upload_failed_retained" if can_transition(state, "upload_failed_retained") else "download_failed"
    db.transition(task["id"], state, cancel_requested=0, failure_kind="remote_conflict",
                  error="REMOTE_REVIEW: 远端文件归属待核对；保留本地与远端文件",
                  wait_reason="请核对远端文件或使用 /recover 换名恢复")


async def _cancel_task_command(
    self, event: ReplySink, parts: list[str]
) -> None:
    task_id = self._parse_task_id(parts)
    task = self.db.get(task_id) if task_id else None
    if task is None:
        await event.reply(
            "使用说明\n\n正确格式：/cancel <任务编号>\n"
            "仅清保留本地：/cancel <任务编号> local\n"
            "批量归档失败：/cancel failed"
        )
        return
    if drop_in_progress(task):
        await event.reply("本地副本正在归档。若清理中断，请重启 Bot 完成归档后重新查看任务。")
        return
    if task["sender_id"] != current_user(self.settings.allowed_user_id):
        await event.reply("没有找到这个任务。")
        return
    if task.get("remote_temp_path") and self.db.staging_resume(task_id) and not needs_review(task):
        await event.reply("暂存复验涉及已有远端文件，已保留原文件，请刷新任务详情核对。")
        return
    if task["state"] in RETAINED_FAILED_STATES and self.db.retention.pinned(task_id):
        await event.reply("本地副本已设为永久保留，请先在任务详情中取消永久保留。")
        return
    if needs_review(task):
        extra = (
            f"\n如确需释放本地空间且保留远端待核对文件，可发送 /cancel {task_id} local（或点 /task {task_id} 的“放弃本地副本”）。"
            if task["state"] in RETAINED_FAILED_STATES and task.get("transfer_mode") != "stream"
            else ""
        )
        await event.reply(
            "远端文件归属或完整性待核对，取消不会删除这些文件。请先使用 /recover 换名恢复，或人工核对。"
            + extra
        )
        return
    if task["state"] in {
        "completed",
        "confirmed",
        "cleanup_pending",
        "cancelled",
    }:
        await event.reply(
            self._format_operation_result(
                status="没有执行",
                operation="取消任务",
                note="当前任务已经结束或正在执行最终清理",
                task=task,
            )
        )
        return
    self.db.update(
        task_id,
        cancel_requested=1,
        wait_reason="取消清理待完成；失败后可再次 /cancel 或手动 /retry",
    )
    running_tasks = [
        t for t in (self.download_tasks.get(task_id), self.upload_tasks.get(task_id))
        if t is not None
    ]
    for running in running_tasks:
        running.cancel()
    if running_tasks:
        await asyncio.gather(*running_tasks, return_exceptions=True)
    task = self.db.get(task_id)
    if task is None:
        await event.reply(
            "操作结果\n\n执行状态：已经中止\n"
            "执行操作：取消任务\n后续说明：任务记录已经不存在"
        )
        return
    if needs_review(task):
        self.db.update(task_id, cancel_requested=0)
        await event.reply("任务已进入远端结果待核对状态；保留本地和远端文件，请刷新详情。")
        return
    if task["state"] in {
        "completed",
        "confirmed",
        "cleanup_pending",
        "cancelled",
    }:
        await event.reply(
            self._format_operation_result(
                status="没有执行",
                operation="取消任务",
                note="任务已在等待期间结束或进入最终清理",
                task=task,
            )
        )
        self.db.update(task_id, cancel_requested=0)
        return
    from tg2cloud.domain.classification import check_scope
    try:
        check_scope(task, self.settings)
        before = _local_snapshot(self, task)
    except (ValueError, OSError):
        _hold_cancel_conflict(self.db, task)
        await event.reply("取消中止，保存目录已变化或本地文件不安全，未删除文件。")
        return
    remote_paths = dict.fromkeys(
        str(task.get(key) or "")
        for key in ("remote_temp_path", "remote_final_path", "remote_path")
    )
    remote_claimed = getattr(self.db, "remote_claimed", None)
    owned_staging = []
    for remote_path in filter(None, remote_paths):
        if callable(remote_claimed) and remote_claimed(remote_path, task_id):
            _hold_cancel_conflict(self.db, task)
            await event.reply(
                self._format_operation_result(
                    status="取消中止",
                    operation="取消任务",
                    note="远端路径受保护或已被其他任务占用，未删除远端文件",
                    task=task,
                )
            )
            return
        staging = STAGING_PATTERN.fullmatch(remote_path)
        if not staging or int(staging[1]) != task_id or remote_path == task.get("remote_final_path"):
            try:
                exists = await self.rclone.exists(remote_path)
            except Exception as exc:  # noqa: BLE001 - fail closed on remote cleanup
                await event.reply(
                    self._format_operation_result(
                        status="取消中止",
                        operation="取消任务",
                        note=f"远端无法确认安全清理，本地副本已保留：{safe_failure(exc)}",
                        task=task,
                    )
                )
                return
            if not exists:
                continue
            _hold_cancel_conflict(self.db, task)
            await event.reply(
                self._format_operation_result(
                    status="取消中止",
                    operation="取消任务",
                    note="远端正式路径已存在文件，未执行删除；请人工核对或使用 /recover 换名恢复",
                    task=self.db.get(task_id) or task,
                )
            )
            return
        owned_staging.append(remote_path)
    for remote_path in owned_staging:
        try:
            if await self.rclone.exists(remote_path):
                await self.rclone.remove(remote_path)
            if await self.rclone.exists(remote_path):
                raise RuntimeError("远端文件删除后仍然存在")
        except Exception as exc:  # noqa: BLE001 - fail closed on remote cleanup
            await event.reply(
                self._format_operation_result(
                    status="取消中止",
                    operation="取消任务",
                    note=f"远端无法确认安全清理，本地副本已保留：{safe_failure(exc)}",
                    task=task,
                )
            )
            return
    try:
        if _local_snapshot(self, task) != before:
            raise OSError("本地文件已变化")
        for path in before:
            path.unlink()
    except OSError:
        await event.reply("取消中止，本地文件已变化或无法安全清理，请刷新任务详情。")
        return
    self.db.transition(
        task_id,
        "cancelled",
        local_path=None,
        remote_path=None,
        remote_temp_path=None,
        remote_final_path=None,
        cancel_requested=0,
        downloaded_bytes=0,
        uploaded_bytes=0,
        error=None,
        wait_reason=None,
    )
    updated = self.db.get(task_id)
    await event.reply(
        self._format_operation_result(
            status="操作成功",
            operation="取消任务",
            note="本地临时文件和本任务远端文件已经清理",
            task=updated,
        )
    )
