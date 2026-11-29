"""rc10 回归：GPT 审计三条（旧页面投票 / 恢复失败态 / 审批页漏待办）+ 两处去重。

每一条都对应一个真实可复现的现场，不是「读起来对」：
  P0-1 旧页面给新版本投票    -> TestStaleVote
  P0-2 恢复失败仍报可用      -> TestRestoreFailureState
  P0-3 审批页被草稿挤空      -> TestApprovalListNotStarved
  去重：监控页二次刷新 / 状态轮询 7 查询 -> TestDedup
"""
import os
import tempfile
import unittest
from pathlib import Path

from bigfish import state as S
from bigfish.config import Settings
from bigfish.core import Council, CouncilError
from bigfish.db import Database
from bigfish.runtime import open_council
from bigfish.security import load_or_create_key


def make_council(root: Path) -> tuple[Database, Council]:
    db = Database(root / "council.db")
    db.init_schema()
    key = load_or_create_key(root / "secrets" / "ticket.key")
    c = Council(db, key=key, heartbeat_ttl=60, ticket_ttl=120,
                ticket_max_ttl=3600, heartbeat_lease=180,
                key_path=root / "secrets" / "ticket.key")
    return db, c


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "secrets").mkdir(parents=True, exist_ok=True)
        self.db, self.c = make_council(self.root)

    def tearDown(self):
        try:
            self.c.stop_watchdog()
        except Exception:
            pass
        try:
            self.db.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def approved_task(self, title="任务"):
        t = self.c.create_task(title, "目标", "范围", "low", "echo hi")
        self.c.submit_for_review(t["id"])
        self.c.add_review(t["id"], "gpt", "ok", "approve", kind="vote")
        self.c.add_review(t["id"], "gemini", "ok", "approve", kind="vote")
        self.c.approve(t["id"], "approve", "批准")
        return self.c.get_task(t["id"])


class TestStaleVote(Base):
    """RC10-P0-1：页面停在 v1，任务被改到 v2，旧页面的票不能算进 v2。"""

    def test_stale_vote_is_rejected(self):
        t = self.c.create_task("旧页面", "目标", "范围", "low", "echo hi")
        self.c.submit_for_review(t["id"])
        self.c.update_prompt(t["id"], "echo v2", "改一版")
        self.assertEqual(self.c.get_task(t["id"])["current_version"], 2)
        with self.assertRaises(CouncilError) as ctx:
            self.c.add_review(t["id"], "gpt", "旧页面写的", "approve",
                              version=1, kind="vote")
        self.assertIn("v1", str(ctx.exception))
        self.assertIn("v2", str(ctx.exception))

    def test_stale_vote_does_not_change_vote_count(self):
        t = self.c.create_task("旧页面", "目标", "范围", "low", "echo hi")
        self.c.submit_for_review(t["id"])
        self.c.update_prompt(t["id"], "echo v2", "改一版")
        before = self.c.vote_summary(t["id"], 2)
        try:
            self.c.add_review(t["id"], "gpt", "旧页面写的", "approve",
                              version=1, kind="vote")
        except CouncilError:
            pass
        after = self.c.vote_summary(t["id"], 2)
        self.assertEqual(before, after, "旧页面的票被记进了新版本");
        rows = [r for r in self.c.reviews(t["id"]) if r["kind"] == "vote"]
        self.assertFalse([r for r in rows if r["version"] == 2],
                         "v2 上不该有任何票");

    def test_stale_comment_also_rejected(self):
        t = self.c.create_task("旧页面", "目标", "范围", "low", "echo hi")
        self.c.submit_for_review(t["id"])
        self.c.update_prompt(t["id"], "echo v2", "改一版")
        with self.assertRaises(CouncilError):
            self.c.add_review(t["id"], "gpt", "旧评论", version=1, kind="comment")

    def test_current_version_still_accepted(self):
        t = self.c.create_task("正常", "目标", "范围", "low", "echo hi")
        self.c.submit_for_review(t["id"])
        self.c.add_review(t["id"], "gpt", "ok", "approve",
                          version=1, kind="vote")
        self.assertEqual(self.c.vote_summary(t["id"], 1)["gpt"]["verdict"], "approve")

    def test_omitted_version_still_means_current(self):
        """不传 version 的老调用方（CLI / selfcheck）行为不变。"""
        t = self.c.create_task("省略", "目标", "范围", "low", "echo hi")
        self.c.submit_for_review(t["id"])
        self.c.add_review(t["id"], "gpt", "ok", "approve", kind="vote")
        self.assertEqual(self.c.vote_summary(t["id"], 1)["gpt"]["verdict"], "approve")

    def test_allow_stale_is_explicit_escape(self):
        t = self.c.create_task("补录", "目标", "范围", "low", "echo hi")
        self.c.submit_for_review(t["id"])
        self.c.update_prompt(t["id"], "echo v2", "改一版")
        self.c.add_review(t["id"], "gpt", "补录历史", "approve",
                          version=1, kind="vote", allow_stale=True)
        votes = [r for r in self.c.reviews(t["id"])
                 if r["kind"] == "vote" and r["model"] == "gpt"]
        self.assertEqual([v["version"] for v in votes], [1], "补录没落到 v1")
        self.assertEqual(self.c.get_task(t["id"])["current_version"], 2,
                         "补录旧版本不能改变当前版本");


class TestGuiStaleVote(Base):
    """GUI 真的把「加载时的版本」传给服务端了吗——用真窗口验证。"""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:
            raise unittest.SkipTest(f"PySide6 不可用：{exc}")
        cls.QApplication = QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        self.settings = Settings.load(self.root)
        self.settings.api_port = 0
        self.db.close()
        self.db, self.c = open_council(self.settings)

    def _window(self):
        from bigfish import gui
        return gui.MainWindow(self.settings, self.c)

    def test_editor_loads_version_and_rejects_after_update(self):
        t = self.c.create_task("页面测试", "目标", "范围", "low", "echo v1")
        self.c.submit_for_review(t["id"])
        win = self._window()
        try:
            page = win.pages["council"]
            page.refresh_tasks()
            page.task_box.setCurrentIndex(page.task_box.findData(t["id"]))
            page.load()
            self.assertEqual(page._loaded, (t["id"], 1), "页面没记住加载版本");
            # 页面开着的时候任务被改到 v2
            self.c.update_prompt(t["id"], "echo v2", "后台改一版")
            page.editor_gpt.setPlainText("旧页面里的 approve")
            warned = []
            import bigfish.gui as g
            orig = g.QMessageBox.warning
            g.QMessageBox.warning = lambda *a, **k: warned.append(a)
            try:
                page.save("gpt", "approve")
            finally:
                g.QMessageBox.warning = orig
            self.assertTrue(warned, "过期页面保存没有提示用户")
            rows = [r for r in self.c.reviews(t["id"])
                    if r["kind"] == "vote" and r["version"] == 2]
            self.assertFalse(rows, "旧页面的票进了 v2");
            self.assertEqual(page._loaded, (t["id"], 2), "页面没刷新到最新版本")
        finally:
            win._force_quit = True
            win.close()


class TestRestoreFailureState(Base):
    """RC10-P0-2：恢复失败后服务不能报「可用」。"""

    def _bundle(self, council=None):
        c = council or self.c
        out = self.root / "bundle.zip"
        c.export_bundle(out)
        return out

    def test_ok_restore_reports_ready(self):
        bk = self._bundle()
        out = self.c.restore_from_bundle(bk)
        self.assertTrue(out["restored"])
        self.assertTrue(out["db_open"], "恢复成功却报告连接未打开")
        self.assertTrue(out["lease_held"], "恢复成功却报告租约不在手")
        self.assertFalse(self.db.in_maintenance(), "恢复成功了还挂在维护态")

    def test_reopen_failure_keeps_maintenance(self):
        bk = self._bundle()
        orig = self.db._reopen

        def boom():
            raise RuntimeError("模拟重开失败")

        self.db._reopen = boom
        try:
            with self.assertRaises(Exception):
                self.c.restore_from_bundle(bk)
        finally:
            self.db._reopen = orig
        self.assertTrue(self.db.in_maintenance(),
                        "恢复失败却退了维护态，服务会带着坏库接单")

    def test_lease_loss_after_restore_is_not_success(self):
        bk = self._bundle()
        orig = self.db.resume_lease

        def lose():
            raise RuntimeError("模拟租约被别的进程抢走")

        self.db.resume_lease = lose
        try:
            with self.assertRaises(Exception) as ctx:
                self.c.restore_from_bundle(bk)
            self.assertIn("租约", str(ctx.exception))
        finally:
            self.db.resume_lease = orig
        self.assertTrue(self.db.in_maintenance(),
                        "租约丢了却退了维护态")

    def test_failed_restore_does_not_hold_lease(self):
        """RC10-FIX-1：恢复失败、库关着的时候不能再占着写者租约。

        现场是 CI 的 Windows job：重开失败 → 库关着 → 却又把租约抢了回来，
        锁文件句柄永不释放，连测试临时目录都删不掉（WinError 32）。
        POSIX 上不报错，但那个实例同样已经不能服务，占着锁毫无意义。
        """
        bk = self._bundle()
        orig = self.db._reopen

        def boom():
            raise RuntimeError("模拟重开失败")

        self.db._reopen = boom
        try:
            with self.assertRaises(Exception):
                self.c.restore_from_bundle(bk)
        finally:
            self.db._reopen = orig
        self.assertFalse(self.db.is_open, "重开失败却报告连接已打开")
        self.assertFalse(self.db.lease_held,
                         "库都关了还占着写者租约，别的进程连恢复都做不了")
        self.assertTrue(self.db.in_maintenance(), "恢复失败却退了维护态")

    def test_close_always_releases_lease(self):
        """RC10-FIX-1：close() 即使连接早已关闭，也必须放开租约。

        真实路径就是这个顺序：close() → 恢复流程把租约抢回来 → 又一次 close()。
        旧实现第二次直接因为 _closed 里那句 return 跳过释放，锁就一直挂着。
        """
        self.assertTrue(self.db.lease_held)
        self.db.close()
        self.assertFalse(self.db.lease_held, "close 之后租约还在手里")
        self.db.resume_lease()               # 模拟恢复流程重新抢回租约
        self.assertTrue(self.db.lease_held)
        self.db.close()                      # 第二次关闭（幂等）
        self.assertFalse(self.db.is_open)
        self.assertFalse(self.db.lease_held,
                         "第二次 close 没放租约：库关了但锁还在手里")

    def test_health_reports_degraded_when_db_closed(self):
        from fastapi.testclient import TestClient
        from bigfish.server import create_app
        app = create_app(self.c, watchdog_interval=None)
        cli = TestClient(app)
        self.assertEqual(cli.get("/health").json()["status"], "ok")
        self.db.close()
        h = cli.get("/health").json()
        self.assertEqual(h["status"], "degraded", "库关着还报 ok")
        self.assertFalse(h["db_open"], "health 没暴露连接已关闭")

    def test_health_reports_lease_field(self):
        from fastapi.testclient import TestClient
        from bigfish.server import create_app
        cli = TestClient(create_app(self.c, watchdog_interval=None))
        h = cli.get("/health").json()
        self.assertTrue(h["db_open"])
        self.assertTrue(h["lease"])
        self.assertNotIn("tasks", h, "health 泄露了任务信息")

    def test_maintenance_outranks_degraded(self):
        from fastapi.testclient import TestClient
        from bigfish.server import create_app
        cli = TestClient(create_app(self.c, watchdog_interval=None))
        with self.db.maintenance("测试"):
            h = cli.get("/health").json()
            self.assertEqual(h["status"], "maintenance")


class TestApprovalListNotStarved(Base):
    """RC10-P0-3：201 条草稿把待审批挤出默认窗口。"""

    def _seed(self, drafts=201):
        # 顺序很重要：先把待审批那条做出来，再灌草稿——
        # list_tasks 是 updated_at DESC，草稿后建才会把它挤出窗口，
        # 这正是用户现场（一条待审批之后又新增 201 条草稿）。
        t = self.c.create_task("真正待审批", "目标", "范围", "low", "echo hi")
        self.c.submit_for_review(t["id"])
        self.c.add_review(t["id"], "gpt", "ok", "approve", kind="vote")
        self.c.add_review(t["id"], "gemini", "ok", "approve", kind="vote")
        tid = t["id"]
        draft_ids = []
        for i in range(drafts):
            draft_ids.append(self.c.create_task(f"草稿{i}", "目标", "范围", "low",
                                                 "echo hi")["id"])
        # 显式定序，不依赖时钟。
        # create_task 的 updated_at 来自 db.now() = time.time()，Windows 上粒度约
        # 15.6ms：202 条任务很可能全落进同一个 tick，updated_at 完全相同，排序就退化
        # 成次键 id DESC（uuid 随机）——待审批那条有一半概率留在前 200，反例测试随
        # 机变红（CI run 46252774564 windows py3.11 就是这么挂的）。这里是测试夹具，
        # 时间戳直接写死，让「草稿都比待审批新」确定成立，断言一个字都不放松。
        with self.db.tx() as c:
            c.execute("UPDATE tasks SET updated_at=? WHERE id=?", (1000.0, tid))
            for i, did in enumerate(draft_ids):
                c.execute("UPDATE tasks SET updated_at=? WHERE id=?",
                          (1000.0 + 1.0 + i, did))
        return self.c.get_task(tid)

    def test_statuses_filter_finds_it(self):
        t = self._seed()
        rows = self.c.list_tasks(statuses={S.PENDING_APPROVAL, S.REVIEW_PASSED,
                                         S.BLOCKED, S.SUBMITTED})
        self.assertEqual([r["id"] for r in rows], [t["id"]],
                         "statuses 过滤没能把待审批捞出来")

    def test_old_style_starves(self):
        """把旧写法固定成反例，证明这条测试不是摆设。"""
        t = self._seed()
        old = [x for x in self.c.list_tasks()
               if x["status"] in (S.PENDING_APPROVAL, S.REVIEW_PASSED,
                                  S.BLOCKED, S.SUBMITTED)]
        self.assertNotIn(t["id"], [x["id"] for x in old],
                         "旧写法居然没被挤掉，用例前提不成立")

    def test_gui_approval_page_shows_it(self):
        t = self._seed(60)
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:
            raise unittest.SkipTest(f"PySide6 不可用：{exc}")
        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        from bigfish import gui
        win = gui.MainWindow(Settings.load(self.root), self.c)
        try:
            page = win.pages["approval"]
            page.refresh()
            ids = [page.list.item(i).data(gui.Qt.UserRole)
                   for i in range(page.list.count())]
            self.assertIn(t["id"], ids, "审批页没显示真正的待办")
        finally:
            win._force_quit = True
            win.close()


class TestDedup(Base):
    """两处重复造轮子：监控页二次刷新、状态轮询 7 次查询。"""

    def test_goto_monitor_refreshes_once(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:
            raise unittest.SkipTest(f"PySide6 不可用：{exc}")
        QApplication.instance() or QApplication([])
        from bigfish import gui
        win = gui.MainWindow(Settings.load(self.root), self.c)
        try:
            page = win.pages["monitor"]
            calls = []
            orig = page.refresh

            def counted(*a, **k):
                calls.append(1)
                return orig(*a, **k)

            page.refresh = counted
            win.goto("monitor")
            self.assertEqual(len(calls), 1, "监控页被刷新了不止一次")
        finally:
            win._force_quit = True
            win.close()

    def test_task_status_row_runs_one_query(self):
        t = self.c.create_task("计查询", "目标", "范围", "low", "echo hi")
        n = {"n": 0}
        orig = self.db.one

        def counted(*a, **k):
            n["n"] += 1
            return orig(*a, **k)

        self.db.one = counted
        try:
            row = self.c.get_task_status_row(t["id"])
        finally:
            self.db.one = orig
        self.assertIsNotNone(row)
        self.assertEqual(n["n"], 1, "状态行查询不止一条 SQL")

    def test_mcp_task_status_uses_light_query(self):
        t = self.c.create_task("MCP", "目标", "范围", "low", "echo hi")
        self.c.submit_for_review(t["id"])
        self.c.add_review(t["id"], "gpt", "ok", "approve", kind="vote")
        self.c.add_review(t["id"], "gemini", "ok", "approve", kind="vote")
        self.c.approve(t["id"], "approve", "批准")
        reg = self.c.register_executor("dsh-mcp", "executor")
        # 走真实鉴权路径拿 role_canonical：register_executor 的返回值里没有它，
        # dispatch_tool 靠它判权限，直接拿注册结果会判成无权限。
        ex = self.c.authenticate(reg["token"], "executor")
        p = self.c.claim(t["id"], ex)
        from bigfish.mcp_adapter import dispatch_tool
        seen = []
        orig = self.c.get_task

        def forbid(tid):
            seen.append(tid)
            return orig(tid)

        self.c.get_task = forbid
        try:
            out = dispatch_tool(self.c, ex, "council_task_status",
                                {"task_id": t["id"]})
        finally:
            self.c.get_task = orig
        self.assertFalse(seen, "MCP 状态查询还在走重量级 get_task")
        self.assertIn("status", out)
        self.assertTrue(p["ticket"])


if __name__ == "__main__":
    unittest.main()
