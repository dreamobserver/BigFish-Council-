'''rc13 第三轮回归（PR #3 / 派蒙 P1 三条 + P2 两条）。

  1. 无法证明远端写入未执行时必须记 unknown：不再靠错误文本判可重试；
  2. 远端返回异常结构时也要结算，不能卡 pending，也不能自动重发；
  3. 同一笔投递并发复查时，晚到的旧结果不能覆盖新的确认结果。

全程离线：假 transport + monkeypatch urlopen，不读 Google 凭据、不实投。
'''
import hashlib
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
MD = '# 快照' + chr(10) + '联调标记：蓝鲸 42' + chr(10)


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

    def task(self, title='rc13c 喂料', prompt='原始 prompt'):
        return self.c.create_task(title, '目标', '范围', 'low', prompt)

    def put_record(self, tid, rec, notebook=NBOOK):
        self.db.execute('INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)',
                        (NB.RECORD_PREFIX + tid + ':' + notebook,
                         json.dumps(rec, ensure_ascii=False, sort_keys=True)))

    def rec(self, tid, notebook=NBOOK):
        return NB.feed_status(self.c, tid, notebook)


class TestErrorClassification(Base):
    '''第 1 条：只有可验证的「分发前拒绝」才允许普通重试。'''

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

    def _post_with(self, code):
        t = NB.McpTransport('tok')

        def fake(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, code, 'err', {},
                                          io.BytesIO(b'{}'))

        with mock.patch.object(NB.urllib.request, 'urlopen', fake):
            return t._post('tools/call', {})

    def test_plain_text_marker_is_not_definitive(self):
        # 复合报错：前半句说明已经打到了上游，后半句才是参数错。
        with self.assertRaises(NB.RemoteRejected) as ctx:
            self._call_with('upstream timeout after write; INVALID_ARGUMENT later')
        self.assertFalse(ctx.exception.definitive, '文本里出现某个词不能当证据')

    def test_structured_code_is_definitive(self):
        text = json.dumps({'error': {'code': 'INVALID_ARGUMENT'}})
        with self.assertRaises(NB.RemoteRejected) as ctx:
            self._call_with(text)
        self.assertTrue(ctx.exception.definitive)

    def test_structured_internal_is_unknown(self):
        text = json.dumps({'error': {'code': 'INTERNAL'}})
        with self.assertRaises(NB.RemoteRejected) as ctx:
            self._call_with(text)
        self.assertFalse(ctx.exception.definitive)

    def test_google_prefixed_code_normalized(self):
        text = json.dumps({'status': 'google.rpc.Code.NOT_FOUND'})
        with self.assertRaises(NB.RemoteRejected) as ctx:
            self._call_with(text)
        self.assertTrue(ctx.exception.definitive)

    def test_unknown_4xx_is_unknown(self):
        # 418 不在白名单：网关/中间层可能在处理之后才回 4xx。
        with self.assertRaises(NB.RemoteRejected) as ctx:
            self._post_with(418)
        self.assertFalse(ctx.exception.definitive)

    def test_whitelisted_4xx_is_definitive(self):
        with self.assertRaises(NB.RemoteRejected) as ctx:
            self._post_with(415)
        self.assertTrue(ctx.exception.definitive)

    def test_non_dict_result_is_transient(self):
        t = NB.McpTransport('tok')
        raw = json.dumps({'jsonrpc': '2.0', 'id': 1, 'result': [1, 2]}).encode()

        def fake(req, timeout=None):
            return FakeResp(raw)

        with mock.patch.object(NB.urllib.request, 'urlopen', fake):
            with self.assertRaises(NB.TransientError):
                t._post('tools/call', {})


class TestMalformedResponseSettles(Base):
    '''第 2 条：结构异常也要结算，不能卡 pending、不能自动重发。'''

    def _feed(self, tid, tr):
        return NB.feed_task(self.c, tid, NBOOK, transport=tr)

    def test_content_not_list_settles_unknown(self):
        t = self.task()
        out = self._feed(t['id'], Tr(result={'content': 5}))
        # 解析不到任何东西 → 按 unknown 收口，不报成功也不留 pending。
        self.assertFalse(out['fed'])
        self.assertEqual(out['state'], NB.STATE_UNKNOWN)
        rec = self.rec(t['id'])
        self.assertEqual(rec['state'], NB.STATE_UNKNOWN)
        self.assertNotEqual(rec['state'], NB.STATE_PENDING)
        self.assertTrue(rec.get('delivery_id'), '尝试编号不能丢')

    def test_malformed_does_not_resend_without_force(self):
        t = self.task()
        tr = Tr(result={'content': 5})
        self._feed(t['id'], tr)
        plan = NB.plan_feed(self.c, t['id'], NBOOK)
        self.assertTrue(plan['needs_review'])
        self.assertFalse(plan['should_feed'])
        tr2 = Tr()
        out = self._feed(t['id'], tr2)
        self.assertFalse(out['fed'])
        self.assertEqual(tr2.calls, 0, '结果不明时不能自动重发')

    def test_non_string_name_is_not_readable(self):
        t = self.task()
        tr = Tr(result={'structuredContent': {'source': {
            'name': {'a': 1}, 'state': 'ACTIVE'}}})
        out = self._feed(t['id'], tr)
        self.assertFalse(out['fed'])
        self.assertEqual(out['state'], NB.STATE_UNKNOWN)

    def test_non_string_state_is_unknown(self):
        t = self.task()
        tr = Tr(result={'structuredContent': {'source': {
            'name': NBOOK + '/sources/s1', 'state': {'v': 'ACTIVE'}}}})
        # 形状不对（state 是 dict）时按「结果不明」收口并留痕，不当 sent。
        with self.assertRaises(NB.TransientError):
            self._feed(t['id'], tr)
        self.assertEqual(self.rec(t['id'])['state'], NB.STATE_UNKNOWN)

    def test_empty_result_is_unknown_not_sent(self):
        t = self.task()
        out = self._feed(t['id'], Tr(result={}))
        self.assertFalse(out['fed'])
        self.assertEqual(out['state'], NB.STATE_UNKNOWN)
        self.assertEqual(NB.exit_code_for(out), NB.EXIT_NEEDS_REVIEW)


class TestConcurrentConfirm(Base):
    '''第 3 条：同一个 delivery_id 下，晚到的旧结论不能覆盖新结论。'''

    def _seed(self, tid, state='sent'):
        rec = {'at': 1000.0, 'delivery_id': 'dl-abcdef123456', 'state': state,
               'sha256': sha_of(MD), 'chars': len(MD), 'version': 1,
               'notebook': NBOOK, 'source': {'name': NBOOK + '/sources/s1'},
               'remote_state': 'PROCESSING'}
        self.put_record(tid, rec)
        return rec

    def test_settle_rejects_old_base_with_same_id(self):
        t = self.task()
        base = self._seed(t['id'])
        newer = dict(base, state=NB.STATE_READABLE, remote_state='ACTIVE')
        self.assertTrue(NB._settle(self.c, t['id'], NBOOK,
                                   base['delivery_id'], newer, base=base))
        older = dict(base, state=NB.STATE_UNKNOWN, remote_state='')
        self.assertFalse(NB._settle(self.c, t['id'], NBOOK,
                                    base['delivery_id'], older, base=base))
        self.assertEqual(self.rec(t['id'])['state'], NB.STATE_READABLE)

    def test_confirm_downgrade_blocked_by_concurrent_write(self):
        t = self.task()
        base = self._seed(t['id'])

        def raced(name, arguments, tr):
            # 模拟另一路复查先一步写成 readable。
            NB._settle(self.c, t['id'], NBOOK, base['delivery_id'],
                       dict(base, state=NB.STATE_READABLE, remote_state='ACTIVE'),
                       base=base)

        # 本次探测超时：旧逻辑会把 readable 覆盖成 unknown。
        tr = Tr(err=TimeoutError('read timeout'), on_call=raced)
        out = NB.confirm_source(self.c, t['id'], NBOOK, transport=tr)
        self.assertTrue(out.get('stale'))
        self.assertEqual(self.rec(t['id'])['state'], NB.STATE_READABLE)
        self.assertEqual(NB.exit_code_for(out), NB.EXIT_NEEDS_REVIEW)

    def test_confirm_stale_reports_current_record(self):
        t = self.task()
        base = self._seed(t['id'])

        def raced(name, arguments, tr):
            NB._settle(self.c, t['id'], NBOOK, base['delivery_id'],
                       dict(base, state=NB.STATE_READABLE, remote_state='ACTIVE'),
                       base=base)

        tr = Tr(result=payload(NBOOK + '/sources/s1', 'ACTIVE'), on_call=raced)
        out = NB.confirm_source(self.c, t['id'], NBOOK, transport=tr)
        self.assertTrue(out.get('stale'))
        self.assertEqual(out['state'], NB.STATE_READABLE)


class TestReserveAndExit(Base):
    '''P2：未知记录不能被新正文直接替换；过时结果的退出码要一致。'''

    def test_unknown_blocks_different_content(self):
        t = self.task()
        self.put_record(t['id'], {'at': 1.0, 'state': NB.STATE_UNKNOWN,
                                  'sha256': 'b' * 64, 'chars': 10,
                                  'version': 1, 'notebook': NBOOK})
        tr = Tr()
        out = NB.feed_task(self.c, t['id'], NBOOK, transport=tr)
        self.assertFalse(out['fed'])
        self.assertTrue(out['needs_review'])
        self.assertEqual(tr.calls, 0)

    def test_force_overrides_unknown(self):
        t = self.task()
        self.put_record(t['id'], {'at': 1.0, 'state': NB.STATE_UNKNOWN,
                                  'sha256': 'b' * 64, 'chars': 10,
                                  'version': 1, 'notebook': NBOOK})
        tr = Tr()
        out = NB.feed_task(self.c, t['id'], NBOOK, transport=tr, force=True)
        self.assertTrue(out['fed'])
        self.assertEqual(tr.calls, 1)

    def test_stale_beats_failed_exit_code(self):
        self.assertEqual(NB.exit_code_for({'failed': True, 'stale': True}),
                         NB.EXIT_NEEDS_REVIEW)
        self.assertEqual(NB.exit_code_for({'failed': True}), NB.EXIT_FAILED)


if __name__ == '__main__':
    unittest.main()