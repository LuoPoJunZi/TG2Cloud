"""Initialize the standalone Media Compose release without installing Go."""

import argparse
import json
import os
import re
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from media.deploy import nginx
from media.deploy.compose import definition
from media.deploy.prepare import write_environment


def render(image, domain, port, bot, uid, gid):
    if not re.fullmatch(r"ghcr\.io/luopojunzi/tg2cloud-media@sha256:[0-9a-f]{64}", image):
        raise ValueError("缺少正式 Media 镜像摘要")
    project = definition(domain, port, bot, uid, gid, "standalone")
    project["name"] = "tg2cloud-media-standalone"
    for service in project["services"].values():
        service.pop("build", None)
        service.update(image=image, pull_policy="missing")
    return project


def setup(output, image, domain, port, bot, uid, gid):
    project = render(image, domain, port, bot, uid, gid)
    output.mkdir(mode=0o700, exist_ok=False)
    for name in ("config", "data"):
        (output / name).mkdir(mode=0o700)
    if bot:
        (output / "data/bot/downloads").mkdir(parents=True, mode=0o700)
    write_environment(output / "config", bot)
    if domain:
        (output / "config/nginx.conf").write_text(
            nginx.render(domain, port), encoding="utf8"
        )
    (output / "compose.yaml").write_text(json.dumps(project, indent=2) + "\n", encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--domain", default="")
    parser.add_argument("--port", type=int, default=443)
    parser.add_argument("--bot", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    if os.getuid() == 0:
        parser.error("请用独立普通用户初始化，或使用一键安装的受管 Compose")
    try:
        image = Path(__file__).resolve().with_name("image.txt").read_text(encoding="ascii").strip()
        setup(**vars(args), image=image, uid=os.getuid(), gid=os.getgid())
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print("已生成独立 Compose 目录。请先检查 config 中的账号和证书，再启动。")


if __name__ == "__main__":
    main()
