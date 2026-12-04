"""rc13 回归：投递失败后的恢复、每次投递独立编号、不许谎报已发送。

对应用户 m16504 的三条：
  1. 配置失败（没令牌 / 凭据错）不能把同一稿卡成「待核对」，补好配置就能直接重试；
  2. 每次投递有独立 delivery_id，晚回来的旧结果、旧状态查询不许覆盖新记录；
  3. 远端明确失败或返回空结果时，桥 / GUI / CLI 都不能说「已发送」。
"""
import hashlib
import io
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from bigfish import notebook_bridge as NB
from bigfish.core import Council
from bigfish.db import Database
from bigfish.security import load_or_create_key

NBOOK = "notebooks/feedtest0001"
FAKE_TOKEN = "ya29." + "f" * 40
MD_1 = "# 快照\n\n联调标记：蓝鲸 42\n"
MD_2 = "# 快照\n\n联调标记：蓝鲸 43\n"


def sha_of(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def source_payload(name=None, state="ACTIVE"):
    src = {"displayName": "x", "mimeType": "text/markdown"}
    if name:
        src["name"] = name
    if state:
        src["state"] = state
    return {"structuredContent": {"source": src}}


class Tr:
    """可控传输：记录调用，可注入异常，可在调用中途回调（模拟并发）。"""

    def __init__(self, result=None, err=None, on_call=None):
        self.calls = 0
        self.sent = []
        self.result = (result if result is not None
                       else source_payload(NBOOK + "/sources/src-1"))
        self.err = err
        self.on_call = on_call
        self.endpoint = "http://127.0.0.1:9/never"
        self.quota_project = ""

    def call(self, name, arguments):
        if name not in NB.ALLOWED_TOOLS:
            raise NB.ToolNotAllowed(name)
        self.calls += 1
        self.sent.append((name, arguments))
        if self.on_call:
            self.on_call(name, arguments, self)
        if self.err:
            raise self.err
        return self.result


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "secrets").mkdir(parents=True, exist_ok=True)
        self.db = Database(self.root / "council.db")
        self.db.init_schema()
        key = load_or_create_key(self.root / "secrets" / "ticket.key")
        self.c = Council(self.db, key=key, heartbeat_ttl=60, ticket_ttl=120,
                         ticket_max_ttl=3600, heartbeat_lease=180,
                         key_path=self.root / "secrets" / "ticket.key")
        self._env = {}
        for k in (NB.ENV_TOKEN, NB.ENV_TOKEN_FILE, NB.ENV_ENDPOINT,
                  NB.ENV_MAX_CHARS):
            self._env[k] = os.environ.pop(k, None)
        os.environ[NB.ENV_TOKEN] = FAKE_TOKEN

    def tearDown(self):
        for k in (NB.ENV_TOKEN, NB.ENV_TOKEN_FILE, NB.ENV_ENDPOINT,
                  NB.ENV_MAX_CHARS):
            os.environ.pop(k, None)
        for k, v in self._env.items():
            if v is not None:
                os.environ[k] = v
        try:
            self.c.stop_watchdog()
        except Exception:
            pass
        try:
            self.db.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def task(self, title="rc13 喂料", prompt="原始 prompt"):
        return self.c.create_task(title, "目标", "范围", "low", prompt)

    def with_transport(self, tr):
        """把真 McpTransport 换成假传输，但仍然走 load_token() 那条路。"""
        orig = NB.McpTransport

        def factory(*a, **k):
            return tr
        NB.McpTransport = factory
        self.addCleanup(setattr, NB, "McpTransport", orig)


class TestConfigFailureIsRetryable(Base):
    """第 1 条：没配好令牌 → 一个字没发 → 不许留下「待核对」。"""

    def test_missing_token_writes_nothing(self):
        os.environ.pop(NB.ENV_TOKEN, None)
        task = self.task()
        before = self.db.one("SELECT COUNT(*) AS n FROM meta")["n"]
        with self.assertRaises(NB.NotConfigured):
            NB.feed_task(self.c, task["id"], NBOOK)
        after = self.db.one("SELECT COUNT(*) AS n FROM meta")["n"]
        self.assertEqual(before, after, "配置失败不该写任何投递记录")
        self.assertEqual(NB.feed_status(self.c, task["id"]), {})
        plan = NB.plan_feed(self.c, task["id"], NBOOK)
        self.assertTrue(plan["should_feed"], "补好配置后必须能直接发")
        self.assertFalse(plan["needs_review"])

    def test_retry_after_configuring_needs_no_force(self):
        task = self.task()
        os.environ.pop(NB.ENV_TOKEN, None)
        with self.assertRaises(NB.NotConfigured):
            NB.feed_task(self.c, task["id"], NBOOK)
        os.environ[NB.ENV_TOKEN] = FAKE_TOKEN
        tr = Tr()
        self.with_transport(tr)
        out = NB.feed_task(self.c, task["id"], NBOOK)      # 不加 force
        self.assertTrue(out["fed"], str(out))
        self.assertEqual(len(tr.sent), 1)
        self.assertEqual(out["delivery_id"][:3], "dl-")

    def test_auth_error_is_a_failure_not_a_pending_trap(self):
        task = self.task()
        with self.assertRaises(NB.AuthError):
            NB.feed_task(self.c, task["id"], NBOOK,
                         transport=Tr(err=NB.AuthError("Google 拒绝了凭据（HTTP 401）")))
        rec = NB.feed_status(self.c, task["id"], NBOOK)
        self.assertEqual(rec["state"], NB.STATE_FAILED)
        self.assertTrue(rec["definitive"])
        plan = NB.plan_feed(self.c, task["id"], NBOOK)
        self.assertTrue(plan["should_feed"], "凭据错是确定的失败，可以直接重试")
        out = NB.feed_task(self.c, task["id"], NBOOK, transport=Tr())
        self.assertTrue(out["fed"])

    def test_remote_rejection_is_definitive(self):
        task = self.task()
        with self.assertRaises(NB.RemoteRejected):
            NB.feed_task(self.c, task["id"], NBOOK,
                         transport=Tr(err=NB.RemoteRejected(
                             "远端在分发前就拒绝了请求（HTTP 400）", definitive=True)))
        rec = NB.feed_status(self.c, task["id"], NBOOK)
        self.assertEqual(rec["state"], NB.STATE_FAILED)
        self.assertTrue(NB.plan_feed(self.c, task["id"], NBOOK)["should_feed"])

    def test_network_error_still_blocks_until_forced(self):
        task = self.task()
        with self.assertRaises(NB.BridgeError):
            NB.feed_task(self.c, task["id"], NBOOK,
                         transport=Tr(err=NB.BridgeError("连接中断")))
        rec = NB.feed_status(self.c, task["id"], NBOOK)
        self.assertEqual(rec["state"], NB.STATE_UNKNOWN)
        plan = NB.plan_feed(self.c, task["id"], NBOOK)
        self.assertFalse(plan["should_feed"], "可能已经发出，不许自动重发")
        self.assertTrue(plan["needs_review"])
        out = NB.feed_task(self.c, task["id"], NBOOK, transport=Tr())
        self.assertFalse(out["fed"])
        self.assertTrue(out["needs_review"])
        forced = NB.feed_task(self.c, task["id"], NBOOK, transport=Tr(),
                            force=True)
        self.assertTrue(forced["fed"])


class TestDeliveryIdentity(Base):
    """第 2 条：每次投递一个独立编号，结算只写自己那一次。"""

    def test_pending_record_carries_delivery_id(self):
        task = self.task()
        seen = {}

        def watch(name, args, tr):
            seen.update(NB.feed_status(self.c, task["id"], NBOOK))

        NB.feed_confirmed(self.c, task["id"], NBOOK, MD_1, version=1,
                          transport=Tr(on_call=watch))
        self.assertEqual(seen["state"], NB.STATE_PENDING)
        self.assertTrue(seen["delivery_id"].startswith("dl-"))
        self.assertEqual(len(seen["delivery_id"]), 15)

    def test_late_result_cannot_overwrite_newer_delivery(self):
        task = self.task()
        inner = {}

        def nest(name, args, tr):
            inner["later"] = NB.feed_confirmed(
                self.c, task["id"], NBOOK, MD_2, version=1,
                transport=Tr(), force=True)

        out1 = NB.feed_confirmed(self.c, task["id"], NBOOK, MD_1, version=1,
                                 transport=Tr(on_call=nest))
        self.assertTrue(inner["later"]["fed"], "后一次投递应正常结算")
        self.assertFalse(out1["fed"], "旧的结果已经过时")
        self.assertTrue(out1["stale"])
        self.assertFalse(out1["applied"])
        self.assertIn("作废", out1["reason"])
        rec = NB.feed_status(self.c, task["id"], NBOOK)
        self.assertEqual(rec["sha256"], sha_of(MD_2), "记录必须是新的那一份")

    def test_settle_refuses_foreign_delivery_id(self):
        task = self.task()
        NB.feed_confirmed(self.c, task["id"], NBOOK, MD_1, version=1,
                          transport=Tr())
        before = dict(NB.feed_status(self.c, task["id"], NBOOK))
        ok = NB._settle(self.c, task["id"], NBOOK, "dl-000000000000",
                        {"state": NB.STATE_SENT, "sha256": "deadbeef"})
        self.assertFalse(ok, "编号对不上就不许写")
        after = dict(NB.feed_status(self.c, task["id"], NBOOK))
        self.assertEqual(after, before)

    def test_confirm_source_cannot_clobber_newer_delivery(self):
        task = self.task()
        first = NB.feed_confirmed(
            self.c, task["id"], NBOOK, MD_1, version=1,
            transport=Tr(result=source_payload(NBOOK + "/sources/src-1",
                                          "PROCESSING")))
        self.assertEqual(first["state"], NB.STATE_SENT)

        def nest(name, args, tr):
            NB.feed_confirmed(self.c, task["id"], NBOOK, MD_2, version=1,
                              transport=Tr(), force=True)

        out = NB.confirm_source(self.c, task["id"], NBOOK,
                                transport=Tr(on_call=nest))
        self.assertFalse(out["applied"])
        self.assertTrue(out["stale"])
        rec = NB.feed_status(self.c, task["id"], NBOOK)
        self.assertEqual(rec["sha256"], sha_of(MD_2))

    def test_different_drafts_do_not_overlap(self):
        task = self.task()
        holding = threading.Event()
        release = threading.Event()
        box = {}

        def hold(name, args, tr):
            holding.set()
            release.wait(5)

        def run_first():
            box["a"] = NB.feed_confirmed(self.c, task["id"], NBOOK, MD_1,
                                         version=1,
                                         transport=Tr(on_call=hold))

        th = threading.Thread(target=run_first)
        th.start()
        try:
            self.assertTrue(holding.wait(5), "第一条没进入发送阶段")
            second = Tr()
            out = NB.feed_confirmed(self.c, task["id"], NBOOK, MD_2,
                                    version=1, transport=second)
            self.assertFalse(out["fed"])
            self.assertTrue(out["needs_review"])
            self.assertTrue(out["busy"])
            self.assertEqual(second.calls, 0, "另一次在途时必须一个字都不发")
        finally:
            release.set()
            th.join(10)
        self.assertTrue(box["a"]["fed"], "第一条应当正常结算")


class TestNoFalseSent(Base):
    """第 3 条：失败 / 空结果不许说成「已发送」。"""

    def test_remote_failure_is_not_fed(self):
        task = self.task()
        out = NB.feed_task(
            self.c, task["id"], NBOOK,
            transport=Tr(result=source_payload(NBOOK + "/sources/src-1",
                                             "FAILED")))
        self.assertFalse(out["fed"])
        self.assertTrue(out["failed"])
        self.assertEqual(out["state"], NB.STATE_FAILED)
        self.assertEqual(NB.exit_code_for(out), NB.EXIT_FAILED)
        self.assertIn("失败", out["reason"])

    def test_empty_payload_is_unknown_not_sent(self):
        task = self.task()
        out = NB.feed_task(self.c, task["id"], NBOOK,
                           transport=Tr(result={"content": []}))
        self.assertFalse(out["fed"])
        self.assertTrue(out["needs_review"])
        self.assertEqual(out["state"], NB.STATE_UNKNOWN)
        self.assertEqual(NB.exit_code_for(out), NB.EXIT_NEEDS_REVIEW)
        rec = NB.feed_status(self.c, task["id"], NBOOK)
        self.assertEqual(NB.exit_code_for_record(rec), NB.EXIT_NEEDS_REVIEW)

    def test_skip_and_success_are_exit_zero(self):
        task = self.task()
        first = NB.feed_task(self.c, task["id"], NBOOK, transport=Tr())
        self.assertEqual(NB.exit_code_for(first), NB.EXIT_OK)
        second = NB.feed_task(self.c, task["id"], NBOOK, transport=Tr())
        self.assertFalse(second["fed"])
        self.assertEqual(NB.exit_code_for(second), NB.EXIT_OK)

    def test_gui_status_never_starts_with_sent_on_bad_outcome(self):
        from bigfish import gui
        try:
            from PySide6.QtWidgets import QApplication
        except Exception:                     # pragma: no cover
            self.skipTest("PySide6 不可用")
        if QApplication.instance() is None:
            QApplication([])
        task = self.task()
        d = gui.NotebookFeedDialog(None, self.c, task["id"], NBOOK)
        cases = [
            ({"failed": True, "reason": "远端报告这份资料失败"}, "失败"),
            ({"needs_review": True, "reason": "没有拿到资料名"}, "待核对"),
            ({"stale": True, "reason": "有更新的投递"}, "作废"),
        ]
        for out, word in cases:
            d._on_done(out)
            text = d.status.text()
            self.assertIn(word, text)
            self.assertFalse(text.startswith("已发送"),
                             "失败/待核对/作废都不能以「已发送」开头：" + text)
        d._on_done({"fed": True, "version": 1, "status_label": "可读",
                    "source": {"name": NBOOK + "/sources/src-1"}})
        self.assertTrue(d.status.text().startswith("已发送"))

    def test_cli_exit_code_follows_real_state(self):
        from bigfish import cli as CLI

        def run(args, tr):
            self.with_transport(tr)
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = CLI.main(["--data-dir", str(self.root)] + args)
            return rc, buf.getvalue()

        failed = self.task(title="失败样本")
        rc, _ = run(["notebook-feed", failed["id"], "--notebook", NBOOK],
                    Tr(result=source_payload(NBOOK + "/sources/src-1", "FAILED")))
        self.assertEqual(rc, NB.EXIT_FAILED)

        unknown = self.task(title="空结果样本")
        rc, _ = run(["notebook-feed", unknown["id"], "--notebook", NBOOK],
                    Tr(result={"content": []}))
        self.assertEqual(rc, NB.EXIT_NEEDS_REVIEW)

        good = self.task(title="成功样本")
        rc, _ = run(["notebook-feed", good["id"], "--notebook", NBOOK], Tr())
        self.assertEqual(rc, NB.EXIT_OK)
        rc, _ = run(["notebook-feed", good["id"], "--notebook", NBOOK], Tr())
        self.assertEqual(rc, NB.EXIT_OK, "跳过也是 0")


if __name__ == "__main__":
    unittest.main()
