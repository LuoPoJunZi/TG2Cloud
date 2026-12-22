"""Best-effort, process-local Telegram receipts. Task state remains in SQLite."""
from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass, field

from telethon import Button
from telethon.errors import MessageNotModifiedError

from tg2cloud.domain.actors import current_user
from tg2cloud.domain.errors import needs_review
from tg2cloud.domain.states import FAILED_STATES
from tg2cloud.telegram.views import format_bytes

MAX_LINKS = 512
PAGE = 5
INTERVALS = {0: "关", 1: "每小时", 6: "每6小时", 24: "每24小时"}


async def settings(owner, event, actor, key=None, value=None):
    from tg2cloud.telegram.planning import output, store, token_button

    repo = store(owner)

    def button(label, *args):
        return token_button(owner, actor, label, ("notice", *args))

    if key == "interval":
        rows = [[button("关闭" if not n else label, "hours", n)] for n, label in INTERVALS.items()]
        rows.append([button("返回通知设置")])
        await output(event, "定时汇总\n从设置时起计算，没有新结果时不发送。", rows)
        return
    if key:
        repo.set_notice(actor, key, value)
    options = repo.notice_options(actor)
    toggles = [button("手动成功：" + ("开" if options["manual"] else "关"), "manual", not options["manual"])]
    if actor == repo.admin:
        toggles.append(button("监听成功：" + ("开" if options["listener"] else "关"), "listener", not options["listener"]))
    rows = [toggles, [button("定时汇总：" + INTERVALS[options["hours"]], "interval")],
            [button("恢复默认", "reset"), token_button(owner, actor, "返回转存设置", ("settings",))]]
    await output(event, "通知设置\n关闭成功通知后仅更新已有回执，失败仍提醒。\n查看记录：最近任务 → 筛选任务 → 转存完成", rows)


async def send_digests(owner, now):
    from tg2cloud.telegram.planning import store

    repo = store(owner)
    for actor in repo.notice_users():
        if not owner._authorized(actor):
            continue
        try:
            batch = repo.digest(actor, now)
            if batch is None:
                continue
            previous, end, (manual, listener, failed, size) = batch
            if manual or listener or failed:
                text = (f"转存汇总\n成功 {manual + listener} · 失败 {failed} · 已转存 {format_bytes(size)}")
                if actor == repo.admin:
                    text += f"\n手动成功 {manual} · 监听成功 {listener}"
                await owner.client.send_message(actor, text, parse_mode=None,
                                                buttons=[[Button.inline("最近任务", data=b"queue:1")]])
            repo.finish_digest(actor, previous, end, now)
        except Exception:  # noqa: BLE001 - isolate delivery failures between recipients
            owner.log.warning("转存汇总未完成，下次检查时重试。")


async def digest_loop(owner):
    while not owner._stop.is_set():
        try:
            await send_digests(owner, time.time())
        except Exception:  # noqa: BLE001 - optional reporting must not stop transfers
            owner.log.warning("无法读取转存汇总设置。")
        await asyncio.sleep(60)


@dataclass
class Receipt:
    actor: int
    ids: list[int] = field(default_factory=list)
    duplicates: list[int] = field(default_factory=list)
    reply_ids: set[int] = field(default_factory=set)
    message: object | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_update: float = 0

    @property
    def members(self):
        return tuple(self.ids), tuple(self.duplicates)


def remember(owner, receipt, task_id):
    if not hasattr(owner, "_receipts"):
        owner._receipts = OrderedDict()
    key = receipt.actor, task_id
    owner._receipts[key] = receipt
    owner._receipts.move_to_end(key)
    while len(owner._receipts) > MAX_LINKS:
        owner._receipts.popitem(last=False)


def listener_item(owner, source, group, task, created):
    """Only join tasks in a Telegram media group of this exact source/account."""
    if not group:
        return
    actor = owner.settings.allowed_user_id
    if task["sender_id"] != actor:
        return
    if not hasattr(owner, "_notice_albums"):
        owner._notice_albums = OrderedDict()
    albums = owner._notice_albums
    key = source["account"], source["id"], group
    receipt = albums.setdefault(key, Receipt(actor))
    albums.move_to_end(key)
    while len(albums) > 64:
        albums.popitem(last=False)
    if len(receipt.ids) + len(receipt.duplicates) >= 100:
        return
    if created:
        receipt.ids.append(task["id"])
        remember(owner, receipt, task["id"])
    else:
        receipt.duplicates.append(task["id"])


async def duplicate(owner, event, task):
    actor = current_user(owner.settings.allowed_user_id)
    if task["sender_id"] != actor:
        await event.reply("未新增任务，请核对最近任务。")
        return
    tid = task["id"]
    await event.reply(f"这个文件已经登记过。\n原任务 #{tid} · {owner._task_label(task)}",
                      buttons=[[Button.inline("查看原任务", data=f"task:view:{tid}".encode())]], parse_mode=None)


async def accepted(owner, event, task, *, created=True, album=None):
    actor = current_user(owner.settings.allowed_user_id)
    if task["sender_id"] != actor:
        return
    if album is not None:
        if album.actor != actor:
            raise PermissionError
        if hasattr(event, "message") and hasattr(event.message, "id"):
            album.reply_ids.add(event.message.id)
        if created:
            album.ids.append(task["id"])
            remember(owner, album, task["id"])
        else:
            album.duplicates.append(task["id"])
        return
    if not created:
        await duplicate(owner, event, task)
        return
    receipt = Receipt(actor, [task["id"]])
    remember(owner, receipt, task["id"])
    async with receipt.lock:
        receipt.message = await event.reply(
            f"✅ 已接收并持久化\n任务：#{task['id']}\n文件：{task['file_name']}\n"
            f"大小：{format_bytes(task['file_size'])}\n状态：在排队\n无需重新转发，系统会自动处理。",
            parse_mode=None,
        )


def summary(owner, actor, members):
    from tg2cloud.telegram.planning import token_button
    ids, duplicates = members
    rows = owner.db.batch_states(actor, ids)
    done = [row for row in rows if row["state"] in {"completed", "confirmed"}]
    failed = [row for row in rows if row["state"] in FAILED_STATES]
    cancelled = sum(row["state"] == "cancelled" for row in rows)
    pending = len(ids) - len(done) - len(failed) - cancelled
    title = "批量转存进度" if pending else "批量转存结果"
    text = (f"{title}\n成功 {len(done)} · 失败 {len(failed)} · 取消 {cancelled} · 重复跳过 {len(duplicates)}"
            f"\n待完成 {pending} · 已转存 {format_bytes(sum(r['file_size'] for r in done))}")
    buttons = [token_button(owner, actor, "查看结果", ("receipt", members, 0))]
    if any(not row["cancel_requested"] and not needs_review(row) for row in failed):
        buttons.append(token_button(owner, actor, "重试失败", ("receipt-retry", members,
                         tuple((r["id"], r["updated_at"]) for r in failed if not r["cancel_requested"] and not needs_review(r)))))
    return text, [buttons], pending


async def acknowledge_album(owner, receipt, messages):
    if not (receipt.ids or receipt.duplicates) or not owner._authorized(receipt.actor):
        return
    async with receipt.lock:
        if receipt.message is not None:
            return
        text, buttons, _ = summary(owner, receipt.actor, receipt.members)
        # Metadata was persisted before any Telegram reply. Try another member
        # if the original message was deleted while the album was being read.
        candidates = [m for m in messages if m.id in receipt.reply_ids]
        for item in candidates[:2]:
            try:
                receipt.message = await item.reply(text, buttons=buttons, parse_mode=None)
                receipt.last_update = time.monotonic()
                return
            except Exception:  # noqa: BLE001 - never retry the transfer for a failed receipt
                owner.log.warning("媒体组回执未发送；请在最近任务核对。")


async def deliver(owner, actor, tid, message):
    """Edit only our own receipts; an unavailable edit falls back to a new notice."""
    receipt = getattr(owner, "_receipts", {}).get((actor, tid))
    if receipt is None:
        receipt = Receipt(actor, [tid])
        remember(owner, receipt, tid)
    async with receipt.lock:
        if not owner._authorized(actor):
            return
        task = owner.db.get(tid)
        if not task or task["sender_id"] != actor:
            return
        silent = False
        # Normal downloads also report success before upload. Keep error and retry alerts.
        if task["state"] in {"completed", "confirmed"} or (
            task["state"] == "waiting_upload" and not task.get("error")
        ):
            from tg2cloud.telegram.planning import store
            key = "manual" if task["read_identity"] == "bot" else "listener"
            silent = not store(owner).notice_options(actor)[key]
            if silent and receipt.message is None:
                return
        buttons = None
        if len(receipt.ids) + len(receipt.duplicates) > 1:
            recent = receipt.message is not None and time.monotonic() - receipt.last_update < 5
            if recent and task["state"] in {"queued", "waiting_upload"}:
                return
            text, buttons, pending = summary(owner, actor, receipt.members)
            if recent and pending and task["state"] in {"completed", "confirmed"}:
                return
        else:
            text = message
        try:
            if receipt.message is not None:
                try:
                    await receipt.message.edit(text, buttons=buttons, parse_mode=None)
                    return
                except MessageNotModifiedError:
                    return
                except Exception:  # noqa: BLE001 - a removed receipt must not hide a failure
                    receipt.message = None
            if not silent and owner._authorized(actor):
                receipt.message = await owner.client.send_message(actor, text, buttons=buttons, parse_mode=None)
        finally:
            receipt.last_update = time.monotonic()


async def cancelled(owner, tid):
    """If the final member was cancelled, finish its existing group receipt too."""
    actor = current_user(owner.settings.allowed_user_id)
    receipt = getattr(owner, "_receipts", {}).get((actor, tid))
    if not receipt or not owner._authorized(actor):
        return
    task = owner.db.get(tid)
    if task and task["state"] == "cancelled":
        try:
            await deliver(owner, actor, tid, f"任务 #{tid} 已取消。")
        except Exception:  # noqa: BLE001 - reporting must not change a completed cancellation
            owner.log.warning("任务 #%s 的取消回执未更新", tid)


async def callback(owner, event, actor, action, members, value):
    from tg2cloud.telegram.planning import output, task_link, token_button
    ids, duplicates = members
    # Once the user navigates into a receipt, never replace their detail view
    # with a late background edit. The next update can start a new receipt.
    receipts = getattr(owner, "_receipts", {})
    receipt = next((receipts[(actor, tid)] for tid in ids if (actor, tid) in receipts), None)
    if receipt:
        async with receipt.lock:
            if receipt.message is not None and getattr(receipt.message, "id", None) == getattr(event, "message_id", None):
                receipt.message = None
    if action == "receipt-retry":
        from tg2cloud.listening.management import batch_retry_blocker
        count = 0
        for tid, revision in value:
            task = owner.db.get(tid)
            if (tid in ids and task and task["sender_id"] == actor and task["state"] in FAILED_STATES
                    and task["updated_at"] == revision and not batch_retry_blocker(owner, actor, task)):
                count += int(owner._retry_task(task))
        await output(event, f"已重新排队 {count} 项，状态变化或不可重试的任务保持原样。",
                     [[token_button(owner, actor, "查看结果", ("receipt", members, 0))]])
        return
    all_ids = [(tid, False) for tid in ids] + [(tid, True) for tid in duplicates]
    rows, lines = [], [f"批次详情 · 第 {value // PAGE + 1} 页"]
    for tid, skipped in all_ids[value:value + PAGE]:
        task = owner.db.get(tid)
        if not task or task["sender_id"] != actor:
            continue
        label = "重复 · 原任务" if skipped else owner._task_label(task)
        lines.append(f"#{tid} · {label}\n{task['file_name'][:80]}")
        rows.append([task_link(owner, f"查看 #{tid}", tid, ("返回批次", ("receipt", members, value)))])
    nav = []
    if value:
        nav.append(token_button(owner, actor, "上一页", ("receipt", members, value - PAGE)))
    if value + PAGE < len(all_ids):
        nav.append(token_button(owner, actor, "下一页", ("receipt", members, value + PAGE)))
    if nav:
        rows.append(nav)
    rows.append([Button.inline("返回系统状态", data=b"menu:home")])
    await output(event, "\n\n".join(lines), rows)
