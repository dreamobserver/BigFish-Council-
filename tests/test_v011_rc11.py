"""rc11 回归：Gemini Notebook（原 NotebookLM）单向喂料桥.

这个文件钉死的是**边界**，不是「功能能跑」：

  T1 工具白名单       —— 白名单外一律拒绝，且请求根本发不出去
  T2 快照脱敏         —— 任务里塞了执行票/令牌，外发文本里必须已被替换
  T3 不碰业务状态     —— 喂完前后 tasks/reviews/approvals 行数与状态逐项相等
  T4 幂等             —— 同版本同笔记本第二次不联网、不重复建资料
  T5 版本变了要重喂   —— update_prompt 之后指纹变，必须重发
  T6 凭据缺失/失效    —— 未配置就拒绝且不联网；401 单独报错且消息不含令牌
  T7 只读探测         —— probe_remote 只 initialize + tools/list，不调任何工具
  T8 超长拒绝而非截断 —— 截断后的评审上下文会给出错误结论
  T9 审计             —— 喂一次留一条审计，且审计里没有明文令牌

除一个显式标注的联网用例（拿不到网时跳过）外，全部用注入的假 transport。
"""
import json
import os
import tempfile
import unittest
from pathlib import Path

from bigfish import notebook_bridge as NB
from bigfish.core import Council
from bigfish.db import Database
from bigfish.security import load_or_create_key, new_token

NBOOK = "notebooks/feedtest0001"
FAKE_TOKEN = "ya29." + "f" * 40


class FakeTransport:
    """记录每一次 call，不联网。故意把返回值做成远端真实的形状。"""

    def __init__(self, fail=None):
        self.calls = 0
        self.sent = []
        self.fail = fail
        self._ready = True

    def initialize(self):
        self.calls += 1
        return {"serverInfo": {"name": "StatelessServer", "version": "ESF"},
                "protocolVersion": NB.PROTOCOL}

    def tools_list(self):
        self.calls += 1
        return [{"name": n} for n in sorted(NB.ALLOWED_TOOLS)]

    def call(self, name, arguments):
        if name not in NB.ALLOWED_TOOLS:
            raise NB.ToolNotAllowed("工具 %s 不在白名单内" % name)
        self.calls += 1
        self.sent.append((name, arguments))
        if self.fail:
            raise self.fail
        body = json.dumps({
            "name": NBOOK + "/sources/src-1",
            "displayName": arguments["source"]["displayName"],
            "state": "PROCESSING",
            "mimeType": "text/markdown",
        }, ensure_ascii=False)
        return {"content": [{"type": "text", "text": body}]}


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
        for k in (NB.ENV_TOKEN, NB.ENV_TOKEN_FILE, NB.ENV_ENDPOINT, NB.ENV_MAX_CHARS):
            self._env[k] = os.environ.pop(k, None)
        os.environ[NB.ENV_TOKEN] = FAKE_TOKEN

    def tearDown(self):
        for k in (NB.ENV_TOKEN, NB.ENV_TOKEN_FILE, NB.ENV_ENDPOINT, NB.ENV_MAX_CHARS):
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

    def task(self, title="喂料测试", prompt="原始 prompt"):
        return self.c.create_task(title, "目标", "范围", "low", prompt)

    def snapshot_counts(self):
        return {t: self.db.one("SELECT COUNT(*) AS n FROM " + t)["n"]
                for t in ("tasks", "task_versions", "reviews", "approvals",
                          "tickets", "executors")}


class TestToolWhitelist(Base):
    """T1：白名单是硬边界，不是「约定」。"""

    def test_write_allowlist_is_exactly_two(self):
        self.assertEqual(NB.WRITE_TOOLS,
                         frozenset({"create_notebook", "create_source"}))

    def test_destructive_tools_are_not_allowed(self):
        for n in ("delete_notebook", "delete_source", "update_notebook"):
            self.assertNotIn(n, NB.ALLOWED_TOOLS)

    def test_call_rejects_tool_outside_allowlist_without_network(self):
        t = NB.McpTransport("", endpoint="http://127.0.0.1:9/never", timeout=2.0)
        before = t.calls
        with self.assertRaises(NB.ToolNotAllowed) as ctx:
            t.call("delete_notebook", {"name": NBOOK})
        self.assertEqual(t.calls, before, "被拒绝的调用不该真的发出去")
        self.assertIn("delete_notebook", str(ctx.exception))

    def test_feed_uses_only_create_source(self):
        task = self.task()
        tr = FakeTransport()
        NB.feed_task(self.c, task["id"], NBOOK, transport=tr)
        self.assertEqual([n for n, _ in tr.sent], ["create_source"])
        src = tr.sent[0][1]["source"]
        self.assertEqual(src["mimeType"], "text/markdown")
        self.assertTrue(src["textContent"]["content"].startswith(
            "# 大肥鱼议事厅 · 任务快照"))


class TestScrubbing(Base):
    """T2：外发文本里的凭据必须已被替换，并诚实标注命中几处。"""

    def test_ticket_and_bearer_in_prompt_are_scrubbed(self):
        ticket = new_token("bfc_tk_")
        bearer = "Bearer " + "A1b2C3d4E5f6G7h8I9j0"
        task = self.task(prompt="前 ticket " + ticket + " 后 " + bearer)
        d = NB.build_task_digest(self.c, task["id"])
        self.assertNotIn(ticket, d["text"])
        self.assertNotIn("A1b2C3d4E5f6G7h8I9j0", d["text"])
        self.assertIn("bfc_…[REDACTED]", d["text"])
        self.assertGreaterEqual(d["scrubbed"], 2)
        self.assertIn("已替换为占位符", d["text"])

    def test_digest_never_contains_executor_or_ticket_secrets(self):
        task = self.task()
        ex = self.c.register_executor("dsh-cloud")
        self.c.submit_for_review(task["id"])
        self.c.add_review(task["id"], "gpt", "ok", "approve", kind="vote")
        self.c.add_review(task["id"], "gemini", "ok", "approve", kind="vote")
        self.c.approve(task["id"], "approve", "批准")
        claim = self.c.claim(task["id"], ex)
        text = NB.build_task_digest(self.c, task["id"])["text"]
        self.assertNotIn(ex["token"], text)
        self.assertNotIn(claim["ticket"], text)
        self.assertNotIn("token_hash", text)
        self.assertNotIn("ticket_hash", text)

    def test_review_body_is_included_but_still_scrubbed(self):
        secret = "sk-" + "Z" * 30
        task = self.task()
        self.c.submit_for_review(task["id"])
        self.c.add_review(task["id"], "gpt",
                          "我用 " + secret + " 试了一下", kind="comment")
        text = NB.build_task_digest(self.c, task["id"])["text"]
        self.assertNotIn(secret, text)
        self.assertIn("sk-[REDACTED]", text)
        self.assertIn("试了一下", text, "脱敏不该把正常内容一起吃掉")


class TestNoSideEffects(Base):
    """T3：喂料只读议事厅，不写业务状态、不投票、不推进。"""

    def test_feed_does_not_touch_task_or_review_tables(self):
        task = self.task()
        self.c.submit_for_review(task["id"])
        self.c.add_review(task["id"], "gpt", "ok", "approve", kind="vote")
        before = self.snapshot_counts()
        status_before = self.c.get_task(task["id"])["status"]
        NB.feed_task(self.c, task["id"], NBOOK, transport=FakeTransport())
        after = self.snapshot_counts()
        self.assertEqual(before, after, "喂料不该新增任何业务行")
        self.assertEqual(self.c.get_task(task["id"])["status"], status_before)
        self.assertFalse(self.c.get_task(task["id"])["votes"]["all_approved"],
                         "喂料不能替 Gemini 投票")

    def test_feed_adds_only_meta_audit_and_no_event(self):
        task = self.task()
        ev_before = len(self.c.events(task["id"], limit=500)) if hasattr(
            self.c, "events") else None
        NB.feed_task(self.c, task["id"], NBOOK, transport=FakeTransport())
        rows = self.db.audits(50)
        mine = [r for r in rows if r["action"] == "notebook.feed"]
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["target"], task["id"])
        if ev_before is not None:
            self.assertEqual(len(self.c.events(task["id"], limit=500)), ev_before)


class TestIdempotentFeed(Base):
    """T4/T5：同版本不重发，版本变了必须重发。"""

    def test_second_feed_is_noop_without_network(self):
        task = self.task()
        tr = FakeTransport()
        first = NB.feed_task(self.c, task["id"], NBOOK, transport=tr)
        self.assertTrue(first["fed"])
        calls_after_first = tr.calls
        second = NB.feed_task(self.c, task["id"], NBOOK, transport=tr)
        self.assertFalse(second["fed"])
        self.assertEqual(tr.calls, calls_after_first, "第二次不该再发请求")
        self.assertEqual(second["sha256"], first["sha256"])
        self.assertEqual(len(tr.sent), 1)

    def test_version_change_forces_refeed(self):
        task = self.task()
        tr = FakeTransport()
        NB.feed_task(self.c, task["id"], NBOOK, transport=tr)
        self.c.update_prompt(task["id"], "改过的 prompt", "改需求")
        again = NB.feed_task(self.c, task["id"], NBOOK, transport=tr)
        self.assertTrue(again["fed"])
        self.assertEqual(again["version"], 2)
        self.assertEqual(len(tr.sent), 2)
        self.assertIn("改过的 prompt", tr.sent[1][1]["source"]["textContent"]["content"])

    def test_different_notebook_forces_refeed(self):
        task = self.task()
        tr = FakeTransport()
        NB.feed_task(self.c, task["id"], NBOOK, transport=tr)
        other = NB.feed_task(self.c, task["id"], "notebooks/another00002",
                             transport=tr)
        self.assertTrue(other["fed"])

    def test_plan_feed_is_pure(self):
        task = self.task()
        before = self.snapshot_counts()
        plan = NB.plan_feed(self.c, task["id"], NBOOK)
        self.assertEqual(self.snapshot_counts(), before)
        self.assertTrue(plan["should_feed"])
        self.assertIn("text", plan)
        self.assertEqual(NB.feed_status(self.c, task["id"]), {})


class TestCredentialHandling(Base):
    """T6：没配凭据就别动；凭据失效要单独报错且消息干净。"""

    def test_missing_token_refuses_without_network(self):
        os.environ.pop(NB.ENV_TOKEN, None)
        os.environ.pop(NB.ENV_TOKEN_FILE, None)
        task = self.task()
        with self.assertRaises(NB.NotConfigured) as ctx:
            NB.feed_task(self.c, task["id"], NBOOK)
        msg = str(ctx.exception)
        self.assertIn("未配置 Google 访问令牌", msg)
        self.assertNotIn("ya29", msg)

    def test_auth_error_message_has_no_token(self):
        task = self.task()
        with self.assertRaises(NB.AuthError) as ctx:
            NB.feed_task(self.c, task["id"], NBOOK,
                         transport=FakeTransport(fail=NB.AuthError(
                             "Google 拒绝了凭据（HTTP 401）。令牌可能过期，请重新获取。")))
        self.assertNotIn(FAKE_TOKEN, str(ctx.exception))
        self.assertIn("401", str(ctx.exception))

    def test_token_can_come_from_file(self):
        os.environ.pop(NB.ENV_TOKEN, None)
        tok_file = self.root / "tok.txt"
        tok_file.write_text("from-file-" + "x" * 20, encoding="utf-8")
        os.environ[NB.ENV_TOKEN_FILE] = str(tok_file)
        tok, origin = NB.load_token()
        self.assertTrue(tok.startswith("from-file-"))
        self.assertIn("tok.txt", origin)

    def test_token_never_lands_in_db_or_audit(self):
        task = self.task()
        NB.feed_task(self.c, task["id"], NBOOK, transport=FakeTransport())
        blob = ""
        for row in self.db.audits(100):
            blob += json.dumps(row, ensure_ascii=False)
        meta = self.db.one("SELECT value FROM meta WHERE key=?", (NB.META_KEY,))
        blob += (meta["value"] if meta else "")
        self.assertNotIn(FAKE_TOKEN, blob)


class TestLimits(Base):
    """T8：宁可拒绝也不截断。"""

    def test_oversize_digest_is_rejected_not_truncated(self):
        task = self.task(prompt="A" * 3000)
        os.environ[NB.ENV_MAX_CHARS] = "2500"
        with self.assertRaises(NB.BridgeError) as ctx:
            NB.build_task_digest(self.c, task["id"])
        msg = str(ctx.exception)
        self.assertIn("超过上限", msg)
        self.assertIn("宁可不截断", msg.replace("宁可拒绝也不截断", "宁可不截断"))

    def test_bad_notebook_name_is_rejected(self):
        task = self.task()
        with self.assertRaises(NB.BridgeError):
            NB.feed_task(self.c, task["id"], "abc123", transport=FakeTransport())

    def test_max_chars_floor_guards_tiny_values(self):
        os.environ[NB.ENV_MAX_CHARS] = "10"
        self.assertGreaterEqual(NB._max_chars(), 2000)


class TestProbe(Base):
    """T7：探测只读，不调用任何工具；真联网拿不到网时跳过。"""

    def test_probe_uses_only_initialize_and_list(self):
        class CountTransport(FakeTransport):
            endpoint = "http://fake.invalid/mcp"

            def call(self, name, arguments):
                raise AssertionError("probe_remote 不许调用工具")

        import bigfish.notebook_bridge as mod
        orig = mod.McpTransport
        made = {}

        def factory(token, endpoint=None, timeout=45.0):
            made["t"] = CountTransport()
            return made["t"]

        mod.McpTransport = factory
        try:
            info = NB.probe_remote()
        finally:
            mod.McpTransport = orig
        self.assertTrue(info["usable"])
        self.assertEqual(info["missing_write_tools"], [])
        self.assertEqual(len(info["tools"]), len(NB.ALLOWED_TOOLS))

    def test_live_probe_against_google(self):
        try:
            info = NB.probe_remote(timeout=20.0)
        except NB.BridgeError as exc:
            self.skipTest("联网探测不可用：%s" % exc.__class__.__name__)
        self.assertEqual(info["server"]["name"], "StatelessServer")
        self.assertIn("create_source", info["tools"])
        self.assertFalse(info["authenticated"])




class TestGuiFeedDialog(unittest.TestCase):
    """确认框本身也要有测试：它必须在**不联网**的前提下算出快照并展示边界。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / 'secrets').mkdir(parents=True, exist_ok=True)
        self.db = Database(self.root / 'council.db')
        self.db.init_schema()
        key = load_or_create_key(self.root / 'secrets' / 'ticket.key')
        self.c = Council(self.db, key=key)
        self.task = self.c.create_task('喂料界面', '目标', '范围', 'low', 'p')
        try:
            from PySide6.QtWidgets import QApplication
        except Exception:                 # pragma: no cover
            self.skipTest('PySide6 不可用')
        self.app = QApplication.instance() or QApplication([])

    def tearDown(self):
        try:
            self.db.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def test_dialog_builds_preview_without_network(self):
        from bigfish import gui
        before = self.db.one('SELECT COUNT(*) AS n FROM meta');
        d = gui.NotebookFeedDialog(None, self.c, self.task['id'], NBOOK)
        self.assertIn('大肥鱼议事厅', d.preview.toPlainText())
        self.assertIsNone(d.sent, '构造时不该已经发送')
        after = self.db.one('SELECT COUNT(*) AS n FROM meta')
        self.assertEqual(before['n'], after['n'], '光打开确认框不该写库')

    def test_dialog_warns_when_already_fed(self):
        from bigfish import gui
        NB.feed_task(self.c, self.task['id'], NBOOK, transport=FakeTransport())
        d = gui.NotebookFeedDialog(None, self.c, self.task['id'], NBOOK)
        self.assertFalse(d.plan['should_feed'])

    def test_task_page_has_feed_button(self):
        from bigfish import gui
        from bigfish.config import Settings
        s = Settings.load(self.root)
        s.api_port = 3097
        win = gui.MainWindow(s, self.c, self.db)
        page = win.pages['tasks']
        self.assertTrue(hasattr(page, 'btn_feed'))
        self.assertIn('Gemini', page.btn_feed.text())
        self.assertTrue(callable(page.feed_notebook))
        win.close()

if __name__ == "__main__":
    unittest.main()
