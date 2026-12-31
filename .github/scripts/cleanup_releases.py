"""Maintain published GitHub Releases after verified stable publication; never delete tags or GHCR images."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess  # nosec B404
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPOSITORY = "LuoPoJunZi/TG2Cloud"
KEEP_STABLE = 3
COMPOSE_WORKFLOW_PATH = ".github/workflows/compose-images.yml"
RELEASE_WORKFLOW_PATH = ".github/workflows/release.yml"
PUBLICATION_WORKFLOWS = {RELEASE_WORKFLOW_PATH, COMPOSE_WORKFLOW_PATH}
STABLE_TAG_RE = re.compile(r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
TRIGGER_TITLE_RE = re.compile(
    r"^Compose images and bundles \((v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*))\)$"
)
REPO_URL_PREFIXES = (
    f"https://api.github.com/repos/{REPOSITORY.lower()}/",
    f"https://github.com/{REPOSITORY.lower()}/",
)
ALLOWED_GET_RE = re.compile(
    r"^/releases(?:\?per_page=100(?:&page=\d+)?|/latest|/[1-9]\d*)?$|"
    r"^/git/ref/tags/v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)$|"
    r"^/git/tags/[0-9a-f]{40}$|"
    r"^/actions/runs(?:/[1-9]\d*|\?per_page=100(?:&page=\d+)?)?$"
)
ALLOWED_DELETE_RE = re.compile(r"^/releases/[1-9]\d*$")


class CleanupError(ValueError):
    """Safe error text only; API responses and credentials are never echoed."""


def valid_id(value):
    if type(value) is not int or value <= 0:
        raise CleanupError("Invalid GitHub object identity")
    return value


def parse_stable_tag(tag_name):
    if not isinstance(tag_name, str):
        return None
    match = STABLE_TAG_RE.fullmatch(tag_name)
    if not match:
        return None
    return (int(match[1]), int(match[2]), int(match[3]))


def required_assets(tag_name):
    return (
        f"TG2Cloud-{tag_name}-source.tar.gz",
        "SHA256SUMS.txt",
        f"TG2Cloud-{tag_name}-compose-clouddrive2.tar.gz",
        f"TG2Cloud-{tag_name}-compose-openlist.tar.gz",
        "COMPOSE-SHA256SUMS.txt",
    )


def validate_release(release):
    try:
        valid_id(release["id"])
        tag_name = release["tag_name"]
        if not isinstance(tag_name, str) or not tag_name:
            raise CleanupError("Invalid release tag")
        if type(release["draft"]) is not bool or type(release["prerelease"]) is not bool:
            raise CleanupError("Invalid release status flags")
        for url_key in ("url", "html_url"):
            url_value = release.get(url_key)
            if (url_value is not None
                    and (not isinstance(url_value, str) or not url_value.lower().startswith(REPO_URL_PREFIXES))):
                raise CleanupError("Foreign repository release response")
        assets = release.get("assets", [])
        if not isinstance(assets, list):
            raise CleanupError("Invalid release asset list")
        for asset in assets:
            if (not isinstance(asset, dict) or not isinstance(asset.get("name"), str)
                    or not asset["name"] or type(asset.get("size", 0)) is not int or asset.get("size", 0) < 0):
                raise CleanupError("Invalid release asset metadata")
            if asset.get("state") is not None and not isinstance(asset["state"], str):
                raise CleanupError("Invalid release asset state")
    except (AttributeError, KeyError, TypeError):
        raise CleanupError("Incomplete release response") from None
    return release


def validate_run(run):
    try:
        valid_id(run["id"])
        if run["repository"]["full_name"].lower() != REPOSITORY.lower():
            raise CleanupError("Foreign repository run response")
        if not isinstance(run["status"], str) or not isinstance(run["path"], str):
            raise CleanupError("Invalid workflow run state")
        if run.get("conclusion") is not None and not isinstance(run["conclusion"], str):
            raise CleanupError("Invalid workflow run conclusion")
        if not isinstance(run["name"], str) or not COMMIT_RE.fullmatch(run["head_sha"]):
            raise CleanupError("Invalid workflow run identity")
    except (AttributeError, KeyError, TypeError):
        raise CleanupError("Incomplete workflow run response") from None
    return run


def make_plan(releases):
    validated = [validate_release(item) for item in releases]
    if len({item["id"] for item in validated}) != len(validated):
        raise CleanupError("Duplicate release identities")
    stable, excluded = [], {}
    seen_stable_tags = set()
    for item in validated:
        if item["draft"] or item["prerelease"]:
            excluded[item["id"]] = ["draft_or_prerelease"]
            continue
        parsed = parse_stable_tag(item["tag_name"])
        if parsed is None:
            excluded[item["id"]] = ["non_stable_tag"]
            continue
        if item["tag_name"] in seen_stable_tags:
            raise CleanupError("Duplicate stable release tag")
        seen_stable_tags.add(item["tag_name"])
        stable.append((parsed, item))
    stable.sort(key=lambda pair: (pair[0], pair[1]["id"]), reverse=True)
    ordered_stable = [item for _, item in stable]
    keep = {item["id"]: ["latest_3_stable"] for item in ordered_stable[:KEEP_STABLE]}
    candidates = list(reversed(ordered_stable[KEEP_STABLE:]))
    return ordered_stable, keep, excluded, candidates


class GitHub:
    def __init__(self, executable, *, run=subprocess.run, sleep=time.sleep, clock=time.time):
        self.executable, self.run, self.sleep, self.clock = executable, run, sleep, clock

    def request(self, method, resource):
        if method == "GET":
            if not ALLOWED_GET_RE.fullmatch(resource):
                raise CleanupError("API GET operation outside release maintenance scope")
        elif method == "DELETE":
            if not ALLOWED_DELETE_RE.fullmatch(resource):
                raise CleanupError("Only an explicit GitHub Release can be deleted")
        else:
            raise CleanupError("Unsupported API method")
        command = [self.executable, "api", "--hostname", "github.com", "--method", method, "--include",
                   "repos/" + REPOSITORY + resource]
        for attempt in range(4):
            result = self.run(command, capture_output=True, check=False, timeout=65)  # nosec B603
            parts = re.split(rb"\r?\n\r?\n", result.stdout, maxsplit=1)
            match = re.search(rb"^HTTP/\S+\s+(\d+)", parts[0])
            if not match:
                raise CleanupError("GitHub returned no verifiable HTTP result")
            status = int(match[1])
            headers = {key.decode().lower(): value.decode().strip() for key, value in
                       re.findall(rb"(?m)^([^:\r\n]+):\s*([^\r\n]*)", parts[0])}
            body = parts[1] if len(parts) > 1 else b""
            limited = status in {403, 429} and ("retry-after" in headers
                        or headers.get("x-ratelimit-remaining") == "0" or b"rate limit" in body.lower())
            if limited:
                if method == "DELETE":
                    # Never retry stale deletions after rate limiting; require a fresh inventory.
                    raise CleanupError("Deletion rate limited; retry later with a fresh inventory")
                if attempt == 3:
                    raise CleanupError("GitHub rate limit persists; inspect audit and retry later")
                delay = max(60 * 2**attempt, int(headers.get("retry-after", "0")))
                if headers.get("x-ratelimit-remaining") == "0":
                    delay = max(delay, int(headers.get("x-ratelimit-reset", "0")) - self.clock() + 1)
                if delay > 300:
                    raise CleanupError("GitHub rate limit reset is too far away; retry after reset")
                self.sleep(delay)
                continue
            allowed = {200, 404} if method == "GET" else {204, 404, 409, 422}
            if status in allowed:
                return status, json.loads(body) if status == 200 else None
            raise CleanupError(f"GitHub Release API request failed (HTTP {status})")
        raise CleanupError("GitHub request did not complete")

    def list_releases(self):
        identities = {}
        for page in range(1, 101):
            status, value = self.request("GET", f"/releases?per_page=100&page={page}")
            if status != 200 or not isinstance(value, list):
                raise CleanupError("Cannot enumerate repository releases")
            for item in value:
                validated = validate_release(item)
                if validated["id"] in identities:
                    raise CleanupError("Release inventory shifted during pagination; retry")
                identities[validated["id"]] = validated
            if len(value) < 100:
                return list(identities.values())
        raise CleanupError("Release inventory exceeds this maintenance window; no deletion started")

    def get_latest_release(self):
        status, value = self.request("GET", "/releases/latest")
        if status == 404:
            return None
        if status != 200:
            raise CleanupError("Cannot inspect latest stable release")
        return validate_release(value)

    def get_release(self, release_id):
        status, value = self.request("GET", "/releases/" + str(valid_id(release_id)))
        return validate_release(value) if status == 200 else None

    def delete_release(self, release_id):
        status, _ = self.request("DELETE", "/releases/" + str(valid_id(release_id)))
        return {204: "deleted", 404: "already_absent", 409: "preserved_server_state", 422: "preserved_server_state"}[status]

    def get_run(self, run_id):
        status, value = self.request("GET", "/actions/runs/" + str(valid_id(run_id)))
        return validate_run(value) if status == 200 else None

    def list_recent_runs(self):
        status, value = self.request("GET", "/actions/runs?per_page=100")
        if status != 200 or not isinstance(value, dict) or not isinstance(value.get("workflow_runs"), list):
            raise CleanupError("Cannot inspect active publication workflow runs")
        return [validate_run(run) for run in value["workflow_runs"]]

    def resolve_tag_commit(self, tag_name):
        if parse_stable_tag(tag_name) is None:
            return None
        status, ref_data = self.request("GET", "/git/ref/tags/" + tag_name)
        if status != 200 or not isinstance(ref_data, dict):
            return None
        obj = ref_data.get("object", {})
        if not isinstance(obj, dict):
            return None
        sha = obj.get("sha")
        if not isinstance(sha, str) or not COMMIT_RE.fullmatch(sha):
            return None
        if obj.get("type") == "commit":
            return sha
        if obj.get("type") == "tag":
            tag_status, tag_obj = self.request("GET", "/git/tags/" + sha)
            if tag_status != 200 or not isinstance(tag_obj, dict):
                return None
            inner = tag_obj.get("object", {})
            if isinstance(inner, dict) and inner.get("type") == "commit":
                target_sha = inner.get("sha")
                if isinstance(target_sha, str) and COMMIT_RE.fullmatch(target_sha):
                    return target_sha
        return None


@contextmanager
def _anonymous_docker_env():
    saved = {name: os.environ.pop(name) for name in ("GH_TOKEN", "GITHUB_ACTOR") if name in os.environ}
    try:
        yield
    finally:
        os.environ.update(saved)


def verify_ghcr_image(version, commit):
    module_path = Path(__file__).with_name("compose_release.py")
    spec = importlib.util.spec_from_file_location("tg2cloud_compose_release", module_path)
    if spec is None or spec.loader is None:
        return False, "compose_release_helper_missing"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    image = f"ghcr.io/{REPOSITORY.lower()}:{version}"
    try:
        with _anonymous_docker_env():
            info = module.inspect_index(image, commit)
        if isinstance(info, dict) and info.get("reuse") == "true":
            return True, "ok"
        return False, "ghcr_image_missing_or_unverified"
    except (OSError, ValueError, subprocess.SubprocessError):
        return False, "ghcr_image_verification_failed"


def verify_installer_entries(root, expected_version):
    install_sh = root / "install.sh"
    install_lan = root / "install-lan.sh"
    if not install_sh.is_file() or not install_lan.is_file():
        return False, "installer_entrypoint_missing"
    sh_text = install_sh.read_text(encoding="utf-8")
    lan_text = install_lan.read_text(encoding="utf-8")
    sh_ver = re.search(r'(?m)^installer_version\s*=\s*"([^"]+)"\s*$', sh_text)
    sh_commit = re.search(r'(?m)^installer_commit\s*=\s*"([0-9a-f]{40})"\s*$', sh_text)
    lan_commit = re.search(r'(?m)^installer_commit="([0-9a-f]{40})"\s*$', lan_text)
    if not sh_ver or not sh_commit or not lan_commit:
        return False, "installer_entrypoint_pin_invalid"
    if sh_ver[1] != expected_version:
        return False, "installer_entrypoint_version_mismatch"
    if sh_commit[1] != lan_commit[1]:
        return False, "installer_entrypoint_commit_mismatch"
    return True, "ok"


def _has_active_publication(runs, *, current_id=0, parent_id=0):
    ignore = {current_id, parent_id} - {0}
    for run in runs:
        if run["id"] in ignore:
            continue
        path = run["path"].split("@", 1)[0]
        if path in PUBLICATION_WORKFLOWS and run["status"] != "completed":
            return True
    return False


def _assets_complete(release):
    tag = release["tag_name"]
    by_name = {}
    for asset in release.get("assets", []):
        by_name.setdefault(asset["name"], []).append(asset)
    missing = []
    expected = list(required_assets(tag))
    media_names = [f"TG2Cloud-{tag}-media-{kind}.tar.gz" for kind in ("linux-amd64", "linux-arm64", "compose")]
    if any(name in by_name for name in media_names + ["MEDIA-SHA256SUMS.txt"]):
        expected.extend(media_names + ["MEDIA-SHA256SUMS.txt"])
    for name in expected:
        matches = by_name.get(name, [])
        if not any(item.get("state", "uploaded") == "uploaded" and item.get("size", 0) > 0 for item in matches):
            missing.append(name)
    return missing


def assess_readiness(client, root, ordered_stable, *, trigger_tag=None, current_id=0, parent_id=0, verify_image=None):
    checks = {}
    recent_runs = client.list_recent_runs()
    active_pub = _has_active_publication(recent_runs, current_id=current_id, parent_id=parent_id)
    checks["no_concurrent_publication"] = not active_pub
    if active_pub:
        return False, "skipped_concurrent_release", checks

    if not ordered_stable:
        return False, "no_stable_releases", checks
    newest = ordered_stable[0]
    checks["newest_stable_tag"] = newest["tag_name"]

    if trigger_tag is not None:
        is_latest_trigger = trigger_tag == newest["tag_name"]
        checks["triggered_for_newest_stable"] = is_latest_trigger
        if not is_latest_trigger:
            return False, "skipped_old_release", checks

    latest = client.get_latest_release()
    latest_ok = (
        latest is not None and not latest["draft"] and not latest["prerelease"]
        and latest["id"] == newest["id"] and latest["tag_name"] == newest["tag_name"]
    )
    checks["github_latest_matches"] = latest_ok
    if not latest_ok:
        return False, "skipped_incomplete_release", checks

    missing_assets = _assets_complete(newest)
    checks["missing_assets"] = missing_assets
    if missing_assets:
        return False, "skipped_incomplete_release", checks

    tag_commit = client.resolve_tag_commit(newest["tag_name"])
    checks["tag_commit_resolved"] = bool(tag_commit)
    if not tag_commit:
        return False, "skipped_incomplete_release", checks

    image_checker = verify_ghcr_image if verify_image is None else verify_image
    image_ok, image_reason = image_checker(newest["tag_name"].removeprefix("v"), tag_commit)
    checks["ghcr_image"] = image_reason
    if not image_ok:
        return False, "skipped_incomplete_release", checks

    entry_ok, entry_reason = verify_installer_entries(root, newest["tag_name"].removeprefix("v"))
    checks["installer_entrypoints"] = entry_reason
    if not entry_ok:
        return False, "skipped_incomplete_release", checks

    return True, "ready", checks


def authorize_event(environment, event, client, apply):
    if not environment.get("GITHUB_EVENT_NAME") and not apply:
        return 0, 0, None
    if not isinstance(event, dict) or not isinstance(event.get("repository"), dict):
        raise CleanupError("Invalid workflow event")
    if (environment.get("GITHUB_REPOSITORY") != REPOSITORY
            or event.get("repository", {}).get("full_name") != REPOSITORY
            or environment.get("GITHUB_REF") != "refs/heads/main"):
        raise CleanupError("Cleanup requires the trusted repository default branch")
    try:
        current_id = valid_id(int(environment["GITHUB_RUN_ID"]))
    except (KeyError, ValueError):
        raise CleanupError("Invalid current workflow identity") from None
    name = environment["GITHUB_EVENT_NAME"]
    if name == "workflow_dispatch":
        inputs = event.get("inputs", {})
        if not isinstance(inputs, dict):
            raise CleanupError("Invalid manual workflow inputs")
        dry_run = inputs.get("dry_run", "true")
        if apply and dry_run is not False and dry_run != "false":
            raise CleanupError("Manual execution defaults to preview; deletion was not selected")
        return current_id, 0, None
    if name != "workflow_run" or event.get("action") != "completed":
        raise CleanupError("Unsupported cleanup event")
    if apply and environment.get("TG2CLOUD_RELEASE_AUTO_DELETE") != "true":
        raise CleanupError("Automatic deletion is disabled; review the preview before opting in")
    supplied = event.get("workflow_run", {})
    if not isinstance(supplied, dict):
        raise CleanupError("Invalid triggering workflow")
    parent = client.get_run(valid_id(supplied.get("id")))
    if (not parent or parent["path"].split("@", 1)[0] != COMPOSE_WORKFLOW_PATH
            or parent.get("event") != "workflow_dispatch" or parent.get("head_branch") != "main"
            or (parent.get("head_repository") or {}).get("full_name") != REPOSITORY
            or parent.get("status") != "completed" or parent.get("conclusion") != "success"
            or supplied.get("head_sha") != parent["head_sha"]
            or supplied.get("conclusion") != "success"):
        raise CleanupError("Trigger was not a successful trusted Compose publication")
    title = parent.get("display_title") or ""
    title_match = TRIGGER_TITLE_RE.fullmatch(title)
    if not title_match:
        return current_id, parent["id"], "__UNPARSED_TRIGGER_TAG__"
    return current_id, parent["id"], title_match[1]


def write_json(path, value):
    with path.open("w", encoding="utf-8", newline="\n") as out:
        json.dump(value, out, ensure_ascii=False, indent=2)
        out.write("\n")
    path.chmod(0o600)


def audit_row(release, reasons):
    assets = [
        {"name": item["name"], "size": item.get("size", 0), "state": item.get("state", "")}
        for item in release.get("assets", [])
    ]
    return {
        "id": release["id"],
        "tag_name": release["tag_name"],
        "name": release.get("name"),
        "draft": release["draft"],
        "prerelease": release["prerelease"],
        "published_at": release.get("published_at"),
        "assets": assets,
        "reasons": reasons,
    }


def cleanup(client, root, directory, *, apply=False, current_id=0, parent_id=0,
            trigger_tag=None, verify_image=None, sleep=time.sleep, clock=time.monotonic):
    root = root.resolve()
    if (directory.is_symlink() or not directory.resolve().is_relative_to(root / "build")
            or directory.absolute() != directory.resolve()):
        raise CleanupError("Audit directory must be a regular build subdirectory")
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    summary = {
        "repository": REPOSITORY,
        "mode": "apply" if apply else "preview",
        "state": "failed",
        "keep_stable": KEEP_STABLE,
        "deleted": 0,
        "already_absent": 0,
        "preserved_changed": 0,
        "preserved_server_state": 0,
    }
    try:
        releases = client.list_releases()
        ordered_stable, keep, excluded, candidates = make_plan(releases)
        ready, readiness_reason, checks = assess_readiness(
            client, root, ordered_stable, trigger_tag=trigger_tag,
            current_id=current_id, parent_id=parent_id, verify_image=verify_image,
        )
        summary.update(
            before=len(releases),
            stable_count=len(ordered_stable),
            keep_count=len(keep),
            excluded_count=len(excluded),
            candidates=len(candidates),
            readiness=readiness_reason,
            checks=checks,
        )
        write_json(
            directory / "plan.json",
            {
                "repository": REPOSITORY,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "trigger_tag": trigger_tag,
                "readiness": {"ready": ready, "reason": readiness_reason, "checks": checks},
                "keep": [audit_row(r, keep[r["id"]]) for r in ordered_stable if r["id"] in keep],
                "excluded_draft_count": sum(r["draft"] for r in releases),
                "excluded": [
                    audit_row(r, excluded[r["id"]]) for r in releases
                    if r["id"] in excluded and not r["draft"]
                ],
                "delete_candidates": [audit_row(r, ["beyond_latest_3_stable"]) for r in candidates],
            },
        )
        if not apply:
            summary["state"] = "preview"
            return summary
        if not candidates:
            summary["state"] = "no_candidates" if ready else readiness_reason
            return summary
        if not ready:
            summary["state"] = readiness_reason
            return summary

        expected_newest = (ordered_stable[0]["id"], ordered_stable[0]["tag_name"])
        protected_ids = set(keep) | set(excluded)
        removed, preserved_runtime = set(), set()
        next_write = 0.0
        with (directory / "journal.jsonl").open("x", encoding="utf-8", newline="\n") as journal:
            for snapshot in candidates:
                release_id = snapshot["id"]
                delay = max(0, next_write - clock())
                if delay:
                    sleep(delay)

                # Re-read full inventory and active publication status immediately before every DELETE.
                fresh_releases = client.list_releases()
                fresh_stable, fresh_keep, fresh_excluded, _ = make_plan(fresh_releases)
                fresh_latest = client.get_latest_release()
                fresh_runs = client.list_recent_runs()
                concurrent = _has_active_publication(fresh_runs, current_id=current_id, parent_id=parent_id)
                newest_changed = (
                    not fresh_stable
                    or (fresh_stable[0]["id"], fresh_stable[0]["tag_name"]) != expected_newest
                    or fresh_latest is None
                    or fresh_latest["id"] != expected_newest[0]
                    or fresh_latest["tag_name"] != expected_newest[1]
                )
                if concurrent or newest_changed or release_id in fresh_keep or release_id in fresh_excluded:
                    outcome = "preserved_changed"
                    preserved_runtime.add(release_id)
                    summary["preserved_changed"] += 1
                    journal.write(json.dumps({"id": release_id, "tag_name": snapshot["tag_name"], "outcome": outcome}) + "\n")
                    journal.flush()
                    if concurrent or newest_changed:
                        summary["readiness"] = "skipped_concurrent_or_shifted_release"
                        break
                    continue

                fresh_item = client.get_release(release_id)
                if fresh_item is None:
                    outcome = "already_absent"
                elif (fresh_item["draft"] or fresh_item["prerelease"]
                      or fresh_item["tag_name"] != snapshot["tag_name"]):
                    outcome = "preserved_changed"
                else:
                    outcome = client.delete_release(release_id)
                    next_write = clock() + 1

                if outcome in {"deleted", "already_absent"}:
                    removed.add(release_id)
                    summary[outcome] += 1
                else:
                    preserved_runtime.add(release_id)
                    summary[outcome] += 1
                journal.write(json.dumps({"id": release_id, "tag_name": snapshot["tag_name"], "outcome": outcome}) + "\n")
                journal.flush()

        final_releases = client.list_releases()
        final_stable, _, _, final_candidates = make_plan(final_releases)
        remaining_ids = {item["id"] for item in final_releases}
        if not protected_ids | preserved_runtime <= remaining_ids or removed & remaining_ids:
            raise CleanupError("Post-cleanup release inventory did not preserve the protected set")
        summary.update(
            after=len(remaining_ids),
            final_stable_tags=[item["tag_name"] for item in final_stable],
            remaining_candidate_tags=[item["tag_name"] for item in final_candidates],
            state="partial" if final_candidates or summary["readiness"] != "ready" else "verified",
        )
        return summary
    finally:
        write_json(directory / "summary.json", summary)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Only allowed by a verified workflow event")
    args = parser.parse_args(argv)
    directory = ROOT / "build/release-cleanup"
    if not args.apply and directory.exists():
        directory = ROOT / f"build/release-cleanup-preview-{os.getpid()}-{int(time.time())}"
    try:
        executable = shutil.which("gh")
        if not executable:
            raise CleanupError("GitHub CLI is required")
        client = GitHub(executable)
        event_path = os.environ.get("GITHUB_EVENT_PATH")
        event = json.loads(Path(event_path).read_text(encoding="utf-8")) if event_path else {}
        current, parent, trigger_tag = authorize_event(os.environ, event, client, args.apply)
        report = cleanup(client, ROOT, directory, apply=args.apply, current_id=current,
                         parent_id=parent, trigger_tag=trigger_tag)
        print(json.dumps(report, ensure_ascii=False))
        return int(report["state"] == "partial")
    except (CleanupError, OSError, ValueError, subprocess.SubprocessError):
        print("Release cleanup did not complete; inspect the audit summary before retrying.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
