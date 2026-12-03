## v0.1.1-rc13 — 2026-12-03　Notebook 外发「失败之后」的三条（不加功能）

审计出处：用户对 rc12 的判定（m16504）——主流程可继续用，Notebook 外发不签收，问题集中在**投递失败之后**。本轮只补这三条，补完不加功能。

### RC13-01「配置失败把人卡死」（严重）

- rc12 `feed_confirmed()` 的顺序是**先占位、再读令牌**。没配令牌时一个字节都没发出去，库里却留下 `state=pending`，之后 `plan_feed()` 判 `needs_review`，普通发送被拦，只能 `--force`。
- 令牌读取提到 `_reserve()` **之前**；`NotConfigured` / `AuthError` / `ToolNotAllowed` / `RemoteRejected` 记 `STATE_FAILED` + `definitive=True`（确定没建出东西，可直接重试）；5xx / 连接中断 / 解析失败仍记 `STATE_UNKNOWN`（可能已发出，必须人工核对）。
- 理由：误报会消耗掉警告的价值。人一旦习惯「反正加 `--force`」，真正的「可能已发出」就挡不住了。

### RC13-02「每次投递一个独立编号」（严重）

- rc12 的去重键是 `(任务, 笔记本)` + 正文指纹，只挡「同稿双击」。同任务的两个**不同稿**可以同时在途，各建一份资料；晚到的旧结果还会覆盖新记录。
- 新增 `DELIVERY_PREFIX = "dl-"`，`_reserve()` 返回 `(verdict, 旧记录, delivery_id)`；**只要存在 `pending` 记录就返回 `review`（不管同不同稿）**。
- 新增 `_settle(council, tid, notebook, delivery_id, rec)`，编号不匹配直接 `return False`（旧 `_finish` 删除）。`feed_confirmed` 里 `fed = state in (SENT, READABLE) and applied`；被顶掉时返回 `stale=True` + 一句「期间有更新的投递，本次结果已作废」。
- `confirm_source()`（`notebook-status --refresh`）同样只写自己那一次；复查期间有新投递占了位就丢弃结果并标 `stale`。
- 旧记录（无 `delivery_id`）传进来空串，`if delivery_id` 为假 → 照旧写回，老数据不被锁死。

### RC13-03「失败别显示已发送」（一般）

- 新增 `RemoteRejected(BridgeError)`：HTTP 4xx（除 401/403）、JSON-RPC `error`、`tools/call` 的 `isError:true`。这类是「请求到了但远端拒绝，什么都没建出来」。
- 空响应 / 没拿到资料名 → `STATE_UNKNOWN`（rc12 这里算成功）。
- GUI `_on_done` 原来有 `else: 已发送` 兜底分支，改成五分支：失败 / 作废 / 待核对 / 已发送 / 跳过，兜底「结果不明」。
- CLI 新增退出码：`EXIT_OK=0`、`EXIT_NEEDS_REVIEW=3`、`EXIT_FAILED=4`；`notebook-feed` 与 `notebook-status --refresh` 都按实际状态返回，不再一律 0。

### 验证

- 平台 A（Debian 12 / Python 3.11.2）：`Ran 430 tests in 172.860s` + `OK (skipped=1)`，退出码 0。测试 415 → 430（新增 15），rc12 的用例一条未删、未放宽。
- `pyflakes bigfish/ tools/ tests/` 零输出；`py_compile` 三个改动文件通过。
- 新增 `tests/test_v011_rc13.py` 15 例，三组各带一条反面对照（网络中断仍需 `--force`、同稿仍只发一次、跳过仍退出 0）。
- 平台 B 已补齐：真机（Windows 11 / Py 3.13.11）`Ran 430 tests in 193.342s` + `OK (skipped=1)`，同机 selfcheck 16/16、gui_smoke 9/9；CI run `47168278882` 五 job 全 success，Windows py3.11 `198.791s`、py3.13 `213.216s`，均 `OK (skipped=1)`。

### 仍未做

- **真实 Google 令牌下的端到端投递**（连续第二轮缺口）。验收三条：远端变成可读 / 正文与预览一致 / 再发同稿不会多一份。
- GUI 真窗口人工验收；exe 打包。（平台 B 真机与 CI 双平台已在本轮补齐，见上）

## v0.1.1-rc12 — 2026-12-03　rc11 外发通道第二轮硬化（GPT 审计五条）

审计出处：`docs/AUDIT-CODEX-rc11-Gemini-Notebook.md`（审计对象提交 `6523422c`，发布 v0.1.1-rc11）。五条意见全部按原文修，没有一条被降级或跳过。

### AUDIT-RC11-01「确认后可能发送另一份内容」（严重）

- 确认框原来只展示前 3000 字符，发送时调 `feed_task()` 按任务 ID **重新读库**。t0 看到 A，t1 任务被改，t2 点发送，t3 发出去的是 B。
- `NotebookFeedDialog` 构造时把正文冻结进 `self.markdown`，发送改走新增的 `NB.feed_confirmed(council, tid, notebook, markdown, ...)`——这个函数**只发传进来的字符串**，不读库。
- 预览改为全文（`setPlainText(self.markdown)`），不再 `[:3000]`。要发更新版就关掉重开、重新看一遍。
- 后台线程原来直接改 Qt 控件，改成 `progress = Signal(str)` / `done` / `failed`，线程只 emit。

### AUDIT-RC11-02「脱敏缺 mobile 令牌类别」（严重）

- 签发端有 `bfc_mb_`，`security._PATTERNS` 只列了 `tk_/ex_/rv_/ad_` 四类 → 移动端令牌会**原样发到 Google**。
- 新增 `ROLE_TOKEN_PREFIXES` + `TICKET_PREFIX` → `SECRET_PREFIXES`，再加 `token_prefix_for_role()`。**签发与脱敏共用这一张表**。
- 脱敏正则改为**由表生成**（`_BFC_ALT`），不再手写。`core.py` 两处硬编码前缀字典（含 `reenable_executor` 里会静默降级成 `bfc_ex_` 的 `.get`）全部换成 `token_prefix_for_role()`。
- 快照尾注从「不包含凭据」改成列出实际扫描的 11 类（`SCRUB_KINDS`）。
- CI 的凭据扫描正则同步补 `mb`（独立实现，故意的第二道防线）。

### AUDIT-RC11-03「跨秒重试重复上传」（一般）

- 快照头部原写 `- 快照生成：<时间戳>`，时间进正文就进 SHA-256 → 跨秒指纹不同 → 重复建资料。改成 `- 快照服务版本：%s`。
- 投递记录从「每任务一条」改「每 (任务,笔记本) 一条」：`RECORD_PREFIX = "notebook_feed:"` + `_record_key(tid, notebook)`。旧 `notebook_feed` 键保留只读兼容，且只能判「待核对」（旧指纹含时间，不可比）。
- 新增 `_reserve()`：在 `with council.db.tx()`（BEGIN IMMEDIATE）内查记录 + 写 `pending` 占位，**占位与判断同一事务**。原来的「先查（无事务）→ 发 → 写」会让两个人各发一份。

### AUDIT-RC11-04「已上传 ≠ 可读」（一般）

- `_parse_source()` 改为优先读官方 `structuredContent`，退回 `content` 文本块，都没有返回 `{}`（调用方判 `unknown`，不当成功）。
- 新增五态：`STATE_PENDING / SENT / READABLE / FAILED / UNKNOWN`。`PROCESSING` 记 `sent`（标签「已受理（远端处理中）」），`ACTIVE` 记 `readable`。
- 新增 `confirm_source()`：用 `get_source` 复查，能把 `sent` 升到 `readable`；没有资料名时报错而不是猜。
- 网络异常 → 记 `unknown` → **原样抛出**，绝不自动重发。人工确认后可 `--force` 或界面点「是」。

### AUDIT-RC11-05「缺 x-goog-user-project」（一般）

- `McpTransport` 新增 `quota_project` 参数，回落读 `BFC_NOTEBOOK_QUOTA_PROJECT`；`_post()` 按需加头。
- `probe_remote()` 返回里带上 `quota_project`（用 `getattr` 取，避免旧假 transport 崩）。

### CLI

- `notebook-feed --force`：上次结果未知时人工确认后重发。
- `notebook-status --notebook` / `--refresh`：按笔记本查记录、联网复查是否真可读。`--refresh` 缺 `--notebook` 时报错退出码 2。

### 验证

- 平台 A（Debian 12 / Python 3.11.2）：`Ran 415 tests in 162.904s` + `OK (skipped=1)`，退出码 0。`selfcheck` 16/16、`gui_smoke` 9/9、`pyflakes` 零输出。
- 测试 392 → **415**（新增 23 项：确认稿冻结 3 / 线程守卫 2 / 指纹稳定 4 / 令牌类别 5 / quota 头 3 / 投递状态 6）。v0.1.0 的 21 项原样在位，无删除、无跳过、无放宽断言。
- 有一条**反证用例** `test_repository_path_would_have_picked_up_the_change`：主动证明走老路径确实会带上改动，说明冻结不是过度设计。
- schema **未变**（仍 v4），不需要迁移。

### 仍未做

- **真实 Google 令牌下的端到端投递**：本机无 Google 凭据，一次都没真发过。所有「发得出去」的判断来自假 transport。
- GUI 真窗口人工验收、exe 打包。（平台 B 两条证据都已跑通：CI run `47152213015` py3.11 `Ran 415 tests in 206.063s`、py3.13 `197.241s`；本人 Windows 11 真机 `Ran 415 tests in 190.257s`，均 `OK (skipped=1)`，selfcheck 16/16、gui_smoke 9/9）

# CHANGELOG

本文件只记「对使用者有意义」的变更。每条都能在 `docs/` 里找到证据。

---

# CHANGELOG

本文件只记「对使用者有意义」的变更。每条都能在 `docs/` 里找到证据。

---

## v0.1.1-rc11 — 2026-11-30　Gemini Notebook 单向喂料

**主题：让哈基米看到完整上下文，但票仍然只能由人投。**

rc1–rc10 的数据流全是向内的（人 → 议事厅 → 执行器）。rc11 第一次有了主动**向外**发送的能力，所以本轮的重点不是「怎么发」，而是「发什么、发到哪里、发完会不会反过来影响决策」。

### 先说清楚边界

Google 在 2026 年开放的 Gemini Notebook MCP（`notebook.googleapis.com/mcp`）提供 7 个工具：`create_notebook` / `get_notebook` / `list_notebooks` / `update_notebook` / `create_source` / `get_source` / `list_sources`。

**没有**任何「让模型生成回答」的工具。所以官方接口这层做不出自动评审，rc11 也不假装做到。能做的是把任务快照推成一份资料，让用户在 Gemini 网页端直接读到，再把意见人肉搬回来。

### 新增 `bigfish/notebook_bridge.py`（532 行）

- **工具白名单是硬编码常量**：`WRITE_TOOLS = {create_notebook, create_source}`，`READ_TOOLS` 四个只用于自检。`update_notebook` 与所有 `delete_*` 刻意不存在——这个桥的职责是「加一份资料」，改与删不属于它。`call()` 先查白名单再发请求，越界调用连一次网络都不产生。
- **脱敏复用同一套正则**：`scrub_counted()` 直接 `from .security import _PATTERNS`，不另立一套。两套正则一定会漂移，漂移之后就是「本地洗掉了、发出去的没洗掉」。快照里诚实标注「命中 N 处已替换」。
- **快照字段白名单**：只取 `tasks` / `task_versions` / `reviews` / `approvals` 的展示列，`tickets`、`executors.token_hash`、幂等响应、`approvals.evidence` 一概不读。
- **超长拒绝而不是截断**：被截断的上下文会让 Gemini 基于残缺证据下结论，比不喂更糟。
- **幂等**：以 `(version, text sha256)` 为指纹存 `meta`，同版本同笔记本直接 `{fed: false}` 且不联网。
- **凭据只从 `BFC_NOTEBOOK_TOKEN` / `BFC_NOTEBOOK_TOKEN_FILE` 读**，没有 `--token` 参数（命令行会进 shell 历史与 `ps`）。

### CLI（21 → 24 个子命令）

```bash
python -m bigfish.cli notebook-probe                    # 匿名探测：服务器/协议/工具集/可用性
python -m bigfish.cli notebook-feed task-xxx \
       --notebook notebooks/abc123 --dry-run            # 只看快照，不联网
python -m bigfish.cli notebook-status task-xxx          # 上次喂到哪一版
```

`--dry-run` 输出实测：`字符数 509（上限 200000）`、`指纹 e0952e42…`、`脱敏 0 处`、`should_feed true`。

### GUI

任务页新增「喂给 Gemini」按钮 → 输入笔记本名 → 确认对话框显示字符数/指纹/脱敏命中数/正文预览 → 发送。**探测与上传全在后台线程**，UI 线程零网络（一次 15 秒的 TLS 握手会让窗口假死）。

### 实测的 Google MCP 事实（不是转述）

| 项 | 结果 |
| --- | --- |
| `initialize` 不带 `protocolVersion` | `-32602 Missing protocol version for Initialize` |
| `initialize` 带 `2025-03-26` 或 `2025-06-18` | 均接受并原样回显；`serverInfo = StatelessServer / ESF` |
| `tools/list` 无凭据 | **HTTP 200**，返回 7 个工具 |
| `tools/call` 无凭据 | **HTTP 401** + `isError: true` |
| `GET /v1beta1/notebooks` | 404（不存在 v1beta1） |

### 验证

- 平台 A（Debian 12 / Python 3.11.2）：**`Ran 392 tests in 191.830s` + `OK (skipped=1)`，退出码 0**（367 + 25）。
- `pyflakes bigfish tools tests` 零输出；`selfcheck` 16/16；`gui_smoke` 9/9。
- **三次破坏性反向验证**：拆掉脱敏 → `FAILED (failures=1)`；拆掉白名单 → `FAILED (errors=1)`；拆掉幂等 → `FAILED (failures=1)`；还原后 25 项全绿。
- 平台 B（CI）：run `46438793890`（head `13cca05c`）五个 job 全 success，`windows-latest` py3.11 `Ran 392 tests in 205.635s`、py3.13 `Ran 392 tests in 193.232s`，均 `OK (skipped=1)`，两个 job 随后 `selfcheck` 16/16、`gui_smoke` 9/9。
- 平台 B（本人 Windows 11 真机）：Windows 11 `10.0.26200` / Python 3.13.11 / SQLite 3.51.0 → `Ran 392 tests in 213.753s` + `OK (skipped=1)`，退出码 0；同机 `selfcheck` 16/16、`gui_smoke` 9/9。

### schema

**未变，仍为 4。** 「喂到哪一版」存在已有的 `meta` 表里（key = `notebook_feed:<task_id>`），没有 DDL，降级到 rc10 时 rc10 只是不认识这个 key，不会报错。

### 仍未做（明确缺口）

- **真实令牌下的端到端喂料没跑过**：本机 `/data/.credentials.yaml` 与进程环境里没有任何 Google 令牌。
- Gemini 网页端实际读到资料并给出评审意见：依赖上一条。
- 从 Gemini 回读评审意见自动落库：**刻意不做**——官方没有生成工具，回读靠人；自动落库等于让外部文本变成票。
- GUI 真窗口验收、exe 打包、rc10/rc11 上的跨设备 MCP 闭环、公司机（Py 3.14.6）复跑。

---
## v0.1.1-rc10 — 2026-11-29　GPT 审计三条 + 两处去重

**主题：三个「看起来能用、实际上已经在骗人」的现场。**
前两个会让人误以为系统做了 A 实际做了 B，第三个会让页面说「没有待办」而数据库里明明有。

### RC10-P0-1：旧页面能给新版本投批准票

打开 v1 → 任务被 `update_prompt` 推到 v2 → 从旧页面点「通过」，票记进了 v2。
页面随后报错，但票已经落库——等于给一个从没被审过的版本算了通过票。

根因是 `add_review()` 的 `version` 参数从来没人传，服务端只能按「当前最新版本」落票；
而「读版本」和「写票」之间隔着一次 `update_prompt` 就漂了。

修法两层：服务端在同一事务内比对 `version` 与 `current_version`（`allow_stale=True` 才放行补录），
GUI 把页面加载时的版本号随票提交，被拒后自动刷新页面。
顺带修掉 `_stash_draft()` 按三元组解包两元组 `_loaded` 的老 bug（页面首次真正加载就 `ValueError`）。

### RC10-P0-2：恢复失败后服务误报可用

两个中间态会被当成成功：连接已关闭但维护态被解除；写者租约没抢回来却返回 `restored=True`。
根因是 `finally` 里 `db.resume_lease()` 包在 `try/except: pass` 里把失败吞掉，随后无条件退维护。

改成：成功返回前检查 `db.is_open`；`finally` 里租约抢不回来就 `keep_maintenance=True`，
如果已经走到成功返回就把「成功」升级成 `RestoreError`；抢回来后回填真实状态。
`/health` 增加 `db_open` / `lease` 字段，不健康时报 `degraded`（维护态仍优先）。

### RC10-P0-3：审批页漏掉真实待办

`ApprovalPage.refresh()` 用 `list_tasks()`（默认 `limit=200`）取全量再内存过滤，
201 条草稿把那条待审批挤出窗口，页面显示「暂无待办」。改成交给 SQL 的 `statuses` 过滤。

### 两处去重

- 监控页切入时刷新两次 → 删掉 `goto()` 里 monitor 的第二次 `page.refresh()`。
- 状态轮询跑 6 条 SQL → REST 与 MCP 都改走 `get_task_status_row()`（1 条 SQL），所有权判定保留。（探针实测：`get_task` 是 one=3 + query=3，`get_task_status_row` 是 one=1 + query=0。）

### RC10-FIX-1：恢复失败后仍占着写者租约（CI 抓出来的）

推到 CI 之后 windows-latest 两个 job 同时失败，失败点在 `tearDown` 而不是断言：

```text
PermissionError: [WinError 32] The process cannot access the file because
it is being used by another process: ...\council.db.access.lock
```

两处叠加：`Database.close()` 第一行「已关闭就 return」，连租约释放一起跳过；`restore_bundle()` 的 `finally` 无条件 `resume_lease()`，即使库根本没能重开。于是恢复失败后连接关着、租约却被抢回来，再没人放得掉。

POSIX 上 `flock` 跟进程走，删目录也不检查；Windows 上 `msvcrt` 的槽位锁是实打实的文件占用，`shutil.rmtree` 当场报 32。**这就是「只在 Linux 跑通」会漏掉的那类缺陷。**

改法：`close()` 先放租约、再看连接是否已关（已关就只补释放）；`finally` 里库没打开时不再抢租约，直接判 `'数据库连接未打开'` 并保留维护态。

新增 2 项测试（失败后不占租约 / `close` 必放租约），已反向验证：撤掉修复这两条当场变红。
### 验证

- 新增 `tests/test_v011_rc10.py` **21 项**（旧页面投票 6 / 真窗口 1 / 恢复失败态 8 / 审批页 3 / 去重 3）。
- 全量 **Ran 367 tests / OK (skipped=1)**，退出码 0。
- **本人 Windows 11 真机**（`10.0.26200` / Python 3.13.11 / SQLite 3.51.0）：`Ran 367 tests in 172.637s` + `OK (skipped=1)`，退出码 0；同机 `selfcheck` 16/16、`gui_smoke` 9/9。
- **CI（run `46249672292`）五个 job 全 success**：`windows-latest` py3.11 `Ran 367 tests in 180.301s`、py3.13 `Ran 367 tests in 189.795s`，均 `OK (skipped=1)`；两档随后 selfcheck 16/16、gui_smoke 9/9。
- 第一轮 CI（run `46245819844`）两个 Windows job 各挂 1 项，那正是 RC10-FIX-1，见上。
- 第三次 CI（run `46252774564`，head `b409242e`）windows py3.11 又挂 1 项：`test_old_style_starves`。**不是产品缺陷**——这条反例测试的前提「201 条草稿比待审批新」靠的是 `time.time()`，而 Windows 的时钟粒度约 15.6ms，202 条任务常落在同一个 tick，排序退化成随机次键 `id DESC`。修法是把夹具的时间戳用 `UPDATE tasks SET updated_at=?` 写死（断言一个字没放松），改完本机连跑 5 次稳定通过、全量仍 367 全绿。
  第四次 CI（run `46255197567`）五个 job 全绿：windows py3.11 `Ran 367 tests in 189.543s`、py3.13 `186.512s`，均 `OK (skipped=1)`。
- schema 未变（仍 v4），无迁移。

### 仍未做

- 公司笔记本（Py 3.14.6）真机复跑 367 项。
- 公司机上那台真机自 rc8 起 Tailscale 一直离线，本轮未复跑。
- GUI 真窗口人工验收、exe 打包、跨设备 MCP 闭环在 rc10 上重跑。

---
## v0.1.1-rc9 — 2026-11-26　第四轮外部审计收口（MCP 传输层换官方 SDK + 两条失败开放）

**主题：把「自己写协议、自己测自己」这条路堵掉，并把两条「认不出就放行」的路径改成失败关闭。**

起点是 Codex 在仓库里提交的 `docs/AUDIT-CODEX-v0.1.1-rc8.md`（六条）。逐条复核：**四条属实、一条口径提醒、一条属实但无法补救**。

### AUDIT-RC8-01：MCP 传输层重复造轮子（高）

`requirements.txt` 声明了 `mcp` 依赖，但全仓 `grep -rn "import mcp"` **零命中**——因为 `/mcp` 那 300 多行 JSON-RPC 是手写的。
新增 `bigfish/mcp_adapter.py`（532 行），用官方 `StreamableHTTPSessionManager` 承载传输层；
`tool_specs()` / `dispatch_tool()` 仍是唯一业务入口（工具白名单、权限表、审计、字段上限、维护期 503 全部保留）。
`bigfish/server.py` 从 630 行降到 393 行，`/mcp` 只剩两行 `Route` 挂载。

**为什么用 `Route` 不用 `Mount`**：`Mount("/mcp")` 对精确路径 `/mcp` 只给 PARTIAL 匹配，
Starlette 的 `redirect_slashes` 会先回 307，官方客户端不跟。`Route` 的 endpoint 传**类实例**时按 ASGI 调用（函数才会被包成 request-response）。

### AUDIT-RC8-02：未知 reviewer model 失败开放（高）

`role_for_db_row()` 在 `model` 认不出时按名字猜，名字里没 `gpt` 就 `m = "gemini"` → 默认给 `REVIEWER_GEMINI`。
等于「手工改一行 SQL 写成 `model='claude'` = 拿到审查权限」。改成失败关闭：认不出映射到零权限哨兵 `DENIED_ROLE`。

### R9-01：注册入口与解析入口判定不同源（高）

`register_executor()` 用的是另一套推断（还是默认 gemini），跟 `role_for_db_row()` 不一致——一个拒绝、一个放行。
改成同一套 `has_gpt`/`has_gem` 判定：只有能唯一判定才推断，两可或都不含则**拒绝注册**并要求显式 `model=gpt|gemini`。

### R9-02：MCP 鉴权失败返回 200 让官方客户端挂死（高）

**这条是「换 SDK 顺手写了个真客户端测试」照出来的**，自己再怎么测服务端也发现不了：
官方客户端收到 `200 + {jsonrpc, id: null, error}` 时，`JSONRPCMessage.model_validate_json` 报 9 条 pydantic 校验错（`id` 不能为 null），
然后**既不抛异常也不退出，挂住 3 分钟**。MCP 规范要求凭据无效回 401。已改。

### R9-03 / R9-04：会话管理器与维护期

- `StreamableHTTPSessionManager.run()` 一个实例只能进一次，二次调用抛 `RuntimeError`。改成每请求新建；
  `stateless_http=True` 本就不存会话，不损失能力，顺带也不需要 app lifespan（`TestClient` 不进 `with` 也能用）。
- 恢复期间 DB 处于维护模式，新 MCP 请求应该立刻 503，而不是排队等锁超时。在 `McpAsgi` 入口前置判 `maintenance_reason`。

### 协议版本从「硬编码」变「协商」

旧手写版把 `2025-03-26` 当返回值写死。SDK 的行为是客户端要什么版本、在 `SUPPORTED_PROTOCOL_VERSIONS`
（`2024-11-05 / 2025-03-26 / 2025-06-18 / 2025-11-25`）内就原样回什么。
因此 `test_initialize_negotiates_protocol` 改成双断言：官方客户端拿到的版本必须在支持列表内，
且手工指名 `2025-03-26` 的请求必须原样回显。**语义更严，不是放松。**

### 验证

- 平台 A：`Ran 346 tests in 176.103s` / `OK (skipped=1)` / 退出码 0。
- `tools/selfcheck.py` 16/16（含改后的 401 断言）；`tools/gui_smoke.py` 9/9；`tools/e2e_loopback.py` 22/22。
- `pyflakes bigfish tools tests` 零输出；`compileall` 通过。
- **平台 B（CI）**：run `46184937497` 五个 job 全 success，`windows-latest` 上 py3.11
  `Ran 346 tests in 190.663s`、py3.13 `Ran 346 tests in 183.846s`，均 `OK (skipped=1)`；
  两个 job 随后 `selfcheck` 16/16、`gui_smoke` 9/9。此前 run `45812528363` 跑的是 345 项那一版
  （178.800s / 198.766s），也全绿。9 项真 socket 测试在 Windows 上过了
  ——那一类要在 Windows 上起真 uvicorn 进程并释放端口，是最容易挂的。
- **平台 B（真机）**：本人 Windows 11 / Py 3.13.11 上 `Ran 346 tests in 176.258s` + `OK (skipped=1)`，
  同机 `selfcheck` 16/16、`gui_smoke` 9/9。这台机器的系统代理（`127.0.0.1:7890`）第一次让 8 项
  socket 测试全红，根因是 httpx 不认 WinINET 的 `ProxyOverride`，已用 `trust_env=False` 修掉。
- 第一次推（run `45811796405`）挂的是「边界自检」：测试里那个假票据字面量（`bfc_` 与 `ex_` 拼出来的串）
  正好匹配仓库自带的「禁止凭据形态入库」正则。**扫描规则没错，改的是测试**（拆成三段拼接）。


测试 322 → **346**（新增 24 项：`test_v011_rc9.py` 15 + `test_v011_rc9_socket.py` 9）。v0.1.0 的 21 项原样在位。

**schema 未变（仍 v4）**，数据库不需要迁移，回滚也不需要降级。

### 仍未做

- GUI 真窗口人工验收、exe 打包——都还是空的。
- 跨设备 MCP 闭环**已经不是空的**：2026-11-29 经 Tailscale Serve 从 VPS 打通到家用 Windows 11，三条闭环（只读 6/6、claim+heartbeat 9/9、claim→cancel→确认→submit(cancelled)、以及 DSH 原生 MCP 工具调用）全绿，记录在 `docs/CROSS-HOST-MCP-LOOP-rc9.md`。
- `AUDIT-RC8-03`（rc8 tag 落在无父提交上）：历史提交补救不了，rc9 起改在真实线性历史上打 tag。
- `AUDIT-RC8-04`（移动端口径）：核对后确认 `docs/ARCHITECTURE-FUTURE.md:889` 已写「apk — 未实现」，
  README/CHANGELOG 也没有夸大说法，**只补了一句口径**，没改代码。

---

## v0.1.1-rc8 — 2026-11-23　第六轮硬化（R7-01 / R7-02 + CI 实测的 R8-01～R8-03）

**主题：把「未知角色 = 执行器」这条提权路径彻底关掉，并把 Windows 上一直靠运气过的那几处按真机证据修好。**

起点是 GPT 复核 rc7 后给出的 5 条未闭合项。逐条复核**全部成立**，其中两条是 P1：

- **R7-01（P1）Windows 同进程句柄泄漏。** `bigfish/locks.py` 的 `_acquire_windows` 里，「查 `_LOCAL` 表」在 `_LOCAL_LOCK` 内，「抢槽位」在锁外，最后再进锁写表。两个线程同时看到空表 → 各开一个文件句柄、各抢一个槽位 → 后者覆盖 `_LOCAL[key]`；先完成者 release 时 `held[0] is not fh` 直接 return，句柄与槽位双双泄漏。`SLOTS = 64`，攒够 64 次之后所有新的 `Database()` 都抛 `LeaseError`，用户看到的是「数据库正在被恢复」这种误导性错误。改法是把整段压进同一把 `_ACQUIRE_LOCK`，并在 `except BaseException` 里关掉自己开的句柄。`release()` 也用同一把锁，否则 acquire/release 交错会共享到即将关闭的句柄。
- **R7-02（P1）未知角色提权。** `role_for_db_row()` 末尾 `return EXECUTOR_DSH`，配合 `server.py` 里两处 `or R.EXECUTOR_DSH`，等于「手工改一行 SQL，或者旧版本留下的 `role='mobile'` 行（rc6 之前没登记这个角色）= 拿到 task.claim / run.submit」。改成失败关闭：新增零权限哨兵 `DENIED_ROLE`，认不出就映射到它，`authenticate()` / `authenticate_any()` 直接抛 `CouncilError` 并写一条 `auth.denied_unknown_role` 审计（只记身份 id，不记令牌）。

另外四条：**R8-01** Windows 上 `icacls` 输出的解码失败会让密钥 ACL 校验静默失效（改 `run_capture()` + 多编码兜底）；**R8-02** 英文版 Windows / CI runner 的 cp1252 控制台下 `tools/selfcheck.py` 印第一行中文就 `UnicodeEncodeError` 整进程退出（新增 `bigfish/console.py`）；**R8-03** Windows `time.time()` 15.6ms 粒度让一条续租测试假红；**CI-01/02** 三处子进程编码与启动窗口写死。

### CI 暴露了什么

第一次推 GitHub Actions（run `45170828326`），Windows 两个 job 都红。但日志里最值钱的一句是 **`Ran 318 tests in 181.158s`** —— Windows 上 318 项**全跑完了**，只挂 1 项。从 rc7 一直背着的「Windows 跑不了全量」到此可以改成「能跑完，只是还有两个平台专属的坑」。

两处失败都不是安全逻辑：

1. `test_heartbeat_lease_is_in_the_future`：`1795435663.622005 not greater than 1795435663.622005`。Windows 时钟粒度导致两次取值相同，测试假设错了。
2. py3.13 那个 job 挂在 `Self check`：`print("健康检查")` → `UnicodeEncodeError: 'charmap' codec`。这是**产品缺陷**，任何人用英文版 Windows 跑自检都会在第一次输出时崩掉。

### 验证

- 平台 A：`Ran 322 tests in 148.492s` / `OK (skipped=1)` / `UT_RC=0`。
- `pyflakes bigfish tools tests` 零输出；`compileall` 通过。
- `tools/selfcheck.py` 16/16（**含 `PYTHONIOENCODING=cp1252` 复跑**，这条是本版新增的验证姿势）。
- `tools/gui_smoke.py` 9/9（offscreen）。
- 脱敏副本（推到 GitHub 的那份）单独复跑，确认「本地能跑、公开的也能跑」。

测试 295 → **322**（新增 27 项：并发句柄 2 / 未知角色 7 / 子进程编码 2 / Windows ACL 匹配 6 / 控制台解码 6 / 控制台编码兜底 4）。v0.1.0 的 21 项原样在位。

**schema 未变（仍 v4）**，数据库不需要迁移，回滚也不需要降级。

### 仍未做

公司机（Windows 11 / Python 3.14.6）真机复跑 322 项、GUI 真窗口验收、跨设备 MCP 闭环重跑、exe 打包。rc8 是发布候选，不是生产版。

---

## v0.1.1-rc7 — 2026-11-20　第五轮审计（Codex / GPT）BFC-01～BFC-08 收口

**主题：把「审计指出的工程缺口」逐条落到代码与回归测试上，并补上手机的只读角色。**

Codex 在仓库 `main` 上提交了 `docs/AUDIT-CODEX-v0.1.1-rc6.md`（commit `f5e955930c`，八条意见）。
本版逐条复核，**全部确认成立**，然后逐条修。schema 未变（仍 v4），库不需要迁移；
测试 265 → **295**（v0.1.0 的 21 项原样在位，无删除、无放宽断言）。

### 八条意见与处理

- **BFC-01（高）Windows 恢复 TOCTOU。** 旧 `bigfish/locks.py` 是「每 pid 一个租约文件」+ 恢复前扫描
  `_probe_other_writers()`，再锁另一把 `council.db.access.lock`——两把不是同一个内核对象，
  扫描返回后新 `Database` 仍能在新文件上建锁，互斥失效。**整文件重写**为一个内核对象：
  POSIX 写者 `flock(LOCK_SH)`、恢复 `flock(LOCK_EX)`；Windows 用 64 槽位模型
  （`msvcrt.locking(LK_NBLCK, 1)` 占 1 字节，恢复一次锁 `[0,64)`），同进程多实例靠
  `_LOCAL` 共享句柄 + 引用计数。**没有「检查→上锁」窗口**，不再存在可插队的瞬间。
  *踩坑记录*：第一版 `release()` 会在没人用时 unlink 租约文件，结果新实例在新 inode 上加锁、
  老实例锁着旧 inode，`test_second_database_on_same_file_blocks_restore` 直接失败。已彻底删掉删除逻辑。
- **BFC-02（高）MCP 无字段级 maxLength。** REST 侧 Pydantic 早有 `max_length`，MCP 的
  `tool_specs()` 只声明 `"type": "string"`。改后 `_validate_args()` 校验 `maxLength`，
  并给 5 处自由文本（`heartbeat.detail`、`submit_result` 的 `log/diff/tests/note`）补上
  `MAX_TEXT_FIELD`（4 MiB，env `BFC_MAX_TEXT_FIELD`）。超限走 `isError: true`，且不留半条 artifact。
- **BFC-03（高）create_app() 可绕过监听闸门。** `uvicorn.run(create_app(...), host="0.0.0.0")`
  原本能整条绕过 `check_bind_host()`。改后两层：新增 `create_production_app()`
  （启动前过闸门，serve/GUI/CLI 全切过去）+ `LoopbackGuardMiddleware`
  （**每根连接**再判 `scope["client"]` 与 `scope["server"]`，任一非回环即 403）。
  这样就算有人硬绑全网卡，外部也拿不到数据。`create_app()` 保留给测试与进程内挂载。
- **BFC-04（中）审计 manifest 布尔声明过强。** `contains_plaintext_credentials: False` 与
  `credential_scan.manual_review_required: True` 自相矛盾。改后去掉布尔承诺，换枚举
  `credential_status`：`none` / `hashes-only`（A 类操作备份）/ `pattern-scrubbed-unverified`（B 类审计包）。
  布尔读起来像保证，枚举只能说清「我做了什么」。
- **BFC-05（中）CLI 非 restore 分支不关库。** 改后 `main()` 统一 `try: return _dispatch(...) finally: _close_quietly(db)`，
  restore 分支的内联 `finally` 删掉。退出后写者租约必须立刻释放，否则 Windows 上接着调 CLI 会撞文件占用。
- **BFC-06（中）allowed-ports 不打印预留端口。** 改后输出分 `implemented` 与 `reserved` 两块，
  3099/3100/3101/8765/18765/18766 全打出来，免得别人以为这些号是空的。
- **BFC-07（中）发布工程不闭环。** 新增 `requirements.lock`（39 个精确版本，本机 3.11 快照）
  与 `.github/workflows/ci.yml`（ubuntu + windows × Python 3.11/3.13，含 pyflakes / compileall /
  unittest / selfcheck / gui_smoke，另有 `security-note` job 扫仓库里的密钥与二进制）。
- **BFC-08（中）tag 指向无父提交的根提交。** 已核查确认：远端 tag `v0.1.1-rc6` →
  commit `a2e9275751`，`parents=0`（根提交），本地无此对象，与 `main` 历史不连通，溯源链断了。
  **本版起改为在真实提交上打带注释 tag**，不再用「导出重写」的方式造根提交。

### 顺带新增：手机端只读角色

为后面 apk（手机操控 + 远程对话漫游）预留。`roles.py` 新增 `MOBILE_VIEWER`，
权限只有 `task.read` / `event.read` / `review.create`——**刻意不含** `task.claim` / `run.*` /
`approve` / `backup.*`。`_DB_ROLE_MAP` 加 `"mobile"`，token 前缀 `bfc_mb_`。

这里有个真实隐患：`role_for_db_row()` 末尾对未知 db_role 会**兜底成执行器**，
所以不显式登记 mobile 的话，手机连上来会直接拿到执行器权限。已登记，并加测试
`test_mobile_db_role_never_falls_back_to_executor` 钉住。

### 验证

- Linux 全量：`Ran 295 tests in 60.507s / OK`（`LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen`）。
  发布前那一版是 294 项 / 59.793s；收尾时补了 1 项「真·第二个进程持租约时恢复被拒」，
  用来关掉 SECURITY-REVIEW 里的 R1 缺口。
- `pyflakes bigfish tools tests` 无输出；`compileall -q` RC=0
- `tools/selfcheck.py` 16/16；`tools/gui_smoke.py` 9/9
- 新增 `tests/test_v011_rc7.py` 28 项，逐条对应上面八条意见、手机端角色，
  以及 1 项用 subprocess 起真正独立进程的跨进程租约用例
- Windows 全量（2026-11-23 补跑）：`Ran 294 tests in 74.232s / OK (skipped=1)`，退出码 0
  （Windows 11 / Python 3.14.6 / SQLite 3.50.4；唯一跳过的是 Windows 无 SIGINT 语义的
  `test_graceful_shutdown_on_sigint`）。`pyflakes`（4.1.0）零输出、`compileall` RC=0、
  `selfcheck` 16/16、`gui_smoke` 9/9。当时 `TestLeaseAtomicity` 5 项走的正是 Windows 的 64 槽位分支。（当时 294 项；此后新增 1 项跨进程租约测试，Windows 侧未重跑，见 U9）

### 仍未做（不当作已完成）

GUI 真窗口验收、开机自启注册、跨设备 MCP 闭环重跑、exe/apk 打包。（原本列在这里的「平台 B 跑 rc7 全量」已于 2026-11-23 完成：`Ran 294 tests in 74.232s / OK (skipped=1)`，退出码 0。）
**U9：平台 B 复跑 295 项**——本轮新增的 `test_real_second_process_blocks_restore` 只在 Linux 上跑过，
Windows 侧仍是 294 项那份结果，未重跑。跨进程语义正是 Windows 最需要验的一条，所以不当作已完成。

---

## v0.1.1-rc6 — 2026-11-20　第四轮审计（GPT-6.2 Astra）F-01～F-09 收口

**主题：把「我们声称的每一道闸门」和「代码里真的发生了的那件事」对齐。** Astra 在仓库分支
`review/rc5-hardening-20261120` 的 `AUDIT_REVIEW.md` 里提了 9 条，其中 4 条它自己修好了（本版 cherry-pick 后验证），
5 条本版新写。schema 未变（仍 v4），库不用迁移；测试 244 → **265**。

### Astra 已修，本版并入（F-01～F-04）

- **F-01 维护模式的 guard 与锁不是原子的。** 改前 `Database.query/one/execute` 先 `_guard()` 再 `with self._lock`，
  中间那一瞬 `enter_maintenance()` 可能刚好插进来：写事务以为世界还在、恢复以为已经排空。
  改后检查挪进锁内；`_Tx.__enter__` 改成先 `acquire()` 再 `_guard()`，任何一步失败都 `release()` 后再抛。
  两个新测试用真实线程 + `Event` 卡这个窗口。
- **F-02 `restore_epoch` 被 `except: 0` 吞掉。** 恢复流程先 `enter_maintenance()` 再读 epoch，
  而 `restore_epoch()` 走普通访问会被自己的 `MaintenanceError` 打中 → 捕获后当成 0 →
  「世代单调递增」这条保证静默失效，旧快照恢复后 epoch 可能回退。改后从 `_allow_during_maintenance()` 里读。
  新测试把活库先抬到 epoch 7，再恢复旧快照，必须得到 8。
- **F-03 密钥自愈失败仍然启动（fail-open）。** `runtime.py` 原来 `except Exception: pass` ——
  密钥指纹对不上、自愈也失败时它照样把服务拉起来，等于带着「票的来源不明」继续跑。
  改后 `db.close()` + 抛 `CouncilError("执行票密钥一致性校验失败，拒绝启动")`。
- **F-04 CLI `restore` 的端口预检晚于开库。** 改前 `build(a.data_dir)` 在最前面，
  库已经打开了才发现 3096 上有人监听。改后 `restore` 分支先读配置 + 探端口，再 `open_council()`。

### 本版新写的五条（F-05～F-09）

- **F-05 GUI 停服失败被当成成功。** `ApiServer.stop()` 原来 `join(timeout)` 之后不看线程死没死；
  `pause_services()` 又把异常吞了、而且在操作**开始前**就把 `_services_paused` 置真。
  结果：API 线程还活着就开始替换数据库文件。改后 `stop()` 检查 `is_alive()` 并抛 `TimeoutError`，
  `pause_services()` 先停成功再置标志、失败时尝试把服务接回来再抛 `RuntimeError`。
  新增 `is_running()`；顺手修掉两处 `disconnect()` 的 PySide6 告警。三项测试，
  其中一项自造一个永不退出的线程来验 `TimeoutError`。
- **F-06 跨进程恢复互斥只是尽力而为。** 旧的 `_restore_lock()` 只互斥两个 restore 调用，
  管不住另一个普通 `Database` 实例：POSIX 下换完文件旧连接继续写旧 inode（数据静默分叉），
  Windows 下直接替换失败。新版新建 `bigfish/locks.py`：POSIX 在 `<db>.access.lock` 上，
  写者持 `LOCK_SH`（可多个）、恢复抢 `LOCK_EX|LOCK_NB`；Windows 没有共享锁，
  改成每个写者一个 `<db>.access.<pid>.lock`，恢复逐个试锁——锁得上说明是残留、锁不上说明有活人，直接拒绝。
  恢复流程自己是写者，抢排他前必须先 `pause_lease()`，`finally` 里无条件 `resume_lease()`。
  六项测试，其中一项专门验「构造函数抛错也要放掉租约」（否则版本过高的库打不开时会泄漏 flock 句柄）。
- **F-07 审计包「无明文凭据」声明过强。** 改前 manifest 直接写 `contains_plaintext_credentials: false`
  并标「可外发」——那是拿「没命中我们写的那几条正则」冒充「保证没有凭据」。
  改后 `scrub()` 补 Google API key / Slack token / Stripe live key / `password=…` / `scheme://user:pass@` 五类；
  新增 `scan_secrets()` 返回命中的**种类名**；manifest 换成 `credential_scan` 结构，写明查了哪些模式、
  覆盖不到什么（换行拆分、编码变形、私有格式），`manual_review_required: true`，`handling` 里不再出现
  「保证」二字。`hits` 是脱敏之后逐字段回扫统计出来的，预期为空但必须如实写。
- **F-08 `create_app()` 本身不限制监听地址。** 官方入口（`serve()` / GUI / CLI / `__main__`）都有回环校验，
  但第三方直接 `uvicorn.run(create_app(...), host="0.0.0.0")` 绕得过去。本版选择把边界**写清楚**而不是假装封死
  （`TestClient` 依赖它不绑定 socket），docstring 明确「部署必须走 `serve()`」。
- **F-09 自由文本请求没有体积上限。** 改前 log/diff/tests/detail 这些自由文本是整个请求体解析进内存之后才处理。
  新增纯 ASGI 的 `BodyLimitMiddleware`：先看 `content-length`，超了直接 413；没有 content-length（chunked）
  就包住 `receive()` 边收边数。默认 8 MiB，`BFC_MAX_BODY_BYTES` 可覆盖。字段级另加 `max_length`
  （默认 4 MiB），超限走 pydantic 的 422。两项测试：413 与 422 各一。

### 顺手修的

- `tests/test_v011_rc5_cli_guard.py` 的 `accept_loop()` 里 `settimeout` 写在 `close()` 之后，
  收尾时会 `OSError: [Errno 9] Bad file descriptor` 刷一屏栈（测试本身是过的，纯噪音）；已移到循环外并 try/except。
- `tests/test_v011_rc6.py` 清掉两个未用导入（`from bigfish import state as S`、`import os as _os`），pyflakes 归零。

### 平台 B（Windows）首次实跑暴露的两个真缺陷（本批新修）

rc6 之前，所有「已验证」的结论都来自 Linux。2026-11-21 在一台真实 Windows 11
（Python 3.13.11 / SQLite 3.50.4 / PySide6 6.12.0）上第一次跑全量 265 项，
结果是 `FAILED (errors=2, skipped=1)`，两条 ERROR 同源：`bigfish.locks.LeaseError: … [Errno 13] Permission denied`。

**缺陷 17（P1）—— `msvcrt.locking` 的字节区间锁按文件句柄记。**
`bigfish/locks.py` 的 Windows 分支让每个写者持一把 `<db>.access.<pid>.lock`，用 `msvcrt.locking(LK_NBLCK)` 锁一个字节区间。
但 `msvcrt` 的锁记在**句柄**上——同一进程里第二个 `Database` 开第二个句柄、锁同一文件的同一区间，直接 `EACCES`，
被上层误判成「有别人在用这个库」。Linux 的 `flock` 对同一文件开多个句柄各自 `LOCK_SH` 是合法的，所以这条路径从没被真机碰到。
受影响场景：GUI 同进程再开 `Database`、测试里的 `other = Database(self.db.path)`、恢复流程 `pause_lease()` → `resume_lease()`。
修法：模块级 `_win_leases`（`锁文件路径 -> [文件句柄, 引用计数]`），`acquire()` 命中共用句柄并计数 +1，
`release()` 计数 -1，归零才 `LK_UNLCK` + `close()` + `os.unlink()`。POSIX 的 `fcntl` 分支一行未改。

**缺陷 18（P2）—— `cli.py` 的 restore 分支不关库。**
`restore_from_bundle()` 成功后直接 `return 0`。Linux 上进程退出即释放 fd；Windows 上进程未退出前文件仍被占用，
调用方紧接着的删除报 `PermissionError: [WinError 32] 另一个程序正在使用此文件`（测试 `tearDown` 的 `tmp.cleanup()` 就挂在这里）。
修法：restore 分支包 `try/finally` 关库。其他分支是短命只读操作，交给进程退出即可——只有恢复动的是库文件本身。

修完两个缺陷（提交 `73104a8`，2 files / +81 / -21）后：Windows `Ran 265 tests in 59.975s / OK (skipped=1)`、退出码 0；
Linux `Ran 265 tests in 41.215s / OK`。
### 仍然没做（不掩盖）

- **Windows 只跑了全量 265 项**：`Ran 265 tests in 59.975s / OK (skipped=1)`、退出码 0。
  `selfcheck` / `gui_smoke` / `pyflakes` 三条在 Windows 上没有第二份证据。
- **Windows 上「两个真正独立的进程同时恢复」仍未验**：`TestCrossProcessLease` 里「另一个进程」是同进程再开一个
  `Database`；对 `flock`（按 fd 算）有效，但 Windows 的 `msvcrt` 分支是按 pid 分文件，两者不等价。
- **GUI 真窗口验收没做**：只有离屏 smoke（9/9）与单测，`pause_services()` 的真实停服超时路径没人眼确认过。
- **跨设备 MCP 闭环本轮没重跑**：rc2 的 11/11 验的是 rc2 代码，不能当 rc6 的证据。
- **rc6 不可发布**：Astra 的 5 条发布门槛满足 3 条（还欠 GUI 真窗口验收与跨设备闭环）。

---

## v0.1.1-rc5 — 2026-11-20　第三轮审计 R1–R9 收口

**主题：把「恢复之后世界还是不是原来那个世界」钉死——授权、事件、时间戳、收据、导出、跳板、排空、密钥自愈八条路径上，都不许再有「看起来成功、其实没生效」。**

### 恢复后授权与排空（R1 / R8）

- **恢复等于让整库回到过去，而过去是有人拿着授权的。** 改前 `restore_bundle()` 只轮换密钥 + `epoch+1`：
  快照里的 `APPROVED` 任务原样回来（随时可被领取）、`executors.enabled` 仍是 1
  （旧 token 哈希随快照一起回来了，恢复前发出去的凭据继续能登）、`_replay_claim()` 只按
  `cached["version"]` 重算票，既不查取消也不查吊销——客户端拿旧幂等键重试就能再拿一张能用的票。
  改后 `backup._block_inflight()` 五步一次做全：在途任务转 `BLOCKED`、`APPROVED` 冻结成
  `BLOCKED`（`blocked_reason` 写明「派工许可已冻结」）、所有活票置 `revoked_at`、
  **全部执行器 `enabled=0` 并写 `disabled_reason`**、清 `claim/heartbeat/submit` 幂等记录；
  全程只翻状态位，一行不删（审计要用）。
- **重新授权必须换凭据。** 改前没有「解禁」这条路，恢复后只能 `executor-add` 重开一个身份。
  改后新增 `core.reenable_executor()`（CLI `reenable <exec-id>`）：`enabled=1` 的同时
  `token_hash` 换成新 token 的哈希、`disabled_reason` 清空、写 `executor.reenabled` 审计。
  旧 token 在库里已没有对应哈希，物理上无法再用——只翻 `enabled=1` 等于把泄露过的凭据一起复活。
- **恢复期的排空从「尽力而为」变成「有闸门」。** 改前 `restore_bundle()` 直接关连接换文件：
  本进程的看门狗可能正好在扫、HTTP 线程可能正好在写，「恢复失败但执行器以为成功」不是理论问题。
  改后 `Database.enter_maintenance()` 先抢写锁做屏障（`tx()` 整个事务期间持锁，抢到即代表在途写已排空，
  不是靠 sleep 猜），之后所有普通读写被 `_guard()` 直接抛 `MaintenanceError`；
  `server.py` 把它译成 **503 + `Retry-After: 15` + `maintenance: true`**，MCP 侧回 `-32000`
  而不是业务错误，`/health` 报 `status="maintenance"`。恢复自身用 `db._allow_during_maintenance()` 直通，
  `db.maintenance()` 保证无论成败都退出。
- **跨进程那半边也堵了。** 维护模式只管得住本进程的连接：另一个 headless/GUI 仍在写时，
  POSIX 上会继续写旧 inode（数据静默分叉），Windows 上 `os.replace` 直接失败。
  改后 CLI `restore` 先 `_port_busy(host, port)` 探回环端口，有人在听就打印处置办法并 `return 2`；
  GUI 侧走 `pause_services()`（先 `disconnect` 再 `stop` API 线程与看门狗）→ 恢复 → `resume_services()`，
  失败也接回服务。

### 审查与审计（R2 / R3 / R6）

- **双模型通过的两条事件从来没落过库。** 改前 `_recompute_review()` 在 `all_approved` 分支里
  `UPDATE` 成功后就 `return`，跳过了函数末尾的 `for kind, detail in events: self.log_event(...)`——
  只看事件表会得出「这任务从没通过审查」的结论。改后删掉那个 return，
  `task.review_passed` 与 `task.pending_approval` 正常写入。
- **撤一条普通评论能把运行中的任务打挂。** 改前 `revoke_review()` 不判 `kind`：把 `comment` 撤掉
  也会走 `DISPATCHED/RUNNING/CANCELLING → BLOCKED` 那条支路并吊销执行票——评论本来就不计票，
  撤它没有任何业务含义。改后先取 `kind`，`kind != "vote"` 时把 `task_row` 置空跳过状态评估，
  只把那段文字下架；`kind=vote` 的撤票路径一字未动，两条路径并排断言。
- **审计包的黑名单改成白名单。** 改前 `AUDIT_DENY_COLUMNS = ("token_hash", "ticket", ...)`：
  以后给 `tasks` 加一列 `executor_token`，黑名单不会自动覆盖，导出即泄露。
  改后 `backup.AUDIT_COLUMNS` 逐表列白名单（`tasks` / `task_versions` / `reviews` / `approvals` /
  `events` / `audit` 各自明列允许字段），不在名单上的列被**跳过**并记进
  `manifest.redaction.dropped_columns`，`manifest.redaction.policy` 直接写 `"allowlist"`。
  宁可少导数据（安全方向的失败），也不多导一列。`AUDIT_DENY_COLUMNS` 保留为兼容引用的常量。

### 执行可靠性（R4 / R5 / R9）

- **租约时间取在事务外，能算出「过去」的到期时间。** 改前 `heartbeat()` / `submit_result()` 在
  `tx()` 之前就取 `t = now()`，等事务真拿到写锁时已经过去一段，续租后的 `expires_at` 可能只比
  当前时刻晚一点点、甚至已经过期——密集心跳下会自伤成超时。改后 `now()` 移进 `tx()` 内部，
  租约基准点等于真正写入的那一刻。
- **执行端崩了没人知道做到哪。** 改前 `ExecutorClient` 拿到票就干，进程被杀后「到底发出去没有」
  只能靠服务端 `task_status` 反推，网络不确定时反复重试还可能重复执行。改后：
  - `executor_client.ReceiptLog` 按稳定 `dispatch_id` 本地追加落「开工 / 完成」收据，
    每行立即 flush，坏行跳过不致命，`None` 路径就是纯内存；
  - `state_of(dispatch_id)` 给三种口径：只有 claimed = 未开工、started 没 finished = **unknown**
    （最危险的那种）、finished = done；
  - `reconcile()` 把本机「已开工未完成」的 `dispatch_id` 列出来交人去服务端对账；
  - 服务端 `claim()` / `_replay_claim()` 现在都回 `dispatch_id`（取 `ticket_id`，
    重新派工会换新票所以天然换号）；旧服务端没这个字段时客户端降级用 `ticket_id`，不报错。
- **密钥自愈换了密钥却不吊销票。** 改前 `ensure_key_consistency()` 发现「库内指纹 ≠ 磁盘密钥」
  会 `rotate_key()`，但函数体里根本没碰 `tickets` 表——密钥换了、`token_hash` 还是旧值，
  旧票照样能通过认证（而文案写着「恢复前的执行票全部失效」）。改后 `_heal_key()` 在轮换分支里
  一次性吊销全部未撤销票、清 `claim/heartbeat/submit` 幂等、写 `db.key_healed` 审计并回填
  `tickets_revoked` / `idempotency_purged`；**仅补记指纹**（老库首次升到 rc5、密钥没换）时
  `rotate=False`，不动任何票——否则等于无故中断在途执行。

### 工具与协议（R7 + CLI）

- **跳板原来能绑到 0.0.0.0。** 改前 `tools/bfc-proxy.mjs` 直接 `server.listen(PORT, LISTEN_HOST)`，
  一个没有鉴权的 MCP 转发全靠环境变量没被填错。改后新增 `isLoopback()`（剥 `[ ]`、逐段解析八位组、
  只比数值），判定放在 `listen` **之前**，不合法就用 `fs.writeSync(2)` 写原因后 `process.exit(1)`——
  用同步写是因为管道下 `console.error` 是异步的，`exit` 会把最后一行吞掉，运维只看到空 stderr。
  `0.0.0.0` / `::` / `[::]` / 空串 / 内网段 / 公网地址全部拒绝，`127.0.0.1` / `localhost` / `::1` / `127.0.0.0/8` 放行。
- **CLI 多了两条人要走的路**：`reenable <exec-id>`（恢复后重新授权，同时换凭据，新 token 只显示一次）、
  `restore --force`（端口检查的人工逃生门，默认关闭）。

### 数据库

- schema 3 → **4**、BACKUP_FORMAT_VERSION 3 → **4**。`MIGRATIONS[4]` 只有两项：
  `ALTER TABLE executors ADD COLUMN disabled_reason TEXT` 与
  `CREATE INDEX IF NOT EXISTS idx_executors_enabled ON executors(enabled)`。
  不重建表、不删列、不改既有值；**不可降级**（库版本高于程序版本直接抛 `DatabaseVersionError`）。

### 测试

- 新增 7 个文件共 **80 项**：`test_v011_rc5_restore_authority.py` 21、
  `test_v011_rc5_receipts.py` 24、`test_v011_rc5_review_audit.py` 13、
  `test_v011_rc5_proxy.py` 9、`test_v011_rc5_key_heal.py` 7、
  `test_v011_rc5_cli_guard.py` 3、`test_v011_rc5_dispatch_id.py` 3；
  另有 2 项加在既有文件里（`test_v011_p0.py` 15 → 16、`test_v011_p3.py` 19 → 20）。
- 总数 162 → **244**。平台 A（Debian 12 / Python 3.11.2）全绿；**平台 B（Windows 11）本批次未跑**，
  上一次 Windows 全量仍是 rc3 的 129 项。
- `pyflakes` 零输出、`compileall` RC=0、`selfcheck` 16/16、`gui_smoke` 9/9（均在平台 A）。

### 未完成（不当作已完成）

- Windows 未跑 rc5 的 244 项（rc4 的 162 项也没补跑）。
- GUI 真窗口未验收；开机自启未注册；DSH MCP 连接未导入；跨机闭环未重跑（证据仍是 rc2 时期的）。
- `restore --force` 是人工逃生门，绕过端口检查后仍可能出现「另一个进程在写旧 inode」，属已知取舍。

---

## v0.1.1-rc4 — 2026-11-19　第二轮审计收尾

**主题：把「幂等」「多轮执行」「恢复」「协议」四件事在边界情况下钉死，并给未来的 exe / apk 预留位置。**

### 幂等与协议（E）

- `_idem_get_locked()` 改用 `key.split(":", 3)`。此前全量 split 后取 `parts[3]`，
  客户端自定义的含冒号幂等键会被**截断**，重放时派生出另一张票。
- `/mcp` 强制 `jsonrpc == "2.0"`、缺 method 回 `-32600`、只有**无 id** 才算通知。
  此前缺 method 的畸形请求会被当成通知回 202，客户端一直等。
- `ping` 带 id 必须回 `result`。此前回 202，MCP 客户端会等超时。
- `tools/call` 的参数先按 inputSchema 校验（必填 / 未知字段 / 类型 / 枚举），
  错误走 `result.isError`；业务调用改 `run_in_threadpool`，不再用同步 SQLite 卡事件循环。
- `ExecutorClient`：`RECONCILED_OK` **不含 BLOCKED**（心跳超时也会打成 BLOCKED，
  拿它当提交成功是误判）；`safe_submit(ticket, task_id=...)` 的 task_id 改成显式形参
  （旧写法 `kwargs.get("task_id")` 恒为 None）；新增 `safe_claim` / `safe_heartbeat` 复用同一幂等键重试。

### 多轮执行（D）

- `claim()` 无幂等键时引入**随机 nonce** 派生票。此前同一任务「BLOCKED → 重新批准 → 再领取」
  会派生**完全相同的票**，旧票持有者能继续用。
- 领取时先吊销同任务所有旧活票再 INSERT（不用 `INSERT OR REPLACE`，避免静默丢吊销证据）。
- `sweep_timeouts()` 改为按**当前活票**查 run 心跳。此前按 task_id 取最新 run，
  多轮执行后会读到历史心跳，把真失联误判成还活着。
- `update_prompt()` 清 `cancel_requested_at` / `blocked_reason` / `executor_id` 与
  control 里的 cancel/pause 标记，否则「取消后改一版 Prompt 再审批」永远领不到。
- `verify(accept=True)` 只接受 SUBMITTED。BLOCKED 是「副作用不明」，不能点一下通过变成 DONE。

### 审查绑定（C）

- `latest_approval()` 改用**正向白名单** `EFFECTIVE_APPROVAL_STATES`。黑名单漏排
  PENDING_APPROVAL / REVIEW_PASSED / BLOCKED，撤票退回议事后的历史批准仍显示有效。
- 投票汇总**每个模型只取最新一张票（含已撤销）**。撤掉最新赞成票 = 立场撤退，
  不能回落到更早那张赞成票凑「双通过」。

### 恢复原子性与运行所有权（A / B）

- `Database.__init__` 先只读探测 schema 版本再改文件：未来版本直接抛
  `DatabaseVersionError`，不再先把库改成 WAL 再报错。
- `init_schema()` 改为**先迁移后建表**。此前 v1 库会在 `CREATE INDEX ... idempotency(expires_at)`
  处炸 `no such column`。
- 恢复时密钥文件与库文件**成对替换、成对回滚**；两次 `os.replace` 之间被杀的半完成状态
  由 `runtime.ensure_key_consistency()` 在下次启动自愈。
- `restore_bundle()` 的 `idempotency_purged` 回填真实计数（此前写死 0）。
- `ApiServer` 加 `start()` 重入保护、捕 `BaseException`（uvicorn 端口占用抛 SystemExit）、
  用 `getsockname()` 报真实端点；`Council.stop_watchdog()` 只停自己那一个
  （此前无条件 `stop_for` 会把外部 GUI/CLI 的看门狗一起停掉）。
- GUI：`on_server` / `tick` / `refresh_all` 加 `_closed` 保护并先 `disconnect` 再 `stop`，
  修掉关窗时 `sqlite3.ProgrammingError: Cannot operate on a closed database`。

### GUI 体验

- 议事页每个模型拆成「已记录（只读）」与「本轮输入（草稿，未提交）」两块；
  草稿按 (任务, 版本, 模型) 存档，切任务/切版本不互相污染，空内容不再静默写成空评论。
- 投票徽标改读后端 `votes[model].revoked`，显示「已撤票」而不是继续显示 approve。

### 为 exe / apk 预留（只预留，未实现）

- `config.PORT_RESERVED` 平行字典登记 3099 / 3100 / 3101 / 8765 / 18765 / 18766；
  **不并入 `PORT_ROLES`**（否则等于对测试撒谎）。
- `roles.DB_ROLES` 白名单 + 注释：未知 db_role 会兜底成 EXECUTOR_DSH，移动端必须显式登记。
- 新增 `docs/ARCHITECTURE-FUTURE.md`（889 行）：端口拓扑预留表、三层 `ClientTransport` 抽象、
  apk 的 REST+SSE 八端点契约草案、onedir vs onefile、漫游三方案、`/api/v1` 版本策略、
  五阶段迁移、九条明确排除项。
- `tools/selfcheck.py` 默认端口 3099 → **3094**（3099 留给移动端网关，3095 被本容器的
  quota-hub 占用），并新增「对面是不是本服务」的校验，避免端口冲突时拿着别人的 /health 瞎判。

### 辅助脚本

- `setup.ps1` / `build.ps1` 每条原生命令后跟 `Assert-Ok` 断言 `$LASTEXITCODE`。
  此前 pip 装失败、PyInstaller 打包失败都能一路走到「完成」，是假成功。
- `tools/dev_setup.sh` 修反斜杠转义导致日志落到字面量文件、退出码取不到的真 bug。
- `tools/remote_check.py` 重写：未指定 `--task-id` **绝不自动挑任务**；
  `--allow-submit` 才提交且只提交 `cancelled`（绝不用 completed 污染看板）。
- `tools/start-headless.ps1` 改 WMI `Win32_Process.Create` 派生 + 强制重定向日志
  （不做重定向会让 windows-mcp 单队列被管道堵死）。
- `tools/stop-headless.ps1` 进程识别收紧到「python* 且命令行含 `-m bigfish`」，
  不再无差别杀占用 3096 的进程。

### 测试

- 新增 `tests/test_v011_rc4.py` **33 项**（幂等契约 6 / MCP 协议 7 / 多轮执行票 6 /
  审查绑定 4 / 执行器客户端 4 / 辅助 6），并发一律真线程 + Barrier。
- 总数 129 → **162**。平台 A 全绿；平台 B 本轮未跑。

---

## v0.1.1-rc3 — 2026-11-19　安全加固

**主题：让「取消」「恢复」「并发」「监听」四件事在出事时不出错。**

### 状态机（业务安全）

- 新增 `CANCELLING` 状态。执行中（DISPATCHED/RUNNING）取消不再直接标 CANCELLED，
  而是进 CANCELLING 等执行器确认；失联超时转 BLOCKED 等人工。
- `claim()` 的 UPDATE 增加 `cancel_requested_at IS NULL`，取消过的任务不可能被领取。
- `submit_for_review()` 补齐 `_recompute_review()`，DRAFT 期已双票的任务送审直接到 PENDING_APPROVAL。
- 撤票（`revoke_review`）后重新评估审批：未派工 → IN_REVIEW，已派工 → BLOCKED + 吊销票。
  审批记录不删（历史证据），但 `latest_approval()` 新增 `effective` 派生字段，失效审批不能再授权。
- GUI 改 Prompt 带上 `expected_version`，版本冲突明确报错，不静默覆盖。

### 数据库与备份

- schema 2 → **3**：新增 `executors.model`、`tickets.epoch`、`tasks.cancel_requested_at` + 2 个索引。
- `restore_bundle()` 重写为 13 步原子流程：校验 → 同盘临时库 → 迁移 → 阻断在途 → 原库留档
  → `os.replace` → 轮换密钥 → epoch+1 → 重开连接。失败必回滚，且**不会**覆盖还活着的原库。
- 恢复时轮换执行票派生密钥 + `epoch+1` + 清除 claim/heartbeat/submit 幂等记录，
  恢复前签发的票一律失效（此前只置 revoked_at，票仍可被确定性派生复用）。
- 恢复时把 DISPATCHED/RUNNING/CANCELLING 的任务转 BLOCKED，不自动恢复执行。
- 导出分两类：`KIND_OPERATIONAL`（可恢复，含全库）与 `KIND_AUDIT`（脱敏，禁止恢复）。
  审计包只含 6 张表，丢弃 executors/tickets/idempotency/runs/artifacts/meta，
  并剔除 token_hash / ticket / response / request_hash / evidence 列。
- 禁止 schema 降级：库版本高于程序版本直接拒绝打开。

### 并发与幂等

- `claim` / `heartbeat` / `submit_result` 的幂等检查全部挪进业务事务内（原先在事务外读，
  并发下会重复执行）。同键换体明确拒绝。
- `Database.tx()` 的 `BEGIN IMMEDIATE` 失败时正确释放 RLock（此前会让线程永久持锁）。
- Watchdog 的超时判断与状态更新在同一事务 + 条件 UPDATE，rowcount 不符就跳过，不再误杀。
- `ExecutorClient` 全面支持幂等键；网络不确定时先查 `task_status` 再决定是否重发。

### 网络与鉴权

- 监听地址校验下沉到 `server.serve()` 与 `gui.run()`，所有入口（模块 / CLI / GUI / ApiServer）
  共用同一处校验。此前 `cli serve --host 0.0.0.0` 可绕过。
- `/api/v1/tasks/{id}/status`：未分配的任务也返回 403（此前 `executor_id is None` 时放行）。
- 执行器吊销在每个关键业务事务**内**重新校验 enabled / 票状态 / 任务归属。
- 审查身份绑定到 `executors.model` 列，不再靠 name 字符串猜。

### 凭据

- 统一脱敏闸门覆盖 `log_event` / `submit_result` / `heartbeat.detail` / Artifact，
  识别 `bfc_tk_` / `bfc_ex_` / `bfc_rv_` / `bfc_ad_` / `sk-` / `Bearer` / PEM 私钥。
  先脱敏再落库，没有「先写后擦」。
- 修 `verify_file_restricted()` 的真缺陷：原先只检查「没有宽泛主体」，
  即使文件根本没授权给当前用户也算通过。现在要求既无宽泛主体、又必须含当前用户。
- Windows 密钥文件用 `icacls /inheritance:r /grant:r USER:F`（不是 chmod）。

### 工具与 GUI

- `tools/remote_check.py`：**默认只读**，必须显式 `--task-id` 才做 claim/heartbeat/submit，
  不再自动挑选第一条任务。支持 `--task-id value` 与 `--task-id=value` 两种写法。
- `tools/dev_setup.sh`：修 `| tail` 吞掉 unittest 退出码的问题。
- `tools/stop-headless.ps1`：只杀命令行确属 BigFish Council 的 python 进程，不无差别清端口。
- GUI 备份恢复改用统一的 `restore_from_bundle()`，展示 `restore_epoch` / `prerestore_path` /
  `key_rotated` / `blocked_inflight`，成功失败都有明确提示。

### 测试

- 103 → **129** 项。新增 `tests/test_v011_rc3.py` 26 项：状态机 7 / 并发 7 / 恢复 7 / 安全边界 5。
- 并发测试全部用 `threading.Barrier` 真实同步，不用 sleep 编排。
- 改写了 1 项既有测试（`test_revoked_ticket_rejected` → `test_cancel_while_dispatched_needs_ack`），
  因为业务语义被有意改掉；新断言比旧的更严，其余 102 项一字未动。
- 清理 14 处未使用导入，`pyflakes` 零告警。

### 未完成（不当作已完成）

- **Windows 平台 129 项已跑通**（25.263s / 退出码 0，独立目录 `D:\BigFishCouncil\bigfish-council-rc3`），
  此前拦路的 windows-mcp `USER_CONTROL` 在轮末解除；公司机 3096 上现役服务仍是 rc2，未替换。
- Windows ACL 已实测（`icacls` 分支，`verify_file_restricted` → `(True, "acl limited")`）。
- 仍未做：GUI 真窗口验收、开机自启、MCP 连接导入、`stop-headless.ps1` 真机实跑。
- 未引入类型检查（mypy/pyright），未做 24h soak。

---

## v0.1.1-rc2 — 2026-11-19　Windows 专属修复 + 跨机打通

- 修 `tests/test_v011_p3.py:164`：Windows 上 `subprocess.terminate()` 走 TerminateProcess，
  退出码是 1 而非 -15，断言按平台分支。
- 修端口释放判据：Windows 上进程退出后首次 `connect` 仍可能成功，改为「能否重新 bind 同一端口」。
- 新增 `tools/start-headless.ps1` / `tools/stop-headless.ps1`（计划任务路径，真机未跑通）。
- 跨设备联调打通：VPS VPS → 公司机 CLIENT-B `100.64.0.11:3096`，
  `tools/remote_check.py` 11/11 全过；新增 `wmcp-proxy-http.mjs` 逐请求改写 Host 头。
- 记录 windows-mcp 单队列被 `Start-Process` 堵死的根因与规避办法（改用 WMI `Win32_Process`）。

---

## v0.1.1-rc1 — 2026-11-18　第一轮安全修复

- P0-1：备份含 WAL —— 改用 `sqlite3.Connection.backup()` 一致性快照（此前 WAL 里的数据不在包里）。
- P0-2：审批版本漂移 —— `approve()` 全程 `BEGIN IMMEDIATE`，UPDATE 带版本条件。
- P0-3：端口职责单一真源（`config.PORT_ROLES`），拒绝非回环监听。
- P0-4：幂等表不再存明文执行票与明文 Prompt。
- P1-1：Watchdog 独立线程，不依赖 GUI。
- P1-2：执行票心跳续租，绝对上限 6 小时。
- P1-3：心跳幂等。
- P1-4：MCP `isError` 语义修正（业务失败返回 true）。
- P1-5：后台进程不要用 `Start-Process`（管道不 EOF 会堵死 MCP 队列）。
- P2-1/2：审查身份服务端绑定、四角色权限分离。
- P2-3：文档澄清「DSH 不是系统沙箱」。
- 测试 21 → 103 项。

---

## v0.1.0 — 2026-11-18　首个可运行版本

- Windows 本地控制中心（PySide6 五页 GUI）+ 本地 HTTP/MCP 服务（仅回环）。
- 任务状态机、双模型审查、人类审批、执行票、心跳、回传、验收。
- 跨机只能经 Tailscale，不开公网端口、不用 Funnel。
- 21 项单元测试。
