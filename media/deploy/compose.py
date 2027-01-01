"""Build the independent Media Compose project. Only image/ is sent to Docker."""

import argparse
import json
import os
import shutil
from pathlib import Path

from . import nginx
from .prepare import DATA, ROOT, prepare, units

PROJECT = "tg2cloud-media"


def definition(domain, port, bot, uid, gid, tag, config="./config", data="./data"):
    units(domain, port, bot)
    if min(uid, gid) <= 0:
        raise ValueError("Media 容器需要非 root UID/GID")

    def service(env, command):
        return {
            "image": f"tg2cloud-media-local:{tag}",
            "pull_policy": "never",
            "command": command,
            "network_mode": "host",
            "user": f"{uid}:{gid}",
            "env_file": [{"path": f"{config}/{env}.env", "format": "raw"}],
            "read_only": True,
            "tmpfs": ["/tmp:rw,nosuid,nodev,noexec,size=128m"],
            "volumes": [
                {
                    "type": "bind",
                    "source": data,
                    "target": DATA,
                    "bind": {"create_host_path": False},
                }
            ],
            "restart": "unless-stopped",
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges:true"],
            "logging": {
                "driver": "json-file",
                "options": {"max-size": "10m", "max-file": "3"},
            },
        }

    args = ["./media-server", "-data", DATA]
    web = service("site", args)
    web["build"] = {"context": "./image"}
    web["healthcheck"] = {
        "test": ["CMD", "python", "-B", "health.py"],
        "interval": "10s",
        "timeout": "5s",
        "retries": 6,
        "start_period": "10s",
    }
    services = {"web": web}
    if domain:
        args.extend(["-domain", domain, "-proxy"])
        services["nginx"] = {
            "image": nginx.IMAGE,
            "pull_policy": "missing",
            "command": ["nginx", "-c", "/etc/nginx/nginx.conf", "-g", "daemon off;"],
            "network_mode": "host",
            "depends_on": {"web": {"condition": "service_healthy"}},
            "read_only": True,
            "tmpfs": [
                "/var/cache/nginx:rw,nosuid,nodev,noexec",
                "/var/run:rw,nosuid,nodev,noexec",
                "/tmp:rw,nosuid,nodev,noexec",
            ],
            "volumes": [
                {
                    "type": "bind",
                    "source": f"{config}/nginx.conf",
                    "target": "/etc/nginx/nginx.conf",
                    "read_only": True,
                    "bind": {"create_host_path": False},
                },
                *[
                    {
                        "type": "bind",
                        "source": f"{config}/{name}",
                        "target": f"/etc/tg2cloud-media/{name}",
                        "read_only": True,
                        "bind": {"create_host_path": False},
                    }
                    for name in ("fullchain.pem", "privkey.pem")
                ],
            ],
            "restart": "unless-stopped",
            "cap_drop": ["ALL"],
            "cap_add": ["NET_BIND_SERVICE"],
            "security_opt": ["no-new-privileges:true"],
            "logging": {
                "driver": "json-file",
                "options": {"max-size": "10m", "max-file": "3"},
            },
            "healthcheck": {
                "test": ["CMD-SHELL", "nginx -t -c /etc/nginx/nginx.conf"],
                "interval": "10s",
                "timeout": "5s",
                "retries": 6,
                "start_period": "5s",
            },
        }
    if bot:
        args.extend(["-bot-inbox", f"{DATA}/bot/downloads"])
        services["bot"] = service("bot", ["python", "-B", "-m", "media.bot", "run"])
        services["bot"]["volumes"][0].update(source=f"{data}/bot", target=f"{DATA}/bot")
        services["bot"]["depends_on"] = {"web": {"condition": "service_healthy"}}
    args.append("serve")
    return {"name": PROJECT, "services": services}


def image_files(bundle, image):
    image.mkdir()
    for name in ("media-server", "snapshot.json", "bot.lock.txt", "src", "media"):
        path = bundle / name
        if path.exists():
            path.rename(image / name)
    (image / "bot.lock.txt").touch(exist_ok=True)
    for name in ("src", "media"):
        (image / name).mkdir(exist_ok=True)
    if not (image / "snapshot.json").exists():
        shutil.copyfile(ROOT / "security/snapshot.json", image / "snapshot.json")
    for name in ("Dockerfile", "health.py", ".dockerignore"):
        shutil.copyfile(ROOT / "media/deploy" / name, image / name)
    for item in image.rglob("*"):
        item.chmod(0o755 if item.is_dir() or item.name == "media-server" else 0o644)


def export(output, binary, domain="", port=443, bot=False):
    project = definition(domain, port, bot, os.getuid(), os.getgid(), "standalone")
    project["name"] = "tg2cloud-media-standalone"
    prepare(output, binary, domain, port, bot)
    (output / "config").mkdir(mode=0o700)
    (output / "data").mkdir(mode=0o700)
    if bot:
        (output / "data/bot/downloads").mkdir(parents=True, mode=0o700)
    for env in output.glob("*.env"):
        env.rename(output / "config" / env.name)
    if (output / "nginx.conf").exists():
        (output / "nginx.conf").rename(output / "config/nginx.conf")
    for item in units(domain, port, bot):
        (output / item).unlink()
    image_files(output, output / "image")
    (output / "compose.yaml").write_text(
        json.dumps(project, indent=2) + "\n", encoding="utf-8"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--domain", default="")
    parser.add_argument("--port", type=int, default=443)
    parser.add_argument("--bot", action="store_true")
    os.umask(0o077)
    try:
        export(**vars(parser.parse_args()))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print("已生成 Compose 目录。请构建并启动后打开网站根地址，创建管理员并登录，再完成网页设置。")


if __name__ == "__main__":
    main()
