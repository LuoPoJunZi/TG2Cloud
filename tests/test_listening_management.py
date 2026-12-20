"""Synthetic SQLite/Telegram only; exercise confirmations, limits and stale identities."""
from __future__ import annotations

import asyncio
import copy
import json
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
from tg2cloud.domain.planning import PlanningError
from tg2cloud.listening import account, management, rules
from tg2cloud.listening.service import Listener
from tg2cloud.persistence.plans import Plans
from tg2cloud.persistence.sqlite import TaskDB
from tg2cloud.telegram import listening_tools, planning


class ExplanationTests(unittest.TestCase):
    def test_detail_uses_same_decision_and_exposes_exact_threshold_and_word_scope(self):
        config = rules.defaults()
        item = rules.facts(message(size=32 * 1024**2))
        matched, text = rules.explain(config, item, source_allowed=True)
        self.assertFalse(matched)
        self.assertIn("32.00 MB", text)
        self.assertIn("至少 50.00 MB", text)
        for field, label in (("original", "文件名"), ("caption", "说明")):
            value = item | {field: "包含广告", "size": 50 * 1024**2}
            self.assertIn(label + "中包含“广告”", rules.explain(config, value, source_allowed=True)[1])
            self.assertEqual(rules.evaluate(config, value, source_allowed=True)[1], "排除关键词命中")
        self.assertFalse(rules.explain(config, item, source_allowed=False)[0])

    def test_exclusion_scope_is_optional_and_does_not_widen_inclusion(self):
        config = rules.defaults() | {"exclude_scope": "name"}
        item = rules.facts(message(size=50 * 1024**2, caption="旅行 广告合作"))
        self.assertTrue(rules.evaluate(config, item, source_allowed=True)[0])
        self.assertFalse(rules.evaluate(config | {"exclude_scope": "both"}, item, source_allowed=True)[0])
        self.assertFalse(rules.evaluate(config, item | {"kind": "图片"}, source_allowed=True)[0])
        with self.assertRaises(PlanningError):
            rules.validate(config | {"exclude_scope": "invalid"})

    def test_filter_and_duplicate_results_remain_separate(self):
        rendered = listening_tools.test_result(1, False, "重复文件", {
            "file_name": "旅行.mp4", "filter_matched": True, "filter_reason": "包含规则组命中",
            "admission_reason": "重复文件", "effective_destination": "Bot 保存目录/频道/视频"})
        self.assertIn("筛选规则：通过", rendered)
        self.assertIn("接收判断：重复文件", rendered)
        self.assertIn("Bot 保存目录/频道/视频", rendered)


class ManagementTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = make_settings(Path(self.temp.name))
        self.db = TaskDB(self.settings.data_dir / "tg2cloud.db")
        self.addCleanup(self.db.close)
        self.owner = make_service(self.settings, self.db)
        self.admin = self.settings.allowed_user_id
        self.listener = self.owner.listener = Listener(self.owner)
        self.repo = self.listener.plans
        account.write_state(self.db, enabled=True, account=42)
        self.messages = [message(i) for i in range(1, 8)]
        async def iterate(*args, **kwargs):
            for m in self.messages:
                yield m
        self.listener.client = NS(iter_messages=iterate, get_messages=AsyncMock(return_value=message()),
                                  download_media=AsyncMock(), disconnect=AsyncMock())
        self.source = self.add_source(-1001)
        self.scope = user_scope(self.admin)
        self.scope.__enter__()
        self.addCleanup(self.scope.__exit__, None, None, None)
        patched = patch("tg2cloud.listening.management.verified_chat", new=AsyncMock())
        patched.start()
        self.addCleanup(patched.stop)
        self.rows = []
        self.text = ""

    def add_source(self, chat):
        source = self.repo.save_source(self.admin, account=42, chat=chat, title="合成频道" + str(abs(chat)),
                                      cursor=0, config={"rules": {"all_attachments": True}, "confirmation": False},
                                      target_base=self.settings.cd2_target)
        self.repo.change_source(self.admin, source["id"], source["revision"], enabled=True)
        return self.repo.source(self.admin, source["id"])

    async def test_gap_center_legacy_status_and_paging(self):
        for i in range(2, 10):
            self.add_source(-1000-i)
        self.repo.c.execute("UPDATE listener_sources SET gap=1")
        e = self.e()
        await planning.listening(self.owner, e)
        self.capture(e)
        self.assertIn("历史缺口 9", self.text)
        self.assertIn("合成频道1001 · 启用", [b.text for row in self.rows for b in row])
        await self.click("历史缺口")
        await self.click("下一页")
        await self.click("#9 合成频道1009")
        self.assertIn("旧记录", self.text)
        await self.click("已核对，清除提醒")
        self.assertEqual(sum(s["gap"] for s in self.repo.sources(self.admin)), 8)
        self.assertEqual(self.db.counts(), {})

    async def test_poll_threshold_uses_all_enabled_sources_during_search_and_paging(self):
        from tg2cloud.monitoring.observations import listener_observation
        for i in range(2, 21):
            self.add_source(-1000-i)
        self.listener.client.is_connected = lambda: True
        self.listener._last_loop_at = time.monotonic()
        now = time.time()
        self.repo.c.execute("UPDATE listener_sources SET polled_at=?", (now-200,))
        for stamp, retry, label, stale in ((now-200, 0, "启用", 0), (now-241, 0, "轮询延迟", 1),
                                           (0, 0, "轮询延迟", 1), (0, now+60, "重试中", 0)):
            self.repo.c.execute("UPDATE listener_sources SET polled_at=?,next_retry=? WHERE id=20", (stamp, retry))
            observed = listener_observation(self.owner, now=now)
            self.assertEqual(observed["stale_sources"], stale)
            self.assertEqual(observed["retrying_sources"], int(bool(retry)))
            for page, query in ((0, "合成频道1020"), (2, "")):
                e = self.e()
                await planning.listening(self.owner, e, page=page, query=query)
                self.capture(e)
                self.assertIn("合成频道1020 · " + label, [b.text for row in self.rows for b in row])
            e = self.e()
            await planning.source_card(self.owner, e, 20)
            self.capture(e)
            self.assertIn("状态：" + label, self.text)

    def test_current_status_is_independent_of_gap(self):
        now = time.time()
        state = account.state(self.db)
        for changes, label in [
            ({"next_retry": now+30}, "重试中"),
            ({"enabled": False, "status": "目录创建未完成"}, "待修复"),
            ({"enabled": False, "status": "来源或附件读取被拒绝，已暂停"}, "权限异常"),
            ({"enabled": False}, "暂停"), ({"polled_at": now-181}, "轮询延迟"),
        ]:
            self.assertEqual(planning.source_status(self.source | {"gap": 1} | changes, state, now), label)

    async def test_resume_options_preserve_or_skip_cursor_without_dismissing_gap(self):
        sid = self.source["id"]
        for label, expected in (("接续上次进度", 10), ("从现在开始", 50)):
            self.repo.c.execute("UPDATE listener_sources SET gap=1, cursor=10, enabled=0 WHERE id=?", (sid,))
            self.listener.client.get_messages.return_value = [message(50)]
            self.owner.rclone = NS(ensure_directory=AsyncMock())
            e = self.e()
            await planning.source_card(self.owner, e, sid)
            self.capture(e)
            await self.click("启用")
            self.assertIn("跳过", self.text)
            self.assertFalse(self.repo.source(self.admin, sid)["enabled"])
            with patch("tg2cloud.listening.service.verified_chat", new=AsyncMock()):
                await self.click(label)
            row = self.repo.source(self.admin, sid)
            self.assertEqual((row["enabled"], row["gap"], row["cursor"]), (1, 1, expected))

    async def test_history_pages_continue_across_album_and_reject_stale_rules(self):
        self.messages = [message(i, group=42 if 99 <= i <= 101 else None) for i in range(1, 104)]
        sid = self.source["id"]
        first = await management.history_preview(self.owner, self.admin, sid, 24)
        self.assertEqual(first["checked"], 98)
        second = await management.history_preview(self.owner, self.admin, sid, 24, first["more"])
        self.assertEqual([c["item"]["message_id"] for c in second["candidates"]], list(range(99, 104)))
        self.assertIsNone(second["more"])
        self.assertEqual(self.repo.source(self.admin, sid)["cursor"], 0)
        self.repo.change_source(self.admin, sid, self.source["revision"], enabled=True)
        with self.assertRaises(PlanningError):
            await management.history_preview(self.owner, self.admin, sid, 24, first["more"])

    async def test_ack_history_gap_never_moves_or_clears_newer_cursor(self):
        sid = self.source["id"]
        rev = self.source["revision"]
        self.repo.c.execute("UPDATE listener_sources SET gap=1, cursor=9 WHERE id=?", (sid,))
        await listening_tools.callback(self.owner, self.e(), ("ack-gap", sid, rev, 8))
        self.assertTrue(self.repo.source(self.admin, sid)["gap"])
        await listening_tools.callback(self.owner, self.e(), ("ack-gap", sid, rev, 9))
        current = self.repo.source(self.admin, sid)
        self.assertFalse(current["gap"])
        self.assertEqual(current["cursor"], 9)

    async def test_bulk_retry_checks_account_and_enabled_without_network(self):
        task = {"sender_id": self.admin, "read_identity": "listener:42", "source_id": self.source["id"],
                "target_base": self.settings.cd2_target, "chat_id": self.source["chat"]}
        self.assertFalse(management.batch_retry_blocker(self.owner, self.admin, task))
        self.assertTrue(management.batch_retry_blocker(self.owner, self.admin, task | {"read_identity": "listener:9"}))
        self.repo.change_source(self.admin, self.source["id"], self.source["revision"], enabled=False)
        self.assertTrue(management.batch_retry_blocker(self.owner, self.admin, task))
        self.listener.client.get_messages.assert_not_called()

    def e(self, button=None):
        e = event(self.admin)
        e.edit, e.respond, e.answer = AsyncMock(), AsyncMock(), AsyncMock()
        if button is not None:
            e.data = callback_data(button)
        return e

    def capture(self, e):
        calls = [*e.reply.await_args_list, *e.edit.await_args_list, *e.respond.await_args_list]
        self.text = "\n".join(c.args[0] for c in calls)
        if calls:
            self.rows = calls[-1].kwargs.get("buttons") or []

    async def click(self, label):
        button = next(b for row in self.rows for b in row if b.text == label)
        e = self.e(button)
        await planning.callback(self.owner, e)
        self.capture(e)
        return button

    def save_template(self):
        return management.save_template(self.owner, self.admin, self.source["id"], self.source["revision"], "合成筛选")

    async def test_template_bulk_apply_is_atomic_and_preserves_unrelated_settings(self):
        value = self.save_template()
        other = self.add_source(-1002)
        self.repo.change_source(self.admin, other["id"], other["revision"],
                                config=other["config"] | {"rules": rules.defaults()})
        changed = self.repo.source(self.admin, other["id"])
        before = copy.deepcopy(changed["config"])
        management.apply_template(self.owner, self.admin, value["items"][0]["id"], value["revision"],
                                  [(changed["id"], changed["revision"])])
        result = self.repo.source(self.admin, changed["id"])
        self.assertEqual(result["config"] | {"rules": before["rules"]}, before)
        self.assertEqual(result["config"]["rules"], self.source["config"]["rules"])
        original = self.repo.source(self.admin, self.source["id"])
        with self.assertRaises(PlanningError):
            management.apply_template(self.owner, self.admin, value["items"][0]["id"], value["revision"],
                                      [(original["id"], original["revision"]), (changed["id"], changed["revision"])])
        self.assertEqual(self.repo.source(self.admin, original["id"]), original)
        management.delete_template(self.owner, self.admin, value["items"][0]["id"], value["revision"])
        self.assertEqual(management.template_store(Plans(self.db, self.admin), self.admin)[1]["items"], [])
        self.assertEqual(self.repo.source(self.admin, result["id"]), result)

    async def test_template_buttons_require_preview_and_confirmation_and_are_single_use(self):
        self.save_template()
        e = self.e()
        await listening_tools.templates(self.owner, e, self.source["id"])
        self.capture(e)
        await self.click("合成筛选")
        await self.click("☐ " + self.source["title"][:24])
        await self.click("预览所选来源变化")
        before = self.repo.source(self.admin, self.source["id"])
        self.assertIn("原规则", self.text)
        button = await self.click("确认应用所选来源")
        after = self.repo.source(self.admin, self.source["id"])
        self.assertEqual(after["revision"], before["revision"] + 1)
        again = self.e(button)
        await planning.callback(self.owner, again)
        self.assertTrue(again.answer.await_args.kwargs["alert"])
        self.assertEqual(self.repo.source(self.admin, after["id"]), after)

    async def test_template_name_input_returns_to_menu_without_writing_source(self):
        e = self.e()
        await listening_tools.templates(self.owner, e, self.source["id"])
        self.capture(e)
        original = self.repo.source(self.admin, self.source["id"])
        await self.click("保存当前已生效规则为方案")
        incoming = self.e()
        self.assertTrue(await planning.text(self.owner, incoming, "家庭视频"))
        self.capture(incoming)
        self.assertIn("规则方案已保存", self.text)
        self.assertNotIn(self.admin, planning.interactions(self.owner))
        self.assertIn("家庭视频", [b.text for row in self.rows for b in row])
        self.assertEqual(self.repo.source(self.admin, self.source["id"]), original)

    async def test_history_buttons_preview_then_confirm_without_starting_transfers(self):
        e = self.e()
        await listening_tools.callback(self.owner, e, ("history", self.source["id"]))
        self.capture(e)
        await self.click("预览最近 1 小时")
        self.assertIn("已检查 7 条", self.text)
        self.assertEqual(self.repo.pending(self.admin), [])
        confirmation = await self.click("确认登记本页待确认计划")
        self.assertEqual(len(self.repo.pending(self.admin)), 5)
        await self.click("查看下一批")
        self.assertIn("#6 ", self.text)
        self.assertEqual(self.db.counts(), {})
        replay = self.e(confirmation)
        await planning.callback(self.owner, replay)
        self.assertTrue(replay.answer.await_args.kwargs["alert"])
        self.assertEqual(len(self.repo.pending(self.admin)), 5)

    async def test_failure_buttons_require_explicit_confirmation(self):
        task = self.failed_task()
        e = self.e()
        await listening_tools.failures(self.owner, e, self.source["id"])
        self.capture(e)
        await self.click(f"预览恢复 #{task['id']}")
        self.assertEqual(self.db.get(task["id"])["state"], "download_failed")
        with patch("tg2cloud.listening.service.verified_chat", new=AsyncMock()):
            await self.click("确认小批恢复")
        self.assertEqual(self.db.get(task["id"])["state"], "queued")
        self.assertIn("1/1", self.text)

    async def test_history_wrong_chat_and_pending_limit_never_register_outside_scope(self):
        self.messages = [message(chat=-7777)]
        preview = await management.history_preview(self.owner, self.admin, self.source["id"], 1)
        self.assertEqual(preview["found"], 0)
        self.assertEqual(preview["skips"]["消息不属于此来源"], 1)
        self.messages = [message(i) for i in range(1, 4)]
        preview = await management.history_preview(self.owner, self.admin, self.source["id"], 1)
        calls = 0
        original = self.repo.create
        def fail_second(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise PlanningError("合成容量边界")
            return original(*args, **kwargs)
        with patch.object(Plans, "create", side_effect=fail_second), self.assertRaises(PlanningError):
            await management.register_history(self.owner, self.admin, preview)
        self.assertEqual(self.repo.pending(self.admin), [])
        self.assertEqual(self.repo.c.execute("SELECT count(*) FROM listener_events").fetchone()[0], 0)

    async def test_non_admin_cannot_save_apply_scan_or_access_recovery(self):
        with self.assertRaises(PermissionError):
            management.save_template(self.owner, 2, self.source["id"], self.source["revision"], "x")
        with self.assertRaises(PermissionError):
            await management.history_preview(self.owner, 2, self.source["id"], 1)
        with self.assertRaises(PermissionError):
            management.failed_page(self.owner, 2, self.source["id"])
        with self.assertRaises(PermissionError):
            management.apply_template(self.owner, 2, "x", 0, [(1, 1)])

    async def test_template_name_limits_unknown_format_and_stale_deletion_preserve_data(self):
        value = self.save_template()
        for name in ("", "a" * 33, "bad\nname", "合成筛选"):
            with self.assertRaises(PlanningError):
                management.save_template(self.owner, self.admin, self.source["id"], self.source["revision"], name)
        with self.assertRaises(PlanningError):
            management.delete_template(self.owner, self.admin, value["items"][0]["id"], -1)
        key, _ = management.template_store(self.repo, self.admin)
        raw = json.dumps({"format": 99, "revision": 0, "items": []})
        self.repo.c.execute("UPDATE service_meta SET value=? WHERE key=?", (raw, key))
        with self.assertRaises(PlanningError):
            self.save_template()
        self.assertEqual(self.repo.c.execute("SELECT value FROM service_meta WHERE key=?", (key,)).fetchone()[0], raw)

    async def test_history_preserves_live_capacity_at_preview_and_approval(self):
        preview = await management.history_preview(self.owner, self.admin, self.source["id"], 1)
        with patch.object(self.db, "count_states", return_value=1800), self.assertRaises(PlanningError):
            await management.register_history(self.owner, self.admin, preview)
        self.assertEqual(self.repo.pending(self.admin), [])
        await management.register_history(self.owner, self.admin, preview)
        plan = self.repo.pending(self.admin)[0]
        with patch.object(self.db, "count_states", return_value=1800), self.assertRaises(PlanningError):
            self.repo.submit(self.admin, plan["id"], plan["revision"])
        self.assertEqual(len(self.repo.pending(self.admin)), 5)

    async def test_history_preview_is_readonly_then_registers_five_pending_without_cursor_change(self):
        before = self.repo.source(self.admin, self.source["id"])
        preview = await management.history_preview(self.owner, self.admin, self.source["id"], 1)
        self.assertEqual(preview["checked"], 7)
        self.assertEqual(preview["found"], 7)
        self.assertEqual(len(preview["candidates"]), 5)
        self.assertEqual(self.repo.pending(self.admin), [])
        self.assertEqual(self.db.counts(), {})
        self.assertEqual(await management.register_history(self.owner, self.admin, preview), 5)
        self.assertEqual(self.db.counts(), {})
        self.assertEqual(len(self.repo.pending(self.admin)), 5)
        self.assertEqual(self.repo.source(self.admin, self.source["id"]), before)
        self.assertEqual(await management.register_history(self.owner, self.admin, preview), 0)
        next_preview = await management.history_preview(self.owner, self.admin, self.source["id"], 1)
        self.assertEqual(next_preview["found"], 2)
        self.listener.client.download_media.assert_not_awaited()

    async def test_preview_queries_are_batched_and_preserve_duplicate_priority(self):
        self.messages = [message(i) for i in range(1, 101)]
        self.listener.client.get_messages.return_value = self.messages[:10]
        for mid, actor in ((1, self.admin), (2, self.admin), (3, 99)):
            self.db.create_task(chat_id=actor, message_id=mid, sender_id=actor,
                                media_key=f"document:{1000 + mid}", file_name="test.mp4", file_size=100)
        self.listener.journal(self.source, 1, "旧消息")
        self.listener.journal(self.source, 4, "旧消息")
        other = self.add_source(-1002)
        self.listener.journal(other, 3, "其他来源")
        before = self.db._conn.total_changes
        for history in (True, False):
            queries = []
            self.db._conn.set_trace_callback(queries.append)
            try:
                if history:
                    preview = await management.history_preview(self.owner, self.admin, self.source["id"], 1)
                    self.assertEqual(preview["found"], 97)
                    self.assertEqual(preview["skips"], {
                        "重复文件（沿用原有去重规则）": 2, "已处理的消息（不自动重处理）": 1,
                    })
                else:
                    with patch("tg2cloud.listening.service.verified_chat", new=AsyncMock()):
                        rows = await self.listener.test(self.admin, self.source["id"])
                    self.assertIn("重复事件", rows[0][2])
                    self.assertIn("重复文件", rows[1][2])
                    self.assertTrue(rows[2][1])
                    self.assertTrue(rows[0][3]["filter_matched"])
            finally:
                self.db._conn.set_trace_callback(None)
            self.assertEqual(self.db._conn.total_changes, before)
            reads = [q for q in queries if "FROM tasks " in q or "FROM listener_events " in q]
            self.assertEqual(len(reads), 2)

    async def test_history_rechecks_new_duplicates_before_registration(self):
        preview = await management.history_preview(self.owner, self.admin, self.source["id"], 1)
        self.db.create_task(chat_id=self.admin, message_id=1, sender_id=self.admin,
                            media_key="document:1001", file_name="test.mp4", file_size=100)
        self.listener.journal(self.source, 2, "已处理")
        self.assertEqual(await management.register_history(self.owner, self.admin, preview), 3)
        self.assertEqual([p["message"] for p in self.repo.pending(self.admin)], [3, 4, 5])

    async def test_source_card_counts_in_one_event_query(self):
        preview = await management.history_preview(self.owner, self.admin, self.source["id"], 1)
        await management.register_history(self.owner, self.admin, preview)
        first = self.repo.pending(self.admin)[0]
        self.repo.submit(self.admin, first["id"], first["revision"])
        self.listener.journal(self.source, 10, "无附件")
        self.listener.journal(self.source, 11, "大小不符", attachment=True)
        queries = []
        self.db._conn.set_trace_callback(queries.append)
        try:
            e = self.e()
            await planning.source_card(self.owner, e, self.source["id"])
            self.capture(e)
        finally:
            self.db._conn.set_trace_callback(None)
        self.assertIn("收到 7 · 附件 6 · 匹配 5 · 跳过 2 · 待确认 4 · 入队 1", self.text)
        self.assertEqual(len([q for q in queries if "FROM listener_events" in q]), 1)

    async def test_ten_pending_plans_only_show_next_page_when_needed(self):
        self.messages = [message(i) for i in range(1, 12)]
        for _ in range(2):
            preview = await management.history_preview(self.owner, self.admin, self.source["id"], 1)
            await management.register_history(self.owner, self.admin, preview)
        for more in (False, True):
            if more:
                preview = await management.history_preview(self.owner, self.admin, self.source["id"], 1)
                await management.register_history(self.owner, self.admin, preview)
            e = self.e()
            await planning.pending(self.owner, e)
            self.capture(e)
            labels = [b.text for row in self.rows for b in row]
            self.assertEqual("下一页" in labels, more)
            self.assertEqual(sum(label.startswith("#") for label in labels), 10)

    async def test_history_timeout_and_scan_limit_are_explicit(self):
        self.messages = [message(i) for i in range(1, 103)]
        preview = await management.history_preview(self.owner, self.admin, self.source["id"], 24)
        self.assertEqual(preview["checked"], 100)
        self.assertFalse(preview["complete"])
        self.assertIn("上限", preview["notice"])
        async def slow(*args, **kwargs):
            yield message()
            await asyncio.sleep(10)
        self.listener.client.iter_messages = slow
        with patch.object(management, "HISTORY_TIMEOUT", .01):
            preview = await management.history_preview(self.owner, self.admin, self.source["id"], 1)
        self.assertFalse(preview["complete"])
        self.assertEqual(preview["checked"], 1)
        self.assertIn("超时", preview["notice"])
        self.assertEqual(self.repo.pending(self.admin), [])

    async def test_history_expiry_rule_change_identity_and_root_change_reject_confirm(self):
        preview = await management.history_preview(self.owner, self.admin, self.source["id"], 1)
        with self.assertRaises(PlanningError):
            await management.register_history(self.owner, self.admin, preview | {"expires": 0})
        with self.assertRaises(PlanningError):
            await management.register_history(self.owner, self.admin, preview | {"base": "other"})
        self.repo.change_source(self.admin, self.source["id"], self.source["revision"], enabled=False)
        with self.assertRaises(PlanningError):
            await management.register_history(self.owner, self.admin, preview)
        self.assertEqual(self.repo.pending(self.admin), [])

    async def test_history_rechecks_connection_and_rules_after_permission_check(self):
        original_client = self.listener.client
        for change in ("connection", "revision"):
            with self.subTest(change=change):
                async def mutate(*args, change=change):
                    if change == "connection":
                        self.listener.client = NS()
                    else:
                        source = self.repo.source(self.admin, self.source["id"])
                        self.repo.change_source(self.admin, source["id"], source["revision"],
                                                config=source["config"] | {"rules": rules.defaults()})
                with patch("tg2cloud.listening.management.verified_chat", new=mutate), self.assertRaises(PlanningError):
                    await management.history_preview(self.owner, self.admin, self.source["id"], 1)
                self.listener.client = original_client
                self.assertEqual(self.repo.pending(self.admin), [])
                self.assertEqual(self.repo.c.execute("SELECT count(*) FROM listener_events").fetchone()[0], 0)

    async def test_history_flood_sets_durable_cooldown_and_does_not_register(self):
        from telethon.errors import FloodWaitError
        async def limited(*args, **kwargs):
            raise FloodWaitError(request=None, capture=60)
            yield  # pragma: no cover - define an async iterator without any message
        self.listener.client.iter_messages = limited
        with self.assertRaises(PlanningError):
            await management.history_preview(self.owner, self.admin, self.source["id"], 1)
        self.assertGreater(account.state(self.db)["cooldown_until"], time.time())
        self.assertEqual(self.repo.pending(self.admin), [])

    def failed_task(self, mid=1, **changes):
        source = self.repo.source(self.admin, self.source["id"])
        item, _, _, naming = self.listener.preview(source, message(mid))
        plan, _ = self.repo.create(self.admin, item, naming, identity="listener:42", source=source["id"],
                                   target_base=self.settings.cd2_target)
        task, _ = self.repo.submit(self.admin, plan["id"], plan["revision"])
        self.db.update(task["id"], state="download_failed", failure_kind="network", error="已脱敏网络原因", **changes)
        return self.db.get(task["id"])

    async def test_recovery_revalidates_original_task_and_cas_rejects_duplicate_click(self):
        task = self.failed_task()
        snapshots = [(task["id"], task["updated_at"])]
        with patch("tg2cloud.listening.service.verified_chat", new=AsyncMock()):
            count = await management.retry_confirmed(self.owner, self.admin, self.source["id"], self.source["revision"], snapshots)
        self.assertEqual(count, 1)
        self.assertEqual(self.db.get(task["id"])["state"], "queued")
        self.assertEqual(await management.retry_confirmed(self.owner, self.admin, self.source["id"], self.source["revision"], snapshots), 0)
        self.assertEqual(sum(self.db.counts().values()), 1)

    async def test_uncertain_remote_cancelled_wrong_owner_and_changed_revisions_are_not_retried(self):
        task = self.failed_task(remote_temp_path="retained-object")
        self.assertEqual(management.recovery_reason(task), "需要单独核对任务和远端状态")
        self.assertEqual(await management.retry_confirmed(self.owner, self.admin, self.source["id"], self.source["revision"], [(task["id"], task["updated_at"])]), 0)
        self.assertEqual(self.db.get(task["id"]), task)
        with self.assertRaises(PlanningError):
            await management.retry_confirmed(self.owner, self.admin, self.source["id"], 0, [(task["id"], task["updated_at"])])
        with self.assertRaises(PlanningError):
            await management.retry_confirmed(self.owner, self.admin, self.source["id"], self.source["revision"], [(1, 1)] * 6)

    async def test_recovery_permission_failure_preserves_task_and_stops_batch(self):
        from telethon.errors import ChannelPrivateError
        task = self.failed_task()
        with patch("tg2cloud.listening.service.verified_chat", new=AsyncMock(side_effect=ChannelPrivateError(request=None))):
            count = await management.retry_confirmed(self.owner, self.admin, self.source["id"], self.source["revision"], [(task["id"], task["updated_at"])])
        self.assertEqual(count, 0)
        self.assertEqual(self.db.get(task["id"])["state"], "download_failed")
        self.assertFalse(self.repo.source(self.admin, self.source["id"])["enabled"])

    async def test_wait_records_are_bounded_throttled_and_readable(self):
        task = {"id": 1, "source_id": self.source["id"]}
        with patch("tg2cloud.listening.service.time.monotonic", return_value=100):
            self.assertTrue(self.listener.record_wait(task, 3))
            self.assertFalse(self.listener.record_wait(task, 3))
            self.assertIn("2 次、累计约 6 秒", self.listener.wait_summary(task_id=1))
            self.listener.finish_wait(1)
            self.assertIn("当前无等待", self.listener.wait_summary(source_id=self.source["id"]))
        for i in range(2, 70):
            self.listener.record_wait(task | {"id": i}, 1)
        self.assertEqual(len(self.listener.wait_records), 64)
        self.assertEqual(self.listener.wait_summary(task_id=1), "")

    async def test_legacy_and_source_directories_preview_effective_relative_destination(self):
        path = management.destination(self.owner, self.admin, self.source)
        self.assertTrue(path.startswith("Bot 保存目录/合成频道"))
        self.assertTrue(path.endswith("/视频"))
        old = self.repo.save_source(self.admin, account=42, chat=-9999, title="旧来源", cursor=0,
                                   config={"rules": {"all_attachments": True}})
        self.assertEqual(management.destination(self.owner, self.admin, old), "Bot 保存目录（无附加子目录）")
