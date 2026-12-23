"""Gateway protection with isolated logs, SQLite and Telegram."""
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from tg2cloud.deployment import instances, payload, uninstall, upgrade
from tg2cloud.deployment.profiles import PRODUCTS
from tg2cloud.monitoring.gateway import GIB, GatewayGuard, cache_sample
from tg2cloud.persistence.control import handle
from tg2cloud.persistence.sqlite import TaskDB


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.logs = self.root / "log"
        self.cache = self.root / "temp"
        self.logs.mkdir()
        self.cache.mkdir()
        self.file = self.logs / "events.log"
        self.failure = b"115open upload error private-name: Status(403, None) oss\n"
        self.file.write_bytes(self.failure * 50)
        self.guard = GatewayGuard(self.cache, self.logs)
        self.path = self.root / "tasks.db"
        self.db = TaskDB(self.path)
        self.addCleanup(self.db.close)
        self.send = AsyncMock()
        self.settings = NS(allowed_user_id=11, min_free_disk_bytes=3 * GIB,
                           local_budget_bytes=8 * GIB, storage_backend="clouddrive2")
        self.service = NS(db=self.db, settings=self.settings, log=Mock(), client=NS(send_message=self.send))

    async def sample(self, stamp, data=b""):
        if data:
            with self.file.open("ab") as handle:
                handle.write(data)
        await self.guard.tick(self.service, stamp)

    async def test_real_shape_403_skips_history_and_single_burst_then_pauses(self):
        await self.sample(100)
        await self.sample(115, self.failure * 100)
        await self.sample(130, b"download error Status(403, None)\n")
        await self.sample(145)
        self.assertFalse(self.db.is_paused())
        await self.sample(160, self.failure)
        self.file.rename(self.logs / "old.log")
        await self.sample(175, self.failure)
        self.assertTrue(self.db.is_paused())
        self.assertEqual(self.db.monitoring.gateway_state()["reason"], "upstream")
        self.send.assert_awaited_once()
        actor, text = self.send.await_args.args
        self.assertEqual(actor, 11)
        self.assertIn("/resume", text)
        self.assertNotIn("private-name", text)
        self.assertNotIn("private-name", str(self.db.monitoring.gateway_state()))
        reopened = TaskDB(self.path)
        self.addCleanup(reopened.close)
        self.service.db = reopened
        self.guard = GatewayGuard(self.cache, self.logs)
        await self.sample(900, self.failure)
        self.assertTrue(reopened.is_paused())
        self.send.assert_awaited_once()
        handle(reopened._conn, 11, {"action": "queue-resume", "admin_id": 11})
        await self.sample(915)
        self.assertFalse(reopened.is_paused())
        self.assertNotIn("reason", reopened.monitoring.gateway_state())

    async def test_manual_pause_and_quiet_intervals(self):
        await self.sample(100)
        for t in (115, 255, 405):
            await self.sample(t, self.failure)
        self.assertFalse(self.db.is_paused())
        self.db.set_paused(True)
        for t in (420, 435, 450):
            await self.sample(t, self.failure)
        self.assertEqual(self.db.monitoring.gateway_state(), {})
        self.db.set_paused(False)
        await self.sample(465, self.failure)
        self.assertFalse(self.db.is_paused())
        self.send.assert_not_awaited()

    async def test_cache_trend_drain_low_disk_and_failed_alert(self):
        with patch("tg2cloud.monitoring.gateway.cache_sample") as measure:
            for i, size in enumerate([0, 6, 6, 6, 6, 2, 1, 0]):
                measure.return_value = size * GIB, 10 * GIB
                await self.sample(30 * i)
            self.assertFalse(self.db.is_paused())
            self.send.side_effect = RuntimeError("secret")
            for i in range(1, 5):
                measure.return_value = i * GIB, 10 * GIB
                await self.sample(210 + 30 * i)
            self.assertTrue(self.db.is_paused())
            self.assertIn("缓存", self.send.await_args.args[1])
            self.send.side_effect = None
            await self.sample(345)
            self.send.assert_awaited_once()
            await self.sample(630)
            self.assertEqual(self.send.await_count, 2)
            self.db.set_paused(False)
            measure.return_value = GIB, 2 * GIB
            for t in (650, 665, 680):
                await self.sample(t)
            self.assertTrue(self.db.is_paused())
            self.assertEqual(self.send.await_count, 3)

    def task(self, seq, state, kind=None):
        row, _ = self.db.create_task(sender_id=11, chat_id=11, message_id=seq,
                                     file_name=f"sample{seq}.bin", file_size=10)
        self.db.update(row["id"], state=state, failure_kind=kind)
        return row["id"]

    async def test_both_editions_ignore_conflicts_source_failures_and_old_results(self):
        self.settings.storage_backend = "openlist"
        for i in range(3):
            self.task(i + 1, "download_failed", "permission")
            self.task(i + 5, "upload_failed_retained", "remote_conflict")
        self.task(10, "upload_failed_retained", "permission")
        self.task(11, "completed")
        self.task(12, "upload_failed_retained", "network")
        self.task(13, "upload_failed_retained", "server")
        await self.sample(time.time())
        self.assertFalse(self.db.is_paused())
        tid = self.task(14, "upload_failed_retained", "authentication")
        queued = self.task(15, "queued")
        await self.sample(time.time())
        self.assertTrue(self.db.is_paused())
        self.assertEqual(self.db.get(tid)["state"], "upload_failed_retained")
        self.assertEqual(self.db.get(queued)["state"], "queued")
        self.assertEqual(self.db.monitoring.gateway_state()["reason"], "writes")
        self.db.set_paused(False)
        await self.sample(time.time() + 15)
        self.assertFalse(self.db.is_paused())
        self.send.assert_awaited_once()

    async def test_no_mount_or_old_errors_do_not_stop_work(self):
        self.guard = GatewayGuard(self.root / "missing", self.root / "missing")
        for i in range(3):
            self.task(i + 1, "upload_failed_retained", "permission")
        await self.sample(time.time() + 700)
        self.assertFalse(self.db.is_paused())
        self.assertEqual(cache_sample(self.cache)[0], 0)
        self.send.assert_not_awaited()

    async def test_short_disk_dip_and_manual_resume_during_sampling(self):
        with patch("tg2cloud.monitoring.gateway.cache_sample") as measure:
            for i, free in enumerate([8, 7, 3, 6, 3, 3, 6]):
                measure.return_value = GIB, free * GIB
                await self.sample(100 + 15 * i)
        self.assertFalse(self.db.is_paused())
        previous = self.db.monitoring.gateway_state()
        self.db.set_paused(True)
        self.db.set_paused(False)
        self.assertFalse(self.db.monitoring.pause_gateway("cache", time.time(), previous))
        self.assertFalse(self.db.is_paused())
        self.send.assert_not_awaited()

    async def test_temporary_cache_growth_and_no_log_access_keep_diagnostics_honest(self):
        from tg2cloud.monitoring.observations import schedule_summary
        self.service.gateway_guard = self.guard
        self.service.download_tasks = self.service.upload_tasks = {}
        with patch("tg2cloud.monitoring.gateway.log_sample", side_effect=PermissionError), patch(
            "tg2cloud.monitoring.gateway.cache_sample", return_value=(2 * GIB, 20 * GIB)
        ):
            await self.sample(200)
            self.assertIn("上传日志未采集", schedule_summary(self.service))
            self.assertIn("缓存 2.00 GiB", schedule_summary(self.service))
        self.assertFalse(self.db.is_paused())
        self.send.assert_not_awaited()

    def test_payload_monitor_mounts_only_known_readonly_children(self):
        source = Path(__file__).resolve().parents[1]
        product = PRODUCTS["clouddrive2"]
        target = self.root / "candidate"
        payload.build_payload(source, product, target)
        script = (target / "remote_install.sh").read_text(encoding="utf-8")
        renderer = script.split('python3 -I -B - "$RELEASE_STAGE" "$INSTALL_DIR" <<\'PY\'\n')[1].split("\nPY\n")[0]
        subprocess.run([sys.executable, "-I", "-B", "-", str(target), str(target)],
                       input=renderer.encode(), check=True)
        upgrade.assert_unmodified(instances.Instance(product, target, True, "test"), source)
        text = (target / "docker-compose.yml").read_text()
        item = {"mounts": []}
        for dest, path in payload.MONITOR_BINDS.items():
            self.assertIn(f"./{path}:{dest}:ro", text)
            item["mounts"].append({"Type": "bind", "Destination": dest, "Source": str(self.root / path), "RW": False})
        self.assertEqual(len(uninstall.bot_mounts(self.root, product, item)), 6)
        item["mounts"][0]["RW"] = True
        with self.assertRaises(uninstall.UninstallError):
            uninstall.bot_mounts(self.root, product, item)
        self.assertEqual(len(uninstall.bot_mounts(self.root, product, {"mounts": []})), 4)
        self.assertNotIn("docker.sock", text)
        self.assertNotIn("/gateway-", text.split("  tg2cloud-clouddrive2-bot:")[0])
