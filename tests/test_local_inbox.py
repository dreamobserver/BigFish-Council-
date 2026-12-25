"""本机审批队列、选择与执行证据。仅使用临时库，不启动服务。"""
import os
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from bigfish import gui, state as S
from bigfish.core import CouncilError
from tests.test_core import Base


class TestInbox(Base):
    @classmethod
    def setUpClass(cls):
        cls.app = gui.QApplication.instance() or gui.QApplication([])

    def setUp(self):
        super().setUp()
        self.db = self.c.db
        self.win = SimpleNamespace(council=self.c, settings=SimpleNamespace(api_port=3097, api_host="127.0.0.1"),
                                   server_running=False, goto=Mock())
        self.page = gui.ApprovalPage(self.win)
        self.win.refresh_all = self.page.refresh
        self.win.pages = {"approval": self.page}
        self.addCleanup(self.page.close)

    def completed(self, status="completed"):
        tid = self.make_reviewed()
        self.c.approve(tid, "approve")
        claim = self.c.claim(tid, self.ex)
        self.c.submit_result(claim["ticket"], self.ex, status, "构建日志", "+ 新增内容",
                             "12 项通过", "已产出候选包")
        return tid

    def seed(self, n):
        # 同一时间戳，保证分页依赖明确次键，不靠系统时钟精度。
        with self.db.tx() as conn:
            conn.executemany(
                "INSERT INTO tasks(id,title,status,created_at,updated_at,goal) VALUES(?,?,?,1,1,?)",
                [(f"pending-{i:04d}", f"任务{i}", S.PENDING_APPROVAL,
                  "100%_OK" if not i else "100000OK") for i in range(n)])

    def test_paging_reaches_oldest_of_205_and_search_is_literal(self):
        self.seed(205)
        page = self.page
        page.refresh()
        ids = []
        for _ in range(6):
            ids.extend(page.list.item(i).data(gui.Qt.UserRole) for i in range(page.list.count()))
            if page.next.isEnabled():
                page.next.click()
        self.assertEqual(ids, [f"pending-{i:04d}" for i in reversed(range(205))])
        self.assertFalse(page.next.isEnabled())
        page.search.setText("%_ok")
        self.assertEqual(page.page, 1)
        self.assertEqual(page.list.count(), 1)
        self.assertEqual(page.list.item(0).data(gui.Qt.UserRole), "pending-0000")
        page.search.setText("PENDING-0055")
        self.assertEqual(page.list.item(0).data(gui.Qt.UserRole), "pending-0055")
        self.assertNotIn("prompt", self.c.approval_queue()["rows"][0])
        self.assertEqual(self.c.approval_queue(page=900)["page"], 6)

    def test_approval_queue_does_not_lose_tasks_to_newer_drafts(self):
        tid = self.make_reviewed()
        with self.db.tx() as conn:
            conn.executemany("INSERT INTO tasks(id,title,status,created_at,updated_at)"
                             " VALUES(?,?,?,1,9999999999)",
                             [(f"draft-{i}", "草稿", S.DRAFT) for i in range(201)])
        self.page.refresh()
        self.assertEqual(self.page.list.count(), 1)
        self.assertEqual(self.page.list.item(0).data(gui.Qt.UserRole), tid)

    def test_overview_counts_all_and_navigates_to_selected_result(self):
        self.seed(9)
        tid = self.completed()
        ov = gui.OverviewPage(self.win)
        self.addCleanup(ov.close)
        with patch.object(self.c, "reviews", side_effect=AssertionError("不要逐任务查询")):
            ov.refresh()
        self.assertEqual(ov.counters["waiting"].text(), "9")
        self.assertEqual(ov.counters["waiting_list"].count(), 5)
        self.assertEqual(ov.counters["submitted"].text(), "1")
        self.page.search.setText("无匹配")
        lw = ov.counters["submitted_list"]
        lw.itemActivated.emit(lw.item(0))
        self.win.goto.assert_called_once_with("approval")
        self.assertEqual(self.page.current, tid)
        self.assertEqual(self.page.group.currentData(), "submitted")

    def test_effective_votes_only_count_latest_and_current_version(self):
        tid = self.make_reviewed()
        self.assertEqual(self.c.current_vote_count(), 2)
        self.c.add_review(tid, "gpt", "复查", "approve", kind="vote")
        self.assertEqual(self.c.current_vote_count(), 2)
        self.c.revoke_review(self.c.reviews(tid)[0]["id"])
        self.assertEqual(self.c.current_vote_count(), 1)
        self.c.update_prompt(tid, "v2")
        self.assertEqual(self.c.current_vote_count(), 0)

    def test_refresh_preserves_tab_and_note_but_switch_isolates_drafts(self):
        first, second = self.make_reviewed(), self.make_reviewed()
        page = self.page
        page.show_group("waiting", first)
        page.note.setText("第一项的决定")
        page.tabs.setCurrentWidget(page.reviews)
        page.refresh()
        self.assertEqual(page.current, first)
        self.assertEqual(page.note.text(), "第一项的决定")
        self.assertIs(page.tabs.currentWidget(), page.reviews)
        page.show_group("waiting", second)
        self.assertFalse(page.note.text())
        page.show_group("waiting", first)
        self.assertEqual(page.note.text(), "第一项的决定")
        page.search.setText("不存在的关键词")
        self.assertIsNone(page.current)
        self.assertFalse(page.note.text())
        self.assertFalse(page.prompt.toPlainText())
        self.assertTrue(all(not b.isEnabled() for b in page.actions))

    def test_new_review_invalidates_open_approval_and_note(self):
        tid = self.make_reviewed()
        self.page.show_group("waiting", tid)
        stamp = self.page.stamp
        self.page.note.setText("旧审批意见")
        self.c.add_review(tid, "gpt", "补充证据", kind="comment")
        with self.assertRaises(CouncilError):
            self.c.approve(tid, "approve", expected_stamp=stamp)
        self.page.refresh()
        self.assertIsNone(self.page.current)
        self.page.list.setCurrentRow(0)
        self.assertFalse(self.page.note.text())
        self.assertIn("补充证据", self.page.reviews.toPlainText())

    def test_dialog_cannot_approve_a_different_selection(self):
        one, two = self.make_reviewed(), self.make_reviewed()
        self.page.show_group("waiting", one)

        def change(*args):
            self.page.show_group("waiting", two)
            return gui.QMessageBox.Yes

        with patch.object(gui.QMessageBox, "question", side_effect=change):
            self.page.decide("approve")
        for tid in (one, two):
            self.assertEqual(self.c.get_task(tid)["status"], S.PENDING_APPROVAL)

    def test_submitted_evidence_and_accept(self):
        tid = self.completed()
        page = self.page
        page.show_group("submitted", tid)
        self.assertEqual(page.log.toPlainText(), "构建日志")
        self.assertEqual(page.diff.toPlainText(), "+ 新增内容")
        self.assertEqual(page.tests.toPlainText(), "12 项通过")
        self.assertIn("已产出候选包", page.summary.toPlainText())
        self.assertFalse(page.b_ok.isEnabled())
        page.b_done.click()
        self.assertEqual(self.c.get_task(tid)["status"], S.DONE)
        self.assertIsNone(page.current)
        self.assertFalse(page.log.toPlainText())

    def test_blocked_cannot_pass(self):
        tid = self.completed("blocked")
        self.page.show_group("blocked", tid)
        self.assertIn("阻断原因", self.page.summary.toPlainText())
        self.assertFalse(self.page.b_done.isEnabled())
        self.page.verify(True)
        self.assertEqual(self.c.get_task(tid)["status"], S.BLOCKED)
        self.page.b_fail.click()
        self.assertEqual(self.c.get_task(tid)["status"], S.RETURNED)

    def test_same_version_replacement_run_invalidates_verify(self):
        tid = self.completed()
        stamp = self.c.decision_stamp(tid)
        self.db.execute(
            "INSERT INTO runs(id,task_id,ticket_id,version,executor_id,status,started_at)"
            " SELECT 'new-run',task_id,ticket_id,version,executor_id,status,started_at"
            " FROM runs WHERE id=?", (stamp.run_id,))
        self.assertEqual(self.c.decision_stamp(tid).run_id, "new-run")
        self.assertEqual(self.c.approval_detail(tid)["evidence"], {})
        with self.assertRaises(CouncilError):
            self.c.verify(tid, True, expected_stamp=stamp)
        self.assertEqual(self.c.get_task(tid)["status"], S.SUBMITTED)

    def test_epoch_change_drops_selection_and_drafts(self):
        tid = self.completed()
        self.page.show_group("submitted", tid)
        stamp = self.page.stamp
        self.page.note.setText("恢复前的意见")
        self.db.bump_restore_epoch()
        self.page.refresh()
        self.assertIsNone(self.page.current)
        self.assertFalse(self.page._drafts)
        with self.assertRaises(CouncilError):
            self.c.verify(tid, True, expected_stamp=stamp)

    def test_demo_uses_real_page_with_only_temporary_tasks(self):
        from bigfish.inbox_demo import DemoDialog, seed_demo
        with patch.object(gui.ApiServer, "start", side_effect=AssertionError("演示不能启动服务")):
            tid = seed_demo(self.c)
            dialog = DemoDialog(self.c, tid)
            self.addCleanup(dialog.close)
            self.assertEqual(dialog.page.current, tid)
            self.assertEqual(dialog.page.list.count(), 4)
            self.assertIn("SUBMITTED", dialog.page.diff.toPlainText())
            dialog.page.b_done.click()
            self.assertEqual(dialog.page.list.count(), 3)

    def test_demo_entry_never_opens_regular_council_or_loads_settings(self):
        from bigfish.__main__ import main
        with patch("bigfish.runtime.open_council", side_effect=AssertionError("正式库")), \
                patch("bigfish.config.Settings.load", side_effect=AssertionError("正式配置")), \
                patch("bigfish.inbox_demo.run_demo", return_value=0) as demo:
            self.assertEqual(main(["--demo-inbox"]), 0)
            demo.assert_called_once_with()

    def test_human_confirmation_applies_only_to_shown_task(self):
        tid = self.make_reviewed()
        self.page.show_group("waiting", tid)
        self.page.note.setText("本次同意")
        with patch.object(gui.QMessageBox, "question", return_value=gui.QMessageBox.Yes):
            self.page.b_ok.click()
        self.assertEqual(self.c.get_task(tid)["status"], S.APPROVED)
        self.assertEqual(self.c.latest_approval(tid)["note"], "本次同意")
        self.assertIsNone(self.page.current)
