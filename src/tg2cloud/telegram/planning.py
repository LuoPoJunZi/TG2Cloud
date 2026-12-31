"""Optional transfer previews and administrator listening UI; no attachment capture."""

from __future__ import annotations

import json
import secrets
import time
from contextvars import ContextVar
from dataclasses import dataclass, replace

from telethon import Button
from telethon.errors import MessageNotModifiedError

from tg2cloud.domain.actors import current_user
from tg2cloud.domain.planning import PlanningError, name_plan, profile
from tg2cloud.domain.source_directories import description
from tg2cloud.listening import account, rules
from tg2cloud.monitoring.observations import poll_stale
from tg2cloud.persistence.plans import Plans
from tg2cloud.telegram.views import format_bytes


def store(owner):
    return Plans(owner.db, owner.settings.allowed_user_id)


def interactions(owner):
    if not hasattr(owner, "_plan_interactions"):
        owner._plan_interactions = {}
    now = time.monotonic()
    owner._plan_interactions = {
        k: v for k, v in owner._plan_interactions.items() if v[0] > now
    }
    return owner._plan_interactions


@dataclass(frozen=True)
class Navigation:
    """Return locations belong to this button chain, never a user's last click."""
    source_page: int = 0
    source_query: str = ""
    pending_after: int = 0
    pending_parent: str = ""
    task_back: tuple = ()


_START = Navigation()
_navigation = ContextVar("bot_navigation", default=_START)


def contextual(action, **changes):
    location = replace(_navigation.get(), **changes)
    return ("context", location, action) if location != _START else action


def token_button(owner, actor, label, action, **changes):
    if not hasattr(owner, "_plan_buttons"):
        owner._plan_buttons = {}
    now = time.monotonic()
    owner._plan_buttons = {k: v for k, v in owner._plan_buttons.items() if v[0] > now}
    if len(owner._plan_buttons) >= 1024:
        # Keep buttons already generated for this page usable.
        for old in tuple(owner._plan_buttons)[:128]:
            del owner._plan_buttons[old]
    token = secrets.token_hex(8)
    owner._plan_buttons[token] = (now + 300, actor, contextual(action, **changes))
    return Button.inline(label, data=("planui:" + token).encode())


def task_link(owner, label, task_id, back):
    actor = current_user(owner.settings.allowed_user_id)
    return token_button(owner, actor, label, ("task-link", f"task:view:{task_id}".encode()), task_back=back)


def task_navigation(owner, buttons):
    """Keep the originating list across refreshes and confirmations."""
    back = _navigation.get().task_back
    if not back or not buttons:
        return buttons
    actor = current_user(owner.settings.allowed_user_id)

    def bind(button):
        payload = getattr(button, "data", None) or getattr(getattr(button, "type", None), "data", b"")
        if payload == b"queue:1":
            if back[0] == "queue":
                return Button.inline("返回任务列表", data=f"queue:{back[1]}".encode())
            return token_button(owner, actor, back[0], back[1], task_back=())
        if payload.startswith(b"task:"):
            return token_button(owner, actor, button.text, ("task-link", payload))
        return button

    return [[bind(b) for b in row] for row in buttons]


async def output(event, text, buttons=None):
    # Telethon supports reply on messages and edit on callbacks. Plain text, no markup injection.
    # Telegram limits text by UTF-16 units. Long names/feedback must not make
    # an already-persisted operation look like it failed to the user.
    chunks, part, units = [], [], 0
    for char in text:
        width = 2 if ord(char) > 0xFFFF else 1
        if units + width > 3500:
            chunks.append("".join(part))
            part, units = [], 0
        part.append(char)
        units += width
    chunks.append("".join(part))
    for index, chunk in enumerate(chunks):
        keyboard = buttons if index == len(chunks) - 1 else None
        if index == 0:
            send = event.edit if hasattr(event, "data") else event.reply
        else:
            send = event.respond
        try:
            await send(chunk, buttons=keyboard, parse_mode=None)
        except MessageNotModifiedError:
            if index != 0 or not hasattr(event, "data"):
                raise
            continue


async def ask(owner, event, action, prompt):
    actor = current_user(owner.settings.allowed_user_id)
    pending_input = (time.monotonic() + 300, contextual(action))
    interactions(owner)[actor] = pending_input
    back = ("source", action[1]) if action[0] == "tools-name" else ("listen",) if action[0] == "add" else ("view", action[1]) if action[0] == "rename" else ("settings",)
    if action[0] == "retention-hours":
        back = ("retention", "home")
    elif action[0] == "source-search":
        back = ("listen",)
    elif action[0] == "source-note":
        back = ("source", action[1])
    elif action[0] == "batch-name":
        back = ("pending", _navigation.get().pending_after)
    await output(event, prompt + "\n5 分钟内回复文本。发送附件仍正常转存。",
                 [[token_button(owner, actor, "取消填写", ("cancelinput", back, pending_input))]])


async def plan_card(owner, event, plan):
    actor = current_user(owner.settings.allowed_user_id)
    value = plan["payload"]
    rows = []
    if plan["status"] == "pending":
        key = (plan["id"], plan["revision"])
        rows = [
            [
                token_button(owner, actor, "确认转存", ("approve", *key)),
                token_button(owner, actor, "修改名称", ("rename", *key)),
            ],
            [
                token_button(owner, actor, "选择目录", ("directory", *key)),
                token_button(owner, actor, "忽略本次", ("ignore", *key)),
            ],
            [token_button(owner, actor, "批次操作", ("batch", *key))],
        ]
    status = {"pending": "待确认", "submitted": "已入队", "ignored": "已忽略", "expired": "已过期"}.get(plan["status"], "状态待核对")
    directory = value["directory_override"]
    directory = "现有分类与默认目录" if directory is None else directory or "Bot 保存目录（无附加子目录）"
    text = (
        f"📦 转存计划 #{plan['id']}\n状态：{status}\n原名：{value['original_file_name'] or '无原名'}"
        f"\n候选：{value['file_name']}\n目录：{directory}"
        f"\n大小：{format_bytes(value['file_size'])}\n依据：{value['basis']}"
    )
    if plan["source"] is not None:
        source = store(owner).source(actor, plan["source"])
        text += f"\n监听来源：{source['title']}\n规则快照：版本 {value['source_revision']}；按接收时的规则匹配"
    rows.append([token_button(owner, actor, "返回待确认列表", ("pending", _navigation.get().pending_after))])
    await output(event, text, rows)


async def submit(owner, actor, plan_id, revision):
    repo = store(owner)
    p = repo.get(actor, plan_id)
    if p["payload"]["target_base"] != owner.settings.cd2_target:
        raise ValueError("Bot 上传根目录已变化；请重新建立计划，不自动切换目录")
    if p["source"] is not None and p["status"] == "pending":
        from tg2cloud.listening.service import CheckedSource

        owner.listener.require_admin(actor)
        data = p["payload"]
        reader = CheckedSource(
            owner.listener,
            {
                "sender_id": actor,
                "read_identity": p["identity"],
                "source_id": p["source"],
                "chat_id": p["chat"],
                "message_id": p["message"],
                "media_key": data["media_key"],
            },
        )
        await reader.get_messages(p["chat"], ids=p["message"])
    return repo.submit(actor, plan_id, revision)


async def pending(owner, event, after=0):
    actor = current_user(owner.settings.allowed_user_id)
    repo = store(owner)
    plans, has_more = repo.pending_page(actor, after)
    if after and not plans:
        after = 0
        plans, has_more = repo.pending_page(actor)
    parent = _navigation.get().pending_parent or ("listen" if actor == owner.settings.allowed_user_id else "settings")
    buttons = [
        [
            token_button(
                owner,
                actor,
                f"#{p['id']} {p['payload']['file_name'][:25]}",
                ("view", p["id"]), pending_after=after, pending_parent=parent,
            )
        ]
        for p in plans
    ]
    if has_more:
        buttons.append(
            [token_button(owner, actor, "下一页", ("pending", plans[-1]["id"]))]
        )
    if after:
        buttons.append([token_button(owner, actor, "回到第 1 页", ("pending", 0))])
    buttons.append([token_button(owner, actor, "返回监听管理" if parent == "listen" else "返回转存设置",
                                 (parent,), pending_after=0, pending_parent="")])
    await output(
        event,
        "待确认转存\n\n"
        + (
            "选择计划；最多保留 7 天，确认前不下载、不预留额度。"
            if plans
            else "暂无待确认记录。"
        ),
        buttons,
    )


TASK_FILTERS = {
    "排队等待": ("queued", "reserved"),
    "下载中": ("downloading",),
    "等待上传": ("downloaded", "waiting_upload"),
    "上传与复验": ("uploading", "streaming", "verifying", "finalizing", "cleanup_pending"),
    "转存完成": ("completed", "confirmed"),
    "转存失败": ("download_failed", "upload_failed_retained", "verification_failed_retained"),
    "下载失败": ("download_failed",),
    "上传或校验失败": ("upload_failed_retained", "verification_failed_retained"),
    "已取消": ("cancelled",),
}


async def task_filter(owner, event, actor, page, label="", cursors=()):
    from tg2cloud.telegram.views import QUEUE_PAGE_SIZE
    if not label:
        options = [token_button(owner, actor, name, ("task-filter", page, name)) for name in TASK_FILTERS]
        rows = [options[i:i + 2] for i in range(0, len(options), 2)]
        rows[-1].append(Button.inline("全部任务", data=b"queue:1"))
        rows.append([Button.inline("返回最近任务", data=f"queue:{page}".encode())])
        await output(event, "筛选任务\n仅显示你自己的任务。", rows)
        return
    items = owner.db.filtered_tasks(actor, TASK_FILTERS[label], cursors[-1] if cursors else 0)
    tasks = items[:QUEUE_PAGE_SIZE]
    back = ("返回筛选结果", ("task-filter", page, label, cursors))
    rows = owner._task_links(tasks, back)
    nav = []
    if cursors:
        nav.append(token_button(owner, actor, "上一页", ("task-filter", page, label, cursors[:-1])))
    if len(items) > QUEUE_PAGE_SIZE:
        nav.append(token_button(owner, actor, "下一页", ("task-filter", page, label, (*cursors, tasks[-1]["id"]))))
    if nav:
        rows.append(nav)
    if actor == owner.settings.allowed_user_id and label in {"转存失败", "下载失败"} and tasks:
        rows.append([token_button(owner, actor, "预览归档来源不可读任务", ("source-archive", page, label, cursors))])
    rows.append([token_button(owner, actor, "重新筛选", ("task-filter", page)),
                 Button.inline("返回最近任务", data=f"queue:{page}".encode())])
    context = owner._wait_context(tasks)
    body = "\n\n".join(owner._format_queue_task(t, context=context) for t in tasks)
    await output(event, f"{label} · 第 {len(cursors) + 1} 页\n\n" + (body or "暂无匹配任务。"), rows)


async def check_staging(owner, event, actor, tid, revision, confirm=False):
    from tg2cloud.domain.classification import check_scope
    from tg2cloud.domain.errors import needs_review
    from tg2cloud.domain.states import FAILED_STATES
    from tg2cloud.transfer.recovery import _owned_unprotected_staging

    task = owner.db.get(tid)
    if (not task or task["sender_id"] != actor or task["updated_at"] != revision
            or owner.settings.storage_backend != "clouddrive2" or not needs_review(task)
            or task["state"] not in FAILED_STATES or task["cancel_requested"]
            or task.get("remote_final_path") or task.get("target_base") != owner.settings.cd2_target):
        raise PlanningError("暂存记录或保存目录已变化，请重新打开任务。")
    path = task.get("remote_temp_path") or ""
    if task.get("read_identity", "bot") != "bot":
        from tg2cloud.listening.management import live
        source = live(owner, actor, task["source_id"])
        client = owner.listener.client
        if task["read_identity"] != f"listener:{source['account']}" or task["chat_id"] != source["chat"]:
            raise PlanningError("监听账号或来源已变化。")
    if not _owned_unprotected_staging(owner, tid, path) or task.get("remote_path") not in (None, "", path):
        raise PlanningError("暂存归属无法确认，请手动核对。")
    try:
        check_scope(task, owner.settings)
        size = await owner.rclone.remote_size(path) if await owner.rclone.exists(path) else None
    except (RuntimeError, OSError, ValueError):
        raise PlanningError("暂存大小查询失败，请检查网关后重试。") from None
    if task.get("read_identity", "bot") != "bot":
        live(owner, actor, task["source_id"], source["revision"], client)
    if (owner.db.get(tid) or {}).get("updated_at") != revision:
        raise PlanningError("查询期间任务已变化，请刷新详情。")
    buttons = [[Button.inline("返回详情", data=f"task:view:{tid}".encode())]]
    if size is None:
        text = "未找到原暂存文件。若已手动移动，请先核对目标目录，避免重复转存。"
    elif size != task["file_size"] or size <= 0:
        text = f"暂存 {format_bytes(size)}，预期 {format_bytes(task['file_size'])}。大小不符，不移动。"
    elif not owner._local_complete(task) and (task.get("local_path") or task["transfer_mode"] != "stream"):
        text = "本地副本状态异常，请单独核对。"
    elif not confirm:
        text = (f"任务 #{tid} 暂存与预期等大（{size} 字节），未校验内容。\n"
                "确认后将复验并移至原计划目录，遇到同名文件会另取名称。请先排除手动移动或重复保存。")
        buttons.insert(0, [token_button(owner, actor, "确认复验并归档", ("check-staging", tid, revision, True))])
    else:
        if (tid in owner.download_tasks or tid in owner.upload_tasks or tid in getattr(owner, "_cancelling", set())
                or not owner.db.requeue(tid, sender_id=actor, expected_updated_at=revision,
                                        local_complete=owner._local_complete(task), reuse_staging=path)):
            raise PlanningError("任务或配额已变化，请刷新详情。")
        text = "已加入暂存复验队列，结果以任务详情为准。"
    await output(event, text, task_navigation(owner, buttons))


async def settings(owner, event, notice=""):
    actor = current_user(owner.settings.allowed_user_id)
    prefs = store(owner).preferences(actor)
    from tg2cloud.telegram.editor import MODES

    rows = [
        [
            token_button(
                owner,
                actor,
                "切换确认模式",
                ("confirmation", not prefs["confirmation"]),
            ),
            token_button(owner, actor, "命名设置", ("preferences",)),
        ],
        [
            token_button(owner, actor, "待确认列表", ("pending", 0), pending_parent="settings"),
            token_button(owner, actor, "修正记录", ("feedback",)),
        ],
    ]
    if actor == owner.settings.allowed_user_id:
        rows.append([
            token_button(owner, actor, "目录别名管理", ("aliases",)),
            token_button(owner, actor, "失败保留管理", ("retention", "home")),
        ])
    rows.append([token_button(owner, actor, "通知设置", ("notice",)),
                 Button.inline("返回系统状态", data=b"menu:home")])
    await output(
        event,
        (notice + "\n\n" if notice else "") + "转存设置\n确认模式："
        + ("开启" if prefs["confirmation"] else "关闭（默认自动转存）")
        + "\n命名模式："
        + MODES[prefs["profile"]["mode"]]
        + "\n仅影响新计划；已入队任务保持原名称和目录。",
        rows,
    )


SOURCE_PAGE_SIZE = 8


def source_status(source, account_state, now, enabled_count=1):
    detail = source["status"]
    if "目录创建未完成" in detail or "配置无效" in detail:
        return "待修复"
    if not source["enabled"]:
        return "权限异常" if "拒绝" in detail or "无法解析" in detail else "暂停"
    if not account_state["enabled"] or source["account"] != account_state.get("account"):
        return "账号不可用"
    if source["next_retry"] > now:
        return "重试中"
    if poll_stale(source["polled_at"], source["next_retry"], now, enabled_count):
        return "轮询延迟"
    return "启用"


async def listening(owner, event, page=None, query=None):
    actor = current_user(owner.settings.allowed_user_id)
    owner.listener.require_admin(actor)
    value = account.state(owner.db)
    repo = store(owner)
    sources = repo.sources(actor)
    notes = repo.source_notes(actor)
    query = _navigation.get().source_query if query is None else query
    total = len(sources)
    enabled_count = sum(bool(s["enabled"]) for s in sources)
    gaps = sum(bool(s["gap"]) for s in sources)
    now = time.time()
    if query:
        keyword = rules.norm(query)
        sources = [s for s in sources if any(keyword in rules.norm(field) for field in
                   (s["title"], notes.get(s["id"], ""), str(s["chat"])))]
    pages = max(1, (len(sources) + SOURCE_PAGE_SIZE - 1) // SOURCE_PAGE_SIZE)
    page = min(_navigation.get().source_page if page is None else page, pages - 1)
    active = sum(bool(s["enabled"]) for s in sources)
    text = "监听管理（仅管理员）\n\n账号：" + value["status"]
    if value.get("cooldown_until", 0) > now:
        text += f"（约 {int(value['cooldown_until'] - now) + 1} 秒后自动重试）"
    if gaps:
        text += f"\n历史缺口 {gaps} 个来源，可能有遗漏"
    rows = []
    if value.get("account"):
        enabled = value["enabled"]
        actions = [token_button(owner, actor, "添加来源", ("add",), source_page=page)] if enabled else []
        actions.append(token_button(owner, actor, "待确认列表", ("pending", 0), source_page=page, pending_parent="listen"))
        rows.append(actions)
        rows.append([token_button(owner, actor, "停用监听账号" if enabled else "启用监听账号",
                                  ("account-disable-offer", value["account"]) if enabled else ("account", True, value["account"]),
                                  source_page=page),
                     token_button(owner, actor, "刷新状态", ("listen", page), source_query=query)])
    else:
        text += "\n在 VPS 的 tg2cloud 选择「频道监听管理 → 登录监听账号」，登录后刷新。"
        rows.append([token_button(owner, actor, "刷新状态", ("listen", page), source_query=query)])
    if query:
        text += f"\n搜索「{query}」· 匹配 {len(sources)} 个"
        rows.append([token_button(owner, actor, "重新搜索", ("search-source",)),
                     token_button(owner, actor, "全部来源", ("listen", 0, ""), source_query="")])
    elif total:
        rows[-1].append(token_button(owner, actor, "搜索来源", ("search-source",), source_page=page))
    if gaps:
        rows.append([token_button(owner, actor, "历史缺口", ("listen-tool", "gaps", 0), source_page=page)])
    if value.get("account"):
        queue_button = token_button(owner, actor, "监听队列", ("listen-tool", "queue"), source_page=page)
        if gaps:
            rows[-1].append(queue_button)
        else:
            rows.append([queue_button])
    if sources:
        text += f"\n来源 {len(sources)} 个 · 启用 {active} · 暂停 {len(sources) - active}"
        if pages > 1:
            text += f"\n第 {page + 1} / {pages} 页"
        start = page * SOURCE_PAGE_SIZE
        for source in sources[start:start + SOURCE_PAGE_SIZE]:
            status = source_status(source, value, now, enabled_count)
            rows.append([token_button(owner, actor, notes.get(source["id"], source["title"])[:30] + " · " + status,
                                      ("source", source["id"]), source_page=page, source_query=query)])
        nav = []
        if page:
            nav.append(token_button(owner, actor, "上一页", ("listen", page - 1), source_query=query))
        if page + 1 < pages:
            nav.append(token_button(owner, actor, "下一页", ("listen", page + 1), source_query=query))
        if nav:
            rows.append(nav)
    rows.append([Button.inline("返回系统状态", data=b"menu:home")])
    await output(event, text, rows)


async def added_source(owner, event, source):
    from tg2cloud.listening.management import destination
    from tg2cloud.telegram.editor import rule_summary
    actor = current_user(owner.settings.allowed_user_id)
    sid, rev = source["id"], source["revision"]
    if "目录创建未完成" in source["status"]:
        await source_card(owner, event, sid)
        return
    config = source["config"]
    text = (f"已添加来源 · 暂停中\n{source['title']}\n\n" + rule_summary(config["rules"], compact=True)
            + "\n视频目录：" + destination(owner, actor, source)
            + "\n\n启用后只处理新附件。确认转存会先加入待确认列表。")
    await output(event, text, [
        [token_button(owner, actor, "启用自动转存", ("source-enable", sid, rev, True, False)),
         token_button(owner, actor, "启用确认转存", ("source-enable", sid, rev, True, True))],
        [token_button(owner, actor, "修改筛选规则", ("rules", sid, rev)),
         token_button(owner, actor, "暂不启用", ("listen",))],
    ])


async def source_card(owner, event, source_id, notice=""):
    actor = current_user(owner.settings.allowed_user_id)
    owner.listener.require_admin(actor)
    repo = store(owner)
    s, stats = repo.source_overview(actor, source_id)
    enabled_count = len(owner.db.monitoring.listener_sample()[2])
    sid, rev = s["id"], s["revision"]
    note = repo.source_notes(actor).get(sid, "")
    buttons = [
        [
            token_button(
                owner,
                actor,
                "暂停" if s["enabled"] else "启用",
                ("source-enable", sid, rev, False) if s["enabled"] else ("resume-options", sid, rev),
            ),
            token_button(owner, actor, "测试规则", ("test", sid)),
        ],
        [
            token_button(owner, actor, "筛选规则", ("rules", sid, rev)),
            token_button(owner, actor, "命名方案", ("profile", sid, rev)),
        ],
        [
            token_button(owner, actor, "保存目录", ("source-directory", sid, rev)),
            token_button(owner, actor, "切换自动与确认", ("source-confirm", sid, rev)),
        ],
    ]
    buttons += [[token_button(owner, actor, "规则方案", ("listen-tool", "templates", sid)),
                 token_button(owner, actor, "失败恢复", ("listen-tool", "failures", sid))],
                [token_button(owner, actor, "历史补拉", ("listen-tool", "history", sid)),
                 token_button(owner, actor, "修改备注" if note else "设置备注", ("note-source", sid, rev, note))]]
    if s["gap"]:
        buttons.append([token_button(owner, actor, "核对历史缺口", ("listen-tool", "gap", sid))])
    if "目录创建未完成" in s["status"]:
        buttons.append([token_button(owner, actor, "重试创建目录", ("source-directory-retry", sid, rev))])
    buttons.append([token_button(owner, actor, "命名规则历史与撤销", ("history", sid))])
    from tg2cloud.listening.management import destination
    from tg2cloud.telegram.editor import MODES, rule_summary
    buttons.append([token_button(owner, actor, "删除来源", ("delete-offer", sid, rev)),
                    token_button(owner, actor, "返回监听管理", ("listen",))])

    try:
        directory_preview = destination(owner, actor, s)
    except ValueError:
        directory_preview = "目录绑定待核对，请检查保存目录"
    wait_summary = owner.listener.wait_summary(source_id=sid)
    summary = (
        f"收到 {stats.received} · 附件 {stats.attachments} · 匹配 {stats.matched} "
        f"· 跳过 {stats.received - stats.matched} · 待确认 {stats.waiting} · 入队 {stats.results.get('已入队', 0)}"
    )
    await output(
        event,
        (notice + "\n\n" if notice else "") + f"来源 #{sid}：{s['title']}" + (f"\n备注：{note}" if note else "")
        + f"\n状态：{source_status(s, account.state(owner.db), time.time(), enabled_count)}"
        + (" · 历史缺口待核对" if s["gap"] else "")
        + ("\n" + s["status"] if "缺口" not in s["status"] and s["status"] not in {"正常监听", "暂停"} else "")
        + f"\n规则版本：{rev}\n模式：{'确认后转存' if s['config']['confirmation'] else '自动转存'}"
        f"\n目录：{description(s['config'])}\n视频保存预览：{directory_preview}\n"
        + rule_summary(s['config']['rules'], compact=True) + "\n命名：" + MODES[s['config']['profile']['mode']]
        + ("\n" + wait_summary if wait_summary else "")
        + f"\n{summary}\n最近接收：" + ("；".join(f"{key} {value}" for key, value in stats.results.items()) or "暂无记录"),
        buttons,
    )


async def command(owner, event, text):
    command = text.split()[0].split("@")[0].lower()
    if command not in {"/listen", "/pending", "/transfer", "/cancelinput"}:
        return False
    actor = current_user(owner.settings.allowed_user_id)
    try:
        store(owner).authorize(actor, admin=command == "/listen")
        interactions(owner).pop(actor, None)
        if command == "/listen":
            await listening(owner, event)
        elif command == "/pending":
            await pending(owner, event)
        elif command == "/transfer":
            await settings(owner, event)
        else:
            await output(event, "已取消文本设置；转存任务保持不变。")
    except (ValueError, PermissionError):
        await output(event, "无权操作，或设置暂不可用；请刷新菜单。")
    return True


async def callback(owner, event):
    raw = bytes(event.data)
    if raw == b"menu:listen":
        await event.answer()
        interactions(owner).pop(current_user(owner.settings.allowed_user_id), None)
        try:
            await listening(owner, event)
        except PermissionError:
            await output(event, "此功能仅限管理员。", owner._user_home_buttons())
        return True
    if raw == b"menu:transfer":
        await event.answer()
        interactions(owner).pop(current_user(owner.settings.allowed_user_id), None)
        await settings(owner, event)
        return True
    if raw == b"menu:retention-history":
        from tg2cloud.telegram import retention
        if current_user(owner.settings.allowed_user_id) != owner.settings.allowed_user_id:
            await event.answer("此功能仅限管理员。", alert=True)
            return True
        await event.answer()
        await retention.callback(owner, event, ("history",))
        return True
    if not raw.startswith(b"planui:"):
        return False
    actor = current_user(owner.settings.allowed_user_id)
    token = raw[7:].decode("ascii", errors="replace")
    record = getattr(owner, "_plan_buttons", {}).get(token)
    if not record or record[0] < time.monotonic() or record[1] != actor:
        await event.answer("按钮已失效或无权使用，请重新打开菜单。", alert=True)
        return True
    # Consume only for the authorized actor. Concurrent clicks cannot perform two writes.
    owner._plan_buttons.pop(token, None)
    action = record[2]
    location = _START
    if action[0] == "context":
        _, location, action = action
    reset = _navigation.set(location)
    try:
        if action[0] == "task-link":
            await owner._handle_callback(event, payload=action[1])
            return True
        feedback = {"test": "正在测试规则…", "source-enable": "正在核对来源…", "bulk-enable": "正在逐项核验…",
                    "batch-approve": "正在核对本批任务…"}
        if action[0] == "editor" and action[3] == "recent":
            await event.answer("正在测试草稿…")
        elif action[0] in feedback:
            await event.answer(feedback[action[0]])
        else:
            await event.answer()
        return await _dispatch(owner, event, actor, action)
    finally:
        _navigation.reset(reset)


async def _dispatch(owner, event, actor, command):
    action, *args = command
    repo = store(owner)
    try:
        repo.authorize(actor)
        if action in {
            "listen",
            "add",
            "account",
            "account-disable-offer",
            "source",
            "source-enable",
            "resume-options", "resume-cursor",
            "bulk-enable", "bulk-enable-offer", "note-source", "search-source",
            "test",
            "test-results",
            "rules",
            "profile",
            "source-directory", "source-directory-retry",
            "source-confirm",
            "delete-offer",
            "delete",
            "history",
            "restore-rule",
            "restore-offer",
            "save-feedback",
        }:
            owner.listener.require_admin(actor)
        if action in {"listen", "settings", "source", "pending", "view"}:
            interactions(owner).pop(actor, None)
        if action == "notice":
            from tg2cloud.telegram import notices
            await notices.settings(owner, event, actor, *args)
        elif action == "task-filter":
            await task_filter(owner, event, actor, *args)
        elif action == "check-staging":
            await check_staging(owner, event, actor, *args)
        elif action == "source-archive":
            if actor != owner.settings.allowed_user_id:
                raise PermissionError("此操作仅限管理员")
            page = args[0]
            label = args[1] if len(args) > 1 else ""
            cursors = args[2] if len(args) > 2 else ()
            candidates = owner.db.list_cleanable_download_failures(sender_id=actor, source_only=True)
            snapshots = [(t["id"], t["updated_at"]) for t in candidates]
            back_action = ("task-filter", page, label, cursors) if label else ("task-filter", page)
            rows = [[token_button(owner, actor, "返回筛选", back_action)]]
            if snapshots:
                rows.insert(0, [token_button(owner, actor, "确认归档", ("source-archive-confirm", snapshots, page, label, cursors))])
            await output(event, f"可归档来源不可读任务 {len(snapshots)} 项（所有来源，最多 100 项）。"
                         "\n仅归档无本地副本及远端记录的失败任务，保留历史，不删除文件。\n"
                         + "、".join(f"#{tid}" for tid, _ in snapshots), rows)
        elif action == "source-archive-confirm":
            if actor != owner.settings.allowed_user_id:
                raise PermissionError("此操作仅限管理员")
            snapshots = args[0]
            page = args[1] if len(args) > 1 else 1
            label = args[2] if len(args) > 2 else ""
            cursors = args[3] if len(args) > 3 else ()
            back_action = ("task-filter", page, label, cursors) if label else ("task-filter", page)
            cancelling = getattr(owner, "_cancelling", None)
            if cancelling is None:
                cancelling = set()
                owner._cancelling = cancelling
            from tg2cloud.telegram import notices
            count = 0
            for tid, updated in snapshots:
                if tid in owner.download_tasks or tid in owner.upload_tasks or tid in cancelling:
                    continue
                cancelling.add(tid)
                try:
                    if owner.db.cancel_clean_download_failure(tid, sender_id=actor, expected_updated_at=updated):
                        count += 1
                        await notices.cancelled(owner, tid)
                finally:
                    cancelling.discard(tid)
            await output(event, f"已归档 {count} 项，跳过 {len(snapshots) - count} 项，文件未改动。",
                         [[token_button(owner, actor, "返回筛选", back_action)]])
        elif action in {"receipt", "receipt-retry"}:
            from tg2cloud.telegram import notices
            await notices.callback(owner, event, actor, action, *args)
        elif action == "search-results":
            await owner._command_search(event, args[0], edit=True)
        elif action == "retention":
            from tg2cloud.telegram import retention
            await retention.callback(owner, event, args)
        elif action == "listen-tool":
            from tg2cloud.telegram import listening_tools
            await listening_tools.callback(owner, event, args)
        elif action == "reopen-input":
            from tg2cloud.telegram import editor
            form, sid, key, operation, group = args
            if interactions(owner).get(actor) or editor.drafts(owner).get(actor):
                raise PlanningError("已有新的编辑页面，请在最新页面继续。")
            revision = repo.source(actor, sid)["revision"] if sid is not None else None
            await editor.start(owner, event, form, sid, revision, retry=(key, operation, group))
        elif action == "editor":
            from tg2cloud.telegram import editor
            await editor.callback(owner, event, args)
        elif action == "settings":
            await settings(owner, event)
        elif action == "cancelinput":
            active = interactions(owner).get(actor)
            if active is not None and (len(args) < 2 or active is not args[1]):
                await output(event, "填写页面已变化，请使用最新提示。",
                             [[Button.inline("返回系统状态", data=b"menu:home")]])
                return True
            interactions(owner).pop(actor, None)
            return await _dispatch(owner, event, actor, args[0])
        elif action in {"rules", "profile", "source-directory", "source-confirm", "preferences", "aliases"}:
            from tg2cloud.telegram import editor
            kind = {"rules": "rules", "profile": "profile", "source-directory": "directory",
                    "source-confirm": "mode", "preferences": "personal", "aliases": "aliases"}[action]
            await editor.start(owner, event, kind, *args)
        elif action == "listen":
            await listening(owner, event, *args)
        elif action == "account-disable-offer":
            await output(
                event,
                "确认停用监听账号？停用后将暂停所有来源的新接收，已入队任务不受影响。",
                [
                    [token_button(owner, actor, "确认停用监听账号", ("account", False, args[0]))],
                    [token_button(owner, actor, "取消返回", ("listen",))],
                ],
            )
        elif action == "account":
            current = account.state(owner.db)
            if not current.get("account") or current["account"] != args[1] or current["enabled"] == args[0]:
                await listening(owner, event)
                return True
            account.write_state(owner.db, expected=current, enabled=args[0],
                                status="等待连接" if args[0] else "已停用")
            await listening(owner, event)
        elif action == "search-source":
            await ask(owner, event, ("source-search",), "请输入来源名称、备注或聊天 ID。")
        elif action == "note-source":
            await ask(owner, event, ("source-note", *args), "请输入备注（最多 30 个字），发送“清空”移除。仅影响管理界面。")
        elif action == "bulk-enable-offer":
            ready, confirmation = args
            mode_label = "确认转存" if confirmation else "自动转存"
            await output(
                event,
                f"确认将本次 {len(ready)} 个新来源全部设为{mode_label}？"
                + ("符合规则的新附件将直接入队下载。" if not confirmation else "新附件将先加入待确认列表。"),
                [
                    [token_button(owner, actor, "确认全部启用", ("bulk-enable", ready, confirmation))],
                    [token_button(owner, actor, "取消返回", ("listen",))],
                ],
            )
        elif action == "bulk-enable":
            from tg2cloud.telegram.sources import bulk
            await bulk(owner, event, actor, args[0], confirmation=args[1])
        elif action == "add":
            await ask(
                owner,
                event,
                ("add",),
                "发送已加入来源的 @用户名、聊天 ID 或链接，每行一个，最多 10 个。自动创建来源目录，按类型归档。添加后暂停、确认后转存。默认仅视频、至少 50 MB，排除广告、内部群、搜索引擎。",
            )
        elif action == "source":
            await source_card(owner, event, args[0])
        elif action == "source-directory-retry":
            source = repo.source(actor, args[0])
            if source["revision"] != args[1]:
                raise PlanningError("来源已变化，请刷新")
            await owner.listener.prepare_directory(actor, source)
            await source_card(owner, event, args[0])
        elif action == "resume-options":
            sid, rev = args
            await output(event, "请选择监听起点。接续最多回看 6 小时，按当前规则处理，自动模式可能直接入队。"
                         "\n从现在开始会跳过暂停期间的消息。两种方式均保留历史缺口提醒。",
                         [[token_button(owner, actor, "接续上次进度", ("resume-cursor", sid, rev))],
                          [token_button(owner, actor, "从现在开始", ("source-enable", sid, rev, True))],
                          [token_button(owner, actor, "取消返回", ("source", sid))]])
        elif action == "resume-cursor":
            from tg2cloud.telegram.sources import enable
            await enable(owner, actor, *args, resume=True)
            await source_card(owner, event, args[0], "已启用，按上次进度接续，最多回看 6 小时。")
        elif action in {"source-enable", "delete"}:
            sid, rev = args[:2]
            s = repo.source(actor, sid)
            if s["revision"] != rev or s["deleted"]:
                raise PlanningError("来源已变化，请重新打开。")
            if action == "source-enable" and args[2]:
                from tg2cloud.telegram.sources import enable
                await enable(owner, actor, sid, rev, args[3] if len(args) == 4 else None)
            else:
                repo.change_source(actor, sid, rev, enabled=False, delete=action == "delete")
            if action == "delete":
                await listening(owner, event)
            else:
                await source_card(owner, event, sid, "已启用监听。" if args[2] else "已暂停监听。")
        elif action == "delete-offer":
            sid, rev = args
            queued_ids = repo.pending_downloads(actor, sid)
            rows = [[token_button(owner, actor, "仅删除来源，保留任务", ("delete", sid, rev))]]
            if queued_ids:
                rows.append([token_button(owner, actor, f"删除并取消 {len(queued_ids)} 项排队",
                                          ("listen-tool", "cancel-backlog", sid, rev, queued_ids, True))])
            rows.append([token_button(owner, actor, "取消返回来源", ("source", sid))])
            await output(event, "确认删除此监听来源？停止接收并忽略待确认计划。\n"
                         "仅可取消尚未开始的排队任务，保留进行中任务、本地和云端文件。", rows)
        elif action in {"test", "test-results"}:
            from tg2cloud.telegram.listening_tools import test_page
            sid = args[0]
            if action == "test":
                rev = repo.source(actor, sid)["revision"]
                results = await owner.listener.test(actor, sid)
                page = 0
            else:
                _, rev, results, page = args
            source = repo.source(actor, sid)
            if source["deleted"] or source["revision"] != rev:
                raise PlanningError("规则已变化，请重新测试。")
            def turn(label, number):
                return token_button(owner, actor, label, ("test-results", sid, rev, results, number))
            def original(tid):
                return task_link(owner, f"查看原任务 #{tid}", tid,
                                 ("返回测试结果", ("test-results", sid, rev, results, page)))
            text, rows = test_page(results, page, turn, original)
            rows.append([token_button(owner, actor, "修改规则", ("rules", sid, rev)),
                         token_button(owner, actor, "返回来源", ("source", sid))])
            await output(event, "规则测试（只读，不创建任务）\n" + text, rows)
        elif action == "pending":
            await pending(owner, event, args[0])
        elif action == "view":
            await plan_card(owner, event, repo.get(actor, args[0]))
        elif action in {"approve", "ignore", "rename", "directory", "batch"}:
            plan = repo.get(actor, args[0])
            if plan["status"] != "pending" or plan["revision"] != args[1]:
                raise ValueError("计划已变化或已处理")
            if action == "approve":
                task, created = await submit(owner, actor, *args)
                if task["sender_id"] != actor:
                    raise PermissionError
                text = (f"已持久化到现有队列：任务 #{task['id']}\n最终重名后缀以任务详情为准。"
                        if created else f"文件已登记，沿用原任务 #{task['id']}。")
                rows = [[token_button(owner, actor, "返回待确认列表", ("pending", _navigation.get().pending_after))]]
                if not created:
                    rows.insert(0, [task_link(owner, "查看原任务", task["id"],
                                              ("返回待确认列表", ("pending", _navigation.get().pending_after)))])
                await output(
                    event, text, rows,
                )
            elif action == "ignore":
                await plan_card(owner, event, repo.edit(actor, *args, ignore=True))
            elif action == "rename":
                await ask(
                    owner,
                    event,
                    ("rename", *args),
                    "输入本次名称；保留原媒体扩展名，不会自动保存为规则。",
                )
            elif action == "directory":
                rows = [
                    [
                        token_button(
                            owner, actor, alias, ("choose-directory", *args, alias)
                        )
                    ]
                    for alias in repo.directories(actor)
                ]
                await output(
                    event, "选择已授权目录（替换分类子目录，不重复追加）：",
                    rows + [[token_button(owner, actor, "返回计划详情", ("view", plan["id"]))]],
                )
            else:
                await output(
                    event,
                    "本批次最多 20 项；逐项重新核验权限、版本和额度，部分失败会保留待确认。",
                    [
                        [
                            token_button(
                                owner, actor, "确认本批次", ("batch-approve", *args)
                            )
                        ],
                        [
                            token_button(
                                owner, actor, "批次选择目录", ("batch-directory", *args)
                            )
                        ],
                        [
                            token_button(
                                owner, actor, "批次修改共同主题", ("batch-name", *args)
                            )
                        ],
                        [token_button(owner, actor, "返回计划详情", ("view", plan["id"]))],
                    ],
                )
        elif action == "choose-directory":
            await plan_card(
                owner,
                event,
                repo.edit(actor, args[0], args[1], directory_alias=args[2]),
            )
        elif action in {"batch-approve", "batch-directory", "batch-name"}:
            ids = repo.pending_batch(actor, args[0], args[1])
            if action == "batch-approve":
                from tg2cloud.telegram import notices
                receipt = notices.Receipt(actor)
                for pid, rev in ids:
                    try:
                        task, created = await submit(owner, actor, pid, rev)
                        await notices.accepted(owner, event, task, created=created, album=receipt)
                    except (ValueError, RuntimeError, PermissionError):
                        pass
                good = len(receipt.ids)
                duplicates = len(receipt.duplicates)
                rows = [[token_button(owner, actor, "返回待确认列表", ("pending", _navigation.get().pending_after))]]
                if good or duplicates:
                    rows.insert(0, [token_button(owner, actor, "查看结果", ("receipt", receipt.members, 0))])
                await output(
                    event,
                    f"本批次已入队 {good}/{len(ids)} 项，重复 {duplicates} 项。未提交的计划请核对额度、有效期和权限。",
                    rows,
                )
            else:
                if action == "batch-directory":
                    await output(event, "选择本批次已授权目录：", [[token_button(owner, actor, alias, ("batch-set-directory", ids, alias))] for alias in repo.directories(actor)] + [[token_button(owner, actor, "返回计划详情", ("view", args[0]))]])
                else:
                    await ask(owner, event, (action, ids), "发送新的共同主题（各成员集数、章节和扩展名保留）。")
        elif action == "batch-set-directory":
            ids, alias = args
            if not ids or len(ids) > 20:
                raise PlanningError("批次数量无效。")
            with repo.transaction(actor):
                repo.directory(actor, alias)
                for pid, rev in ids:
                    repo.edit(actor, pid, rev, directory_alias=alias)
            await pending(owner, event, _navigation.get().pending_after)
        elif action == "confirmation":
            from tg2cloud.telegram import editor
            await editor.start(owner, event, "personal", page="mode")
        elif action == "history":
            source = repo.source(actor, args[0])
            history = repo.source_history(actor, args[0])
            await output(
                event,
                "选择恢复某次完整来源配置；仅作用于新计划。",
                [
                    [
                        token_button(
                            owner,
                            actor,
                            f"恢复版本 {r['revision']}",
                            ("restore-offer", source["id"], source["revision"], r["id"]),
                        )
                    ]
                    for r in history
                ] + [[token_button(owner, actor, "返回来源", ("source", source["id"]))]],
            )
        elif action == "restore-offer":
            from tg2cloud.telegram.editor import profile_summary, rule_summary
            source = repo.source(actor, args[0])
            if source["revision"] != args[1]:
                raise PlanningError("来源配置已变化，请刷新历史列表。")
            old = next((r for r in repo.source_history(actor, args[0]) if r["id"] == args[2]), None)
            if old is None:
                raise PlanningError("历史版本已失效。")
            binding = {key: source["config"].get(key, default) for key, default in
                       (("source_folder", ""), ("source_base", None))}
            candidate = repo.source_config(actor, json.loads(old["config"]) | binding)
            def describe(c):
                return rule_summary(c["rules"]) + "\n" + profile_summary(c["profile"]) + "\n目录：" + description(c) + "\n模式：" + ("确认后转存" if c["confirmation"] else "自动转存")
            await output(event, "恢复范围：筛选、命名、目录和转存模式；仅作用于新计划。\n\n当前配置：\n" + describe(source["config"]) + "\n\n拟恢复版本 " + str(old["revision"]) + "：\n" + describe(candidate),
                         [[token_button(owner, actor, "确认恢复此版本", ("restore-rule", *args))],
                          [token_button(owner, actor, "取消返回来源", ("source", source["id"]))]])
        elif action == "restore-rule":
            history = repo.source_history(actor, args[0])
            old = next((r for r in history if r["id"] == args[2]), None)
            if not old:
                raise ValueError("历史版本已失效")
            current = repo.source(actor, args[0])
            binding = {key: current["config"].get(key, default) for key, default in
                       (("source_folder", ""), ("source_base", None))}
            repo.change_source(
                actor, args[0], args[1], config=json.loads(old["config"]) | binding,
                target_base=owner.settings.cd2_target,
            )
            restored = repo.source(actor, args[0])
            if restored["config"].get("directory_mode") == "source_type":
                await owner.listener.prepare_directory(actor, restored)
            await source_card(owner, event, args[0])
        elif action == "save-feedback":
            repo.apply_feedback(actor, *args)
            await output(
                event,
                "已明确保存为此来源的前缀规则；其他来源和已提交任务保持不变，可在命名规则历史中撤销。",
                [
                    [token_button(owner, actor, "返回修正记录", ("feedback",))],
                    [token_button(owner, actor, "返回转存设置", ("settings",))],
                ],
            )
        elif action == "feedback":
            items = repo.feedback(actor)
            buttons = []
            if actor == owner.settings.allowed_user_id:
                from pathlib import Path

                for r in items:
                    before, after = (
                        Path(r["before_name"]).stem,
                        Path(r["after_name"]).stem,
                    )
                    if (
                        r["source"] is not None
                        and r["operation"] == "仅本次"
                        and after
                        and before.endswith(after)
                        and 1 <= len(before) - len(after) <= 80
                    ):
                        source = repo.source(actor, r["source"])
                        if source["deleted"]:
                            continue
                        buttons.append(
                            [
                                token_button(
                                    owner,
                                    actor,
                                    "确认保存前缀规则 #" + str(r["id"]),
                                    ("save-feedback", r["id"], source["revision"]),
                                )
                            ]
                        )
            await output(
                event,
                "最近人工修正（只影响本次，没有自动学习规则）\n"
                + "\n".join(
                    f"#{r['id']} {r['before_name']} → {r['after_name']}" for r in items
                )
                + "\n需要保存为来源规则时，打开“命名方案”逐项设置清理前缀／后缀；历史中可预览并恢复。",
                buttons + [[token_button(owner, actor, "返回转存设置", ("settings",))]],
            )
    except (ValueError, PermissionError, RuntimeError) as exc:
        from tg2cloud.listening.service import ListenerReadError
        from tg2cloud.persistence.quotas import QuotaExceeded

        message = (
            str(exc)
            if isinstance(exc, (PlanningError, ListenerReadError, QuotaExceeded))
            else "设置、权限或记录版本不可确认；请刷新对应页面核对后重试。"
        )
        if action == "check-staging":
            await output(event, message[:300], task_navigation(owner, [[Button.inline("返回详情", data=f"task:view:{args[0]}".encode())]]))
            return True
        source_actions = {
            "source", "source-enable", "resume-options", "resume-cursor",
            "source-directory-retry", "test", "test-results", "history",
            "restore-offer", "restore-rule", "delete-offer", "delete",
        }
        listen_actions = {
            "listen", "add", "account", "account-disable-offer",
            "bulk-enable", "bulk-enable-offer", "search-source",
        }
        pending_actions = {
            "pending", "view", "approve", "ignore", "rename", "directory",
            "batch", "batch-approve", "batch-directory", "batch-name", "batch-set-directory",
        }
        if action in source_actions and args:
            label, back = "返回来源", ("source", args[0])
        elif action in listen_actions:
            label, back = "返回监听管理", ("listen",)
        elif action in pending_actions:
            label, back = "返回待确认列表", ("pending", _navigation.get().pending_after)
        elif action in {"task-filter", "source-archive", "source-archive-confirm"}:
            page_num = args[1] if action == "source-archive-confirm" and len(args) > 1 else (args[0] if args else 1)
            label, back = "返回筛选", ("task-filter", page_num)
        else:
            label, back = "返回设置", ("settings",)
        await output(event, message[:300], [[token_button(owner, actor, label, back)]])
    except Exception:  # noqa: BLE001 - private boundary must not expose credentials
        await output(
            event,
            "操作未完成；请检查监听账号、来源权限及限流状态后重试。未输出账号凭据。",
            [[Button.inline("返回系统状态", data=b"menu:home")]],
        )
    return True


async def expired_input(owner, event, actor, command):
    """Offer a fresh form without applying the late reply or replaying a write."""
    kind = command[0]
    back = ("settings",)
    label = "返回转存设置"
    if kind == "add":
        label, back = "重新填写", ("add",)
    elif kind == "retention-hours":
        label, back = "重新填写", ("retention", "custom", owner.db.retention.policy(actor).revision)
    elif kind == "rename":
        label, back = "返回计划", ("view", command[1])
    elif kind == "batch-name":
        label, back = "返回待确认列表", ("pending", 0)
    elif kind == "source-search":
        label, back = "重新搜索", ("search-source",)
    elif kind in {"source-note", "tools-name"}:
        label, back = "返回来源", ("source", command[1])
    elif kind == "editor-input" and len(command) == 8:
        # Never redirect an expired group's reply into another condition group.
        _, _, _, key, operation, form, sid, group = command
        label, back = "重新填写", ("reopen-input", form, sid, key, operation, group)
    await output(event, "填写已过期，本次输入未生效。请重新打开后填写。",
                 [[token_button(owner, actor, label, back)]])


async def text(owner, event, value):
    actor = current_user(owner.settings.allowed_user_id)
    pending_action = getattr(owner, "_plan_interactions", {}).get(actor)
    if not pending_action:
        return False
    command = pending_action[1]
    location = _START
    if command[0] == "context":
        _, location, command = command
    reset = _navigation.set(location)
    try:
        if pending_action[0] <= time.monotonic():
            owner._plan_interactions.pop(actor, None)
            await expired_input(owner, event, actor, command)
            return True
        return await _input(owner, event, value, actor, pending_action, command)
    finally:
        _navigation.reset(reset)


async def _input(owner, event, value, actor, pending_action, command):
    action, *args = command
    if action == "editor-input":
        from tg2cloud.telegram import editor
        return await editor.text(owner, event, args[:4], value)
    repo = store(owner)

    def _input_cancel_buttons():
        if action in {"add", "source-search"}:
            back = ("listen",)
        elif action in {"source-note", "tools-name", "rules", "profile", "source-directory"}:
            back = ("source", args[0])
        elif action == "retention-hours":
            back = ("retention", "home")
        elif action == "rename":
            back = ("view", args[0])
        elif action == "batch-name":
            back = ("pending", _navigation.get().pending_after)
        else:
            back = ("settings",)
        return [[token_button(owner, actor, "取消填写", ("cancelinput", back, pending_action))]]

    try:
        repo.authorize(
            actor,
            admin=action in {"add", "rules", "profile", "source-directory", "aliases"},
        )
        if len(value) > 8192:
            raise PlanningError("文本过长，请缩短后重新输入。")
        if action == "retention-hours":
            from tg2cloud.telegram import retention
            await retention.hours_input(owner, event, args[0], value)
            return True
        if action == "tools-name":
            from tg2cloud.telegram import listening_tools
            await listening_tools.name_input(owner, event, args, value)
            return True
        if action in {"source-search", "source-note"}:
            owner.listener.require_admin(actor)
            name = value.strip()
            if not name or not name.isprintable() or len(name) > (80 if action == "source-search" else 30):
                raise PlanningError("请输入有效的单行名称，搜索限 80 字，备注限 30 字。")
            if action == "source-note":
                repo.note_source(actor, *args, "" if name == "清空" else name)
            interactions(owner).pop(actor, None)
            if action == "source-search":
                await listening(owner, event, 0, name)
            else:
                await source_card(owner, event, args[0], "备注已更新，保存目录不变。")
            return True
        if action == "add":
            from tg2cloud.telegram.sources import MAX_BATCH, bulk
            items = [line.strip() for line in value.splitlines() if line.strip()]
            if not 1 <= len(items) <= MAX_BATCH:
                raise PlanningError("每次请输入 1～10 个来源，每行一个。")
            if len(items) > 1:
                interactions(owner).pop(actor, None)
                await bulk(owner, event, actor, items)
                return True
            source = await owner.listener.add(
                actor,
                items[0],
                {"rules": rules.defaults(), "confirmation": True},
            )
            if interactions(owner).get(actor) is pending_action:
                interactions(owner).pop(actor, None)
            await added_source(owner, event, source)
            return True
        if action in {"rules", "profile", "source-directory"}:
            s = repo.source(actor, args[0])
            config = s["config"].copy()
            key = {
                "rules": "rules",
                "profile": "profile",
                "source-directory": "directory",
            }[action]
            config[key] = (
                ("" if value == "默认" else value)
                if action == "source-directory"
                else json.loads(value)
            )
            repo.change_source(actor, *args, config=config)
            if interactions(owner).get(actor) is pending_action:
                interactions(owner).pop(actor, None)
            await source_card(owner, event, args[0])
        elif action == "rename":
            edited = repo.edit(actor, *args, name=value)
            if interactions(owner).get(actor) is pending_action:
                interactions(owner).pop(actor, None)
            await plan_card(owner, event, edited)
        elif action in {"batch-name", "batch-directory"}:
            from tg2cloud.domain.planning import fields

            with repo.transaction(actor):
                for pid, rev in args[0]:
                    p = repo.get(actor, pid)
                    data = fields(
                        p["payload"]["original_file_name"]
                        + " "
                        + p["payload"]["file_name"]
                    )
                    name = (
                        value
                        + " "
                        + " ".join(s for s in (data["episode"], data["chapter"]) if s)
                        if action == "batch-name"
                        else None
                    )
                    repo.edit(
                        actor,
                        pid,
                        rev,
                        name=name,
                        directory_alias=value if action == "batch-directory" else None,
                    )
            if interactions(owner).get(actor) is pending_action:
                interactions(owner).pop(actor, None)
            await pending(owner, event, _navigation.get().pending_after)
        elif action == "preferences":
            repo.preferences(actor, {"profile": json.loads(value)})
            if interactions(owner).get(actor) is pending_action:
                interactions(owner).pop(actor, None)
            await settings(owner, event)
        elif action == "aliases":
            data = json.loads(value)
            repo.set_directory(actor, **data)
            if interactions(owner).get(actor) is pending_action:
                interactions(owner).pop(actor, None)
            await output(event, "目录别名已保存；只作用于新选择，不更改已入队任务。")
    except PlanningError as exc:
        await output(event, "设置未保存：" + str(exc) + "。可直接重新输入。", _input_cancel_buttons())
    except (ValueError, PermissionError, TypeError):
        await output(
            event,
            "设置未保存：请检查格式、字段、目录授权或记录版本；可重新输入或点击取消。",
            _input_cancel_buttons(),
        )
    except Exception as exc:  # noqa: BLE001 - private boundary must not expose credentials
        import sqlite3

        from tg2cloud.listening.service import source_error

        reason = ("来源记录未能保存；请检查数据库所在磁盘空间和写入权限后重试"
                  if isinstance(exc, sqlite3.Error) else source_error(exc))
        await output(event, "设置未完成：" + reason + "。可重新输入，或点击取消。", _input_cancel_buttons())
    return True


async def manual(
    owner,
    event,
    message,
    file_name,
    *,
    created_at=None,
    classification_options=None,
    album_name: str | None = None,
    album=None,
):
    repo = store(owner)
    actor = current_user(owner.settings.allowed_user_id)
    prefs = repo.preferences(actor)
    if not prefs["confirmation"] and prefs["profile"] == profile():
        return False
    item = rules.facts(message)
    # A private Bot delivery has a verified actor; no personal-client fallback is allowed.
    naming = name_plan(
        item["original"],
        item["caption"],
        file_name,
        kind=item["kind"],
        extension=item["extension"],
        entities=getattr(message, "entities", ()),
        options=prefs["profile"],
    )
    if prefs["profile"]["mode"] == "compatible" and not any(
        prefs["profile"][key] for key in ("prefixes", "suffixes", "label")
    ):
        naming["file_name"] = album_name or file_name
    plan, created = repo.create(
        actor,
        item,
        naming,
        batch=f"bot:{event.chat_id}:{item['group'] or message.id}",
        target_base=owner.settings.cd2_target,
        created_at=created_at,
        classification_options=classification_options,
    )
    if prefs["confirmation"]:
        if created:
            await plan_card(owner, event, plan)
    else:
        from tg2cloud.telegram import notices
        task, new = repo.submit(actor, plan["id"], plan["revision"])
        await notices.accepted(owner, event, task, created=new, album=album)
    return True
