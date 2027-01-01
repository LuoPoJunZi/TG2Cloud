"""Media installer and local manager. No Bot or gateway imports."""

import argparse
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

if __package__:
    from .deploy import console, https, lifecycle
    from .deploy import runtime as rt
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from deploy import console, https, lifecycle
    from deploy import runtime as rt


def parse(argv):
    parser = argparse.ArgumentParser(description="TG2Cloud Media 独立管理")
    parser.add_argument(
        "action",
        choices=["install", "upgrade", "uninstall", "https", *console.OPERATIONS],
        nargs="?",
    )
    parser.add_argument("--mode", choices=["compose", "systemd"])
    parser.add_argument(
        "--binary", type=Path, help="本机架构的可信 Media 二进制，默认从源码编译"
    )
    parser.add_argument("--domain")
    parser.add_argument(
        "--auto-https", action="store_true", help="Certbot 自动签发及续期"
    )
    parser.add_argument("--webroot", help="现有 HTTP 站点的宿主机 Webroot")
    parser.add_argument("--port", type=int)
    parser.add_argument("--bot", action="store_true")
    parser.add_argument(
        "--check", action="store_true", help="只读预览，不安装或停止服务"
    )
    parser.add_argument(
        "--adopt", action="store_true", help="核对后接管第六阶段标准 systemd 布局"
    )
    parser.add_argument(
        "--yes", action="store_true", help="确认安装或升级，卸载仍需输入确认词"
    )
    args = parser.parse_args(argv)
    if args.action is None:
        if args.check or args.yes:
            parser.error("需要指定操作")
        if argv:
            parser.error("带参数时请指定操作")
        return args
    if args.webroot is not None and (not args.webroot or not args.auto_https):
        parser.error("--webroot 需要非空目录和 --auto-https")
    if args.auto_https and (args.action not in ("install", "https") or not args.domain):
        parser.error("--auto-https 需要安装或配置 HTTPS 时指定域名")
    if args.action == "https" and not args.domain:
        parser.error("请指定 --domain")
    if args.adopt and (args.action != "upgrade" or args.mode == "compose"):
        parser.error("仅支持接管旧版标准 systemd 部署")
    return args


def manage(args):
    if args.action in ("install", "upgrade") and not args.binary and (rt.ROOT / "media-release.json").is_file():
        args.binary = rt.ROOT / "media-server"
    if args.action in console.OPERATIONS:
        return console.operate(args.action, args.check)
    requested = {
        "project": rt.PROJECT,
        "mode": args.mode or "systemd",
        "domain": args.domain or "",
        "port": 443 if args.port is None else args.port,
        "proxy": "nginx" if args.domain else "",
        # New installs keep the Bot service dormant until the web wizard saves
        # credentials. Existing instances retain their recorded bot setting.
        "bot": args.bot or args.action == "install",
    }
    if args.auto_https:
        requested["acme"] = args.webroot or "standalone"
    old, plan = lifecycle.inspect(args.action, requested, args.adopt)
    if args.action == "https":
        plan.update(domain=requested["domain"], port=requested["port"], proxy="nginx")
        plan.pop("acme", None)
        if args.auto_https:
            plan["acme"] = requested["acme"]
    elif old and any(
        (getattr(args, k) is not None and getattr(args, k) != old[k])
        for k in ("mode", "domain", "port")
    ):
        raise ValueError("升级或恢复必须沿用原部署配置")
    if old and args.bot and not old["bot"]:
        raise ValueError("不能在升级中变更 Bot 配置")
    rt.names(plan)
    if args.action in ("install", "https"):
        https.check_ports(plan, old)
    if args.action == "https" and not plan.get("acme"):
        rt.check_certificate(plan["domain"])
    if args.action != "uninstall":
        https.preview(plan, old)
        console.preflight(plan, args.binary, args.action)
    print("TG2Cloud Media", plan["mode"], "·", args.action)
    print("程序", rt.APP, "配置", rt.CONF, "数据", rt.STATE)
    print(
        "网站",
        f"https://{plan['domain']}:{plan['port']}"
        if plan["domain"]
        else "http://127.0.0.1:17880",
    )
    print("Bot", "开启" if plan["bot"] else "关闭")
    if args.action == "uninstall":
        print("移除独立服务并备份程序。配置、媒体、数据库、Session 和系统用户保留。")
    elif old:
        print("沿用配置，切换期间 Media 会短暂停止。")
    if args.check:
        print("只读预览结束，未执行构建、停服或写入。")
        return
    if args.action == "uninstall":
        if console.ask("确认卸载请输入 TG2Cloud-Media: ").strip() != "TG2Cloud-Media":
            print("已取消")
            return
    elif not args.yes and console.ask("确认执行？[y/N] ").strip().lower() != "y":
        print("已取消")
        return
    if plan.get("acme") and args.action != "uninstall":
        https.obtain(plan)
    lifecycle.execute(args.action, old, plan, args.binary)
    if args.action == "uninstall":
        print("已卸载，重新执行 install 可恢复")
    else:
        print(
            "程序已部署。请打开网站的首次设置向导，在网页中设置管理员、Bot、监听账号和网盘。"
        )
        print("请独立验收公网访问、播放和 Bot 转存。")
        print("本地管理命令：tg2cloud-media")


def main():
    args = parse(sys.argv[1:])
    if not sys.platform.startswith("linux") or os.geteuid() != 0:
        raise SystemExit("请在 Linux 上用 sudo python3 -B media/install.py 执行")
    os.umask(0o077)
    if args.action:
        return dispatch(args)
    while True:
        action = console.menu()
        if not action:
            return
        try:
            if action == "back":
                continue
            options = (
                [action]
                if action == "upgrade" and console.installed_entry()
                else console.options(action)
            )
            if not options:
                continue
            args = parse(options)
            dispatch(args)
            if action in ("upgrade", "uninstall", "install", "https"):
                return
        except subprocess.CalledProcessError as exc:
            print(f"命令失败：{Path(exc.cmd[0]).name}，退出码 {exc.returncode}")
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            print(f"操作未完成：{exc}")


def dispatch(args):
    import fcntl

    if args.action == "upgrade" and console.installed_entry() and not args.check:
        return console.source_upgrade()
    if args.check:
        manage(args)
        return
    fd = os.open(
        "/run/tg2cloud-media-install.lock",
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
        0o600,
    )
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manage(args)
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        raise SystemExit(
            f"Media 命令失败：{Path(exc.cmd[0]).name}，退出码 {exc.returncode}，请核对服务状态"
        ) from None
    except (
        OSError,
        ValueError,
        sqlite3.Error,
        RuntimeError,
        EOFError,
        KeyboardInterrupt,
    ) as exc:
        raise SystemExit(f"Media 操作未完成：{exc}") from None
