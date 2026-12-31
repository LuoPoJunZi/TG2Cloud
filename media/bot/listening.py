"""Signed loopback control. Telegram access and all mutations stay in MediaBot."""

import asyncio
import hashlib
import json
import re
import secrets
import sqlite3
import time

from tg2cloud.domain.planning import PlanningError
from tg2cloud.listening import account, rules
from tg2cloud.listening.service import ListenerReadError
from tg2cloud.telegram.planning import submit
from tg2cloud.telegram.sources import check_connection, enable

from .bridge import Rejected, Unavailable


def binding(bot, state):
    # Rotate the opaque form identity on login changes and process restart.
    identity = state.get("account"), bool(state.get("enabled"))
    if getattr(bot, "_media_identity", None) != identity:
        bot._media_identity = identity
        bot._media_epoch = secrets.token_hex(16)
    return bot._media_epoch


def plan_key(plan):
    # Reused row IDs after expiry must never identify a replacement plan.
    return hashlib.sha256(
        f"{plan['id']}:{plan['revision']}:{plan['created']}:{plan['expires']}".encode()
    ).hexdigest()


def pending_window(bot, actor, state, sources):
    names = {s["id"]: s["title"] for s in sources}
    identity = f"listener:{state.get('account')}"
    with bot.db._lock:
        rows = bot.db._conn.execute(
            "WITH batch AS (SELECT p.id,count(*) OVER() AS total "
            "FROM transfer_plans p LEFT JOIN listener_sources s ON p.source=s.id "
            "WHERE p.owner=? AND p.status='pending' AND p.expires>? AND "
            "((p.source IS NULL AND p.identity='bot') OR "
            "(s.account=? AND s.deleted=0 AND p.identity=?)) ORDER BY p.id LIMIT 12) "
            "SELECT p.id,p.created,p.expires,p.revision,p.source,p.payload,b.total "
            "FROM batch b JOIN transfer_plans p ON p.id=b.id ORDER BY p.id",
            (actor, time.time(), state.get("account"), identity),
        ).fetchall()
    plans = []
    for row in rows:
        payload = json.loads(row["payload"])
        if row["source"] is not None and row["source"] not in names:
            continue
        plans.append(
            {
                "id": row["id"],
                "revision": row["revision"],
                "stamp": plan_key(row),
                "source": names.get(row["source"], "手动转存"),
                "listener": row["source"] is not None,
                "title": " ".join(payload["file_name"].split())[:240],
                "size": payload["file_size"],
                "expires": int(row["expires"]),
            }
        )
    return rows[0]["total"] if rows else 0, plans


def snapshot(bot):
    actor = bot.settings.allowed_user_id
    listener = bot.listener
    listener.require_admin(actor)
    state = account.state(bot.db)
    sources = []
    for row in listener.plans.sources(actor):
        if row["account"] != state.get("account"):
            continue
        config = row["config"]
        rule = config["rules"]
        sources.append(
            {
                "id": row["id"],
                "revision": row["revision"],
                "title": " ".join(row["title"].split())[:100],
                "enabled": bool(row["enabled"]),
                "auto": not config["confirmation"],
                "gap": bool(row.get("gap")),
                "minimum": rule["min_bytes"],
                "maximum": rule["max_bytes"],
                "groups": len(rule["groups"]),
                "excluded": rule["exclude"],
            }
        )
    pending, plans = pending_window(bot, actor, state, sources)
    return {
        "controls": 1,
        "plans": plans,
        "epoch": binding(bot, state),
        "time": int(time.time()),
        "logged": bool(state.get("account")),
        "enabled": bool(state.get("enabled")),
        "connected": bool(
            state.get("enabled") and listener.client and listener.client.is_connected()
        ),
        "cooldown": max(0, int(state.get("cooldown_until", 0) - time.time())),
        "sources": sources,
        "pending": pending,
        "queued": bot.db.count_states(["queued"], listener_only=True),
        "downloading": bot.db.count_states(["downloading"], listener_only=True),
        "active": bot.db.count_states(
            [
                "downloading",
                "downloaded",
                "waiting_upload",
                "uploading",
                "cleanup_pending",
            ],
            listener_only=True,
        ),
    }


async def execute(bot, cmd):
    listener = bot.listener
    actor = bot.settings.allowed_user_id
    listener.require_admin(actor)
    state = account.state(bot.db)
    if cmd["epoch"] != binding(bot, state):
        return "stale"
    op = cmd["action"]
    if op in {"approve", "ignore"}:
        repo = listener.plans
        pid, rev = cmd["id"], cmd["revision"]
        plan = repo.get(actor, pid)
        if (
            plan["status"] != "pending"
            or plan["revision"] != rev
            or plan_key(plan) != cmd["stamp"]
        ):
            return "stale"
        if plan["source"] is not None:
            src = repo.source(actor, plan["source"])
            if (
                src["deleted"]
                or src["account"] != state.get("account")
                or plan["identity"] != f"listener:{state.get('account')}"
            ):
                return "stale"
            if op == "approve":
                check_connection(bot, actor, listener.client, state["account"])
        elif plan["identity"] != "bot":
            return "stale"
        if op == "ignore":
            repo.edit(actor, pid, rev, ignore=True)
            return "ignored"
        _, created = await submit(bot, actor, pid, rev)
        return "queued" if created else "duplicate"
    if not state.get("account"):
        return "stale"
    if op in {"start", "stop"}:
        enabled = op == "start"
        if bool(state["enabled"]) == enabled:
            return "stale"
        changed = account.write_state(
            bot.db,
            expected=state,
            enabled=enabled,
            status="等待连接" if enabled else "已停用",
        )
        return "ok" if changed is not None else "stale"
    if op == "add":
        check_connection(bot, actor, listener.client, state["account"])
        await listener.add(
            actor, cmd["reference"], {"rules": rules.defaults(), "confirmation": True}
        )
        return "added"
    sid, revision = cmd["id"], cmd["revision"]
    repo = listener.plans
    row = repo.source(actor, sid)
    if (
        row["deleted"]
        or row["account"] != state["account"]
        or row["revision"] != revision
    ):
        return "stale"
    if op in {"enable", "resume"}:
        await enable(bot, actor, sid, revision, resume=op == "resume")
    elif op == "pause" and row["enabled"]:
        repo.change_source(actor, sid, revision, enabled=False)
    elif op in {"auto", "confirm", "minimum", "maximum", "exclude"}:
        config = row["config"].copy()
        if op == "minimum":
            config["rules"] = rules.validate(
                config["rules"] | {"min_bytes": cmd["minimum"] * 1024**2}
            )
        elif op == "maximum":
            config["rules"] = rules.validate(
                config["rules"] | {"max_bytes": cmd["maximum"] * 1024**2}
            )
        elif op == "exclude":
            config["rules"] = rules.validate(
                config["rules"] | {"exclude": cmd["exclude"] or []}
            )
        else:
            config["confirmation"] = op == "confirm"
        repo.change_source(
            actor, sid, revision, config=config, target_base=bot.settings.cd2_target
        )
    else:
        return "stale"
    return "ok"


async def exchange(bot, result=None):
    data = snapshot(bot)
    if result:
        data["result"] = result
    reply = await asyncio.to_thread(bot.rclone.request, data, sync=True)
    origin = reply["origin"]
    bot.rclone.origin = (
        origin if re.fullmatch(r"https://[a-z0-9.-]+(:[0-9]{1,5})?", origin) else ""
    )
    cmd = reply.get("command")
    if not cmd:
        return None
    try:
        status = await asyncio.wait_for(execute(bot, cmd), timeout=45)
    except (ListenerReadError, PermissionError):
        status = "access"
    except PlanningError:
        status = "invalid"
    except (ValueError, OSError, RuntimeError, TimeoutError):
        status = "unknown"
    return {"key": cmd["key"], "status": status}


async def sync_loop(bot):
    result = None
    while not bot._stop.is_set():
        delay = 4
        try:
            result = await exchange(bot, result)
            if result:
                delay = 0.1
        except (Rejected, Unavailable):
            bot.rclone.origin = ""
        except (sqlite3.Error, ValueError, RuntimeError, OSError, KeyError, TypeError):
            bot.rclone.origin = ""
            bot.log.warning("Media 监听面板同步未完成。")
        await asyncio.sleep(delay)
