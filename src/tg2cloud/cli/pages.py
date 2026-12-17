"""Read-only Linux views and navigation shared by both deployment modes."""
from __future__ import annotations

import re
import shlex
from pathlib import Path

from tg2cloud.cli.presentation import numbered_menu, terminal_report
from tg2cloud.deployment import readiness, releases
from tg2cloud.deployment.feature_settings import request
from tg2cloud.version import VERSION


def menu(manager, rows, *, default="0", back="返回主菜单"):
    from tg2cloud.cli.management import choose
    items = (*rows, (0, back))
    manager.log("\n" + numbered_menu(items))
    return choose(manager.ui, "选择操作", tuple(str(key) for key, _ in items), default)


def updates(manager, instance):
    # A new Compose project must be able to start from its local bundle offline.
    if manager.compose and instance.container_ids[0] is None:
        manager.upgrade(instance)
        return True
    client = releases.ReleaseClient()
    while True:
        manager.heading("安装与升级", instance)
        manager.log(f"当前版本：v{instance.version}\n管理工具：v{VERSION}")
        try:
            latest = client.resolve()
        except (ValueError, RuntimeError, OSError) as exc:
            manager.log("最新版本：未核实\n[提醒] " + str(exc))
            if menu(manager, [(3, "重新检查更新")]) == "0":
                return False
            continue
        manager.log("最新版本：" + latest.tag)
        newer = releases.version_tuple(latest.version) > releases.version_tuple(instance.version)
        actions = [(1, "升级到最新版本")] if newer else []
        if not newer:
            manager.log("当前已是最新版本。" if latest.version == instance.version else "当前版本高于正式版，不降级。")
            if manager.compose or VERSION != instance.version:
                actions.append((1, "检查并更新部署包" if manager.compose else "同步管理工具"))
        actions += [(2, "查看更新内容"), (3, "重新检查更新")]
        choice = menu(manager, actions)
        if choice == "0":
            return False
        if choice == "2":
            release = client.json(releases.API + "/releases/tags/" + latest.tag)
            notes = release.get("body") or "暂无更新说明。"
            manager.log("公开发布说明\n" + plain_text(notes[:4000], multiline=True))
            manager.return_to_main()
            return False
        if choice == "1":
            current = manager.recheck(instance)
            if manager.compose:
                manager.upgrade(current)
            else:
                manager.upgrade(current, tag=latest.tag)
            if manager.compose:
                return True
            # The installer can also return after cancellation or a no-op.
            result = menu(manager, [(1, "转存就绪检查"), (2, "WebDAV 验收")])
            if result != "0":
                current = manager.discover()
                if not current.present:
                    raise ValueError("当前实例不可用，请先检查安装结果")
                if result == "1":
                    manager.read_page(current, manager.readiness, "重新检查")
                else:
                    verify(manager, current)
            return True


def plain_text(text, *, multiline=False):
    return "".join(c if c.isprintable() or (multiline and c == "\n") else " " for c in text)


def proxy_summary(manager):
    """Describe certificate responsibility without taking over an external server."""
    try:
        proxy = manager.proxy()
        if manager.compose:
            from tg2cloud.compose.access import read_access
            plan = read_access(manager.root, manager.product.key)
            if not plan or plan["mode"] in ("local", "external"):
                manager.log("管理入口：" + ("已有反向代理，证书由原工具负责" if plan and plan["mode"] == "external" else "本机或可信内网"))
                return False
        state = proxy.read_state()
        route = state["domains"].get(manager.product.key, {})
        domain = route.get("domain")
        if not domain:
            manager.log("管理域名：未配置")
            return False
        entry = state.get("entry") or {}
        cert = entry.get("certificates", {}).get(domain, {})
        external = cert.get("owner") == "external"
        name = entry.get("identity", {}).get("name")
        manager.log("代理模式：" + ("复用 Docker Nginx · " + name if name else "内置 Nginx"))
        manager.log("证书续期：" + ("由外部证书工具负责" if external else "由 TG2Cloud 管理"))
        try:
            manager.show_proxy_report(proxy.inspect_status() if manager.compose else proxy.status())
        except (ValueError, OSError, RuntimeError):
            manager.log("[提醒] 证书状态未核实，请检查 HTTPS。")
        return external
    except (ValueError, OSError, RuntimeError, KeyError, TypeError):
        manager.log("[提醒] 管理入口状态未核实，请检查 HTTPS。")
        return False


def overview(manager, instance):
    if not instance.running or not instance.config.get("ALLOWED_USER_ID"):
        manager.log("转存状态：未核实")
        return
    report = readiness.inspect(instance, manager.session, details=True)
    if report:
        labels = readiness.STATES
        checks = report["checks"]
        manager.log("Telegram：" + labels[checks["telegram"]] + "\nWebDAV：" + labels[checks["destination"]])
        manager.log(readiness.listener_line(report.get("listener")))
    else:
        manager.log("Telegram / WebDAV：未核实")
    try:
        data = request(manager, instance, "overview")["overview"]
        numbers = [data[k] for k in ("downloading", "waiting", "uploading", "queued", "retained",
                                     "total", "free", "budget", "size")]
        if any(type(n) is not int or n < 0 for n in numbers):
            raise ValueError
    except (KeyError, ValueError, OSError, RuntimeError, TypeError):
        manager.log("任务与磁盘统计：未核实，请核对 Bot 版本。")
        return
    manager.log("\n── 转存状态 ──")
    for label, count in zip(("正在下载", "等待上传", "上传及复验", "排队等待", "失败保留"), numbers[:5]):
        manager.log(f"{label}：{count} 项")
    manager.log("\n── 磁盘空间 ──")
    for label, amount in zip(("磁盘总量", "磁盘可用", "任务预算", "失败保留"), numbers[5:]):
        manager.log(f"{label}：{amount / 1024**3:.2f} GiB")


ALERT = re.compile(r"error|warn|fatal|exception|critical|failed|timeout|\[(?:emerg|alert|crit)\]|异常|错误|失败|警告|超时", re.IGNORECASE)


def proxy_container(manager, service):
    """Only the project's own proxy containers can appear here."""
    role = {"nginx": "reverse-proxy", "certbot": "certificate-manager"}[service]
    template = ('{{index .Config.Labels "com.tg2cloud.managed"}} {{index .Config.Labels "com.tg2cloud.role"}} '
                '{{index .Config.Labels "com.docker.compose.project.working_dir"}} '
                '{{index .Config.Labels "com.docker.compose.service"}} {{.State.Status}}')
    try:
        code, value = manager.session.run("docker inspect --format " + shlex.quote(template)
                                          + " tg2cloud-proxy-" + service, timeout=10)
    except (OSError, RuntimeError):
        return None
    fields = value.split()
    if code or len(fields) != 5 or fields[:4] != ["true", role, "/opt/tg2cloud-proxy", service]:
        return None
    return {"running": "运行中", "exited": "已停止", "restarting": "重启中", "paused": "已暂停"}.get(fields[4], "未知")


def proxy_services(manager, instance):
    if instance.config.get("ALLOWED_USER_ID"):
        for key, label in (("nginx", "共享 Nginx"), ("certbot", "Certbot")):
            state = proxy_container(manager, key)
            if state:
                manager.log(label + "：" + state)


def logs(manager, instance):
    items = [
        ("Bot", manager.product.bot_container, "Bot 运行日志"),
        (manager.product.display_name, manager.product.storage_container, manager.product.display_name + " 运行日志"),
    ]
    if proxy_container(manager, "nginx"):
        items.append(("受管代理", "tg2cloud-proxy-nginx", "受管代理日志"))
    errors_key = str(len(items) + 1)
    follow_key = str(len(items) + 2)
    options = [(i, label) for i, (_, _, label) in enumerate(items, 1)]
    while True:
        manager.heading("查看运行日志", instance)
        selected = menu(manager, [*options, (int(errors_key), "错误与警告"), (int(follow_key), "实时查看日志")], default="1")
        if selected == "0":
            return
        follow = selected == follow_key
        if follow:
            selected = menu(manager, options, back="返回上一级")
            if selected == "0":
                continue
        targets = (
            [(label, container) for label, container, _ in items]
            if selected == errors_key
            else [(items[int(selected) - 1][0], items[int(selected) - 1][1])]
        )
        limit, errors = 50, selected == errors_key
        while True:
            manager.recheck(instance)
            if any(name == "tg2cloud-proxy-nginx" for _, name in targets) and not proxy_container(manager, "nginx"):
                manager.log("[提醒] 代理归属已变化，请重新打开日志菜单。")
                return
            if follow:
                label, name = targets[0]
                manager.log(f"── {label} 日志 ──\n实时查看中，按 Ctrl+C 返回日志菜单。")
                command = "docker logs --since 30m --tail 50 --follow " + shlex.quote(name)
                try:
                    code, _ = manager.session.run(command, stream=lambda line: manager.log(plain_text(line)), timeout=86400, capture=False)
                    if code:
                        manager.log("日志读取中断，请检查服务。")
                except KeyboardInterrupt:
                    manager.log("已停止实时查看。")
                except (RuntimeError, OSError):
                    manager.log("[异常] 日志读取失败，请检查服务。")
                break
            manager.logs(instance, targets=targets, limit=limit, errors=errors)
            choice = menu(
                manager,
                [
                    (1, "刷新日志"),
                    (2, "查看最近 50 行" if limit == 200 else "查看更多（200 行）"),
                    (3, "显示全部" if errors else "仅查看异常"),
                ],
                back="返回上一级",
            )
            if choice == "0":
                break
            if choice == "2":
                limit = 50 if limit == 200 else 200
            if choice == "3":
                errors = not errors


def verification_summary(log, output):
    labels = {"WEBDAV_AUTH": "账号认证", "WEBDAV_LIST": "目录读取", "WEBDAV_WRITE": "文件写入",
              "WEBDAV_SIZE": "文件大小复验", "WEBDAV_MOVE": "文件移动与重命名", "WEBDAV_DELETE": "测试文件清理"}
    for line in output.splitlines():
        key, _, state = line.removeprefix("TG2CLOUD_").partition("=")
        if key == "WEBDAV_MOVE" and state == "NOT_REQUIRED":
            log("文件移动与重命名：无需执行（直接写入正式路径）")
        elif key in labels:
            log(("[通过] " if state == "OK" else "[未通过] ") + labels[key])
        elif key == "CLEANUP_WARNING":
            log("[提醒] 测试文件清理未完成，请核对远端目录。")
        elif key == "DESTINATION" and state.startswith("FAILED:"):
            log("[异常] " + plain_text(state[7:].strip()))


def verify(manager, instance):
    output = manager.verify(instance)
    if output and menu(manager, [(1, "查看详细结果")]) == "1":
        manager.log(plain_text(output, multiline=True))
        manager.return_to_main()


def diagnostics(manager, instance):
    from tg2cloud.deployment.diagnostics import collect, save
    manager.heading("故障诊断报告", instance)
    manager.log("正在生成只读诊断报告，请稍候……")
    report = collect(instance, manager.session)
    labels = ("Bot 容器", "网关 容器", "Bot 诊断快照", "个人监听", *readiness.LABELS.values())
    for line in report.splitlines():
        if line.partition("：")[0] in labels:
            manager.log(line)
    tips = report.partition("## 建议处理顺序")[2].split("\n\n", 1)[0].strip()
    manager.log("── 建议处理顺序 ──\n" + (tips or "暂无摘要，请查看详细报告。"))
    while True:
        choice = menu(manager, [(1, "查看详细报告"), (2, "保存脱敏报告")])
        if choice == "0":
            return
        if choice == "1":
            manager.log(terminal_report(report))
        elif manager.ui.confirm("保存已脱敏报告到本机私密目录？不会自动上传"):
            parent = Path(manager.ui.ask("报告目录（绝对路径）", default="/opt/tg2cloud-reports"))
            manager.log("报告已保存：" + str(save(report, parent)))
