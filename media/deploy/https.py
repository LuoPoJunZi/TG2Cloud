"""Manage the Media certificate used by its dedicated Nginx reverse proxy."""

import os
import shutil
import socket
import ssl
import subprocess
from pathlib import Path

from . import runtime as rt

LIVE = Path("/etc/letsencrypt/live")
SYSTEMD = Path("/run/systemd/system")
TIMER = "tg2cloud-media-renew.timer"
SERVICE = "tg2cloud-media-renew.service"
FILES = ("fullchain.pem", "privkey.pem")


def secure_certificate_file(path, name):
    """Keep proxy certificate files readable by root Nginx only."""
    path.chmod(0o644 if name == "fullchain.pem" else 0o600)
    chown = getattr(os, "chown", None)
    getuid = getattr(os, "geteuid", getattr(os, "getuid", None))
    getgid = getattr(os, "getgid", None)
    if chown is None or getuid is None or getgid is None:
        return
    uid = getuid()
    gid = getgid()
    chown(path, 0, 0) if uid == 0 else chown(path, uid, gid)


UNITS = {
    SERVICE: """[Unit]
Description=Renew TG2Cloud Media HTTPS
After=network-online.target

[Service]
Type=oneshot
UMask=0077
ExecStart=/usr/local/bin/tg2cloud-media renew
""",
    TIMER: """[Unit]
Description=Check TG2Cloud Media certificates twice daily

[Timer]
OnCalendar=*-*-* 03,15:00:00
RandomizedDelaySec=30m
Persistent=true

[Install]
WantedBy=timers.target
""",
}


def check_ports(plan, old):
    ports = []
    if not old or not old["installed"]:
        ports.append(("127.0.0.1", 17880))
    if plan["domain"] and plan.get("proxy") == "nginx" and not (
        old and old["installed"] and old["domain"] and old["port"] == plan["port"]
    ):
        ports.append(("0.0.0.0", plan["port"]))
        if plan["port"] == 443:
            ports.append(("0.0.0.0", 80))
    elif plan["domain"] and not (
        old and old["installed"] and old["domain"] and old["port"] == plan["port"]
    ):
        ports.append(("0.0.0.0", plan["port"]))
    for host, port in ports:
        with socket.socket() as sock:
            try:
                sock.bind((host, port))
            except OSError as exc:
                raise ValueError(f"Media 端口 {port} 不可用，请先核对已有服务") from exc


def preview(plan, old):
    if not plan["domain"]:
        return
    rt.names(plan)
    if not shutil.which("openssl"):
        raise ValueError("请安装 openssl 后重试")
    if not plan.get("acme"):
        print("使用已有证书，原工具负责续期。证书更新后执行 tg2cloud-media renew。")
        return
    if not shutil.which("certbot") or not SYSTEMD.is_dir():
        raise ValueError(
            "自动 HTTPS 需要本机 Certbot 和 systemd。可先安装 certbot 或使用已有证书。"
        )
    if plan["port"] == 80:
        raise ValueError("端口 80 需留给 HTTP 验证")
    root = plan["acme"]
    if (LIVE / plan["domain"]).exists() and not (
        old and old.get("acme") == root and old["domain"] == plan["domain"]
    ):
        raise ValueError("此域名已有证书，请选择已有证书，避免接管原有续期任务")
    if root != "standalone":
        path = Path(root)
        if not path.is_absolute() or path == Path("/") or not path.is_dir():
            raise ValueError("请输入已有 HTTP 站点的宿主机 Webroot 绝对目录")
        rt.require_local(path)
    elif not (LIVE / plan["domain"]).exists():
        with socket.socket() as sock:
            try:
                sock.bind(("0.0.0.0", 80))
            except OSError as exc:
                raise ValueError(
                    "80 端口不可用，请选择现有 HTTP 站点 Webroot 或已有证书"
                ) from exc
    print("Certbot HTTP-01 验证，域名需从公网经 80 端口到达本机。")
    print("验证方式", "临时监听 80" if root == "standalone" else root)
    print(
        "确认即同意 Let's Encrypt 服务条款。每天两次检查，证书变化时仅重启 Media 网站。"
    )


def obtain(plan):
    domain = plan["domain"]
    root = plan["acme"]
    args = ("--standalone",) if root == "standalone" else ("--webroot", "-w", root)
    if not (LIVE / domain).exists():
        rt.run(
            "certbot",
            "certonly",
            "--non-interactive",
            "--agree-tos",
            "--register-unsafely-without-email",
            "--keep-until-expiring",
            "--cert-name",
            domain,
            "-d",
            domain,
            *args,
        )
    rt.check_certificate(domain)


def verify_live(plan):
    # Use the actual SNI name without relying on hairpin NAT or external DNS.
    domain = plan["domain"]
    chain = LIVE / domain / FILES[0]
    context = ssl.create_default_context(cafile=str(chain))
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    with (
        socket.create_connection(("127.0.0.1", plan["port"]), timeout=5) as sock,
        context.wrap_socket(sock, server_hostname=domain) as tls,
    ):
        pem = chain.read_text(encoding="ascii").split("-----END CERTIFICATE-----", 1)[0]
        if tls.getpeercert(binary_form=True) != ssl.PEM_cert_to_DER_cert(
            pem + "-----END CERTIFICATE-----"
        ):
            raise RuntimeError("网站当前使用的证书与配置不一致")


def sync_files(plan, uid, gid, atomic):
    folder = LIVE / plan["domain"]
    if plan.get("proxy") == "nginx" or plan["mode"] == "compose":
        for name in FILES:
            dst = rt.CONF / name
            rt.require_local(dst)
            atomic(dst, (folder / name).read_bytes())
            secure_certificate_file(dst, name)
    plan["certificate_sha"] = rt.digest(folder / FILES[0])


def check_timer(old):
    for name, text in UNITS.items():
        path = rt.SYSTEM / name
        rt.require_local(path)
        if path.exists() and (
            not old
            or not old.get("acme")
            or not path.is_file()
            or path.read_text(encoding="utf8") != text
        ):
            raise ValueError(f"已有非本项目续期单元 {name}，停止")
        if SYSTEMD.exists():
            actual = rt.unit_property(name, "FragmentPath", False)
            if (actual and actual != str(path)) or rt.unit_property(
                name, "DropInPaths", False
            ):
                raise ValueError("存在其他来源的续期单元")


def timer(enabled, atomic):
    if enabled:
        for name, text in UNITS.items():
            atomic(rt.SYSTEM / name, text.encode(), 0o644)
        rt.run("systemctl", "daemon-reload")
        rt.run("systemctl", "enable", "--now", TIMER)
    else:
        if (rt.SYSTEM / TIMER).exists():
            rt.run("systemctl", "disable", "--now", TIMER)
        for name, text in UNITS.items():
            path = rt.SYSTEM / name
            if (
                path.is_file()
                and not path.is_symlink()
                and path.read_text(encoding="utf8") == text
            ):
                path.unlink()
        rt.run("systemctl", "daemon-reload")


def renew(plan, atomic, record, user):
    domain = plan["domain"]
    if not domain:
        raise ValueError("尚未启用 HTTPS")
    if plan.get("acme"):
        rt.run("certbot", "renew", "--non-interactive", "--cert-name", domain)
    rt.check_certificate(domain)
    digest = rt.digest(LIVE / domain / FILES[0])
    if digest == plan.get("certificate_sha"):
        print("证书未变化，无需重启")
        return
    if plan["mode"] == "compose":
        running = (
            "web"
            in rt.compose(rt.APP, "ps", "--status", "running", "--services").split()
        )
    else:
        running = (
            rt.unit_property(rt.PROJECT + ".service", "ActiveState", True) == "active"
        )
    updated = dict(plan)
    uid, gid = user(True)
    previous = {}
    if plan["mode"] == "compose":
        for name in FILES:
            path = rt.CONF / name
            rt.require_local(path)
            previous[path] = path.read_bytes()
    try:
        sync_files(updated, uid, gid, atomic)
        if running:
            rt.restart_service(plan, "nginx" if plan.get("proxy") == "nginx" else "web")
            verify_live(updated)
        record(updated)
    except (OSError, RuntimeError, subprocess.CalledProcessError, KeyboardInterrupt):
        for path, data in previous.items():
            atomic(path, data)
            secure_certificate_file(path, path.name)
        if previous and running:
            rt.restart_service(plan, "web")
        raise
    print("已应用新证书" if running else "证书已更新，网站保持停止")
