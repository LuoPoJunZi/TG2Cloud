"""Durable, administrator-only alerts with no extra WebDAV requests."""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from tg2cloud.monitoring import notifications
from tg2cloud.persistence import features
from tg2cloud.persistence.sqlite import TaskDB


class NotificationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {"TZ": "UTC"}).start()
        self.path = Path(self.temp.name) / "tasks.db"
        self.db = TaskDB(self.path)
        self.addCleanup(self.db.close)
        self.service = SimpleNamespace(db=self.db, settings=SimpleNamespace(allowed_user_id=11,
            min_free_disk_bytes=100, control_interval=3, remote_health_interval=30),
            snapshot=SimpleNamespace(sampled_at=10000, disk_free=50, filesystems=()),
            destination_last_checked=10000, destination_failure_kind="", destination_healthy=True,
            destination_label="OpenList", client=SimpleNamespace(send_message=AsyncMock()),
            log=Mock(),
            rclone=SimpleNamespace(probe=Mock(side_effect=AssertionError("must not probe"))))

    def configure(self, **values):
        return features.change(self.db._conn, self.db.feature_settings()["revision"], values)

    def test_queue_warning_uses_latest_entry_ignores_reason_refresh_and_pauses(self):
        from tg2cloud.monitoring.observations import queue_summary, sample_queue
        with patch("tg2cloud.persistence.sqlite.time.time", return_value=1000):
            task, _ = self.db.create_task(sender_id=11, chat_id=11, message_id=100, file_name="test.bin", file_size=10)
        self.db.set_wait_reason(task["id"], "监听分块等待", states=("queued",))
        self.assertEqual(self.db.monitoring.queue_age(22600), 21600)
        self.assertFalse(notifications.observations(self.service, 22599)["blocked"])
        self.assertTrue(notifications.observations(self.service, 22600)["blocked"])
        self.db.set_paused(True)
        self.assertFalse(notifications.observations(self.service, 22600)["blocked"])
        self.db.set_paused(False)
        with patch("tg2cloud.monitoring.observations.time.monotonic", return_value=60):
            sample_queue(self.service, 0)
        with patch("tg2cloud.monitoring.observations.time.monotonic", return_value=3660), \
                patch("tg2cloud.monitoring.observations.time.time", return_value=22600):
            summary = queue_summary(self.service)
            self.assertIn("队列积压", summary)
            self.assertIn("净变化 +1", summary)
        with patch("tg2cloud.persistence.sqlite.time.time", return_value=23000):
            self.db.transition(task["id"], "reserved")
            self.db.transition(task["id"], "queued")
        self.assertEqual(self.db.monitoring.queue_age(23001), 1)

    async def test_default_off_and_admin_only_cooldown_restart_one_recovery(self):
        await notifications.tick(self.service, now=10000)
        self.service.client.send_message.assert_not_awaited()
        self.configure(notifications=True)
        await notifications.tick(self.service, now=10000)
        await notifications.tick(self.service, now=10001)
        self.assertEqual(self.service.client.send_message.await_count, 1)
        self.assertEqual(self.service.client.send_message.await_args.args[0], 11)
        reopened = TaskDB(self.path)
        try:
            self.service.db = reopened
            await notifications.tick(self.service, now=10002)
            self.service.snapshot.disk_free = 200
            await notifications.tick(self.service, now=10003)
            await notifications.tick(self.service, now=10004)
        finally:
            reopened.close()
        self.assertEqual(self.service.client.send_message.await_count, 2)
        self.assertIn("恢复通知", self.service.client.send_message.await_args.args[1])
        self.service.rclone.probe.assert_not_called()

    async def test_stable_observations_do_not_rewrite_incidents(self):
        self.configure(notifications=True)
        self.service.snapshot.disk_free = 200
        await notifications.tick(self.service, now=10000)
        changes = self.db._conn.total_changes
        self.service.snapshot.sampled_at = 10015
        with patch.object(self.db, "feature_settings", wraps=self.db.feature_settings) as settings:
            await notifications.tick(self.service, now=10015)
        self.assertEqual(self.db._conn.total_changes, changes)
        settings.assert_called_once_with()
        self.service.client.send_message.assert_not_awaited()

    async def test_late_delivery_cannot_mark_a_new_incident_delivered(self):
        self.configure(notifications=True)

        async def recover_and_relapse(*_):
            self.assertFalse(self.db._conn.in_transaction)
            self.service.snapshot.disk_free = 200
            await notifications.tick(self.service, now=10001)
            self.service.snapshot.disk_free = 50
            await notifications.tick(self.service, now=10002)

        self.service.client.send_message.side_effect = recover_and_relapse
        await notifications.tick(self.service, now=10000)
        self.service.client.send_message.side_effect = None
        self.service.snapshot.disk_free = 200
        await notifications.tick(self.service, now=10003)
        self.service.client.send_message.assert_awaited_once()

    async def test_interrupted_send_only_reserves_the_current_alert(self):
        self.configure(notifications=True)
        self.service.destination_failure_kind = "unauthorized"
        self.service.client.send_message.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await notifications.tick(self.service, now=10000)
        self.assertFalse(self.db._conn.in_transaction)
        self.service.client.send_message.side_effect = None
        await notifications.tick(self.service, now=10001)
        messages = [call.args[1] for call in self.service.client.send_message.await_args_list]
        self.assertEqual(len(messages), 2)
        self.assertIn("磁盘空间不足", messages[0])
        self.assertIn("WebDAV 认证或权限失败", messages[1])

    async def test_unknown_samples_do_not_recover_and_destination_requires_duration(self):
        self.configure(notifications=True, sustained_seconds=30)
        self.service.snapshot.disk_free = 200
        self.service.destination_healthy = False
        await notifications.tick(self.service, now=10000)
        self.service.client.send_message.assert_not_awaited()
        await notifications.tick(self.service, now=10031)
        self.assertEqual(self.service.client.send_message.await_count, 1)
        self.service.snapshot = None
        self.service.destination_last_checked = 0
        await notifications.tick(self.service, now=10032)
        self.assertEqual(self.service.client.send_message.await_count, 1)

    async def test_send_failure_is_cooled_and_no_secrets_persist(self):
        self.configure(notifications=True)
        self.service.client.send_message.side_effect = RuntimeError("SYNTHETIC_PASSWORD")
        await notifications.tick(self.service, now=10000)
        await notifications.tick(self.service, now=10001)
        self.assertEqual(self.service.client.send_message.await_count, 1)
        row = self.db._conn.execute("SELECT value FROM service_meta WHERE key=?", (notifications.KEY,)).fetchone()
        self.assertNotIn("SYNTHETIC", row[0])
        self.assertEqual(set(json.loads(row[0])), set(notifications.EVENTS))

    def test_config_validation_cas_and_old_config_defaults(self):
        self.assertEqual(self.db.feature_settings()["classification"], "off")
        self.assertFalse(self.db.feature_settings()["notifications"])
        for values in ({"notifications": "true"}, {"cooldown_seconds": 1}, {"classification": "../bad"},
                       {"timezone": "../UTC"}, {"unknown": 1}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.configure(**values)
        self.configure(notifications=True)
        with self.assertRaises(ValueError):
            features.change(self.db._conn, "initial", {"notifications": False})

    async def test_member_task_auth_error_alerts_admin_not_member_and_403_probe_is_classified(self):
        from tg2cloud.domain.actors import user_scope
        from tg2cloud.storage.rclone import RcloneClient
        self.configure(notifications=True)
        task, _ = self.db.create_task(chat_id=22, sender_id=22, message_id=1, file_name="PRIVATE_NAME.mp4", file_size=5)
        self.db.update(task["id"], state="upload_failed_retained", failure_kind="authentication")
        with user_scope(22):
            await notifications.tick(self.service, now=10000)
        for call in self.service.client.send_message.await_args_list:
            self.assertEqual(call.args[0], 11)
            self.assertNotIn("PRIVATE_NAME", call.args[1])
        for label in ("CloudDrive2", "OpenList"):
            for status, kind in ((401, "unauthorized"), (403, "permission"), (429, "rate_limited")):
                result = RcloneClient._openlist_probe_failure(f"HTTP {status} PRIVATE_SECRET", "target", label=label)
                self.assertEqual(result.failure_kind, kind)
                self.assertNotIn("PRIVATE_SECRET", result.detail)
