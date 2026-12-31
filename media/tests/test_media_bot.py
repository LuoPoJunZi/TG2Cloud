"""Offline integration with the actual Go library and synthetic Telegram messages."""

import asyncio
import base64
import hashlib
import http.client
import json
import os
import socket
import sqlite3
import subprocess
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlencode

from test_listening import event, message

from media.bot.__main__ import settings
from media.bot.bridge import Library, Unavailable
from media.bot.listening import exchange, snapshot
from media.bot.service import MediaBot
from tg2cloud.listening import account


class MediaConfigTests(unittest.TestCase):
    def test_settings_reads_web_bot_config(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            config_dir = root / "bot"
            config_dir.mkdir(mode=0o700)
            config = config_dir / "config.json"
            config.write_text(
                json.dumps(
                    {
                        "api_id": "12",
                        "api_hash": "web-config",
                        "bot_token": "123:web-config",
                        "admin_id": "456",
                    }
                )
                + "\n",
                encoding="utf8",
            )
            config.chmod(0o600)
            env = dict(os.environ)
            for name in (
                "TG2CLOUD_MEDIA_API_ID",
                "TG2CLOUD_MEDIA_API_HASH",
                "TG2CLOUD_MEDIA_ADMIN_ID",
                "TG2CLOUD_MEDIA_BOT_TOKEN",
            ):
                env.pop(name, None)
            env["TG2CLOUD_MEDIA_ROOT"] = str(root)
            with (
                patch.dict(os.environ, env, clear=True),
                patch("media.bot.__main__.stat.S_IMODE", return_value=0o600),
            ):
                result = settings()
            self.assertEqual(
                (result.api_id, result.api_hash, result.bot_token, result.allowed_user_id),
                (12, "web-config", "123:web-config", 456),
            )


class MediaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        with patch.dict(
            os.environ,
            TG2CLOUD_MEDIA_ROOT=str(root),
            TG2CLOUD_MEDIA_API_ID="12",
            TG2CLOUD_MEDIA_API_HASH="synthetic",
            TG2CLOUD_MEDIA_ADMIN_ID="123",
            TG2CLOUD_MEDIA_BOT_TOKEN="123:synthetic",
        ):
            self.s = settings()
        self.admin = self.s.allowed_user_id
        self.catalog = root / "tg2cloud-media-v1"
        clip = root / "clip.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=160x90:rate=10",
                "-t",
                "1",
                "-threads",
                "1",
                "-c:v",
                "mpeg4",
                str(clip),
            ],
            check=True,
        )
        self.data = clip.read_bytes()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        key = "test-only-" * 4
        proc = subprocess.Popen(
            [
                os.environ["MEDIA_TEST_BINARY"],
                "-data",
                str(root),
                "-port",
                str(port),
                "-bot-inbox",
                str(self.s.download_dir),
                "serve",
            ],
            env={
                **os.environ,
                "TG2CLOUD_MEDIA_PASSWORD": "synthetic-local-password",
                "TG2CLOUD_MEDIA_HANDOFF_KEY": key,
            },
        )
        self.addCleanup(proc.wait, 10)
        self.addCleanup(proc.terminate)
        self.bridge = Library(port, key)

    async def asyncSetUp(self):
        for _ in range(60):
            if (await self.bridge.probe()).accessible:
                break
            await asyncio.sleep(0.05)
        else:
            self.fail("library not ready")

        async def download(m, *, file, progress_callback):
            Path(file).write_bytes(self.data)
            progress_callback(len(self.data), len(self.data))
            return file

        self.client = NS(
            add_event_handler=Mock(),
            get_messages=AsyncMock(),
            download_media=download,
            send_message=AsyncMock(),
        )
        with (
            patch("tg2cloud.app.create_client", return_value=self.client),
            patch("tg2cloud.app.setup_logging"),
            patch("tg2cloud.app.RcloneClient", side_effect=AssertionError),
        ):
            self.bot = MediaBot(self.s, destination=self.bridge)
        self.db = self.bot.db
        self.addCleanup(self.db.close)
        self.bot._notify = AsyncMock()
        await self.bot._probe_destination_once()
        self.assertTrue(self.bot._destination_ready())

    def rows(self):
        db = sqlite3.connect(self.catalog / "media.db")
        try:
            return db.execute(
                "select source,folder,filename,video from handoffs"
            ).fetchall()
        finally:
            db.close()

    async def manual(self):
        m = message(6, chat=self.admin, size=len(self.data))
        self.client.get_messages.return_value = m
        await self.bot._on_message(event(555, m))
        self.assertFalse(self.db.list_recent())
        await self.bot._on_message(event(self.admin, m))
        await self.bot._on_message(event(self.admin, m))
        (t,) = self.db.list_recent()
        self.db.transition(t["id"], "reserved")
        await self.bot._download_one(t["id"])
        t = self.db.get(t["id"])
        self.assertEqual(t["state"], "waiting_upload", t["error"])
        return t["id"], Path(t["local_path"])

    async def test_manual_lost_reply_restart(self):
        tid, path = await self.manual()
        original = self.bridge.ingest

        async def lost(item):
            await original(item)
            raise Unavailable

        with patch.object(self.bridge, "ingest", lost):
            await self.bot._upload_one(tid)
        self.assertEqual(len(self.rows()), 1)
        self.assertTrue(path.exists())
        self.db.recover(self.s.download_dir)
        await self.bot._upload_one(tid)
        t = self.db.get(tid)
        self.assertEqual(t["state"], "completed")
        self.assertFalse(path.exists())
        (row,) = self.rows()
        self.assertEqual(row[0], "手动转存")
        self.assertEqual(row[3], hashlib.sha256(self.data).hexdigest())
        self.assertEqual((self.catalog / "library" / row[3]).read_bytes(), self.data)
        self.assertIn("SHA-256", self.bot._format_task(t, True))

    async def test_channel_and_group(self):
        listener = self.bot.listener
        listener.client = NS(
            is_connected=lambda: True,
            get_messages=AsyncMock(),
            download_media=self.client.download_media,
        )
        repo = listener.plans
        account.write_state(self.db, account=42, enabled=True, status="synthetic")
        with patch(
            "tg2cloud.listening.service.verified_chat",
            new=AsyncMock(return_value=NS(title="测试")),
        ):
            for mid, chat, title in [(7, -1001, "频道"), (8, -1234, "群组")]:
                source = repo.save_source(
                    self.admin,
                    account=42,
                    chat=chat,
                    title=title,
                    cursor=0,
                    config={"rules": {"groups": [{"types": ["视频"]}]}},
                )
                repo.change_source(
                    self.admin, source["id"], source["revision"], enabled=True
                )
                source = repo.source(self.admin, source["id"])
                await listener.receive(
                    source, message(1, chat=chat, kind="photo", original="photo.jpg")
                )
                self.assertFalse(repo.pending(self.admin))
                m = message(mid, chat=chat, size=len(self.data))
                await listener.receive(source, m)
                await listener.receive(source, m)
                (p,) = repo.pending(self.admin)
                self.assertEqual(snapshot(self.bot)["pending"], 1)
                t, _ = repo.submit(self.admin, p["id"], p["revision"])
                tid = t["id"]
                listener.client.get_messages.return_value = m
                self.db.transition(tid, "reserved")
                await self.bot._download_one(tid)
                await self.bot._upload_one(tid)
                final = self.db.get(tid)
                self.assertEqual(final["state"], "completed", final["error"])
                self.assertEqual(final["read_identity"], "listener:42")
                self.assertIn(
                    (
                        title,
                        t["target_directory"],
                        t["file_name"],
                        hashlib.sha256(self.data).hexdigest(),
                    ),
                    self.rows(),
                )
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(len(list((self.catalog / "library").iterdir())), 1)
        self.client.get_messages.assert_not_awaited()
        recent = event(self.admin)
        recent.data = b"media:refresh"
        recent.answer = AsyncMock()
        recent.edit = AsyncMock()
        await self.bot._on_callback(recent)
        self.assertEqual(recent.edit.await_args.args[0].count("· 本地 ·"), 1)

    def panel(self, **fields):
        conn = http.client.HTTPConnection("127.0.0.1", self.bridge.port, timeout=5)
        try:
            auth = base64.b64encode(b"admin:synthetic-local-password").decode()
            conn.request(
                "POST" if fields else "GET",
                "/telegram",
                urlencode(fields),
                {
                    "Authorization": "Basic " + auth,
                    "Sec-Fetch-Site": "same-origin",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
            )
            response = conn.getresponse()
            self.assertEqual(response.status, 303 if fields else 200)
            return response.read().decode()
        finally:
            conn.close()

    async def control(self, action, **fields):
        state = snapshot(self.bot)
        if state["sources"] and action not in {"add", "start", "stop"}:
            row = state["sources"][0]
            fields.update(id=row["id"], revision=row["revision"])
        await asyncio.to_thread(
            self.panel, action=action, epoch=state["epoch"], **fields
        )
        result = await exchange(self.bot)
        self.assertIsNotNone(result)
        self.assertIsNone(await exchange(self.bot, result))
        return result["status"]

    async def test_website_listener_auto_import(self):
        listener = self.bot.listener
        account.write_state(self.db, account=42, enabled=False, status="synthetic")
        await exchange(self.bot)
        self.assertEqual(await self.control("start"), "ok")
        listener.client = NS(
            is_connected=lambda: True,
            get_messages=AsyncMock(return_value=[]),
            download_media=self.client.download_media,
        )
        await exchange(self.bot)
        with (
            patch(
                "tg2cloud.listening.service.verified_chat",
                new=AsyncMock(return_value=NS(title="合成频道")),
            ),
            patch("telethon.utils.get_peer_id", return_value=-1001),
        ):
            self.assertEqual(await self.control("add", reference="@synthetic"), "added")
            state = snapshot(self.bot)
            src = state["sources"][0]
            self.assertFalse(src["enabled"] or src["auto"])
            self.assertEqual(src["minimum"], 50 << 20)
            self.assertEqual(await self.control("minimum", minimum=0), "ok")
            self.assertEqual(await self.control("maximum", maximum=200), "ok")
            self.assertEqual(snapshot(self.bot)["sources"][0]["maximum"], 200 << 20)
            self.assertEqual(
                await self.control(
                    "exclude", exclude="广告\r\n内部群\r\n搜索引擎\r\n推广"
                ),
                "ok",
            )
            self.assertEqual(await self.control("auto", confirm="yes"), "ok")
            self.assertEqual(await self.control("enable", confirm="yes"), "ok")
            row = listener.plans.source(self.admin, src["id"])
            self.assertEqual(
                row["config"]["rules"]["exclude"],
                ["广告", "内部群", "搜索引擎", "推广"],
            )
            await listener.receive(row, message(1, caption="推广", size=len(self.data)))
            self.assertFalse(self.db.list_recent())
            m = message(2, size=len(self.data))
            await listener.receive(row, m)
            await listener.receive(row, m)
            self.assertFalse(listener.plans.pending(self.admin))
            (task,) = self.db.list_recent()
            tid = task["id"]
            self.assertEqual(snapshot(self.bot)["queued"], 1)
            self.assertEqual(snapshot(self.bot)["downloading"], 0)
            listener.client.get_messages.return_value = m
            self.db.transition(tid, "reserved")
            await self.bot._download_one(tid)
            await self.bot._upload_one(tid)
            self.assertEqual(self.db.get(tid)["state"], "completed")
            self.assertEqual(len(self.rows()), 1)
            self.assertEqual(await self.control("pause"), "ok")
            self.assertEqual(await self.control("confirm"), "ok")
            self.assertEqual(await self.control("resume", confirm="yes"), "ok")
            self.assertEqual(await self.control("pause"), "ok")
            self.assertEqual(await self.control("stop", confirm="yes"), "ok")
        page = await asyncio.to_thread(self.panel)
        self.assertIn("合成频道", page)
        self.assertIn("/watch/" + hashlib.sha256(self.data).hexdigest(), page)
        self.assertNotIn("@synthetic", page)
        self.assertNotIn("-1001", page)
        self.assertFalse(account.state(self.db)["enabled"])

    async def test_recheck_source_on_website_enable(self):
        listener = self.bot.listener
        listener.client = NS(is_connected=lambda: True, get_messages=AsyncMock())
        account.write_state(self.db, account=42, enabled=True)
        row = listener.plans.save_source(
            self.admin,
            account=42,
            chat=-1001,
            title="权限测试",
            cursor=12,
            config={"rules": {"groups": [{"types": ["视频"]}]}},
        )
        await exchange(self.bot)
        with patch(
            "tg2cloud.listening.service.verified_chat",
            new=AsyncMock(side_effect=PermissionError),
        ):
            self.assertEqual(await self.control("enable", confirm="yes"), "access")
        listener.client.get_messages.assert_not_awaited()
        current = listener.plans.source(self.admin, row["id"])
        self.assertFalse(current["enabled"])
        self.assertEqual(current["cursor"], 12)
        await asyncio.to_thread(
            self.panel,
            action="auto",
            id=row["id"],
            revision=row["revision"],
            confirm="yes",
            epoch=snapshot(self.bot)["epoch"],
        )
        listener.plans.change_source(
            self.admin, row["id"], row["revision"], enabled=False
        )
        result = await exchange(self.bot)
        self.assertEqual(result["status"], "stale")
        self.assertTrue(
            listener.plans.source(self.admin, row["id"])["config"]["confirmation"]
        )

    async def test_manual_review_window_without_listener(self):
        self.bot.listener.plans.preferences(self.admin, {"confirmation": True})
        for mid in range(1, 14):
            m = message(
                mid,
                chat=self.admin,
                size=len(self.data),
                caption="测试视频",
                original=f"sample-{mid}.mp4",
            )
            await self.bot._on_message(event(self.admin, m))
        state = snapshot(self.bot)
        self.assertFalse(state["logged"])
        self.assertEqual(state["pending"], 13)
        self.assertEqual(len(state["plans"]), 12)
        first = state["plans"][0]
        self.assertFalse(first["listener"])
        await exchange(self.bot)
        self.assertEqual(
            await self.control(
                "approve",
                confirm="yes",
                id=first["id"],
                revision=first["revision"],
                stamp=first["stamp"],
            ),
            "queued",
        )
        current = snapshot(self.bot)
        self.assertEqual(current["pending"], 12)
        self.assertGreater(current["plans"][-1]["id"], state["plans"][-1]["id"])
        (task,) = self.db.list_recent()
        self.assertEqual(task["read_identity"], "bot")
        self.assertEqual(task["message_id"], 1)

    async def test_website_plan_review(self):
        listener = self.bot.listener
        listener.client = NS(
            is_connected=lambda: True,
            get_messages=AsyncMock(),
            download_media=self.client.download_media,
        )
        account.write_state(self.db, account=42, enabled=True, status="synthetic")
        repo = listener.plans
        source = repo.save_source(
            self.admin,
            account=42,
            chat=-1001,
            title="合成频道",
            cursor=0,
            config={"rules": {"groups": [{"types": ["视频"]}]}, "confirmation": True},
        )
        repo.change_source(self.admin, source["id"], source["revision"], enabled=True)
        row = repo.source(self.admin, source["id"])

        async def action(op, expected, *, stale=False):
            state = snapshot(self.bot)
            p = state["plans"][0]
            await exchange(self.bot)
            page = await asyncio.to_thread(self.panel)
            self.assertIn("待确认入库", page)
            self.assertNotIn("-1001", page)
            self.assertNotIn("listener:42", page)
            await asyncio.to_thread(
                self.panel,
                epoch=state["epoch"],
                action=op,
                id=p["id"],
                revision=p["revision"],
                stamp=p["stamp"],
                confirm="yes",
            )
            if stale:
                repo.edit(self.admin, p["id"], p["revision"], name="新的标题.mp4")
            result = await exchange(self.bot)
            self.assertEqual(result["status"], expected)
            self.assertIsNone(await exchange(self.bot, result))

        m = message(24, chat=-1001, size=len(self.data))
        with patch(
            "tg2cloud.listening.service.verified_chat",
            new=AsyncMock(return_value=NS(title="合成频道")),
        ):
            await listener.receive(row, m)
        await action("ignore", "stale", stale=True)
        await action("ignore", "ignored")
        self.assertFalse(self.db.list_recent())
        m = message(25, chat=-1001, size=len(self.data))
        with patch(
            "tg2cloud.listening.service.verified_chat",
            new=AsyncMock(return_value=NS(title="合成频道")),
        ):
            await listener.receive(row, m)
        listener.client.get_messages.return_value = m
        with patch(
            "tg2cloud.listening.service.verified_chat",
            new=AsyncMock(side_effect=PermissionError),
        ):
            await action("approve", "access")
        self.assertFalse(self.db.list_recent())
        with patch(
            "tg2cloud.listening.service.verified_chat",
            new=AsyncMock(return_value=NS(title="合成频道")),
        ):
            await action("approve", "queued")
        self.assertEqual(snapshot(self.bot)["pending"], 0)
        (task,) = self.db.list_recent()
        self.assertEqual(task["read_identity"], "listener:42")
        self.assertEqual(task["state"], "queued")

    async def test_bot_archive_panel(self):
        tid, _ = await self.manual()
        await self.bot._upload_one(tid)
        video = self.rows()[0][3]
        with closing(sqlite3.connect(self.catalog / "media.db")) as c, c:
            c.execute("INSERT INTO drives VALUES('ARCHIVE','115','42',0)")
            c.execute(
                "INSERT INTO archives(video,target,name,state,release) VALUES(?,'ARCHIVE','fixture.mp4','waiting',0)",
                (video,),
            )
            # Today's scheduled run has already completed. Resuming the task
            # must return it to waiting without starting a cloud transfer.
            c.execute(
                "UPDATE policy SET target='ARCHIVE',mode='daily',at_time='23:59',last_day=?",
                (time.strftime("%Y-%m-%d"),),
            )
        self.bridge.origin = "https://media.example"

        def callback(data, actor=None):
            u = actor or self.admin
            return NS(
                sender_id=u, chat_id=u, data=data, answer=AsyncMock(), edit=AsyncMock()
            )

        def button(e, prefix):
            return next(
                getattr(b, "type", b)
                for row in e.edit.await_args.kwargs["buttons"]
                for b in row
                if b.text.startswith(prefix)
            )

        e = callback(b"media:refresh")
        await self.bot._on_callback(e)
        self.assertIn("等待归档", e.edit.await_args.args[0])
        self.assertEqual(button(e, "播放").url, "https://media.example/watch/" + video)
        pause = button(e, "暂停").data
        self.assertLessEqual(len(pause), 64)
        denied = callback(pause, 555)
        await self.bot._on_callback(denied)
        denied.edit.assert_not_awaited()
        e = callback(pause)
        await self.bot._on_callback(e)
        self.assertIn("已暂停", e.edit.await_args.args[0])
        self.assertIn("归档已暂停", await asyncio.to_thread(self.panel))
        with closing(sqlite3.connect(self.catalog / "media.db")) as c:
            self.assertEqual(
                c.execute("SELECT video FROM archive_pauses").fetchone()[0], video
            )
        replay = callback(pause)
        await self.bot._on_callback(replay)
        replay.edit.assert_not_awaited()
        resume = callback(button(e, "恢复").data)
        await self.bot._on_callback(resume)
        self.assertIn("等待归档", resume.edit.await_args.args[0])
        with closing(sqlite3.connect(self.catalog / "media.db")) as c:
            self.assertEqual(
                c.execute("SELECT count(*) FROM archive_pauses").fetchone()[0], 0
            )
            self.assertEqual(
                c.execute("SELECT state,attempts FROM archives").fetchone(),
                ("waiting", 0),
            )
        self.assertEqual(self.db.get(tid)["state"], "completed")
        self.assertEqual((self.catalog / "library" / video).read_bytes(), self.data)

    async def test_media_links_and_stale_website(self):
        account.write_state(self.db, account=42, enabled=False, status="synthetic")
        await exchange(self.bot)
        await asyncio.to_thread(
            self.panel, action="start", epoch=snapshot(self.bot)["epoch"]
        )
        account.write_state(self.db, account=43, enabled=False)
        self.assertIsNone(await exchange(self.bot))
        self.assertFalse(account.state(self.db)["enabled"])
        self.bridge.origin = "https://media.example"
        e = event(self.admin, text="/media")
        await self.bot._on_message(e)
        self.assertIn("https://media.example/telegram", e.reply.await_args.args[0])
        other = event(555, text="/media")
        await self.bot._on_message(other)
        other.reply.assert_not_awaited()
        tid, _ = await self.manual()
        await self.bot._upload_one(tid)
        self.assertIn(
            "https://media.example/watch/" + hashlib.sha256(self.data).hexdigest(),
            self.bot._notify.await_args.args[0],
        )

    async def test_scheduler(self):
        self.bot.snapshot = NS(
            monotonic_at=time.monotonic(),
            memory_available=2 << 30,
            filesystems=(),
            disk_free=8 << 30,
        )
        self.bot.download_window.value = self.bot.upload_window.value = 1
        m = message(41, chat=self.admin, size=len(self.data))
        self.client.get_messages.return_value = m
        await self.bot._on_message(event(self.admin, m))
        await self.bot._start_downloads()
        self.assertTrue(self.bot.download_tasks)
        await asyncio.gather(*self.bot.download_tasks.values())
        await self.bot._start_uploads()
        self.assertTrue(self.bot.upload_tasks)
        await asyncio.gather(*self.bot.upload_tasks.values())
        (t,) = self.db.list_recent()
        self.assertEqual(t["state"], "completed")
        self.assertEqual(t["verification_method"], "sha256")
        self.assertEqual(len(self.rows()), 1)

    async def test_cleanup_crash_after_unlink(self):
        tid, path = await self.manual()
        original = self.db.transition

        def interrupted(task_id, state, **fields):
            if state == "completed":
                raise asyncio.CancelledError
            return original(task_id, state, **fields)

        with (
            patch.object(self.db, "transition", interrupted),
            self.assertRaises(asyncio.CancelledError),
        ):
            await self.bot._upload_one(tid)
        self.assertFalse(path.exists())
        self.db.recover(self.s.download_dir)
        self.assertEqual(self.db.get(tid)["state"], "cleanup_pending")
        await self.bot._upload_one(tid)
        self.assertEqual(self.db.get(tid)["state"], "completed")
        self.assertEqual(len(self.rows()), 1)

    async def test_no_stream_or_nonvideo_download(self):
        for mid, name, size in [
            (1, "lesson.mp4", self.s.local_budget_bytes + 1),
            (2, "lesson.pdf", 100),
        ]:
            m = message(
                mid,
                chat=self.admin,
                original=name,
                kind="video" if mid == 1 else "document",
                size=size,
            )
            await self.bot._on_message(event(self.admin, m))
            tid = self.db.list_recent()[0]["id"]
            self.db.transition(
                tid, "reserved", transfer_mode="stream" if mid == 1 else "local"
            )
            await self.bot._download_one(tid)
            self.assertEqual(self.db.get(tid)["state"], "download_failed")
        self.client.get_messages.assert_not_awaited()
        self.assertFalse(self.rows())

    async def test_commands_and_retry(self):
        client = AsyncMock()
        with patch.object(self.bot, "client", client):
            await self.bot._register_bot_menu()
        names = [c.command for c in client.await_args_list[0].args[0].commands]
        self.assertIn("status", names)
        self.assertNotIn("orphans", names)
        self.assertNotIn("WebDAV", self.bot._format_doctor())
        tid, path = await self.manual()
        with patch.object(self.bridge, "ingest", AsyncMock(side_effect=Unavailable)):
            for _ in range(self.s.max_retries + 1):
                await self.bot._upload_one(tid)
        t = self.db.get(tid)
        self.assertEqual(t["state"], "upload_failed_retained")
        self.assertTrue(path.exists())
        self.assertTrue(self.bot._retry_task(t))
        await self.bot._upload_one(tid)
        self.assertEqual(self.db.get(tid)["state"], "completed")

    async def test_unsigned_echo_cannot_authorize_cleanup(self):
        tid, path = await self.manual()
        with patch("media.bot.bridge.http.client.HTTPConnection") as http:
            conn = http.return_value
            response = conn.getresponse.return_value
            response.status = 200
            response.getheader.return_value = ""

            def echo(_limit):
                import json

                body = json.loads(conn.request.call_args.args[2])
                return json.dumps(
                    {k: body[k] for k in ("key", "sha256", "size")}
                ).encode()

            response.read.side_effect = echo
            await self.bot._upload_one(tid)
        self.assertTrue(path.exists())
        self.assertNotEqual(self.db.get(tid)["state"], "completed")
        self.assertFalse(self.rows())
        self.assertNotIn("Authorization", conn.request.call_args.args[3])

    async def test_bad_receipt(self):
        tid, path = await self.manual()
        with patch.object(
            self.bridge, "request", return_value={"size": len(self.data)}
        ):
            await self.bot._upload_one(tid)
        self.assertEqual(self.db.get(tid)["state"], "verification_failed_retained")
        self.assertTrue(path.exists())
        self.assertFalse(self.rows())

    async def test_changed_during_handoff(self):
        tid, path = await self.manual()
        original = self.bridge.ingest

        async def changed(item):
            await original(item)
            path.unlink()
            path.write_bytes(b"different")

        with patch.object(self.bridge, "ingest", changed):
            await self.bot._upload_one(tid)
        self.assertEqual(path.read_bytes(), b"different")
        self.assertEqual(self.db.get(tid)["state"], "verification_failed_retained")
