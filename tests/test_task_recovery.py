"""Offline recovery regressions using real SQLite and bounded streaming fixtures."""
from __future__ import annotations

import asyncio
import json
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from test_scenarios import FakeRclone, make_service, make_settings
from test_telethon_compat import callback_data

from tg2cloud.domain.errors import StagingScan, failure_kind
from tg2cloud.monitoring.resources import ResourceSnapshot
from tg2cloud.persistence.sqlite import TaskDB
from tg2cloud.storage.rclone import RcloneClient, RcloneError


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
        items += [{"Name": ".uploading-42-example"}, {"Name": ".uploading-43-../other"},
                  {"Name": ".uploading-44-file", "Path": "outside/.uploading-44-file"}]
        scan = await self.read(json.dumps(items).encode())
        self.assertEqual(scan.checked, 10004)
        self.assertEqual(scan.objects, [(42, ".uploading-42-example")])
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
