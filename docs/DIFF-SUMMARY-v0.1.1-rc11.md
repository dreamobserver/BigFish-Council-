# rc11 代码 Diff 摘要

> 版本 0.1.1-rc11　日期 2026-11-30
> 口径：`git diff --stat` 只看已跟踪文件；本轮含一个全新模块和一个全新测试文件，所以另列。

---

## 0. 规模

```text
bigfish/__init__.py |   2 +-
bigfish/cli.py      |  38 ++++++++++++
bigfish/gui.py      | 129 ++++++++++++++++++++++++++++++++++++++++++++-
3 files changed, 166 insertions(+), 3 deletions(-)

新增（未跟踪）：
bigfish/notebook_bridge.py   532 行
tests/test_v011_rc11.py      406 行
```

合计：**5 个文件 / 约 +1104 行**，其中产品代码 699 行、测试 406 行。

## 1. 先看实测报文：为什么这么设计

下面全部是 2026-11-30 直接打 `notebook.googleapis.com/mcp` 得到的原文，不是二手转述。

### 1.1 initialize 必须带协议版本

```text
POST /mcp  {"jsonrpc":"2.0","id":1,"method":"initialize","params":{"clientInfo":{...}}}
← {"error":{"code":-32602,"message":"Missing protocol version for Initialize"}}

带 "protocolVersion":"2025-03-26" 或 "2025-06-18"
← 200, result.serverInfo = {"name":"StatelessServer","version":"ESF"}
        capabilities.tools.listChanged = false
```

### 1.2 tools/list 匿名可读，tools/call 必须鉴权

```text
POST tools/list  （无 Authorization）→ 200，7 个工具

POST tools/call  （无 Authorization）
← 401  {"result":{"content":[{"type":"text",
        "text":"Request is missing required authentication credential. ..."}],
        "isError":true}}

POST tools/call  （Authorization: Bearer ya29.fake…）
← 401  「...invalid authentication credentials」
```

**这两条直接决定了两件事**：① 探测可以匿名做，所以 `probe_remote()` 不强制要令牌；② 业务失败用的是 `isError` 而不是 HTTP 状态码，所以 `McpTransport.call()` 必须检查 `result.isError`。

### 1.3 真实工具集（7 个）

```text
create_notebook   req: notebook
get_notebook      req: name
list_notebooks    filter? / pageSize? / pageToken?
update_notebook   req: notebook, updateMask
create_source     req: parent, source
get_source        req: name
list_sources      req: parent, pageSize?, pageToken?
```

**没有 generate / chat / summarize 之类**。所以「让 Gemini 自动评审」这件事，官方接口这层是做不到的，本轮也没有假装做到。

### 1.4 `create_source` 的 source 结构

```text
source = {
  displayName: str,
  mimeType:    "text/plain" | "text/markdown"   # 其他值 → INVALID_ARGUMENT
  textContent: { content: str }                 # 与 webContent 二选一
  | webContent: { url: str }
}

返回态 state ∈ {STATE_UNSPECIFIED, PROCESSING, ACTIVE, FAILED, DELETING}
```

## 2. 新模块 `bigfish/notebook_bridge.py`

### 2.1 边界写在常量里，不写在文档里

```python
# bigfish/notebook_bridge.py:47-49
WRITE_TOOLS   = frozenset({"create_notebook", "create_source"})
READ_TOOLS    = frozenset({"get_notebook", "get_source", "list_sources", "list_notebooks"})
ALLOWED_TOOLS = WRITE_TOOLS | READ_TOOLS
```

`update_notebook` 与所有 `delete_*` **刻意不在里面**。理由：这个桥的职责是「加一份资料」，任何改与删都不属于它，哪怕将来 Google 加了新工具也不会被顺手调用。

### 2.2 白名单拦在发请求之前

```python
# bigfish/notebook_bridge.py:204-212
def call(self, name: str, arguments: dict) -> dict:
    if name not in ALLOWED_TOOLS:
        raise ToolNotAllowed(
            "工具 %s 不在白名单内（只允许：%s）。这个桥只新增资料，不改不删。"
            % (name, ", ".join(sorted(ALLOWED_TOOLS))))
    if not self._ready:
        self.initialize()
    res = self._post("tools/call", {"name": name, "arguments": arguments})
    if res.get("isError"):
        raise BridgeError("远端工具报错：%s" % _text_of(res))
    return res
```

注意顺序：**先查白名单，再 `initialize()`**。所以被拒绝的调用连一次网络请求都不产生——`TestToolWhitelist.test_call_rejects_tool_outside_allowlist_without_network` 就是断言 `transport.calls` 不变。

### 2.3 凭据只从环境变量/文件来

```python
def load_token() -> tuple[str, str]:
    raw = os.environ.get("BFC_NOTEBOOK_TOKEN", "").strip()
    if raw:
        return raw, "env:BFC_NOTEBOOK_TOKEN"
    path = os.environ.get("BFC_NOTEBOOK_TOKEN_FILE", "").strip()
    if path:
        p = Path(path).expanduser()
        text = p.read_text(encoding="utf-8").strip()
        if not text:
            raise NotConfigured("令牌文件 %s 是空的" % p)
        return text, "file:%s" % p
    raise NotConfigured(
        "未配置 Google 访问令牌。请把 OAuth access token 放进环境变量 "
        "BFC_NOTEBOOK_TOKEN （或 BFC_NOTEBOOK_TOKEN_FILE 指向的文件），"
        "不要写进命令行参数。")
```

**没有 argv 入口，CLI 也没有 `--token`**。命令行参数会进 shell 历史、会出现在 `ps`、会进 CI 日志。

### 2.4 出去之前先洗（复用同一套正则）

```python
from .security import _PATTERNS   # 复用同一套脱敏正则，不另立一套

def scrub_counted(text: str) -> tuple[str, int]:
    """返回 (脱敏后文本, 命中次数)。security.scrub 只回字符串，
    这里要额外知道「洗掉了几个」，好在快照里诚实标注。"""
    hits = 0
    out = text
    for pat, repl in _PATTERNS:
        out, n = pat.subn(repl, out)
        hits += n
    return out, hits
```

为什么复用 `security._PATTERNS` 而不是另写一套：两套正则一定会漂移，漂移之后就是「本地测试洗掉了、喂给 Google 的没洗掉」这种最难发现的漏洞。

### 2.5 快照结构（白名单出字段）

```text
# 大肥鱼议事厅 — 任务快照

## 元信息
- 任务：task-xxxx  v3  「标题」
- 状态：待审批
- 导出时间：2026-11-30 13:40:02

## 目标 / ## 范围 / ## 风险
## 当前 Prompt
## 版本历史（表格：版本 / 时间 / 长度 / 摘要）
## 审查与投票（GPT / GEMINI 两行，各带票与时间）
## 审查正文（每条截 4000 字）
## 人类审批

## 边界声明
这份快照由大肥鱼议事厅导出，**它不构成投票**。
投票必须由人通过 GUI / CLI / MCP 录入。
本快照已做凭据脱敏：命中 N 处，已替换为占位符。
```

字段是**白名单**出的：只读 `tasks` / `task_versions` / `reviews` / `approvals` 的展示列。**不读** `tickets`、`executors.token_hash`、幂等响应、`approvals.evidence`。

### 2.6 超长拒绝而不是截断

```python
if len(text) > limit:
    raise BridgeError(
        "快照 %d 字符，超过上限 %d。请缩短 Prompt 或提高 "
        "BFC_NOTEBOOK_MAX_CHARS。这里不做截断：被截断的上下文会让 "
        "Gemini 基于残缺证据下结论，比不喂更糟。" % (len(text), limit))
```

## 3. 幂等：同一份上下文不重复上传

```python
# 指纹 = 版本号 + 正文 sha256
key = hashlib.sha256(text.encode("utf-8")).hexdigest()
last = feed_status(council, tid)
unchanged = bool(last and last.get("notebook") == notebook
                and last.get("version") == version
                and last.get("sha256") == key)
```

`plan_feed()` 是纯函数（不联网、不写库），`feed_task()` 在 `notebook` 前缀合法、`should_feed` 为真之后才动网络。

## 4. CLI：三个子命令

```bash
python -m bigfish.cli notebook-probe                 # 只探测：服务器、协议、7 个工具、可用性
python -m bigfish.cli notebook-feed task-xxx \
       --notebook notebooks/abc123 --dry-run         # 只看快照，不联网
python -m bigfish.cli notebook-status task-xxx       # 看上次喂到哪一版
```

`--dry-run` 输出实测：

```text
任务   : task-3563e98835  v1
笔记本 : notebooks/abc123
字符数 : 580（上限 200000）
指纹   : c78a7618…
脱敏   : 0 处
可喂   : True（未变化=False）
--- 正文前 4000 字符 ---
# 大肥鱼议事厅 — 任务快照
...
```

## 5. GUI：确认框 + 后台线程

### 5.1 为什么单独一个对话框

上传是**不可撤回**的（资料进了人家的笔记本，本方没有 delete 权限——因为 delete 工具不在白名单）。所以必须先让人看见「要发什么、发多少、洗掉了几处」。

### 5.2 UI 线程零网络

```python
def _send(self):
    self.btn_send.setEnabled(False)
    self.status.setText("正在检查接口…")
    # 联网全部放后台线程：走代理时一次探测 + 一次上传可能二十秒，
    # 卡在 UI 线程里整个窗口会假死（rc11 明确不许这么写）。
    def work():
        ...
        info = NB.probe_remote(timeout=15.0)
        if not info["usable"]:
            self.status.setText(
                "远端缺少建资料所需工具：" + ", ".join(info["missing_write_tools"]) +
                "。接口变了就该停下来看，不能猜着发。")
            ...
            return
        out = NB.feed_task(self.council, self.task_id, self.notebook)
        ...
    threading.Thread(target=work, daemon=True).start()
```

`probe_remote()` 放在上传之前而不是之后：先确认远端还有 `create_source`，再发正文。远端接口如果哪天变了，宁可停在「工具缺失」，也不要盲发一份二进制正文过去。

## 6. 新增测试 `tests/test_v011_rc11.py`（406 行 / 25 项）

类结构：

```text
FakeTransport             记录 calls / sent，按真实形状回包
Base                      临时库 + Council + 一条任务
TestToolWhitelist     4
TestScrubbing         3
TestNoSideEffects     2
TestIdempotentFeed    4
TestCredentialHandling 4
TestLimits            3
TestProbe             2
TestGuiFeedDialog     3（真 MainWindow + 真 QDialog）
```

## 7. 影响面

| 面 | 影响 |
| --- | --- |
| 既有测试 | 零。367 项未改一行 |
| 数据库 schema | **不变（仍为 4）**。状态存在已有的 `meta` 表里，无需迁移 |
| API / MCP 工具集 | 不变。仍是 5 个执行器工具，没有新增 MCP 工具 |
| 未配令牌时的行为 | 完全不变：CLI 报 `NotConfigured` 退 2，GUI 弹出可读的失败提示，**不发任何网络请求** |
| 依赖 | **零新增**。只用标准库 `urllib` / `hashlib` / `json` |

## 8. 复现这份 Diff

```bash
cd /home/dsh/bigfish-council
git diff --stat                        # 已跟踪文件
git status --porcelain                 # 两个未跟踪新文件
# 单跑新测试
LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen \
  .venv/bin/python -m unittest tests.test_v011_rc11
```

