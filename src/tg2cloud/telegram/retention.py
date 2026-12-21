"""Administrator-only retention controls using the existing one-use Bot buttons."""
from __future__ import annotations

import itertools
import shutil
import time
from dataclasses import replace
from datetime import datetime, timezone

from telethon import Button

from tg2cloud.domain.actors import current_user
from tg2cloud.persistence.retention import MODES, REASONS
from tg2cloud.telegram import planning
from tg2cloud.telegram.views import format_bytes
from tg2cloud.transfer import retention

PAGE_SIZE = 6


def _admin(owner):
    actor = current_user(owner.settings.allowed_user_id)
    planning.store(owner).authorize(actor, admin=True)
    return actor


def button(owner, label, *args):
    return planning.token_button(owner, _admin(owner), label, ("retention", *args))


def _back(owner):
    return [button(owner, "返回失败保留管理", "home")]


def _summary(policy):
    review = f"失败满 {policy.review_hours} 小时" if policy.review_auto else "关闭"
    return (f"清理模式：{MODES[policy.mode]}\n保留时间：{policy.hours} 小时\n"
            f"待核对副本自动清理：{review}\n"
            f"自动清理通知：{'开启' if policy.notify else '关闭'}")


async def home(owner, event, notice=""):
    policy = owner.db.retention.policy(_admin(owner))
    now = time.time()
    level = retention.pressure(owner.settings) if policy.mode == "smart" else ""
    data = retention.summary(retention.copies(owner, now), policy, level, now)
    text = ("失败保留管理\n\n" + _summary(policy)
            + f"\n失败保留：{data['count']} 项 · {format_bytes(data['size'])}"
            + f"\n预计可自动清理：{format_bytes(data['due'])}\n")
    for key, label in (("normal", "普通失败"), ("review", "远端或校验待核对"),
                       ("busy", "处理或等待重试"), ("pinned", "永久保留")):
        group = data["groups"][key]
        text += f"\n{label}：{group['count']} 项 · {format_bytes(group['size'])}"
    text += "\n\n仅管理你的手动转存和监听任务。永久保留和处理中或等待重试的任务会跳过。"
    if notice:
        text = notice + "\n\n" + text
    await planning.output(event, text, [
        [button(owner, "清理模式", "modes"), button(owner, "保留时间", "hours")],
        [button(owner, "查看文件", "files", 0), button(owner, "立即清理", "preview")],
        [button(owner, "清理记录", "history"), button(owner, "关闭通知" if policy.notify else "开启通知",
                                                   "notify", policy.revision)],
        [planning.token_button(owner, _admin(owner), "返回转存设置", ("settings",))],
    ])


async def _offer(owner, event, policy):
    active = owner.db.retention.policy(_admin(owner)).mode != "manual"
    heading = "确认修改自动清理设置" if active else "确认启用自动清理"
    label = "确认保存" if active else "确认启用"
    text = f"{heading}\n\n" + _summary(policy) + "\n每 30 分钟检查一次，优先清理最早失败的副本。"
    if policy.mode == "smart":
        text += (f"\n普通副本：可用空间低于 20% 时保留 {min(policy.hours, 6)} 小时，低于 10% 或触及磁盘安全线时保留 1 小时。"
                 "空间恢复后停止提前清理。")
        if policy.review_auto:
            text += (f"\n待核对副本满 {policy.review_hours} 小时后也会自动清理，不受空间阈值影响。"
                     "远端可能没有完整文件，已到期的唯一副本可能在下一轮被删除。")
    text += ("\n\n范围包括你已有的失败副本。仅删除 VPS 本地文件，保留任务记录和远端文件。"
             "原消息消失后可能无法找回，请先将重要文件设为永久保留。")
    await planning.output(event, text, [
        [button(owner, label, "save", policy)], _back(owner),
    ])


async def _save(owner, event, policy):
    saved = owner.db.retention.save(
        _admin(owner), policy.revision, mode=policy.mode, hours=policy.hours, notify=policy.notify,
        review_auto=policy.review_auto,
    )
    await home(owner, event, "设置已保存。" if saved else "设置已变化，请重新选择。")


async def _files(owner, event, page):
    now = time.time()
    offset = page * PAGE_SIZE
    items = list(itertools.islice(retention.copies(owner, now), offset, offset + PAGE_SIZE + 1))
    lines = ["失败保留文件", "点击任务核对后重试或保留，远端待核对时先检查云端。"]
    reasons = {"network": "网络异常", "authentication": "认证失败", "permission": "权限不足",
               "server": "网关异常", "remote_conflict": "远端冲突", "rate_limited": "限流"}
    rows = []
    for item in items[:PAGE_SIZE]:
        age = max(0, int((now - item.failed_at) / 3600))
        reason = reasons.get(item.failure_kind, "原因见详情")
        lines.append(f"#{item.task_id} · {reason} · {format_bytes(item.size)} · 已保留 {age} 小时 · {item.blocked or '可清理'}")
        rows.append([planning.task_link(owner, f"#{item.task_id} {item.name[:30]}", item.task_id,
                                         ("返回保留文件", ("retention", "files", page)))])
    if not items:
        lines.append("本页暂无保留文件。")
    nav = []
    if page:
        nav.append(button(owner, "上一页", "files", page - 1))
    if len(items) > PAGE_SIZE:
        nav.append(button(owner, "下一页", "files", page + 1))
    if nav:
        rows.append(nav)
    await planning.output(event, "\n".join(lines), rows + [_back(owner)])


async def _history(owner, event):
    lines = ["最近清理记录"]
    for task_id, stamp, info in owner.db.retention.history(_admin(owner)):
        size = format_bytes(info["bytes"]) if info["bytes"] is not None else "大小未记录"
        lines.append(f"{datetime.fromtimestamp(stamp, timezone.utc).astimezone():%m-%d %H:%M} · #{task_id} · {size} · {REASONS[info['reason']]}")
    if len(lines) == 1:
        lines.append("暂无清理记录。")
    await planning.output(event, "\n".join(lines), [_back(owner)])


def _result(owner, result):
    reasons = "、".join(REASONS[key] for key in result.reasons)
    remaining = sum(1 for _ in retention.copies(owner, time.time()))
    free = shutil.disk_usage(owner.settings.download_dir).free
    return ("失败保留清理结果\n\n"
            + (f"清理原因：{reasons}\n" if reasons else "")
            + f"已清理：{result.count} 项 · {format_bytes(result.size)}\n未完成：{result.skipped} 项"
            + f"\n剩余保留：{remaining} 项\n磁盘可用：{format_bytes(free)}")


async def notify(owner, result):
    await owner.client.send_message(
        owner.settings.allowed_user_id, _result(owner, result),
        buttons=[[Button.inline("查看清理记录", data=b"menu:retention-history")]], parse_mode=None,
    )


async def callback(owner, event, args):
    actor = _admin(owner)
    planning.interactions(owner).pop(actor, None)
    action, *values = args
    store = owner.db.retention
    policy = store.policy(actor)
    if action == "home":
        await home(owner, event)
    elif action == "modes":
        rows = [[button(owner, label, "mode", mode, policy.revision)] for mode, label in MODES.items()]
        if policy.mode == "smart":
            label = ("关闭" if policy.review_auto else "开启") + "待核对副本自动清理"
            rows.append([button(owner, label, "review-auto", policy.revision)])
        await planning.output(event, "清理模式\n\n" + _summary(policy)
                              + "\n手动模式关闭自动清理。定时模式按保留时间清理，智能模式额外考虑磁盘余量。",
                              rows + [_back(owner)])
    elif action == "hours":
        rows = [[button(owner, f"{h} 小时", "duration", h, policy.revision) for h in pair]
                for pair in ((1, 6), (12, 24), (48, 72))]
        await planning.output(event, f"当前保留时间：{policy.hours} 小时", rows + [
            [button(owner, "自定义", "custom", policy.revision)], _back(owner),
        ])
    elif action == "custom":
        await planning.ask(owner, event, ("retention-hours", values[0]), "请输入保留小时数（1 至 720 的整数）。")
    elif action in {"mode", "duration", "notify", "review-auto"}:
        if values[-1] != policy.revision:
            await home(owner, event, "设置已变化，请重新选择。")
            return
        if action == "mode":
            policy = replace(policy, mode=values[0], review_auto=policy.review_auto and values[0] == "smart")
        elif action == "review-auto":
            policy = replace(policy, review_auto=not policy.review_auto)
            if not policy.review_auto:
                await _save(owner, event, policy)
                return
        elif action == "duration":
            policy = replace(policy, hours=values[0])
        else:
            policy = replace(policy, notify=not policy.notify)
        if policy.mode == "manual" or action == "notify":
            await _save(owner, event, policy)
        else:
            await _offer(owner, event, policy)
    elif action == "save":
        await _save(owner, event, values[0])
    elif action == "files":
        await _files(owner, event, values[0])
    elif action == "history":
        await _history(owner, event)
    elif action == "pin":
        task_id, revision, enabled = values
        if not store.protect(actor, task_id, revision, enabled):
            await home(owner, event, "任务已变化，请刷新后重试。")
            return
        task = owner.db.get(task_id)
        notice = "已设为永久保留，自动和批量清理都会跳过此任务。" if enabled else "已取消永久保留，后续清理将按当前策略执行。"
        await planning.output(event, notice + "\n\n" + owner._format_task(task, verbose=True), planning.task_navigation(owner, owner._task_buttons(task)))
    elif action == "preview":
        copies = list(retention.copies(owner, time.time()))
        if not values and any(item.category == "review" for item in copies):
            rows = [[button(owner, label, "preview", key)] for key, label in retention.SCOPES.items()
                    if any(retention.selected(item, key) for item in copies)]
            await planning.output(event, "选择清理范围\n仅清理 VPS 本地副本。远端或校验待核对的文件可能没有其他副本。",
                                  rows + [_back(owner)])
            return
        scope = values[0] if values else "normal"
        items = retention.preview(copies, scope)
        if not items:
            await home(owner, event, "当前范围没有可释放的副本，请核对文件分类。")
            return
        lines = [f"确认立即清理 {len(items)} 项 · {format_bytes(sum(item.size for item in items))}",
                 f"忽略保留时间，每批最多 {retention.BATCH} 项。仅删除本地副本，任务标为已取消，远端和任务历史保留。请在 5 分钟内确认。"]
        review = sum(item.category == "review" for item in items)
        if review:
            lines.append(f"其中 {review} 项远端或校验结果待核对，本地文件可能是唯一副本，删除后可能无法找回。")
        lines.append("、".join(f"#{item.task_id}" for item in items))
        await planning.output(event, "\n".join(lines), [
            [button(owner, "确认放弃本地副本" if review else "确认清理", "clean", policy.revision, items, scope)], _back(owner),
        ])
    elif action == "clean":
        revision, items, scope = values
        if policy.revision != revision:
            await home(owner, event, "设置已变化，请重新预览。")
            return
        result = await retention.clean(owner, policy, confirmed=items, scope=scope)
        await planning.output(event, _result(owner, result), [[button(owner, "查看清理记录", "history")], _back(owner)])


async def hours_input(owner, event, revision, value):
    actor = _admin(owner)
    if not value.isascii() or not value.isdigit() or len(value) > 3 or not 1 <= int(value) <= 720:
        await planning.output(event, "请填写 1 至 720 之间的整数小时。", [_back(owner)])
        return
    planning.interactions(owner).pop(actor, None)
    policy = owner.db.retention.policy(actor)
    if revision != policy.revision:
        await home(owner, event, "设置已变化，请重新选择。")
    elif policy.mode == "manual":
        await _save(owner, event, replace(policy, hours=int(value)))
    else:
        await _offer(owner, event, replace(policy, hours=int(value)))
