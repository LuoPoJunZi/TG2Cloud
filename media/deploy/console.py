"""Small local console. Library and drive operations stay on the website."""

import builtins
import getpass
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import https, lifecycle
from . import runtime as rt


_ORIGINAL_INPUT = builtins.input


def _tty_ready():
    """Return whether an interactive controlling terminal is available."""
    if os.isatty(0) and os.isatty(1):
        return True
    try:
        with open("/dev/tty", "r", encoding="utf-8") as reader, open(
            "/dev/tty", "w", encoding="utf-8"
        ) as writer:
            return reader.isatty() and writer.isatty()
    except OSError:
        return False


def ask(prompt):
    """Read one answer from the controlling TTY when stdin is a script file.

    The public command is commonly started with ``bash <(curl ...)``. The
    parent menu already uses ``/dev/tty``, so the Media child must do the same
    instead of reading the exhausted installer source from fd 0. Tests that
    patch ``builtins.input`` and ordinary terminals keep the old path.
    """
    if builtins.input is not _ORIGINAL_INPUT or os.isatty(0):
        return builtins.input(prompt)
    try:
        with open("/dev/tty", "r", encoding="utf-8", buffering=1) as reader, open(
            "/dev/tty", "w", encoding="utf-8", buffering=1
        ) as writer:
            writer.write(prompt)
            writer.flush()
            return reader.readline().rstrip("\r\n")
    except OSError:
        return builtins.input(prompt)

OPERATIONS = (
    "status",
    "logs",
    "start",
    "stop",
    "restart",
    "password",
    "renew",
    "backup",
    "diagnose",
    "telegram",
    "listener-login",
)


def installed_entry():
    return Path(__file__).resolve().parents[1] == rt.APP / "admin"


def source_upgrade():
    raw = ask("新版本可信源码根目录（留空取消）: ").strip()
    if not raw:
        return
    root = Path(raw)
    script = root / "media/install.py"
    if (
        not root.is_absolute()
        or not script.is_file()
        or not ((root / "media/backend/go.mod").is_file() or (root / "media-release.json").is_file())
    ):
        raise ValueError("需要完整 Media 源码目录")
    rt.require_local(script)
    binary = "" if (root / "media-release.json").is_file() else ask("预编译程序路径（留空从源码构建）: ").strip()
    args = ["--binary", binary] if binary else []
    subprocess.run(
        [sys.executable, "-I", "-B", str(script), "upgrade", *args], check=True
    )


def menu():
    if not rt.APP.exists():
        print("\n── TG2Cloud Media ──\n1. 安装或恢复\n0. 退出")
        return "install" if ask("请选择: ").strip() == "1" else None
    print(
        "\n── TG2Cloud Media ──\n1. 升级       2. 运行状态\n3. 运行日志   4. 服务管理\n5. 管理密码   6. 域名证书\n7. Telegram   8. 数据备份\n9. 故障诊断  99. 卸载\n0. 退出"
    )
    key = ask("请选择（默认 0）: ").strip()
    if key == "7":
        return {"1": "listener-login", "2": "telegram"}.get(
            ask("1. 登录监听账号  2. 更新 Bot 凭据  0. 返回: ").strip(), "back"
        )
    if key == "4":
        return {"1": "start", "2": "stop", "3": "restart"}.get(
            ask("1. 启动  2. 停止  3. 重启  0. 返回: ").strip(), "back"
        )
    if key == "6":
        return {"1": "https", "2": "renew", "3": "status"}.get(
            ask("1. 配置 HTTPS  2. 续期或同步  3. 查看状态  0. 返回: ").strip(),
            "back",
        )
    return {
        "1": "upgrade",
        "2": "status",
        "3": "logs",
        "5": "password",
        "8": "backup",
        "9": "diagnose",
        "99": "uninstall",
        "0": None,
        "": None,
    }.get(key, "back")


def options(action):
    args = [action]
    if action == "install":
        if (rt.CONF / "instance.json").exists():
            return args
        mode = (
            ask("1. Docker Compose（推荐）  2. systemd（回车默认 1）: ").strip()
            or "1"
        )
        if mode not in ("1", "2"):
            raise ValueError("部署方式无效")
        args += ["--mode", "compose" if mode == "1" else "systemd"]
    if action in ("install", "https"):
        domain = (
            ask(
                "网站域名"
                + ("（留空仅本机）" if action == "install" else "（留空取消）")
                + ": "
            )
            .strip()
            .lower()
        )
        if not domain and action == "https":
            return []
        if domain:
            method = (
                ask(
                    "1. 自动签发  2. 已有 HTTP 站点 Webroot  3. 已有证书（默认 1）: "
                ).strip()
                or "1"
            )
            if method not in ("1", "2", "3"):
                raise ValueError("证书方式无效")
            if method != "3":
                args.append("--auto-https")
            if method == "2":
                root = ask("已映射至站点的宿主机绝对目录: ").strip()
                if not root:
                    raise ValueError("Webroot 不能为空")
                args += ["--webroot", root]
            port = ask("HTTPS 端口（默认 443）: ").strip() or "443"
            if not port.isascii() or not port.isdecimal():
                raise ValueError("请输入端口数字")
            args += ["--domain", domain, "--port", port]
        if action == "install":
            # The Bot container waits for the web onboarding wizard. Credentials
            # are no longer collected from the Linux terminal on new installs.
            args.append("--bot")
    if action in ("install", "upgrade") and not (rt.ROOT / "media-release.json").is_file():
        binary = ask("可信预编译程序路径（留空使用 Go 构建）: ").strip()
        if binary:
            args += ["--binary", binary]
    return args


def preflight(plan, binary, action):
    arch = rt.platform.machine()
    if arch not in ("x86_64", "aarch64"):
        raise ValueError("目前支持 Linux AMD64 或 ARM64")
    tools = ["systemctl"] if plan["mode"] == "systemd" else ["docker"]
    if action != "https":
        if binary:
            if not binary.is_file() or binary.is_symlink():
                raise ValueError("请选择本机的可信 Linux Media 程序")
            rt.build(binary, None)
        else:
            tools.append("go")
    if plan["mode"] == "systemd":
        tools += ["ffmpeg", "ffprobe"]
        if plan["bot"]:
            tools.append("python3.12")
        if plan.get("domain"):
            tools.append("nginx")
    missing = [tool for tool in tools if not shutil.which(tool)]
    if missing:
        raise ValueError(
            "请先安装 " + "、".join(missing) + "。也可用 --binary 指定可信程序替代 Go。"
        )
    folder = rt.STATE if rt.STATE.exists() else rt.STATE.parent
    if folder.is_dir():
        snapshot = rt.resources(folder)
        memory = (
            f"{snapshot['memory_available'] / (1 << 20):.0f} MiB"
            if snapshot["memory_available"] is not None
            else "未知"
        )
        print(
            f"Linux {arch} · 数据盘可用 {snapshot['disk_free'] / (1 << 30):.1f} GiB"
            f" · 可用内存 {memory}"
        )


def running(plan):
    if plan["mode"] == "compose":
        return set(
            rt.compose(rt.APP, "ps", "--status", "running", "--services").split()
        )
    result = set()
    for name in rt.names(plan):
        if rt.unit_property(name, "ActiveState", True) != "active":
            continue
        if name.endswith("-bot.service"):
            result.add("bot")
        elif name == "tg2cloud-media-nginx.service":
            result.add("nginx")
        else:
            result.add("web")
    return result


def service(plan, action):
    if action == "start":
        rt.activate(plan)
    elif plan["mode"] == "compose":
        rt.compose(rt.APP, action, "--timeout", "40")
    else:
        rt.run("systemctl", action, *rt.names(plan))


def password(optional=False):
    if not os.isatty(0):
        raise ValueError("请在本机终端设置密码")
    prompt = "网站管理员密码（16 至 128 位字母、数字、下划线或短横线"
    value = getpass.getpass(prompt + ("，留空随机生成" if optional else "") + "）: ")
    if not value and optional:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", value) or value != getpass.getpass(
        "再次输入: "
    ):
        raise ValueError("密码格式不符或两次输入不一致")
    return value


def change_env(plan, bot):
    name = "bot" if bot else "site"
    path = rt.CONF / (name + ".env")
    original = path.read_bytes()
    if bot:
        values = lifecycle.credentials()
    else:
        values = {"TG2CLOUD_MEDIA_PASSWORD": password()}
    lines = original.decode().splitlines()
    for key, value in values.items():
        indexes = [i for i, line in enumerate(lines) if line.startswith(key + "=")]
        if len(indexes) != 1:
            raise ValueError("配置项缺失或重复")
        prev = lines[indexes[0]].partition("=")[2]
        if (key.endswith("_ADMIN_ID") and prev != value) or (
            key.endswith("_BOT_TOKEN")
            and prev.partition(":")[0] != value.partition(":")[0]
        ):
            raise ValueError("仅支持原 Bot 和管理员，不能复用其他账号的 Session")
        lines[indexes[0]] = key + "=" + value
    target = "bot" if bot else "web"
    active = target in running(plan)

    def apply():
        if active:
            rt.restart_service(plan, target)

    lifecycle.atomic(path, ("\n".join(lines) + "\n").encode())
    try:
        apply()
    except (OSError, RuntimeError, subprocess.CalledProcessError, KeyboardInterrupt):
        lifecycle.atomic(path, original)
        apply()
        raise
    print("配置已更新，已重启对应服务" if active else "配置已更新，服务保持停止")


def listener_login(plan):
    if not _tty_ready():
        raise ValueError("请在本机交互终端登录监听账号")
    if ask("登录会暂停个人监听，确认继续？[y/N] ").strip().lower() != "y":
        return
    args = ["-B", "-m", "media.bot", "listener-login"]
    if plan["mode"] == "compose":
        command = [
            "docker",
            "--host",
            "unix:///var/run/docker.sock",
            *rt.compose_args(
                rt.APP, "run", "--rm", "--no-deps", "bot", "python", *args
            ),
        ]
        subprocess.run(command, env=rt.docker_env(), check=True)
    else:
        subprocess.run(
            [
                "systemd-run",
                "--pty",
                "--wait",
                "--collect",
                f"--uid={rt.USER}",
                "-p",
                f"WorkingDirectory={rt.APP}",
                "-p",
                f"EnvironmentFile={rt.CONF}/bot.env",
                "-p",
                f"Environment=PYTHONPATH={rt.APP}/src",
                rt.APP / "venv/bin/python",
                *args,
            ],
            check=True,
        )


def display_logs(text):
    # Keep URLs, headers and credential assignments off the terminal.
    sensitive = re.compile(
        r"(?i)https?://|authorization|cookie|bearer|password|token|api_hash|handoff_key|\d{5,}:[\w-]{15,}"
    )
    for line in text.splitlines():
        print("[已隐藏含链接或凭据的日志]" if sensitive.search(line) else line)


def operate(action, check):
    _, plan = lifecycle.inspect(action, {})
    if action in ("status", "diagnose"):
        live = running(plan)
        print(
            "TG2Cloud Media ·",
            plan["mode"],
            "· 网站",
            "运行中" if "web" in live else "未运行",
            "· Bot",
            ("运行中" if "bot" in live else "未运行") if plan["bot"] else "未启用",
        )
        print(
            f"https://{plan['domain']}:{plan['port']}"
            if plan["domain"]
            else "http://127.0.0.1:17880"
        )
        if plan["domain"]:
            if plan.get("acme"):
                active = rt.unit_property(https.TIMER, "ActiveState", False)
                print("自动续期检查", "已启用" if active == "active" else "未运行")
            else:
                print("已有证书，续期由原工具负责")
            rt.check_certificate(plan["domain"])
            print(
                rt.run(
                    "openssl",
                    "x509",
                    "-in",
                    https.LIVE / plan["domain"] / "fullchain.pem",
                    "-noout",
                    "-enddate",
                )
            )
        if action == "diagnose":
            resources = rt.resources(rt.STATE)
            print(
                "实例配置、服务归属检查通过。数据盘剩余",
                resources["disk_free"] // (1 << 20),
                "MiB",
            )
            print(
                "可用内存",
                resources["memory_available"] // (1 << 20)
                if resources["memory_available"] is not None
                else "未知",
                "MiB",
            )
            if "web" in live:
                rt.wait_local()
                if plan["domain"]:
                    https.verify_live(plan)
                print("本机入口响应正常")
        return
    if check:
        print("只读检查完成，未执行", action)
        return
    if action == "logs":
        if plan["mode"] == "compose":
            display_logs(rt.compose(rt.APP, "logs", "--tail", "60", "--no-color"))
        else:
            display_logs(
                rt.run(
                    "journalctl",
                    "--no-pager",
                    "-n",
                    "60",
                    *[arg for unit in rt.names(plan) for arg in ("-u", unit)],
                )
            )
        return
    if action == "renew":
        https.renew(plan, lifecycle.atomic, lifecycle.record, lifecycle.user)
        return
    if action in ("telegram", "listener-login") and not plan["bot"]:
        print("此实例未启用 Bot。网盘与监听设置请在网站管理。")
        return
    if action == "listener-login":
        return listener_login(plan)
    if action == "backup":
        print("备份配置及数据库，不包含视频及 drives.key。请另行私密备份完整数据目录。")
        folder = Path(
            tempfile.mkdtemp(prefix=".tg2cloud-media-backup-", dir=rt.APP.parent)
        )
        lifecycle.snapshot(folder, plan)
        print("备份已校验", folder)
        return
    if (
        action != "start"
        and ask("操作可能中断 Media，确认继续？[y/N] ").strip().lower() != "y"
    ):
        return
    if action in ("password", "telegram"):
        change_env(plan, action == "telegram")
    else:
        service(plan, action)
        print("服务操作完成")
