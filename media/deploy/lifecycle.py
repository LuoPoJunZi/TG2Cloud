"""Stage first, then switch only the verified Media instance."""

import getpass
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from . import https, nginx
from . import runtime as rt

COMMAND = Path("/usr/local/bin/tg2cloud-media")
LAUNCH = b'#!/bin/sh\nexec /usr/bin/python3 -I -B /opt/tg2cloud-media/admin/install.py "$@"\n'


def check_command():
    rt.require_local(COMMAND)
    if COMMAND.exists() and (not COMMAND.is_file() or COMMAND.read_bytes() != LAUNCH):
        raise ValueError("已有其他同名管理命令，未覆盖")


def stage_manager(app):
    # Copy only the standard-library manager, never the checkout or user data.
    source = Path(__file__).resolve().parent
    admin = app / "admin"
    (admin / "deploy").mkdir(parents=True)
    shutil.copyfile(source.parent / "install.py", admin / "install.py")
    for name in ("compose", "prepare", "runtime", "lifecycle", "console", "https", "nginx"):
        shutil.copyfile(source / (name + ".py"), admin / "deploy" / (name + ".py"))
    snapshot_file = rt.ROOT / "security/snapshot.json"
    if not (app / "snapshot.json").exists() and snapshot_file.is_file():
        shutil.copyfile(snapshot_file, app / "snapshot.json")
        (app / "snapshot.json").chmod(0o644)


def atomic(path, content, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    Path(f.name).chmod(mode)
    os.replace(f.name, path)


def record(plan):
    atomic(rt.CONF / "instance.json", json.dumps(plan, sort_keys=True).encode())


def inspect(action, requested, adopt=False):
    marker = rt.CONF / "instance.json"
    for p in (rt.APP, rt.STATE, rt.CONF, rt.SYSTEM, marker):
        rt.require_local(p)
    installed = rt.APP.exists()
    if marker.exists():
        old = json.loads(marker.read_text(encoding="utf8"))
        if (
            not isinstance(old, dict)
            or old.get("project") != rt.PROJECT
            or not isinstance(old.get("bot"), bool)
            or type(old.get("port")) is not int
            or not isinstance(old.get("domain"), str)
            or old.get("installed") is not installed
            or old.get("mode") not in ("systemd", "compose")
            or ("proxy" in old and old.get("proxy") not in ("", "nginx", "direct"))
        ):
            raise ValueError("安装记录与实际目录不一致，请先人工核对")
    elif adopt and action == "upgrade" and installed and requested["mode"] == "systemd":
        old = {**requested, "installed": True}
        if not (rt.APP / "media-server").is_file():
            raise ValueError("缺少旧 Media 程序")
    elif any(p.exists() for p in (rt.APP, rt.CONF, rt.STATE)):
        raise ValueError("存在未托管目录，未自动接管")
    else:
        old = None
    if (action == "install") == installed:
        raise ValueError("已安装请使用 upgrade，未安装请使用 install")
    if old:
        for p in (rt.CONF, rt.STATE):
            if not p.is_dir():
                raise ValueError("原配置或数据目录不完整")
        for p in (rt.CONF, rt.APP, marker):
            if p.exists():
                owner, mode = rt.owner_mode(p)
                if owner or mode & 0o022:
                    raise ValueError("程序或配置目录需由 root 控制")
        required = ["site.env"]
        if old["bot"]:
            required.append("bot.env")
        if old.get("domain") and old.get("proxy") == "nginx":
            required.append("nginx.conf")
        for name in required:
            p = rt.CONF / name
            rt.require_local(p)
            if not p.is_file() or p.stat().st_nlink != 1:
                raise ValueError("原配置不完整")
            owner, mode = rt.owner_mode(p)
            if owner or mode & 0o077:
                raise ValueError("配置文件必须由 root 独占")
        if old["bot"]:
            for sub in ("bot", "bot/downloads", "bot/data"):
                rt.require_local(rt.STATE / sub)
        if installed and old["mode"] == "compose":
            path = rt.APP / "compose.yaml"
            rt.require_local(path)
            if not path.is_file() or rt.digest(path) != old.get("compose_sha"):
                raise ValueError("Compose 定义发生变化，不覆盖")
    plan = dict(old or requested)
    if plan.get("domain"):
        plan.setdefault("proxy", "nginx")
    else:
        plan["proxy"] = ""
    rt.names(plan)
    if (
        old
        and "acme" in old
        and (not old["domain"] or not isinstance(old["acme"], str) or not old["acme"])
    ):
        raise ValueError("自动证书配置不完整")
    if action in ("install", "upgrade") and not plan.get("acme"):
        rt.check_certificate(plan["domain"])
    if action in ("install", "upgrade", "uninstall", "https"):
        check_command()
        if plan.get("acme") or requested.get("acme"):
            https.check_timer(old)
    rt.check_units(plan, installed)
    rt.check_project(plan, installed)
    return old, plan


def user(existing):
    import pwd

    try:
        entry = pwd.getpwnam(rt.USER)
    except KeyError:
        if existing:
            raise ValueError("Media 专用用户不存在") from None
        rt.run(
            "useradd",
            "--system",
            "--user-group",
            "--home-dir",
            rt.STATE,
            "--shell",
            "/usr/sbin/nologin",
            rt.USER,
        )
        entry = pwd.getpwnam(rt.USER)
    if (
        not entry.pw_uid
        or not entry.pw_gid
        or entry.pw_dir != str(rt.STATE)
        or not entry.pw_shell.endswith("/nologin")
    ):
        raise ValueError("专用用户身份不匹配")
    if existing and entry.pw_uid != rt.STATE.stat().st_uid:
        raise ValueError("数据目录归属不匹配")
    return entry.pw_uid, entry.pw_gid


def credentials():
    if not os.isatty(0):
        raise ValueError("首次启用 Bot 请在交互终端填写信息")
    result = {}
    for name, label, pattern in (
        ("API_ID", "Telegram API ID", r"[1-9][0-9]*"),
        ("API_HASH", "API Hash", r"[a-zA-Z0-9]+"),
        ("BOT_TOKEN", "Bot Token", r"[0-9]+:[a-zA-Z0-9_-]+"),
        ("ADMIN_ID", "管理员数字 ID", r"[1-9][0-9]*"),
    ):
        value = getpass.getpass(label + "（隐藏输入）: ").strip()
        if not re.fullmatch(pattern, value):
            raise ValueError(f"{label} 格式无效")
        result["TG2CLOUD_MEDIA_" + name] = value
    return result


def install_config(bundle, plan, values, uid, gid):
    rt.CONF.mkdir(mode=0o700)
    rt.STATE.mkdir(mode=0o700)
    os.chown(rt.STATE, uid, gid)
    if plan["bot"]:
        text = (bundle / "bot.env").read_text(encoding="utf8")
        for key, value in values.items():
            text = text.replace(key + "=\n", key + "=" + value + "\n")
        atomic(rt.CONF / "bot.env", text.encode())
        for p in (rt.STATE / "bot", rt.STATE / "bot/downloads"):
            p.mkdir(mode=0o700)
            os.chown(p, uid, gid)
    atomic(rt.CONF / "site.env", (bundle / "site.env").read_bytes())
    if plan.get("proxy") == "nginx":
        source = bundle / "nginx.conf"
        if not source.is_file():
            raise ValueError("缺少 Media Nginx 配置")
        atomic(rt.CONF / "nginx.conf", source.read_bytes(), 0o644)
    record({**plan, "installed": False})


def snapshot(folder, plan):
    for name in (
        "site.env",
        "bot.env",
        "instance.json",
        "fullchain.pem",
        "privkey.pem",
        "nginx.conf",
    ):
        src = rt.CONF / name
        rt.require_local(src)
        if src.is_file():
            shutil.copyfile(src, folder / name)
    for relative in (
        "tg2cloud-media-v1/media.db",
        "bot/data/tg2cloud.db",
        "bot/data/tg115.db",
        "bot/data/bot.session",
        "bot/data/listener/personal.session",
    ):
        src = rt.STATE / relative
        rt.require_local(src)
        for suffix in ("-wal", "-shm", "-journal"):
            side = Path(str(src) + suffix)
            rt.require_local(side)
            if side.exists() and (
                not src.exists() or not side.is_file() or side.stat().st_nlink != 1
            ):
                raise ValueError("SQLite 旁文件不安全或主文件缺失")
        if not src.exists():
            continue
        if not src.is_file() or src.stat().st_nlink != 1:
            raise ValueError("数据库或 Session 不是独立文件")
        dst = folder / relative
        dst.parent.mkdir(parents=True, exist_ok=True)
        with (
            closing(sqlite3.connect(src.as_uri() + "?mode=ro", uri=True)) as db,
            closing(sqlite3.connect(dst)) as out,
        ):
            db.backup(out)
            if out.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError("数据库备份校验失败")
    (folder / "previous.json").write_text(json.dumps(plan), encoding="utf8")


def write_units(plan):
    if plan["mode"] == "systemd":
        for name, text in rt.names(plan).items():
            atomic(rt.SYSTEM / name, text.encode(), 0o644)


def clear_units(plan):
    if plan["mode"] == "systemd":
        for name, text in rt.names(plan).items():
            path = rt.SYSTEM / name
            if (
                path.is_file()
                and not path.is_symlink()
                and path.read_text(encoding="utf8") == text
            ):
                path.unlink()
        rt.run("systemctl", "daemon-reload")


def switch(old, plan, app, uid, gid):
    # Backups stay on the same filesystem as APP. Never move the video library.
    previous = bool(old and old["installed"])
    backup = Path(tempfile.mkdtemp(prefix=".tg2cloud-media-backup-", dir=rt.APP.parent))
    print("本地回退目录", backup)
    activated = False
    switched = False
    started = False
    generated_proxy_config = False
    had_command = COMMAND.exists()
    timer_changed = False
    try:
        if previous:
            rt.deactivate(old)
            snapshot(backup, old)
            rt.APP.rename(backup / "program")
            switched = True
        if app is None:
            clear_units(old)
            if old.get("acme"):
                timer_changed = True
                https.timer(False, atomic)
            if had_command:
                COMMAND.unlink()
            record({**old, "installed": False})
            return
        app.rename(rt.APP)
        activated = True
        if plan["domain"]:
            if plan.get("proxy") == "nginx":
                atomic(rt.CONF / "nginx.conf", nginx.render(plan["domain"], plan["port"]).encode(), 0o644)
                generated_proxy_config = True
            https.sync_files(plan, uid, gid, atomic)
        write_units(plan)
        started = True
        rt.activate(plan)
        if plan["domain"]:
            https.verify_live(plan)
        if not had_command:
            COMMAND.parent.mkdir(mode=0o755, exist_ok=True)
            atomic(COMMAND, LAUNCH, 0o755)
        if plan.get("acme") or (old and old.get("acme")):
            timer_changed = True
            https.timer(bool(plan.get("acme")), atomic)
        record({**plan, "installed": True})
    except (Exception, KeyboardInterrupt):
        if activated:
            if started:
                rt.deactivate(plan)
            clear_units(plan)
            rt.APP.rename(backup / "failed-program")
        if generated_proxy_config and not (backup / "nginx.conf").exists():
            path = rt.CONF / "nginx.conf"
            if path.is_file():
                path.unlink()
        if previous:
            if (backup / "program").exists():
                (backup / "program").rename(rt.APP)
            for name in ("fullchain.pem", "privkey.pem", "nginx.conf"):
                if switched and (backup / name).exists():
                    atomic(rt.CONF / name, (backup / name).read_bytes())
                    if name != "nginx.conf":
                        https.secure_certificate_file(rt.CONF / name, name)
            write_units(old)
            rt.activate(old)
            record(old)
            print("已恢复原程序和服务，未覆盖业务数据")
        # A second timer failure must never block rollback of the actual site.
        if not had_command and COMMAND.is_file() and COMMAND.read_bytes() == LAUNCH:
            COMMAND.unlink()
        elif had_command and not COMMAND.exists():
            atomic(COMMAND, LAUNCH, 0o755)
        if timer_changed:
            https.timer(bool(previous and old.get("acme")), atomic)
        raise


def execute(action, old, plan, binary, *, password=None):
    # New Media installs intentionally leave Bot fields empty. The website
    # setup wizard writes the private Bot config after the services start.
    # Existing instances retain their env files and never re-enter this path.
    values = {}
    uid, gid = user(old is not None)
    if action == "uninstall":
        switch(old, plan, None, uid, gid)
        return
    with tempfile.TemporaryDirectory(dir=rt.APP.parent, prefix=".media-stage-") as tmp:
        if action == "https":
            app = Path(tmp) / "app"
            shutil.copytree(
                rt.APP,
                app,
                symlinks=True,
                ignore=lambda folder, names: (
                    ["admin"] if Path(folder) == rt.APP else []
                ),
            )
            if plan["mode"] == "compose":
                project = rt.definition(
                    plan["domain"],
                    plan["port"],
                    plan["bot"],
                    uid,
                    gid,
                    plan["tag"],
                    rt.ETC,
                    rt.DATA,
                )
                (app / "compose.yaml").write_text(
                    json.dumps(project, indent=2) + "\n", encoding="utf8"
                )
                plan["compose_sha"] = rt.digest(app / "compose.yaml")
        else:
            plan["tag"] = secrets.token_hex(10)
            app, bundle = rt.stage(Path(tmp), plan, binary, uid, gid)
        stage_manager(app)
        if old is None:
            if password:
                site = bundle / "site.env"
                lines = site.read_text(encoding="utf8").splitlines()
                lines[0] = "TG2CLOUD_MEDIA_PASSWORD=" + password
                atomic(site, ("\n".join(lines) + "\n").encode())
            install_config(bundle, plan, values, uid, gid)
        if plan["mode"] == "compose":
            rt.compose(app, "config", "--quiet")
        switch(old, plan, app, uid, gid)
