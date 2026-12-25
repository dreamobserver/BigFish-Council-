"""rc13d：预览绑定、去重、远端回执归属与人工复查。全程使用临时库和假回执。"""
import contextlib
import io
import json
import os
import unittest
import urllib.error
from unittest import mock

from bigfish import cli, notebook_bridge as nb
from tests.test_v011_rc13c import Base, FakeResp, MD, NBOOK, Tr, payload, sha_of


NAME = NBOOK + "/sources/one"


class TestDecision(Base):
    def test_dialog_force_is_consumed_once_and_stale_beats_failed(self):
        from PySide6.QtWidgets import QApplication
        from bigfish import gui
        app = QApplication.instance() or QApplication([])
        tid = self.task()["id"]
        self.put_record(tid, {"state": "unknown", "delivery_id": "old"})
        dialog = gui.NotebookFeedDialog(None, self.c, tid, NBOOK, force=True)
        with mock.patch.object(gui.threading, "Thread") as worker, \
                mock.patch.object(nb, "probe_remote", return_value={"usable": True}), \
                mock.patch.object(nb, "feed_confirmed",
                                  return_value={"stale": True, "failed": True}) as send:
            for _ in range(2):
                dialog._send()
                worker.call_args.kwargs["target"]()
                app.processEvents()
                self.assertIn("作废", dialog.status.text())
        self.assertEqual([call.kwargs["force"] for call in send.call_args_list], [True, False])
        self.assertEqual(send.call_args_list[0].kwargs["force_base"], dialog.plan["last"])
        dialog.close()

    def test_status_exit_codes_also_apply_to_local_and_all_notebooks(self):
        tid = self.task()["id"]
        self.put_record(tid, {"state": "unknown"})
        self.assertEqual(nb.feed_status(self.c, "%"), {})
        self.put_record(tid, {"state": "failed"}, "notebooks/another")
        with mock.patch.object(cli, "build", return_value=(None, None, self.c)), \
                contextlib.redirect_stdout(io.StringIO()):
            for dest, expected in [(NBOOK, 3), ("notebooks/another", 4), ("", 3)]:
                args = ["--notebook", dest] if dest else []
                self.assertEqual(cli.main(["notebook-status", tid, *args]), expected)

    def test_unknown_after_edit_blocks_preview_and_send(self):
        tid = self.task()["id"]
        self.put_record(tid, {"state": "unknown", "sha256": "previous"})
        plan = nb.plan_feed(self.c, tid, NBOOK)
        self.assertTrue(plan["needs_review"])
        self.assertFalse(plan["should_feed"])
        tr = Tr()
        out = nb.feed_confirmed(self.c, tid, NBOOK, plan["text"], transport=tr)
        self.assertTrue(out["needs_review"])
        self.assertEqual(tr.calls, 0)

    def test_legacy_blocks_direct_confirmation_until_forced(self):
        tid = self.task()["id"]
        old = json.dumps({tid: {"notebook": NBOOK, "version": 1, "sha256": "old"}})
        self.db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                        (nb.META_KEY, old))
        tr = Tr()
        self.assertTrue(nb.plan_feed(self.c, tid, NBOOK)["needs_review"])
        out = nb.feed_confirmed(self.c, tid, NBOOK, MD, version=1, transport=tr)
        self.assertFalse(out["fed"])
        self.assertTrue(out["needs_review"])
        self.assertEqual(tr.calls, 0)
        self.assertTrue(nb.feed_confirmed(self.c, tid, NBOOK, MD, version=1,
                                          transport=tr, force=True)["fed"])
        self.assertEqual(self.db.one("SELECT value FROM meta WHERE key=?",
                                     (nb.META_KEY,))["value"], old)

    def test_newer_record_cancels_old_force_confirmation(self):
        tid = self.task()["id"]
        self.put_record(tid, {"state": "unknown", "delivery_id": "old"})
        base = nb.plan_feed(self.c, tid, NBOOK)["last"]
        self.put_record(tid, {"state": "pending", "delivery_id": "new"})
        tr = Tr()
        out = nb.feed_confirmed(self.c, tid, NBOOK, MD, transport=tr,
                                force=True, force_base=base)
        self.assertTrue(out["stale"])
        self.assertEqual(nb.exit_code_for(out), 3)
        self.assertEqual(tr.calls, 0)
        self.assertEqual(self.rec(tid)["delivery_id"], "new")

    def test_broken_meta_is_not_a_first_delivery(self):
        tid = self.task()["id"]
        self.db.execute("INSERT INTO meta(key,value) VALUES(?,?)",
                        (nb._record_key(tid, NBOOK), "{"))
        tr = Tr()
        self.assertTrue(nb.plan_feed(self.c, tid, NBOOK)["needs_review"])
        self.assertFalse(nb.feed_confirmed(self.c, tid, NBOOK, MD, transport=tr)["fed"])
        self.assertEqual(tr.calls, 0)


class TestReceipts(Base):
    def test_failed_source_can_include_a_google_status_without_leaking_details(self):
        failed = {"name": NAME, "state": "FAILED",
                  "error": {"code": 13, "message": "private failure detail"}}
        for data in [failed, {"source": failed}]:
            with self.subTest(wrapped="source" in data):
                tid = self.task()["id"]
                tr = Tr(result={"structuredContent": data})
                out = nb.feed_task(self.c, tid, NBOOK, transport=tr)
                self.assertFalse(out["fed"])
                self.assertEqual(nb.exit_code_for(out), 4)
                self.assertNotIn("private failure detail", str(self.rec(tid)))
                self.assertEqual(nb.confirm_source(self.c, tid, NBOOK, transport=tr)["state"],
                                 nb.STATE_FAILED)

    def test_unapproved_tools_remain_blocked(self):
        tr = nb.McpTransport("local-only")
        with mock.patch.object(tr, "_post") as post:
            for name in ("read_source_content", "upload_source", "update_notebook"):
                with self.assertRaises(nb.ToolNotAllowed):
                    tr.call(name, {})
            post.assert_not_called()

    def test_conflicting_receipt_never_reports_success_or_allows_replay(self):
        for body in [{"structuredContent": {"source": {"name": NAME, "state": "ACTIVE"},
                                           "error": {"code": "INTERNAL"}}},
                     {"structuredContent": {"source": {"name": NAME, "state": "ACTIVE",
                                                       "error": {"code": "INTERNAL"}}}},
                     {"structuredContent": {"source": {"name": NAME, "state": "ACTIVE"}},
                      "content": [{"type": "text", "text": json.dumps(
                          {"name": NAME + "-other", "state": "ACTIVE"})}]}]:
            with self.subTest(body=body):
                tid = self.task()["id"]
                tr = Tr(result=body)
                self.assertEqual(nb.feed_task(self.c, tid, NBOOK, transport=tr)["state"], "unknown")
                self.assertTrue(nb.feed_task(self.c, tid, NBOOK, transport=tr)["needs_review"])
                self.assertEqual(tr.calls, 1)

    def test_failed_old_write_cannot_offer_retry_over_newer_delivery(self):
        tid = self.task()["id"]

        def replace(*_):
            self.put_record(tid, {"state": "pending", "delivery_id": "new"})

        tr = Tr(err=nb.AuthError("401"), on_call=replace)
        with self.assertRaises(nb.BridgeError) as ctx:
            nb.feed_task(self.c, tid, NBOOK, transport=tr)
        self.assertEqual(nb.exit_code_for_error(ctx.exception), 3)
        self.assertEqual(self.rec(tid)["delivery_id"], "new")

    def test_create_must_identify_target_and_known_state(self):
        for name, state in [(NAME, "DELETING"), (NAME, "STATE_UNSPECIFIED"),
                            (NAME, "UNRECOGNIZED"), (NAME, ""),
                            ("notebooks/unrelated/sources/one", "ACTIVE"),
                            (NBOOK + "/sources/", "ACTIVE"), (None, "ACTIVE")]:
            with self.subTest(name=name, state=state):
                tid = self.task()["id"]
                tr = Tr(result=payload(name, state))
                out = nb.feed_task(self.c, tid, NBOOK, transport=tr)
                self.assertEqual(out["state"], "unknown")
                self.assertFalse(out["fed"])
                self.assertNotIn("可读", out["status_label"])
                self.assertTrue(nb.feed_task(self.c, tid, NBOOK, transport=tr)["needs_review"])
                self.assertEqual(tr.calls, 1)

    def test_json_text_with_nested_source(self):
        tid = self.task()["id"]
        text = json.dumps(payload(NAME)["structuredContent"])
        tr = Tr(result={"content": [{"type": "text", "text": text}]})
        self.assertEqual(nb.feed_task(self.c, tid, NBOOK, transport=tr)["state"], "readable")

    def test_refresh_cannot_replace_source_or_upgrade_on_wrong_reply(self):
        for result in [payload(NAME + "-other"), payload(), payload(NAME, "NEW_STATE"),
                       payload(NAME, "DELETING"), payload(NAME + "-other", "FAILED")]:
            with self.subTest(result=result):
                tid = self.task()["id"]
                nb.feed_task(self.c, tid, NBOOK, transport=Tr(result=payload(NAME, "PROCESSING")))
                out = nb.confirm_source(self.c, tid, NBOOK, transport=Tr(result=result))
                self.assertEqual(out["source"]["name"], NAME)
                self.assertEqual(out["state"], "unknown")
                self.assertEqual(nb.exit_code_for_record(out), 3)

    def test_refresh_error_keeps_last_readable_but_reports_unverified(self):
        tid = self.task()["id"]
        nb.feed_task(self.c, tid, NBOOK, transport=Tr(result=payload(NAME)))
        out = nb.confirm_source(self.c, tid, NBOOK, transport=Tr(err=TimeoutError("private body")))
        self.assertEqual(out["state"], nb.STATE_READABLE)
        self.assertNotIn("private body", str(self.rec(tid)))
        self.assertEqual(nb.exit_code_for_record(out), 3)
        self.assertTrue(out["needs_review"])
        self.assertIn("上次", out["status_label"])
        self.assertEqual(nb.exit_code_for_record(self.rec(tid)), 3)
        ok = nb.confirm_source(self.c, tid, NBOOK, transport=Tr(result=payload(NAME)))
        self.assertNotIn("probe_error", ok)
        self.assertEqual(nb.exit_code_for_record(ok), 0)

    def test_automatic_probe_does_not_accept_malformed_or_unrelated_source(self):
        for reply in [payload(NAME + "-other"), payload(NAME, {"bad": 1}), {},
                      payload(NAME, "DELETING"), TimeoutError("not a receipt")]:
            with self.subTest(reply=reply):
                tid = self.task()["id"]
                with mock.patch.object(nb, "load_token", return_value=("fake", "test")), \
                        mock.patch.object(nb.McpTransport, "call",
                                          side_effect=[payload(NAME, "PROCESSING"), reply]):
                    out = nb.feed_task(self.c, tid, NBOOK)
                self.assertFalse(out["fed"])
                self.assertEqual(out["source"]["name"], NAME)
                self.assertEqual(out["state"], "unknown")
                self.assertNotIn("已受理", out["status_label"])
                self.assertEqual(self.rec(tid)["delivery_id"], out["delivery_id"])


class TestTransport(unittest.TestCase):
    def rpc(self, **fields):
        tr = nb.McpTransport("fake")
        tr._ready = True
        packet = dict({"jsonrpc": "2.0", "id": 1}, **fields)
        with mock.patch.object(nb.urllib.request, "urlopen",
                               return_value=FakeResp(json.dumps(packet).encode())):
            return tr.call("create_source", {})

    def test_mismatched_id_or_conflicting_envelope_is_ambiguous(self):
        for fields in [{"id": 2, "result": payload(NAME)},
                       {"id": True, "error": {"code": -32602}},
                       {"result": payload(NAME), "error": {"code": -32602}},
                       {"error": "bad"}, {"result": {"isError": "false",
                                                       **payload(NAME)}}]:
            with self.subTest(fields=fields):
                with self.assertRaises(nb.BridgeError) as caught:
                    self.rpc(**fields)
                self.assertFalse(caught.exception.definitive)

    def test_conflicting_tool_codes_and_untrusted_prefix_do_not_allow_retry(self):
        for structured in [{"error": {"code": "INVALID_ARGUMENT", "status": "INTERNAL"}},
                           {"status": "unexpected.after.write.NOT_FOUND"},
                           {"source": {"name": NAME}, "code": "NOT_FOUND"}]:
            with self.subTest(structured=structured):
                with self.assertRaises(nb.RemoteRejected) as caught:
                    self.rpc(result={"isError": True, "structuredContent": structured})
                self.assertFalse(caught.exception.definitive)

    def test_remote_payload_is_not_in_error_messages(self):
        private = "fake-private-echo"
        for fields in [{"error": {"code": -32000, "message": private}},
                       {"result": {"isError": True, "content": [{"type": "text", "text": private}]}}]:
            with self.assertRaises(nb.BridgeError) as caught:
                self.rpc(**fields)
            self.assertNotIn(private, str(caught.exception))
        exc = urllib.error.HTTPError("http://invalid", 409, "err", {}, io.BytesIO(private.encode()))
        with mock.patch.object(nb.urllib.request, "urlopen", side_effect=exc), \
                self.assertRaises(nb.RemoteRejected) as caught:
            nb.McpTransport("fake").call("create_source", {})
        self.assertNotIn(private, str(caught.exception))


class TestPreview(Base):
    def command(self, tid, *args):
        buf = io.StringIO()
        with mock.patch.object(cli, "build", return_value=(None, None, self.c)), \
                contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            rc = cli.main(["notebook-feed", tid, "--notebook", NBOOK, *args])
        return rc, json.loads(buf.getvalue()) if buf.getvalue() else {}

    def test_dry_run_is_complete_and_changed_preview_cannot_send_even_forced(self):
        tid = self.task(prompt="正文" * 2400 + "尾标")["id"]
        with mock.patch.object(nb, "load_token") as token:
            rc, preview = self.command(tid, "--dry-run")
            self.assertEqual(rc, 0)
            self.assertGreater(len(preview["text"]), 4000)
            self.assertEqual(sha_of(preview["text"]), preview["sha256"])
            self.c.update_prompt(tid, "修改后的稿件", "测试")
            rc, _ = self.command(tid, "--expect-sha256", preview["sha256"], "--force")
            self.assertEqual(rc, 2)
            token.assert_not_called()
            self.assertFalse(self.rec(tid))

    def test_preview_create_get_active_replay_once(self):
        tid = self.task(prompt="联调标记：蓝鲸 42")["id"]
        writes, calls = [], []

        def respond(req, timeout):
            packet = json.loads(req.data)
            if packet["method"] == "initialize":
                result = {"protocolVersion": nb.PROTOCOL}
            else:
                tool = packet["params"]["name"]
                args = packet["params"]["arguments"]
                calls.append(tool)
                if tool == "create_source":
                    self.assertEqual(args["parent"], NBOOK)
                    writes.append(args["source"]["textContent"]["content"])
                    result = payload(NAME, "PROCESSING")
                elif tool == "get_source":
                    self.assertEqual(args, {"name": NAME})
                    result = payload(NAME, "ACTIVE")
                else:
                    self.fail(tool)
            return FakeResp(json.dumps({"jsonrpc": "2.0", "id": packet["id"],
                                        "result": result}).encode())

        with mock.patch.dict(os.environ, {nb.ENV_TOKEN: "fake"}), \
                mock.patch.object(nb.urllib.request, "urlopen", respond):
            _, preview = self.command(tid, "--dry-run")
            args = ("--expect-sha256", preview["sha256"])
            rc, first = self.command(tid, *args)
            self.assertEqual((rc, first["state"]), (0, "readable"))
            rc, second = self.command(tid, *args)
            self.assertEqual((rc, second["fed"]), (0, False))
            self.assertEqual(second["last"]["delivery_id"], first["delivery_id"])
            self.assertEqual(writes, [preview["text"]])
            self.assertEqual(calls, ["create_source", "get_source"])
