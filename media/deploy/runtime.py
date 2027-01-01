"""Linux adapters for the dedicated Media service and local Compose project."""

import hashlib
import http.client
import json
import os
import platform
import shutil
import ssl
import subprocess
import time
from pathlib import Path

from .compose import PROJECT, definition, image_files
from .prepare import BASE, DATA, ETC, ROOT, prepare, units

APP = Path(BASE)
STATE = Path(DATA)
CONF = Path(ETC)
SYSTEM = Path("/etc/systemd/system")
USER = "tg2media"


def resources(path):
    disk_free = shutil.disk_usage(path).free
    memory_free = None
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemAvailable:"):
                memory_free = int(line.split()[1]) * 1024
                break
    except (OSError, ValueError):
        pass
    return {"disk_free": disk_free, "memory_available": memory_free}


def run(*args, cwd=None, env=None):
    result = subprocess.run(
        args, check=True, cwd=cwd, env=env, stdout=subprocess.PIPE, text=True
    )
    return result.stdout.strip()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def docker_env():
    # Never inherit a remote Docker context or an extra Compose file.
    env = {k: os.environ[k] for k in ("HOME", "PATH", "LANG") if k in os.environ}
    env["COMPOSE_DISABLE_ENV_FILE"] = "1"
    return env


def docker(*args):
    return run(
        "docker", "--host", "unix:///var/run/docker.sock", *args, env=docker_env()
    )


def compose_args(app, *args):
    return (
        "compose",
        "--project-name",
        PROJECT,
        "-f",
        str(app / "compose.yaml"),
        *args,
    )


def compose(app, *args):
    return docker(*compose_args(app, *args))


def require_local(path):
    if path.is_symlink() or path.resolve() != path.absolute():
        raise ValueError(f"目录或文件经过链接，停止：{path}")


def owner_mode(path):
    info = path.stat()
    return info.st_uid, info.st_mode


def names(plan):
    return units(
        plan["domain"],
        plan["port"],
        plan["bot"],
    )


def unit_property(name, key, required):
    try:
        return run("systemctl", "show", name, f"--property={key}", "--value")
    except subprocess.CalledProcessError as error:
        if error.returncode == 4 and not required:
            return ""
        raise


def check_units(plan, installed):
    expected = names(plan) if installed and plan["mode"] == "systemd" else {}
    candidates = units(
        plan.get("domain", ""), plan.get("port", 443), plan.get("bot", False)
    )
    # A pre-reverse-proxy Media instance has no Nginx unit yet.  Permit that
    # one-time migration; a managed proxy with its config present is checked
    # strictly like every other unit.
    if plan.get("domain") and not (CONF / "nginx.conf").is_file():
        candidates.pop("tg2cloud-media-nginx.service", None)
    if not plan.get("domain"):
        candidates.update(units(bot=True))
    for name in candidates:
        target = SYSTEM / name
        require_local(target)
        if name in expected:
            if (
                not target.is_file()
                or target.read_text(encoding="utf-8") != expected[name]
            ):
                raise ValueError(f"服务单元不匹配：{name}")
        elif target.exists():
            raise ValueError(f"存在未托管的服务单元：{name}")
        if Path("/run/systemd/system").exists():
            actual = unit_property(name, "FragmentPath", name in expected)
            if actual and (name not in expected or actual != str(target)):
                raise ValueError(f"同名服务来源不匹配：{name}")
            if unit_property(name, "DropInPaths", name in expected):
                raise ValueError(f"已有额外服务配置：{name}")


def check_project(plan, installed):
    if plan["mode"] != "compose":
        return
    docker("compose", "version")
    ids = docker(
        "ps", "-aq", "--filter", f"label=com.docker.compose.project={PROJECT}"
    ).split()
    allowed = {"web", "nginx", "bot"} if plan["domain"] and plan["bot"] else ({"web", "nginx"} if plan["domain"] else {"web"})
    for cid in ids:
        labels = docker(
            "inspect",
            "--format",
            '{{index .Config.Labels "com.docker.compose.project.config_files"}} {{index .Config.Labels "com.docker.compose.service"}}',
            cid,
        )
        if not installed or labels not in {f"{APP}/compose.yaml {s}" for s in allowed}:
            raise ValueError("检测到其他同名 Compose 项目，停止")


def build(binary, work):
    if not binary:
        binary = work / "media"
        run("go", "mod", "verify", cwd=ROOT / "media/backend")
        run(
            "go",
            "build",
            "-mod=readonly",
            "-trimpath",
            "-o",
            binary,
            "./cmd/media",
            cwd=ROOT / "media/backend",
            env={**os.environ, "CGO_ENABLED": "0", "GOTELEMETRY": "off"},
        )
    expected = {"x86_64": 62, "aarch64": 183}.get(platform.machine())
    with binary.open("rb") as f:
        header = f.read(20)
    if (
        len(header) != 20
        or header[:6] != b"\x7fELF\x02\x01"
        or int.from_bytes(header[18:20], "little") != expected
    ):
        raise ValueError("二进制与本机架构不匹配")
    return binary


def check_certificate(domain):
    if not domain:
        return
    folder = Path("/etc/letsencrypt/live") / domain
    chain = folder / "fullchain.pem"
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(chain, folder / "privkey.pem", password="")
    # OpenSSL 3.5 can return after -checkend without processing -checkhost.
    command = ("openssl", "x509", "-in", chain, "-noout")
    try:
        run(*command, "-checkend", "0")
    except subprocess.CalledProcessError as exc:
        raise ValueError("Media 证书已过期或有效期检查失败") from exc
    try:
        output = run(*command, "-checkhost", domain)
    except subprocess.CalledProcessError as exc:
        raise ValueError("Media 域名与证书不匹配或主机名检查失败") from exc
    if "does match certificate" not in output:
        raise ValueError("证书未匹配 Media 域名")


def stage(work, plan, binary, uid, gid):
    bundle = work / "bundle"
    app = work / "app"
    app.mkdir()
    prepare(bundle, build(binary, work), plan["domain"], plan["port"], plan["bot"])
    if plan["mode"] == "compose":
        image_files(bundle, app / "image")
        config = app / "compose.yaml"
        args = (plan["domain"], plan["port"], plan["bot"], uid, gid, plan["tag"])
        # Compose can check env_file existence even with --no-env-resolution.
        # Validate against disposable files before the first install creates ETC.
        staged = definition(*args, bundle.as_posix(), DATA)
        config.write_text(json.dumps(staged), encoding="utf-8")
        compose(app, "config", "--quiet")
        project = definition(*args, ETC, DATA)
        config.write_text(json.dumps(project, indent=2) + "\n", encoding="utf-8")
        plan["compose_sha"] = digest(config)
        docker(
            "build", "--tag", project["services"]["web"]["image"], str(app / "image")
        )
    else:
        for tool in ("ffmpeg", "ffprobe"):
            if not shutil.which(tool):
                raise ValueError("请先安装 FFmpeg 和 FFprobe")
        for name in ("media-server", "snapshot.json", "media", "src", "bot.lock.txt"):
            if (bundle / name).exists():
                (bundle / name).rename(app / name)
        if plan["bot"]:
            run("python3.12", "-m", "venv", app / "venv")
            run(
                app / "venv/bin/python",
                "-m",
                "pip",
                "install",
                "--require-hashes",
                "-r",
                app / "bot.lock.txt",
            )
            run(
                app / "venv/bin/python",
                "-B",
                "-c",
                "import media.bot.service",
                cwd=app,
                env={**os.environ, "PYTHONPATH": str(app / "src")},
            )
        for p in app.rglob("*"):
            if not p.is_symlink():
                p.chmod(0o755 if p.is_dir() or p.stat().st_mode & 0o111 else 0o644)
    app.chmod(0o755)
    return app, bundle


def deactivate(plan):
    if plan["mode"] == "compose":
        compose(APP, "down", "--timeout", "40")
    else:
        for name in names(plan):
            if (SYSTEM / name).is_file():
                run("systemctl", "disable", "--now", name)


def restart_service(plan, service):
    if plan["mode"] == "compose":
        compose(
            APP,
            "up",
            "-d",
            "--no-deps",
            "--no-build",
            "--force-recreate",
            "--wait",
            "--wait-timeout",
            "90",
            service,
        )
    else:
        unit_name = {
            "web": PROJECT + ".service",
            "bot": PROJECT + "-bot.service",
            "nginx": "tg2cloud-media-nginx.service",
        }[service]
        run(
            "systemctl",
            "restart",
            unit_name,
        )
    if service == "web":
        wait_local()


def wait_local():
    for _ in range(30):
        connection = http.client.HTTPConnection("127.0.0.1", 17880, timeout=2)
        try:
            connection.request("GET", "/health")
            response = connection.getresponse()
            if response.status == 200:
                payload = json.loads(response.read(128))
                if payload == {"ready": True}:
                    break
            elif (
                response.status == 401
                and 'realm="TG2Cloud Media"'
                in response.getheader("WWW-Authenticate", "")
            ):
                break
        except (ValueError, OSError, http.client.HTTPException):
            pass
        finally:
            connection.close()
        time.sleep(1)
    else:
        raise RuntimeError("Media 本机入口未就绪")


def activate(plan):
    if plan["mode"] == "compose":
        compose(APP, "config", "--quiet")
        compose(APP, "up", "--detach", "--no-build", "--wait", "--wait-timeout", "90")
    else:
        run("systemctl", "daemon-reload")
        run("systemctl", "enable", "--now", PROJECT + ".service")
    wait_local()
    if plan["mode"] == "systemd" and plan["bot"]:
        run("systemctl", "enable", "--now", PROJECT + "-bot.service")
    if plan["mode"] == "systemd" and plan.get("domain"):
        run("systemctl", "enable", "--now", "tg2cloud-media-nginx.service")
    time.sleep(2)
    if plan["mode"] == "systemd":
        for name in names(plan):
            run("systemctl", "is-active", "--quiet", name)
    else:
        running = compose(APP, "ps", "--status", "running", "--services").split()
        expected = {"web", "nginx"} if plan.get("domain") else {"web"}
        if plan["bot"]:
            expected.add("bot")
        if set(running) != expected:
            raise RuntimeError("Media 容器未全部运行")
