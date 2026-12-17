"""Administrator shortcuts for explicitly joined sources."""
from __future__ import annotations

import time

from tg2cloud.domain.planning import PlanningError
from tg2cloud.listening import account, rules
from tg2cloud.listening.service import AUTH_ERRORS, ListenerReadError, source_error
from tg2cloud.listening.transport import FLOOD_WAITS

MAX_BATCH = 10


def check_connection(owner, actor, client, identity):
    owner.listener.require_admin(actor)
    current = account.state(owner.db)
    if not client or owner.listener.client is not client or not current["enabled"] or current["account"] != identity:
        raise PlanningError("监听账号未连接或已切换，请重新核对。")
    if current.get("cooldown_until", 0) > time.time():
        raise PlanningError("监听账号冷却中，请稍后重试。")


async def enable(owner, actor, sid, revision, confirmation=None, *, resume=False):
    from tg2cloud.listening.service import verified_chat
    listener = owner.listener
    repo = listener.plans
    source = repo.source(actor, sid)
    if source["deleted"] or source["enabled"] or source["revision"] != revision:
        raise PlanningError("来源已变化，请重新打开。")
    client = listener.client
    guard = (owner, actor, client, source["account"])
    check_connection(*guard)
    try:
        await verified_chat(client, source["chat"])
        check_connection(*guard)
        await listener.prepare_directory(actor, source)
        check_connection(*guard)
        latest = [] if resume else await client.get_messages(source["chat"], limit=1)
        check_connection(*guard)
    except FLOOD_WAITS as exc:
        await listener.source_failure(None, exc)
        raise ListenerReadError(source_error(exc)) from None
    except (PlanningError, PermissionError):
        raise
    except Exception as exc:  # noqa: BLE001 - one inaccessible chat must not expose raw RPC output
        if type(exc).__name__ in AUTH_ERRORS and listener.client is client:
            await listener.source_failure(None, exc)
        raise ListenerReadError(source_error(exc)) from None
    config = source["config"] | {"confirmation": confirmation} if confirmation is not None else None
    repo.change_source(actor, sid, revision, config=config, enabled=True,
                       cursor=None if resume else (latest[0].id if latest else 0), target_base=owner.settings.cd2_target)


async def bulk(owner, event, actor, items, *, confirmation=None):
    """Process sequentially; never include pre-existing sources in an enable offer."""
    from tg2cloud.telegram.planning import output, token_button
    if not 1 <= len(items) <= MAX_BATCH:
        raise PlanningError("每次最多处理 10 个来源。")
    adding = confirmation is None
    verb = "添加" if adding else "启用"
    client = owner.listener.client
    identity = account.state(owner.db)["account"]
    check_connection(owner, actor, client, identity)
    ready, lines, seen = [], [], set()
    success = duplicate = failed = 0
    for index, item in enumerate(items, 1):
        try:
            check_connection(owner, actor, client, identity)
            if adding:
                if item in seen:
                    duplicate += 1
                    lines.append(f"{index}. 重复输入，已跳过")
                    continue
                seen.add(item)
                source = await owner.listener.add(actor, item, {"rules": rules.defaults(), "confirmation": True})
                if "目录创建未完成" in source["status"]:
                    lines.append(f"{index}. {source['title'][:40]} · 已登记，目录待修复")
                else:
                    ready.append((source["id"], source["revision"]))
                    lines.append(f"{index}. {source['title'][:40]} · 已暂停")
            else:
                sid, revision = item
                await enable(owner, actor, sid, revision, confirmation)
                lines.append(f"来源 #{sid} · 已启用")
            success += 1
        except (ValueError, RuntimeError, OSError) as exc:
            if isinstance(exc, PlanningError) and "来源已经登记" in str(exc):
                duplicate += 1
                lines.append(f"{index}. 已登记，保持原设置")
            else:
                failed += 1
                reason = str(exc) if isinstance(exc, PlanningError) else source_error(exc)
                lines.append(f"{index}. {reason[:90]}")
            try:
                check_connection(owner, actor, client, identity)
            except PlanningError:
                break
    remaining = len(items) - success - duplicate - failed
    text = f"批量{verb}结果\n成功 {success} · 重复 {duplicate} · 失败 {failed}"
    if remaining:
        text += f" · 未处理 {remaining}（连接或冷却状态已变化）"
    rows = []
    if ready:
        lines.append(f"\n仅启用本次目录就绪的 {len(ready)} 个新来源，从当前消息开始。")
        rows.append([
            token_button(owner, actor, "全部启用自动转存", ("bulk-enable-offer", tuple(ready), False)),
            token_button(owner, actor, "全部启用确认转存", ("bulk-enable", tuple(ready), True)),
        ])
    rows.append([token_button(owner, actor, "暂不启用" if ready else "返回监听管理", ("listen",))])
    await output(event, text + "\n\n" + "\n".join(lines), rows)
