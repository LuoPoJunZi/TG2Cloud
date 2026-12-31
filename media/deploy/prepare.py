"""Prepare a new Linux systemd bundle offline. Never activate or replace a service."""

import argparse
import json
import os
import re
import secrets
import shutil
import time
from pathlib import Path

try:
    from . import nginx
except ImportError:  # direct `python media/deploy/prepare.py`
    import nginx

ROOT = Path(__file__).resolve().parents[2]
BASE = "/opt/tg2cloud-media"
DATA = "/var/lib/tg2cloud-media"
ETC = "/etc/tg2cloud-media"
DOMAIN = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
)
COMMON = f"""
[Service]
User=tg2media
Group=tg2media
WorkingDirectory={BASE}
StateDirectory=tg2cloud-media
StateDirectoryMode=0700
UMask=0077
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
Restart=on-failure
RestartSec=10
"""
END = """
[Install]
WantedBy=multi-user.target
"""


def units(domain="", port=443, bot=False):
    if not isinstance(port, int) or not 1 <= port <= 65535 or port == 17880:
        raise ValueError("Nginx HTTPS 端口无效或与 Media 回环端口冲突")
    if domain:
        if len(domain) > 253 or not DOMAIN.fullmatch(domain):
            raise ValueError("请输入单独的 DNS 域名，不含路径或端口")
    elif port not in (443, 8443):
        raise ValueError("设置 HTTPS 端口需要域名")
    web = "[Unit]\nDescription=TG2Cloud Media\nAfter=network.target\n" + COMMON
    web += f"EnvironmentFile={ETC}/site.env\n"
    flags = f"-data {DATA}"
    result = {}
    if domain:
        flags += f" -domain {domain} -proxy"
    if bot:
        web += f"ExecStartPre=/usr/bin/mkdir -p {DATA}/bot/downloads\n"
        flags += f" -bot-inbox {DATA}/bot/downloads"
        result["tg2cloud-media-bot.service"] = (
            "[Unit]\nDescription=TG2Cloud Media Bot\nAfter=tg2cloud-media.service network-online.target\n"
            "Wants=tg2cloud-media.service network-online.target\n"
            + COMMON
            + f"EnvironmentFile={ETC}/bot.env\nEnvironment=PYTHONPATH={BASE}/src\n"
            f"ExecStart={BASE}/venv/bin/python -B -m media.bot run\n" + END
        )
    result["tg2cloud-media.service"] = (
        web + f"ExecStart={BASE}/media-server {flags} serve\n" + END
    )
    if domain:
        result[nginx.SERVICE] = nginx.unit(domain, port)
    return result


def prepare(output, binary, domain="", port=8443, bot=False):
    scripts = units(domain, port, bot)
    if not binary.is_file() or binary.is_symlink():
        raise ValueError("请选择自行编译的 Linux Media 程序")
    with binary.open("rb") as f:
        header = f.read(20)
    if (
        len(header) != 20
        or header[:6] != b"\x7fELF\x02\x01"
        or int.from_bytes(header[18:20], "little") not in (62, 183)
    ):
        raise ValueError("需要 Linux AMD64 或 ARM64 程序")
    if output.resolve().is_relative_to(ROOT):
        raise ValueError("请将部署包保存到仓库外的全新私有目录")
    snapshot = ROOT / "security/snapshot.json"
    if domain and json.loads(snapshot.read_bytes())["sail"]["expires"] <= time.time():
        print("注意：仓库 SAIL 快照已过期，正式开放前请复核。")
    output.mkdir(mode=0o700, exist_ok=False)

    for name, text in scripts.items():
        write_private(output / name, text)
    shutil.copyfile(binary, output / "media-server")
    (output / "media-server").chmod(0o755)
    if domain:
        shutil.copyfile(snapshot, output / "snapshot.json")
        write_private(output / "nginx.conf", nginx.render(domain, port))
    write_environment(output, bot)
    if bot:
        for folder in ("src/tg2cloud", "media/bot"):
            for src in (ROOT / folder).rglob("*.py"):
                if src.is_symlink() or src.resolve() != src:
                    raise ValueError("源码目录含符号链接")
                dst = output / src.relative_to(ROOT)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
        shutil.copyfile(ROOT / "requirements/bot.lock.txt", output / "bot.lock.txt")


def write_private(path, text):
    with path.open("x", encoding="utf8", newline="\n") as f:
        f.write(text)
    path.chmod(0o600)


def write_environment(output, bot):
    # New installations choose the administrator password in the HTTPS setup
    # wizard. Keep a separate probe key for the local healthcheck instead of
    # exposing or asking the operator to copy a generated site password.
    site = "TG2CLOUD_MEDIA_PASSWORD=\nTG2CLOUD_MEDIA_ONBOARDING=1\n"
    site += "TG2CLOUD_MEDIA_HEALTH_KEY=" + secrets.token_urlsafe(32) + "\n"
    if bot:
        handoff = "TG2CLOUD_MEDIA_HANDOFF_KEY=" + secrets.token_urlsafe(32) + "\n"
        site += handoff
        write_private(
            output / "bot.env",
            f"TG2CLOUD_MEDIA_ROOT={DATA}\n"
            + handoff
            + "TG2CLOUD_MEDIA_API_ID=\nTG2CLOUD_MEDIA_API_HASH=\nTG2CLOUD_MEDIA_ADMIN_ID=\nTG2CLOUD_MEDIA_BOT_TOKEN=\n",
        )
    write_private(output / "site.env", site)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--domain", default="")
    parser.add_argument("--port", type=int, default=443)
    parser.add_argument("--bot", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        prepare(**vars(args))
    except (ValueError, OSError) as e:
        parser.error(str(e))
    print("部署文件已生成，尚未安装。请私下保管 site.env，切勿提交或分享部署目录。")


if __name__ == "__main__":
    main()
