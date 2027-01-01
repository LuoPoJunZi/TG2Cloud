"""Offline Media lifecycle tests. No Docker daemon, Linux user or service is touched."""

import builtins
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, mock_open, patch

from media import install
from media.deploy import compose, console, https, lifecycle
from media.deploy import runtime as rt


def plan(mode="systemd", bot=False):
    return {
        "project": rt.PROJECT,
        "mode": mode,
        "bot": bot,
        "domain": "",
        "port": 8443,
        "tag": "test",
    }


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for key in ("APP", "CONF", "STATE", "SYSTEM"):
            ctx = patch.object(rt, key, self.root / key)
            ctx.start()
            self.addCleanup(ctx.stop)
        rt.SYSTEM.mkdir()
        command = patch.object(lifecycle, "COMMAND", self.root / "bin/tg2cloud-media")
        command.start()
        self.addCleanup(command.stop)
        self.binary = self.root / "media-server"
        self.binary.write_bytes(b"\x7fELF\x02\x01" + bytes(12) + b"\x3e\x00")

        def mock(obj, name, **kwargs):
            p = patch.object(obj, name, **kwargs)
            self.addCleanup(p.stop)
            return p.start()

        mock(rt.platform, "machine", return_value="x86_64")
        mock(rt.shutil, "which", return_value="fake-tool")
        mock(lifecycle, "user", return_value=(10001, 10001))
        mock(lifecycle.os, "chown", create=True)
        self.ownership = mock(rt, "owner_mode", return_value=(0, 0o700))
        mock(rt.time, "sleep")
        mock(
            rt.http.client, "HTTPConnection"
        ).return_value.getresponse.return_value = Mock(
            status=401, getheader=Mock(return_value='Basic realm="TG2Cloud Media"')
        )
        self.run_cmd = mock(rt, "run", return_value="")
        self.docker = mock(
            rt,
            "docker",
            side_effect=lambda *args: "web" if args[-1] == "--services" else "",
        )

    def perform(self, action, p):
        old, current = lifecycle.inspect(action, p)
        lifecycle.execute(action, old, current, self.binary)

    def test_media_prompt_reads_controlling_tty_when_stdin_is_script(self):
        tty = mock_open(read_data="3\n")
        with (
            patch.object(console, "_ORIGINAL_INPUT", builtins.input),
            patch.object(console.os, "isatty", return_value=False),
            patch("builtins.open", tty),
        ):
            self.assertEqual(console.ask("请选择: "), "3")
        self.assertEqual(tty.call_count, 2)
        self.assertEqual(tty.call_args_list[0].args[0], "/dev/tty")
        self.assertEqual(tty.call_args_list[1].args[0], "/dev/tty")

    def test_preview_cancel_and_uninstall_confirmation(self):
        with patch.object(lifecycle, "execute") as apply:
            install.manage(install.parse(["install", "--check"]))
            with patch("builtins.input", return_value="n"):
                install.manage(install.parse(["install"]))
            apply.assert_not_called()
        self.perform("install", plan())
        with (
            patch.object(lifecycle, "execute") as apply,
            patch("builtins.input", return_value="yes"),
        ):
            install.manage(install.parse(["uninstall", "--yes"]))
            install.manage(install.parse(["uninstall", "--check"]))
            apply.assert_not_called()
            with self.assertRaises(ValueError):
                install.manage(
                    install.parse(["upgrade", "--mode", "compose", "--check"])
                )
        self.assertTrue(rt.APP.exists())

    def test_installed_manager_is_independent(self):
        self.perform("install", plan("compose"))
        self.assertEqual(lifecycle.COMMAND.read_bytes(), lifecycle.LAUNCH)
        entry = rt.APP / "admin/install.py"
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(entry), "--help"],
            cwd=self.root,
            check=False,
            capture_output=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"renew", result.stdout)
        self.assertFalse(list((rt.APP / "admin").rglob("*.env")))
        self.perform("upgrade", plan("compose"))
        self.assertTrue(entry.exists())
        self.perform("uninstall", plan("compose"))
        self.assertFalse(lifecycle.COMMAND.exists())
        self.assertTrue((rt.CONF / "site.env").is_file())

    def test_other_command_and_timer_never_overwritten(self):
        lifecycle.COMMAND.parent.mkdir()
        lifecycle.COMMAND.write_bytes(b"foreign")
        with self.assertRaisesRegex(ValueError, "同名管理"):
            self.perform("install", plan())
        self.assertEqual(lifecycle.COMMAND.read_bytes(), b"foreign")
        lifecycle.COMMAND.unlink()
        timer = rt.SYSTEM / https.TIMER
        timer.write_text("other")
        with self.assertRaisesRegex(ValueError, "续期单元"):
            self.perform(
                "install", dict(plan(), domain="media.example", acme="standalone")
            )
        self.assertEqual(timer.read_text(), "other")
        self.assertFalse(rt.APP.exists())

    def test_source_menu_and_submenu_navigation(self):
        with patch(
            "builtins.input", side_effect=["", "Media.Example", "1", "", "y", ""]
        ):
            args = install.parse(console.options("install"))
        self.assertEqual(
            (args.mode, args.domain, args.port), ("compose", "media.example", 443)
        )
        self.assertTrue(args.auto_https and args.bot)
        self.perform("install", plan())
        with patch(
            "builtins.input", side_effect=["4", "0", "6", "0", "6", "2", "99", "0"]
        ):
            self.assertEqual(
                [console.menu() for _ in range(5)],
                ["back", "back", "renew", "uninstall", None],
            )
        with patch("builtins.input", return_value=""):
            self.assertEqual(console.options("https"), [])
        with (
            patch("builtins.input", return_value="n"),
            patch.object(console, "service") as service,
        ):
            console.operate("stop", False)
            service.assert_not_called()

    def test_auto_preview_and_cancel_never_request_certificate(self):
        with (
            patch.object(https, "LIVE", self.root / "live"),
            patch.object(https, "SYSTEMD", self.root),
            patch.object(https.socket, "socket"),
            patch.object(lifecycle, "execute") as execute,
            patch("builtins.input", return_value="n"),
        ):
            args = ["install", "--domain", "media.example", "--auto-https"]
            install.manage(install.parse([*args, "--check"]))
            install.manage(install.parse(args))
            execute.assert_not_called()
            self.assertFalse(
                any(c.args[0] == "certbot" for c in self.run_cmd.call_args_list)
            )
            self.assertFalse(rt.APP.exists())

    def test_wait_local_accepts_onboarding_health_response(self):
        response = Mock(
            status=200,
            read=Mock(return_value=b'{ "ready": true }\n'),
            getheader=Mock(return_value=""),
        )
        with patch.object(rt.http.client, "HTTPConnection") as connection:
            connection.return_value.getresponse.return_value = response
            rt.wait_local()
        connection.return_value.request.assert_called_once_with("GET", "/health")

    def test_proxy_certificate_files_are_root_readable(self):
        folder = self.root / "live/media.example"
        folder.mkdir(parents=True)
        (folder / "fullchain.pem").write_bytes(b"chain")
        (folder / "privkey.pem").write_bytes(b"private")
        rt.CONF.mkdir()
        with patch.object(https, "LIVE", folder.parent):
            https.sync_files(plan("compose", True) | {"domain": "media.example"}, 10001, 10001, lifecycle.atomic)
        if os.name != "nt":
            self.assertEqual((rt.CONF / "fullchain.pem").stat().st_mode & 0o777, 0o644)
            self.assertEqual((rt.CONF / "privkey.pem").stat().st_mode & 0o777, 0o600)

    def test_occupied_http_uses_explicit_webroot(self):
        p = dict(plan(), domain="media.example", acme="standalone")
        with (
            patch.object(https, "LIVE", self.root / "live"),
            patch.object(https, "SYSTEMD", self.root),
            patch.object(https.socket, "socket") as sock,
            patch.object(rt, "check_certificate"),
        ):
            sock.return_value.__enter__.return_value.bind.side_effect = OSError
            with self.assertRaisesRegex(ValueError, "80 端口"):
                https.preview(p, None)
            p["acme"] = str(self.root)
            https.preview(p, None)
            https.obtain(p)
            cmd = self.run_cmd.call_args.args
            self.assertEqual(cmd[:2], ("certbot", "certonly"))
            self.assertEqual(cmd[-3:], ("--webroot", "-w", str(self.root)))
            self.assertNotIn("--nginx", cmd)
            (https.LIVE / p["domain"]).mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, "已有证书"):
                https.preview(p, None)

    def test_failed_issuance_does_not_stop_old_site(self):
        self.perform("install", plan("compose"))
        old = (rt.CONF / "instance.json").read_bytes()
        with (
            patch.object(https, "preview"),
            patch.object(https, "check_ports"),
            patch.object(https, "obtain", side_effect=RuntimeError("ACME")),
            patch.object(rt, "deactivate") as stop,
        ):
            with self.assertRaisesRegex(RuntimeError, "ACME"):
                install.manage(
                    install.parse(
                        ["https", "--domain", "media.example", "--auto-https", "--yes"]
                    )
                )
            stop.assert_not_called()
        self.assertEqual((rt.CONF / "instance.json").read_bytes(), old)

    def test_timer_error_cannot_prevent_site_rollback(self):
        self.perform("install", plan("compose"))
        original = (rt.APP / "compose.yaml").read_bytes()
        old = json.loads((rt.CONF / "instance.json").read_bytes())
        with (
            patch.object(https, "sync_files"),
            patch.object(https, "verify_live"),
            patch.object(https, "timer", side_effect=OSError("timer unavailable")),
            patch.object(rt, "activate") as activate,
        ):
            with self.assertRaisesRegex(OSError, "timer unavailable"):
                lifecycle.execute(
                    "https",
                    old,
                    dict(old, domain="media.example", acme="standalone"),
                    None,
                )
            self.assertEqual(activate.call_count, 2)
            self.assertEqual(activate.call_args.args[0], old)
        self.assertEqual((rt.APP / "compose.yaml").read_bytes(), original)
        self.assertEqual(json.loads((rt.CONF / "instance.json").read_bytes()), old)

    def test_https_reconfigure_and_renew(self):
        self.perform("install", plan("compose"))
        old = json.loads((rt.CONF / "instance.json").read_bytes())
        folder = self.root / "live/media.example"
        folder.mkdir(parents=True)
        for name in https.FILES:
            (folder / name).write_bytes(b"fixture-1")
        with (
            patch.object(https, "LIVE", folder.parent),
            patch.object(https, "preview"),
            patch.object(https, "check_ports"),
            patch.object(rt, "check_certificate"),
            patch.object(https, "verify_live") as verify,
            patch.object(
                https, "secure_certificate_file", wraps=https.secure_certificate_file
            ) as secure,
            patch.object(rt, "stage") as stage,
        ):
            self.docker.side_effect = lambda *args: "web nginx" if args[-1] == "--services" else ""
            install.manage(
                install.parse(
                    ["https", "--domain", "media.example", "--auto-https", "--yes"]
                )
            )
            stage.assert_not_called()
            verify.assert_called_once()
            self.assertEqual(
                json.loads((rt.CONF / "instance.json").read_bytes())["tag"], old["tag"]
            )
            self.assertTrue((rt.SYSTEM / https.TIMER).is_file())
            with patch.object(rt, "restart_service") as restart:
                console.operate("renew", False)
                restart.assert_not_called()
                (folder / "fullchain.pem").write_bytes(b"fixture-2")
                console.operate("renew", False)
                self.assertEqual(restart.call_args.args[1], "nginx")
                self.assertEqual((rt.CONF / "fullchain.pem").read_bytes(), b"fixture-2")
                console.operate("renew", False)
                self.assertEqual(restart.call_count, 1)
                (folder / "fullchain.pem").write_bytes(b"fixture-3")
                restart.side_effect = [RuntimeError("health"), None]
                with self.assertRaisesRegex(RuntimeError, "health"):
                    console.operate("renew", False)
                self.assertEqual((rt.CONF / "fullchain.pem").read_bytes(), b"fixture-2")
                self.assertTrue(
                    any(call.args[1] == "privkey.pem" for call in secure.call_args_list)
                )
            self.perform("uninstall", plan("compose"))
            self.assertFalse((rt.SYSTEM / https.TIMER).exists())
            self.assertTrue((folder / "fullchain.pem").exists())

    def test_password_failure_restores_previous_configuration(self):
        self.perform("install", plan("compose"))
        before = (rt.CONF / "site.env").read_bytes()
        with (
            patch.object(console, "password", return_value="synthetic-password"),
            patch.object(
                rt, "restart_service", side_effect=[RuntimeError("health"), None]
            ) as restart,
        ):
            with self.assertRaisesRegex(RuntimeError, "health"):
                console.change_env(plan("compose"), False)
            self.assertEqual(restart.call_count, 2)
        self.assertEqual((rt.CONF / "site.env").read_bytes(), before)

    def test_log_display_hides_links_and_credentials(self):
        with patch("builtins.print") as output:
            console.display_logs(
                "worker ready\napi_hash=synthetic\nhttps://example.invalid/synthetic\nCookie: synthetic"
            )
        self.assertNotIn("synthetic", str(output.call_args_list))
        self.assertIn("worker ready", str(output.call_args_list))

    def test_binary_preview_detects_wrong_format_and_arch(self):
        for header in (
            bytes(18) + b"\x3e\0",
            b"\x7fELF\x02\x01" + bytes(12) + b"\xb7\0",
        ):
            self.binary.write_bytes(header)
            with self.assertRaisesRegex(ValueError, "架构"):
                install.manage(
                    install.parse(["install", "--binary", str(self.binary), "--check"])
                )
            self.assertFalse(rt.APP.exists())

    def test_listener_login_uses_only_own_service(self):
        self.perform("install", plan("compose"))
        with (
            patch.object(os, "isatty", return_value=True),
            patch.dict(
                os.environ,
                DOCKER_HOST="tcp://example.invalid",
                COMPOSE_FILE="other.yaml",
            ),
            patch("builtins.input", side_effect=["7", "1", "n", "y", "y"]),
            patch.object(subprocess, "run") as run,
        ):
            self.assertEqual(console.menu(), "listener-login")
            console.listener_login(plan("compose", True))
            run.assert_not_called()
            console.listener_login(plan("compose", True))
            cmd = run.call_args.args[0]
            self.assertIn("unix:///var/run/docker.sock", cmd)
            self.assertIn(str(rt.APP / "compose.yaml"), cmd)
            self.assertEqual(cmd[-4:], ["-B", "-m", "media.bot", "listener-login"])
            self.assertNotIn("COMPOSE_FILE", run.call_args.kwargs["env"])
            self.assertNotIn("DOCKER_HOST", run.call_args.kwargs["env"])
            console.listener_login(plan("systemd", True))
            cmd = run.call_args.args[0]
            self.assertIn("--uid=tg2media", cmd)
            self.assertIn(f"EnvironmentFile={rt.CONF}/bot.env", cmd)
            self.assertIn(rt.APP / "venv/bin/python", cmd)

    def test_bot_credentials_do_not_switch_accounts(self):
        path = rt.CONF / "bot.env"
        rt.CONF.mkdir()
        path.write_text("TG2CLOUD_MEDIA_ADMIN_ID=12\n")
        with (
            patch.object(
                lifecycle, "credentials", return_value={"TG2CLOUD_MEDIA_ADMIN_ID": "34"}
            ),
            self.assertRaisesRegex(ValueError, "原 Bot"),
        ):
            console.change_env(plan("compose", True), True)
        self.assertEqual(path.read_text(), "TG2CLOUD_MEDIA_ADMIN_ID=12\n")

    def test_missing_unit_only_allowed_during_fresh_install(self):
        self.run_cmd.side_effect = subprocess.CalledProcessError(4, "systemctl")
        self.assertEqual(
            rt.unit_property("tg2cloud-media.service", "FragmentPath", False), ""
        )
        with self.assertRaises(subprocess.CalledProcessError):
            rt.unit_property("tg2cloud-media.service", "FragmentPath", True)
        self.run_cmd.side_effect = subprocess.CalledProcessError(1, "systemctl")
        with self.assertRaises(subprocess.CalledProcessError):
            rt.unit_property("tg2cloud-media.service", "FragmentPath", False)

    def test_install_upgrade_remove_resume(self):
        for mode in ("systemd", "compose"):
            with self.subTest(mode=mode):
                for k in ("APP", "STATE", "CONF"):
                    setattr(rt, k, self.root / (k + mode))
                p = plan(mode)
                self.perform("install", p)
                program = rt.APP / (
                    "media-server" if mode == "systemd" else "image/media-server"
                )
                self.assertEqual(program.read_bytes(), self.binary.read_bytes())
                with self.assertRaises(ValueError):
                    self.perform("install", p)
                (rt.CONF / "site.env").write_text("SYNTHETIC=retained")
                media = rt.STATE / "tg2cloud-media-v1"
                media.mkdir()
                with sqlite3.connect(media / "media.db") as db:
                    db.execute("CREATE TABLE marker(n INTEGER)")
                    db.execute("INSERT INTO marker VALUES(7)")
                db.close()
                original = media / "original"
                original.write_bytes(b"retained")
                self.binary.write_bytes(self.binary.read_bytes() + b"next")
                self.perform("upgrade", p)
                self.assertEqual(program.read_bytes(), self.binary.read_bytes())
                self.perform("uninstall", p)
                self.assertFalse(rt.APP.exists())
                self.assertFalse(list(rt.SYSTEM.glob("*.service")))
                self.assertEqual(original.read_bytes(), b"retained")
                copy = next(
                    self.root.glob(
                        ".tg2cloud-media-backup-*/tg2cloud-media-v1/media.db"
                    )
                )
                db = sqlite3.connect(copy)
                self.assertEqual(db.execute("SELECT n FROM marker").fetchone(), (7,))
                db.close()
                self.perform("install", p)
                self.assertEqual(
                    (rt.CONF / "site.env").read_text(), "SYNTHETIC=retained"
                )
                self.assertEqual(original.read_bytes(), b"retained")
                self.perform("uninstall", p)
        commands = [c.args for c in self.docker.call_args_list]
        self.assertTrue(any("down" in c and "--timeout" in c for c in commands))
        for command in commands:
            self.assertFalse(
                {"--volumes", "-v", "--remove-orphans", "prune"} & set(command)
            )

    def test_failed_switch_restores_running_program_and_units(self):
        p = plan()
        self.perform("install", p)
        before = (rt.APP / "media-server").read_bytes()
        self.binary.write_bytes(before + b"new")
        with patch.object(
            rt, "activate", side_effect=[RuntimeError("health"), None]
        ) as activate:
            with self.assertRaisesRegex(RuntimeError, "health"):
                self.perform("upgrade", p)
            self.assertEqual(activate.call_count, 2)
        self.assertEqual((rt.APP / "media-server").read_bytes(), before)
        lifecycle.inspect("upgrade", p)
        self.assertTrue((rt.SYSTEM / "tg2cloud-media.service").is_file())

    def test_precheck_and_backup_failure_never_replace(self):
        p = plan()
        self.perform("install", p)
        old = (rt.APP / "media-server").read_bytes()
        self.binary.write_bytes(b"broken")
        with patch.object(rt, "deactivate") as stop, self.assertRaises(ValueError):
            self.perform("upgrade", p)
        stop.assert_not_called()
        with (
            patch.object(lifecycle, "snapshot", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            self.perform("uninstall", p)
        self.assertEqual((rt.APP / "media-server").read_bytes(), old)
        (rt.SYSTEM / "tg2cloud-media.service").write_text("foreign")
        with self.assertRaises(ValueError):
            self.perform("uninstall", p)

    def test_first_compose_preflight_uses_staged_files(self):
        for bot in (False, True):
            work = self.root / ("with-bot" if bot else "web")
            work.mkdir()
            p = plan("compose", bot)

            def validate(app, *args, work=work):
                self.assertFalse(rt.CONF.exists())
                services = json.loads((app / "compose.yaml").read_bytes())["services"]
                for name, service in services.items():
                    env = Path(service["env_file"][0]["path"])
                    self.assertEqual(env.parent, work / "bundle")
                    self.assertTrue(env.is_file())
                    self.assertEqual(
                        env.name, "bot.env" if name == "bot" else "site.env"
                    )

            with patch.object(rt, "compose", side_effect=validate) as preflight:
                app, _ = rt.stage(work, p, self.binary, 10001, 10001)
                preflight.assert_called_once()
            config = app / "compose.yaml"
            self.assertEqual(rt.digest(config), p["compose_sha"])
            for service in json.loads(config.read_bytes())["services"].values():
                self.assertTrue(service["env_file"][0]["path"].startswith(rt.ETC + "/"))
            self.assertFalse(list((app / "image").rglob("*.env")))

    def test_compose_preflight_failure_keeps_old_service(self):
        p = plan("compose")
        self.perform("install", p)
        original = (rt.APP / "compose.yaml").read_bytes()
        with (
            patch.object(rt, "compose", side_effect=RuntimeError("bad config")),
            patch.object(rt, "deactivate") as stop,
        ):
            with self.assertRaisesRegex(RuntimeError, "bad config"):
                self.perform("upgrade", p)
            stop.assert_not_called()
        self.assertEqual((rt.APP / "compose.yaml").read_bytes(), original)

    def test_compose_rollback_keeps_original_image(self):
        p = plan("compose")
        self.perform("install", p)
        before = (rt.APP / "compose.yaml").read_bytes()
        with patch.object(
            rt, "activate", side_effect=[RuntimeError("health"), None]
        ) as start:
            with self.assertRaisesRegex(RuntimeError, "health"):
                self.perform("upgrade", p)
            self.assertEqual(start.call_count, 2)
        self.assertEqual((rt.APP / "compose.yaml").read_bytes(), before)
        lifecycle.inspect("upgrade", p)

    def test_openssl_checks_expiry_separately_from_hostname(self):
        with patch.object(rt.ssl, "SSLContext"):
            self.run_cmd.side_effect = [
                "Certificate will not expire",
                "Hostname media.test does match certificate",
            ]
            rt.check_certificate("media.test")
            expiry, host = self.run_cmd.call_args_list
            self.assertEqual(expiry.args[-2:], ("-checkend", "0"))
            self.assertNotIn("-checkhost", expiry.args)
            self.assertEqual(host.args[-2:], ("-checkhost", "media.test"))
            self.assertNotIn("-checkend", host.args)
            self.run_cmd.side_effect = [
                "Certificate will not expire",
                "Hostname media.test does NOT match certificate",
            ]
            with self.assertRaises(ValueError):
                rt.check_certificate("media.test")
            self.run_cmd.side_effect = [
                "Certificate will not expire",
                subprocess.CalledProcessError(1, "openssl"),
            ]
            with self.assertRaisesRegex(ValueError, "主机名"):
                rt.check_certificate("media.test")
            self.run_cmd.side_effect = subprocess.CalledProcessError(1, "openssl")
            with self.assertRaisesRegex(ValueError, "有效期"):
                rt.check_certificate("media.test")

    def test_missing_certificate_stops_before_switch(self):
        with (
            patch.object(
                rt, "check_certificate", side_effect=ValueError("certificate")
            ),
            patch.object(rt, "deactivate") as stop,
        ):
            with self.assertRaisesRegex(ValueError, "certificate"):
                self.perform("install", {**plan(), "domain": "media.example.org"})
            stop.assert_not_called()
        self.assertFalse(rt.APP.exists())

    def test_config_and_snapshot_protection(self):
        self.perform("install", plan())
        self.ownership.side_effect = lambda path: (
            0,
            0o644 if path.name == "site.env" else 0o700,
        )
        with self.assertRaisesRegex(ValueError, "独占"):
            lifecycle.inspect("upgrade", plan())
        self.ownership.side_effect = None
        marker = rt.CONF / "instance.json"
        saved = marker.read_bytes()
        marker.write_text("[]")
        with self.assertRaises(ValueError):
            lifecycle.inspect("upgrade", plan())
        marker.write_bytes(saved)
        (rt.STATE / "tg2cloud-media-v1").mkdir()
        (rt.STATE / "tg2cloud-media-v1/media.db-wal").write_bytes(b"fixture")
        with self.assertRaisesRegex(ValueError, "旁文件"):
            self.perform("upgrade", plan())
        self.assertTrue(rt.APP.is_dir())

    def test_unsafe_owner_and_writable_program_refused(self):
        self.perform("install", plan())
        for identity in ((1000, 0o700), (0, 0o777)):
            self.ownership.return_value = identity
            with self.assertRaisesRegex(ValueError, "root"):
                lifecycle.inspect("uninstall", plan())

    def test_foreign_compose_rejected(self):
        p = plan("compose")
        self.docker.side_effect = ["v2.39", "container", "/other/compose.yaml web"]
        with self.assertRaises(ValueError):
            lifecycle.inspect("install", p)
        self.docker.side_effect = lambda *args: (
            "web" if args[-1] == "--services" else ""
        )
        self.perform("install", p)
        (rt.APP / "compose.yaml").write_text("foreign")
        with self.assertRaises(ValueError):
            self.perform("uninstall", p)

    def test_legacy_adoption_requires_matching_units(self):
        p = plan()
        self.perform("install", p)
        (rt.CONF / "instance.json").unlink()
        with self.assertRaises(ValueError):
            lifecycle.inspect("upgrade", p)
        old, _ = lifecycle.inspect("upgrade", p, adopt=True)
        self.assertTrue(old["installed"])
        with self.assertRaises(ValueError):
            lifecycle.inspect("upgrade", plan(bot=True), adopt=True)

    def test_export_and_compose_config(self):
        for bot, domain in [(False, ""), (True, "media.example.org")]:
            out = self.root / ("full" if bot else "local")
            with (
                patch.object(os, "getuid", create=True, return_value=10001),
                patch.object(os, "getgid", create=True, return_value=10001),
            ):
                compose.export(out, self.binary, domain, 8443, bot)
            config = json.loads((out / "compose.yaml").read_text())
            self.assertEqual(config["name"], "tg2cloud-media-standalone")
            services = config["services"]
            self.assertEqual("bot" in services, bot)
            self.assertEqual("nginx" in services, bool(domain))
            self.assertEqual(services["web"]["build"]["context"], "./image")
            for name, service in services.items():
                if name in {"web", "bot"}:
                    self.assertEqual(service["user"], "10001:10001")
                self.assertTrue(service["read_only"])
                self.assertEqual(service["cap_drop"], ["ALL"])
                self.assertNotIn("privileged", service)
                self.assertNotIn("ports", service)
            self.assertFalse(list((out / "image").rglob("*.env")))
            context = out / "image"
            self.assertTrue((context / "snapshot.json").is_file())
            self.assertTrue((context / "src").is_dir())
            self.assertTrue((context / "media").is_dir())
            ignore = (context / ".dockerignore").read_text().splitlines()
            self.assertEqual(ignore[0], "**")
            self.assertNotIn("COPY . ", (context / "Dockerfile").read_text())
            self.assertNotIn("!*.env", ignore)
            self.assertFalse(list(out.glob("*.service")))
            if bot:
                self.assertTrue((out / "image/media/bot/service.py").exists())
                self.assertEqual(len(services["bot"]["volumes"]), 1)
                self.assertEqual(len(services["web"]["volumes"]), 1)
                self.assertTrue((out / "data/bot/downloads").is_dir())
            if cli := os.environ.get("MEDIA_COMPOSE_CLI"):
                subprocess.run(
                    [cli, "-f", str(out / "compose.yaml"), "config", "--quiet"],
                    cwd=out,
                    check=True,
                    timeout=30,
                )
