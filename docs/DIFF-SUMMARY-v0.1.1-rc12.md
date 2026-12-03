# rc12 代码 Diff 摘要

> 版本 0.1.1-rc12　日期 2026-12-03
> 基线：rc11（提交 `bd433a2`）。本文件只列**实际改了**的地方，不列规划。

---

## 0. 规模

```
$ git diff --stat bd433a2 -- bigfish tests .github
 .github/workflows/ci.yml   |   2 +-
 bigfish/__init__.py        |   2 +-   # 版本号
 bigfish/cli.py             |  28 +++-
 bigfish/core.py            |  13 +-
 bigfish/gui.py             | 105 ++++++++-----
 bigfish/notebook_bridge.py | 375 +++++++++++++++++++++++++++++++++++--------
 bigfish/security.py        |  31 +++-
 tests/test_v011_rc11.py    | 296 +++++++++++++++++++++++++++++++++++++++++++
 8 files changed, 730 insertions(+), 122 deletions(-)
```

行数变化：`notebook_bridge.py` 532 → 763，`gui.py` 1565 → 1600，`security.py` 347 → 378，`cli.py` 302 → 327，`test_v011_rc11.py` 406 → 702。

**没有**改：`db.py` / `backup.py` / `server.py` / `locks.py` / `mcp_adapter.py` / `executor_client.py` / `state.py` / `roles.py` / `config.py`。schema **仍是 v4**，不需要迁移。

---

## 1. `bigfish/security.py` —— 前缀只有一处定义

### 1.1 新增的两张表

```python
ROLE_TOKEN_PREFIXES = {
    "executor": "bfc_ex_",
    "reviewer": "bfc_rv_",
    "admin":    "bfc_ad_",
    "mobile":   "bfc_mb_",
}
TICKET_PREFIX = "bfc_tk_"

SECRET_PREFIXES = (TICKET_PREFIX,) + tuple(sorted(set(ROLE_TOKEN_PREFIXES.values())))
# 实测：('bfc_tk_', 'bfc_ad_', 'bfc_ex_', 'bfc_mb_', 'bfc_rv_')
```

### 1.2 签发入口

```python
def token_prefix_for_role(role: str) -> str:
    """按角色给出令牌前缀。未知角色直接拒绝，不猜。"""
    try:
        return ROLE_TOKEN_PREFIXES[role]
    except KeyError:
        raise ValueError("未知角色 %r，不能签发令牌" % (role,))
```

### 1.3 正则由表生成

```python
# 改之前：手写四类，漏了 mb
# r"bfc_(?:tk_|ex_|rv_|ad_)[A-Za-z0-9_\-]{8,}"

# 改之后
_BFC_ALT = "|".join(re.escape(p[len(TOKEN_PREFIX):]) for p in SECRET_PREFIXES)
_PATTERNS = [(re.compile(r"bfc_(?:%s)[A-Za-z0-9_\-]{8,}" % _BFC_ALT), "bfc-token"), ...]
# 实测生成：bfc_(?:tk_|ad_|ex_|mb_|rv_)[A-Za-z0-9_\-]{8,}
```

为什么不是往后追加一条 `mb`：**补一项只解决这一次，合并成一张表解决这一类**。下次加角色（比如以后有 `bfc_ap_`），签发端改了、脱敏端自动跟上。

---

## 2. `bigfish/core.py` —— 去掉两处硬编码前缀

```python
# 改之前（register_executor 里）
prefix = {"executor": "bfc_ex_", "reviewer": "bfc_rv_",
          "admin": "bfc_ad_", "mobile": "bfc_mb_"}[role]

# 改之后
prefix = token_prefix_for_role(role)

# 改之前（reenable_executor 里，更糟：未知角色静默降级成执行器前缀）
prefix = {"executor": "bfc_ex_", ...}.get(role, "bfc_ex_")

# 改之后
prefix = token_prefix_for_role(role)   # 未知角色抛 ValueError
```

同时删掉模块级重复的 `TICKET_PREFIX = "bfc_tk_"`（死常量，全无引用）——留着就是第二个真相源。

---

## 3. `bigfish/notebook_bridge.py` —— 主体改动

### 3.1 正文去掉生成时间（指纹稳定）

```python
# 改之前：时间进了正文 → 进了 sha256 → 跨秒指纹不同
L.append("- 快照生成：%s · 服务 %s" % (_fmt_ts(now()), VERSION))

# 改之后：只写版本
L.append("- 快照服务版本：%s" % (VERSION,))
```

### 3.2 尾注如实说明扫了哪些类别

```python
from .security import SCRUB_KINDS, _PATTERNS
...
L.append("导出前会按项目内同一套规则扫描并替换：%s" % ("、".join(SCRUB_KINDS),))
```

改之前的尾注只写「不包含凭据」，那是一句没有范围的话；现在列出 11 个类别名，读的人知道边界在哪。

### 3.3 投递记录：从「每任务一条」到「每 (任务, 笔记本) 一条」

```python
RECORD_PREFIX = "notebook_feed:"

def _record_key(tid: str, notebook: str) -> str:
    return RECORD_PREFIX + tid + "|" + notebook

META_KEY = "notebook_feed"   # 旧格式，只读兼容
```

旧记录（`_legacy_record`）的指纹里含生成时间，所以只能判「**待核对**」，不能判「已发过」。这个判断必须诚实——宁可让用户多点一次确认，不能让他在不知情的情况下给同一本笔记本塞第二份。

### 3.4 五态状态机

```python
STATE_PENDING   = "pending"    # 已占位，请求还没回来
STATE_SENT      = "sent"       # 远端受理（PROCESSING）
STATE_READABLE  = "readable"   # 远端可读（ACTIVE）
STATE_FAILED    = "failed"     # 远端失败（FAILED）
STATE_UNKNOWN   = "unknown"    # 结果不明，需人工核对

REMOTE_STATE_LABELS = {
    "PROCESSING": "已受理（远端处理中）",
    "ACTIVE":     "可读",
    "FAILED":     "失败",
    "DELETING":   "删除中",
}
```

`STATE_SENT` 的标签特意写成「已受理（远端处理中）」而不是「处理中」：「处理中」听起来像本方还在忙，「已受理」才准确表达「东西出去了，但还不能读」。

### 3.5 原子占用

```python
def _reserve(council, tid, notebook, sha, version, chars, force=False):
    with council.db.tx() as c:        # BEGIN IMMEDIATE，进程内 + 跨进程都排队
        rec = _read_record(c, tid, notebook)
        if rec and rec.get('sha256') == sha and not force:
            return 'skip', rec
        if rec and rec.get('state') == STATE_UNKNOWN and not force:
            return 'review', rec      # 上次结果不明，不许自作主张重发
        if rec and rec.get('state') == STATE_PENDING:
            return 'review', rec      # 有人正在发
        _write_record(c, tid, notebook, {...'state': STATE_PENDING...})
    return 'ok', rec
```

关键在于**占位写在同一事务里**。原来的写法是「先查（无事务）→ 再发 → 再写记录」，两个人同时查都会读到「没发过」，然后各发一份。

### 3.6 发确认过的那串字节

```python
def feed_confirmed(council, tid, notebook, markdown,
                   version=None, transport=None, trace=True,
                   force=False, scrubbed=None):
    """发送调用方明确确认过的那串正文。不重读数据库。"""
    ...
    try:
        result = t.call('create_source', {...'content': markdown...})
    except BridgeError:
        _mark(council, tid, notebook, STATE_UNKNOWN, ...)
        raise                      # 绝不自动重发
```

`feed_task()` 退化成薄包装：

```python
def feed_task(council, tid, notebook, transport=None, force=False, trace=True):
    plan = plan_feed(council, tid, notebook, force=force)
    if not plan['should_feed']:
        return {'fed': False, ...}
    return feed_confirmed(council, tid, notebook, plan['text'],
                          version=plan['version'], transport=transport,
                          force=force, trace=trace)
```

CLI 与测试继续用 `feed_task`（行为不变）；GUI 用 `feed_confirmed`（发冻结的那串）。

### 3.7 解析改为「结构化优先」

```python
def _parse_source(result):
    sc = result.get('structuredContent')
    if isinstance(sc, dict):
        src = sc.get('source')
        if isinstance(src, dict):
            return src
        return sc
    for blk in result.get('content') or []:   # 旧形状，保留兼容
        ...
    return {}                                 # 空 → 调用方判 UNKNOWN
```

### 3.8 复查

```python
def confirm_source(council, tid, notebook, transport=None):
    """用 get_source 复查资料是否真的可读。"""
    rec = feed_status(council, tid, notebook)
    name = (rec.get('source') or {}).get('name')
    if not name:
        raise BridgeError("这条记录里没有资料名，无法复查")
    r = t.call('get_source', {'name': name})
    st = _parse_source(r).get('state')
    ...  # ACTIVE → readable, FAILED → failed, 其余保持
```

### 3.9 quota project

```python
ENV_QUOTA_PROJECT = "BFC_NOTEBOOK_QUOTA_PROJECT"

class McpTransport:
    def __init__(self, token, endpoint=None, timeout=45.0, quota_project=None):
        self.quota_project = quota_project or os.environ.get(ENV_QUOTA_PROJECT, '')

    def _post(self, ...):
        req = urllib.request.Request(...)
        req.add_header('Authorization', 'Bearer ' + self.token)
        if self.quota_project:
            req.add_header('x-goog-user-project', self.quota_project)
```

`probe_remote()` 的返回里也带上 `quota_project`（用 `getattr(t, 'quota_project', '')` 取，避免旧假 transport 崩）。

---

## 4. `bigfish/gui.py` —— 确认框重写

### 4.1 构造时冻结

```python
class NotebookFeedDialog(QDialog):
    done = Signal(object)      # 后台线程只 emit，不碰控件
    failed = Signal(str)

    def __init__(self, parent, council, tid, notebook):
        ...
        self.plan     = NB.plan_feed(council, tid, notebook)
        self.markdown = self.plan['text']          # 冻结，之后不再变
        self.preview.setPlainText(self.markdown)   # 全文，不截断
        self.force    = False
```

### 4.2 发送走冻结串

```python
def _send(self):
    def work():
        try:
            out = NB.feed_confirmed(
                self.council, self.tid, self.notebook,
                self.markdown,                     # 不是从库里重读
                version=self.plan['version'],
                scrubbed=self.plan['scrubbed'],
                force=self.force,
            )
            self.done.emit(out)
        except Exception as exc:
            self.failed.emit(str(exc))
    threading.Thread(target=work, daemon=True).start()
```

### 4.3 待核对时先问人

```python
def feed_notebook(self):
    ...
    try:
        d = NotebookFeedDialog(self, self.win.council, self.current, nb.strip())
    except NB.BridgeError as exc:
        QMessageBox.warning(self, '无法准备快照', str(exc))
        return
    if d.plan['needs_review']:
        # 上一次结果未知：不能自动重发，也不替人决定。
        ask = QMessageBox.question(
            self, '上一次投递结果未知',
            '上一次发送没有拿到明确结果，远端可能已经建了这份资料。'
            + chr(10) + '先去笔记本里核对过了、确认没有，才重发。要重发吗？',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if ask != QMessageBox.Yes:
            return
        d.force = True
    d.exec()
    if d.sent:
        self.on_pick(self.list.currentItem(), None)
```

---

## 5. `bigfish/cli.py` —— 两个开关

```python
# notebook-feed
p.add_argument("--force", action="store_true",
               help="上一次结果未知时，人工确认后重发")

# notebook-status
p.add_argument("--notebook", default=None, help="只看这一本笔记本")
p.add_argument("--refresh", action="store_true",
               help="联网复查远端是否真的可读（需 --notebook）")
```

`--refresh` 不给 `--notebook` 时报错退出码 2（实测 `错误: --refresh 必须同时给 --notebook`），不猜「大概是指哪一本」。

---

## 6. `.github/workflows/ci.yml` —— 扫描表补 mobile

```diff
-  bfc_(tk|ex|rv|ad)_[A-Za-z0-9_-]{10,}
+  bfc_(tk|ex|rv|ad|mb)_[A-Za-z0-9_-]{10,}
```

这是 CI 侧的第二道防线。产品侧的正则已经由 `SECRET_PREFIXES` 生成，但 CI 扫描是独立实现的（故意的，避免同源失效）。两处都要补。

---

## 7. 没有做的改动（以及为什么）

| 看起来该改 | 为什么没改 |
| --- | --- |
| 给读取开通道（把 Gemini 的回答拉回来） | 审计没说要做，且这会新增一条入站路径，需要单独一轮设计。当前边界仍是「只出不进」 |
| 把 `meta` 换成新表 | schema 会变，得写迁移。`meta` 存 JSON 够用，`_record_key` 一改就实现了按笔记本分键 |
| 把确认框做成「可编辑后再发」 | 会引入「用户改过的内容和库里不一致」这个新问题，而本轮的目标是消除不一致 |
| 自动清理 `STATE_UNKNOWN` 的旧记录 | 结果不明的记录是**证据**，不是垃圾。清理它等于销毁「可能已经发出去过」的痕迹 |
