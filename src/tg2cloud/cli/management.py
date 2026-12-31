"""Offline, single-Edition maintenance UI built on the existing safety boundaries."""
from __future__ import annotations

import argparse
import json
import shlex
import sqlite3
import subprocess  # nosec B404 - launches the verified Media installer with a fixed interpreter
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

from tg2cloud.cli import pages, terminal
from tg2cloud.cli.presentation import (
    SEPARATOR,
    InstallerLog,
    management_menu,
    numbered_menu,
    page_heading,
    terminal_output,
)
from tg2cloud.deployment import architecture, instances, preflight, runtime, uninstall
from tg2cloud.deployment.host import LocalSession, SafeLog, edition_lock
from tg2cloud.deployment.profiles import PRODUCTS
from tg2cloud.deployment.proxy import lan
from tg2cloud.deployment.proxy.certificates import parse_certificate_enddate
from tg2cloud.deployment.proxy.manager import (
    DomainProxyManager,
    validate_domain,
    validate_email,
)

MENU_ITEMS = (
    (1, "安装与升级"), (2, "查看运行状态"), (3, "查看运行日志"),
    (4, "服务启停管理"), (5, "Bot 用户管理"), (6, "频道监听管理"),
    (7, "文件分类设置"), (8, "异常通知设置"), (9, "失败保留管理"),
    (10, "WebDAV 凭据"), (11, "外部 WebDAV"), (12, "域名证书管理"),
    (13, "转存就绪检查"), (14, "WebDAV 验收"), (15, "故障诊断报告"),
    (16, "数据备份管理"), (17, "切换存储网关"), (99, "卸载当前实例"), (0, "退出"),
)
MENU = management_menu(MENU_ITEMS)
MENU_ACTIONS = tuple(str(number) for number, _ in MENU_ITEMS)


def choose(ui, prompt: str, values: tuple[str, ...], default: str = "") -> str:
    def validate(value):
        if value not in values:
            raise ValueError("请选择菜单中的序号")
        return value
    return ui.ask(prompt, default=default, validate=validate)


def launch_media(source, argv):
    import json
    import platform
    import tempfile

    from tg2cloud.deployment import releases

    marker = source / ".bootstrap-release.json"
    with tempfile.TemporaryDirectory(prefix="tg2cloud-media-release-") as work:
        if marker.is_file() and not marker.is_symlink():
            info = json.loads(marker.read_bytes())
            if argv[:1] == ["--release"]:
                if argv[1:2] != [info.get("tag")]:
                    raise ValueError("Media 仅支持当前正式稳定版")
                argv = argv[2:]
            source = releases.media_package(Path(work), info, releases.ReleaseClient(), platform.machine())
        entry = source / "media/install.py"
        if not entry.is_file() or entry.resolve() != entry:
            raise ValueError("此安装包不含 Media，请使用完整可信源码或正式 Media 安装包。")
        return subprocess.run(  # nosec B603 - fixed absolute entry, argv list, and no shell
            [sys.executable, "-I", "-B", str(entry), *argv], check=False
        ).returncode


def select_gateway(session, ui, log, *, auto=False, title="本地管理", default="1", media=False):
    """Probe identities without adopting independent Compose projects."""
    architecture.check_environment()
    if session.run("command -v docker >/dev/null 2>&1", timeout=10)[0] == 0:
        uninstall.validate_environment(session)
    inventory = instances.docker_inventory(session)
    labels, installed = [], []
    for index, product in enumerate(PRODUCTS.values(), 1):
        try:
            found = instances.discover(product, inventory, session, log)
            state = "已安装 · v" + found.version if found.present else "未安装"
            if found.present:
                installed.append(product.key)
        except (OSError, ValueError, RuntimeError) as exc:
            state = "独立 Compose" if "独立 Docker Compose" in str(exc) else "待核对"
        labels.append((index, f"{product.display_name:<14} {state}"))
    if auto and len(installed) == 1:
        return installed[0]
    if not installed and title == "本地管理":
        title = "安装向导"
    if media:
        labels.append((3, "Media          私人影视库"))
    log(f"\n── TG2Cloud {title} ──\n\n" + numbered_menu(labels) + "\n\n0. 退出")
    choice = choose(ui, "选择产品" if media else "选择网关", ("1", "2", "3", "0") if media else ("1", "2", "0"), default)
    if media and choice == "3":
        return "media"
    return None if choice == "0" else tuple(PRODUCTS)[int(choice) - 1]


class Management:
    menu_items = MENU_ITEMS
    compose = False

    def __init__(self, product, session, log, ui, install_dir=None, *, mode_hint=None):
        self.product, self.session, self.log, self.ui = product, session, log, ui
        self.install_dir = install_dir
        self.mode_hint = mode_hint
        self.additional_handlers = {}

    def external_webdav(self, instance):
        from tg2cloud.addons.external_webdav.entry import open_menu
        open_menu(self.recheck(instance), self.ui, self.log)

    def listening(self, instance):
        from tg2cloud.deployment.listening import manage
        manage(self, self.recheck(instance))

    def discover(self):
        architecture.check_environment()
        code, _ = self.session.run("command -v docker >/dev/null 2>&1", timeout=10)
        if code == 0:
            uninstall.validate_environment(self.session)
        inventory = instances.docker_inventory(self.session)
        return instances.discover(self.product, inventory, self.session, self.log, install_dir=self.install_dir)

    def recheck(self, previous):
        current = self.discover()
        if (current.present != previous.present or current.raw_config != previous.raw_config
                or current.directory != previous.directory or current.version != previous.version
                or current.gateway_image != previous.gateway_image):
            raise ValueError("确认之后实例发生变化，请重新选择操作")
        return current

    def mode(self, instance):
        saved = lan.load_state(self.product)
        if saved:
            if instance.directory != Path(saved["install_dir"]):
                raise ValueError("内网模式记录与实例目录不一致")
            lan.reject_https_route(self.product)
        return saved

    def proxy(self):
        manager = DomainProxyManager(
            self.session, self.product, {"vps_host": "127.0.0.1"}, self.log,
            confirm_public_ipv4=lambda domain, environment: terminal.confirm_nat_public_ipv4(self.ui, domain, environment, self.log),
        )
        manager.prepare()
        return manager

    def checked_run(self, command: str, *, timeout=60):
        code, output = self.session.run(command, stream=self.log, timeout=timeout)
        if code:
            raise RuntimeError("操作未成功，请检查上方脱敏结果；不会自动重复执行")
        return output

    def heading(self, title, instance):
        self.log(page_heading(title, self.product, instance.version))

    def return_to_main(self):
        self.log("\n" + numbered_menu(((0, "返回主菜单"),)))
        choose(self.ui, "选择操作", ("0",), "0")

    def read_page(self, instance, operation, refresh):
        """Refresh stays on the same page and re-discovers the selected instance."""
        while True:
            try:
                operation(instance)
            except (ValueError, RuntimeError, TimeoutError, OSError) as exc:
                self.log("检查未完成：" + str(exc) + "；不标记为通过。")
            options = [(1, refresh), (2, "查看详细信息")]
            if operation == self.readiness:
                options.append((3, "WebDAV 验收"))
            options.append((0, "返回主菜单"))
            self.log("\n" + SEPARATOR + "\n" + numbered_menu(options))
            choice = choose(self.ui, "选择操作", tuple(str(n) for n, _ in options), "0")
            if choice == "0":
                return
            if choice == "2":
                self.heading("转存详细信息", instance)
                from tg2cloud.deployment.readiness import check
                check(instance, self.session, self.log)
                self.return_to_main()
                return
            if choice == "3":
                pages.verify(self, instance)
                return
            instance = self.discover()
            if not instance.present:
                self.log("当前实例已不可用，返回主菜单；不会自动安装或重建。")
                return

    def container_states(self):
        states = {"running": "运行中", "exited": "已停止", "restarting": "重启中", "created": "尚未启动",
                  "paused": "已暂停", "dead": "异常退出", "removing": "正在移除"}
        health = {"healthy": "通过（容器检查）", "unhealthy": "未通过", "starting": "检查中", "none": "未配置容器检查"}
        result = {}
        for key, name in (("bot", self.product.bot_container), ("gateway", self.product.storage_container)):
            try:
                code, output = self.session.run("docker inspect --format " + shlex.quote(
                    '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}')
                    + " " + shlex.quote(name), timeout=15)
                fields = output.strip().split()
                valid = not code and len(fields) == 2 and fields[0] in states and fields[1] in health
                result[key] = (states[fields[0]], health[fields[1]] if fields[0] == "running"
                               else "未检查（容器未运行）") if valid else ("未核实", "未核实")
            except (OSError, RuntimeError, TimeoutError):
                result[key] = ("未核实", "未核实")
        return result

    def show_containers(self):
        states = self.container_states()
        self.log("\n── 服务状态 ──\nBot 状态：" + states["bot"][0] + "\nBot 健康：" + states["bot"][1]
                 + "\n网关状态：" + states["gateway"][0])

    def show_proxy_report(self, report):
        values = {"healthy": "本机通过", "not_configured": "未配置", "running_error": "未通过",
                  "certificate_error": "证书检查未通过", "nat_pending": "公网 IP 待确认"}
        self.log("\n── 连接状态 ──\n访问模式：HTTPS\n管理地址：" + ("https://" + report.domain if isinstance(report.domain, str) and report.domain else "未配置")
                 + "\n入口检查：" + values.get(report.state, "未核实"))
        if report.state == "nat_pending":
            self.log("请在「域名证书管理 → 检查 HTTPS」核对公网 IP，当前尚未完成 HTTPS 检查。")
            return
        markers = dict(report.markers) if isinstance(report.markers, (tuple, list)) else {}
        if markers.get("PROXY_CERT_END"):
            try:
                expiry, days = parse_certificate_enddate(markers["PROXY_CERT_END"])
                self.log("证书到期：" + expiry + (f"（剩余 {days} 天）" if days >= 0 else "（已到期）"))
            except (ValueError, TypeError):
                self.log("证书到期：未核实")
        attempt = markers.get("PROXY_RENEW_ATTEMPT", "")
        try:
            checked = datetime.fromtimestamp(int(attempt), timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC") if str(attempt).isdigit() else "尚无记录"
        except (ValueError, OverflowError, OSError):
            checked = "记录无法识别"
        renewal = {"OK": "通过", "FAILED": "未通过"}.get(markers.get("PROXY_RENEW_RESULT"), "未核实")
        self.log("续期检查：" + checked + "（" + renewal + "）")
        if isinstance(report.statuses, (tuple, list)):
            failed = [title for title, value in report.statuses if value != "通过"]
            if failed:
                self.log("\n未通过项目：\n" + "\n".join(failed))
        if isinstance(report.warnings, (tuple, list)):
            for warning in report.warnings:
                self.log("提醒：" + warning)
        self.log("本机检查不代表外网可达；续期检查不代表实际续签。")

    def status(self, instance, *, title="查看运行状态"):
        self.heading(title, instance)
        self.log("正在检查容器与管理入口，请稍候……")
        self.show_containers()
        pages.overview(self, instance)
        saved = self.mode(instance)
        if saved:
            inventory = instances.docker_inventory(self.session)
            entry = lan.inspect_lan(self.product, self.session, inventory)
            if not entry or not entry.get("running"):
                raise RuntimeError("内网管理入口未运行")
            lan.check_entry(self.product, saved["bind_ip"])
            self.log(f"访问模式：内网 HTTP\n管理地址：http://{saved['bind_ip']}:{self.product.management_port}\n入口检查：本机通过")
            self.log("证书：不适用；局域网访问仍需另一设备验证。")
        else:
            report = self.proxy().status()
            if report.domain:
                pages.proxy_services(self, instance)
            self.show_proxy_report(report)

    def logs(self, instance, *, targets=None, limit=100, errors=False):
        if targets is None:
            self.heading("查看运行日志", instance)
            targets = (("Bot", self.product.bot_container), (self.product.display_name, self.product.storage_container))
        if limit not in (50, 100, 200):
            raise ValueError("不支持的日志行数")
        self.log(f"最近 30 分钟，每个服务最多 {limit} 行；脱敏快照，不持续刷新。" + ("仅查看异常" if errors else ""))
        for label, name in targets:
            self.log("\n── " + label + " 日志 ──\n")
            try:
                code, output = self.session.run(f"docker logs --since 30m --tail {limit} " + shlex.quote(name), timeout=30)
                if code:
                    self.log(label + " 日志读取失败；其他服务日志继续显示。")
                else:
                    rows = [pages.plain_text(line) for line in output.splitlines() if not errors or pages.ALERT.search(line)]
                    self.log("\n".join(rows) or ("未发现匹配的异常日志。" if errors else "最近 30 分钟暂无日志。"))
            except (OSError, RuntimeError):
                self.log(label + " 日志读取失败；其他服务日志继续显示。")

    def readiness(self, instance):
        from tg2cloud.deployment.readiness import check
        self.heading("转存就绪检查", instance)
        self.log("正在读取最近观察，不追加 Telegram／WebDAV 请求……")
        check(instance, self.session, self.log, compact=True)

    def service_command(self, index):
        name = self.product.bot_container if index < 3 else self.product.storage_container
        return "docker " + ("start", "stop", "restart")[index % 3] + " " + shlex.quote(name)

    def control(self, instance):
        from tg2cloud.deployment.feature_settings import request
        self.heading("服务启停管理", instance)
        self.show_containers()
        if instance.running and instance.config.get("ALLOWED_USER_ID"):
            try:
                paused = request(self, instance, "queue-read")["queue"]["paused"]
                self.log("任务调度：" + ("暂停" if paused is True else "正常" if paused is False else "未知"))
            except (ValueError, RuntimeError, OSError, KeyError, TypeError):
                self.log("任务调度：未知")
        self.log("\n── Bot 服务 ──\n" + numbered_menu(((1, "启动 Bot"), (2, "停止 Bot"), (3, "重启 Bot")))
                 + "\n\n── 存储网关 ──\n" + numbered_menu(((4, "启动存储网关"), (5, "停止存储网关"), (6, "重启存储网关")))
                 + "\n\n── 任务调度 ──\n" + numbered_menu(((7, "暂停任务调度"), (8, "恢复任务调度"), (0, "返回主菜单"))))
        action = choose(self.ui, "选择操作", tuple(str(n) for n in range(9)), "0")
        if action == "0":
            return False
        index = int(action) - 1
        label = ("启动", "停止", "重启")[index % 3] + (" Bot" if index < 3 else "存储网关")
        prompt = {
            "1": "确认启动 Bot？",
            "4": "确认启动存储网关？",
            "7": "确认暂停新任务调度？活动传输将继续",
            "8": "确认恢复新任务调度",
        }.get(action, f"确认{label}？进行中的任务或外部访问可能中断")
        if not self.ui.confirm(prompt):
            return False
        with edition_lock(Path("/opt/tg2cloud-cli-locks") / (self.product.key + ".lock")):
            current = self.recheck(instance)
            if action in {"7", "8"}:
                if not current.running:
                    raise ValueError("请先启动 Bot；不直接修改离线数据库")
                value = request(self, current, "queue-pause" if action == "7" else "queue-resume").get("queue", {})
                if value.get("paused") is not (action == "7") or type(value.get("active")) is not int:
                    raise ValueError("调度控制协议无法核实；请核对 Bot 版本和当前状态")
                self.log("已暂停新任务，活动任务将继续完成。" if value["paused"] else "已恢复调度；仍须满足资源与目的端检查。")
            else:
                self.checked_run(self.service_command(index), timeout=90)
                self.log("容器操作已完成；健康状态请另选“查看运行状态”。")
        return True

    def verify(self, instance):
        self.heading("WebDAV 验收", instance)
        self.log("验收将创建并清理随机测试文件；不删除已有文件，大小复验不等于云盘官方最终入库。")
        if not instance.running:
            raise ValueError("Bot 未运行，请先启动后验收")
        if not self.ui.confirm("运行 WebDAV 写入验收？仅创建并清理随机测试文件，请先配置云挂载与专用账号"):
            return False
        self.log("\n正在执行 WebDAV 验收……")
        with edition_lock(Path("/opt/tg2cloud-cli-locks") / (self.product.key + ".lock")):
            self.recheck(instance)
            code, output = self.session.run("docker exec " + shlex.quote(self.product.bot_container) + " python -m app.verify_destination", timeout=600)
            pages.verification_summary(self.log, output)
            if code:
                raise RuntimeError("验收失败，请核对网关、权限和上方结果")
            if "TG2CLOUD_DESTINATION=OK" not in output.splitlines():
                raise RuntimeError("验收缺少完整成功标记；不自动重试或修改凭据")
        self.log("\n── 验收结果 ──\nWebDAV 写入与远端大小复验通过；云盘官方端最终完成仍需自行确认。")
        return output

    def upgrade(self, instance, *, tag=None):
        self.heading("安装与升级", instance)
        saved = self.mode(instance)
        if not instance.present:
            if self.mode_hint:
                use_lan = self.mode_hint == "lan"
            else:
                self.log(numbered_menu(((1, "公网 VPS（HTTPS 域名）"), (2, "可信内网（HTTP 地址）"), (0, "返回"))))
                selected = choose(self.ui, "安装模式", ("0", "1", "2"), "1")
                if selected == "0":
                    return
                use_lan = selected == "2"
        else:
            use_lan = bool(saved)
        arguments = ["--edition", self.product.key]
        if tag:
            arguments.extend(["--release", tag])
        if use_lan:
            if instance.directory != Path(self.product.install_dir):
                raise ValueError("内网安装仅支持标准实例目录，不隐式搬迁")
            result = lan.main(arguments, friendly=True)
        else:
            from tg2cloud.cli import vps
            result = vps.main([*arguments, "--install-dir", str(instance.directory)], friendly=True)
        if result:
            raise RuntimeError("安装/升级未完成，请核对结果后重试")

    def entry(self, instance):
        if self.mode(instance):
            while True:
                self.status(instance, title="内网访问管理")
                self.log("当前是内网 HTTP 模式，不申请证书或隐式切换为公网模式。")
                if pages.menu(self, [(1, "重新检查")]) == "0":
                    return False
                instance = self.recheck(instance)
        self.heading("域名证书管理", instance)
        external_cert = pages.proxy_summary(self)
        self.log("只管理入口，不升级或重启 Bot／网关。\n\n" + numbered_menu((
            (1, "检查 HTTPS"), (2, "修复 HTTPS"), *(() if external_cert else ((3, "证书续期演练"),)), (0, "返回主菜单"))))
        action = choose(self.ui, "选择操作", ("0", "1", "2") if external_cert else ("0", "1", "2", "3"), "0")
        if action == "0":
            return False
        if action == "1":
            self.log("正在检查 HTTPS，请稍候……")
            self.show_proxy_report(self.proxy().status(interactive=True))
        elif action == "2":
            manager = self.proxy()
            state = manager.read_state()
            route = state["domains"].get(self.product.key, {})
            domain = route.get("domain") or self.ui.ask("管理页域名（A/AAAA 直指本机；Cloudflare 仅 DNS）", validate=validate_domain)
            email = route.get("email", "") or self.ui.ask("Let's Encrypt 邮箱（可留空）", validate=validate_email)
            from .proxy import select_entry
            select_entry(manager, self.ui, domain)
            detection = manager.detect(domain)
            if detection.state != "detected":
                raise ValueError(detection.message)
            self.log(detection.message)
            if not self.ui.confirm("仅配置/修复 " + domain + " 的 HTTPS？可能短暂中断共享管理入口，不升级或重启 Bot/网关"):
                return False
            with edition_lock(Path("/opt/tg2cloud-cli-locks") / (self.product.key + ".lock")):
                self.recheck(instance)
                if manager.read_state() != state:
                    raise ValueError("预览后代理状态发生变化，请重新检测")
                report = manager.configure(domain, email)
                self.log(report.message)
                if report.state != "healthy":
                    raise RuntimeError("HTTPS 修复尚未通过，请核对状态")
        elif action == "3":
            self.log("续期演练使用 ACME 测试流程，不代表正式证书已经续签。")
            if not self.ui.confirm("确认执行续期 dry-run？需要外网和 ACME，不替换正式证书"):
                return False
            with edition_lock(Path("/opt/tg2cloud-cli-locks") / (self.product.key + ".lock")):
                self.recheck(instance)
                self.log(self.proxy().maintenance("renew_dry_run"))
        return True

    def backups(self, instance):
        self.heading("数据备份管理", instance)
        self.log("实例备份\n" + numbered_menu(((1, "查看历史备份"), (2, "创建实例快照"), (3, "校验实例快照")))
                 + "\n\n共享代理\n" + numbered_menu(((4, "创建代理备份"), (5, "查看代理备份"),
                    (6, "校验代理备份"), (7, "清理代理备份"), (0, "返回主菜单")))
                 + "\n不提供覆盖运行数据的一键恢复；实例快照不包含下载文件和共享 HTTPS。")
        selected = choose(self.ui, "选择操作", ("0", "1", "2", "3", "4", "5", "6", "7"), "0")
        if selected == "0":
            return False
        # Only presentation numbering changes; retain the established execution
        # branches, locks, identity checks and destructive-operation confirmations.
        action = {"1": "1", "2": "6", "3": "7", "4": "2", "5": "3", "6": "4", "7": "5"}[selected]
        if action == "1":
            root = Path(self.product.backup_dir)
            pattern = uninstall.backup_targets((self.product.key,), {}, False)[root]
            identity = uninstall.backup_identity(root, pattern)
            for item in identity[-1] if identity else ():
                self.log(item[0] + f"（{item[3]} 字节，尚未校验内容）")
            if not identity or not identity[-1]:
                self.log("没有受管实例历史备份。")
            return True
        if action in {"6", "7"}:
            from tg2cloud.deployment import backup
            from tg2cloud.persistence import bundle
            parent = Path(self.ui.ask("私密备份目录", default="/opt/tg2cloud-snapshots/" + self.product.key))
            backup.output_directory(parent, instance)
            if action == "6":
                self.log("备份配置、业务数据库、Session 和网关配置；不备份云端、downloads、日志、共享代理或附加功能状态。请另存这些资料；导出目录在默认卸载清理范围之外。")
                if not self.ui.confirm("确认短暂停止所选 Bot 与网关创建快照？会暂时中断该网关的管理和外部 WebDAV 读取；不停止其他 Edition"):
                    return False
                with edition_lock(Path("/opt/tg2cloud-cli-locks") / (self.product.key + ".lock")):
                    current = self.recheck(instance)
                    archive = backup.create(current, self.session, parent)
                self.log("实例快照已核验：" + str(archive) + "；原服务已恢复运行状态，仍需检查业务就绪。含敏感信息，请私密离机保存。")
            else:
                archive = Path(self.ui.ask("实例快照归档绝对路径"))
                runtime.safe_path(archive, private=True)
                runtime.safe_path(parent, private=True)
                if not self.ui.confirm("确认在上述私密目录隔离解包并检查？不覆盖运行数据，不启动第二个 Bot"):
                    return False
                result = bundle.preflight(archive, parent, self.product.key, instance.version)
                self.log(f"实例快照结构／数据库预检通过：{result['files']} 文件；不代表运行恢复或全部网关授权已验收。")
            return True
        with edition_lock(Path("/opt/tg2cloud-cli-locks") / (self.product.key + ".lock")):
            self.recheck(instance)
            manager = self.proxy()
            if manager.external_entry() and action in {"3", "5"}:
                self.log("外部模式备份位于 /opt/tg2cloud-proxy/external-backups，仅含元数据与专属站点；不运行独立代理的整目录清理。可选创建或隔离核验，旧备份需人工保管。")
                return True
            if action == "3":
                for item in manager.manage_backups("list")["items"]:
                    self.log(f"{item['name']}（{item['size_bytes']} 字节，完整性 {item['integrity']}）")
            elif action in {"2", "4"}:
                if self.ui.confirm("确认在 VPS 私密目录备份/校验？含证书私钥，不要公开上传；不会覆盖运行数据"):
                    self.log(manager.maintenance("backup" if action == "2" else "drill"))
            else:
                plan = manager.manage_backups("prune-preview", keep=5)["plan"]
                for item in plan["remove"]:
                    self.log("将删除：" + item["name"])
                if plan["remove"] and self.ui.confirm("确认仅删除上述代理备份？保留最近 5 份有效备份；删除不可撤销"):
                    manager.manage_backups("prune", keep=5, plan=plan["plan_id"])
                    self.log("已按复核后的计划清理旧代理备份。")
                elif not plan["remove"]:
                    self.log("没有需要清理的代理备份。")
        return True

    def remove(self, instance):
        self.heading("卸载当前实例", instance)
        if instance.directory != Path(self.product.install_dir):
            raise ValueError("现有卸载器只支持标准目录；自定义目录不自动卸载，避免清理错误实例")
        self.log("── 卸载计划 ──\n仅卸载 " + self.product.display_name
                 + "\n将清理：当前实例的容器、配置、数据库、下载及受管备份（以最终预检计划为准）。"
                 + "\n保留：另一 Edition 的容器和数据、云端文件及系统 Docker／Nginx 等软件。")
        self.log("另一 Edition 或入口仍在使用时保留 tg2cloud；最后一套完整清理后，核验归属并移除快捷命令及其代码。")
        if not self.ui.confirm("继续查看 " + self.product.display_name + " 的完整卸载计划？"):
            return False
        if uninstall.main(["--edition", self.product.key]):
            after = self.discover()
            if after.present:
                self.log("卸载未完成；实例与数据仍保留（若提示存在挂载点，请先在“4. 服务启停管理”停止网关后再试）。")
                return False
            raise RuntimeError("卸载未完成，请核对结果")
        inventory = instances.docker_inventory(self.session)
        return not ({self.product.bot_container, self.product.storage_container} & inventory) and not instance.directory.exists()

    def switch_gateway(self, instance):
        selected = select_gateway(self.session, self.ui, self.log, default="2" if self.product.is_openlist else "1")
        if selected is None:
            return False
        if selected != self.product.key:
            self.product = PRODUCTS[selected]
            self.install_dir = None
            self.mode_hint = None
        return True

    def run(self):
        from tg2cloud.cli import retention
        from tg2cloud.deployment import feature_settings, users
        from tg2cloud.version import VERSION

        while True:
            instance = self.discover()
            if not instance.present:
                if self.ui.confirm(self.product.display_name + " 尚未安装，是否进入安装向导？"):
                    self.upgrade(instance)
                return 0
            deployment = "部署方式：Docker Compose\n" if self.compose else ""
            warning = f"\n\n[提醒] 管理工具为 v{VERSION}，请核对版本并同步升级。" if instance.version != VERSION else ""
            header = (f"\n── TG2Cloud 本地管理 ──\n\n{self.product.display_name} · v{instance.version} · Bot "
                      f"{'运行中' if instance.running else '未运行'}\n{deployment}安装目录：{instance.directory}{warning}\n\n")
            try:
                local = not self.compose and bool(lan.load_state(self.product))
            except (ValueError, OSError):
                local = False
                self.log("[提醒] 内网模式记录不可用，请核对管理入口。")
            self.log(header + management_menu(self.menu_items, lan=local))
            action = choose(self.ui, "选择操作", tuple(str(n) for n, _ in self.menu_items), "0")
            if action == "0":
                return 0
            try:
                handlers = {"4": self.control, "12": self.entry, "16": self.backups, **self.additional_handlers}
                menus = {"5": users.manage, "7": feature_settings.manage_classification,
                         "8": feature_settings.manage_notifications, "9": retention.manage}
                if action in handlers:
                    if handlers[action](instance) is not False:
                        self.return_to_main()
                elif action in menus:
                    menus[action](self, instance)
                elif action == "1":
                    if pages.updates(self, instance) and getattr(self, "exit_after_upgrade", False):
                        return 0
                elif action == "2":
                    self.read_page(instance, self.status, "刷新状态")
                elif action == "3":
                    pages.logs(self, instance)
                elif action == "6":
                    self.listening(instance)
                elif action == "10":
                    self.heading("WebDAV 凭据", instance)
                    terminal.show_credentials(self.ui, self.product, instance.config, self.log)
                    self.return_to_main()
                elif action == "11":
                    if self.external_webdav(instance):
                        return 0
                elif action == "13":
                    self.read_page(instance, self.readiness, "重新检查")
                elif action == "14":
                    pages.verify(self, instance)
                elif action == "15":
                    pages.diagnostics(self, instance)
                elif action == "17":
                    previous = (self.product, self.install_dir, self.mode_hint)
                    if self.switch_gateway(instance) and not self.discover().present:
                        candidate = self.discover()
                        if self.ui.confirm(self.product.display_name + " 尚未安装，是否进入安装向导？"):
                            self.upgrade(candidate)
                            return 0
                        self.product, self.install_dir, self.mode_hint = previous
                elif action == "99" and self.remove(instance):
                    return 0
            except (ValueError, RuntimeError, TimeoutError, OSError) as exc:
                self.log("操作未完成：" + str(exc))
                if action == "99":
                    return 1
                self.return_to_main()
            except (sqlite3.Error, tarfile.TarError, json.JSONDecodeError):
                self.log("操作未完成：备份归档或数据库格式无效、已损坏或正被占用")
                if action == "99":
                    return 1
                self.return_to_main()


def main(argv=None, *, mode_hint=None) -> int:
    parser = argparse.ArgumentParser(description="TG2Cloud 本地管理；已有工具离线运行，首次获取及升级组件仅使用正式稳定 Release")
    parser.add_argument("--edition", choices=tuple(PRODUCTS))
    parser.add_argument("--install-dir", help="指定已核验的单 Edition 自定义目录")
    args = parser.parse_args(argv)
    log, ui = InstallerLog(SafeLog(terminal_output)), None
    try:
        preflight.validate_host()
        if mode_hint not in {None, "public", "lan"}:
            raise ValueError("不支持的安装模式")
        source = Path(__file__).resolve().parents[3]
        if (source / "installation.json").exists():
            runtime.verify(source)
        if args.install_dir and not args.edition:
            raise ValueError("自定义目录必须同时指定 --edition")
        ui = terminal.Terminal()
        ui.friendly = True
        session = LocalSession(log)
        entry = source / "media/install.py"
        offer_media = (mode_hint == "public" and Path(sys.argv[0]).resolve() == source / "scripts/run_source.py"
                       and not (source / "installation.json").exists()
                       and ((entry.is_file() and entry.resolve() == entry) or (source / ".bootstrap-release.json").is_file()))
        key = args.edition or select_gateway(session, ui, log, auto=not mode_hint,
                                            title="安装与管理" if mode_hint else "本地管理", media=offer_media)
        if offer_media and key == "media":
            return launch_media(source, [])
        if key is None:
            return 0
        return Management(PRODUCTS[key], session, log, ui, args.install_dir, mode_hint=mode_hint).run()
    except (KeyboardInterrupt, EOFError):
        log("已退出本地管理；中断的变更请重新检查状态，不假定已经回退。")
        return 130
    except (ValueError, RuntimeError, OSError, json.JSONDecodeError) as exc:
        log("本地管理未启动：" + str(exc))
        return 1
    except Exception:  # noqa: BLE001 - never expose a configuration traceback
        log("本地管理操作异常；未输出配置或凭据，请核对实例状态。")
        return 1
    finally:
        if ui is not None:
            ui.close()
