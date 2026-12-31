"""Linux management fixtures. No real Docker, account or external connection."""
from __future__ import annotations

import io
import os
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from tg2cloud.cli import management, pages, presentation, retention
from tg2cloud.compose.management import ComposeManagement
from tg2cloud.deployment import feature_settings, readiness
from tg2cloud.deployment.host import SafeLog
from tg2cloud.deployment.instances import Instance
from tg2cloud.deployment.profiles import PRODUCTS
from tg2cloud.persistence import control
from tg2cloud.persistence.sqlite import TaskDB
from tg2cloud.version import VERSION


class LinuxMenuTests(unittest.TestCase):
    def setUp(self):
        self.lines = []
        self.ui = Mock()
        self.session = Mock()
        self.product = PRODUCTS["openlist"]
        self.instance = Instance(self.product, Path(self.product.install_dir), True, VERSION, True,
                                 config={"ALLOWED_USER_ID": "123"})
        self.manager = management.Management(self.product, self.session, SafeLog(self.lines.append), self.ui)
        self.manager.discover = Mock(return_value=self.instance)

    def answers(self, *values):
        it = iter(values)
        self.ui.ask.side_effect = lambda prompt, **args: args["validate"](next(it))

    def test_media_only_in_source_installer(self):
        with (patch.object(management.architecture, "check_environment"),
              patch.object(management.instances, "docker_inventory", return_value=set()),
              patch.object(management.instances, "discover", return_value=NS(present=False))):
            self.session.run.return_value = (1, "")
            self.answers("3", "3", "2")
            self.assertEqual(management.select_gateway(self.session, self.ui, self.manager.log, media=True), "media")
            with self.assertRaises(ValueError):
                management.select_gateway(self.session, self.ui, self.manager.log)
            self.assertEqual(management.select_gateway(self.session, self.ui, self.manager.log), "openlist")
        self.assertEqual(set(PRODUCTS), {"clouddrive2", "openlist"})

    def test_auto_gateway_and_manual_override(self):
        with (patch.object(management.architecture, "check_environment"),
              patch.object(management.instances, "docker_inventory", return_value=set()),
              patch.object(management.instances, "discover") as discover):
            self.session.run.return_value = (1, "")
            for first, second, selected in [(True, False, "clouddrive2"), (False, True, "openlist")]:
                discover.side_effect = [NS(present=first, version=VERSION), NS(present=second, version=VERSION)]
                self.assertEqual(management.select_gateway(self.session, self.ui, self.manager.log, auto=True), selected)
            self.ui.ask.assert_not_called()
            for present in (True, False):
                discover.side_effect = [NS(present=present, version=VERSION)] * 2
                self.answers("2")
                self.assertEqual(management.select_gateway(self.session, self.ui, self.manager.log, auto=True), "openlist")
            discover.side_effect = [NS(present=False), self.instance]
            self.answers("1")
            self.assertTrue(self.manager.switch_gateway(self.instance))
            self.assertEqual(self.manager.product.key, "clouddrive2")

    def test_main_omits_resources_and_matching_cli(self):
        self.answers("0")
        with patch.object(management.lan, "load_state", return_value=None):
            self.manager.run()
        text = "\n".join(self.lines)
        for heading in ("系统管理", "转存设置", "网络与存储", "检查与维护"):
            self.assertIn("── " + heading + " ──", text)
        for extra in ("磁盘可用", "管理工具", "失败保留："):
            self.assertNotIn(extra, text)
        self.assertIn("12. 内网访问管理", presentation.management_menu(management.MENU_ITEMS, lan=True))
        self.assertEqual(dict(ComposeManagement.menu_items)[17], "资源安全管理")
        self.assertEqual(dict(ComposeManagement.menu_items)[99], "卸载当前实例")
        self.session.run.assert_not_called()

    def test_no_color_and_tty_only(self):
        for interactive, disabled in [(False, False), (True, False), (True, True)]:
            stream = io.StringIO()
            stream.isatty = lambda value=interactive: value
            with patch.dict(os.environ, {"TERM": "xterm"}, clear=True), patch("sys.stdout", stream):
                if disabled:
                    os.environ["NO_COLOR"] = "1"
                presentation.terminal_output("── 系统管理 ──\n99. 卸载当前实例")
            self.assertEqual("\033[" in stream.getvalue(), interactive and not disabled)

    def test_proxy_logs_require_verified_labels_on_each_read(self):
        proper = "true reverse-proxy /opt/tg2cloud-proxy nginx running"
        foreign = "true reverse-proxy /another-project nginx running"
        self.session.run.side_effect = [(0, proper), (0, foreign)]
        self.answers("3")
        pages.logs(self.manager, self.instance)
        self.assertIn("代理归属已变化", "\n".join(self.lines))
        self.assertTrue(all(call.args[0].startswith("docker inspect") for call in self.session.run.call_args_list))

    def test_file_sizes_are_visible_even_below_one_mib(self):
        self.assertEqual(retention.size(4), "4 B")
        self.assertEqual(retention.size(2048), "2.00 KiB")
        self.assertEqual(retention.size(1048576), "1.00 MiB")

    def test_log_filter_scope_and_ctrl_c(self):
        self.manager.log.register({"PASSWORD": "private_fixture"})
        self.session.run.side_effect = [(1, ""), (0, "info\nERROR private_fixture\n"),
                                        (0, "WARNING retry\n"), KeyboardInterrupt]
        self.answers("3", "0", "4", "1", "0")
        pages.logs(self.manager, self.instance)
        text = "\n".join(self.lines)
        self.assertNotIn("private_fixture", text)
        self.assertNotIn("info", text)
        self.assertIn("WARNING retry", text)
        self.assertIn("已停止实时查看", text)
        self.assertFalse(self.session.run.call_args.kwargs["capture"])
        self.assertIn("--follow " + self.product.bot_container, self.session.run.call_args.args[0])
        self.assertNotIn("受管代理", text)

    def test_release_lookup_failure_does_not_upgrade(self):
        self.answers("0")
        with patch.object(pages.releases.ReleaseClient, "resolve", side_effect=OSError("offline")), \
                patch.object(self.manager, "upgrade") as upgrade:
            self.assertFalse(pages.updates(self.manager, self.instance))
        upgrade.assert_not_called()
        self.assertIn("最新版本：未核实", "\n".join(self.lines))

    def test_compact_readiness_never_calls_write_check(self):
        report = {"ready": False, "checks": dict.fromkeys(readiness.LABELS, "ok")}
        report["checks"]["destination"] = "failed"
        with patch.object(readiness, "inspect", return_value=report):
            self.manager.readiness(self.instance)
        self.assertIn("[异常] WebDAV", "\n".join(self.lines))
        self.session.run.assert_not_called()

    def test_schedule_pause_and_resume_recheck_identity(self):
        with patch.object(management, "edition_lock", return_value=nullcontext()), \
                patch.object(feature_settings, "request") as request:
            for answer, action in [("7", "queue-pause"), ("8", "queue-resume")]:
                self.answers(answer)
                self.ui.confirm.return_value = True
                self.session.run.return_value = (0, "running healthy")
                request.return_value = {"queue": {"paused": answer == "7", "active": 2}}
                self.assertTrue(self.manager.control(self.instance))
                self.assertEqual(request.call_args.args[2], action)
                self.assertTrue(all(call.args[0].startswith("docker inspect") for call in self.session.run.call_args_list))

    def test_openlist_direct_upload_and_failed_cleanup_are_distinct(self):
        pages.verification_summary(self.manager.log, "TG2CLOUD_WEBDAV_MOVE=NOT_REQUIRED")
        self.assertIn("无需执行", self.lines[-1])
        self.assertNotIn("未通过", self.lines[-1])
        pages.verification_summary(self.manager.log, "TG2CLOUD_WEBDAV_DELETE=FAILED\nTG2CLOUD_CLEANUP_WARNING=private-path")
        self.assertIn("[未通过] 测试文件清理", self.lines)
        self.assertIn("[提醒]", self.lines[-1])
        self.assertNotIn("private-path", self.lines[-1])

    def test_webdav_details_do_not_repeat_write(self):
        self.ui.confirm.return_value = True
        self.session.run.return_value = (0, "TG2CLOUD_WEBDAV_WRITE=OK\nTG2CLOUD_DESTINATION=OK\n")
        self.answers("1", "0")
        with patch.object(management, "edition_lock", return_value=nullcontext()):
            pages.verify(self.manager, self.instance)
        self.session.run.assert_called_once()
        self.assertIn("[通过] 文件写入", "\n".join(self.lines))

    def test_classification_preview_uses_year_month_and_can_cancel(self):
        self.answers("5", "0")
        self.ui.confirm.return_value = False
        with patch.object(feature_settings, "read_settings", return_value={"classification": "off", "timezone": "UTC"}):
            feature_settings.manage_classification(self.manager, self.instance)
        self.assertRegex("\n".join(self.lines), r"视频/(?:\d{4}/\d{2}|年/月)/示例.mp4")
        self.session.run.assert_not_called()

    def test_start_prompt_switch_gateway_decline_and_logs_toggle_regression(self):
        # 1. Start Bot & Start storage gateway prompts should not warn about interrupting work.
        self.answers("1", "4")
        self.ui.confirm.return_value = False
        self.session.run.return_value = (0, "exited healthy")
        with patch.object(management, "edition_lock", return_value=nullcontext()):
            self.manager.control(self.instance)
            self.manager.control(self.instance)
        prompts = [call.args[0] for call in self.ui.confirm.call_args_list]
        self.assertEqual(prompts, ["确认启动 Bot？", "确认启动存储网关？"])

        # 2. Declining installation after switching to an uninstalled gateway restores previous edition and stays in CLI.
        uninstalled = NS(present=False, running=False, version=VERSION, directory=Path("/opt/tg2cloud-clouddrive2"), config={})
        self.answers("17", "0")
        self.ui.confirm.side_effect = [False]
        with patch.object(management.lan, "load_state", return_value=None), \
                patch.object(management, "select_gateway", return_value="clouddrive2"), \
                patch.object(self.manager, "discover", side_effect=lambda: uninstalled if self.manager.product.key == "clouddrive2" else self.instance):
            self.assertEqual(self.manager.run(), 0)
        self.assertEqual(self.manager.product.key, "openlist")

        # 3. Logs menu toggles 200 <-> 50 lines cleanly.
        self.session.run.side_effect = [(1, ""), (0, "line1"), (0, "line2"), (0, "line3")]
        self.answers("1", "2", "2", "0", "0")
        pages.logs(self.manager, self.instance)
        menu_text = "\n".join(self.lines)
        self.assertIn("查看最近 50 行", menu_text)

    def test_external_certificate_excludes_local_renewal(self):
        proxy = Mock()
        domain = "demo.example.test"
        proxy.read_state.return_value = {
            "domains": {"openlist": {"domain": domain}},
            "entry": {"identity": {"name": "nginx"}, "certificates": {domain: {"owner": "external"}}},
        }
        proxy.status.return_value = NS(domain=domain, state="healthy", statuses=(), markers=(), warnings=())
        self.answers("0")
        with patch.object(self.manager, "proxy", return_value=proxy), patch.object(self.manager, "mode", return_value=None):
            self.assertFalse(self.manager.entry(self.instance))
        text = "\n".join(self.lines)
        self.assertIn("由外部证书工具负责", text)
        self.assertNotIn("证书续期演练", text)
        proxy.maintenance.assert_not_called()

    def test_expired_cleanup_confirmation(self):
        self.ui.confirm.return_value = True
        with (patch.object(retention, "request", return_value={"ids": [1], "size": 100, "token": "preview"}),
              patch.object(retention.time, "monotonic", side_effect=[0, 301]), patch.object(retention, "apply") as apply):
            retention.clean(self.manager, self.instance)
        apply.assert_not_called()

    def test_review_preview_needs_explicit_confirmation_and_matching_scope(self):
        self.answers("2")
        groups = {"normal": {"count": 0}, "review": {"count": 17}}
        data = {"ids": list(range(1, 18)), "size": 1234, "token": "review-token", "scope": "review", "review": 17}
        self.ui.confirm.return_value = False
        with patch.object(retention, "request", return_value=data), patch.object(retention, "apply") as apply:
            retention.choose_scope(self.manager, self.instance, groups)
            apply.assert_not_called()
            self.assertIn("唯一副本", "\n".join(self.lines))
            self.ui.confirm.return_value = True
            retention.clean(self.manager, self.instance, "review")
            apply.assert_called_once_with(self.manager, self.instance, "clean", scope="review", token="review-token")
        with patch.object(retention, "request", return_value={"ids": [1]}), self.assertRaises(ValueError):
            retention.clean(self.manager, self.instance, "all")

    def test_linux_smart_review_requires_separate_confirmation(self):
        self.answers("4", "4")
        policy = {"mode": "smart", "review_auto": False, "notify": True, "revision": "initial", "hours": 24}
        with patch.object(retention, "apply") as apply:
            self.ui.confirm.return_value = False
            retention.configure(self.manager, self.instance, policy, "2")
            apply.assert_not_called()
            self.ui.confirm.return_value = True
            retention.configure(self.manager, self.instance, policy, "2")
            self.assertTrue(apply.call_args.kwargs["review_auto"])
            self.assertIn("72 小时", "\n".join(self.lines))


class LocalRetentionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.db = TaskDB(self.root / "tg2cloud.db")
        self.addCleanup(self.db.close)
        self.settings = NS(download_dir=self.root, allowed_user_id=123, local_budget_bytes=4096, min_free_disk_bytes=1)
        mocked = patch("tg2cloud.config.Settings.from_env", return_value=self.settings)
        mocked.start()
        self.addCleanup(mocked.stop)

    def call(self, action, **kw):
        return control.handle(self.db._conn, 123, {"admin_id": 123, "action": action, **kw})

    def add(self, seq, sender=123, **changes):
        row, _ = self.db.create_task(sender_id=sender, chat_id=sender, message_id=seq, file_name="test.bin", file_size=4)
        path = self.root / f"{row['id']}-test.bin"
        path.write_bytes(b"test")
        self.db.update(row["id"], state="upload_failed_retained", local_path=str(path), **changes)
        return path

    def test_listener_summary_counts_current_account_without_private_details(self):
        import json

        self.db._conn.execute("INSERT OR REPLACE INTO service_meta(key,value) VALUES('listener_account',?)",
                              (json.dumps({"enabled": True, "account": 456, "status": "sensitive"}),))
        self.db._conn.executemany(
            "INSERT INTO listener_sources(account,chat,title,config,enabled,cursor,gap,deleted) "
            "VALUES(?,?,'private title','{}',?,0,?,?)",
            [(456, 1, 1, 1, 0), (456, 2, 0, 0, 0), (456, 3, 1, 1, 1), (789, 4, 1, 0, 0)])
        self.assertEqual(self.call("listener-summary")["listener"],
                         {"authorized": True, "enabled": True, "total": 2, "active": 1, "issues": 1})

    def test_settings_shared_revision_and_admin(self):
        self.assertEqual(self.call("retention-summary")["policy"]["mode"], "manual")
        with self.assertRaises(ValueError):
            self.call("retention-summary", admin_id=456)
        options = {"revision": "initial", "mode": "smart", "hours": 12, "notify": False}
        self.assertTrue(self.call("retention-save", **options)["changed"])
        self.assertEqual(self.db.retention.policy(123).hours, 12)
        self.assertFalse(self.call("retention-save", **options)["changed"])
        with self.assertRaises(ValueError):
            self.call("retention-save", **dict(options, hours=0))

    def test_confirmed_batch_skips_protected_member_and_pending_retry(self):
        keep, clean, member = self.add(1), self.add(2), self.add(3, 456)
        retry = self.add(4, next_retry_at=10**11)
        item = self.call("retention-files", offset=0)["files"][0]
        self.assertTrue(self.call("retention-pin", id=item["id"], revision=item["revision"], enabled=True)["changed"])
        self.assertEqual(self.call("overview")["overview"]["size"], 16)
        preview = self.call("retention-preview")
        self.assertEqual(preview["size"], 4)
        self.assertEqual(self.call("retention-clean", token=preview["token"])["count"], 1)
        self.assertFalse(clean.exists())
        self.assertTrue(all(path.exists() for path in (keep, member, retry)))
        self.assertEqual(self.call("retention-history")["history"][0][2]["reason"], "now")
        self.assertEqual(self.call("retention-summary")["pinned"], 1)

    def test_changed_preview_never_deletes_new_data(self):
        first = self.add(1)
        preview = self.call("retention-preview")
        second = self.add(2)
        self.assertFalse(self.call("retention-clean", token=preview["token"])["changed"])
        self.assertTrue(first.exists() and second.exists())
        self.assertEqual(self.db._conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_seventeen_remote_conflicts_are_visible_and_manual_only_by_default(self):
        paths = [self.add(i, failure_kind="remote_conflict", remote_temp_path=f".uploading-{i}-test.bin")
                 for i in range(1, 18)]
        summary = self.call("retention-summary")
        self.assertEqual(summary["groups"]["review"], {"count": 17, "size": 68})
        self.assertEqual(summary["groups"]["normal"]["count"], 0)
        self.assertEqual(summary["due"], 0)
        self.assertFalse(self.call("retention-preview")["ids"])
        preview = self.call("retention-preview", scope="review")
        self.assertEqual(preview["review"], 17)
        self.assertNotIn("test.bin", str(preview))
        self.assertFalse(self.call("retention-clean", token=preview["token"], scope="all")["changed"])
        self.assertTrue(all(p.is_file() for p in paths))
        result = self.call("retention-clean", token=preview["token"], scope="review")
        self.assertEqual((result["count"], result["size"]), (17, 68))
        self.assertTrue(all(not p.exists() for p in paths))
        self.assertTrue(all(self.db.protected_remote(f".uploading-{i}-test.bin") for i in range(1, 18)))
        self.assertFalse(self.call("retention-clean", token=preview["token"], scope="review")["changed"])

    def test_linux_all_skips_pins_and_retry_and_observes_batch_limit(self):
        keep = self.add(1, failure_kind="remote_conflict")
        self.db.retention.protect(123, 1, self.db.get(1)["updated_at"], True)
        retry = self.add(2, next_retry_at=10**11)
        paths = [self.add(i, failure_kind="remote_conflict" if i % 2 else None) for i in range(3, 55)]
        data = self.call("retention-summary")
        self.assertEqual(data["groups"]["busy"]["count"], 1)
        self.assertEqual(data["groups"]["pinned"]["count"], 1)
        preview = self.call("retention-preview", scope="all")
        self.assertEqual(len(preview["ids"]), 50)
        self.assertEqual(preview["review"], 25)
        self.assertEqual(self.call("retention-clean", scope="all", token=preview["token"])["count"], 50)
        self.assertEqual(sum(p.exists() for p in paths), 2)
        self.assertTrue(keep.exists() and retry.exists())
        with self.assertRaises(ValueError):
            self.call("retention-preview", scope="unknown")
