import asyncio
import hashlib
import os
import re
import secrets
import stat
import time

from telethon import Button
from telethon.errors import MessageNotModifiedError, RPCError
from telethon.tl import functions, types

from tg2cloud.app import TransferService
from tg2cloud.domain.actors import task_actor
from tg2cloud.domain.classification import check_scope
from tg2cloud.domain.naming import safe_file_name
from tg2cloud.telegram.views import BOT_MENU_COMMANDS

from .bridge import Rejected, Unavailable


def identity(info):
    if not stat.S_ISREG(info.st_mode):
        raise Rejected
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def fingerprint(path, size):
    before = identity(path.lstat())
    digest = hashlib.sha256()
    with path.open("rb") as source:
        if identity(os.fstat(source.fileno())) != before or before[2] != size:
            raise Rejected
        while block := source.read(1024 * 1024):
            digest.update(block)
    if identity(path.lstat()) != before:
        raise Rejected
    return before, digest.hexdigest()


def receipt_key(settings, task):
    bot = settings.bot_token.partition(":")[0]
    return hashlib.sha256(
        f"{bot}:{task['id']}:{task['created_at']}:{task['message_id']}".encode()
    ).hexdigest()


ARCHIVE_STATES = {
    "local": "本地",
    "remote": "已归档",
    "kept": "本地与网盘",
    "paused": "已暂停",
    "active": "归档中",
    "queued": "排队中",
    "waiting": "等待归档",
    "error": "归档异常",
    "verify": "等待核验",
    "cleanup": "等待清理",
    "conflict": "需核对",
    "failed": "归档失败",
}
ARCHIVE_BUTTONS = {"pause": "暂停", "resume": "恢复", "retry": "重试"}


class MediaBot(TransferService):
    async def start(self):
        from .listening import sync_loop
        from .web_listener import listener_login_loop

        await super().start()
        self._background.append(
            asyncio.create_task(sync_loop(self), name="media-listening")
        )
        self._background.append(
            asyncio.create_task(listener_login_loop(self), name="media-web-listener-login")
        )

    async def _handle_command(self, event, text):
        if text.split()[0].split("@", 1)[0].lower() != "/media":
            return await super()._handle_command(event, text)
        if event.sender_id != self.settings.allowed_user_id or not event.is_private:
            return
        origin = self.rclone.origin
        buttons = []
        if origin:
            buttons.append(
                [
                    Button.url("打开媒体库", origin),
                    Button.url("监听管理", origin + "/telegram"),
                ]
            )
        buttons.append(
            [
                Button.inline("最近入库", data=b"media:refresh"),
                Button.inline("返回状态", data=b"menu:status"),
            ]
        )
        await event.reply(
            "私人媒体库\n"
            + (origin + "/telegram" if origin else "网站未同步 HTTPS 地址。"),
            buttons=buttons,
            link_preview=False,
            parse_mode=None,
        )

    async def _media_panel(self, event, *, notice=""):
        origin = self.rclone.origin
        lines = ["最近入库 · 最多 5 项"]
        if notice:
            lines.append(notice)
        buttons = []
        if origin:
            buttons.append(
                [
                    Button.url("媒体库", origin),
                    Button.url("归档任务", origin + "/tasks"),
                ]
            )
        actor = self.settings.allowed_user_id
        rows = {}
        with self.db._lock:
            recent = self.db._conn.execute(
                "SELECT id,created_at,message_id,remote_path,file_name FROM tasks "
                "WHERE sender_id=? AND state='completed' AND verification_method='sha256' "
                "ORDER BY updated_at DESC,id DESC LIMIT 20",
                (actor,),
            ).fetchall()
        seen = set()
        for task in recent:
            path = task["remote_path"] or ""
            if path in seen or not re.fullmatch(r"watch/[a-f0-9]{64}", path):
                continue
            seen.add(path)
            rows[receipt_key(self.settings, task)] = task
            if len(rows) == 5:
                break
        tickets = {}
        if rows:
            receipts = [
                {"key": key, "video": row["remote_path"][6:]}
                for key, row in rows.items()
            ]
            try:
                summary = await asyncio.to_thread(
                    self.rclone.request,
                    {"time": int(time.time()), "receipts": receipts},
                    archive=True,
                )
                items = {i["key"]: i for i in summary["items"]}
            except (Rejected, Unavailable, KeyError, TypeError):
                items = {}
                lines.append("归档状态暂不可用，请稍后刷新。")
            for key, row in rows.items():
                item = items.get(key)
                if not item:
                    continue
                tid = row["id"]
                name = " ".join(row["file_name"].split())[:30]
                lines.append(
                    f"#{tid} · {ARCHIVE_STATES.get(item['state'], '待核对')} · {name}"
                )
                action = item.get("action")
                links = []
                if origin:
                    links.append(
                        Button.url(f"播放 #{tid}", origin + "/" + row["remote_path"])
                    )
                if action in ARCHIVE_BUTTONS:
                    token = secrets.token_hex(12)
                    tickets[token] = (
                        time.monotonic() + 300,
                        tid,
                        key,
                        action,
                        item["stamp"],
                    )
                    links.append(
                        Button.inline(
                            f"{ARCHIVE_BUTTONS[action]} #{tid}",
                            data=f"media:{token}".encode(),
                        )
                    )
                if links:
                    buttons.append(links)
        else:
            lines.append("暂无已入库任务。")
        if rows and not items and len(lines) == 1:
            lines.append("没有可核对的入库记录。")
        buttons.append(
            [
                Button.inline("刷新", data=b"media:refresh"),
                Button.inline("返回状态", data=b"menu:status"),
            ]
        )
        try:
            await event.edit(
                "\n".join(lines), buttons=buttons, parse_mode=None, link_preview=False
            )
            self._media_tickets = tickets
        except MessageNotModifiedError:
            pass

    async def _handle_callback(self, event, *, payload=None):
        data = payload if payload is not None else bytes(event.data)
        if not data.startswith(b"media:"):
            return await super()._handle_callback(event, payload=payload)
        if not self._authorized(event.sender_id) or event.chat_id != event.sender_id:
            return
        if data == b"media:refresh":
            await event.answer()
            return await self._media_panel(event)
        ticket = getattr(self, "_media_tickets", {}).pop(
            data[6:].decode("ascii", "replace"), None
        )
        if not ticket or time.monotonic() > ticket[0]:
            await event.answer("按钮已过期，请刷新。", alert=True)
            return
        _, tid, key, action, stamp = ticket
        task = self.db.get(tid)
        if (
            not task
            or task["sender_id"] != event.sender_id
            or task["state"] != "completed"
            or receipt_key(self.settings, task) != key
        ):
            await event.answer("原任务已变化，请刷新。", alert=True)
            return
        await event.answer()
        req = {
            "time": int(time.time()),
            "receipts": [{"key": key, "video": task["remote_path"][6:]}],
            "action": action,
            "stamp": stamp,
        }
        try:
            result = await asyncio.to_thread(self.rclone.request, req, archive=True)
            notice = (
                f"#{tid} 已提交{ARCHIVE_BUTTONS[action]}操作。"
                if result["changed"]
                else "状态已变化或任务正在执行。"
            )
        except (Rejected, Unavailable, KeyError, TypeError):
            notice = "操作结果未确认，请刷新核对。"
        await self._media_panel(event, notice=notice)

    async def _register_bot_menu(self):
        commands = [
            types.BotCommand(name, description)
            for name, description in BOT_MENU_COMMANDS
            if name != "orphans"
        ]
        commands.append(types.BotCommand("media", "打开私人媒体库"))
        try:
            await self.client(
                functions.bots.SetBotCommandsRequest(
                    scope=types.BotCommandScopeDefault(),
                    lang_code="",
                    commands=commands,
                )
            )
            await self.client(
                functions.bots.SetBotMenuButtonRequest(
                    user_id=types.InputUserEmpty(), button=types.BotMenuButtonCommands()
                )
            )
        except (RPCError, OSError, ValueError):
            self.log.warning("Media 命令菜单注册失败，仍可使用 /status")

    def _format_doctor(self):
        return (
            super()
            ._format_doctor()
            .replace(
                "写入验收：请在宿主机执行 tg2cloud（选 WebDAV 验收）",
                "入库验收：发送小视频，在媒体库搜索并播放。网盘归档另行核验。",
            )
            .replace("目的目录：", "媒体库：")
            .replace("WebDAV", "Media")
        )

    def _format_task(self, task, verbose=False):
        text = super()._format_task(task, verbose)
        if task.get("verification_method") == "sha256":
            text = text.replace(
                "\n验证等级：尚无验证记录", "\n验证等级：媒体库 SHA-256 已核验"
            )
            text = text.replace("\n远端路径：watch/", "\n媒体库路径：/watch/")
        return text

    @task_actor
    async def _download_one(self, task_id):
        task = self.db.get(task_id)
        if (
            not task["file_name"]
            .lower()
            .endswith((".mp4", ".m4v", ".mov", ".mkv", ".webm"))
        ):
            error = "Media 仅接收 MP4、M4V、MOV、MKV 和 WebM 视频"
            self.db.transition(task_id, "download_failed", error=error)
            await self._notify(f"任务 #{task_id}：{error}")
            return
        await super()._download_one(task_id)

    def _authorized(self, sender_id):
        return sender_id == self.settings.allowed_user_id

    @staticmethod
    def _format_help(*, admin=True):
        return (
            "TG2Cloud Media · 私人视频库\n私聊发送视频，或在 /status 管理频道和群组监听。"
            "\n发送 /media 查看最近入库、播放视频或管理归档。"
        )

    def _task_buttons(self, task):
        rows = super()._task_buttons(task)
        return [
            row
            for buttons in rows
            if (
                row := [
                    b
                    for b in buttons
                    if not getattr(getattr(b, "type", b), "data", b"").startswith(
                        b"task:stream:"
                    )
                ]
            )
        ]

    async def _command_stream(self, event, parts):
        await event.reply("Media 需完整下载视频后提取信息，暂不支持流式上传。")

    async def _command_confirm(self, event, parts):
        await event.reply("Media 入库与网盘归档分开核验，请在媒体库查看归档状态。")

    async def _command_orphans(self, event, parts=None):
        await event.reply("Media 不使用 WebDAV 暂存清单。")

    async def _show_orphans_callback(self, event):
        await event.answer("Media 不使用 WebDAV 暂存清单。")

    async def _cancel_task_command(self, event, parts):
        tid = self._parse_task_id(parts)
        if tid in self.upload_tasks:
            await event.reply("正在核验媒体库回执，请稍后刷新。")
            return
        await super()._cancel_task_command(event, parts)

    @task_actor
    async def _stream_one(self, task_id):
        task = self.db.get(task_id)
        if task["file_size"] <= self.settings.local_budget_bytes:
            self.db.transition(
                task_id,
                "queued",
                transfer_mode="local",
                next_retry_at=time.time() + 30,
                wait_reason="等待 Media 完整落盘空间",
            )
            return
        error = "视频超出 Media 本地预算，请增加预算后重试"
        self.db.transition(
            task_id, "download_failed", transfer_mode="local", error=error
        )
        await self._notify(f"任务 #{task_id}：{error}")

    async def _handoff(self, t):
        tid = t["id"]
        check_scope(t, self.settings)
        if not self._authorized(t["sender_id"]):
            raise Rejected
        directory = self.settings.download_dir
        title = safe_file_name(t["file_name"], str(tid))
        path = directory / f"{tid}-{title}"
        if (
            directory.is_symlink()
            or str(path) != t["local_path"]
            or self.db.local_path_shared(str(path), tid)
        ):
            raise Rejected
        size = t["file_size"]
        pending = t["state"] == "cleanup_pending"
        try:
            stamp, digest = await asyncio.to_thread(fingerprint, path, size)
        except FileNotFoundError:
            if not pending:
                raise Rejected from None
            stamp, digest = None, t["remote_path"].removeprefix("watch/")
        if pending and t["remote_path"] != "watch/" + digest:
            raise Rejected
        source = "手动转存"
        if t.get("source_id"):
            row = self.listener.plans.source(t["sender_id"], t["source_id"])
            source = (
                " ".join(row["title"].split()) if row else f"监听 #{t['source_id']}"
            )
        key = receipt_key(self.settings, t)
        await self.rclone.ingest(
            {
                "key": key,
                "sha256": digest,
                "size": size,
                "file": path.name,
                "title": title,
                "folder": t.get("target_directory") or "",
                "source": source,
            }
        )
        current = self.db.get(tid)
        if (
            not current
            or current["state"] not in ("uploading", "cleanup_pending")
            or current["cancel_requested"]
        ):
            return
        self.db.transition(
            tid,
            "cleanup_pending",
            remote_path="watch/" + digest,
            verification_method="sha256",
            verified_at=time.time(),
            uploaded_bytes=size,
        )
        if stamp is not None:
            if (
                identity(path.lstat()) != stamp
                or self.db.local_path_shared(str(path), tid)
                or current["local_path"] != str(path)
                or directory.is_symlink()
            ):
                raise Rejected
            path.unlink()
        self.db.transition(
            tid,
            "completed",
            local_path=None,
            next_retry_at=0,
            error=None,
            failure_kind=None,
            wait_reason=None,
        )
        await self._notify(
            f"✅ 媒体库已收录 · #{tid}\n{title}\nSHA-256 已核验，网盘归档单独执行。"
            + (f"\n{self.rclone.origin}/watch/{digest}" if self.rclone.origin else "")
        )

    @task_actor
    async def _upload_one(self, task_id):
        try:
            async with self.rclone.lock:
                t = self.db.get(task_id)
                if (
                    not t
                    or t["cancel_requested"]
                    or t["state"]
                    not in ("downloaded", "waiting_upload", "cleanup_pending")
                ):
                    return
                if t["state"] == "downloaded":
                    self.db.transition(task_id, "waiting_upload")
                if t["state"] != "cleanup_pending":
                    self.db.transition(task_id, "uploading")
                try:
                    await self._handoff(t)
                except (OSError, ValueError, Rejected, Unavailable) as exc:
                    current = self.db.get(task_id)
                    if current["state"] not in ("uploading", "cleanup_pending"):
                        return
                    retries = current["upload_retries"] + 1
                    if (
                        isinstance(exc, (Unavailable, OSError))
                        and retries <= self.settings.max_retries
                    ):
                        state = (
                            "cleanup_pending"
                            if current["state"] == "cleanup_pending"
                            else "waiting_upload"
                        )
                        self.db.transition(
                            task_id,
                            state,
                            upload_retries=retries,
                            next_retry_at=time.time() + 30 * retries,
                            wait_reason="等待媒体库复核",
                        )
                        return
                    if isinstance(exc, Unavailable) and current["state"] == "uploading":
                        error = "媒体库暂不可用，请检查服务与空间后重试"
                        self.db.transition(
                            task_id,
                            "upload_failed_retained",
                            error=error,
                            failure_kind="network",
                            wait_reason=error,
                        )
                        await self._notify(f"⚠️ #{task_id} {error}")
                        return
                    error = "Media 入库或清理未确认，请核对视频格式、空间与媒体库记录"
                    self.db.transition(
                        task_id,
                        "verification_failed_retained",
                        error=error,
                        failure_kind="remote_conflict",
                        wait_reason=error,
                    )
                    await self._notify(f"⚠️ #{task_id} {error}")
        finally:
            self.db.release_upload_slot(task_id)
