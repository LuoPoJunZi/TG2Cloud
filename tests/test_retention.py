"""Retained-copy policies, interrupted cleanup and private Bot controls."""
from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from test_scenarios import make_service, make_settings
from test_telethon_compat import callback_data

from tg2cloud.domain.actors import user_scope
from tg2cloud.persistence.retention import CLEANED, Policy
from tg2cloud.persistence.sqlite import TaskDB
from tg2cloud.telegram import planning
from tg2cloud.telegram import retention as ui
from tg2cloud.transfer import retention


class RetentionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.settings = replace(make_settings(self.root), min_free_disk_bytes=50)
        self.db = TaskDB(self.settings.data_dir / "tg115.db")
        self.addCleanup(self.db.close)
        self.actor = self.settings.allowed_user_id
        self.owner = make_service(self.settings, self.db)
        self.owner.client = NS(send_message=AsyncMock())
        self.owner.rclone = NS(remove=AsyncMock(), exists=AsyncMock())
        self.now = time.time()
        self.seq = 0

    def add(self, hours=25, *, sender=None, state="upload_failed_retained", **fields):
        self.seq += 1
        task, _ = self.db.create_task(
            sender_id=sender or self.actor, chat_id=sender or self.actor, message_id=self.seq,
            file_name="example.bin", file_size=4,
        )
        tid = task["id"]
        path = self.settings.download_dir / f"{tid}-example.bin"
        path.write_bytes(b"data")
        with patch("tg2cloud.persistence.sqlite.time.time", return_value=self.now - hours * 3600):
            self.db.update(tid, state=state, local_path=str(path), **fields)
        return tid, path

    def configure(self, mode="smart", hours=24, notify=True):
        store = self.db.retention
        policy = store.policy(self.actor)
        self.assertTrue(store.save(self.actor, policy.revision, mode=mode, hours=hours, notify=notify))
        return store.policy(self.actor)

    def disk(self, free):
        return NS(free=free, total=1000)

    def review_policy(self, hours=24):
        store = self.db.retention
        self.assertTrue(store.save(self.actor, store.policy(self.actor).revision, mode="smart", hours=hours,
                                   notify=True, review_auto=True))
        return store.policy(self.actor)

    async def test_review_opt_in_is_separate_persistent_and_legacy_readable(self):
        import json
        policy = self.configure("smart")
        self.assertFalse(policy.review_auto)
        policy = self.review_policy()
        with self.assertRaises(ValueError):
            self.db.retention.save(self.actor, policy.revision, mode="timed", hours=24, notify=True, review_auto=True)
        reopened = TaskDB(self.db.path)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.retention.policy(self.actor), policy)
        self.assertFalse(reopened.retention.policy(321).review_auto)
        key = f"retention.v1:{self.actor}"
        row = self.db._conn.execute("SELECT value FROM service_meta WHERE key=?", (key,)).fetchone()
        settings = json.loads(row[0])
        self.assertEqual(set(settings), {"mode", "revision", "hours", "notify"})
        settings["revision"] = "legacy"
        self.db._conn.execute("UPDATE service_meta SET value=? WHERE key=?", (json.dumps(settings), key))
        self.assertFalse(reopened.retention.policy(self.actor).review_auto)

    async def test_review_age_not_shortened_by_low_space_or_normal_deadline(self):
        for hours, threshold in ((24, 72), (108, 108)):
            policy = self.review_policy(hours)
            _, old = self.add(threshold, failure_kind="remote_conflict")
            _, young = self.add(threshold - 1, error="MOVE_UNCERTAIN: fixture")
            _, normal = self.add(2)
            with patch.object(retention.shutil, "disk_usage", return_value=self.disk(10)):
                result = await retention.clean(self.owner, policy, now=self.now)
            self.assertEqual(result.count, 2)
            self.assertFalse(old.exists())
            self.assertTrue(young.exists())
            self.assertFalse(normal.exists())
            self.assertIn("review_due", result.reasons)
        self.owner.rclone.remove.assert_not_awaited()
        self.owner.rclone.exists.assert_not_awaited()

    async def test_force_requires_correct_scope_and_keeps_remote_references(self):
        policy = self.configure("manual")
        tid, path = self.add(1, failure_kind="remote_conflict", remote_final_path="target.bin",
                             remote_temp_path=".uploading-1-temp.bin", remote_path="legacy.bin")
        _, verification = self.add(1, state="verification_failed_retained")
        _, normal = self.add(1)
        copies = list(retention.copies(self.owner, self.now))
        review = retention.preview(copies, "review")
        self.assertEqual(len(review), 2)
        self.assertEqual((await retention.clean(self.owner, policy, confirmed=review)).count, 0)
        result = await retention.clean(self.owner, policy, confirmed=review, scope="review")
        self.assertEqual((result.count, result.size), (2, 8))
        self.assertTrue(normal.exists())
        self.assertFalse(path.exists() or verification.exists())
        self.assertEqual(self.db.get(tid)["state"], "cancelled")
        for remote in ("target.bin", ".uploading-1-temp.bin", "legacy.bin"):
            self.assertTrue(self.db.protected_remote(remote))
        self.assertEqual(self.db.retention.history(self.actor)[0][2]["reason"], "review_now")
        self.owner.rclone.remove.assert_not_awaited()
        self.owner.rclone.exists.assert_not_awaited()

    async def test_review_claim_rechecks_age_opt_in_and_policy_revision(self):
        tid, path = self.add(2, failure_kind="remote_conflict")
        def claim(policy, reason):
            return self.db.claim_drop_retained_local(tid, sender_id=self.actor,
                expected_updated_at=self.db.get(tid)["updated_at"], cleanup_reason=reason, policy_revision=policy.revision)
        self.assertIsNone(claim(self.configure(), "review_due"))
        enabled = self.review_policy()
        self.assertIsNone(claim(enabled, "now"))
        self.assertIsNone(claim(enabled, "review_due"))
        self.configure("manual")
        self.assertIsNone(claim(enabled, "review_now"))
        self.assertTrue(path.exists())

    async def test_protected_copies_never_enter_all_including_changed_pin_and_replacement(self):
        policy = self.review_policy()
        tid, pinned = self.add(100, failure_kind="remote_conflict")
        busy, active = self.add(100, failure_kind="remote_conflict")
        self.owner.upload_tasks[busy] = object()
        _, retry = self.add(100, failure_kind="remote_conflict", next_retry_at=self.now + 1000)
        _, member = self.add(100, sender=99, failure_kind="remote_conflict")
        _, replaced = self.add(100, failure_kind="remote_conflict")
        _, cancel = self.add(100, cancel_requested=1)
        items = retention.preview(retention.copies(self.owner, self.now), "all")
        self.assertEqual(len(items), 2)
        self.assertTrue(self.db.retention.protect(self.actor, tid, self.db.get(tid)["updated_at"], True))
        replaced.write_bytes(b"replacement")
        result = await retention.clean(self.owner, policy, confirmed=items, scope="all")
        self.assertEqual(result.count, 0)
        self.assertTrue(all(p.exists() for p in (pinned, active, retry, member, replaced, cancel)))
        self.assertIsNone(self.db.claim_drop_retained_local(tid, sender_id=self.actor,
                          expected_updated_at=self.db.get(tid)["updated_at"]))

    async def test_review_interrupted_after_unlink_preserves_history_on_restart(self):
        policy = self.review_policy()
        tid, path = self.add(80, remote_final_path="keep.bin")
        with patch.object(self.db, "finish_drop_retained_local", side_effect=sqlite3.OperationalError("fixture")):
            result = await retention.clean(self.owner, policy, now=self.now)
        self.assertEqual(result.skipped, 1)
        self.assertFalse(path.exists())
        self.assertTrue(self.db.get(tid)["cancel_requested"])
        self.db.recover(self.settings.download_dir)
        self.assertEqual(self.db.get(tid)["state"], "cancelled")
        self.assertTrue(self.db.protected_remote("keep.bin"))
        self.assertEqual(self.db.retention.history(self.actor)[0][2]["reason"], "review_due")

    async def test_bot_explicit_confirmation_for_review_and_one_use(self):
        _, pending = self.add(1, failure_kind="remote_conflict")
        _, normal = self.add(1)
        e = NS(reply=AsyncMock())
        await ui.home(self.owner, e)
        self.assertIn("待核对：1 项", e.reply.await_args.args[0])
        scopes = await self.click(e.reply.await_args.kwargs["buttons"], "立即清理")
        preview = await self.click(scopes.edit.await_args.kwargs["buttons"], "待核对副本")
        self.assertIn("唯一副本", preview.edit.await_args.args[0])
        self.assertNotIn("example.bin", preview.edit.await_args.args[0])
        buttons = preview.edit.await_args.kwargs["buttons"]
        denied = await self.click(buttons, "确认放弃本地副本", actor=99)
        self.assertTrue(denied.answer.await_args.kwargs["alert"])
        self.assertTrue(pending.exists())
        await self.click(buttons, "确认放弃本地副本")
        self.assertFalse(pending.exists())
        self.assertTrue(normal.exists())
        repeated = await self.click(buttons, "确认放弃本地副本")
        self.assertTrue(repeated.answer.await_args.kwargs["alert"])

    async def test_bot_switch_to_timed_revokes_review_opt_in(self):
        self.configure()
        e = NS(reply=AsyncMock())
        await ui.home(self.owner, e)
        rows = e.reply.await_args.kwargs["buttons"]

        async def choose(label):
            nonlocal rows
            reply = await self.click(rows, label)
            rows = reply.edit.await_args.kwargs["buttons"]
            return reply.edit.await_args.args[0]

        await choose("清理模式")
        self.assertIn("72 小时", await choose("开启待核对副本自动清理"))
        self.assertFalse(self.db.retention.policy(self.actor).review_auto)
        await choose("确认保存")
        self.assertTrue(self.db.retention.policy(self.actor).review_auto)
        await choose("清理模式")
        await choose("定时清理")
        await choose("确认保存")
        self.assertFalse(self.db.retention.policy(self.actor).review_auto)

    async def test_pinned_copy_cannot_be_dropped_via_task_or_legacy_cancel(self):
        tid, path = self.add()
        self.assertTrue(self.db.retention.protect(self.actor, tid, self.db.get(tid)["updated_at"], True))
        labels = [btn.text for row in self.owner._task_buttons(self.db.get(tid)) for btn in row]
        self.assertIn("取消永久保留", labels)
        self.assertNotIn("放弃本地副本", labels)
        self.assertNotIn("取消任务", labels)
        for args in (["/cancel", str(tid)], ["/cancel", str(tid), "local"]):
            reply = AsyncMock()
            await self.owner._command_cancel(NS(reply=reply), args)
            self.assertIn("永久保留", reply.await_args.args[0])
            self.assertTrue(path.exists())
            self.assertFalse(self.db.get(tid)["cancel_requested"])

    async def test_default_manual_and_policy_survive_restart(self):
        _, path = self.add(hours=100)
        self.assertEqual(self.db.retention.policy(self.actor), Policy())
        await retention.tick(self.owner)
        self.assertTrue(path.exists())
        policy = self.configure("timed", hours=48, notify=False)
        self.assertFalse(self.db.retention.save(self.actor, "initial", mode="smart", hours=1, notify=True))
        reopened = TaskDB(self.db.path)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.retention.policy(self.actor), policy)
        self.assertEqual(reopened.retention.policy(987), Policy())
        with self.assertRaises(ValueError):
            self.configure("timed", hours=0)

    async def test_timed_cleanup_preserves_remote_and_can_restart_by_confirmation(self):
        policy = self.configure("timed")
        tid, path = self.add(hours=24, remote_temp_path=".uploading-1-example.bin")
        _, younger = self.add(hours=23)
        self.db.update(tid, wait_reason="updated after failure")
        result = await retention.clean(self.owner, policy, now=self.now)
        self.assertEqual((result.count, result.size, result.reasons), (1, 4, ("expired",)))
        self.assertFalse(path.exists())
        self.assertTrue(younger.exists())
        self.owner.rclone.remove.assert_not_awaited()
        self.owner.rclone.exists.assert_not_awaited()
        self.assertTrue(self.db.protected_remote(".uploading-1-example.bin"))
        self.assertEqual(self.db.effective_local_bytes(download_dir=self.settings.download_dir), 4)
        self.db.recover(self.settings.download_dir, task_id=tid)
        task = self.db.get(tid)
        self.assertEqual(task["state"], "cancelled")
        self.assertIn(CLEANED, self.owner._format_task(task))
        self.assertIn(CLEANED, self.owner._format_queue_task(task))
        self.assertEqual(self.db.retention.history(self.actor)[0][2], {"reason": "expired", "bytes": 4})
        self.assertTrue(self.db.requeue(tid, sender_id=self.actor, expected_updated_at=task["updated_at"],
                                        local_complete=False, fresh_path=True, restart_cancelled=True))
        self.assertEqual(self.db.get(tid)["state"], "queued")
        self.assertNotIn(CLEANED, self.owner._format_task(self.db.get(tid)))

    async def test_smart_rechecks_space_oldest_first_and_stops_when_recovered(self):
        policy = self.configure()
        _, young = self.add(3)
        _, next_oldest = self.add(7)
        _, oldest = self.add(8)
        with patch.object(retention.shutil, "disk_usage", side_effect=[self.disk(190), self.disk(250)]):
            result = await retention.clean(self.owner, policy, now=self.now)
        self.assertEqual((result.count, result.reasons), (1, ("low",)))
        self.assertFalse(oldest.exists())
        self.assertTrue(next_oldest.exists())
        self.assertTrue(young.exists())

    async def test_disk_boundaries_and_custom_shorter_retention(self):
        _, path = self.add(1)
        item = next(retention.copies(self.owner, self.now))
        policy = self.configure()
        for free, level in ((200, ""), (199, "low"), (100, "low"), (99, "critical")):
            with self.subTest(free=free), patch.object(retention.shutil, "disk_usage", return_value=self.disk(free)):
                self.assertEqual(retention.pressure(self.settings), level)
                self.assertEqual(bool(retention.due(item, policy, level, self.now)), level == "critical")
                self.assertFalse(retention.due(item, policy, level, self.now - 1))
                self.assertEqual(retention.due(item, replace(policy, hours=1), level, self.now), "expired")
        with patch.object(retention.shutil, "disk_usage", return_value=self.disk(250)):
            self.owner.settings = replace(self.settings, min_free_disk_bytes=250)
            self.assertEqual((await retention.clean(self.owner, policy, now=self.now)).count, 1)
        self.assertFalse(path.exists())

    async def test_protected_uncertain_busy_retry_stream_and_member_files_are_excluded(self):
        policy = self.configure("timed")
        pinned, path = self.add()
        self.assertTrue(self.db.retention.protect(self.actor, pinned, self.db.get(pinned)["updated_at"], True))
        busy, busy_path = self.add()
        self.owner.upload_tasks[busy] = object()
        keep = [path, busy_path]
        for fields in ({"failure_kind": "remote_conflict"}, {"error": "MOVE_UNCERTAIN: test"},
                       {"remote_final_path": "test.bin"}, {"remote_path": "unknown.bin"},
                       {"remote_temp_path": ".uploading-9999-other.bin"}, {"state": "verification_failed_retained"},
                       {"state": "queued"}, {"state": "downloading"}, {"state": "waiting_upload"},
                       {"state": "cleanup_pending"}, {"cancel_requested": 1},
                       {"next_retry_at": self.now + 60}, {"transfer_mode": "stream"}, {"sender": 88}):
            keep.append(self.add(**fields)[1])
        result = await retention.clean(self.owner, policy, now=self.now)
        self.assertEqual(result.count, 0)
        self.assertTrue(all(p.is_file() for p in keep))
        reopened = TaskDB(self.db.path)
        self.addCleanup(reopened.close)
        self.assertTrue(reopened.retention.pinned(pinned))
        self.assertFalse(reopened.retention.protect(88, pinned, self.db.get(pinned)["updated_at"], False))

    async def test_known_local_size_failure_counts_actual_bytes(self):
        policy = self.configure("timed")
        _, path = self.add(state="verification_failed_retained", error="本地文件大小错误：2 != 4；且无法清理本地文件")
        path.write_bytes(b"xx")
        result = await retention.clean(self.owner, policy, now=self.now)
        self.assertEqual((result.count, result.size), (1, 2))
        self.assertFalse(path.exists())

    async def test_manual_batch_reports_remaining_when_interrupted(self):
        items = [self.add() for _ in range(12)]
        policy = self.configure("manual")
        batch = retention.preview(retention.copies(self.owner, self.now), "normal")
        with patch.object(self.db, "claim_drop_retained_local", side_effect=sqlite3.OperationalError()):
            result = await retention.clean(self.owner, policy, confirmed=batch)
        self.assertEqual((result.count, result.skipped), (0, 12))
        with patch("tg2cloud.transfer.retention.asyncio.sleep", new=AsyncMock(side_effect=lambda _: self.configure("smart"))):
            result = await retention.clean(self.owner, policy, confirmed=batch)
        self.assertEqual((result.count, result.skipped), (10, 2))
        self.assertEqual(sum(path.exists() for _, path in items), 2)

    async def test_changed_revision_replacement_and_shared_paths_are_skipped(self):
        policy = self.configure("timed")
        tid, retried = self.add()
        _, replaced = self.add()
        _, shared = self.add()
        other, _ = self.add(sender=88)
        self.db.update(other, local_path=str(shared))
        selected = list(retention.copies(self.owner, self.now))
        self.db.update(tid, state="waiting_upload")
        replaced.write_bytes(b"new-content")
        result = await retention.clean(self.owner, policy, confirmed=selected)
        self.assertEqual(result.count, 0)
        self.assertTrue(all(p.exists() for p in (retried, replaced, shared)))

    async def test_unsafe_paths_and_unrelated_partial_are_not_deleted(self):
        policy = self.configure("timed")
        tid, local = self.add()
        outside = self.root / "outside.bin"
        outside.write_bytes(b"keep")
        self.db.update(tid, local_path=str(outside))
        other, _ = self.add()
        self.db.update(other, local_path=str(local))
        link_id, link = self.add()
        part = self.settings.download_dir / f"{link_id}.part"
        part.write_bytes(b"keep")
        original = Path.is_symlink
        with patch.object(Path, "is_symlink", autospec=True, side_effect=lambda p: p == link or original(p)):
            self.assertEqual((await retention.clean(self.owner, policy)).count, 0)
        self.assertTrue(all(p.exists() for p in (outside, local, link, part)))
        self.assertEqual((await retention.clean(self.owner, policy)).count, 1)
        self.assertTrue(part.exists())

    async def test_permission_error_and_commit_failure_recover_safely(self):
        policy = self.configure("timed")
        tid, local = self.add()
        with patch.object(Path, "unlink", side_effect=PermissionError(13, "PRIVATE", str(local))):
            self.assertEqual((await retention.clean(self.owner, policy)).skipped, 1)
        self.assertTrue(local.exists())
        self.assertFalse(self.db.get(tid)["cancel_requested"])
        with patch.object(self.db, "finish_drop_retained_local", side_effect=sqlite3.OperationalError("PRIVATE")):
            self.assertEqual((await retention.clean(self.owner, policy)).skipped, 1)
        self.assertFalse(local.exists())
        self.assertNotIn("PRIVATE", str(self.owner.log.warning.call_args_list))
        self.assertFalse(self.owner._retry_task(self.db.get(tid)))
        reply = AsyncMock()
        await self.owner._command_cancel(NS(reply=reply), ["/cancel", str(tid)])
        self.assertIn("归档", reply.await_args.args[0])
        self.assertTrue(self.db.get(tid)["cancel_requested"])
        self.db.recover(self.settings.download_dir)
        self.assertEqual(self.db.get(tid)["state"], "cancelled")
        self.assertEqual(self.db.retention.history(self.actor)[0][2]["reason"], "expired")

    async def test_disabled_after_preview_or_pin_blocks_deletion(self):
        policy = self.configure()
        tid, local = self.add()
        selected = list(retention.copies(self.owner, self.now))
        self.configure("manual")
        self.assertEqual((await retention.clean(self.owner, policy, confirmed=selected)).count, 0)
        self.assertTrue(self.db.retention.protect(self.actor, tid, self.db.get(tid)["updated_at"], True))
        current = self.db.retention.policy(self.actor)
        self.assertEqual((await retention.clean(self.owner, current, confirmed=selected)).count, 0)
        self.assertTrue(local.exists())

    async def test_maintenance_interval_and_notification_preference(self):
        self.configure("timed")
        self.add()
        self.owner._stop = asyncio.Event()

        async def wait(stop, *, timeout):
            if timeout == 1800:
                stop.close()
                self.owner._stop.set()
                raise asyncio.TimeoutError
            return await stop

        with patch.object(retention.asyncio, "wait_for", side_effect=wait):
            await retention.run(self.owner)
        self.owner.client.send_message.assert_awaited_once()
        self.assertEqual(self.owner.client.send_message.await_args.args[0], self.actor)
        self.assertIn("已清理：1 项", self.owner.client.send_message.await_args.args[1])
        buttons = self.owner.client.send_message.await_args.kwargs["buttons"]
        self.owner._plan_buttons = {}
        denied = await self.click(buttons, "查看清理记录", 99)
        self.assertTrue(denied.answer.await_args.kwargs["alert"])
        history = await self.click(buttons, "查看清理记录")
        self.assertIn("超过保留时间", history.edit.await_args.args[0])
        self.configure("timed", notify=False)
        self.add()
        await retention.tick(self.owner)
        self.owner.client.send_message.assert_awaited_once()

    async def click(self, rows, label, actor=None):
        b = next(b for row in rows for b in row if b.text == label)
        sender = actor or self.actor
        e = NS(data=callback_data(b), sender_id=sender, chat_id=sender,
               answer=AsyncMock(), edit=AsyncMock(), respond=AsyncMock())
        with user_scope(sender):
            await self.owner._handle_callback(e)
        return e

    async def test_bot_enable_custom_hours_pin_and_immediate_confirmation(self):
        tid, path = self.add(0)
        event = NS(reply=AsyncMock())
        await planning.settings(self.owner, event)
        rows = event.reply.await_args.kwargs["buttons"]

        async def choose(label):
            nonlocal rows
            reply = await self.click(rows, label)
            rows = reply.edit.await_args.kwargs["buttons"]
            return reply.edit.await_args.args[0]

        await choose("失败保留管理")
        await choose("清理模式")
        self.assertIn("可能无法找回", await choose("智能清理"))
        self.assertEqual(self.db.retention.policy(self.actor).mode, "manual")
        self.assertTrue(path.exists())
        await choose("确认启用")
        self.assertEqual(self.db.retention.policy(self.actor).mode, "smart")
        await choose("保留时间")
        await choose("自定义")
        await planning.text(self.owner, event, "0")
        self.assertIn("1 至 720", event.reply.await_args.args[0])
        await planning.text(self.owner, event, "36")
        rows = event.reply.await_args.kwargs["buttons"]
        await choose("确认保存")
        self.assertEqual(self.db.retention.policy(self.actor).hours, 36)
        rows = self.owner._task_buttons(self.db.get(tid))
        await choose("永久保留")
        self.assertTrue(self.db.retention.pinned(tid))
        await choose("取消永久保留")
        await choose("失败保留管理")
        await choose("立即清理")
        self.assertTrue(path.exists())
        preview = rows
        self.assertIn("已清理：1 项", await choose("确认清理"))
        self.assertFalse(path.exists())
        repeated = await self.click(preview, "确认清理")
        self.assertTrue(repeated.answer.await_args.kwargs["alert"])
        self.assertIn(f"#{tid}", await choose("查看清理记录"))

    async def test_both_gateways_limit_batches_and_preserve_listener_identity(self):
        for backend in ("clouddrive2", "openlist"):
            with self.subTest(backend=backend):
                self.owner.settings = replace(self.settings, storage_backend=backend)
                policy = self.configure("timed")
                task, _ = self.db.create_task(
                    sender_id=self.actor, chat_id=-101, message_id=self.seq + 10,
                    file_name="example.bin", file_size=4, read_identity="listener:42", source_id=7,
                )
                path = self.settings.download_dir / f"{task['id']}-example.bin"
                path.write_bytes(b"data")
                self.db.update(task["id"], state="upload_failed_retained", local_path=str(path))
                with patch.object(retention, "BATCH", 1):
                    _, older = self.add(1)
                    result = await retention.clean(self.owner, policy, now=self.now + 48 * 3600)
                self.assertEqual(result.count, 1)
                self.assertFalse(older.exists())
                self.assertTrue(path.exists())
                self.assertEqual((await retention.clean(self.owner, policy, now=self.now + 48 * 3600)).count, 1)
                saved = self.db.get(task["id"])
                self.assertEqual((saved["read_identity"], saved["source_id"]), ("listener:42", 7))
                self.assertFalse(path.exists())
                self.owner.rclone.remove.assert_not_awaited()

    async def test_pre_delete_interruption_unlocks_without_removing_file(self):
        tid, path = self.add()
        policy = self.configure("timed")
        task = self.db.get(tid)
        self.db.claim_drop_retained_local(tid, sender_id=self.actor, expected_updated_at=task["updated_at"],
                                          cleanup_reason="expired", policy_revision=policy.revision)
        self.db.recover(self.settings.download_dir)
        self.assertEqual(self.db.get(tid)["state"], "upload_failed_retained")
        self.assertFalse(self.db.get(tid)["cancel_requested"])
        self.assertTrue(path.is_file())
        self.assertEqual(self.db.retention.history(self.actor), [])

    async def test_preview_only_removes_listed_items_and_expires(self):
        _, old = self.add()
        e = NS(reply=AsyncMock())
        await ui.home(self.owner, e)
        preview = await self.click(e.reply.await_args.kwargs["buttons"], "立即清理")
        rows = preview.edit.await_args.kwargs["buttons"]
        _, newer = self.add()
        await self.click(rows, "确认清理")
        self.assertFalse(old.exists())
        self.assertTrue(newer.exists())
        await ui.home(self.owner, e)
        preview = await self.click(e.reply.await_args.kwargs["buttons"], "立即清理")
        rows = preview.edit.await_args.kwargs["buttons"]
        for key, (_, actor, action) in list(self.owner._plan_buttons.items()):
            self.owner._plan_buttons[key] = (0, actor, action)
        answer = await self.click(rows, "确认清理")
        self.assertTrue(answer.answer.await_args.kwargs["alert"])
        self.assertTrue(newer.exists())

    async def test_files_paging_and_notification_toggle(self):
        for _ in range(7):
            self.add()
        e = NS(reply=AsyncMock())
        await ui.home(self.owner, e)
        first = await self.click(e.reply.await_args.kwargs["buttons"], "查看文件")
        second = await self.click(first.edit.await_args.kwargs["buttons"], "下一页")
        self.assertIn("#7", second.edit.await_args.args[0])
        self.assertNotIn("#1 ", second.edit.await_args.args[0])
        await self.click(e.reply.await_args.kwargs["buttons"], "关闭通知")
        self.assertFalse(self.db.retention.policy(self.actor).notify)

    async def test_non_admin_cannot_enable_or_use_admin_confirmation(self):
        _, path = self.add()
        with user_scope(99), self.assertRaises(PermissionError):
            await ui.callback(self.owner, NS(), ["modes"])
        e = NS(reply=AsyncMock())
        await ui.home(self.owner, e)
        preview = await self.click(e.reply.await_args.kwargs["buttons"], "立即清理")
        rejected = await self.click(preview.edit.await_args.kwargs["buttons"], "确认清理", 99)
        self.assertTrue(rejected.answer.await_args.kwargs["alert"])
        self.assertTrue(path.exists())

    async def test_offer_uses_edit_wording_when_policy_already_enabled(self):
        self.configure()
        policy = self.db.retention.policy(self.actor)
        e = NS(reply=AsyncMock(), edit=AsyncMock())
        await ui._offer(self.owner, e, policy)
        text = e.reply.await_args.args[0]
        labels = [b.text for row in e.reply.await_args.kwargs["buttons"] for b in row]
        self.assertIn("确认修改自动清理设置", text)
        self.assertIn("确认保存", labels)
