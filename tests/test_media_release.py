"""Offline Media distribution contract, no credentials or real installation."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tg2cloud.cli import management
from tg2cloud.deployment import releases

ROOT = Path(__file__).resolve().parents[1]


def tool(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / ".github/scripts" / (name + ".py"))
    loaded = importlib.util.module_from_spec(spec)
    with patch.object(sys, "path", list(sys.path)):
        spec.loader.exec_module(loaded)
    return loaded


build = tool("media_release")
cleanup = tool("cleanup_releases")
IMAGE = "ghcr.io/luopojunzi/tg2cloud-media@sha256:" + "3" * 64
COMMIT = "a" * 40
TAG = build.TAG


class MediaReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.base = Path(tmp.name).resolve()
        cls.dist = cls.base / "dist"
        for arch, code in build.ARCHES.items():
            binary = cls.base / arch
            binary.write_bytes(b"\x7fELF\x02\x01" + bytes(12) + bytes([code]) + bytes(45))
            build.package(cls.dist, "linux-" + arch, COMMIT, binary=binary)
        build.package(cls.dist, "compose", COMMIT, image=IMAGE)
        build.verify(cls.dist, COMMIT, create=True)
        cls.data = {p.name: p.read_bytes() for p in cls.dist.iterdir()}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.marker = {"tag": TAG, "commit": COMMIT}
        self.client = Mock()
        self.client.resolve.return_value = releases.Release(TAG, COMMIT)
        self.meta = {"draft": False, "prerelease": False, "tag_name": TAG, "assets": [
            {"name": key, "browser_download_url": f"https://github.com/LuoPoJunZi/TG2Cloud/releases/download/{TAG}/{key}",
             "digest": "sha256:" + hashlib.sha256(data).hexdigest()}
            for key, data in self.data.items()
        ]}
        self.client.json.return_value = self.meta

    def download(self, machine="x86_64"):
        with patch("tg2cloud.addons.external_webdav.releases.read_asset",
                   side_effect=lambda url, limit: self.data[url.split("/")[-1]]):
            return releases.media_package(self.root, self.marker, self.client, machine)

    def test_both_native_and_compose_contract(self):
        build.verify(self.dist, COMMIT)
        for kind in ("linux-amd64", "linux-arm64", "compose"):
            with tarfile.open(self.dist / build.filename(kind)) as f:
                names = [m.name.split("/", 1)[1] for m in f]
            self.assertNotIn("site.env", names)
            self.assertFalse(any(n.endswith((".env", ".db", ".session", ".pyc", ".pem")) for n in names))
            self.assertIn("LICENSE", names)
            if kind == "compose":
                self.assertIn("media/compose_setup.py", names)
                self.assertNotIn("media-server", names)
            else:
                self.assertIn("media/deploy/.dockerignore", names)
                self.assertIn("media/bot/__main__.py", names)
                self.assertIn("requirements/bot.lock.txt", names)
                self.assertNotIn("media/backend/go.mod", names)
        with self.assertRaises(ValueError):
            build.package(self.root, "linux-arm64", COMMIT, binary=self.base / "amd64")
        with self.assertRaises(ValueError):
            build.verify(self.dist, "b" * 40)

    def test_download_and_bootstrap_launch(self):
        (self.root / ".bootstrap-release.json").write_text(json.dumps(self.marker), encoding="ascii")
        with (patch.object(releases, "ReleaseClient", return_value=self.client),
              patch("platform.machine", return_value="aarch64"),
              patch("tg2cloud.addons.external_webdav.releases.read_asset",
                    side_effect=lambda url, limit: self.data[url.split("/")[-1]]),
              patch.object(management.subprocess, "run") as launch):
            launch.return_value.returncode = 0
            self.assertEqual(management.launch_media(self.root, ["--release", TAG, "install", "--check"]), 0)
            command = launch.call_args.args[0]
            self.assertEqual(command[-2:], ["install", "--check"])
            self.assertEqual(Path(command[3]).name, "install.py")
            with self.assertRaises(ValueError):
                management.launch_media(self.root, ["--release", "v0.0.0"])
            launch.assert_called_once()
        root = self.download()
        self.assertEqual(json.loads((root / "media-release.json").read_bytes())["arch"], "amd64")

    def test_reject_unsupported_arch_or_moved_tag(self):
        with self.assertRaises(ValueError):
            self.download("armv7l")
        self.client.resolve.side_effect = [releases.Release(TAG, COMMIT), releases.Release(TAG, "b"*40)]
        with self.assertRaises(ValueError):
            self.download()

    def test_reject_invalid_assets(self):
        assets = self.meta["assets"]
        archive = next(a for a in assets if "amd64" in a["name"])
        for override in ({"draft": True}, {"prerelease": True}, {"assets": []}, {"assets": assets + [archive]}):
            with patch.dict(self.meta, override), self.assertRaises(ValueError):
                self.download()
        for override in ({"digest": "sha256:" + "0"*64}, {"browser_download_url": "https://example.invalid/unsafe"}):
            with patch.dict(archive, override), self.assertRaises(ValueError):
                self.download()
        with patch.dict(self.data, {build.SUMS: b"broken"}), self.assertRaises(ValueError):
            self.download()

    def test_archive_member_and_expanded_size_limits(self):
        archive = self.root / build.filename("linux-amd64")
        with tarfile.open(archive, "w:gz") as stream:
            for index in range(513):
                member = tarfile.TarInfo(f"{archive.name[:-7]}/extra-{index}")
                member.size = 0
                stream.addfile(member)
        with self.assertRaises(ValueError):
            build.verify_one(archive, "linux-amd64", COMMIT)

    def test_compose_private_setup(self):
        from media.compose_setup import render, setup
        for bad in ("latest", IMAGE.split("@")[0] + ":latest", IMAGE.replace("luopojunzi", "untrusted")):
            with self.assertRaises(ValueError):
                render(bad, "", 8443, False, 10001, 10001)
        with self.assertRaises(ValueError):
            render(IMAGE, "", 8443, True, 0, 0)
        for bot in (True, False):
            out = self.root / str(bot)
            setup(out, IMAGE, "media.example", 8443, bot, 10001, 10001)
            project = json.loads((out / "compose.yaml").read_bytes())
            self.assertEqual("bot" in project["services"], bot)
            for service in project["services"].values():
                self.assertNotIn("build", service)
                self.assertEqual(service["image"], IMAGE)
                self.assertTrue(service["read_only"])
            self.assertEqual((out / "config/bot.env").exists(), bot)
            with self.assertRaises(FileExistsError):
                setup(out, IMAGE, "", 8443, bot, 10001, 10001)

    def test_release_gate(self):
        doc = {"tag_name": TAG, "assets": [{"name": name, "size": 1} for name in cleanup.required_assets(TAG)]}
        self.assertEqual(cleanup._assets_complete(doc), [])
        doc["assets"].append({"name": build.SUMS, "size": 1})
        self.assertEqual(len(cleanup._assets_complete(doc)), 3)
        doc["assets"].extend({"name": name, "size": len(data)} for name, data in self.data.items() if name != build.SUMS)
        self.assertEqual(cleanup._assets_complete(doc), [])
        workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf8")
        self.assertIn("needs.media.result == 'success'", workflow)
        self.assertIn("media_release.py verify", workflow)
        self.assertIn("source_release.py verify", workflow)
        self.assertIn("media-assets/MEDIA-SHA256SUMS.txt", workflow)
