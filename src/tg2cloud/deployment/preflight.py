from __future__ import annotations

import os
import shutil
from dataclasses import replace
from pathlib import Path

from tg2cloud.cli import terminal
from tg2cloud.deployment import architecture, configuration, instances
from tg2cloud.deployment.host import LocalSession, SafeLog
from tg2cloud.deployment.profiles import ProductProfile
from tg2cloud.deployment.resources import (
    COMPACT_HEADROOM_GIB,
    COMPACT_RESERVE_GIB,
    GIB,
    assess_storage_choice,
    build_probe_command,
    compact_disk_free,
    parse_probe_output,
    recommend_storage,
)


def validate_host(*, log=None) -> None:
    host = architecture.detect_host()
    if os.geteuid() != 0:
        raise ValueError("请在 Linux VPS 以 root 运行；Windows 用户可通过 SSH 登录后运行脚本")
    if shutil.which("bash") is None:
        raise ValueError("缺少 Bash")
    architecture.check_environment()
    if log:
        host.describe(log)


def probe_resources(instance: instances.Instance, session: LocalSession):
    code, output = session.run(
        build_probe_command(str(instance.directory), instance.product.backup_dir), timeout=45,
    )
    if code:
        raise ValueError("资源预检未完整执行")
    return parse_probe_output(output)


def storage_options(product: ProductProfile) -> dict:
    return {
        "managed_clouddrive": not product.is_openlist, "managed_storage": True,
        "requires_fuse": product.requires_fuse,
    }


def compact_install_nginx(entry: dict | None, domain: str, install_dir: Path, hook: Path, log: SafeLog) -> str:
    """Opt in only when the verified target hook and existing HTTPS assets support the mode."""
    if install_dir.exists() or not isinstance(entry, dict) or entry.get("mode") != "external_docker":
        return ""
    cert = entry.get("certificates", {}).get(domain, {})
    if cert.get("owner") != "external" or "TG2CLOUD_COMPACT_NGINX" not in hook.read_text(encoding="utf-8"):
        return ""
    nginx = entry["identity"]["container_id"]
    try:
        compact_disk_free(str(install_dir), nginx)
    except ValueError as exc:
        log("沿用常规首次安装余量：" + str(exc))
        return ""
    return nginx


def choose_storage(
    instance: instances.Instance, session: LocalSession, log: SafeLog, ui: terminal.Terminal,
    *, compact_nginx: str = "",
) -> tuple[str, str]:
    """First-install advice only. Never rewrite an existing instance's settings."""
    if instance.present:
        raise ValueError("已有实例保留磁盘配置，不进入首次安装推荐")
    resources = probe_resources(instance, session)
    compact = bool(compact_nginx)
    minimum_reserve = COMPACT_RESERVE_GIB if compact else 8
    options = {**storage_options(instance.product), "compact": compact}
    advice = recommend_storage(resources, **options)
    log(f"安装目录所在磁盘：总计 {resources.storage_total_bytes / GIB:.1f}GB；可用 {resources.storage_available_bytes / GIB:.1f}GB")
    log(f"CPU {resources.cpu_cores} 核；内存 {resources.memory_total_bytes / GIB:.1f}GB；可用 {resources.memory_available_bytes / GIB:.1f}GB")
    if resources.docker_root_detected and not resources.docker_same_filesystem:
        log(f"Docker 使用独立文件系统，可用 {resources.docker_storage_available_bytes / GIB:.1f}GB；与安装目录分别校验")
    log("任务预算是暂存额度，不是磁盘分区，也不限制网关全部缓存。")
    plans = {"1": advice.stream_first, "2": advice.balanced}
    if compact:
        log(f"小盘首次安装：安装余量 {COMPACT_HEADROOM_GIB} GiB，运行保留至少 {minimum_reserve} GiB")
    if advice.stream_first.safe and advice.balanced.safe and advice.stream_first.budget_gb == advice.balanced.budget_gb:
        plans.pop("2")
    for key, plan in plans.items():
        state = "（推荐）" if plan.key == advice.preferred_key else ""
        if not plan.safe:
            state = "（不可用：" + plan.reason + "）"
        log(f"[{key}] {plan.label}：任务预算 {plan.budget_gb}GB，最少保留 {plan.reserve_gb}GB{state}")
    if compact and not any(plan.safe for plan in plans.values()):
        raise ValueError("小盘首次安装暂不可用：" + advice.stream_first.reason)
    log("[3] 手动设置（仍需通过容量、内存、FUSE 和 Docker 文件系统检查）")
    default = next((key for key, plan in plans.items() if plan.key == advice.preferred_key), "3")
    if default == "3" and advice.stream_first.safe:
        default = "1"
    manual_budget = str(plans[default].budget_gb) if default in plans else "2"

    def choice(value: str) -> str:
        if value not in {*plans, "3"}:
            raise ValueError("请选择界面中列出的序号")
        return value

    while True:
        selected = ui.ask("存储方案", default=default, validate=choice)
        if selected == "3":
            budget = ui.ask("本地任务预算 GB", default=manual_budget, validate=configuration.size_gb)
            reserve = ui.ask("磁盘最少保留 GB", default=str(minimum_reserve), validate=configuration.size_gb)
        else:
            plan = plans[selected]
            if not plan.safe:
                log("该方案不可用：" + plan.reason)
                if not ui.confirm("是否重新选择存储方案？"):
                    raise ValueError("已停止安装，未写入配置")
                continue
            budget, reserve = str(plan.budget_gb), str(plan.reserve_gb)
        assessment = assess_storage_choice(resources, budget_gb=float(budget), reserve_gb=float(reserve), **options)
        if float(reserve) >= minimum_reserve and assessment.safe:
            log(f"已选择任务预算 {budget}GB / 最少保留 {reserve}GB；执行前将重新探测并校验")
            return budget, reserve
        reason = assessment.reason if float(reserve) >= minimum_reserve else f"最少保留空间不能低于 {minimum_reserve} GiB"
        log("存储配置不可用：" + reason)
        if not ui.confirm("是否重新选择存储方案？"):
            raise ValueError("已停止安装，未写入配置")


def resource_check(
    instance: instances.Instance, config: dict[str, str], session: LocalSession, log: SafeLog,
    *, compact_nginx: str = "",
) -> None:
    resources = probe_resources(instance, session)
    if compact_nginx:
        if instance.present or resources.install_present or not resources.docker_same_filesystem:
            raise ValueError("小盘首次安装条件已变化，请重新运行向导")
        free_bytes = compact_disk_free(str(instance.directory), compact_nginx)
        resources = replace(resources, storage_available_bytes=min(resources.storage_available_bytes, free_bytes))
    assessment = assess_storage_choice(
        resources, budget_gb=float(configuration.size_gb(config.get("LOCAL_TEMP_BUDGET_GB", "20"))),
        reserve_gb=float(configuration.size_gb(config.get("MIN_FREE_DISK_GB", "8"))),
        compact=bool(compact_nginx), **storage_options(instance.product),
    )
    log(assessment.reason)
    if not assessment.safe:
        raise ValueError("资源不足：" + assessment.reason + "；不会自动降低预算或修改已有配置")
