# rc13 代码 Diff 摘要

> 版本 0.1.1-rc13　日期 2026-12-03
> 口径：`git diff --stat`（未提交工作区，对 rc12 的 tag 内容）

```
 bigfish/__init__.py        |   2 +-
 bigfish/cli.py             |  18 +++-
 bigfish/gui.py             |  18 +++-
 bigfish/notebook_bridge.py | 237 ++++++++++++++++++++++++++++++++++-----------
 tests/test_v011_rc13.py    | 新增 15 例
```

四个产品文件 209 行新增 / 66 行删除，加一个 340 行的新测试文件。**没有动** `db.py`（schema 仍 v4）、`core.py`、`server.py`、`backup.py`、`locks.py`、`security.py`。

---

## 1. `bigfish/notebook_bridge.py`（主体）

### 1.1 新异常：区分「远端明确拒绝」与「可能已经发出」

```python
class RemoteRejected(BridgeError):
    """远端明确拒绝了请求：请求到了对面，但什么都没建出来。"""
```

三处抛出点都在 `McpTransport`：

```python
# _post()
if 400 <= code < 500 and code not in (401, 403):
    raise RemoteRejected("远端拒绝了请求（HTTP %d）：%s" % (code, snippet))
err = data.get("error")
if err:
    raise RemoteRejected("远端返回错误：%s" % (err.get("message") or err))

# call()
if result.get("isError"):
    raise RemoteRejected(_text_of(result) or "远端报告调用失败")
```

401/403 仍是 `AuthError`（凭据问题，确定没建出东西）；5xx、连接中断、解析失败仍是 `BridgeError`（不确定）。

### 1.2 占位与判断：pending 一律拦

`_reserve()` 签名从两元组变三元组，多了本次投递编号：

```python
def _reserve(council, tid, notebook, sha, version, chars, force):
    """...返回 (verdict, 旧记录, 本次投递编号)"""
    with council.db.tx() as c:
        rec = _load_record(row["value"]) if row else {}
        same = bool(rec) and rec.get("sha256") == sha
        state = rec.get("state")
        if not force:
            if state == STATE_PENDING:
                return "review", rec, ""       # rc13：不管同不同稿都停
            if same and state in (STATE_SENT, STATE_READABLE):
                return "skip", rec, ""
            if same and state == STATE_UNKNOWN:
                return "review", rec, ""
        did = DELIVERY_PREFIX + uuid.uuid4().hex[:12]
        placeholder = {..., "delivery_id": did, "started_at": time.time()}
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?,?)", ...)
        return "ok", rec, did
```

### 1.3 结算只认自己的编号（`_finish` 被替换）

```python
def _settle(council, tid, notebook, delivery_id, rec):
    with council.db.tx() as c:
        cur = _load_record(row["value"]) if row else {}
        if delivery_id and cur.get("delivery_id") != delivery_id:
            return False
        if rec is None:
            c.execute("DELETE FROM meta WHERE key=?", ...)
        else:
            c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?,?)", ...)
        return True
```

历史记录（rc12 及以前没有 `delivery_id`）传进来的编号是空串，`if delivery_id` 为假 → 照旧写回，不会被新规则锁死。

### 1.4 `feed_confirmed`：令牌提前、失败分类、`fed` 不再是「函数返回了」

顺序调整：

```python
-verdict, prev, delivery_id = _reserve(...)
-if not injected:
-    token, origin = load_token()      # rc12：占位之后才读，没配就留下 pending
-    transport = McpTransport(token, timeout=60.0)
+injected = transport is not None
+if not injected:
+    token, origin = load_token()      # rc13：先读令牌，再占位
+    transport = McpTransport(token, timeout=60.0)
+verdict, prev, delivery_id = _reserve(...)
```

异常分类：

```python
definitive = isinstance(exc, (NotConfigured, AuthError, ToolNotAllowed,
                              RemoteRejected))
rec = {..., "state": STATE_FAILED if definitive else STATE_UNKNOWN,
       "definitive": definitive, "delivery_id": delivery_id}
_settle(council, tid, notebook, delivery_id, rec)
raise
```

成功路径：

```python
applied = _settle(council, tid, notebook, delivery_id, rec)
fed = state in (STATE_SENT, STATE_READABLE) and applied
out = {..., "fed": fed, "failed": state == STATE_FAILED,
       "needs_review": (state == STATE_UNKNOWN) or (not applied),
       "applied": applied, "delivery_id": delivery_id}
if not applied:
    out["stale"] = True
    out["reason"] = "期间有更新的投递，本次结果已作废（远端可能已建，请到笔记本核对）"
```

`plan_feed()` 同步加了 `busy`：

```python
busy=(last.get("state") == STATE_PENDING),
```

### 1.5 `confirm_source`：复查也是一次「有编号的写入」

```python
delivery_id = str(rec.get("delivery_id") or "")
...
applied = _settle(council, tid, notebook, delivery_id, updated)
if not applied:
    cur = _record_get(council, tid, notebook)
    out = dict(cur)
    out.update({"applied": False, "stale": True, "probe_state": state})
    return out
```

顺带把「远端什么都没解析到」从 `STATE_SENT` 改成 `STATE_UNKNOWN`（rc12 这里会当成功）。

### 1.6 退出码集中定义

```python
EXIT_OK, EXIT_NEEDS_REVIEW, EXIT_FAILED = 0, 3, 4

def exit_code_for(out):
    if out.get("failed") or out.get("state") == STATE_FAILED:
        return EXIT_FAILED
    if out.get("stale") or out.get("needs_review") or out.get("busy"):
        return EXIT_NEEDS_REVIEW
    return EXIT_OK

def exit_code_for_record(rec):
    state = str(rec.get("state") or "")
    if state == STATE_FAILED: return EXIT_FAILED
    if state == STATE_UNKNOWN: return EXIT_NEEDS_REVIEW
    return EXIT_OK
```

## 2. `bigfish/cli.py`（18 行）

```python
-        dump(NB.feed_task(council, a.task_id, a.notebook, force=a.force))
+        out = NB.feed_task(council, a.task_id, a.notebook, force=a.force)
+        dump(out)
+        rc = NB.exit_code_for(out)   # 失败 4 / 待核对 3 / 送达或跳过 0
 ...
-        return 0
+        return rc
```

`notebook-status --refresh` 同理：`rc = NB.exit_code_for_record(rec)`。两个子命令的 `BridgeError` 分支仍是 `return 2`（连请求都没发出去的那一类）。

## 3. `bigfish/gui.py`（18 行）

`NotebookFeedDialog._on_done` 原来只有三分支，最后一个 `else` 兜底写「已发送」——只要后台线程返回了就报成功。改成按真实状态分五支：

```python
if not isinstance(out, dict):
    self.status.setText("结果不明：%r" % (out,))
elif out.get("failed"):
    self.status.setText("失败（没有发出可用资料）：" + str(out.get("reason") or ""))
elif out.get("stale"):
    self.status.setText("结果作废：" + str(out.get("reason") or ""))
elif out.get("needs_review"):
    self.status.setText("待核对（不能当作已发送）：" + str(out.get("reason") or ""))
elif out.get("fed"):
    self.status.setText("已发送：v%s · %s · 资料 %s" % (...))
else:
    self.status.setText("跳过：" + str(out.get("reason")))
```

## 4. `tests/test_v011_rc13.py`（新增 15 例 / 340 行）

三个类对应三条修复，每个类里都有一条**反面对照**（不能把修复理解反）：

| 类 | 正例 | 反面对照 |
| --- | --- | --- |
| `TestConfigFailureIsRetryable` | 配好令牌不加 `--force` 就能重试 | 网络中断仍然 `needs_review`，必须 `force` |
| `TestDeliveryIdentity` | 旧结果被丢掉、新记录留下 | 同稿双击仍然只发一次 |
| `TestNoFalseSent` | 失败/空结果都给 4/3 | 跳过与成功都是 0（不能矫枉过正） |

并发用例用的是 `threading.Event` 卡住第一条线程在 `call()` 里，主线程等到事件再发第二条 —— 顺序确定，没有 sleep。

## 5. 复现这份 Diff

```bash
cd /home/dsh/bigfish-council
git diff -- bigfish/                 # 对 rc12 tag 内容
git diff --stat
# 新文件不在 diff 里，直接读：
sed -n "1,60p" tests/test_v011_rc13.py
```
