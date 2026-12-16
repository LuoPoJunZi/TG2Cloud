"""Linux management of administrator-owned failed transfers."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

from tg2cloud.cli.pages import menu, plain_text
from tg2cloud.deployment.feature_settings import request
from tg2cloud.deployment.host import edition_lock

MODES = {"manual": "手动清理", "timed": "定时清理", "smart": "智能清理"}
REASONS = {"expired": "保留到期", "low": "空间不足", "critical": "触及磁盘保护", "now": "手动清理",
           "review_now": "手动清理待核对副本", "review_due": "待核对副本到期"}
SCOPES = {"normal": "普通失败副本", "review": "待核对副本", "all": "全部可释放副本"}


def size(amount):
    for power, unit in ((3, "GiB"), (2, "MiB"), (1, "KiB")):
        if amount >= 1024**power:
            return f"{amount / 1024**power:.2f} {unit}"
    return f"{amount} B"


def apply(manager, instance, action, **values):
    with edition_lock(Path("/opt/tg2cloud-cli-locks") / (manager.product.key + ".lock")):
        current = manager.recheck(instance)
        if not current.running:
            raise ValueError("Bot 未运行")
        result = request(manager, current, "retention-" + action, **values)
    if result.get("changed") is not True:
        manager.log("[提醒] 任务或设置已变化，请刷新后重新选择。")
    elif action == "clean":
        manager.log(f"已清理 {result['count']} 项 · {size(result['size'])}，跳过 {result['skipped']} 项。")
    else:
        manager.log("[成功] 设置已保存。")


def files(manager, instance):
    offset = 0
    while True:
        data = request(manager, instance, "retention-files", offset=offset)
        rows = data["files"]
        if not rows:
            manager.log("本页暂无保留文件。")
            return
        manager.log(f"\n── 保留文件 · 第 {offset // 5 + 1} 页 ──")
        for i, item in enumerate(rows, 1):
            manager.ui.private(f"{i}. #{item['id']}", plain_text(item["name"]))
            manager.log(f"   {size(item['size'])} · 已保留 {item['hours']} 小时  {item['blocked']}")
        choices = [(1, "选择文件")]
        if offset + 5 < data["count"]:
            choices.append((2, "下一页"))
        if offset:
            choices.append((3, "上一页"))
        choice = menu(manager, choices, back="返回上一级")
        if choice == "0":
            return
        if choice != "1":
            offset += 5 if choice == "2" else -5
            continue
        from tg2cloud.cli.management import choose
        index = choose(manager.ui, "选择文件序号（0 返回）", tuple(map(str, range(len(rows) + 1))), "0")
        if index == "0":
            continue
        item = rows[int(index) - 1]
        enabled = item["blocked"] != "永久保留"
        label = "设为永久保留" if enabled else "取消永久保留"
        if manager.ui.confirm(f"确认将任务 #{item['id']} {label}"):
            apply(manager, instance, "pin", id=item["id"], revision=item["revision"], enabled=enabled)


def hours(text):
    if not text.isascii() or not text.isdecimal() or len(text) > 3 or not 1 <= int(text) <= 720:
        raise ValueError("请输入 1～720 的整数")
    return int(text)


def configure(manager, instance, policy, action):
    values = dict(policy)
    if action == "2":
        options = [(i, name + ("    [当前]" if key == policy["mode"] else ""))
                   for i, (key, name) in enumerate(MODES.items(), 1)]
        if policy["mode"] == "smart" and "review_auto" in policy:
            options.append((4, ("关闭" if policy["review_auto"] else "开启") + "待核对副本自动清理"))
        choice = menu(manager, options, back="返回上一级")
        if choice == "0":
            return
        if choice == "4":
            values["review_auto"] = not policy["review_auto"]
        else:
            values["mode"] = tuple(MODES)[int(choice) - 1]
            if values["mode"] != "smart":
                values["review_auto"] = False
    elif action == "3":
        presets = (1, 6, 12, 24, 48, 72)
        options = [(i, f"{h} 小时" + ("    [当前]" if h == policy["hours"] else "")) for i, h in enumerate(presets, 1)]
        choice = menu(manager, [*options, (7, "自定义时间")], back="返回上一级")
        if choice == "0":
            return
        values["hours"] = (manager.ui.ask("保留小时数（1～720）", validate=hours)
                           if choice == "7" else presets[int(choice) - 1])
    else:
        values["notify"] = not policy["notify"]
    if values == policy:
        return
    manager.log(f"清理模式：{MODES[values['mode']]} · 保留 {values['hours']} 小时 · 通知{'开启' if values['notify'] else '关闭'}")
    if action != "4" and values["mode"] != "manual":
        manager.log("每 30 分钟检查，包含已有失败副本。只清理管理员本地文件，原消息失效后可能无法找回。")
        if values["mode"] == "smart":
            manager.log(f"普通副本：可用不足 20% 时保留 {min(6, values['hours'])} 小时，不足 10% 或触及安全线时保留 1 小时。")
            if values.get("review_auto"):
                manager.log(f"[警告] 已有和新增的待核对副本从失败起保留 {max(72, values['hours'])} 小时，"
                            "不因磁盘压力提前清理。远端可能没有完整文件，删除后可能无法找回。")
            else:
                manager.log("待核对副本不会自动清理。")
    if manager.ui.confirm("确认保存失败保留设置"):
        apply(manager, instance, "save", **values)


def choose_scope(manager, instance, groups):
    if not groups:
        manager.log("当前 Bot 仅支持清理普通失败副本。升级 Bot 后可按范围清理。")
        clean(manager, instance)
        return
    normal, review = groups["normal"]["count"], groups["review"]["count"]
    if not normal + review:
        manager.log("暂无可释放副本。永久保留、处理中或等待重试的任务会跳过。")
        return
    manager.log("── 立即清理文件 ──")
    choices = [(i, f"清理{name}（{count} 个）")
               for i, (name, count) in enumerate(zip(SCOPES.values(), (normal, review, normal + review)), 1)]
    choice = menu(manager, choices, back="返回上一级")
    if choice != "0":
        clean(manager, instance, tuple(SCOPES)[int(choice) - 1])


def clean(manager, instance, scope="normal"):
    data = request(manager, instance, "retention-preview", scope=scope)
    if data.get("scope", "normal") != scope:
        raise ValueError("当前 Bot 不支持所选清理范围，请先同步升级。")
    if not data["ids"]:
        manager.log(f"没有可清理的{SCOPES[scope]}。请核对分类并重新选择。")
        return
    manager.log("本批任务（最多 50 项）：" + "、".join(f"#{n}" for n in data["ids"]))
    manager.log(f"共 {len(data['ids'])} 项，预计释放 {size(data['size'])}。忽略保留时间，仅删除本地副本，任务标为已取消，保留远端和任务记录。")
    if data.get("review"):
        manager.log(f"[警告] 其中 {data['review']} 项远端或校验结果待核对，本地文件可能是唯一副本。")
    deadline = time.monotonic() + 300
    if manager.ui.confirm("原消息失效后可能无法找回。确认立即清理以上副本"):
        if time.monotonic() >= deadline:
            manager.log("确认已过期，请重新预览。")
            return
        apply(manager, instance, "clean", token=data["token"], scope=scope)


def manage(manager, instance):
    if not instance.running:
        raise ValueError("请先启动 Bot；不直接修改离线数据库。")
    while True:
        data = request(manager, instance, "retention-summary")
        policy = data["policy"]
        manager.heading("失败保留管理", instance)
        review = f"失败满 {max(72, policy['hours'])} 小时" if policy.get("review_auto") else "关闭"
        manager.log(f"清理模式：{MODES[policy['mode']]}\n保留时间：{policy['hours']} 小时\n"
                    f"待核对副本自动清理：{review}\n"
                    f"清理通知：{'已开启' if policy['notify'] else '已关闭'}\n\n"
                    f"保留文件：{data['count']} 个\n占用空间：{size(data['size'])}\n"
                    f"自动清理已到期：{size(data['due'])}\n仅管理管理员的手动转存及监听任务。")
        groups = data.get("groups")
        if groups:
            manager.log("\n── 文件分类 ──")
            for key, label in (("normal", "普通失败"), ("review", "远端或校验待核对"),
                               ("busy", "处理或等待重试"), ("pinned", "永久保留")):
                manager.log(f"{label}：{groups[key]['count']} 个 · {size(groups[key]['size'])}")
        else:
            manager.log(f"永久保留：{data['pinned']} 个。请同步升级 Bot 以查看完整分类。")
        action = menu(manager, [(1, "查看保留文件"), (2, "修改清理模式"), (3, "修改保留时间"),
                                (4, "关闭清理通知" if policy["notify"] else "开启清理通知"),
                                (5, "立即清理文件"), (6, "查看清理记录")])
        if action == "0":
            return
        if action == "1":
            files(manager, instance)
        elif action == "5":
            choose_scope(manager, instance, groups)
        elif action == "6":
            rows = request(manager, instance, "retention-history")["history"]
            manager.log("── 最近清理记录（UTC） ──" if rows else "暂无清理记录。")
            for tid, when, detail in rows:
                stamp = datetime.fromtimestamp(when, timezone.utc).strftime("%Y-%m-%d %H:%M")
                amount = size(detail["bytes"]) if detail.get("bytes") is not None else "大小未知"
                manager.log(f"{stamp}  #{tid}  {amount}  " + REASONS.get(detail["reason"], "已清理"))
        else:
            configure(manager, instance, policy, action)
