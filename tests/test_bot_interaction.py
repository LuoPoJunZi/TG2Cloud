"""Offline Telegram UI journeys with real callback payloads and isolated SQLite."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from test_listening import event, message
from test_scenarios import make_service, make_settings
from test_telethon_compat import callback_data

from tg2cloud.domain.actors import user_scope
from tg2cloud.domain.planning import name_plan
from tg2cloud.listening import account, rules
from tg2cloud.listening.service import Listener
from tg2cloud.monitoring.resources import ResourceSnapshot
from tg2cloud.persistence.plans import PENDING_PAGE_SIZE
from tg2cloud.persistence.sqlite import TaskDB
from tg2cloud.telegram import editor, planning


class BotMenuTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = make_settings(Path(tmp.name))
        self.db = TaskDB(self.settings.data_dir / "tg2cloud.db")
        self.addCleanup(self.db.close)
        self.bot = make_service(self.settings, self.db)
        self.bot.listener = Listener(self.bot)
        self.repo = self.bot.listener.plans
        self.admin = self.settings.allowed_user_id
        self.scope = user_scope(self.admin)
        self.scope.__enter__()
        self.addCleanup(self.scope.__exit__, None, None, None)
        self.bot.listener.client = NS(get_messages=AsyncMock(return_value=[message(99)]))
        self.bot.rclone = NS(ensure_directory=AsyncMock())
        account.write_state(self.db, enabled=True, account=42, status="正常监听")
        self.rows = []
        self.bot.snapshot = ResourceSnapshot(10, 2 * 1024**3, 0, 60 * 1024**3, 0, time.time())
        self.bot.destination_last_checked = time.time()
        self.bot.destination_healthy = True
        self.bot.upload_window = self.bot.download_window = NS(value=1)

    def source(self, i):
        return self.repo.save_source(self.admin, account=42, chat=-1000 - i, title=f"来源{i}",
                                     cursor=1, config={"rules": rules.defaults(), "confirmation": True},
                                     target_base=self.settings.cd2_target)

    def task(self, seq, state="queued"):
        row, _ = self.db.create_task(sender_id=self.admin, chat_id=self.admin, message_id=seq,
                                     file_name=f"sample{seq}.bin", file_size=4)
        self.db.update(row["id"], state=state)
        return self.db.get(row["id"])

    def capture(self, e):
        calls = [*e.reply.await_args_list, *e.edit.await_args_list, *e.respond.await_args_list]
        self.assertTrue(calls, str(e.answer.await_args))
        self.text = "\n".join(call.args[0] for call in calls)
        self.rows = calls[-1].kwargs.get("buttons") or []

    def labels(self):
        return [button.text for row in self.rows for button in row]

    def find(self, label):
        self.assertIn(label, self.labels())
        return next(button for row in self.rows for button in row if button.text == label)

    def ev(self):
        e = event(self.admin)
        e.answer, e.edit, e.respond = AsyncMock(), AsyncMock(), AsyncMock()
        return e

    async def click(self, value):
        e = self.ev()
        e.data = value if isinstance(value, bytes) else callback_data(self.find(value))
        await self.bot._on_callback(e)
        e.answer.assert_awaited_once()
        self.capture(e)

    async def type(self, text):
        e = self.ev()
        e.raw_text = text
        await self.bot._on_message(e)
        self.capture(e)

    def watched(self, source, mid):
        return self.db.create_task(sender_id=self.admin, chat_id=source["chat"], message_id=mid,
                                   file_name=f"watch{mid}.bin", file_size=4, read_identity="listener:42",
                                   source_id=source["id"])[0]["id"]

    async def test_delete_choice_cancels_only_previewed_untouched_tasks(self):
        source = self.source(1)
        queued, started, protected = [self.watched(source, i) for i in range(3, 6)]
        self.db.update(protected, remote_temp_path="temp")
        manual = self.task(10)
        await self.click(b"menu:listen")
        await self.click(next(label for label in self.labels() if "来源1" in label))
        await self.click("删除来源")
        self.db.update(started, state="reserved")
        late = self.watched(source, 7)
        await self.click("删除并取消 2 项排队")
        self.assertIn("已取消 1 项", self.text)
        self.assertEqual(self.db.get(queued)["state"], "cancelled")
        self.assertEqual(self.db._conn.execute("SELECT released FROM quota_ledger WHERE task_id=?", (queued,)).fetchone()[0], 1)
        self.assertEqual(self.db.get(started)["state"], "reserved")
        for tid in (late, protected, manual["id"]):
            self.assertEqual(self.db.get(tid)["state"], "queued")

    async def test_deleted_queue_review_and_stale_confirmation(self):
        source = self.source(1)
        tid = self.watched(source, 2)
        await self.click(b"menu:listen")
        await self.click(next(label for label in self.labels() if "来源1" in label))
        await self.click("删除来源")
        await self.click("仅删除来源，保留任务")
        await self.click("监听队列")
        await self.click("已删除来源 · 1 项排队")
        await self.click(self.labels()[0])
        stale = callback_data(self.find("确认取消排队"))
        self.source(1)
        await self.click(stale)
        self.assertEqual(self.db.get(tid)["state"], "queued")
        with self.assertRaises(PermissionError):
            self.repo.cancel_backlog(self.admin+1, source["id"], 1, (tid,))

    async def test_deleted_queue_keeps_requeued_and_other_sources(self):
        source = self.source(1)
        tid = self.watched(source, 2)
        recovered = self.watched(source, 3)
        self.db.update(recovered, state="downloading")
        self.db.update(recovered, state="queued")
        other = self.watched(self.source(2), 4)
        self.repo.change_source(self.admin, source["id"], source["revision"], delete=True)
        await self.click(b"menu:listen")
        await self.click("监听队列")
        await self.click("已删除来源 · 2 项排队")
        await self.click(self.labels()[0])
        self.assertIn("可取消 1 项", self.text)
        await self.click("确认取消排队")
        self.assertEqual(self.db.get(tid)["state"], "cancelled")
        for task_id in (other, recovered):
            self.assertEqual(self.db.get(task_id)["state"], "queued")

    async def test_doctor_separates_history_from_current_probe_and_old_queue(self):
        from tg2cloud.monitoring.observations import record_event
        self.bot.destination_error = ""
        record_event(self.bot, "destination_authentication")
        self.db.create_task(chat_id=self.admin, message_id=99, sender_id=self.admin, file_name="old.bin",
                            file_size=4, created_at=time.time()-90000)
        self.assertIn("当前目录探测通过", self.bot._format_doctor())
        self.assertIn("排队已满 24 小时", self.bot._format_doctor())
        self.bot.destination_healthy = False
        self.assertIn("当前未就绪", self.bot._format_doctor())
        self.assertNotIn("认证异常", self.bot._format_vps_resources())

    async def test_listener_queue_presets_and_compact_resources(self):
        self.source(1)
        await self.click(b"menu:listen")
        await self.click("监听队列")
        self.assertIn("0 / 2000", self.text)
        self.assertIn("近 24 小时新增", self.text)
        self.assertIn("排队容量", self.text)
        stale = callback_data(self.find("小队列 · 50 / 500"))
        await self.click("大队列 · 150 / 5000")
        self.assertEqual(self.bot.listener.inbox.limits(), (150, 5000))
        await self.click(stale)
        self.assertEqual(self.bot.listener.inbox.limits(), (150, 5000))
        self.task(1)
        self.bot.listener.download_limited(12)
        text = self.bot._format_vps_resources()
        self.assertIn("⚠️ Telegram 下载限速中", text)
        self.assertNotIn("排队", text)
        self.assertNotIn("分块等待", text)
        self.assertNotIn("近 60 秒", text)
        self.bot.destination_error = ""
        doctor = self.bot._format_doctor()
        for detail in ("近 60 秒", "分块等待剩余", "排队 1", "监听窗口", "已落盘约", "余量"):
            self.assertIn(detail, doctor)
        self.assertEqual(len(text.splitlines()), 9)
        self.assertIn("GB\n⚠️ Telegram 下载限速中\n\n🕐", text)

    def test_resource_page_prioritizes_one_warning_and_clears_on_recovery(self):
        self.bot.listener.download_limited(10)
        account.write_state(self.db, cooldown_until=time.time()+20)
        self.db.set_paused(True)
        text = self.bot._format_vps_resources()
        self.assertEqual(text.count("⚠️"), 1)
        self.assertIn("调度已暂停", text)
        self.db.set_paused(False)
        self.assertIn("监听账号冷却中", self.bot._format_vps_resources())
        account.write_state(self.db, cooldown_until=0)
        self.assertIn("Telegram 下载限速中", self.bot._format_vps_resources())
        self.bot.listener.chunk_until = 0
        self.assertNotIn("⚠️", self.bot._format_vps_resources())

    def test_listener_limits_visible_without_changing_backoff(self):
        from tg2cloud.deployment.readiness import admission_lines
        from tg2cloud.monitoring.readiness import admission
        self.bot.download_window = NS(value=8)
        self.bot.listener.download_limited(10)
        report = admission(self.bot, 0, 20 * 1024**3, queued=2)
        self.assertEqual(report["listener_window"], 4)
        self.assertGreater(report["chunk_wait_seconds"], 0)
        self.assertEqual(report["listener_hard"], 2000)
        self.assertIn("监听下载上限：4", "".join(admission_lines(report)))
        self.assertEqual(self.bot.listener.download_backoff.cap, 4)
        self.assertEqual(self.bot.download_window.value, 8)

    async def test_dynamic_account_controls_and_last_page_return(self):
        for index in range(1, 11):
            self.source(index)
        await self.click(b"menu:listen")
        self.assertNotIn("首次登录", self.text)
        self.assertNotIn("启用监听账号", self.labels())
        self.assertEqual(self.labels()[-1], "返回系统状态")
        self.assertEqual(len([v for v in self.labels() if v.startswith("来源")]), 8)
        await self.click("下一页")
        await self.click("来源10 · 暂停")
        await self.click("筛选规则")
        await self.click("取消返回")
        await self.click("返回监听管理")
        self.assertIn("第 2 / 2 页", self.text)
        await self.click("停用监听账号")
        await self.click("取消返回")
        self.assertTrue(account.state(self.db)["enabled"])
        await self.click("停用监听账号")
        await self.click("确认停用监听账号")
        self.assertIn("启用监听账号", self.labels())
        self.assertNotIn("停用监听账号", self.labels())
        self.assertNotIn("添加来源", self.labels())
        await self.click("启用监听账号")
        self.assertTrue(account.state(self.db)["enabled"])

    async def test_login_prompt_only_without_account(self):
        account.write_state(self.db, account=None, enabled=False, status="未登录")
        await self.click(b"menu:listen")
        self.assertIn("登录监听账号", self.text)
        self.assertNotIn("添加来源", self.labels())
        self.assertNotIn("启用监听账号", self.labels())

    async def test_quick_activation_is_explicit_and_uses_new_cursor(self):
        for i, confirm in enumerate([False, True], 1):
            with patch.object(self.bot.listener, "_resolve", AsyncMock(return_value=(NS(title=f"频道{i}"), [message(12)]))), \
                    patch("telethon.utils.get_peer_id", return_value=-5000 - i):
                await self.click(b"menu:listen")
                await self.click("添加来源")
                await self.type("@fixture")
            source = self.repo.sources(self.admin)[-1]
            self.assertFalse(source["enabled"])
            self.assertTrue(source["config"]["confirmation"])
            self.assertIn("暂不启用", self.labels())
            with patch("tg2cloud.listening.service.verified_chat", new=AsyncMock()) as check:
                await self.click("启用确认转存" if confirm else "启用自动转存")
            check.assert_awaited_once()
            row = self.repo.source(self.admin, source["id"])
            self.assertTrue(row["enabled"], self.text)
            self.assertEqual(row["cursor"], 99)
            self.assertEqual(row["config"]["confirmation"], confirm)
            self.assertEqual(self.db.counts(), {})

    async def test_stale_shortcut_never_enables_changed_rule(self):
        source = self.source(1)
        e = self.ev()
        await planning.added_source(self.bot, e, source)
        self.capture(e)
        self.repo.change_source(self.admin, source["id"], source["revision"], enabled=False)
        await self.click("启用自动转存")
        self.assertFalse(self.repo.source(self.admin, source["id"])["enabled"])
        self.bot.listener.client.get_messages.assert_not_awaited()

    async def test_account_change_during_enable_keeps_source_paused(self):
        source = await self.bot.listener.prepare_directory(self.admin, self.source(1))
        e = self.ev()
        await planning.added_source(self.bot, e, source)
        self.capture(e)
        async def changed(*args, **kwargs):
            account.write_state(self.db, account=99)
            return [message(22)]
        self.bot.listener.client.get_messages.side_effect = changed
        with patch("tg2cloud.listening.service.verified_chat", new=AsyncMock()):
            await self.click("启用自动转存")
        self.assertEqual(self.repo.source(self.admin, source["id"]), source)

    async def test_summary_partitions_filter_before_dedup_and_details_use_one_read(self):
        source = self.source(1)
        data = {"file_name": "sample", "filter_matched": True, "filter_reason": "包含规则组命中",
                "admission_reason": "重复文件"}
        results = [(1, False, "重复文件", data),
                   (2, False, "重复事件", data | {"filter_matched": False, "filter_reason": "大小不符：实际 1 MB"})]
        results += [(i, True, "匹配", data | {"admission_reason": "未发现重复"}) for i in range(3, 7)]
        with patch.object(self.bot.listener, "test", new=AsyncMock(return_value=results)) as test:
            await self.click(b"menu:listen")
            await self.click("来源1 · 暂停")
            await self.click("测试规则")
            self.assertIn("符合筛选 5", self.text)
            self.assertIn("可转存 4", self.text)
            self.assertIn("重复文件或消息 1", self.text)
            self.assertIn("大小不符 1", self.text)
            self.assertNotIn("sample", self.text)
            await self.click("查看详情")
            self.assertIn("实际 1 MB", self.text)
            await self.click("下一页")
            self.assertIn("#6", self.text)
            await self.click("返回汇总")
            test.assert_awaited_once_with(self.admin, source["id"])
        self.assertEqual(self.db.counts(), {})

    async def test_draft_lists_accept_mixed_delimiters_and_return_after_save(self):
        source = self.source(1)
        await self.click(b"menu:listen")
        await self.click("来源1 · 暂停")
        await self.click("筛选规则")
        await self.click("包含关键词")
        await self.click("添加")
        await self.type(" 物理,数学， New York\n数学、物理,,")
        self.assertIn("已添加 3 项", self.text)
        self.assertEqual(self.repo.source(self.admin, source["id"]), source)
        await self.click("返回编辑")
        await self.click("保存修改")
        self.assertIn("已保存", self.text)
        self.assertIn("返回监听管理", self.labels())
        values = self.repo.source(self.admin, source["id"])["config"]["rules"]["groups"][0]["keywords"]
        self.assertEqual(values, ["物理", "数学", "New York"])
        self.assertEqual(editor.lines_input(".MP4,mp4，mkv", "extensions"), ["mp4", "mkv"])
        self.assertEqual(editor.lines_input("a,b\nc", "prefixes"), ["a,b", "c"])

    async def test_expired_text_does_not_apply_and_reopens_field(self):
        source = self.source(1)
        await self.click(b"menu:listen")
        await self.click("来源1 · 暂停")
        await self.click("筛选规则")
        await self.click("包含关键词")
        await self.click("添加")
        pending = planning.interactions(self.bot)[self.admin]
        self.bot._plan_interactions[self.admin] = (time.monotonic() - 1, pending[1])
        editor.drafts(self.bot)[self.admin].expires = time.monotonic() - 1
        await self.type("discard")
        self.assertIn("过期", self.text)
        await self.click("重新填写")
        self.assertIn("请输入包含关键词", self.text)
        await self.type("new")
        self.assertNotIn("discard", self.text)
        self.assertEqual(self.repo.source(self.admin, source["id"]), source)

    async def test_queue_page_survives_refresh_and_cancel_decline(self):
        for seq in range(1, 9):
            self.task(seq)
        await self.click(b"queue:2")
        await self.click("查看 #1")
        await self.click("刷新进度")
        await self.click("取消任务")
        await self.click("放弃操作")
        await self.click("返回任务列表")
        self.assertIn("第 2 页", self.text)
        self.assertEqual(self.db.get(1)["state"], "queued")

    async def test_task_search_back_is_scoped_to_message_not_latest_query(self):
        self.task(1)
        self.task(2)
        await self.type("/search sample1")
        await self.click("查看 #1")
        back = callback_data(self.find("返回查询结果"))
        await self.type("/search sample2")
        await self.click(back)
        self.assertIn("sample1.bin", self.text)
        self.assertNotIn("sample2.bin", self.text)

    async def test_pending_rename_keeps_page_and_parent(self):
        for i in range(1, PENDING_PAGE_SIZE + 2):
            self.repo.create(self.admin, rules.facts(message(i, chat=self.admin)),
                             name_plan("one.mp4", "", "one.mp4"), batch=str(i))
        await self.click(b"menu:transfer")
        await self.click("待确认列表")
        await self.click("下一页")
        await self.click(self.rows[0][0].text)
        await self.click("修改名称")
        await self.type("新名称")
        await self.click("返回待确认列表")
        self.assertIn("新名称", self.rows[0][0].text)
        self.assertIn("返回转存设置", self.labels())
        self.assertNotIn("下一页", self.labels())

    async def test_failure_action_tracks_real_copy_and_review(self):
        task = self.task(1, "upload_failed_retained")
        path = self.settings.download_dir / "1-sample1.bin"
        path.write_bytes(b"data")
        self.db.update(task["id"], local_path=str(path))
        await self.click(b"task:view:1")
        self.assertIn("重新上传", self.labels())
        path.write_bytes(b"x")
        await self.click("刷新进度")
        self.assertIn("重新下载", self.labels())
        self.db.update(task["id"], failure_kind="remote_conflict")
        await self.click("刷新进度")
        self.assertIn("换名重传", self.labels())
        self.assertNotIn("重新下载", self.labels())

    async def test_retained_files_page_survives_pin(self):
        for i in range(1, 8):
            task = self.task(i, "upload_failed_retained")
            path = self.settings.download_dir / f"{task['id']}-sample{i}.bin"
            path.write_bytes(b"data")
            self.db.update(task["id"], local_path=str(path), failure_kind="network")
        await self.click(b"menu:transfer")
        await self.click("失败保留管理")
        await self.click("查看文件")
        self.assertIn("网络异常", self.text)
        await self.click("下一页")
        await self.click(self.rows[0][0].text)
        await self.click("永久保留")
        await self.click("返回保留文件")
        self.assertIn("永久保留", self.text)
        self.assertIn("上一页", self.labels())

    def test_wait_reasons_obey_resource_and_retry_state(self):
        task = self.task(1)
        self.bot.download_tasks[2] = object()
        self.assertIn("等待下载位置", self.bot._format_queue_task(task))
        self.db.set_paused(True)
        self.assertIn("调度已暂停", self.bot._format_task(task))
        self.db.set_paused(False)
        self.bot.download_tasks.clear()
        self.bot.upload_tasks[2] = object()
        self.assertIn("等待上传位置", self.bot._format_task(task | {"state": "waiting_upload"}))
        self.assertIn("等待个人并发额度", self.bot._format_task(task | {"wait_reason": "等待个人并发额度"}))
        self.assertIn("等待自动重试", self.bot._format_queue_task(task | {"next_retry_at": time.time() + 50}))
        self.bot.destination_healthy = False
        self.bot._destination_next_probe_at = time.monotonic() + 30
        self.assertIn("WebDAV 冷却", self.bot._format_task(task))
        self.bot.listener.wait_records[1] = {"until": time.monotonic() + 20}
        self.assertIn("Telegram 限流", self.bot._format_queue_task(task | {"state": "downloading", "source_id": 1}))
        self.assertIn("Telegram 限流", self.bot._format_queue_task(task | {"state": "streaming", "source_id": 1}))

    async def test_source_buttons_reject_other_actor_without_consuming(self):
        self.source(1)
        await self.click(b"menu:listen")
        button = callback_data(self.find("来源1 · 暂停"))
        other = self.ev()
        other.data = button
        with user_scope(self.admin + 1):
            await planning.callback(self.bot, other)
        self.assertTrue(other.answer.await_args.kwargs["alert"])
        other.edit.assert_not_awaited()
        await self.click(button)
        self.assertIn("来源1", self.text)

    async def test_old_cancel_does_not_clear_a_new_field(self):
        await self.click(b"menu:listen")
        await self.click("添加来源")
        cancel = callback_data(self.find("取消填写"))
        await self.click(b"menu:listen")
        await self.click("添加来源")
        current = planning.interactions(self.bot)[self.admin]
        await self.click(cancel)
        self.assertIn("页面已变化", self.text)
        self.assertIs(planning.interactions(self.bot)[self.admin], current)

    async def test_draft_details_return_without_saving_or_rereading(self):
        original = self.source(1)
        await self.click(b"menu:listen")
        await self.click("来源1 · 暂停")
        await self.click("筛选规则")
        await self.click("排除关键词")
        await self.click("添加")
        await self.type("课程，广告,学习")
        await self.click("返回编辑")
        await self.click("测试规则")
        self.bot.listener.client.get_messages.return_value = [message(3, size=100)]
        with patch("tg2cloud.listening.service.verified_chat", new=AsyncMock()):
            await self.click("测试最近消息（草稿）")
            self.assertIn("文件过小 1", self.text)
            await self.click("查看详情")
            self.assertIn("要求至少", self.text)
            await self.click("返回汇总")
            await self.click("返回规则")
        self.bot.listener.client.get_messages.assert_awaited_once()
        self.assertIn("等 5 项", self.text)
        await self.click("排除关键词")
        self.assertIn("4. 课程", self.text)
        self.assertIn("5. 学习", self.text)
        self.assertEqual(self.repo.source(self.admin, original["id"]), original)

    async def test_queue_uses_only_one_wait_snapshot_and_no_network(self):
        for i in range(1, 6):
            self.task(i)
        with patch.object(self.db, "is_paused", wraps=self.db.is_paused) as paused:
            await self.click(b"queue:1")
            paused.assert_called_once()
        self.bot.listener.client.get_messages.assert_not_awaited()

    def test_resource_protection_does_not_add_home_buttons(self):
        self.task(1)
        buttons = self.bot._home_buttons()
        for free, memory, expected in [(1, 2 * 1024**3, "磁盘空间不足"), (60 * 1024**3, 1, "可用内存不足")]:
            self.bot.snapshot = ResourceSnapshot(10, memory, 0, free, 0, time.time())
            self.assertIn(expected, self.bot._runtime_status_line())
            self.assertIn(expected, self.bot._format_queue_task(self.db.get(1)))
        self.assertEqual([len(row) for row in buttons], [3, 2])

    async def test_bulk_only_enables_new_ready_sources(self):
        original = self.source(1)
        async def resolve(ref):
            if ref == "@bad":
                raise OSError("do not echo this")
            return NS(title=ref), [message(12)]
        await self.click(b"menu:listen")
        await self.click("添加来源")
        with patch.object(self.bot.listener, "_resolve", side_effect=resolve), \
                patch("telethon.utils.get_peer_id", side_effect=[-1001, -2002, -2003]):
            await self.type("@existing\n@two\n@two\n@bad\n@three")
        self.assertIn("成功 2 · 重复 2 · 失败 1", self.text)
        self.assertNotIn("do not echo", self.text)
        sources = self.repo.sources(self.admin)
        self.assertTrue(all(not row["enabled"] for row in sources))
        with patch("tg2cloud.listening.service.verified_chat", new=AsyncMock()) as checked:
            await self.click("全部启用自动转存")
            await self.click("确认全部启用")
        self.assertEqual(checked.await_count, 2)
        self.assertIn("成功 2", self.text)
        before, *others = self.repo.sources(self.admin)
        self.assertEqual(before, original)
        self.assertTrue(all(s["enabled"] and s["cursor"] == 99 and not s["config"]["confirmation"] for s in others))

    async def test_bulk_bound_and_cooldown_stop(self):
        from telethon.errors import FloodWaitError
        await self.click(b"menu:listen")
        await self.click("添加来源")
        with patch.object(self.bot.listener, "_resolve", side_effect=FloodWaitError(request=None, capture=90)) as resolve:
            await self.type("\n".join(f"@test{i}" for i in range(11)))
            resolve.assert_not_awaited()
            self.assertIn("10", self.text)
            await self.type("@a\n@b\n@c")
            resolve.assert_awaited_once()
        self.assertIn("未处理 2", self.text)
        self.assertEqual(self.repo.sources(self.admin), [])

    async def test_bulk_enable_rechecks_each_revision_and_directory(self):
        a, b = self.source(1), self.source(2)
        self.repo.change_source(self.admin, b["id"], b["revision"], enabled=False)
        from tg2cloud.telegram.sources import bulk
        e = self.ev()
        with patch("tg2cloud.listening.service.verified_chat", new=AsyncMock()):
            await bulk(self.bot, e, self.admin, [(s["id"], s["revision"]) for s in (a, b)], confirmation=True)
        self.capture(e)
        self.assertIn("成功 1 · 重复 0 · 失败 1", self.text)
        self.assertTrue(self.repo.source(self.admin, a["id"])["config"]["confirmation"])
        self.assertFalse(self.repo.source(self.admin, b["id"])["enabled"])

    async def test_notes_search_and_clear_preserve_original_folder(self):
        source = self.source(1)
        self.source(2)
        await self.click(b"menu:listen")
        await self.click("来源1 · 暂停")
        await self.click("设置备注")
        await self.type("My Class")
        self.assertIn("备注：My Class", self.text)
        await self.click("返回监听管理")
        self.assertIn("My Class · 暂停", self.labels())
        await self.click("搜索来源")
        await self.type("CLASS")
        self.assertNotIn("来源2 · 暂停", self.labels())
        await self.click("My Class · 暂停")
        await self.click("返回监听管理")
        self.assertIn("匹配 1", self.text)
        await self.click("My Class · 暂停")
        await self.click("修改备注")
        await self.type("清空")
        self.assertNotIn("备注：", self.text)
        self.assertEqual(self.repo.source(self.admin, source["id"]), source)
        self.assertEqual(self.repo.source_notes(self.admin), {})
        with self.assertRaises(PermissionError):
            self.repo.note_source(self.admin + 1, 1, 1, "", "foreign")

    async def test_copy_only_rules_into_draft_then_save(self):
        target = self.source(1)
        source = self.source(2)
        config = source["config"] | {"confirmation": False, "rules": {"groups": [{"types": ["图片"]}]}}
        self.repo.change_source(self.admin, source["id"], source["revision"], config=config)
        await self.click(b"menu:listen")
        await self.click("来源1 · 暂停")
        await self.click("筛选规则")
        await self.click("复制已有规则")
        await self.click("来源2")
        self.assertIn("图片", self.text)
        self.assertEqual(self.repo.source(self.admin, 1), target)
        await self.click("保存修改")
        saved = self.repo.source(self.admin, 1)
        self.assertEqual(saved["config"], target["config"] | {"rules": rules.validate(config["rules"])})
        self.assertFalse(saved["enabled"])

    async def test_filter_paging_returns_to_same_result_and_excludes_foreign(self):
        for i in range(1, 8):
            self.task(i, "download_failed")
        self.task(8)
        self.db.create_task(sender_id=987, chat_id=987, message_id=9, file_name="other.bin", file_size=5)
        await self.click(b"queue:1")
        await self.click("筛选任务")
        await self.click("转存失败")
        self.assertNotIn("sample8", self.text)
        self.assertNotIn("other.bin", self.text)
        await self.click("下一页")
        await self.click("查看 #1")
        await self.click("返回筛选结果")
        self.assertIn("第 2 页", self.text)
        await self.click("上一页")
        self.assertIn("查看 #7", self.labels())

    async def test_today_counts_unique_verified_files_not_partial_or_foreign(self):
        from tg2cloud.persistence import features
        from tg2cloud.persistence.quotas import day_bounds
        features.change(self.db._conn, "initial", {"timezone": "UTC"})
        start, end = day_bounds(time.time(), self.db.feature_settings()["timezone"])
        for i, stamp in enumerate((start - 1, start, end - 1, end), 1):
            self.task(i)
            self.db._conn.execute("UPDATE quota_ledger SET charged_at=? WHERE task_id=?", (stamp, i))
        self.task(5, "download_failed")
        self.db.update(3, state="completed", verification_method="size", verified_at=time.time())
        other, _ = self.db.create_task(chat_id=987, sender_id=987, message_id=1, file_name="other.bin", file_size=51)
        self.db.update(other["id"], state="completed", verification_method="size", verified_at=time.time())
        await self.click(b"queue:1")
        self.assertIn("今日转存：2 个 · 8 B", self.text)
        self.assertEqual(self.db.today_received(987), (1, 51))
        self.assertEqual([len(r) for r in self.bot._home_buttons()], [3, 2])

    async def test_manual_duplicate_and_rule_preview_link_to_same_task(self):
        incoming = message(50, chat=self.admin, size=64 * 1024**2)
        incoming.sender_id = self.admin
        e = event(self.admin, incoming)
        await self.bot._on_message(e)
        await self.bot._on_message(e)
        self.rows = e.reply.await_args.kwargs["buttons"]
        await self.click("查看原任务")
        self.assertIn("任务编号：#1", self.text)
        self.source(1)
        self.bot.listener.client.get_messages.return_value = [message(50, size=64 * 1024**2)]
        with patch("tg2cloud.listening.service.verified_chat", new=AsyncMock()):
            await self.click(b"menu:listen")
            await self.click("来源1 · 暂停")
            await self.click("测试规则")
            await self.click("查看详情")
            await self.click("查看原任务 #1")
            await self.click("返回测试结果")
        self.assertIn("重复文件", self.text)
        self.assertEqual(len(self.db.list_recent()), 1)

    async def test_single_receipt_edits_progress_then_falls_back_on_error(self):
        from tg2cloud.domain.actors import task_actor
        incoming = message(20, chat=self.admin)
        incoming.sender_id = self.admin
        e = event(self.admin, incoming)
        self.bot.client = NS(send_message=AsyncMock())
        e.reply.return_value = NS(edit=AsyncMock())
        await self.bot._on_message(e)

        @task_actor
        async def stage(service, tid, text):
            await service._notify(text)

        await stage(self.bot, 1, "第一阶段")
        self.assertEqual(e.reply.return_value.edit.await_args.args[0], "第一阶段")
        self.bot.client.send_message.assert_not_awaited()
        e.reply.return_value.edit.side_effect = OSError("deleted")
        await stage(self.bot, 1, "第二阶段")
        self.assertEqual(self.bot.client.send_message.await_args.args, (self.admin, "第二阶段"))
        await self.bot._notify("普通通知")
        self.assertEqual(self.bot.client.send_message.await_args.args, (self.admin, "普通通知"))

    async def test_album_summary_retry_only_failed_owner_tasks(self):
        from tg2cloud.telegram import notices
        items = [message(i, group=77, chat=self.admin) for i in range(1, 4)]
        for item in items:
            item.sender_id = self.admin
            item.reply = AsyncMock(return_value=NS(id=61, edit=AsyncMock()))
        e = self.ev()
        e.grouped_id, e.messages = 77, items
        await self.bot._on_album(e)
        self.assertEqual(sum(i.reply.await_count for i in items), 1)
        self.db.update(1, state="completed")
        self.db.update(2, state="download_failed")
        self.db.update(3, state="verification_failed_retained", failure_kind="remote_conflict")
        await notices.deliver(self.bot, self.admin, 3, "single")
        call = items[0].reply.return_value.edit.await_args
        self.assertIn("成功 1 · 失败 2", call.args[0])
        self.rows = call.kwargs["buttons"]
        await self.click("重试失败")
        self.assertEqual(self.db.get(1)["state"], "completed")
        self.assertEqual(self.db.get(2)["state"], "queued")
        self.assertEqual(self.db.get(3)["state"], "verification_failed_retained")

    async def test_receipt_retry_skips_inaccessible_sources(self):
        from tg2cloud.telegram import notices
        task = self.task(1)
        self.db.update(task["id"], state="download_failed", failure_kind="source_access")
        row = self.db.get(task["id"])
        await notices.callback(self.bot, self.ev(), self.admin, "receipt-retry", ((row["id"],), ()),
                               ((row["id"], row["updated_at"]),))
        self.assertEqual(self.db.get(row["id"])["state"], "download_failed")

    async def test_listener_batches_are_scoped_by_account_source_and_group(self):
        from tg2cloud.telegram import notices
        for i in range(1, 5):
            task = self.task(i)
            notices.listener_item(self.bot, {"account": 42, "id": 2 if i == 3 else 1},
                                  87 if i == 4 else 86, task, True)
        self.assertIs(self.bot._receipts[self.admin, 1], self.bot._receipts[self.admin, 2])
        self.assertIsNot(self.bot._receipts[self.admin, 1], self.bot._receipts[self.admin, 3])
        self.assertIsNot(self.bot._receipts[self.admin, 1], self.bot._receipts[self.admin, 4])

    async def test_bulk_cancel_and_stale_source_never_activate_silently(self):
        await self.click(b"menu:listen")
        await self.click("添加来源")
        with patch.object(self.bot.listener, "_resolve", return_value=(NS(title="课程"), [message(1)])), \
                patch("telethon.utils.get_peer_id", side_effect=[-1010, -1011]):
            await self.type("@first\n@second")
        await self.click("暂不启用")
        self.assertFalse(any(row["enabled"] for row in self.repo.sources(self.admin)))
        self.assertEqual(self.db.counts(), {})

    async def test_copied_source_changed_does_not_replace_draft(self):
        target = self.source(1)
        other = self.source(2)
        await self.click(b"menu:listen")
        await self.click("来源1 · 暂停")
        await self.click("筛选规则")
        await self.click("复制已有规则")
        self.repo.change_source(self.admin, 2, other["revision"], enabled=False)
        await self.click("来源2")
        self.assertIn("已变化", self.text)
        self.assertEqual(self.repo.source(self.admin, 1), target)

    async def test_confirmed_batch_reuses_one_receipt_and_isolates_duplicate(self):
        from tg2cloud.telegram import notices
        for i in range(1, 4):
            original = message(i, chat=self.admin)
            if i == 3:
                original.document.id = 1001
            self.repo.create(self.admin, rules.facts(original), name_plan("same.mp4", "", "same.mp4"), batch="same",
                             target_base=self.settings.cd2_target)
        await self.click(b"menu:transfer")
        await self.click("待确认列表")
        await self.click(self.rows[0][0].text)
        await self.click("批次操作")
        await self.click("确认本批次")
        self.assertIn("已入队 2/3", self.text)
        self.assertIn("重复 1", self.text)
        self.assertEqual(len(self.db.list_recent()), 2)
        self.bot.client = NS(send_message=AsyncMock(return_value=NS(edit=AsyncMock())))
        self.db.update(1, state="completed")
        await notices.deliver(self.bot, self.admin, 1, "done")
        self.db.update(2, state="cancelled")
        await notices.cancelled(self.bot, 2)
        self.bot.client.send_message.assert_awaited_once()
        self.assertIn("取消 1 · 重复跳过 1", self.bot.client.send_message.return_value.edit.await_args.args[0])

    async def test_notice_settings_and_silent_history(self):
        from tg2cloud.telegram import notices
        self.bot.client = NS(send_message=AsyncMock())
        await self.click(b"menu:transfer")
        await self.click("通知设置")
        self.assertEqual(self.labels(), ["手动成功：开", "监听成功：关", "定时汇总：关", "恢复默认", "返回转存设置"])
        manual = self.task(1, "completed")["id"]
        await notices.deliver(self.bot, self.admin, manual, "ok")
        self.bot.client.send_message.assert_awaited_once()
        self.bot.client.send_message.reset_mock()
        await self.click("手动成功：开")
        receipt = self.bot._receipts[self.admin, manual]
        receipt.message = NS(edit=AsyncMock(side_effect=RuntimeError))
        await notices.deliver(self.bot, self.admin, manual, "ok")
        self.bot.client.send_message.assert_not_awaited()
        await self.click("定时汇总：关")
        await self.click("每6小时")
        self.assertEqual(planning.store(self.bot).notice_options(self.admin)["hours"], 6)
        await self.click("恢复默认")
        self.assertIn("手动成功：开", self.labels())
        self.assertIn("定时汇总：关", self.labels())
        await self.click("返回转存设置")
        await self.click("返回系统状态")
        self.assertNotIn("通知设置", self.labels())
        tid = self.watched(self.source(1), 2)
        self.db.update(tid, state="waiting_upload")
        await notices.deliver(self.bot, self.admin, tid, "downloaded")
        self.bot.client.send_message.assert_not_awaited()
        self.db.update(tid, state="completed")
        await notices.deliver(self.bot, self.admin, tid, "done")
        self.bot.client.send_message.assert_not_awaited()
        await self.click(b"queue:1")
        await self.click("筛选任务")
        await self.click("转存完成")
        self.assertIn(f"查看 #{tid}", self.labels())
        failed = self.watched(self.repo.source(self.admin, 1), 3)
        self.db.update(failed, state="download_failed")
        await notices.deliver(self.bot, self.admin, failed, "failed")
        self.bot.client.send_message.assert_awaited_once()

    async def test_digests_are_private_and_restart_safe(self):
        from tg2cloud.telegram import notices
        send = AsyncMock()
        self.bot.client = NS(send_message=send)
        self.task(1, "completed")
        self.repo.set_notice(self.admin, "hours", 1)
        start = self.repo.notice_options(self.admin)["since"]
        self.task(2, "download_failed")
        self.db.update(2, state="completed")
        self.db.update(2, state="confirmed")
        self.task(3, "download_failed")
        self.db.update(self.watched(self.source(1), 4), state="completed")
        other, _ = self.db.create_task(chat_id=987, sender_id=987, message_id=9, file_name="private.bin", file_size=9)
        self.db.update(other["id"], state="completed")
        await notices.send_digests(self.bot, start + 3599)
        send.assert_not_awaited()
        await notices.send_digests(self.bot, start + 3600)
        self.assertIn("成功 2 · 失败 1", send.await_args.args[1])
        self.assertIn("手动成功 1 · 监听成功 1", send.await_args.args[1])
        await notices.send_digests(self.bot, start + 7200)
        send.assert_awaited_once()
        self.task(6, "completed")
        send.side_effect = RuntimeError
        await notices.send_digests(self.bot, start + 10800)
        send.side_effect = None
        await notices.send_digests(self.bot, start + 10860)
        self.assertEqual(send.await_count, 3)
        self.assertIn("成功 1 · 失败 0", send.await_args.args[1])

    async def test_listener_media_group_summary_uses_persisted_task_ids(self):
        from tg2cloud.telegram import notices
        src = self.source(1)
        self.repo.change_source(self.admin, 1, src["revision"], enabled=True,
                                config=src["config"] | {"confirmation": False})
        src = self.repo.source(self.admin, 1)
        self.bot.client = NS(send_message=AsyncMock(return_value=NS(edit=AsyncMock())))
        self.bot.listener._last_notice = time.monotonic()
        with patch("tg2cloud.listening.service.verified_chat", new=AsyncMock()):
            for i in (2, 3):
                await self.bot.listener.receive(src, message(i, chat=src["chat"], group=7, size=64 * 1024**2))
        self.assertEqual(len(self.db.list_recent()), 2)
        self.assertEqual(self.bot._receipts[self.admin, 1].ids, [1, 2])
        self.db.update(1, state="completed")
        self.db.update(2, state="completed")
        await notices.deliver(self.bot, self.admin, 2, "done")
        self.bot.client.send_message.assert_not_awaited()
        await self.click(b"menu:transfer")
        await self.click("通知设置")
        await self.click("监听成功：关")
        await notices.deliver(self.bot, self.admin, 2, "done")
        self.assertIn("成功 2", self.bot.client.send_message.await_args.args[1])

    async def test_no_cross_member_batch_buttons_or_edits_after_revocation(self):
        from tg2cloud.telegram import notices
        self.task(1, "download_failed")
        self.bot.client = NS(send_message=AsyncMock())
        receipt = notices.Receipt(self.admin, [1])
        notices.remember(self.bot, receipt, 1)
        text, rows, _ = notices.summary(self.bot, self.admin, receipt.members)
        self.assertIn("失败 1", text)
        other = self.ev()
        other.data = callback_data(rows[0][-1])
        with user_scope(987):
            await planning.callback(self.bot, other)
        other.edit.assert_not_awaited()
        self.assertEqual(self.db.get(1)["state"], "download_failed")
        with patch.object(self.bot, "_authorized", return_value=False):
            await notices.deliver(self.bot, self.admin, 1, "private")
        self.bot.client.send_message.assert_not_awaited()

    async def test_ui_dead_ends_gates_feedback_and_notices_callback_regression(self):
        from tg2cloud.telegram import listening_tools, notices

        # Non-admin clicking menu:listen receives user home buttons (not a dead end).
        with user_scope(987):
            e = self.ev()
            e.data = b"menu:listen"
            await planning.callback(self.bot, e)
            self.assertTrue(e.edit.await_args.kwargs.get("buttons"))
            # Non-admin source-archive preview is blocked cleanly and task_filter hides archive button.
            other_task, _ = self.db.create_task(chat_id=987, sender_id=987, message_id=99, file_name="x.bin", file_size=4)
            self.db.transition(other_task["id"], "download_failed", failure_kind="source_access")
            e_filter = self.ev()
            await planning.task_filter(self.bot, e_filter, 987, 1, "下载失败")
            filter_labels = [b.text for row in e_filter.reply.await_args.kwargs["buttons"] for b in row]
            self.assertNotIn("预览归档来源不可读任务", filter_labels)

        # feedback skips deleted sources cleanly.
        src = self.source(1)
        self.db._conn.execute(
            "INSERT INTO naming_feedback(owner,source,plan,before_name,after_name,rule_revision,operation,created) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (self.admin, src["id"], 1, "pfx a.mp4", "a.mp4", src["revision"], "仅本次", time.time()),
        )
        self.repo.change_source(self.admin, src["id"], src["revision"], enabled=False, delete=True)
        e_fb = self.ev()
        e_fb.data = b"planui:test"
        await planning._dispatch(self.bot, e_fb, self.admin, ("feedback",))
        fb_labels = [b.text for row in e_fb.edit.await_args.kwargs["buttons"] for b in row]
        self.assertEqual(fb_labels, ["返回转存设置"])

        # save-feedback gives return buttons.
        s2 = self.source(2)
        fb_id = self.db._conn.execute(
            "INSERT INTO naming_feedback(owner,source,plan,before_name,after_name,rule_revision,operation,created) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (self.admin, s2["id"], 2, "pfx b.mp4", "b.mp4", s2["revision"], "仅本次", time.time()),
        ).lastrowid
        e_sfb = self.ev()
        e_sfb.data = b"planui:test"
        await planning._dispatch(self.bot, e_sfb, self.admin, ("save-feedback", fb_id, s2["revision"]))
        sfb_labels = [b.text for row in e_sfb.edit.await_args.kwargs["buttons"] for b in row]
        self.assertIn("返回修正记录", sfb_labels)
        self.assertIn("返回转存设置", sfb_labels)

        # listening_tools: gap_detail with last=0 avoids 1970-01-01; toggle-source > 8 preserves targets.
        detail = listening_tools.gap_detail({"last": 0, "detected": 1_700_000_000, "count": 1})
        self.assertIn("尚未记录", detail)
        self.assertNotIn("1970", detail)

        from tg2cloud.listening import management as lm
        s2 = self.repo.source(self.admin, s2["id"])
        lm.save_template(self.bot, self.admin, s2["id"], s2["revision"], "T1")
        _, store_data = lm.template_store(self.repo, self.admin)
        saved = store_data["items"][0]
        ctx = {"sid": s2["id"], "template": saved["id"], "revision": store_data["revision"],
               "targets": {10 + i: 1 for i in range(8)}}
        e_tol = self.ev()
        e_tol.data = b"planui:test"
        await planning._dispatch(self.bot, e_tol, self.admin, ("listen-tool", "toggle-source", ctx, s2["id"], s2["revision"]))
        self.assertIn("一次最多选择 8 个来源", e_tol.edit.await_args.args[0])

        # notices.callback finds receipt even when ids[0] was evicted and clears receipt.message under lock.
        self.task(5, "download_failed")
        self.task(6, "download_failed")
        msg_obj = NS(id=777, edit=AsyncMock())
        r = notices.Receipt(self.admin, [5, 6], message=msg_obj)
        notices.remember(self.bot, r, 6)
        self.bot._receipts.pop((self.admin, 5), None)
        e_notice = self.ev()
        e_notice.data = b"planui:test"
        e_notice.message_id = 777
        await notices.callback(self.bot, e_notice, self.admin, "receipt", r.members, 0)
        self.assertIsNone(r.message)

        # cancelinput mismatch returns with a home button instead of a dead end.
        await planning.ask(self.bot, self.ev(), ("add",), "prompt")
        stale = (time.monotonic() + 300, ("other",))
        e_ci = self.ev()
        e_ci.data = b"planui:test"
        await planning._dispatch(self.bot, e_ci, self.admin, ("cancelinput", ("listen",), stale))
        self.assertTrue(e_ci.edit.await_args.kwargs.get("buttons"))
