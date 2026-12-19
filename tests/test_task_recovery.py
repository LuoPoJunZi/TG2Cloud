"""Offline recovery regressions using real SQLite and bounded streaming fixtures."""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from test_scenarios import FakeRclone, make_service, make_settings
from test_telethon_compat import callback_data

from tg2cloud.domain.errors import StagingScan, failure_kind
from tg2cloud.monitoring import readiness
from tg2cloud.monitoring.resources import ResourceSnapshot
from tg2cloud.persistence import sqlite as sqlite_mod
from tg2cloud.persistence.sqlite import TaskDB
from tg2cloud.storage.rclone import RcloneClient, RcloneError
from tg2cloud.transfer.scheduler import _resource_loop


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = make_settings(Path(self.temp.name))
        self.db = TaskDB(self.settings.data_dir / "test.db")
        self.addCleanup(self.db.close)
        self.service = make_service(self.settings, self.db)
        self.service.rclone = FakeRclone()
        self.service._notify = AsyncMock()

    def task(self, **fields):
        task, _ = self.db.create_task(chat_id=self.settings.allowed_user_id, message_id=1,
                                    sender_id=self.settings.allowed_user_id, media_key="document:1",
                                    file_name="example.bin", file_size=4)
        self.db.update(task["id"], **fields)
        return self.db.get(task["id"])

    def local(self):
        path = self.settings.download_dir / "1-example.bin"
        path.write_bytes(b"test")
        return path

    async def test_cancelled_reforward_requires_confirmation_and_replay_is_safe(self):
        task = self.task(state="cancelled")
        event = SimpleNamespace(sender_id=self.settings.allowed_user_id, is_private=True,
                                chat_id=self.settings.allowed_user_id, raw_text="", reply=AsyncMock(),
                                message=SimpleNamespace(id=2, media=True, document=SimpleNamespace(id=1),
                                                        file=SimpleNamespace(size=4, ext=".bin", name="example.bin")))
        await self.service._on_message(event)
        self.assertEqual(self.db.get(task["id"])["state"], "cancelled")
        plan = self.service._recovery_confirmations[task["id"]]
        callback = SimpleNamespace(edit=AsyncMock())
        await self.service._confirm_recovery(callback, task["id"], plan["token"])
        await self.service._confirm_recovery(callback, task["id"], plan["token"])
        updated = self.db.get(task["id"])
        self.assertEqual((updated["state"], updated["message_id"]), ("queued", 2))
        self.assertEqual(len(self.db.list_recent()), 1)
        self.assertEqual(len(self.db.events(task["id"])), 2)

    async def test_two_connections_only_one_confirmed_restart_wins(self):
        task = self.task(state="cancelled")
        second = TaskDB(self.db.path)
        try:
            def submit(db):
                return db.requeue(task["id"], sender_id=self.settings.allowed_user_id,
                                  expected_updated_at=task["updated_at"], local_complete=False,
                                  restart_cancelled=True, fresh_path=True)
            with ThreadPoolExecutor(2) as pool:
                self.assertEqual(sorted(pool.map(submit, [self.db, second])), [False, True])
        finally:
            second.close()
        self.db.recover(self.settings.download_dir)
        self.assertEqual(self.db.get(task["id"])["state"], "queued")

    async def test_active_completed_and_cancelling_cannot_restart(self):
        for state in ("uploading", "completed", "confirmed", "queued"):
            task = self.task(state=state)
            self.assertFalse(self.db.requeue(task["id"], sender_id=self.settings.allowed_user_id,
                                            expected_updated_at=task["updated_at"], local_complete=False,
                                            restart_cancelled=True))
        task = self.task(state="cancelled", cancel_requested=1)
        event = SimpleNamespace(reply=AsyncMock())
        await self.service._offer_recovery(event, task["id"])
        self.assertFalse(getattr(self.service, "_recovery_confirmations", {}))

    async def test_openlist_partial_final_is_held_then_renamed_without_deletion(self):
        self.service.settings = replace(self.settings, storage_backend="openlist")
        local = self.local()
        task = self.task(state="waiting_upload", local_path=str(local))
        async def interrupted(path, remote, **kwargs):
            self.service.rclone.files[remote] = b"te"
            raise RcloneError("connection reset secret-value")
        self.service.rclone.upload = AsyncMock(side_effect=interrupted)
        with patch("tg2cloud.app.asyncio.sleep", new=AsyncMock()):
            await self.service._upload_one(task["id"])
        held = self.db.get(task["id"])
        self.assertEqual(held["failure_kind"], "remote_conflict")
        self.assertEqual(self.service.rclone.upload.await_count, 1)
        self.assertTrue(local.exists())
        self.assertFalse(self.service.rclone.removed)
        self.db.recover(self.settings.download_dir)
        self.assertEqual(self.db.get(task["id"])["state"], "upload_failed_retained")
        self.assertFalse(self.service._retry_task(held))
        event = SimpleNamespace(reply=AsyncMock(), edit=AsyncMock())
        await self.service._offer_recovery(event, task["id"], rename=True)
        plan = self.service._recovery_confirmations[task["id"]]
        await self.service._confirm_recovery(event, task["id"], plan["token"])
        self.service.rclone.upload = FakeRclone.upload.__get__(self.service.rclone)
        await self.service._upload_one(task["id"])
        done = self.db.get(task["id"])
        self.assertEqual(done["state"], "completed")
        self.assertEqual(done["verification_method"], "size")
        self.assertIsNotNone(done["verified_at"])
        self.assertEqual(self.service.rclone.files["example.bin"], b"te")
        self.assertEqual(self.service.rclone.files["example (task-1).bin"], b"test")
        self.assertFalse(self.service.rclone.removed)

    async def test_final_size_mismatch_never_deletes_final_on_either_backend(self):
        for backend in ("clouddrive2", "openlist"):
            task = self.task(state="uploading", local_path=str(self.local()), remote_final_path="example.bin")
            self.service.settings = replace(self.settings, storage_backend=backend)
            self.service.rclone.files["example.bin"] = b"t"
            await self.service._upload_one(task["id"])
            self.assertEqual(self.db.get(task["id"])["failure_kind"], "remote_conflict")
            self.assertFalse(self.service.rclone.removed)
            self.assertTrue(self.local().exists())

    async def test_reopened_database_recognizes_already_received_final_without_reupload(self):
        for backend in ("clouddrive2", "openlist"):
            with self.subTest(backend=backend):
                self.service.settings = replace(self.settings, storage_backend=backend)
                local = self.local()
                task = self.task(state="uploading", local_path=str(local), remote_final_path="example.bin",
                                 failure_kind=None, verification_method=None, verified_at=None)
                path = self.db.path
                self.db.close()
                self.db = TaskDB(path)
                self.addCleanup(self.db.close)
                self.service.db = self.db
                self.db.recover(self.settings.download_dir)
                self.service.rclone = FakeRclone()
                self.service.rclone.files["example.bin"] = b"test"
                self.service.rclone.upload = AsyncMock(side_effect=AssertionError("must not upload twice"))
                await self.service._upload_one(task["id"])
                final = self.db.get(task["id"])
                self.assertEqual(final["state"], "completed")
                self.assertEqual(final["verification_method"], "size")
                self.assertIsNotNone(final["verified_at"])
                self.service.rclone.upload.assert_not_awaited()
                self.assertFalse(self.service.rclone.removed)
                self.assertFalse(local.exists())

    async def test_auth_permission_and_rate_limit_stop_and_survive_restart(self):
        for code, kind in ((401, "authentication"), (403, "permission"), (429, "rate_limited")):
            task = self.task(state="waiting_upload", local_path=str(self.local()))
            self.service.rclone.upload = AsyncMock(side_effect=RcloneError(f"HTTP {code}: secret-value"))
            await self.service._upload_one(task["id"])
            self.assertEqual(self.service.rclone.upload.await_count, 1)
            self.assertEqual(self.db.get(task["id"])["failure_kind"], kind)
            self.assertNotIn("secret-value", self.db.get(task["id"])["error"])
            self.db.recover(self.settings.download_dir)
            self.assertEqual(self.db.get(task["id"])["state"], "upload_failed_retained")
        self.assertEqual(failure_kind("503 unavailable"), "server")

    async def test_recovery_foreign_task_and_stale_confirmation_rejected(self):
        task = self.task(state="cancelled")
        self.assertFalse(self.db.requeue(task["id"], sender_id=123,
                                        expected_updated_at=task["updated_at"], local_complete=False,
                                        restart_cancelled=True))
        event = SimpleNamespace(reply=AsyncMock(), edit=AsyncMock())
        await self.service._offer_recovery(event, task["id"])
        plan = self.service._recovery_confirmations[task["id"]]
        self.db.update(task["id"], wait_reason="changed")
        await self.service._confirm_recovery(event, task["id"], plan["token"])
        self.assertEqual(self.db.get(task["id"])["state"], "cancelled")

    async def test_incomplete_orphan_scan_cannot_claim_empty_or_delete(self):
        self.service.rclone.list_staging_objects = AsyncMock(return_value=StagingScan([], 10001, 0, False, "timeout"))
        event = SimpleNamespace(reply=AsyncMock())
        await self.service._command_orphans(event, ["/orphans", "clean"])
        text = event.reply.call_args.args[0]
        self.assertIn("未完成", text)
        self.assertIn("10001", text)
        self.assertNotIn("没有发现", text)
        self.assertFalse(getattr(self.service, "_orphan_cleanup_plan", None))
        self.assertFalse(self.service._is_orphan_staging(99, "../.uploading-99-file"))

    async def test_search_is_literal_owner_scoped_and_paged_across_failures(self):
        for i in range(12):
            task, _ = self.db.create_task(chat_id=1, message_id=i + 20,
                                         sender_id=self.settings.allowed_user_id if i < 11 else 123,
                                         file_name=f"100%_{i}.bin", file_size=4)
            self.db.update(task["id"], state="download_failed" if i % 2 else "upload_failed_retained")
        first = self.db.search(sender_id=self.settings.allowed_user_id, state="failed")
        second = self.db.search(sender_id=self.settings.allowed_user_id, state="failed", after_id=first[-1]["id"])
        self.assertEqual((len(first), len(second)), (6, 5))
        self.assertFalse({t["id"] for t in first} & {t["id"] for t in second})
        self.assertEqual(len(self.db.search(sender_id=self.settings.allowed_user_id, query="%_", limit=50)), 11)
        self.assertFalse(self.db.search(sender_id=self.settings.allowed_user_id, query="' OR 1=1 --"))

    async def test_cancel_race_with_completion_clears_cancellation_flag(self):
        task = self.task(state="uploading", local_path=str(self.local()))
        started = asyncio.Event()
        async def finishing():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.db.update(task["id"], state="cleanup_pending")
        worker = asyncio.create_task(finishing())
        await started.wait()
        self.service.upload_tasks[task["id"]] = worker
        await self.service._command_cancel(SimpleNamespace(reply=AsyncMock()), ["/cancel", str(task["id"])])
        self.assertEqual(self.db.get(task["id"])["cancel_requested"], 0)
        self.assertEqual(self.db.get(task["id"])["state"], "cleanup_pending")
        self.assertFalse(self.service.rclone.removed)

    async def _check_cleanup_failure(self, task, expected_error):
        local = Path(task["local_path"])
        self.service.log = logging.getLogger("tg2cloud.test.cleanup")
        failure = PermissionError(13, "synthetic-private-detail", str(local))
        with self.assertLogs(self.service.log, level="WARNING") as logs, patch.object(
            Path, "unlink", side_effect=failure
        ):
            await self.service._upload_one(task["id"])

        saved = self.db.get(task["id"])
        self.assertEqual(saved["error"], expected_error)
        self.assertEqual(saved["local_path"], str(local))
        self.assertTrue(local.is_file())
        detail = self.service._format_task(saved)
        self.assertIn(f"失败原因：{expected_error}", detail)
        warning = "\n".join(logs.output)
        self.assertIn(f"#{task['id']}", warning)
        self.assertIn("PermissionError", warning)
        self.assertIn("errno=13", warning)
        for output in (warning, detail):
            self.assertNotIn(local.name, output)
            self.assertNotIn("synthetic-private-detail", output)
        return saved

    async def test_cleanup_failure_keeps_retry_without_raw_path(self):
        local = self.local()
        task = self.task(state="cleanup_pending", local_path=str(local), remote_path="example.bin")
        self.service.rclone.files["example.bin"] = b"test"
        before = time.time()
        saved = await self._check_cleanup_failure(task, "远端已接收，但 VPS 本地文件暂时无法清理")
        self.assertEqual(saved["state"], "cleanup_pending")
        self.assertGreaterEqual(saved["next_retry_at"], before + 60)
        await self.service._upload_one(task["id"])
        self.assertEqual(self.db.get(task["id"])["state"], "completed")
        self.assertFalse(local.exists())
        self.assertEqual(self.service.rclone.files, {"example.bin": b"test"})

    async def test_size_mismatch_cleanup_failure_keeps_sizes_without_raw_path(self):
        local = self.local()
        local.write_bytes(b"xx")
        task = self.task(state="waiting_upload", local_path=str(local))
        saved = await self._check_cleanup_failure(task, "本地文件大小错误：2 != 4；且无法清理本地文件")
        self.assertEqual(saved["state"], "verification_failed_retained")
        self.assertEqual(self.service.rclone.files, {})

    def test_task_details_separate_write_verification_and_move_failures(self):
        for stage, label in (("waiting_upload", "上传前检查"), ("uploading", "上传写入"),
                             ("verifying", "远端大小校验"), ("finalizing", "改名或改名后复验")):
            task = self.task(state=stage)
            self.db.transition(task["id"], "upload_failed_retained", failure_kind="network")
            detail = self.service._format_task(self.db.get(task["id"]), verbose=True)
            self.assertIn("失败阶段：" + label, detail)

    async def test_preflight_backoff_survives_restart_and_requires_new_probe(self):
        local = self.local()
        tid = self.task(state="waiting_upload", local_path=str(local))["id"]
        self.service.destination_healthy = True
        self.service._sample_fresh = self.service._destination_ready = lambda: True
        self.service.upload_window = SimpleNamespace(value=1)
        with patch.object(self.service.rclone, "exists", side_effect=RcloneError("HTTP 503")) as check:
            await self.service._upload_one(tid)
            saved = self.db.get(tid)
            self.assertEqual(saved["state"], "waiting_upload")
            self.assertEqual(saved["upload_retries"], 1)
            self.assertGreater(saved["next_retry_at"], time.time()+55)
            self.assertIn("网关服务", self.db.monitoring.recovery_summary(tid, 0))
            self.assertFalse(self.db.monitoring.recovery_summary(tid+1, 0))
            self.db.recover(self.settings.download_dir)
            self.assertEqual(self.db.get(tid), saved)
            await self.service._upload_one(tid)
            check.assert_awaited_once()
        with patch("tg2cloud.transfer.scheduler.time.time", return_value=saved["next_retry_at"]+1):
            self.service.destination_last_checked = saved["updated_at"]-1
            await self.service._start_uploads()
            self.assertFalse(self.service.upload_tasks)
            self.service.destination_last_checked = saved["next_retry_at"]
            await self.service._start_uploads()
            await asyncio.gather(*self.service.upload_tasks.values())
        self.assertEqual(self.db.get(tid)["state"], "completed")
        self.assertEqual(self.service.rclone.files, {"example.bin": b"test"})

    async def test_preflight_retry_refuses_replacement_even_after_restart(self):
        local = self.local()
        tid = self.task(state="waiting_upload", local_path=str(local))["id"]
        with patch.object(self.service.rclone, "exists", side_effect=TimeoutError()):
            await self.service._upload_one(tid)
        due = self.db.get(tid)["next_retry_at"]
        self.assertGreater(due, time.time())
        other = local.with_suffix(".new")
        other.write_bytes(b"keep")
        other.replace(local)
        self.db.recover(self.settings.download_dir)
        with patch("tg2cloud.transfer.upload.time.time", return_value=due+1):
            await self.service._upload_one(tid)
        self.assertEqual(self.db.get(tid)["failure_kind"], "remote_conflict")
        self.assertEqual(local.read_bytes(), b"keep")
        self.assertFalse(self.service.rclone.files)

    async def test_exhausted_preflight_preserves_complete_copy_for_both_gateways(self):
        from tg2cloud.persistence.retention import Policy
        from tg2cloud.transfer import retention
        for backend in ("clouddrive2", "openlist"):
            self.service.settings = replace(self.settings, storage_backend=backend, max_retries=3)
            local = self.local()
            tid = self.task(state="waiting_upload", local_path=str(local), upload_retries=0, next_retry_at=0)["id"]
            with patch.object(self.service.rclone, "exists", side_effect=TimeoutError()) as check:
                for attempt in range(3):
                    await self.service._upload_one(tid)
                    saved = self.db.get(tid)
                    if attempt < 2:
                        self.assertEqual(saved["state"], "waiting_upload")
                        self.db.update(tid, next_retry_at=0)
                self.assertEqual(check.await_count, 3)
            self.assertEqual(saved["state"], "upload_failed_retained")
            self.db.recover(self.settings.download_dir)
            self.assertEqual(self.db.get(tid)["state"], "upload_failed_retained")
            copy = next(retention.copies(self.service, time.time()))
            self.assertEqual(copy.category, "review")
            self.assertFalse(retention.due(copy, Policy(mode="smart"), "critical", copy.failed_at+86400))
            self.assertTrue(local.exists())
            self.assertFalse(self.service.rclone.files)

    async def test_cleanup_verification_change_is_held_and_not_false_verified(self):
        task = self.task(state="cleanup_pending", local_path=str(self.local()), remote_path="example.bin",
                         verification_method="size", verified_at=time.time())
        self.service.rclone.files["example.bin"] = b"partial"
        await self.service._upload_one(task["id"])
        saved = self.db.get(task["id"])
        self.assertEqual(saved["failure_kind"], "remote_conflict")
        self.assertIsNone(saved["verified_at"])
        self.assertTrue(Path(saved["local_path"]).exists())
        self.db.recover(self.settings.download_dir)
        self.assertEqual(self.db.get(task["id"])["state"], "verification_failed_retained")

    async def test_missing_remote_reuses_local_complete_file(self):
        task = self.task(state="cleanup_pending", local_path=str(self.local()), remote_path="missing.bin",
                         verification_method="size", verified_at=time.time())
        await self.service._upload_one(task["id"])
        self.assertEqual(self.db.get(task["id"])["state"], "completed")
        self.assertEqual(self.service.rclone.files["example.bin"], b"test")

    async def test_resource_pressure_blocks_new_download_and_recovers(self):
        self.task()
        self.service.destination_healthy = True
        self.service._sample_fresh = lambda: True
        self.service._destination_ready = lambda: True
        self.service.download_window = SimpleNamespace(value=1)
        self.service.upload_window = SimpleNamespace(value=1)
        self.service.snapshot = ResourceSnapshot(1, 1024**3, 0, 100 * 1024**3, 0, time.time(), (("database", 1),))
        self.service._download_one = AsyncMock()
        await self.service._start_downloads()
        self.assertFalse(self.service.download_tasks)
        self.assertIn("安全线", self.service._resource_pause_reason)
        self.service.snapshot = replace(self.service.snapshot, filesystems=(("database", 100 * 1024**3),))
        with patch("tg2cloud.transfer.scheduler.shutil.disk_usage", return_value=SimpleNamespace(free=100 * 1024**3)):
            await self.service._start_downloads()
        await asyncio.gather(*self.service.download_tasks.values())
        self.service._download_one.assert_awaited_once()

    async def test_callback_recovery_keeps_confirmation_button(self):
        task = self.task(state="cancelled")
        event = SimpleNamespace(edit=AsyncMock())
        await self.service._callback_command(event, self.service._command_retry, ["/retry", str(task["id"])], task["id"])
        buttons = event.edit.call_args.kwargs["buttons"]
        self.assertTrue(callback_data(buttons[0][0]).startswith(b"task:recover_yes:"))

    async def test_failed_scan_does_not_reuse_previous_complete_summary(self):
        self.service._last_staging_scan = StagingScan([], 100, 0, True)
        self.service.rclone.list_staging_objects = AsyncMock(side_effect=TimeoutError())
        event = SimpleNamespace(reply=AsyncMock())
        await self.service._command_orphans(event, ["/orphans"])
        self.assertIn("未完成", event.reply.call_args.args[0])
        self.assertNotIn("100", event.reply.call_args.args[0])

    async def test_direct_final_upload_has_no_internal_write_retries(self):
        for backend, retries, low in (("openlist", "1", "1"), ("clouddrive2", "2", "5")):
            client = RcloneClient(replace(self.settings, storage_backend=backend))
            client.prepare_destination = AsyncMock()
            client._run = AsyncMock()
            await client.upload(self.local(), "safe.bin")
            args = client._run.call_args.args
            self.assertEqual(args[args.index("--retries") + 1], retries)
            self.assertEqual(args[args.index("--low-level-retries") + 1], low)

    async def test_interrupted_stream_preserves_partial_object_for_both_editions(self):
        for backend in ("clouddrive2", "openlist"):
            self.service.settings = replace(self.settings, storage_backend=backend)
            task = self.task(state="reserved", transfer_mode="stream", remote_path=None,
                             remote_temp_path=None, remote_final_path=None, download_retries=0)
            fake = FakeRclone()
            async def open_stream(path, exact_size, storage=fake):
                async def write(data):
                    storage.files[path] = data
                return SimpleNamespace(write=write, abort=AsyncMock())
            async def interrupted(message, *, file, progress_callback):
                await file.write(b"pa")
                raise RcloneError("connection reset")
            fake.open_upload_stream = open_stream
            self.service.rclone = fake
            self.service._source = SimpleNamespace(get_messages=AsyncMock(return_value=SimpleNamespace(media=True)),
                                                   download_media=interrupted)
            with patch("tg2cloud.app.asyncio.sleep", new=AsyncMock()):
                await self.service._stream_one(task["id"])
            self.assertEqual(self.db.get(task["id"])["failure_kind"], "remote_conflict")
            self.assertEqual(list(fake.files.values()), [b"pa"])
            self.assertFalse(fake.removed)

    async def test_cd2_stall_keeps_old_partial_and_finishes_with_a_distinct_temp(self):
        from tg2cloud.domain.errors import DownloadStalledError
        task = self.task(state="reserved", transfer_mode="stream")
        tid = task["id"]
        fake = self.service.rclone
        original = self.db.staging_name(tid, task["file_name"])
        opened = []
        start = fake.open_upload_stream

        async def begin(path, size):
            opened.append(path)
            return await start(path, size)

        async def transfer(message, *, file, progress_callback):
            if len(opened) == 1:
                fake.files[original] = b"pa"
                raise DownloadStalledError()
            await file.write(b"test")

        fake.open_upload_stream = begin
        self.service._source = SimpleNamespace(get_messages=AsyncMock(return_value=SimpleNamespace(media=True)),
                                               download_media=transfer)
        with patch("tg2cloud.transfer.streaming.asyncio.sleep", new=AsyncMock()):
            await self.service._stream_one(tid)
        self.assertEqual(self.db.get(tid)["state"], "completed")
        self.assertEqual(len(set(opened)), 2)
        self.assertTrue(self.db.protected_remote(original))
        self.assertEqual(fake.files, {original: b"pa", "example.bin": b"test"})
        self.assertFalse(fake.removed)
        self.assertFalse(await self.service._find_orphan_staging())

    async def test_cd2_metadata_lag_rechecks_without_repeating_upload_or_move(self):
        task = self.task(state="waiting_upload", local_path=str(self.local()))
        fake = self.service.rclone
        fake.upload = AsyncMock(wraps=fake.upload)
        fake.move = AsyncMock(wraps=fake.move)
        fake.remote_size = AsyncMock(side_effect=[0, 1, 3, 4, 2, 4])
        with patch("tg2cloud.transfer.upload.asyncio.sleep", new=AsyncMock()) as sleep:
            await self.service._upload_one(task["id"])
        self.assertEqual([c.args[0] for c in sleep.await_args_list], [2, 5, 10, 2])
        fake.upload.assert_awaited_once()
        fake.move.assert_awaited_once()
        self.assertEqual(self.db.get(task["id"])["state"], "completed")

    async def test_staging_confirmation_revalidates_remote_and_never_reuploads(self):
        from tg2cloud.domain.errors import safe_failure
        from tg2cloud.telegram import planning
        local = self.local()
        task = self.task(state="waiting_upload", local_path=str(local))
        tid, actor = task["id"], task["sender_id"]
        self.db._conn.execute("UPDATE tasks SET target_base=? WHERE id=?", (self.settings.cd2_target, tid))
        fake = self.service.rclone
        fake.upload = AsyncMock(wraps=fake.upload)
        with patch.object(fake, "remote_size", new=AsyncMock(return_value=2)), patch(
                "tg2cloud.transfer.upload.asyncio.sleep", new=AsyncMock()):
            await self.service._upload_one(tid)
        saved = self.db.get(tid)
        path = saved["remote_temp_path"]
        self.assertIn("尚未改名", safe_failure(saved["error"]))
        self.assertTrue(local.exists())
        event = SimpleNamespace(edit=AsyncMock(), answer=AsyncMock(), data=b"")
        await planning.check_staging(self.service, event, actor, tid, saved["updated_at"])
        self.assertEqual(self.db.get(tid)["state"], "upload_failed_retained")
        event.data = callback_data(event.edit.call_args.kwargs["buttons"][0][0])
        await planning.callback(self.service, event)
        self.assertTrue(self.db.staging_resume(tid))
        fake.files[path] = b"pa"
        await self.service._upload_one(tid)
        self.assertEqual(self.db.get(tid)["state"], "upload_failed_retained")
        self.assertTrue(local.exists())
        fake.files[path] = b"test"
        await planning.check_staging(self.service, event, actor, tid, self.db.get(tid)["updated_at"], True)
        await self.service._upload_one(tid)
        fake.upload.assert_awaited_once()
        self.assertEqual(self.db.get(tid)["state"], "completed")
        self.assertEqual(fake.files, {"example.bin": b"test"})

    async def test_staging_resume_lost_object_never_starts_new_stream(self):
        from tg2cloud.telegram import planning
        task = self.task(state="download_failed", transfer_mode="stream", failure_kind="remote_conflict")
        tid, actor = task["id"], task["sender_id"]
        name = self.db.staging_name(tid, "example.bin")
        self.db._conn.execute("UPDATE tasks SET target_base=? WHERE id=?", (self.settings.cd2_target, tid))
        self.db.update(tid, remote_temp_path=name, remote_path=name)
        revision = self.db.get(tid)["updated_at"]
        self.service.rclone.files[name] = b"test"
        event = SimpleNamespace(edit=AsyncMock(), answer=AsyncMock(), data=b"")
        await planning.check_staging(self.service, event, actor, tid, revision, True)
        self.assertEqual(self.db.get(tid)["state"], "queued")
        self.service.rclone.files.clear()
        self.service._source = SimpleNamespace(get_messages=AsyncMock())
        self.db.transition(tid, "reserved")
        await self.service._stream_one(tid)
        self.service._source.get_messages.assert_not_called()
        self.assertEqual(self.db.get(tid)["failure_kind"], "remote_conflict")
        self.assertEqual(self.db.get(tid)["state"], "download_failed")

    async def test_failed_staging_review_preserves_http_error_and_protection(self):
        from tg2cloud.domain.errors import needs_review
        from tg2cloud.persistence.retention import Policy
        from tg2cloud.telegram import planning
        from tg2cloud.transfer import retention

        actor = self.settings.allowed_user_id
        self.service._source = SimpleNamespace(get_messages=AsyncMock())
        for mode in ("local", "stream"):
            for code, kind in ((401, "authentication"), (403, "permission"), (429, "rate_limited")):
                with self.subTest(mode=mode, code=code):
                    mid = code + (1000 if mode == "stream" else 0)
                    task, _ = self.db.create_task(chat_id=actor, message_id=mid, sender_id=actor,
                                                  file_name="test.bin", file_size=4, target_base=self.settings.cd2_target)
                    tid = task["id"]
                    path = self.db.staging_name(tid, "test.bin")
                    local = self.settings.download_dir / f"{tid}-test.bin"
                    if mode == "local":
                        local.write_bytes(b"test")
                    state = "download_failed" if mode == "stream" else "upload_failed_retained"
                    self.db.update(tid, state=state, transfer_mode=mode, failure_kind="remote_conflict",
                                   local_path=str(local) if mode == "local" else None, remote_path=path, remote_temp_path=path)
                    self.assertTrue(self.db.requeue(tid, sender_id=actor, local_complete=mode == "local",
                                                    expected_updated_at=self.db.get(tid)["updated_at"], reuse_staging=path))
                    with patch.object(self.service.rclone, "exists", side_effect=RcloneError(f"HTTP {code}")):
                        if mode == "stream":
                            self.db.transition(tid, "reserved")
                            await self.service._stream_one(tid)
                        else:
                            await self.service._upload_one(tid)
                    self.db.recover(self.settings.download_dir, task_id=tid)
                    saved = self.db.get(tid)
                    self.assertEqual((saved["state"], saved["failure_kind"]), (state, kind))
                    self.assertTrue(needs_review(saved))
                    self.assertTrue(needs_review(self.db.batch_states(actor, [tid])[0]))
                    labels = [b.text for row in self.service._task_buttons(saved) for b in row]
                    self.assertIn("核对远端暂存", labels)
                    self.assertNotIn("重新上传", labels)
                    self.assertFalse(self.db.requeue(tid, sender_id=actor, local_complete=mode == "local",
                                                     expected_updated_at=saved["updated_at"]))
                    if mode == "local":
                        copy = next(c for c in retention.copies(self.service, time.time()) if c.task_id == tid)
                        self.assertEqual(copy.category, "review")
                        self.assertFalse(retention.due(copy, Policy(mode="smart"), "critical", copy.failed_at+7200))
                        self.assertFalse(self.db.claim_drop_retained_local(
                            tid, sender_id=actor, expected_updated_at=saved["updated_at"], cleanup_reason="now",
                            policy_revision="initial", local_size=4))
                        self.assertTrue(local.exists())
                    self.service.rclone.files[path] = b"test"
                    await planning.check_staging(self.service, SimpleNamespace(data=b"", edit=AsyncMock()),
                                                 actor, tid, saved["updated_at"], True)
                    self.assertEqual(self.db.get(tid)["state"], "queued" if mode == "stream" else "waiting_upload")
        self.service._source.get_messages.assert_not_called()
        self.assertFalse(self.service.rclone.removed)

    async def test_source_archive_preview_bound_to_revision_and_actor(self):
        from tg2cloud.telegram import planning
        task = self.task(state="download_failed", failure_kind="source_access")
        actor, tid = task["sender_id"], task["id"]
        event = SimpleNamespace(edit=AsyncMock(), answer=AsyncMock(), data=b"")
        self.assertFalse(self.db.list_cleanable_download_failures(sender_id=actor+1, source_only=True))
        for changed in (True, False):
            await planning._dispatch(self.service, event, actor, ("source-archive", 1))
            self.assertIn("不删除文件", event.edit.call_args.args[0])
            part = self.settings.download_dir / f"{tid}.part"
            part.write_bytes(b"original" if changed else b"replacement")
            event.data = callback_data(event.edit.call_args.kwargs["buttons"][0][0])
            if changed:
                self.db.update(tid, error="changed")
            await planning.callback(self.service, event)
            self.assertEqual(self.db.get(tid)["state"], "download_failed" if changed else "cancelled")
            self.assertEqual(part.read_bytes(), b"original" if changed else b"replacement")
            await planning.callback(self.service, event)
            self.assertIn("失效", event.answer.call_args.args[0])
        self.assertFalse(self.service.rclone.removed)

    async def test_remote_scan_separates_protected_partial_and_orphan_without_names(self):
        task = self.task(state="download_failed", transfer_mode="stream")
        tid = task["id"]
        path = f".uploading-{tid}-secret"
        self.db.update(tid, remote_temp_path=path)
        self.db._conn.execute("INSERT INTO retained_objects(path,task_id) VALUES(?,?)", (path+"2", tid))
        scan = StagingScan([(tid, path), (tid, path+"2"), (90, ".uploading-90-secret")], 3, 3,
                           sizes={path: 1, path+"2": 4})
        self.service.rclone.list_staging_objects = AsyncMock(return_value=scan)
        event = SimpleNamespace(reply=AsyncMock())
        await self.service._command_orphans(event, ["/orphans"])
        text = event.reply.call_args.args[0]
        for label in ("失败未传完", "已保护", "疑似遗留"):
            self.assertIn(label, text)
        self.assertNotIn("secret", text)
        self.assertFalse(self.service.rclone.removed)

    async def test_cancel_checks_all_paths_before_deleting_any_staging_file(self):
        task = self.task(state="waiting_upload")
        own = f".uploading-{task['id']}-example"
        for other in ("existing.bin", ".uploading-999-other"):
            with self.subTest(other=other):
                self.db.update(task["id"], remote_temp_path=own, remote_final_path=other,
                               failure_kind=None, error=None)
                self.service.rclone.files.update({own: b"part", other: b"private"})
                await self.service._command_cancel(SimpleNamespace(reply=AsyncMock()), ["/cancel", str(task["id"])])
                self.assertFalse(self.service.rclone.removed)
                self.assertEqual(self.db.get(task["id"])["failure_kind"], "remote_conflict")

    async def test_cancel_probe_timeout_blocks_scheduler_until_explicit_action(self):
        service = self.service
        service.destination_healthy = True
        service._sample_fresh = lambda: True
        service._destination_ready = lambda: True
        service.upload_window = SimpleNamespace(value=1)
        service._upload_one = AsyncMock()
        service.rclone.remove = AsyncMock()
        for action in ("cancel", "retry"):
            with self.subTest(action=action):
                local = self.local()
                task = self.task(state="waiting_upload", remote_final_path="example.bin", local_path=str(local))
                task_id = task["id"]
                event = SimpleNamespace(reply=AsyncMock())
                service.rclone.exists = AsyncMock(side_effect=TimeoutError("private probe failure"))
                await service._command_cancel(event, ["/cancel", str(task_id)])
                service.rclone.exists.assert_awaited_once_with("example.bin")
                saved = self.db.get(task_id)
                self.assertEqual((saved["state"], saved["cancel_requested"]), ("waiting_upload", 1))
                self.assertEqual(local.read_bytes(), b"test")
                self.assertIn("取消中止", event.reply.await_args.args[0])
                self.assertNotIn("private probe failure", event.reply.await_args.args[0])

                service.rclone.exists.side_effect = None
                service.rclone.exists.return_value = False
                await service._start_uploads()
                self.assertFalse(service.upload_tasks)
                service._upload_one.assert_not_awaited()
                service.rclone.remove.assert_not_awaited()

                if action == "cancel":
                    await service._command_cancel(event, ["/cancel", str(task_id)])
                    self.assertEqual(self.db.get(task_id)["state"], "cancelled")
                    self.assertFalse(local.exists())
                else:
                    await service._command_retry(event, ["/retry", str(task_id)])
                    await service._start_uploads()
                    await asyncio.gather(*service.upload_tasks.values())
                    service._upload_one.assert_awaited_once_with(task_id)
                    self.assertEqual(local.read_bytes(), b"test")
                self.assertEqual(self.db.get(task_id)["cancel_requested"], 0)

    def test_manual_retry_reserves_missing_quota_ledger(self):
        task = self.task(state="download_failed")
        self.db._conn.execute("DELETE FROM quota_ledger WHERE task_id=?", (task["id"],))
        self.assertTrue(self.db.requeue(task["id"], sender_id=task["sender_id"],
                        expected_updated_at=task["updated_at"], local_complete=False))
        row = self.db._conn.execute("SELECT user_id,bytes FROM quota_ledger WHERE task_id=?", (task["id"],)).fetchone()
        self.assertEqual(tuple(row), (task["sender_id"], task["file_size"]))

    def test_late_download_callback_leaves_new_worker_and_progress(self):
        from tg2cloud.transfer.scheduler import _download_finished
        newer = object()
        self.service.download_tasks[1] = newer
        self.service._progress[1] = 123
        _download_finished(self.service, 1, object())
        self.assertIs(self.service.download_tasks[1], newer)
        self.assertEqual(self.service._progress[1], 123)

    async def test_failed_task_cancel_never_deletes_unrelated_final_remote(self):
        task = self.task(
            state="download_failed",
            remote_path="movies/existing.mkv",
            remote_final_path="movies/existing.mkv",
            remote_temp_path=None,
        )
        self.service.rclone.files["movies/existing.mkv"] = b"user-data"
        sink = SimpleNamespace(reply=AsyncMock())
        await self.service._command_cancel(sink, ["/cancel", str(task["id"])])
        saved = self.db.get(task["id"])
        self.assertEqual(saved["failure_kind"], "remote_conflict")
        self.assertEqual(saved["cancel_requested"], 0)
        self.assertIn("movies/existing.mkv", self.service.rclone.files)

    async def test_cancel_cancels_both_download_and_upload_tasks(self):
        task = self.task(state="uploading")
        started_dl = asyncio.Event()
        started_ul = asyncio.Event()

        async def sleeper(flag: asyncio.Event):
            flag.set()
            await asyncio.Event().wait()

        dl = asyncio.create_task(sleeper(started_dl))
        ul = asyncio.create_task(sleeper(started_ul))
        await asyncio.gather(started_dl.wait(), started_ul.wait())
        self.service.download_tasks[task["id"]] = dl
        self.service.upload_tasks[task["id"]] = ul
        await self.service._command_cancel(SimpleNamespace(reply=AsyncMock()), ["/cancel", str(task["id"])])
        self.assertTrue(dl.cancelled())
        self.assertTrue(ul.cancelled())

    async def test_notify_cancellation_preserves_remote_conflict_lock(self):
        local = self.local()
        task = self.task(state="waiting_upload", local_path=str(local))
        self.service.rclone.remote_size = AsyncMock(return_value=999)
        self.service._notify = AsyncMock(side_effect=asyncio.CancelledError)
        with self.assertRaises(asyncio.CancelledError):
            await self.service._upload_one(task["id"])
        saved = self.db.get(task["id"])
        self.assertEqual(saved["state"], "upload_failed_retained")
        self.assertEqual(saved["failure_kind"], "remote_conflict")

    async def test_request_stream_blocks_needs_review_and_recovers_stream_counters(self):
        held = self.task(state="download_failed", failure_kind="remote_conflict", error="REMOTE_REVIEW: conflict")
        status, _ = self.db.request_stream(held["id"], sender_id=self.settings.allowed_user_id)
        self.assertEqual(status, "review_required")

        created_stream, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id,
            message_id=2,
            sender_id=self.settings.allowed_user_id,
            media_key="document:2",
            file_name="stream.bin",
            file_size=100,
        )
        self.db.update(
            created_stream["id"],
            state="streaming",
            transfer_mode="stream",
            downloaded_bytes=50,
            uploaded_bytes=50,
            download_retries=3,
            upload_retries=2,
        )
        stream_task = self.db.get(created_stream["id"])
        self.db.recover(self.settings.download_dir)
        recovered = self.db.get(stream_task["id"])
        self.assertEqual((recovered["state"], recovered["downloaded_bytes"], recovered["uploaded_bytes"], recovered["download_retries"]), ("queued", 0, 0, 0))

    async def test_disk_emergency_skips_streaming_tasks(self):
        stream_task = self.task(state="streaming", transfer_mode="stream")
        worker = asyncio.create_task(asyncio.sleep(10))
        self.addCleanup(worker.cancel)
        self.service.download_tasks[stream_task["id"]] = worker
        self.service.snapshot = ResourceSnapshot(0.0, 2 * 1024**3, 0, 1, 0.0, time.time())
        await self.service._enforce_disk_emergency()
        self.assertFalse(worker.cancelled())

    def test_failure_kind_and_redact_text_boundaries(self):
        from tg2cloud.domain.errors import redact_text, safe_failure

        self.assertEqual(failure_kind("等待 500 秒后重查"), "network")
        self.assertEqual(failure_kind("大小错误：409 != 1024"), "network")
        self.assertEqual(failure_kind("503 unavailable"), "server")
        self.assertEqual(safe_failure("本地文件不可访问；请检查磁盘"), "本地文件不可访问；请检查磁盘")
        self.assertNotIn("synthetic/private", safe_failure("本地文件错误 synthetic/private"))
        masked = redact_text("Authorization: Bearer secret-tok\nCookie: sid=abc; theme=dark", self.settings)
        self.assertNotIn("secret-tok", masked)
        self.assertNotIn("sid=abc", masked)
        self.assertIn("[REDACTED]", masked)

    def test_format_task_preserves_safe_internal_reasons_and_blocks_raw_details(self):
        from tg2cloud.domain.errors import DownloadStalledError, safe_failure
        from tg2cloud.listening.service import ListenerAttachmentUnavailable

        safe_cases = [
            str(DownloadStalledError()),
            str(ListenerAttachmentUnavailable()),
            "Telegram 限流，需等待至少 45 秒；已记录账号冷却",
            f"下载重试次数已经用完；{DownloadStalledError()}",
            "流式传输重试次数已经用完；Telegram 连接失败或请求超时；已保留任务信息供有限重试；使用 /retry 可重新开始",
            "上传重试次数已经用完；本地完整文件已保留",
            "任务接收后 WebDAV 基础目录变化；保留文件并停止自动恢复，请核对配置",
            "远端正式文件和 VPS 本地副本都无法确认，已停止自动操作",
            "检查已接收的远端文件失败：WebDAV 认证失败（401）；请核对凭据后手动重试",
        ]
        for idx, message in enumerate(safe_cases, start=10):
            with self.subTest(case=idx):
                task, _ = self.db.create_task(
                    chat_id=self.settings.allowed_user_id,
                    message_id=idx,
                    sender_id=self.settings.allowed_user_id,
                    media_key=f"safe-err:{idx}",
                    file_name="example.bin",
                    file_size=4,
                )
                self.db.update(task["id"], state="download_failed", error=message)
                formatted = self.service._format_task(self.db.get(task["id"]))
                self.assertIn(f"失败原因：{message}", formatted)

        raw_cleanup = safe_failure(
            "远端已接收，但 VPS 本地文件暂时无法清理：[Errno 13] Permission denied: '/private/path/secret.mp4'"
        )
        self.assertEqual(raw_cleanup, "远端已接收，但 VPS 本地文件暂时无法清理")
        self.assertNotIn("/private/path/secret.mp4", raw_cleanup)

        raw_size_cleanup = safe_failure(
            "本地文件大小错误：12 != 100；且无法清理：[Errno 13] '/private/path/a.bin'"
        )
        self.assertEqual(raw_size_cleanup, "本地文件大小错误：12 != 100；且无法清理本地文件")
        self.assertNotIn("/private/path/a.bin", raw_size_cleanup)

        raw_wrapped = safe_failure("下载重试次数已经用完；https://user:SECRET_PASS@dav.example/secret 401")
        self.assertEqual(raw_wrapped, "下载重试次数已经用完；WebDAV 认证失败（401）；请核对凭据后手动重试")
        self.assertNotIn("SECRET_PASS", raw_wrapped)
        self.assertNotIn("dav.example", raw_wrapped)

        forged_prefix = safe_failure("Telegram 限流，需等待至少 45 秒 SECRET_TOKEN")
        self.assertNotIn("SECRET_TOKEN", forged_prefix)
        self.assertEqual(forged_prefix, "传输连接或验证失败；已保留任务信息供重试")

    async def test_clouddrive2_partial_staging_rotates_and_preserves_old_remote_objects(self):
        local = self.local()
        task = self.task(state="waiting_upload", local_path=str(local))
        own_partial = f".uploading-{task['id']}-example.bin"
        self.service.settings = replace(self.settings, storage_backend="clouddrive2", max_retries=2)
        self.db.update(task["id"], remote_temp_path=own_partial)
        self.service.rclone.files[own_partial] = b"pa"
        seen_remotes: list[str] = []
        original_upload = FakeRclone.upload.__get__(self.service.rclone)

        async def upload_and_record(path, remote, *, progress=None):
            seen_remotes.append(remote)
            await original_upload(path, remote, progress=progress)

        self.service.rclone.upload = upload_and_record
        await self.service._upload_one(task["id"])
        done = self.db.get(task["id"])
        self.assertEqual(done["state"], "completed")
        self.assertEqual(done["remote_final_path"], "example.bin")
        self.assertEqual(seen_remotes, [f".uploading-{task['id']}-u2-example.bin"])
        self.assertEqual(self.service.rclone.removed, [])
        self.assertEqual(self.service.rclone.files[own_partial], b"pa")
        self.assertEqual(self.service.rclone.files["example.bin"], b"test")
        self.assertFalse(local.exists())
        self.assertIn((task["id"], own_partial), await self.service._find_orphan_staging())

        # Oversized abnormal staging object & object mutating mid-retry are preserved untouched.
        local_over = self.local()
        over_task, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id, message_id=20,
            sender_id=self.settings.allowed_user_id, media_key="doc:20",
            file_name="over.bin", file_size=4,
        )
        over_temp = f".uploading-{over_task['id']}-over.bin"
        self.db.update(over_task["id"], state="waiting_upload", local_path=str(local_over), remote_temp_path=over_temp)
        self.service.rclone.files[over_temp] = b"oversized-remote-object"

        async def mutate_and_upload(path, remote, *, progress=None):
            self.service.rclone.files[over_temp] = b"mutated-during-retry"
            await original_upload(path, remote, progress=progress)

        self.service.rclone.upload = mutate_and_upload
        await self.service._upload_one(over_task["id"])
        self.assertEqual(self.db.get(over_task["id"])["state"], "completed")
        self.assertEqual(self.service.rclone.files[over_temp], b"mutated-during-retry")
        self.assertEqual(self.service.rclone.removed, [])

        # Protected staging path in retained_objects must hold for manual review, never rotate.
        local_prot = self.local()
        prot_task, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id, message_id=21,
            sender_id=self.settings.allowed_user_id, media_key="doc:21",
            file_name="prot.bin", file_size=4,
        )
        prot_temp = f".uploading-{prot_task['id']}-prot.bin"
        self.db.update(prot_task["id"], state="waiting_upload", local_path=str(local_prot), remote_temp_path=prot_temp)
        self.db._conn.execute("INSERT INTO retained_objects(path,task_id) VALUES(?,?)", (prot_temp, prot_task["id"]))
        self.service.rclone.files[prot_temp] = b"pa"
        self.service.rclone.upload = original_upload
        await self.service._upload_one(prot_task["id"])
        self.assertEqual(self.db.get(prot_task["id"])["failure_kind"], "remote_conflict")

        # Final path already claimed, OpenList mode, and stream mode keep strict RemoteReviewRequired.
        local2 = self.settings.download_dir / "guarded.bin"
        local2.write_bytes(b"test")
        guarded, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id, message_id=2,
            sender_id=self.settings.allowed_user_id, media_key="doc:2",
            file_name="guarded.bin", file_size=4,
        )
        self.db.update(
            guarded["id"], state="waiting_upload", local_path=str(local2),
            remote_temp_path=f".uploading-{guarded['id']}-guarded.bin", remote_final_path="guarded.bin",
        )
        self.service.rclone.files[f".uploading-{guarded['id']}-guarded.bin"] = b"pa"
        await self.service._upload_one(guarded["id"])
        self.assertEqual(self.db.get(guarded["id"])["failure_kind"], "remote_conflict")

        self.service.settings = replace(self.settings, storage_backend="openlist", max_retries=2)
        openlist_task, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id, message_id=3,
            sender_id=self.settings.allowed_user_id, media_key="doc:3",
            file_name="ol.bin", file_size=4,
        )
        ol_local = self.settings.download_dir / "ol.bin"
        ol_local.write_bytes(b"test")
        self.db.update(
            openlist_task["id"], state="waiting_upload", local_path=str(ol_local),
            remote_temp_path=f".uploading-{openlist_task['id']}-ol.bin",
        )
        self.service.rclone.files[f".uploading-{openlist_task['id']}-ol.bin"] = b"pa"
        await self.service._upload_one(openlist_task["id"])
        self.assertEqual(self.db.get(openlist_task["id"])["failure_kind"], "remote_conflict")

        # Absent recorded_temp == base_temp must reuse base_temp without rotating to u2.
        self.service.settings = replace(self.settings, storage_backend="clouddrive2", max_retries=2)
        local3 = self.settings.download_dir / "absent.bin"
        local3.write_bytes(b"test")
        absent_task, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id, message_id=4,
            sender_id=self.settings.allowed_user_id, media_key="doc:4",
            file_name="absent.bin", file_size=4,
        )
        absent_temp = f".uploading-{absent_task['id']}-absent.bin"
        self.db.update(absent_task["id"], state="waiting_upload", local_path=str(local3), remote_temp_path=absent_temp)
        seen_absent_remotes: list[str] = []

        async def upload_absent(path, remote, *, progress=None):
            seen_absent_remotes.append(remote)
            await original_upload(path, remote, progress=progress)

        self.service.rclone.upload = upload_absent
        await self.service._upload_one(absent_task["id"])
        self.assertEqual(self.db.get(absent_task["id"])["state"], "completed")
        self.assertEqual(seen_absent_remotes, [absent_temp])
        self.assertEqual(self.service.rclone.removed, [])

    async def test_retained_failures_fallback_and_missing_local_budget_accounting(self):
        unit = 1024
        for backend in ("clouddrive2", "openlist"):
            with self.subTest(backend=backend):
                db_path = Path(self.temp.name) / f"sched-{backend}.db"
                data_dir = Path(self.temp.name) / f"data-{backend}"
                dl_dir = Path(self.temp.name) / f"dl-{backend}"
                data_dir.mkdir(parents=True, exist_ok=True)
                dl_dir.mkdir(parents=True, exist_ok=True)
                settings = replace(
                    self.settings,
                    storage_backend=backend,
                    data_dir=data_dir,
                    download_dir=dl_dir,
                    local_budget_bytes=6 * unit,
                    min_free_disk_bytes=10 * unit,
                    memory_hard_min_bytes=100,
                    control_interval=3,
                )
                db = TaskDB(db_path)
                self.addCleanup(db.close)
                service = make_service(settings, db)
                service.client = SimpleNamespace(is_connected=lambda: True)
                service.destination_healthy = True
                service.destination_scope = "target"
                service._sample_fresh = lambda: True
                service._destination_ready = lambda: True
                service._enforce_disk_emergency = AsyncMock()
                service._stream_count = lambda: 0
                service.download_window = SimpleNamespace(value=2, update=Mock())
                service.upload_window = SimpleNamespace(value=1, update=Mock())
                service._download_one = AsyncMock()
                service.snapshot = ResourceSnapshot(10.0, 2 * unit, 0, 50 * unit, 0, time.time(), (("disk", 50 * unit),))
                service.monitor = SimpleNamespace(sample=lambda svc=service: svc.snapshot)

                async def run_one_resource_cycle(svc=service, out_dir=data_dir):
                    svc._stop = asyncio.Event()

                    async def stop_after_one(_, target=svc):
                        target._stop.set()

                    with patch("tg2cloud.transfer.scheduler.asyncio.sleep", side_effect=stop_after_one):
                        await _resource_loop(svc)
                    return json.loads((out_dir / "readiness.json").read_text(encoding="utf-8"))

                # Missing-local verification_failed_retained keeps review hold, does not count as
                # confirmed on-disk retained failure, and must not trigger stream fallback.
                ghost, _ = db.create_task(
                    chat_id=settings.allowed_user_id, message_id=1,
                    sender_id=settings.allowed_user_id, media_key=f"g:{backend}",
                    file_name="ghost.bin", file_size=6 * unit,
                )
                ghost_missing = dl_dir / "missing-ghost.bin"
                db.update(
                    ghost["id"], state="verification_failed_retained",
                    local_path=str(ghost_missing), failure_kind="remote_conflict", error="REMOTE_REVIEW: x",
                )
                self.assertEqual(db.used_local_bytes(), 6 * unit)
                self.assertEqual(db.effective_local_bytes(download_dir=dl_dir), 0)
                self.assertEqual(db.retained_failure_usage(download_dir=dl_dir), (0, 0))
                self.assertNotIn("失败保留", service._resource_details())
                report = await run_one_resource_cycle()
                self.assertEqual(report["checks"]["capacity"], "ok")
                self.assertNotIn("budget", report["admission"]["blocked_by"])
                self.assertFalse(service.download_window.update.call_args.kwargs["backlog_pressure"])

                queued_normal, _ = db.create_task(
                    chat_id=settings.allowed_user_id, message_id=2,
                    sender_id=settings.allowed_user_id, media_key=f"q1:{backend}",
                    file_name="normal.bin", file_size=4 * unit,
                )
                with patch("tg2cloud.transfer.scheduler.shutil.disk_usage", return_value=SimpleNamespace(free=50 * unit)):
                    await service._start_downloads()
                await asyncio.gather(*service.download_tasks.values())
                self.assertEqual(db.get(queued_normal["id"])["state"], "reserved")
                self.assertEqual(db.get(queued_normal["id"])["transfer_mode"], "local")
                db.update(queued_normal["id"], state="completed")

                # recover() clears missing local_path on needs_review while preserving state/failure_kind.
                db.recover(dl_dir, task_id=ghost["id"])
                ghost_after = db.get(ghost["id"])
                self.assertEqual(ghost_after["state"], "verification_failed_retained")
                self.assertEqual(ghost_after["failure_kind"], "remote_conflict")
                self.assertIsNone(ghost_after["local_path"])

                # Truncated retained file on disk (128B actual vs 5120B file_size) must count as 128B
                # in both budget admission and resource/readiness observations.
                real_local = dl_dir / "real-retained.bin"
                real_local.write_bytes(b"x" * 128)
                retained, _ = db.create_task(
                    chat_id=settings.allowed_user_id, message_id=3,
                    sender_id=settings.allowed_user_id, media_key=f"r:{backend}",
                    file_name="real.bin", file_size=5 * unit,
                )
                db.update(retained["id"], state="upload_failed_retained", local_path=str(real_local))
                self.assertEqual(db.retained_failure_usage(download_dir=dl_dir), (128, 1))
                self.assertEqual(db.effective_local_bytes(download_dir=dl_dir), 128)
                report = await run_one_resource_cycle()
                self.assertEqual(report["checks"]["capacity"], "ok")
                self.assertFalse(service.download_window.update.call_args.kwargs["backlog_pressure"])

                queued_truncated_ok, _ = db.create_task(
                    chat_id=settings.allowed_user_id, message_id=4,
                    sender_id=settings.allowed_user_id, media_key=f"q_trunc:{backend}",
                    file_name="trunc-ok.bin", file_size=4 * unit,
                )
                with patch("tg2cloud.transfer.scheduler.shutil.disk_usage", return_value=SimpleNamespace(free=50 * unit)):
                    await service._start_downloads()
                await asyncio.gather(*service.download_tasks.values())
                self.assertEqual(db.get(queued_truncated_ok["id"])["state"], "reserved")
                self.assertEqual(db.get(queued_truncated_ok["id"])["transfer_mode"], "local")
                db.update(queued_truncated_ok["id"], state="completed")

                # Retained bytes drive streaming fallback, not active upload pressure.
                real_local.write_bytes(b"y" * (5 * unit))
                self.assertEqual(db.retained_failure_usage(download_dir=dl_dir), (5 * unit, 1))
                self.assertEqual(db.effective_local_bytes(download_dir=dl_dir), 5 * unit)
                self.assertIn("失败保留", service._format_vps_resources())
                self.assertIn("失败保留", service._resource_details())
                self.assertNotIn("已落盘", service._format_vps_resources())
                await run_one_resource_cycle()
                self.assertFalse(service.download_window.update.call_args.kwargs["backlog_pressure"])
                self.assertIn("八成", service._format_vps_resources())
                db.update(retained["id"], state="waiting_upload")
                await run_one_resource_cycle()
                self.assertTrue(service.download_window.update.call_args.kwargs["backlog_pressure"])
                db.update(retained["id"], state="upload_failed_retained")
                readiness.publish(service, {"queued": 1})
                direct_report = json.loads((data_dir / "readiness.json").read_text(encoding="utf-8"))
                self.assertEqual(direct_report["checks"]["capacity"], "ok")

                queued_fb, _ = db.create_task(
                    chat_id=settings.allowed_user_id, message_id=5,
                    sender_id=settings.allowed_user_id, media_key=f"q2:{backend}",
                    file_name="fallback.bin", file_size=4 * unit,
                )
                # Occupied shared upload_window blocks stream fallback cleanly.
                service.upload_tasks[999] = asyncio.create_task(asyncio.sleep(30))
                self.addCleanup(service.upload_tasks[999].cancel)
                with patch("tg2cloud.transfer.scheduler.shutil.disk_usage", return_value=SimpleNamespace(free=50 * unit)):
                    await service._start_downloads()
                self.assertEqual(db.get(queued_fb["id"])["state"], "queued")
                self.assertEqual(db.get(queued_fb["id"])["wait_reason"], "流式任务等待共享上传窗口")

                service.upload_tasks.clear()
                with patch("tg2cloud.transfer.scheduler.shutil.disk_usage", return_value=SimpleNamespace(free=50 * unit)):
                    await service._start_downloads()
                await asyncio.gather(*service.download_tasks.values())
                self.assertEqual(db.get(queued_fb["id"])["state"], "reserved")
                self.assertEqual(db.get(queued_fb["id"])["transfer_mode"], "stream")

        # Active local transfer + truncated retained file shares unified accounting and waits when full.
        active_task, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id, message_id=10,
            sender_id=self.settings.allowed_user_id, media_key="doc:10",
            file_name="active.bin", file_size=4 * unit,
        )
        self.db.update(active_task["id"], state="downloading")
        trunc_retained = self.settings.download_dir / "trunc-active.bin"
        trunc_retained.write_bytes(b"z" * 128)
        retained_extra, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id, message_id=11,
            sender_id=self.settings.allowed_user_id, media_key="doc:11",
            file_name="ret-extra.bin", file_size=5 * unit,
        )
        self.db.update(retained_extra["id"], state="upload_failed_retained", local_path=str(trunc_retained))
        self.assertEqual(self.db.effective_local_bytes(download_dir=self.settings.download_dir), 4 * unit + 128)
        waiting_task, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id, message_id=12,
            sender_id=self.settings.allowed_user_id, media_key="doc:12",
            file_name="wait.bin", file_size=4 * unit,
        )
        ok, reason = self.db.reserve(
            waiting_task["id"], budget_bytes=6 * unit, current_free_bytes=50 * unit,
            minimum_free_bytes=10 * unit, download_dir=self.settings.download_dir,
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "等待本地临时空间额度")

    def test_resource_page_scans_retained_files_once_per_refresh(self):
        path = self.local()
        self.task(state="upload_failed_retained", local_path=str(path))
        self.service.snapshot = None
        with patch.object(sqlite_mod, "_confirmed_local_size", wraps=sqlite_mod._confirmed_local_size) as checked:
            self.assertNotIn("失败保留", self.service._format_vps_resources())
            self.assertEqual(checked.call_count, 1)
            self.assertIn("失败保留", self.service._resource_details())
            self.assertEqual(checked.call_count, 2)
            path.unlink()
            self.assertNotIn("失败保留", self.service._resource_details())
            self.assertEqual(checked.call_count, 3)

    async def test_scheduling_short_circuits_explicit_stream_and_scans_retained_once(self):
        budget = 4096
        settings = replace(
            self.settings,
            local_budget_bytes=budget,
            min_free_disk_bytes=1024,
            memory_hard_min_bytes=100,
        )
        service = make_service(settings, self.db)
        service.destination_healthy = True
        service._sample_fresh = lambda: True
        service._destination_ready = lambda: True
        service._stream_count = lambda: 0
        service.download_window = SimpleNamespace(value=50, update=Mock())
        service.upload_window = SimpleNamespace(value=1, update=Mock())
        service._download_one = AsyncMock()
        service.snapshot = ResourceSnapshot(10.0, 2 * 1024**3, 0, 1024 * 1024, 0, time.time(), (("disk", 1024 * 1024),))

        retained_count = 20
        for idx in range(1, retained_count + 1):
            local_path = settings.download_dir / f"retained-{idx}.bin"
            local_path.write_bytes(b"a" * 256)
            task, _ = self.db.create_task(
                chat_id=settings.allowed_user_id, message_id=idx,
                sender_id=settings.allowed_user_id, media_key=f"ret:{idx}",
                file_name=f"ret-{idx}.bin", file_size=5120,
            )
            self.db.update(task["id"], state="upload_failed_retained", local_path=str(local_path))

        explicit_req, _ = self.db.create_task(
            chat_id=settings.allowed_user_id, message_id=101,
            sender_id=settings.allowed_user_id, media_key="exp:101",
            file_name="explicit.bin", file_size=512,
        )
        self.db.update(explicit_req["id"], transfer_mode="stream")
        oversized_req, _ = self.db.create_task(
            chat_id=settings.allowed_user_id, message_id=102,
            sender_id=settings.allowed_user_id, media_key="exp:102",
            file_name="oversized.bin", file_size=budget + 1024,
        )
        direct_stream, _ = self.db.create_task(
            chat_id=settings.allowed_user_id, message_id=103,
            sender_id=settings.allowed_user_id, media_key="exp:103",
            file_name="direct-stream.bin", file_size=512,
        )
        self.db.update(direct_stream["id"], transfer_mode="stream")

        with patch(
            "tg2cloud.persistence.sqlite._confirmed_local_size",
            wraps=sqlite_mod._confirmed_local_size,
        ) as size_spy:
            ok, _ = self.db.reserve(
                direct_stream["id"],
                budget_bytes=budget,
                current_free_bytes=1024 * 1024,
                minimum_free_bytes=1024,
                download_dir=settings.download_dir,
            )
            self.assertTrue(ok)
            self.assertEqual(size_spy.call_count, 0)

            with patch("tg2cloud.transfer.scheduler.shutil.disk_usage", return_value=SimpleNamespace(free=1024 * 1024)):
                await service._start_downloads()
            await asyncio.gather(*service.download_tasks.values())
            self.assertEqual(size_spy.call_count, 0)
            self.assertEqual(self.db.get(explicit_req["id"])["state"], "reserved")
            self.assertEqual(self.db.get(oversized_req["id"])["state"], "reserved")

        # Mark explicit stream tasks done and occupy the shared upload window so 25 queued normal tasks
        # all traverse _start_downloads() in one round without advancing available_slots.
        self.db.update(explicit_req["id"], state="completed")
        self.db.update(oversized_req["id"], state="completed")
        self.db.update(direct_stream["id"], state="completed")
        service.download_tasks.clear()
        service._stream_count = Mock(return_value=0)
        queued_normal: list[int] = []
        for idx in range(200, 225):
            qtask, _ = self.db.create_task(
                chat_id=settings.allowed_user_id, message_id=idx,
                sender_id=settings.allowed_user_id, media_key=f"q:{idx}",
                file_name=f"q-{idx}.bin", file_size=512,
            )
            queued_normal.append(qtask["id"])
        service.upload_tasks[999] = asyncio.create_task(asyncio.sleep(30))
        self.addCleanup(service.upload_tasks[999].cancel)

        with patch(
            "tg2cloud.persistence.sqlite._confirmed_local_size",
            wraps=sqlite_mod._confirmed_local_size,
        ) as size_spy, patch(
            "tg2cloud.transfer.scheduler.shutil.disk_usage",
            return_value=SimpleNamespace(free=1024 * 1024),
        ):
            await service._start_downloads()

        self.assertEqual(size_spy.call_count, retained_count)
        self.assertLessEqual(service._stream_count.call_count, 1)
        for qid in queued_normal:
            row = self.db.get(qid)
            self.assertEqual(row["state"], "queued")
            self.assertEqual(row["wait_reason"], "流式任务等待共享上传窗口")

        # Verify active_used still increments atomically inside BEGIN IMMEDIATE when retained scan is reused.
        atomic_root = Path(self.temp.name) / "atomic"
        atomic_settings = replace(
            make_settings(atomic_root),
            local_budget_bytes=600,
            min_free_disk_bytes=100,
            memory_hard_min_bytes=100,
        )
        atomic_settings.download_dir.mkdir(parents=True, exist_ok=True)
        atomic_settings.data_dir.mkdir(parents=True, exist_ok=True)
        atomic_db = TaskDB(atomic_settings.data_dir / "atomic.db")
        self.addCleanup(atomic_db.close)
        atomic_service = make_service(atomic_settings, atomic_db)
        atomic_service.destination_healthy = True
        atomic_service._sample_fresh = lambda: True
        atomic_service._destination_ready = lambda: True
        atomic_service._stream_count = lambda: 0
        atomic_service.download_window = SimpleNamespace(value=2, update=Mock())
        atomic_service.upload_window = SimpleNamespace(value=1, update=Mock())
        atomic_service._download_one = AsyncMock()
        atomic_service.snapshot = ResourceSnapshot(10.0, 200 * 1024**2, 0, 10000, 0, time.time(), (("disk", 10000),))

        atomic_ret_file = atomic_settings.download_dir / "ret-128.bin"
        atomic_ret_file.write_bytes(b"r" * 128)
        atomic_ret, _ = atomic_db.create_task(
            chat_id=atomic_settings.allowed_user_id, message_id=1,
            sender_id=atomic_settings.allowed_user_id, media_key="atomic:ret",
            file_name="ret-128.bin", file_size=500,
        )
        atomic_db.update(atomic_ret["id"], state="upload_failed_retained", local_path=str(atomic_ret_file))
        first_q, _ = atomic_db.create_task(
            chat_id=atomic_settings.allowed_user_id, message_id=2,
            sender_id=atomic_settings.allowed_user_id, media_key="atomic:q1",
            file_name="q1.bin", file_size=300,
        )
        second_q, _ = atomic_db.create_task(
            chat_id=atomic_settings.allowed_user_id, message_id=3,
            sender_id=atomic_settings.allowed_user_id, media_key="atomic:q2",
            file_name="q2.bin", file_size=300,
        )
        with patch(
            "tg2cloud.persistence.sqlite._confirmed_local_size",
            wraps=sqlite_mod._confirmed_local_size,
        ) as size_spy, patch(
            "tg2cloud.transfer.scheduler.shutil.disk_usage",
            return_value=SimpleNamespace(free=10000),
        ):
            await atomic_service._start_downloads()
        await asyncio.gather(*atomic_service.download_tasks.values())
        self.assertEqual(size_spy.call_count, 1)
        self.assertEqual(atomic_db.get(first_q["id"])["state"], "reserved")
        self.assertEqual(atomic_db.get(first_q["id"])["transfer_mode"], "local")
        self.assertEqual(atomic_db.get(second_q["id"])["state"], "queued")
        self.assertEqual(atomic_db.get(second_q["id"])["wait_reason"], "等待本地临时空间额度")

    async def test_cross_page_upload_failure_refreshes_retained_usage(self):
        for backend in ("clouddrive2", "openlist"):
            with self.subTest(backend=backend):
                sub_root = Path(self.temp.name) / f"cross-page-{backend}"
                settings = replace(
                    make_settings(sub_root),
                    storage_backend=backend,
                    local_budget_bytes=6144,
                    min_free_disk_bytes=1024,
                    memory_hard_min_bytes=100,
                )
                settings.download_dir.mkdir(parents=True, exist_ok=True)
                settings.data_dir.mkdir(parents=True, exist_ok=True)
                db = TaskDB(settings.data_dir / "cross.db")
                self.addCleanup(db.close)
                service = make_service(settings, db)
                service.destination_healthy = True
                service._sample_fresh = lambda: True
                service._destination_ready = lambda: True
                service._stream_count = lambda: 0
                service.download_window = SimpleNamespace(value=2, update=Mock())
                service.upload_window = SimpleNamespace(value=1, update=Mock())
                service._download_one = AsyncMock()
                service.snapshot = ResourceSnapshot(
                    10.0, 2 * 1024**3, 0, 50 * 1024, 0, time.time(), (("disk", 50 * 1024),)
                )

                active_local = settings.download_dir / "uploading-5120.bin"
                active_local.write_bytes(b"u" * 5120)
                active_up, _ = db.create_task(
                    chat_id=settings.allowed_user_id, message_id=1,
                    sender_id=settings.allowed_user_id, media_key=f"up:{backend}",
                    file_name="uploading.bin", file_size=5120,
                )
                db.update(active_up["id"], state="uploading", local_path=str(active_local))

                queued_ids: list[int] = []
                for idx in range(2, 203):
                    qtask, _ = db.create_task(
                        chat_id=settings.allowed_user_id, message_id=idx,
                        sender_id=settings.allowed_user_id, media_key=f"qp:{backend}:{idx}",
                        file_name=f"qp-{idx}.bin", file_size=4096,
                    )
                    queued_ids.append(qtask["id"])

                yield_calls = 0

                async def sleep_between_pages(_, active_id=active_up["id"], target_db=db):
                    nonlocal yield_calls
                    yield_calls += 1
                    if yield_calls == 2:
                        target_db.update(active_id, state="upload_failed_retained")

                with patch(
                    "tg2cloud.transfer.scheduler.asyncio.sleep",
                    side_effect=sleep_between_pages,
                ), patch(
                    "tg2cloud.persistence.sqlite._confirmed_local_size",
                    wraps=sqlite_mod._confirmed_local_size,
                ) as size_spy, patch(
                    "tg2cloud.transfer.scheduler.shutil.disk_usage",
                    return_value=SimpleNamespace(free=50 * 1024),
                ):
                    await service._start_downloads()
                await asyncio.gather(*service.download_tasks.values())

                self.assertGreaterEqual(yield_calls, 2)
                page2_task = db.get(queued_ids[-1])
                self.assertEqual(page2_task["state"], "reserved")
                self.assertEqual(page2_task["transfer_mode"], "stream")
                self.assertEqual(db.effective_local_bytes(download_dir=settings.download_dir), 5120)
                self.assertEqual(size_spy.call_count, 1)

    async def test_retry_all_prioritizes_retained_uploads_and_buttons_cover_ordinary_and_review(self):
        for idx in range(1, 106):
            stale, _ = self.db.create_task(
                chat_id=self.settings.allowed_user_id, message_id=100 + idx,
                sender_id=self.settings.allowed_user_id, media_key=f"stale:{idx}",
                file_name=f"stale-{idx}.bin", file_size=4,
            )
            self.db.transition(stale["id"], "download_failed", failure_kind="source_access")
        retained_local = self.local()
        retained, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id, message_id=999,
            sender_id=self.settings.allowed_user_id, media_key="retained:999",
            file_name="retained.bin", file_size=4,
        )
        self.db.update(
            retained["id"], state="upload_failed_retained",
            local_path=str(retained_local), failure_kind="network",
        )
        net_buttons = [callback_data(btn) for row in self.service._task_buttons(self.db.get(retained["id"])) for btn in row]
        self.assertIn(f"task:retry:{retained['id']}".encode(), net_buttons)
        self.assertIn(f"task:drop_local:{retained['id']}".encode(), net_buttons)
        self.assertIn(f"task:cancel:{retained['id']}".encode(), net_buttons)

        auth_task, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id, message_id=1000,
            sender_id=self.settings.allowed_user_id, media_key="retained:1000",
            file_name="auth.bin", file_size=4,
        )
        self.db.update(
            auth_task["id"], state="upload_failed_retained",
            local_path=str(retained_local), failure_kind="authentication",
        )
        auth_buttons = [callback_data(btn) for row in self.service._task_buttons(self.db.get(auth_task["id"])) for btn in row]
        self.assertIn(f"task:drop_local:{auth_task['id']}".encode(), auth_buttons)

        await self.service._command_retry(SimpleNamespace(reply=AsyncMock()), ["/retry", "all"])
        self.assertEqual(self.db.get(retained["id"])["state"], "waiting_upload")
        self.assertEqual(self.db.get(stale["id"])["state"], "download_failed")

    async def test_replaced_copy_during_move_is_not_unlinked(self):
        local = self.local()
        task = self.task(state="waiting_upload", local_path=str(local))
        move = self.service.rclone.move

        async def replace_file(source, destination):
            await move(source, destination)
            replacement = local.with_suffix(".new")
            replacement.write_bytes(b"keep")
            replacement.replace(local)

        self.service.rclone.move = replace_file
        await self.service._upload_one(task["id"])
        self.assertEqual(local.read_bytes(), b"keep")
        self.assertEqual(self.db.get(task["id"])["state"], "verification_failed_retained")
        self.assertEqual(self.service.rclone.files, {"example.bin": b"test"})

    async def test_large_task_numbers_rejected_before_sqlite(self):
        event = SimpleNamespace(reply=AsyncMock(), answer=AsyncMock(), edit=AsyncMock())
        huge = str(2**80)
        for command in ("/task " + huge, "/cancel " + huge + " local", "/tasks failed " + huge):
            await self.service._handle_command(event, command)
        event.data = f"task:view:{huge}".encode()
        await self.service._handle_callback(event)
        self.assertTrue(event.answer.await_args.kwargs["alert"])
        self.assertEqual(event.reply.await_count, 3)

    async def test_shared_local_never_uploads_or_removes_either_copy(self):
        local = self.local()
        task = self.task(state="waiting_upload", local_path=str(local))
        other, _ = self.db.create_task(chat_id=9, message_id=23, sender_id=9, file_name="other.bin", file_size=4)
        self.db.update(other["id"], state="upload_failed_retained", local_path=str(local))
        await self.service._upload_one(task["id"])
        self.assertEqual(self.db.get(task["id"])["failure_kind"], "remote_conflict")
        self.assertFalse(self.service.rclone.files)
        self.assertEqual(local.read_bytes(), b"test")

    async def test_confirm_local_rejects_same_size_replacement_and_new_part(self):
        local = self.local()
        task = self.task(state="upload_failed_retained", local_path=str(local))
        tid = task["id"]
        event = SimpleNamespace(reply=AsyncMock())
        for path in (local, self.settings.download_dir / f"{tid}.part"):
            await self.service._offer_drop_local(event, tid)
            token = self.service._drop_local_confirmations[tid]["token"]
            new = path.with_suffix(".new")
            new.write_bytes(b"keep")
            new.replace(path)
            await self.service._confirm_drop_local(event, tid, token)
            self.assertEqual(path.read_bytes(), b"keep")
            self.assertTrue(local.exists())
            self.assertFalse(self.db.get(tid)["cancel_requested"])
            self.assertIn("清理中止", event.reply.call_args.args[0])

    async def test_cancel_checks_scope_and_nested_staging_before_any_delete(self):
        local = self.local()
        task = self.task(state="waiting_upload", local_path=str(local))
        tid = task["id"]
        for base, path in (("changed", f".uploading-{tid}-x"), (self.settings.cd2_target, f"dir/.uploading-{tid}-x")):
            self.db._conn.execute("UPDATE tasks SET target_base=? WHERE id=?", (base, tid))
            self.db.update(tid, state="waiting_upload", failure_kind=None, error=None, remote_temp_path=path)
            self.service.rclone.files[path] = b"keep"
            await self.service._command_cancel(SimpleNamespace(reply=AsyncMock()), ["/cancel", str(tid)])
            self.assertTrue(local.exists())
            self.assertFalse(self.service.rclone.removed)
            self.assertEqual(self.db.get(tid)["failure_kind"], "remote_conflict")

    async def test_orphan_cleanup_rechecks_size_and_other_task_final(self):
        event = SimpleNamespace(reply=AsyncMock())
        fake = self.service.rclone
        path = ".uploading-99-synthetic"
        fake.files[path] = b"keep"
        def scan(size):
            return StagingScan([(99, path)], 1, 1, sizes={path:size})
        fake.list_staging_objects = AsyncMock(side_effect=[scan(1), scan(4), scan(4), scan(4)])
        for claimed in (False, True):
            await self.service._command_orphans(event, ["/orphans", "clean"])
            token = self.service._orphan_cleanup_plan["token"]
            if claimed:
                self.task(state="completed", remote_final_path=path)
            await self.service._confirm_orphan_cleanup(event, token)
            self.assertFalse(fake.removed)

    async def test_new_upload_never_overwrites_existing_untracked_staging(self):
        task = self.task(state="waiting_upload", local_path=str(self.local()))
        temp = self.db.staging_name(task["id"], task["file_name"])
        self.service.rclone.files[temp] = b"keep"
        await self.service._upload_one(task["id"])
        self.assertEqual(self.service.rclone.files, {temp: b"keep", "example.bin": b"test"})

    async def test_stale_cancel_button_cannot_cancel_requeued_task(self):
        task = self.task(state="queued")
        tid = task["id"]
        event = SimpleNamespace(answer=AsyncMock(), edit=AsyncMock(), data=f"task:cancel:{tid}".encode())
        await self.service._handle_callback(event)
        event.data = callback_data(event.edit.await_args.kwargs["buttons"][0][0])
        self.db.transition(tid, "reserved")
        self.db.transition(tid, "queued")
        await self.service._handle_callback(event)
        self.assertEqual(self.db.get(tid)["state"], "queued")
        self.assertIn("过期", event.edit.await_args.args[0])

    async def test_drop_local_requires_confirmation_keeps_remote_protected_and_frees_budget(self):
        local = self.local()
        task = self.task(
            state="upload_failed_retained",
            local_path=str(local),
            remote_final_path="example.bin",
            failure_kind="remote_conflict",
            error="REMOTE_REVIEW: conflict",
        )
        own_temp = f".uploading-{task['id']}-example.bin"
        self.db.update(task["id"], remote_temp_path=own_temp)
        task = self.db.get(task["id"])
        self.service.rclone.files[own_temp] = b"pa"
        self.service.rclone.files["example.bin"] = b"user-data"

        # Task buttons offer drop_local alongside recover, never plain cancel.
        buttons = [callback_data(btn) for row in self.service._task_buttons(task) for btn in row]
        self.assertIn(f"task:drop_local:{task['id']}".encode(), buttons)
        self.assertNotIn(f"task:cancel:{task['id']}".encode(), buttons)

        # Foreign caller cannot invoke /cancel <id> local.
        foreign = self.db.create_task(
            chat_id=999, message_id=901, sender_id=999, media_key="foreign:901", file_name="x.bin", file_size=4,
        )[0]
        foreign_local = self.settings.download_dir / "foreign.bin"
        foreign_local.write_bytes(b"keep")
        self.db.update(foreign["id"], state="upload_failed_retained", local_path=str(foreign_local))
        foreign_reply = AsyncMock()
        await self.service._handle_command(SimpleNamespace(reply=foreign_reply), f"/cancel {foreign['id']} local")
        self.assertIn("没有找到这个任务", foreign_reply.call_args.args[0])
        self.assertTrue(local.exists())
        self.assertEqual(self.db.used_local_bytes(), 8)

        self.service.snapshot = ResourceSnapshot(10.0, 2 * 1024**3, 0, 50 * 1024**3, 0, time.time(), (("disk", 50 * 1024**3),))
        self.assertIn("失败保留", self.service._resource_details())
        self.assertNotIn("失败保留", self.service._format_vps_resources())

        reply = AsyncMock()
        await self.service._command_cancel(SimpleNamespace(reply=reply), ["/cancel", str(task["id"]), "local"])
        self.assertTrue(local.exists())
        plan = self.service._drop_local_confirmations[task["id"]]
        self.assertIn(plan["token"], reply.call_args.args[0])

        # Wrong, empty, and non-ASCII tokens leave file and plan intact.
        for bad_token in ("", "wrong-tok", "中文确认码"):
            err_reply = AsyncMock()
            await self.service._command_cancel(
                SimpleNamespace(reply=err_reply), ["/cancel", str(task["id"]), "local", bad_token],
            )
            self.assertIn("清理确认码不正确", err_reply.call_args.args[0])
            self.assertTrue(local.exists())
        self.assertIn(task["id"], self.service._drop_local_confirmations)

        # Valid confirmation deletes local file, preserves & protects remote objects, frees task's budget.
        await self.service._command_cancel(
            SimpleNamespace(reply=AsyncMock()), ["/cancel", str(task["id"]), "local", plan["token"]],
        )
        updated = self.db.get(task["id"])
        self.assertEqual(updated["state"], "cancelled")
        self.assertIsNone(updated["local_path"])
        self.assertFalse(local.exists())
        self.assertEqual(self.db.used_local_bytes(), 4)
        self.assertEqual(self.service.rclone.removed, [])
        self.assertTrue(self.db.protected_remote(own_temp))
        self.assertTrue(self.db.protected_remote("example.bin"))
        self.assertFalse(self.service._is_orphan_staging(task["id"], own_temp))
        self.db.update(foreign["id"], state="cancelled", local_path=None)
        self.assertNotIn("失败保留", self.service._resource_details())

    async def test_drop_local_prevalidates_candidates_and_handles_commit_or_crash_recovery(self):
        # 1. Directory .part blocking step 2 must abort BEFORE touching complete local file.
        local = self.local()
        task = self.task(state="upload_failed_retained", local_path=str(local))
        part_dir = self.settings.download_dir / f"{task['id']}.part"
        part_dir.mkdir()
        await self.service._command_cancel(SimpleNamespace(reply=AsyncMock()), ["/cancel", str(task["id"]), "local"])
        plan = self.service._drop_local_confirmations[task["id"]]
        dir_reply = AsyncMock()
        await self.service._command_cancel(
            SimpleNamespace(reply=dir_reply), ["/cancel", str(task["id"]), "local", plan["token"]],
        )
        self.assertTrue(local.is_file())
        self.assertTrue(part_dir.is_dir())
        self.assertEqual(self.db.get(task["id"])["state"], "upload_failed_retained")
        self.assertEqual(self.db.get(task["id"])["cancel_requested"], 0)
        self.assertIn("清理中止", dir_reply.call_args.args[0])
        part_dir.rmdir()

        # 2. Outside path / real or mocked symlink must abort cleanly without echoing host path.
        outside = Path(self.temp.name) / "outside.bin"
        outside.write_bytes(b"keep-me")
        self.db.update(task["id"], local_path=str(outside))
        await self.service._command_cancel(SimpleNamespace(reply=AsyncMock()), ["/cancel", str(task["id"]), "local"])
        plan = self.service._drop_local_confirmations[task["id"]]
        reply = AsyncMock()
        await self.service._command_cancel(SimpleNamespace(reply=reply), ["/cancel", str(task["id"]), "local", plan["token"]])
        self.assertTrue(outside.exists())
        self.assertEqual(self.db.get(task["id"])["state"], "upload_failed_retained")
        self.assertEqual(self.db.get(task["id"])["cancel_requested"], 0)
        self.assertIn("清理中止", reply.call_args.args[0])
        self.assertNotIn(str(outside), reply.call_args.args[0])

        link_path = self.settings.download_dir / f"{task['id']}-sym.bin"
        created_real_symlink = False
        try:
            link_path.symlink_to(outside)
            created_real_symlink = True
        except (OSError, NotImplementedError):
            link_path.write_bytes(b"placeholder")
        self.db.update(task["id"], local_path=str(link_path))
        await self.service._command_cancel(SimpleNamespace(reply=AsyncMock()), ["/cancel", str(task["id"]), "local"])
        sym_plan = self.service._drop_local_confirmations[task["id"]]
        sym_reply = AsyncMock()
        if created_real_symlink:
            await self.service._command_cancel(
                SimpleNamespace(reply=sym_reply), ["/cancel", str(task["id"]), "local", sym_plan["token"]],
            )
        else:
            with patch.object(Path, "is_symlink", autospec=True, side_effect=lambda p: p == link_path):
                await self.service._command_cancel(
                    SimpleNamespace(reply=sym_reply), ["/cancel", str(task["id"]), "local", sym_plan["token"]],
                )
        self.assertTrue(outside.exists())
        self.assertIn("符号链接", sym_reply.call_args.args[0])
        self.assertEqual(self.db.get(task["id"])["cancel_requested"], 0)
        link_path.unlink(missing_ok=True)

        # 3. DB commit failure after deleting local file keeps durable drop intent,
        # and restart recover() finalizes archive + retained_objects protection!
        commit_task, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id, message_id=905,
            sender_id=self.settings.allowed_user_id, media_key="commit:905", file_name="v.bin", file_size=4,
        )
        commit_local = self.settings.download_dir / f"{commit_task['id']}-v.bin"
        commit_local.write_bytes(b"test")
        commit_temp = f".uploading-{commit_task['id']}-v.bin"
        self.db.update(
            commit_task["id"], state="upload_failed_retained",
            local_path=str(commit_local), remote_temp_path=commit_temp, remote_final_path="v.bin",
            failure_kind="remote_conflict", error="REMOTE_REVIEW: conflict",
        )
        await self.service._command_cancel(SimpleNamespace(reply=AsyncMock()), ["/cancel", str(commit_task["id"]), "local"])
        cplan = self.service._drop_local_confirmations[commit_task["id"]]
        creply = AsyncMock()
        with patch.object(self.db, "finish_drop_retained_local", side_effect=sqlite3.OperationalError("disk I/O")):
            await self.service._command_cancel(
                SimpleNamespace(reply=creply), ["/cancel", str(commit_task["id"]), "local", cplan["token"]],
            )
        self.assertFalse(commit_local.exists())
        self.assertIn("清理未完成", creply.call_args.args[0])
        mid = self.db.get(commit_task["id"])
        self.assertEqual(mid["cancel_requested"], 1)
        self.assertEqual(mid["wait_reason"], "正在按用户确认清理本地保留副本")

        self.db.recover(self.settings.download_dir, task_id=commit_task["id"])
        finalized = self.db.get(commit_task["id"])
        self.assertEqual(finalized["state"], "cancelled")
        self.assertEqual(finalized["cancel_requested"], 0)
        self.assertIsNone(finalized["local_path"])
        self.assertTrue(self.db.protected_remote(commit_temp))
        self.assertTrue(self.db.protected_remote("v.bin"))

        # 4. Mid-drop_local crash BEFORE local delete unlocks cancel_requested safely on recover().
        precrash, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id, message_id=906,
            sender_id=self.settings.allowed_user_id, media_key="pre:906", file_name="pre.bin", file_size=4,
        )
        precrash_local = self.settings.download_dir / f"{precrash['id']}-pre.bin"
        precrash_local.write_bytes(b"keep")
        self.db.update(
            precrash["id"], state="upload_failed_retained", local_path=str(precrash_local),
            cancel_requested=1, wait_reason="正在按用户确认清理本地保留副本",
        )
        rec = self.db.recover(self.settings.download_dir, task_id=precrash["id"])
        self.assertEqual(rec["failed"], 1)
        self.assertEqual(self.db.get(precrash["id"])["cancel_requested"], 0)
        self.assertEqual(self.db.get(precrash["id"])["state"], "upload_failed_retained")
        self.assertTrue(precrash_local.exists())

    async def test_cancel_failed_batches_only_pure_download_failures_with_revision_guard(self):
        pure_a, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id, message_id=201,
            sender_id=self.settings.allowed_user_id, media_key="p:1", file_name="a.bin", file_size=4,
        )
        requeued_dl, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id, message_id=202,
            sender_id=self.settings.allowed_user_id, media_key="p:2", file_name="b.bin", file_size=4,
        )
        refailed_rev, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id, message_id=203,
            sender_id=self.settings.allowed_user_id, media_key="p:3", file_name="b2.bin", file_size=4,
        )
        retained_task, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id, message_id=204,
            sender_id=self.settings.allowed_user_id, media_key="p:4", file_name="c.bin", file_size=4,
        )
        review_dl, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id, message_id=205,
            sender_id=self.settings.allowed_user_id, media_key="p:5", file_name="d.bin", file_size=4,
        )
        foreign, _ = self.db.create_task(
            chat_id=999, message_id=206,
            sender_id=999, media_key="p:6", file_name="e.bin", file_size=4,
        )
        local = self.local()
        self.db.transition(pure_a["id"], "download_failed", failure_kind="source_access")
        self.db.transition(requeued_dl["id"], "download_failed", failure_kind="network")
        self.db.transition(refailed_rev["id"], "download_failed", failure_kind="network")
        self.db.update(retained_task["id"], state="upload_failed_retained", local_path=str(local))
        self.db.transition(review_dl["id"], "download_failed", failure_kind="remote_conflict", error="REMOTE_REVIEW: x")
        self.db.transition(foreign["id"], "download_failed", failure_kind="source_access")

        prep_reply = AsyncMock()
        await self.service._command_cancel(SimpleNamespace(reply=prep_reply), ["/cancel", "failed"])
        plan = self.service._failed_cleanup_plans[self.settings.allowed_user_id]
        self.assertIn(plan["token"], prep_reply.call_args.args[0])

        # Before confirmation: one task requeues & creates a new .part; another refails with new revision & .part.
        self.db.requeue(
            requeued_dl["id"], sender_id=self.settings.allowed_user_id,
            expected_updated_at=self.db.get(requeued_dl["id"])["updated_at"], local_complete=False,
        )
        part_requeued = self.settings.download_dir / f"{requeued_dl['id']}.part"
        part_requeued.write_bytes(b"new-download-part")

        self.db.requeue(
            refailed_rev["id"], sender_id=self.settings.allowed_user_id,
            expected_updated_at=self.db.get(refailed_rev["id"])["updated_at"], local_complete=False,
        )
        self.db.transition(refailed_rev["id"], "download_failed", failure_kind="network")
        part_refailed = self.settings.download_dir / f"{refailed_rev['id']}.part"
        part_refailed.write_bytes(b"new-refail-part")

        # Non-ASCII / wrong token must not raise TypeError and must keep the plan intact.
        for bad in ("中文", "bad"):
            err = AsyncMock()
            await self.service._command_cancel(SimpleNamespace(reply=err), ["/cancel", "failed", bad])
            self.assertIn("清理确认码不正确", err.call_args.args[0])

        done_reply = AsyncMock()
        await self.service._command_cancel(SimpleNamespace(reply=done_reply), ["/cancel", "failed", plan["token"]])
        self.assertEqual(self.db.get(pure_a["id"])["state"], "cancelled")
        self.assertEqual(self.db.get(requeued_dl["id"])["state"], "queued")
        self.assertTrue(part_requeued.exists())
        self.assertEqual(self.db.get(refailed_rev["id"])["state"], "download_failed")
        self.assertTrue(part_refailed.exists())
        self.assertEqual(self.db.get(retained_task["id"])["state"], "upload_failed_retained")
        self.assertEqual(self.db.get(review_dl["id"])["state"], "download_failed")
        self.assertEqual(self.db.get(foreign["id"])["state"], "download_failed")
        self.assertTrue(local.exists())

    async def test_confirmation_tokens_reject_non_ascii_empty_and_replay_safely(self):
        self.service._orphan_cleanup_plan = {
            "token": "abcdef",
            "expires_at": time.monotonic() + 300,
            "objects": (),
        }
        for bad in ("", "中文测试", "000000"):
            orphan_reply = AsyncMock()
            await self.service._confirm_orphan_cleanup(SimpleNamespace(reply=orphan_reply), bad)
            self.assertIn("不正确", orphan_reply.call_args.args[0])
        self.assertIsNotNone(self.service._orphan_cleanup_plan)

        task = self.task(state="cancelled")
        ev = SimpleNamespace(reply=AsyncMock(), edit=AsyncMock())
        await self.service._offer_recovery(ev, task["id"])
        rec_token = self.service._recovery_confirmations[task["id"]]["token"]
        await self.service._confirm_recovery(ev, task["id"], "中文恢复")
        self.assertEqual(self.db.get(task["id"])["state"], "cancelled")
        await self.service._confirm_recovery(ev, task["id"], rec_token)
        self.assertEqual(self.db.get(task["id"])["state"], "queued")
        await self.service._confirm_recovery(ev, task["id"], rec_token)
        self.assertIn("失效", ev.edit.call_args.args[0])

        qtask, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id, message_id=301,
            sender_id=self.settings.allowed_user_id, media_key="q:301", file_name="q.bin", file_size=4,
        )
        cb_event = SimpleNamespace(
            data=f"task:cancel:{qtask['id']}".encode(), answer=AsyncMock(), edit=AsyncMock(),
        )
        await self.service._handle_callback(cb_event)
        cancel_tok = self.service._cancel_confirmations[qtask["id"]]["token"]
        bad_cb = SimpleNamespace(
            data=f"task:cancel_yes:{qtask['id']}:中文".encode(), answer=AsyncMock(), edit=AsyncMock(),
        )
        with patch.object(self.service, "_edit_callback", new=AsyncMock()) as edit_cb:
            await self.service._handle_callback(bad_cb)
        edit_cb.assert_not_awaited()
        self.assertIn("失效", bad_cb.answer.call_args.args[0])
        self.assertIn(qtask["id"], self.service._cancel_confirmations)
        await self.service._handle_callback(
            SimpleNamespace(data=f"task:cancel_yes:{qtask['id']}:000000".encode(), answer=AsyncMock(), edit=AsyncMock()),
        )
        self.assertIn(qtask["id"], self.service._cancel_confirmations)
        self.assertEqual(len(cancel_tok), 6)

        rtask, _ = self.db.create_task(
            chat_id=self.settings.allowed_user_id, message_id=302,
            sender_id=self.settings.allowed_user_id, media_key="q:302", file_name="r.bin", file_size=4,
        )
        rloc = self.settings.download_dir / f"{rtask['id']}-r.bin"
        rloc.write_bytes(b"keep")
        self.db.update(rtask["id"], state="upload_failed_retained", local_path=str(rloc))
        await self.service._offer_drop_local(SimpleNamespace(reply=AsyncMock(), edit=AsyncMock()), rtask["id"], edit=True)
        dl_ev = SimpleNamespace(reply=AsyncMock(), edit=AsyncMock())
        await self.service._confirm_drop_local(dl_ev, rtask["id"], "中文", edit=True)
        self.assertIn("不正确", dl_ev.edit.call_args.args[0])
        self.assertTrue(rloc.exists())
        self.assertIn(rtask["id"], self.service._drop_local_confirmations)


class ScanTests(unittest.IsolatedAsyncioTestCase):
    async def read(self, data: bytes, code=0):
        stream = asyncio.StreamReader()
        stream.feed_data(data)
        stream.feed_eof()
        scan = StagingScan()
        process = SimpleNamespace(stdout=stream, wait=AsyncMock(return_value=code))
        await RcloneClient._read_staging(process, scan)
        return scan

    async def test_more_than_ten_thousand_and_path_scope(self):
        items = [{"Name": f"normal-{i}"} for i in range(10001)]
        items += [{"Name": ".uploading-42-example", "Size": 42}, {"Name": ".uploading-43-../other"},
                  {"Name": ".uploading-44-file", "Path": "outside/.uploading-44-file"}]
        scan = await self.read(json.dumps(items).encode())
        self.assertEqual(scan.checked, 10004)
        self.assertEqual(scan.objects, [(42, ".uploading-42-example")])
        self.assertEqual(scan.sizes, {".uploading-42-example": 42})
        self.assertTrue(scan.complete)

    async def test_truncated_invalid_large_and_failed_lists_rejected(self):
        for data in (b'[', b'[]secret', b'[{"Name":"x"},]', b'["not-an-object"]', b'[{"Name":"' + b'x' * (1024 * 1024 + 1)):
            with self.subTest(length=len(data)), self.assertRaises(ValueError):
                await self.read(data)
        with self.assertRaises(ValueError):
            await self.read(b'[]', code=1)

    async def test_candidate_bound_does_not_report_complete(self):
        items = [{"Name": f".uploading-{i + 1}-test"} for i in range(20001)]
        with self.assertRaisesRegex(ValueError, "candidate limit"):
            await self.read(json.dumps(items).encode())

    async def test_timeout_kills_process_and_returns_incomplete(self):
        with tempfile.TemporaryDirectory() as folder:
            client = RcloneClient(make_settings(Path(folder)))
            client.ensure_config = AsyncMock()
            stderr = asyncio.StreamReader()
            stderr.feed_eof()
            process = SimpleNamespace(stderr=stderr, returncode=None, wait=AsyncMock(return_value=1), kill=lambda: None)
            client._read_staging = AsyncMock(side_effect=TimeoutError())
            with patch("tg2cloud.storage.rclone.asyncio.create_subprocess_exec", new=AsyncMock(return_value=process)), \
                    patch.object(process, "kill") as kill:
                result = await client.list_staging_objects()
            self.assertFalse(result.complete)
            kill.assert_called_once()


class StabilityRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_failure_kind_downloaded_normalization_staging_resume_and_abort(self):
        from tg2cloud.domain.errors import RemoteReviewRequired, failure_kind
        from tg2cloud.storage.openlist import OpenListCommit
        from tg2cloud.storage.rclone import RcloneUploadStream
        from tg2cloud.transfer.actions import _hold_cancel_conflict
        from tg2cloud.transfer.scheduler import _upload_finished

        for text in (".uploading-409-movie.mp4", "409-movie.mp4", "rclone.go:539 failed", "task #409 timeout"):
            self.assertEqual(failure_kind(text), "network", text)
        self.assertEqual(failure_kind("HTTP 409 Conflict"), "remote_conflict")
        for text, kind in (("status:429", "rate_limited"), ("status:409", "remote_conflict"),
                           ("HTTP/1.1 401 Unauthorized", "authentication"), ("HTTP:403", "permission"),
                           ("status code=412", "remote_conflict"), ("status:503", "server"),
                           ("status:4290", "network"), ("status:409-sample", "network"),
                           ("task #409 rclone.go:539 HTTP status:429", "rate_limited")):
            self.assertEqual(failure_kind(text), kind, text)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            settings = make_settings(root)
            db = TaskDB(root / "tg115.db")
            try:
                # downloaded task normalizes to waiting_upload and protects staging_resume on retries.
                local = settings.download_dir / "1-test.bin"
                local.write_bytes(b"abcd")
                t1, _ = db.create_task(chat_id=1, message_id=1, sender_id=settings.allowed_user_id, file_name="test.bin",
                                       file_size=4, target_base=settings.cd2_target)
                db.update(t1["id"], state="downloaded", transfer_mode="local", local_path=str(local),
                          remote_temp_path=".uploading-1-test.bin", remote_path=".uploading-1-test.bin")
                db._conn.execute(
                    "INSERT INTO task_recoveries(task_id,happened_at,operation,previous) VALUES(?,?,?,?)",
                    (t1["id"], time.time(), "resume_staging", "{}"),
                )
                service = make_service(settings, db=db)
                service.rclone = FakeRclone()
                service.rclone.exists = AsyncMock(return_value=False)
                service.rclone.upload = AsyncMock(side_effect=OSError("transient"))
                service._notify = AsyncMock()
                await service._upload_one(t1["id"])
                after_t1 = db.get(t1["id"])
                self.assertEqual(after_t1["state"], "upload_failed_retained")
                self.assertEqual(after_t1["failure_kind"], "remote_conflict")
                self.assertFalse(service._retry_task(after_t1))
                self.assertNotIn(t1["id"], [row["id"] for row in db.list_retryable_failures()])

                # _hold_cancel_conflict refreshes task_events timestamp for same-state retention grace.
                db._conn.execute("DELETE FROM task_events WHERE task_id=?", (t1["id"],))
                db._conn.execute(
                    "INSERT INTO task_events(task_id,old_state,new_state,happened_at) VALUES(?,?,?,?)",
                    (t1["id"], "uploading", "upload_failed_retained", 10.0),
                )
                _hold_cancel_conflict(db, db.get(t1["id"]))
                self.assertGreater(db.events(t1["id"], limit=1)[0]["happened_at"], 1000.0)

                # _retry_task keeps cancel_requested=1 if requeue fails quota admission.
                t2, _ = db.create_task(chat_id=1, message_id=2, sender_id=1, file_name="q.bin", file_size=4)
                db.transition(t2["id"], "download_failed", failure_kind="network")
                db.update(t2["id"], cancel_requested=1)
                with patch.object(db, "requeue", return_value=False):
                    self.assertFalse(service._retry_task(db.get(t2["id"])))
                self.assertEqual(db.get(t2["id"])["cancel_requested"], 1)

                # _upload_finished releases quota_slots cleanly.
                t3, _ = db.create_task(chat_id=1, message_id=3, sender_id=1, file_name="s.bin", file_size=4)
                db.transition(t3["id"], "reserved", transfer_mode="local")
                db.transition(t3["id"], "downloading")
                db.transition(t3["id"], "waiting_upload")
                self.assertTrue(db.admit_upload(t3["id"]))
                _upload_finished(service, t3["id"])
                self.assertIsNone(db._conn.execute("SELECT 1 FROM quota_slots WHERE task_id=?", (t3["id"],)).fetchone())

                # OpenListCommit checks remote_claimed on reused final path.
                db.update(t2["id"], state="completed", remote_final_path="claimed.mp4")
                db.update(t3["id"], remote_final_path="claimed.mp4")
                ol_svc = SimpleNamespace(db=db, rclone=SimpleNamespace(exists=AsyncMock(return_value=False)),
                                         _finalize_lock=asyncio.Lock())
                with self.assertRaises(RemoteReviewRequired):
                    await OpenListCommit().begin(ol_svc, t3["id"], {"remote_final_path": "claimed.mp4"}, "claimed.mp4", "uploading", "")

                # RcloneUploadStream.abort closes stdin and kills child on cancel.
                stdin = SimpleNamespace(close=lambda: setattr(stdin, "closed", True), closed=False)
                proc = SimpleNamespace(
                    stdin=stdin, stdout=None, stderr=None, returncode=None,
                    terminate=lambda: None,
                    kill=lambda: setattr(proc, "killed", True),
                    wait=AsyncMock(side_effect=[asyncio.CancelledError()]),
                )
                stream = RcloneUploadStream(proc)
                with self.assertRaises(asyncio.CancelledError):
                    await stream.abort()
                self.assertTrue(stdin.closed)
                self.assertTrue(getattr(proc, "killed", False))
            finally:
                db.close()
