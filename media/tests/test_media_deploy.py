"""Offline deployment bundle tests. Do not require root or run systemctl."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from media.deploy import runtime
from media.deploy.prepare import prepare, units


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.binary = self.root / "media"
        self.binary.write_bytes(b"\x7fELF\x02\x01" + bytes(12) + b"\x3e\x00")
        self.out = self.root / "dist"

    def test_default_private_no_existing_gateway(self):
        prepare(self.out, self.binary)
        self.assertEqual(
            {f.name for f in self.out.iterdir()},
            {"media-server", "site.env", "tg2cloud-media.service"},
        )
        unit = (self.out / "tg2cloud-media.service").read_text()
        env = (self.out / "site.env").read_text().splitlines()
        self.assertIn("TG2CLOUD_MEDIA_PASSWORD=", env)
        self.assertIn("TG2CLOUD_MEDIA_ONBOARDING=1", env)
        health = next(
            line for line in env if line.startswith("TG2CLOUD_MEDIA_HEALTH_KEY=")
        )
        self.assertTrue(health.split("=", 1)[1])
        for unexpected in (
            "-domain",
            "-bot-inbox",
            "CAP_NET",
            "clouddrive2",
            "openlist",
            "/opt/tg2cloud-proxy",
            "docker",
        ):
            self.assertNotIn(unexpected, unit)
        self.assertIn("User=tg2media", unit)
        self.assertIn("StateDirectory=tg2cloud-media", unit)
        with self.assertRaises(FileExistsError):
            prepare(self.out, self.binary)

    def test_domain_and_bot(self):
        self.binary.write_bytes(b"\x7fELF\x02\x01" + bytes(12) + b"\xb7\x00")
        prepare(self.out, self.binary, "media.example.org", 443, True)
        site = (self.out / "tg2cloud-media.service").read_text()
        proxy = (self.out / "nginx.conf").read_text()
        bot = (self.out / "tg2cloud-media-bot.service").read_text()
        self.assertIn("-domain media.example.org -proxy", site)
        self.assertIn("proxy_pass http://127.0.0.1:17880", proxy)
        self.assertNotIn("tls-cert", site)
        self.assertNotIn("LoadCredential", site)
        self.assertNotIn("site.env", bot)
        self.assertNotIn("bot.env", site)
        self.assertIn("-bot-inbox /var/lib/tg2cloud-media/bot/downloads", site)
        for name in (
            "site.env",
            "bot.env",
            "snapshot.json",
            "nginx.conf",
            "media/bot/__main__.py",
            "src/tg2cloud/app.py",
            "bot.lock.txt",
        ):
            self.assertTrue((self.out / name).is_file(), name)
        self.assertFalse(
            any(p.suffix in (".db", ".session", ".pyc") for p in self.out.rglob("*"))
        )
        self.assertIn("ExecStart=/usr/sbin/nginx", units("media.example.org", 443)["tg2cloud-media-nginx.service"])

    def test_packaged_bot_init(self):
        prepare(self.out, self.binary, bot=True)
        data = self.root / "data"
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ}
        env.update(
            PYTHONPATH=str(self.out / "src"),
            PYTHONUTF8="1",
            TG2CLOUD_MEDIA_ROOT=str(data.resolve()),
            TG2CLOUD_MEDIA_API_ID="42",
            TG2CLOUD_MEDIA_API_HASH="synthetic",
            TG2CLOUD_MEDIA_ADMIN_ID="44",
            TG2CLOUD_MEDIA_BOT_TOKEN="12:test",
        )
        subprocess.run(
            [sys.executable, "-B", "-m", "media.bot", "init"],
            cwd=self.out,
            env=env,
            check=True,
            timeout=30,
        )
        self.assertTrue((data / "bot/downloads").is_dir())
        self.assertFalse(list(data.rglob("*.session")))

    def test_invalid_options(self):
        for domain in (
            "-test.local",
            "media.example.org\nExecStart=/bin/bad",
            "192.168.1.1",
            "../example.org",
            "user@media.test",
            "https://media.test",
            "xn--a.example/",
        ):
            with self.assertRaises(ValueError):
                units(domain)
        for port in (-1, 0, 65536, 17880):
            with self.assertRaises(ValueError):
                units("media.test", port)
        with self.assertRaises(ValueError):
            units("", 80)
        self.binary.write_bytes(b"invalid executable")
        with self.assertRaises(ValueError):
            prepare(self.out, self.binary)
        self.assertFalse(self.out.exists())

    def test_resource_snapshot_is_read_only_and_reports_unknown_memory(self):
        state = self.root / "state"
        state.mkdir()
        with patch("media.deploy.runtime.Path.read_text", side_effect=OSError):
            result = runtime.resources(state)
        self.assertGreater(result["disk_free"], 0)
        self.assertIsNone(result["memory_available"])
