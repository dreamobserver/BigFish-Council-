'''rc13 复审回归：三条边界（旧记录 CAS / 未预期异常 / 重试分类）。

对应派蒙复审（m16888）：
  1. rc12 升级来的记录没有 delivery_id，空 ID 不能跳过比较；
  2. 超时、响应截断等非 BridgeError 必须记 unknown，不许留在 pending；
  3. 4xx / JSON-RPC error / isError 不能一律当成「没建」，只有有证据才可重试。
全程离线：假 transport + monkeypatch urlopen，不碰 Google、不读真实令牌。
'''
import hashlib
import http.client
import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from bigfish import notebook_bridge as NB
from bigfish.core import Council
from bigfish.db import Database
from bigfish.security import load_or_create_key

NBOOK = 'notebooks/feedtest0001'
FAKE_TOKEN = 'ya29.' + 'f' * 40
MD = '# 快照' + chr(10) + chr(10) + '联调标记：蓝鲸 42' + chr(10)


def sha_of(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def payload(name=None, state='ACTIVE'):
    src = {'displayName': 'x', 'mimeType': 'text/markdown'}
    if name:
        src['name'] = name
    if state:
        src['state'] = state
    return {'structuredContent': {'source': src}}


class Tr:
    '''可控传输：记录调用，可注入异常，可在调用中途改库（模拟并发）。'''

    def __init__(self, result=None, err=None, on_call=None):
        self.calls = 0
        self.sent = []
        self.result = result if result is not None else payload(NBOOK + '/sources/src-1')
        self.err = err
        self.on_call = on_call
        self.endpoint = 'http://127.0.0.1:9/never'
        self.quota_project = ''

    def call(self, name, arguments):
        self.calls += 1
        self.sent.append((name, arguments))
        if self.on_call:
            self.on_call(name, arguments, self)
        if self.err:
            raise self.err
        return self.result


class FakeResp:
    def __init__(self, body=b'{}', ctype='application/json'):
        self._body = body
        self.headers = {'Content-Type': ctype}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / 'secrets').mkdir(parents=True, exist_ok=True)
        self.db = Database(self.root / 'council.db')
        self.db.init_schema()
        key = load_or_create_key(self.root / 'secrets' / 'ticket.key')
        self.c = Council(self.db, key=key, heartbeat_ttl=60, ticket_ttl=120,
                         ticket_max_ttl=3600, heartbeat_lease=180,
                         key_path=self.root / 'secrets' / 'ticket.key')
        self._env = {}
        for k in (NB.ENV_TOKEN, NB.ENV_TOKEN_FILE, NB.ENV_ENDPOINT,
                  NB.ENV_MAX_CHARS, NB.ENV_QUOTA_PROJECT):
            self._env[k] = os.environ.pop(k, None)
        os.environ[NB.ENV_TOKEN] = FAKE_TOKEN

    def tearDown(self):
        for k in (NB.ENV_TOKEN, NB.ENV_TOKEN_FILE, NB.ENV_ENDPOINT,
                  NB.ENV_MAX_CHARS, NB.ENV_QUOTA_PROJECT):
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

    def task(self, title='rc13b 喂料', prompt='原始 prompt'):
        return self.c.create_task(title, '目标', '范围', 'low', prompt)

    def put_record(self, tid, rec, notebook=NBOOK):
        self.db.execute('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)',
                        (NB.RECORD_PREFIX + tid + ':' + notebook,
                         json.dumps(rec, ensure_ascii=False, sort_keys=True)))

    def get_record(self, tid, notebook=NBOOK):
        return NB.feed_status(self.c, tid, notebook)

    def legacy(self, tid, state='sent', name=NBOOK + '/sources/legacy'):
        rec = {'at': 1000.0, 'state': state, 'sha256': 'a' * 64,
               'chars': 20, 'version': 1, 'notebook': NBOOK,
               'source': {'name': name}, 'remote_state': 'PROCESSING'}
        self.put_record(tid, rec)
        return rec


class TestLegacyRecordCas(Base):
    '''第 1 条：rc12 旧记录没有 delivery_id，空 ID 不能跳过比较。'''

    def test_legacy_record_without_id_still_confirms(self):
        t = self.task()
        self.legacy(t['id'])
        tr = Tr(result=payload(NBOOK + '/sources/legacy', 'ACTIVE'))
        out = NB.confirm_source(self.c, t['id'], NBOOK, transport=tr)
        self.assertTrue(out['applied'])
        self.assertEqual(out['state'], NB.STATE_READABLE)
        self.assertEqual(self.get_record(t['id'])['state'], NB.STATE_READABLE)

    def test_legacy_query_cannot_overwrite_new_pending(self):
        t = self.task()
        self.legacy(t['id'])

        def during(name, args, tr):
            # 探测请求还在路上时，另一次投递占了位（rc13 的 pending 记录）。
            self.put_record(t['id'], {'at': 2000.0, 'state': NB.STATE_PENDING,
                                      'delivery_id': 'dl-newone123456',
                                      'sha256': 'b' * 64, 'version': 2,
                                      'notebook': NBOOK})

        tr = Tr(result=payload(NBOOK + '/sources/legacy', 'ACTIVE'), on_call=during)
        out = NB.confirm_source(self.c, t['id'], NBOOK, transport=tr)
        self.assertFalse(out['applied'])
        self.assertTrue(out['stale'])
        self.assertEqual(NB.exit_code_for_record(out), NB.EXIT_NEEDS_REVIEW)
        cur = self.get_record(t['id'])
        self.assertEqual(cur['delivery_id'], 'dl-newone123456')
        self.assertEqual(cur['state'], NB.STATE_PENDING)

    def test_settle_without_id_or_base_refuses(self):
        t = self.task()
        self.legacy(t['id'])
        ok = NB._settle(self.c, t['id'], NBOOK, '', {'state': 'sent'})
        self.assertFalse(ok, '既没有编号也没有基线时不许盲写')
        self.assertEqual(self.get_record(t['id'])['state'], 'sent')

    def test_settle_legacy_cas_uses_base(self):
        t = self.task()
        base = self.legacy(t['id'])
        self.put_record(t['id'], dict(base, state='pending'))
        wrote = NB._settle(self.c, t['id'], NBOOK, '',
                           dict(base, state='readable'), base=base)
        self.assertFalse(wrote, '基线对不上就必须放弃写入')
        self.assertEqual(self.get_record(t['id'])['state'], 'pending')
        cur = self.get_record(t['id'])
        wrote = NB._settle(self.c, t['id'], NBOOK, '',
                           dict(cur, state='readable'), base=cur)
        self.assertTrue(wrote, '基线一致时旧记录仍可正常结算')
        self.assertEqual(self.get_record(t['id'])['state'], 'readable')


class TestUnexpectedException(Base):
    '''第 2 条：非 BridgeError 也不能绕过结算、把记录留在 pending。'''

    def test_timeout_marks_unknown(self):
        t = self.task()
        with self.assertRaises(NB.BridgeError) as ctx:
            NB.feed_task(self.c, t['id'], NBOOK,
                         transport=Tr(err=TimeoutError('timed out')))
        self.assertIn('未预期错误', str(ctx.exception))
        rec = self.get_record(t['id'])
        self.assertEqual(rec['state'], NB.STATE_UNKNOWN)
        self.assertFalse(rec['definitive'])
        self.assertEqual(NB.exit_code_for_record(rec), NB.EXIT_NEEDS_REVIEW)
        plan = NB.plan_feed(self.c, t['id'], NBOOK)
        self.assertTrue(plan['needs_review'])
        self.assertFalse(plan['should_feed'], '结果不明时不许自动重发')

    def test_truncated_response_marks_unknown(self):
        t = self.task()
        err = http.client.IncompleteRead(b'partial', 100)
        with self.assertRaises(NB.BridgeError):
            NB.feed_task(self.c, t['id'], NBOOK, transport=Tr(err=err))
        self.assertEqual(self.get_record(t['id'])['state'], NB.STATE_UNKNOWN)

    def test_late_error_does_not_overwrite_new_delivery(self):
        t = self.task()

        def during(name, args, tr):
            self.put_record(t['id'], {'at': 3000.0, 'state': NB.STATE_PENDING,
                                      'delivery_id': 'dl-newer000001',
                                      'notebook': NBOOK})

        with self.assertRaises(NB.BridgeError):
            NB.feed_task(self.c, t['id'], NBOOK,
                         transport=Tr(err=TimeoutError('x'), on_call=during))
        cur = self.get_record(t['id'])
        self.assertEqual(cur['delivery_id'], 'dl-newer000001')
        self.assertEqual(cur['state'], NB.STATE_PENDING)

    def test_probe_timeout_marks_unknown(self):
        t = self.task()
        self.legacy(t['id'], state='sent')
        out = NB.confirm_source(self.c, t['id'], NBOOK,
                                transport=Tr(err=TimeoutError('t')))
        self.assertTrue(out['applied'])
        self.assertEqual(out['state'], NB.STATE_UNKNOWN)
        self.assertIn('probe_error', out)
        self.assertEqual(NB.exit_code_for_record(out), NB.EXIT_NEEDS_REVIEW)

    def test_probe_timeout_keeps_terminal_state(self):
        t = self.task()
        self.legacy(t['id'], state='readable')
        out = NB.confirm_source(self.c, t['id'], NBOOK,
                                transport=Tr(err=TimeoutError('t')))
        self.assertEqual(out['state'], NB.STATE_READABLE)
        self.assertIn('probe_error', out)


class TestRetryClassification(Base):
    '''第 3 条：只有有证据「请求没执行」才允许正常重试。'''

    def _post_with(self, body=None, code=None, err=None):
        t = NB.McpTransport('tok')
        raw = body if body is not None else b'{}'

        def fake(req, timeout=None):
            if code:
                raise urllib.error.HTTPError(req.full_url, code, 'err', {},
                                              io.BytesIO(raw))
            if err:
                raise err
            return FakeResp(raw)

        with mock.patch.object(NB.urllib.request, 'urlopen', fake):
            return t._post('tools/call', {})

    def _call_with(self, text):
        t = NB.McpTransport('tok')
        t._ready = True
        raw = json.dumps({'jsonrpc': '2.0', 'id': 1,
                          'result': {'isError': True,
                                     'content': [{'type': 'text', 'text': text}]}},
                         ensure_ascii=False).encode('utf-8')

        def fake(req, timeout=None):
            return FakeResp(raw)

        with mock.patch.object(NB.urllib.request, 'urlopen', fake):
            return t.call('create_source', {})

    def test_default_flags(self):
        # PR #3 第 3 条：RemoteRejected 默认必须 fail-closed。否则以后新加的
        # 4xx 分支什么也不传，就自动变成「可以重试」。
        self.assertFalse(NB.BridgeError('x').definitive)
        self.assertFalse(NB.RemoteRejected('x').definitive)
        self.assertTrue(NB.RemoteRejected('x', definitive=True).definitive)
        self.assertFalse(NB.RemoteRejected('x', definitive=False).definitive)
        self.assertTrue(NB.NotConfigured('x').definitive)
        self.assertFalse(NB.TransientError('x').definitive)

    def test_408_is_ambiguous(self):
        with self.assertRaises(NB.RemoteRejected) as ctx:
            self._post_with(code=408)
        self.assertFalse(ctx.exception.definitive, '408 可能已被受理，不能当没建')

    def test_429_is_ambiguous(self):
        with self.assertRaises(NB.RemoteRejected) as ctx:
            self._post_with(code=429)
        self.assertFalse(ctx.exception.definitive)

    def test_400_is_definitive(self):
        with self.assertRaises(NB.RemoteRejected) as ctx:
            self._post_with(code=400)
        self.assertTrue(ctx.exception.definitive)

    def test_500_is_ambiguous(self):
        with self.assertRaises(NB.BridgeError) as ctx:
            self._post_with(code=500)
        self.assertNotIsInstance(ctx.exception, NB.RemoteRejected)
        self.assertFalse(ctx.exception.definitive)

    def test_jsonrpc_invalid_params_is_definitive(self):
        raw = json.dumps({'jsonrpc': '2.0', 'id': 1,
                          'error': {'code': -32602, 'message': 'bad'}}).encode()
        with self.assertRaises(NB.RemoteRejected) as ctx:
            self._post_with(body=raw)
        self.assertTrue(ctx.exception.definitive)

    def test_jsonrpc_server_error_is_ambiguous(self):
        raw = json.dumps({'jsonrpc': '2.0', 'id': 1,
                          'error': {'code': -32000, 'message': 'boom'}}).encode()
        with self.assertRaises(NB.RemoteRejected) as ctx:
            self._post_with(body=raw)
        self.assertFalse(ctx.exception.definitive)

    def test_iserror_plain_text_is_ambiguous(self):
        # PR #3 第 3 条：只有结构化错误码能证明「没执行」。只有一段文本
        # （哪怕里面写了 INVALID_ARGUMENT）一律按 unknown 处理。
        with self.assertRaises(NB.RemoteRejected) as ctx:
            self._call_with('INVALID_ARGUMENT: mimeType is not supported')
        self.assertFalse(ctx.exception.definitive)

    def test_iserror_internal_is_ambiguous(self):
        with self.assertRaises(NB.RemoteRejected) as ctx:
            self._call_with('INTERNAL: upstream died')
        self.assertFalse(ctx.exception.definitive)


class TestExitCodes(Base):
    '''退出码要能区分「在途 / 待核对」与「完成」。'''

    def test_pending_record_is_needs_review(self):
        t = self.task()
        self.put_record(t['id'], {'at': 1.0, 'state': NB.STATE_PENDING,
                                   'delivery_id': 'dl-x', 'notebook': NBOOK})
        rec = self.get_record(t['id'])
        self.assertEqual(NB.exit_code_for_record(rec), NB.EXIT_NEEDS_REVIEW)

    def test_unknown_and_failed_codes(self):
        self.assertEqual(NB.exit_code_for_record({'state': NB.STATE_UNKNOWN}), 3)
        self.assertEqual(NB.exit_code_for_record({'state': NB.STATE_FAILED}), 4)
        self.assertEqual(NB.exit_code_for_record({'state': NB.STATE_SENT}), 0)
        self.assertEqual(NB.exit_code_for_record({'state': NB.STATE_SENT,
                                                   'stale': True}), 3)

    def test_busy_feed_returns_3_without_calling_remote(self):
        t = self.task()
        self.put_record(t['id'], {'at': 1.0, 'state': NB.STATE_PENDING,
                                   'delivery_id': 'dl-busy', 'sha256': 'c' * 64,
                                   'notebook': NBOOK})
        tr = Tr()
        out = NB.feed_task(self.c, t['id'], NBOOK, transport=tr)
        self.assertTrue(out['busy'])
        self.assertEqual(tr.calls, 0)
        self.assertEqual(NB.exit_code_for(out), NB.EXIT_NEEDS_REVIEW)

    def test_error_codes_split_by_uncertainty(self):
        # 明确没生效 -> 2（改完能重试）；不确定有没有生效 -> 3（先核对）。
        self.assertEqual(NB.exit_code_for_error(NB.NotConfigured('没配令牌')), 2)
        self.assertEqual(NB.exit_code_for_error(NB.AuthError('401')), 2)
        self.assertEqual(NB.exit_code_for_error(
            NB.RemoteRejected('400 参数错', definitive=True)), 2)
        self.assertEqual(NB.exit_code_for_error(NB.RemoteRejected('418 茶壶')), 3)
        self.assertEqual(NB.exit_code_for_error(NB.TransientError('读超时')), 3)
        self.assertEqual(NB.exit_code_for_error(TimeoutError('read timeout')), 3)
        self.assertEqual(
            NB.exit_code_for_error(NB.RemoteRejected('429', definitive=False)), 3)
        self.assertEqual(
            NB.exit_code_for_error(NB.RemoteRejected('500', definitive=False)), 3)

    def _cli(self, args, tr=None):
        from bigfish import cli as CLI
        orig = NB.McpTransport
        if tr is not None:
            NB.McpTransport = lambda *a, **k: tr
        try:
            with mock.patch('sys.stdout', io.StringIO()):
                with mock.patch('sys.stderr', io.StringIO()):
                    return CLI.main(['--data-dir', str(self.root)] + args)
        finally:
            NB.McpTransport = orig

    def test_cli_returns_3_when_outcome_unknown(self):
        t = self.task()
        rc = self._cli(['notebook-feed', t['id'], '--notebook', NBOOK],
                       Tr(err=TimeoutError('read timeout')))
        self.assertEqual(rc, 3, '发出去但没等到回应时必须让脚本去核对，不能报 2 当成没发')

    def test_cli_returns_2_when_nothing_was_sent(self):
        t = self.task()
        os.environ.pop(NB.ENV_TOKEN, None)
        os.environ.pop(NB.ENV_TOKEN_FILE, None)
        rc = self._cli(['notebook-feed', t['id'], '--notebook', NBOOK])
        self.assertEqual(rc, 2, '没配令牌是一个字都没发，应当是可以重试的配置错误')


if __name__ == '__main__':
    unittest.main()
