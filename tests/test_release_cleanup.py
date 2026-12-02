"""Offline release-retention policy, readiness guards, API scope and trigger regression."""
from __future__ import annotations

import copy
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("cleanup_releases", ROOT / ".github/scripts/cleanup_releases.py")
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)

COMMIT = "a" * 40


def make_assets(tag, *, missing=None, bad_state=None, zero_size=None):
    items = []
    for name in cleanup.required_assets(tag):
        if name == missing:
            continue
        items.append({
            "name": name,
            "state": "starter" if name == bad_state else "uploaded",
            "size": 0 if name == zero_size else 1024,
        })
    return items


def release(number, tag, **changes):
    base = {
        "id": number,
        "tag_name": tag,
        "name": f"TG2Cloud {tag}",
        "draft": False,
        "prerelease": False,
        "published_at": f"2026-12-0{(number % 9) + 1}T00:00:00Z",
        "url": f"https://api.github.com/repos/{cleanup.REPOSITORY}/releases/{number}",
        "html_url": f"https://github.com/{cleanup.REPOSITORY}/releases/tag/{tag}",
        "assets": make_assets(tag),
    }
    return base | changes


def pub_run(number, path=".github/workflows/compose-images.yml", **changes):
    base = {
        "id": number,
        "path": path,
        "name": "Compose images and bundles",
        "status": "completed",
        "conclusion": "success",
        "event": "workflow_dispatch",
        "head_branch": "main",
        "head_sha": COMMIT,
        "display_title": "Compose images and bundles (v1.6.3)",
        "repository": {"full_name": cleanup.REPOSITORY},
        "head_repository": {"full_name": cleanup.REPOSITORY},
    }
    return base | changes


class FakeGitHub:
    def __init__(self, releases, *, latest_tag="v1.6.3", runs=None, tag_commits=None):
        self.releases = {item["id"]: copy.deepcopy(item) for item in releases}
        self.latest_tag = latest_tag
        self.runs = list(runs if runs is not None else [pub_run(900)])
        self.tag_commits = dict(tag_commits if tag_commits is not None else {
            item["tag_name"]: COMMIT for item in releases if cleanup.parse_stable_tag(item["tag_name"])
        })
        self.deleted = []
        self.reject = set()
        self.fail = set()
        self.before_list = lambda _calls: None
        self.before_get = lambda _release_id: None
        self._list_calls = 0

    def list_releases(self):
        self._list_calls += 1
        self.before_list(self._list_calls)
        return copy.deepcopy(list(self.releases.values()))

    def get_latest_release(self):
        if self.latest_tag is None:
            return None
        for item in self.releases.values():
            if item["tag_name"] == self.latest_tag and not item["draft"] and not item["prerelease"]:
                return copy.deepcopy(item)
        return None

    def get_release(self, release_id):
        self.before_get(release_id)
        item = self.releases.get(release_id)
        return copy.deepcopy(item) if item is not None else None

    def delete_release(self, release_id):
        if release_id in self.fail:
            raise cleanup.CleanupError("Synthetic failure")
        if release_id in self.reject:
            return "preserved_server_state"
        self.deleted.append(release_id)
        self.releases.pop(release_id)
        return "deleted"

    def list_recent_runs(self):
        return copy.deepcopy(self.runs)

    def get_run(self, run_id):
        for item in self.runs:
            if item["id"] == run_id:
                return copy.deepcopy(item)
        return None

    def resolve_tag_commit(self, tag_name):
        return self.tag_commits.get(tag_name)


def make_repo_root(root: Path, version: str = "1.6.3", lan_commit: str = COMMIT) -> None:
    (root / "build").mkdir(exist_ok=True)
    (root / "install.sh").write_text(
        f'installer_commit = "{COMMIT}"\ninstaller_version = "{version}"\n',
        encoding="utf-8",
    )
    (root / "install-lan.sh").write_text(
        f'installer_commit="{lan_commit}"\n',
        encoding="utf-8",
    )


class RetentionPolicyTests(unittest.TestCase):
    def test_numeric_semver_ordering_keeps_latest_three_and_ignores_drafts_or_prereleases(self):
        items = [
            release(1, "v1.6.1"),
            release(2, "v1.6.3"),
            release(3, "v1.9.9"),
            release(4, "v1.10.0"),
            release(5, "v1.10.1-rc1", prerelease=True),
            release(6, "v1.11.0", draft=True),
            release(7, "v1.6.2"),
            release(8, "custom-snapshot"),
        ]
        ordered, keep, excluded, candidates = cleanup.make_plan(items)
        self.assertEqual([item["tag_name"] for item in ordered], ["v1.10.0", "v1.9.9", "v1.6.3", "v1.6.2", "v1.6.1"])
        self.assertEqual({item["tag_name"] for item in ordered if item["id"] in keep}, {"v1.10.0", "v1.9.9", "v1.6.3"})
        self.assertEqual(excluded[5], ["draft_or_prerelease"])
        self.assertEqual(excluded[6], ["draft_or_prerelease"])
        self.assertEqual(excluded[8], ["non_stable_tag"])
        self.assertEqual([item["tag_name"] for item in candidates], ["v1.6.1", "v1.6.2"])

    def test_fewer_or_exactly_three_stable_releases_yield_zero_candidates(self):
        for tags in ([], ["v1.6.1"], ["v1.6.1", "v1.6.2"], ["v1.6.1", "v1.6.2", "v1.6.3"]):
            items = [release(idx, tag) for idx, tag in enumerate(tags, 1)]
            items.append(release(99, "v1.7.0-beta.1", prerelease=True))
            _, keep, excluded, candidates = cleanup.make_plan(items)
            self.assertEqual(len(keep), len(tags))
            self.assertIn(99, excluded)
            self.assertEqual(candidates, [])

    def test_rejects_foreign_duplicate_or_malformed_releases(self):
        for bad in (
            [release(0, "v1.6.3")],
            [release(True, "v1.6.3")],
            [release(1, "v1.6.3", draft="false")],
            [release(1, "v1.6.3", url="https://api.github.com/repos/other/repo/releases/1")],
            [release(1, "v1.6.3"), release(1, "v1.6.2")],
            [release(1, "v1.6.3"), release(2, "v1.6.3")],
            [release(1, "v1.6.3", assets=[{"name": "", "size": 1}])],
        ):
            with self.subTest(bad=bad), self.assertRaises(cleanup.CleanupError):
                cleanup.make_plan(bad)


class ExecutionAndSafetyTests(unittest.TestCase):
    def _sample_releases(self):
        return [
            release(101, "v1.5.9"),
            release(102, "v1.6.0"),
            release(103, "v1.6.1"),
            release(104, "v1.6.2"),
            release(105, "v1.6.3"),
            release(106, "v1.6.4-rc1", prerelease=True),
            release(107, "v1.6.4", draft=True),
        ]

    def test_preview_and_verified_serial_apply_and_idempotent_rerun(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            make_repo_root(root)
            client = FakeGitHub(self._sample_releases())

            preview = cleanup.cleanup(
                client, root, root / "build/preview",
                apply=False, trigger_tag="v1.6.3", verify_image=lambda _v, _c: (True, "ok"),
            )
            self.assertEqual(preview["state"], "preview")
            self.assertEqual(preview["candidates"], 2)
            self.assertEqual(client.deleted, [])
            plan = json.loads((root / "build/preview/plan.json").read_text(encoding="utf-8"))
            self.assertEqual([row["tag_name"] for row in plan["delete_candidates"]], ["v1.5.9", "v1.6.0"])
            self.assertEqual(len(plan["delete_candidates"][0]["assets"]), 5)

            applied = cleanup.cleanup(
                client, root, root / "build/apply-1",
                apply=True, trigger_tag="v1.6.3", verify_image=lambda _v, _c: (True, "ok"),
                sleep=lambda _s: None,
            )
            self.assertEqual(applied["state"], "verified")
            self.assertEqual(applied["deleted"], 2)
            self.assertEqual(applied["remaining_candidate_tags"], [])
            self.assertEqual(client.deleted, [101, 102])
            self.assertEqual(set(client.releases), {103, 104, 105, 106, 107})

            rerun = cleanup.cleanup(
                client, root, root / "build/apply-2",
                apply=True, trigger_tag="v1.6.3", verify_image=lambda _v, _c: (True, "ok"),
                sleep=lambda _s: None,
            )
            self.assertEqual(rerun["state"], "no_candidates")
            self.assertEqual(rerun["deleted"], 0)

    def test_skips_when_incomplete_concurrent_or_old_tag_triggered(self):
        scenarios = (
            ("missing_compose_checksum", lambda c: c.releases[105].update(assets=make_assets("v1.6.3", missing="COMPOSE-SHA256SUMS.txt")), None, None, "skipped_incomplete_release"),
            ("zero_size_asset", lambda c: c.releases[105].update(assets=make_assets("v1.6.3", zero_size="SHA256SUMS.txt")), None, None, "skipped_incomplete_release"),
            ("latest_mismatch", lambda c: setattr(c, "latest_tag", "v1.6.2"), None, None, "skipped_incomplete_release"),
            ("missing_tag", lambda c: c.tag_commits.pop("v1.6.3"), None, None, "skipped_incomplete_release"),
            ("missing_ghcr", lambda _c: None, lambda _v, _c: (False, "ghcr_image_missing_or_unverified"), None, "skipped_incomplete_release"),
            ("concurrent_release_run", lambda c: c.runs.append(pub_run(999, path=".github/workflows/release.yml", status="in_progress", conclusion=None)), None, None, "skipped_concurrent_release"),
            ("old_tag_background_rerun", lambda _c: None, None, "v1.6.0", "skipped_old_release"),
        )
        for name, mutate, img_check, trig, expected_state in scenarios:
            with self.subTest(scenario=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                make_repo_root(root)
                client = FakeGitHub(self._sample_releases())
                mutate(client)
                report = cleanup.cleanup(
                    client, root, root / "build/run",
                    apply=True, trigger_tag=trig, verify_image=img_check or (lambda _v, _c: (True, "ok")),
                    sleep=lambda _s: None,
                )
                self.assertEqual(report["state"], expected_state)
                self.assertEqual(report["deleted"], 0)
                self.assertEqual(client.deleted, [])
                self.assertEqual(len(client.releases), 7)

    def test_live_recheck_before_delete_aborts_if_retention_set_shifts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            make_repo_root(root)
            client = FakeGitHub(self._sample_releases())

            def inject_new_release(call_number):
                # Call 1: initial list, Call 2: before 101 delete, Call 3: before 102 delete
                if call_number == 3:
                    client.releases[108] = release(108, "v1.6.4")
                    client.latest_tag = "v1.6.4"

            client.before_list = inject_new_release
            report = cleanup.cleanup(
                client, root, root / "build/race",
                apply=True, trigger_tag="v1.6.3", verify_image=lambda _v, _c: (True, "ok"),
                sleep=lambda _s: None,
            )
            self.assertEqual(report["state"], "partial")
            self.assertEqual(report["readiness"], "skipped_concurrent_or_shifted_release")
            self.assertEqual(report["deleted"], 1)
            self.assertEqual(report["preserved_changed"], 1)
            self.assertEqual(report["preserved_server_state"], 0)
            self.assertEqual(report["remaining_candidate_tags"], ["v1.6.0", "v1.6.1"])
            self.assertIn(102, client.releases)
            self.assertIn(108, client.releases)

    def test_server_rejection_leaves_candidate_and_reports_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            make_repo_root(root)
            client = FakeGitHub(self._sample_releases())
            client.reject.add(101)
            directory = root / "build/reject"

            report = cleanup.cleanup(
                client, root, directory, apply=True, trigger_tag="v1.6.3",
                verify_image=lambda _v, _c: (True, "ok"), sleep=lambda _s: None,
            )

            self.assertEqual(report["state"], "partial")
            self.assertEqual(report["readiness"], "ready")
            self.assertEqual(report["remaining_candidate_tags"], ["v1.5.9"])
            self.assertEqual(report["preserved_server_state"], 1)
            self.assertEqual(report["preserved_changed"], 0)
            self.assertEqual(report["deleted"], 1)
            self.assertEqual(client.deleted, [102])
            self.assertIn(101, client.releases)
            journal = (directory / "journal.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(json.loads(journal[0])["outcome"], "preserved_server_state")

    def test_preview_audit_excludes_draft_metadata_but_preserves_public_prerelease_details(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            make_repo_root(root)
            items = self._sample_releases()
            items[-1].update(tag_name="draft-synthetic-tag", name="unpublished title",
                             assets=[{"name": "unpublished asset", "size": 12}])
            client = FakeGitHub(items)
            directory = root / "build/drafts"

            report = cleanup.cleanup(
                client, root, directory, verify_image=lambda _v, _c: (True, "ok"),
            )

            plan_text = (directory / "plan.json").read_text(encoding="utf-8")
            plan = json.loads(plan_text)
            self.assertEqual(report["excluded_count"], 2)
            self.assertEqual(plan["excluded_draft_count"], 1)
            self.assertEqual([item["tag_name"] for item in plan["excluded"]], ["v1.6.4-rc1"])
            for draft_value in ("draft-synthetic-tag", "unpublished title", "unpublished asset"):
                self.assertNotIn(draft_value, plan_text)
            self.assertEqual(client.deleted, [])
            self.assertIn(107, client.releases)

    def test_refuses_audit_directory_outside_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            make_repo_root(root)
            client = FakeGitHub([])
            with self.assertRaises(cleanup.CleanupError):
                cleanup.cleanup(client, root, root / "outside", apply=False)


class APIBoundaryAndTriggerTests(unittest.TestCase):
    @staticmethod
    def _http(status, payload=b"", headers=()):
        head = [f"HTTP/2 {status}"] + [f"{k}: {v}" for k, v in headers]
        raw_body = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        return SimpleNamespace(returncode=0, stdout="\r\n".join(head).encode() + b"\r\n\r\n" + raw_body, stderr=b"")

    def test_api_scope_allows_only_release_deletes_and_handles_pagination_and_ratelimit(self):
        # Strictly forbid tag deletion or package deletion.
        client = cleanup.GitHub("gh", run=lambda *_a, **_k: self._http(200, []))
        for method, resource in (
            ("DELETE", "/git/refs/tags/v1.5.9"),
            ("DELETE", "/packages/container/tg2cloud"),
            ("DELETE", "/releases"),
            ("DELETE", "/releases/latest"),
            ("POST", "/releases/1"),
        ):
            with self.subTest(method=method, resource=resource), self.assertRaises(cleanup.CleanupError):
                client.request(method, resource)

        # Multi-page listing across >100 items.
        page1 = [release(i, f"v1.0.{i}") for i in range(1, 101)]
        page2 = [release(i, f"v1.0.{i}") for i in range(101, 121)]
        def paged_run(cmd, **_kwargs):
            res = cmd[-1]
            if res.endswith("page=1"):
                return self._http(200, page1)
            if res.endswith("page=2"):
                return self._http(200, page2)
            raise AssertionError(cmd)
        paged = cleanup.GitHub("gh", run=paged_run)
        self.assertEqual(len(paged.list_releases()), 120)

        # DELETE rate limit never retries.
        calls = 0
        def limited_del(_cmd, **_kwargs):
            nonlocal calls
            calls += 1
            return self._http(429, b"API rate limit exceeded with secret_token", [("Retry-After", "1")])
        del_client = cleanup.GitHub("gh", run=limited_del, sleep=lambda _s: (_ for _ in ()).throw(AssertionError("no sleep")))
        with self.assertRaises(cleanup.CleanupError) as ctx:
            del_client.delete_release(101)
        self.assertEqual(calls, 1)
        self.assertNotIn("secret_token", str(ctx.exception))

    def test_authorize_event_and_workflow_contract(self):
        env = {
            "GITHUB_REPOSITORY": cleanup.REPOSITORY,
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_RUN_ID": "901",
            "GITHUB_EVENT_NAME": "workflow_run",
        }
        client = FakeGitHub([release(105, "v1.6.3")], runs=[pub_run(900)])
        event = {
            "action": "completed",
            "repository": {"full_name": cleanup.REPOSITORY},
            "workflow_run": {"id": 900, "head_sha": COMMIT, "conclusion": "success"},
        }
        # An automatic event is read-only until the repository opts in.
        for flag in ({}, {"TG2CLOUD_RELEASE_AUTO_DELETE": "false"}, {"TG2CLOUD_RELEASE_AUTO_DELETE": "TRUE"}):
            with self.subTest(flag=flag):
                self.assertEqual(cleanup.authorize_event(env | flag, event, client, False), (901, 900, "v1.6.3"))
                with self.assertRaisesRegex(cleanup.CleanupError, "Automatic deletion is disabled"):
                    cleanup.authorize_event(env | flag, event, client, True)
        self.assertEqual(client.deleted, [])
        auto_env = env | {"TG2CLOUD_RELEASE_AUTO_DELETE": "true"}
        current, parent, trig = cleanup.authorize_event(auto_env, event, client, True)
        self.assertEqual((current, parent, trig), (901, 900, "v1.6.3"))

        # Unparsed title forces safe skip instead of deleting without tag identity.
        client.runs[0]["display_title"] = "Compose images and bundles"
        _, _, bad_trig = cleanup.authorize_event(auto_env, event, client, True)
        self.assertEqual(bad_trig, "__UNPARSED_TRIGGER_TAG__")

        # Foreign branch / manual default preview rejected for apply.
        with self.assertRaises(cleanup.CleanupError):
            cleanup.authorize_event(env | {"GITHUB_REF": "refs/heads/other"}, event, client, True)
        with self.assertRaises(cleanup.CleanupError):
            cleanup.authorize_event(
                env | {"GITHUB_EVENT_NAME": "workflow_dispatch"},
                {"repository": {"full_name": cleanup.REPOSITORY}, "inputs": {"dry_run": "true"}},
                client, True,
            )

        self.assertEqual(
            cleanup.authorize_event(
                env | {"GITHUB_EVENT_NAME": "workflow_dispatch"},
                {"repository": {"full_name": cleanup.REPOSITORY}, "inputs": {"dry_run": "false"}},
                client, True,
            ),
            (901, 0, None),
        )
        wf = (ROOT / ".github/workflows/release-cleanup.yml").read_text(encoding="utf-8")
        for expected in (
            'workflows: ["Compose images and bundles"]',
            "branches: [main]",
            "default: true",
            "group: release-retention-cleanup",
            "contents: write",
            "actions: read",
            "ref: ${{ github.workflow_sha }}",
            "persist-credentials: false",
            "python3 -B .github/scripts/cleanup_releases.py",
            "release-cleanup-audit-",
            'TG2CLOUD_RELEASE_AUTO_DELETE: $' + '{{ vars.TG2CLOUD_RELEASE_AUTO_DELETE }}',
            '[[ "$GITHUB_EVENT_NAME" == workflow_run && "$TG2CLOUD_RELEASE_AUTO_DELETE" == true ]]',
            '[[ "$GITHUB_EVENT_NAME" == workflow_dispatch && "$DRY_RUN" == false ]]',
        ):
            self.assertIn(expected, wf)
        for forbidden in ("packages: write", "actions: write", "git push", "gh release create"):
            self.assertNotIn(forbidden, wf)

        compose_wf = (ROOT / ".github/workflows/compose-images.yml").read_text(encoding="utf-8")
        self.assertIn("run-name: Compose images and bundles (${{ inputs.release_tag }})", compose_wf)


if __name__ == "__main__":
    unittest.main()
