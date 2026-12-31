"""Build and verify Media artifacts separately from the two gateway payloads."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import re
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from media.compose_setup import render
from tg2cloud.version import VERSION

ARCHES = {"amd64": 62, "arm64": 183}
TAG = "v" + VERSION
SUMS = "MEDIA-SHA256SUMS.txt"
COMMON = (
    "LICENSE", "media/SECURITY.md", "media/deploy/README.md",
    "media/backend/internal/drivelogin/LICENSE", "media/backend/internal/p115/LICENSE.115driver",
    "media/deploy/compose.py", "media/deploy/prepare.py",
)
INSTALLER = (
    "media/install.py", "media/deploy/.dockerignore", "media/deploy/Dockerfile",
    "media/deploy/health.py", "media/deploy/lifecycle.py", "media/deploy/runtime.py",
    "media/deploy/console.py", "media/deploy/https.py", "media/deploy/nginx.py", "security/snapshot.json",
    "requirements/bot.lock.txt", "media/backend/README.md",
)


def inputs(compose):
    names = set(COMMON)
    if compose:
        names.add("media/compose_setup.py")
    else:
        names.update(INSTALLER)
        for package in ("src/tg2cloud", "media/bot"):
            for path in (ROOT / package).rglob("*.py"):
                name = path.relative_to(ROOT).as_posix()
                if not re.fullmatch(r"[A-Za-z0-9_/]+\.py", name):
                    raise ValueError("unexpected Python input")
                names.add(name)
        if not {"src/tg2cloud/version.py", "media/bot/__main__.py"} <= names:
            raise ValueError("incomplete Bot sources")
    for name in names:
        path = ROOT / name
        if path.resolve() != path or not path.is_file():
            raise ValueError("missing or linked package input")
    return names


def elf(data, arch):
    if (len(data) < 64 or len(data) > 32 << 20 or data[:6] != b"\x7fELF\x02\x01"
            or int.from_bytes(data[18:20], "little") != ARCHES[arch]):
        raise ValueError("wrong Media executable architecture")


def filename(kind):
    return f"TG2Cloud-{TAG}-media-{kind}.tar.gz"


def package(output, kind, commit, *, binary=None, image=None):
    compose = kind == "compose"
    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("invalid revision")
    files = {name: (ROOT / name).read_bytes() for name in inputs(compose)}
    if compose:
        render(image, "", 8443, True, 10001, 10001)
        files["media/image.txt"] = (image + "\n").encode()
    else:
        arch = kind.removeprefix("linux-")
        if kind != "linux-" + arch or arch not in ARCHES or not binary.is_file() or binary.is_symlink():
            raise ValueError("invalid Media binary")
        files["media-server"] = binary.read_bytes()
        elf(files["media-server"], arch)
    files["media-release.json"] = json.dumps(
        {"tag": TAG, "commit": commit, "arch": "multi" if compose else arch}, sort_keys=True
    ).encode()
    output.mkdir(parents=True, exist_ok=True)
    target = output / filename(kind)
    with (
        target.open("xb") as stream,
        gzip.GzipFile(filename="", mode="wb", fileobj=stream, mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w") as archive,
    ):
        for name, data in sorted(files.items()):
            member = tarfile.TarInfo(target.name[:-7] + "/" + name)
            member.mode = 0o755 if name == "media-server" else 0o644
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    verify_one(target, kind, commit)
    return target


def verify_one(path, kind, commit):
    compose = kind == "compose"
    prefix = filename(kind)[:-7] + "/"
    names = inputs(compose)
    extra = "media/image.txt" if compose else "media-server"
    remaining = names | {"media-release.json", extra}
    arch = "multi" if compose else kind.removeprefix("linux-")
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 100 << 20:
        raise ValueError("unsafe archive")
    total = 0
    seen = set()
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            name = member.name.removeprefix(prefix)
            if (not member.isfile() or member.name != prefix + name or name not in remaining
                    or member.size < 0 or member.size > 32 << 20
                    or len(seen) >= 512 or name in seen):
                raise ValueError("unexpected Media archive member")
            seen.add(name)
            total += member.size
            if total > 250 << 20:
                raise ValueError("Media archive expands beyond the safe limit")
            remaining.remove(name)
            data = archive.extractfile(member).read()
            if name == "media-server":
                elf(data, arch)
            elif name == "media/image.txt":
                render(data.decode("ascii").strip(), "", 8443, True, 10001, 10001)
            elif name == "media-release.json":
                if json.loads(data) != {"tag": TAG, "commit": commit, "arch": arch}:
                    raise ValueError("wrong Media release identity")
            elif data != (ROOT / name).read_bytes():
                raise ValueError("Media source mismatch")
    if remaining:
        raise ValueError("incomplete Media archive")


def verify(directory, commit, *, create=False):
    kinds = ["linux-amd64", "linux-arm64", "compose"]
    paths = {filename(kind): kind for kind in kinds}
    if {p.name for p in directory.iterdir()} != set(paths) | (set() if create else {SUMS}):
        raise ValueError("unexpected Media release assets")
    text = ""
    for name, kind in sorted(paths.items()):
        path = directory / name
        verify_one(path, kind, commit)
        text += hashlib.sha256(path.read_bytes()).hexdigest() + "  " + name + "\n"
    if create:
        with (directory / SUMS).open("x", encoding="ascii", newline="\n") as writer:
            writer.write(text)
    elif (directory / SUMS).is_symlink() or (directory / SUMS).read_bytes() != text.encode():
        raise ValueError("invalid MEDIA-SHA256SUMS")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["native", "bundle", "verify"])
    parser.add_argument("--arch", choices=tuple(ARCHES))
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--image")
    args = parser.parse_args()
    if args.tag != TAG or not re.fullmatch(r"v\d+\.\d+\.\d+", TAG) or not re.fullmatch("[a-f0-9]{40}", args.commit):
        parser.error("expected stable Media version and immutable revision")
    if args.action == "native":
        if not args.binary or not args.arch:
            parser.error("native requires --binary and --arch")
        package(args.directory, "linux-" + args.arch, args.commit, binary=args.binary)
    else:
        if args.action == "bundle":
            if not args.image:
                parser.error("missing image digest")
            package(args.directory, "compose", args.commit, image=args.image)
            verify(args.directory, args.commit, create=True)
        verify(args.directory, args.commit)


if __name__ == "__main__":
    main()
