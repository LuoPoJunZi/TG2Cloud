"""Offline first-install advice and pre-write disk guard regressions."""
from __future__ import annotations

import unittest
from dataclasses import replace
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import tg2cloud.cli.terminal as tgdep_terminal
import tg2cloud.deployment.instances as tgdep_instances
import tg2cloud.deployment.preflight as tgdep_preflight
from tg2cloud.deployment import resources as disk
from tg2cloud.deployment.host import SafeLog
from tg2cloud.deployment.profiles import PRODUCTS
from tg2cloud.deployment.resources import GIB, VpsResources, recommend_storage


def resources(**changes):
    return replace(VpsResources(
        architecture="x86_64", cpu_cores=2,
        memory_total_bytes=4 * GIB, memory_available_bytes=3 * GIB,
        swap_total_bytes=GIB, filesystem_type="ext4",
        storage_total_bytes=39 * GIB, storage_available_bytes=36 * GIB,
        inodes_total=100000, inodes_available=90000,
        install_present=False, install_used_bytes=0, downloads_used_bytes=0,
        backups_used_bytes=0, docker_same_filesystem=True, docker_root_detected=True,
        docker_storage_total_bytes=39 * GIB, docker_storage_available_bytes=36 * GIB,
        docker_inodes_total=100000, docker_inodes_available=90000,
        fuse_available=True,
    ), **changes)


class StorageWizardTests(unittest.TestCase):
    def setUp(self):
        self.product = PRODUCTS["clouddrive2"]
        self.instance = tgdep_instances.Instance(self.product, Path(self.product.install_dir), False)
        self.messages = []
        self.log = SafeLog(self.messages.append)
        self.ui = Mock()
        self.ui.ask.side_effect = lambda prompt, **kwargs: kwargs["default"]

    def choose(self, sample, **options):
        with patch.object(tgdep_preflight, "probe_resources", return_value=sample):
            return tgdep_preflight.choose_storage(self.instance, Mock(), self.log, self.ui, **options)

    def test_small_disk_default_matches_existing_recommendation(self):
        sample = resources()
        for product in PRODUCTS.values():
            with self.subTest(edition=product.key):
                self.instance = tgdep_instances.Instance(product, Path(product.install_dir), False)
                expected = recommend_storage(sample, **tgdep_preflight.storage_options(product)).preferred
                self.assertEqual(self.choose(sample), (str(expected.budget_gb), str(expected.reserve_gb)))
                self.assertEqual(self.ui.ask.call_args.kwargs["default"], "1")
        self.assertIn("（推荐）", "\n".join(self.messages))

    def test_large_disk_prefers_balanced(self):
        self.assertEqual(self.choose(resources(storage_total_bytes=200 * GIB, storage_available_bytes=180 * GIB)), ("20", "20"))
        self.assertEqual(self.ui.ask.call_args.kwargs["default"], "2")

    def test_manual_valid_values_preserve_decimals(self):
        self.ui.ask.side_effect = ["3", "6.5", "8.5"]
        self.assertEqual(self.choose(resources()), ("6.5", "8.5"))

    def test_unsafe_manual_budget_or_reserve_can_cancel_without_config(self):
        for budget, reserve in (("100", "8"), ("8", "7")):
            with self.subTest(budget=budget, reserve=reserve):
                self.ui.ask.side_effect = ["3", budget, reserve]
                self.ui.confirm.return_value = False
                with patch.object(tgdep_terminal, "collect_config") as collect, self.assertRaisesRegex(ValueError, "未写入配置"):
                    self.choose(resources())
                collect.assert_not_called()

    def test_invalid_manual_values_can_be_reselected(self):
        self.ui.ask.side_effect = ["3", "100", "8", "1"]
        self.ui.confirm.return_value = True
        self.assertEqual(self.choose(resources()), ("8", "8"))

    def test_independent_docker_full_disk_blocks_otherwise_safe_choice(self):
        self.ui.ask.side_effect = ["1"]
        self.ui.confirm.return_value = False
        with self.assertRaisesRegex(ValueError, "未写入配置"):
            self.choose(resources(docker_same_filesystem=False, docker_storage_available_bytes=GIB))
        self.assertIn("分别校验", "\n".join(self.messages))

    def test_both_editions_accept_900_mib_and_reject_less(self):
        sample = resources(
            cpu_cores=1, memory_total_bytes=900 * 1024**2, memory_available_bytes=640 * 1024**2,
            storage_total_bytes=20 * GIB, storage_available_bytes=18 * GIB,
        )
        self.ui.confirm.return_value = False
        config = {"LOCAL_TEMP_BUDGET_GB": "2", "MIN_FREE_DISK_GB": "8"}
        for product in PRODUCTS.values():
            with self.subTest(edition=product.key):
                self.instance = tgdep_instances.Instance(product, Path(product.install_dir), False)
                self.assertEqual(self.choose(sample), ("2", "8"))
                with patch.object(tgdep_preflight, "probe_resources", return_value=sample):
                    tgdep_preflight.resource_check(self.instance, config, Mock(), self.log)
                low = replace(sample, memory_total_bytes=sample.memory_total_bytes - 1)
                with (
                    patch.object(tgdep_preflight, "probe_resources", return_value=low),
                    self.assertRaisesRegex(ValueError, "900 MiB"),
                ):
                    tgdep_preflight.resource_check(self.instance, config, Mock(), self.log)

    def test_openlist_does_not_require_clouddrive_fuse(self):
        sample = resources(fuse_available=False, memory_total_bytes=GIB)
        self.ui.ask.side_effect = ["1"]
        self.ui.confirm.return_value = False
        with self.assertRaises(ValueError):
            self.choose(sample)
        self.assertIn("/dev/fuse", "\n".join(self.messages))
        product = PRODUCTS["openlist"]
        self.instance = tgdep_instances.Instance(product, Path(product.install_dir), False)
        self.ui.ask.side_effect = ["1"]
        self.assertEqual(self.choose(sample), ("8", "8"))

    def test_compact_cold_install_uses_disk_derived_budgets_for_both_editions(self):
        sample = resources(
            cpu_cores=1, memory_total_bytes=round(0.94 * GIB), memory_available_bytes=round(0.4 * GIB),
            storage_total_bytes=round(18.1 * GIB), storage_available_bytes=round(13.5 * GIB),
        )
        for product in PRODUCTS.values():
            self.instance = tgdep_instances.Instance(product, Path(product.install_dir), False)
            for available, stream, balanced in ((13.5, "3", "4"), (15.5, "4", "5"), (18, "6", "7")):
                with self.subTest(edition=product.key, available=available):
                    host = replace(sample, storage_available_bytes=round(available * GIB))
                    self.assertEqual(self.choose(host, compact_nginx="a" * 64), (stream, "3"))
                    advice = recommend_storage(host, compact=True, **tgdep_preflight.storage_options(product))
                    self.assertEqual(str(advice.balanced.budget_gb), balanced)
                    self.assertEqual(self.ui.ask.call_args.kwargs["default"], "1")
                    with (patch.object(tgdep_preflight, "probe_resources", return_value=host),
                          patch.object(tgdep_preflight, "compact_disk_free", return_value=host.storage_available_bytes)):
                        tgdep_preflight.resource_check(
                            self.instance, {"LOCAL_TEMP_BUDGET_GB": stream, "MIN_FREE_DISK_GB": "3"},
                            Mock(), self.log, compact_nginx="a" * 64,
                        )

    def test_compact_budget_boundaries_and_default_use_same_formula(self):
        sample = resources(storage_total_bytes=round(18.1 * GIB), storage_available_bytes=8 * GIB)
        self.assertEqual(self.choose(sample, compact_nginx="a" * 64), ("2", "3"))
        self.assertNotIn("[2]", "\n".join(self.messages))
        self.messages.clear()
        self.ui.ask.reset_mock()
        with self.assertRaisesRegex(ValueError, "至少需要 8.0 GiB"):
            self.choose(replace(sample, storage_available_bytes=8 * GIB - 1), compact_nginx="a" * 64)
        self.ui.ask.assert_not_called()

    def test_compact_rechecks_same_filesystem_and_keeps_manual_reserve_floor(self):
        nginx = "a" * 64
        sample = resources(storage_available_bytes=round(13.5 * GIB))
        self.ui.ask.side_effect = ["3", "3", "2.9"]
        self.ui.confirm.return_value = False
        with self.assertRaisesRegex(ValueError, "未写入配置"):
            self.choose(sample, compact_nginx=nginx)
        self.assertTrue(any("最少保留空间不能低于 3 GiB" in message for message in self.messages))
        with (patch.object(tgdep_preflight, "probe_resources", return_value=replace(sample, docker_same_filesystem=False)),
              self.assertRaisesRegex(ValueError, "首次安装条件已变化")):
            tgdep_preflight.resource_check(self.instance, {}, Mock(), self.log, compact_nginx=nginx)

    def test_compact_requires_existing_proxy_cert_and_hook_support(self):
        nginx, domain = "a" * 64, "test.example.com"
        entry = {"mode": "external_docker", "identity": {"container_id": nginx},
                 "certificates": {domain: {"owner": "external"}}}
        with TemporaryDirectory() as temp, patch.object(tgdep_preflight, "compact_disk_free") as check:
            hook = Path(temp) / "remote_install.sh"
            target = Path(temp) / "new"
            hook.write_text("# old installer", encoding="utf-8")
            self.assertEqual(tgdep_preflight.compact_install_nginx(entry, domain, target, hook, self.log), "")
            check.assert_not_called()
            hook.write_text("# TG2CLOUD_COMPACT_NGINX", encoding="utf-8")
            self.assertEqual(tgdep_preflight.compact_install_nginx(entry, domain, target, hook, self.log), nginx)
            check.side_effect = ValueError("分区不相同")
            self.assertEqual(tgdep_preflight.compact_install_nginx(entry, domain, target, hook, self.log), "")
            entry["certificates"][domain]["owner"] = "tg2cloud"
            check.reset_mock()
            self.assertEqual(tgdep_preflight.compact_install_nginx(entry, domain, target, hook, self.log), "")
            check.assert_not_called()

    def test_compact_cold_checkpoints_hold_peak_and_runtime_budget(self):
        initial = int(13.5 * GIB)
        with TemporaryDirectory() as temp:
            config_file = Path(temp) / "candidate.env"
            config_file.write_text("LOCAL_TEMP_BUDGET_GB=3\nMIN_FREE_DISK_GB=3\n", encoding="utf-8")
            args = ("/opt/test-instance", "a" * 64, config_file)
            with patch.object(disk, "compact_disk_free", return_value=initial) as free:
                self.assertEqual(disk.compact_checkpoint(*args, ""), initial)
                for available in (13.5, 12.5, 11.25, 10.5):
                    free.return_value = int(available * GIB)
                    self.assertEqual(disk.compact_checkpoint(*args, str(initial)), free.return_value)
                free.return_value -= 1
                with self.assertRaisesRegex(ValueError, "小盘安装余量"):
                    disk.compact_checkpoint(*args, str(initial))
                free.return_value = 9 * GIB - 1
                with self.assertRaisesRegex(ValueError, "小盘安装余量"):
                    disk.compact_checkpoint(*args, "")
            config_file.write_text("LOCAL_TEMP_BUDGET_GB=nan\nMIN_FREE_DISK_GB=3\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "任务预算至少 2 GiB"):
                disk.compact_checkpoint(*args, "")

    def test_compact_uses_actual_containerd_and_overlay2_paths(self):
        root = PurePosixPath("/var/lib/docker")
        content = PurePosixPath("/images/engine/io.containerd.content.v1.content")
        mount = "70 60 0:90 / / rw - overlay overlay rw,upperdir={}/fs,workdir={}/work"
        directory = "/images/engine/io.containerd.snapshotter.v1.overlayfs/snapshots/24"
        self.assertIn(content, disk.compact_overlay_paths(root, mount.format(directory, directory)))
        classic = "70 60 0:90 / / rw - overlay overlay rw,upperdir={}/diff,workdir={}/work"
        directory = "/var/lib/docker/overlay2/layer"
        self.assertIn(root / "overlay2", disk.compact_overlay_paths(root, classic.format(directory, directory)))
        with self.assertRaisesRegex(ValueError, "无法确认镜像层位置"):
            disk.compact_overlay_paths(root, classic.format(directory, "/elsewhere"))
        with patch.object(disk.subprocess, "run") as run, self.assertRaisesRegex(ValueError, "容器标识无效"):
            disk.compact_disk_free("/opt/test", "invalid; command")
        run.assert_not_called()

    def test_existing_instance_cannot_be_reconfigured_by_recommendation(self):
        self.instance.present = True
        self.instance.config = {"LOCAL_TEMP_BUDGET_GB": "13", "MIN_FREE_DISK_GB": "9"}
        with patch.object(tgdep_preflight, "probe_resources") as probe, self.assertRaisesRegex(ValueError, "保留磁盘配置"):
            tgdep_preflight.choose_storage(self.instance, Mock(), self.log, self.ui)
        probe.assert_not_called()
        self.ui.ask.assert_not_called()
        self.assertEqual(self.instance.config, {"LOCAL_TEMP_BUDGET_GB": "13", "MIN_FREE_DISK_GB": "9"})

    def test_failed_or_incomplete_probe_does_not_guess(self):
        for result in ((1, ""), (0, "partial probe")):
            session = Mock()
            session.run.return_value = result
            with self.subTest(result=result), self.assertRaises(ValueError):
                tgdep_preflight.choose_storage(self.instance, session, self.log, self.ui)
        self.ui.ask.assert_not_called()


if __name__ == "__main__":
    unittest.main()
