# HANDOFF：BigFish Council v0.1.1-rc13 / PR #3（交给 Astra 接着开发）

> 生成时间：2026-12-20（UTC+8） · 交接人：大肥鱼（DSH）
> 状态：**代码与测试已完成，草稿 PR #3 未合并**；唯一没跑通的大块是「真实 Google 令牌端到端喂料」。

## 0. 一句话说清项目与现状

BigFish Council（大肥鱼议事厅）：Windows 本地控制中心 + Tailscale 私网 + 雨云 VPS 上的 DSH 执行器。
流程是「多模型议事（GPT/Gemini 审查）→ 人类审批 → 受限派工 → 执行器做任务并回传」。

当前版本 **0.1.1-rc13**（`bigfish/__init__.py:6`），数据库 schema **v4**（rc11 起未变）。
主开发线在 **草稿 PR #3**，分支 `review/rc13-notebook-delivery`；`main` 上最新的 rc13 已经发版。
PR #3 是在 rc13 之上对「Gemini Notebook 外发通道（notebook_bridge）」做两轮复审修复，**只有这个模块和它的测试/文档变了**。

## 1. 仓库与提交坐标（先确认，别覆盖）

| 项 | 值 |
| --- | --- |
| 仓库 | https://github.com/dreamobserver/BigFish-Council- （public） |
| `main` | `1241550db5f3f25f066ffab3eb4e0ddb36882640`（= Release `v0.1.1-rc13`） |
| PR #3 | https://github.com/dreamobserver/BigFish-Council-/pull/3 （draft / open / mergeable clean） |
| PR #3 分支 | `review/rc13-notebook-delivery` |
| PR #3 HEAD | `25b70a320881ad70dd7443b747b0f306670347f5` |
| PR #3 改动量 | 8 files（含本交接文档），代码改动 7 files / +1310 / −110 |
| Release rc13 | https://github.com/dreamobserver/BigFish-Council-/releases/tag/v0.1.1-rc13 |
| 版本常量 | `bigfish/__init__.py:6` → `0.1.1-rc13` |
| 工作目录（本地） | `<clone 目录>`（独立 clone，分支 `review/rc13-notebook-delivery`） |

PR #3 提交链（从旧到新）：

1. `d87fff8` fix(notebook): archive BigFish's rc13 delivery follow-up（rc13b）
2. `8b6a1ca` docs(audit): record Paimon's independent rc13 delivery review
3. `bf383f1` fix(notebook): PR #3 复审三项 P1（未知一律 unknown / 异常响应必结算 / 并发复查 CAS）
4. `bde99e4` docs(notebook): 回填 PR #3 的 CI 结果（472 项，Windows py3.11 204.076s）
5. `25b70a3` docs(handoff): 写给 Astra 的 rc13/PR #3 交接文档

PR #3 里改的文件：`bigfish/notebook_bridge.py`、`bigfish/cli.py`、`docs/AUDIT-PAIMON-RC13-DELIVERY.md`、`docs/RC13-REVIEW-PATCH.md`、`tests/test_v011_rc13.py`、`tests/test_v011_rc13b.py`、`tests/test_v011_rc13c.py`，以及本交接 `docs/HANDOFF-ASTRA-rc13.md`。

工作区干净。`<主开发镜像>`（主开发镜像）有本地未提交改动，**不要在它上面开发**，用 `bfc-pr3` 或重新 clone。

## 2. 开工前先读哪些文档（顺序）

1. `docs/AUDIT-PAIMON-RC13-DELIVERY.md`（27 行）—— 派蒙独立复审 rc13b 的三条 P1 + 两条 P2，PR #3 要修的就是它。
2. `docs/RC13-REVIEW-PATCH.md`（约 174 行）—— 本轮两轮补丁的说明，**以 §7 为最新口径**（§7.1–7.7：三条 P1、两条 P2、测试、旧断言变化、验证、仍未做）。
3. `docs/AUDIT-CODEX-rc11-Gemini-Notebook.md` —— 更早的第一轮 Notebook 审计（rc12 修的五条），理解设计背景。
4. `AUDIT.md` —— 项目审计入口（§7 的 Q1–Q17 是作者自认最可能还有问题的地方）。
5. `docs/DELIVERY-v0.1.1-rc13.md`、`docs/TEST-REPORT-v0.1.1-rc13.md`、`docs/FIX-MATRIX-v0.1.1-rc13.md`、`docs/SECURITY-REVIEW-v0.1.1-rc13.md`、`docs/MIGRATION-v0.1.1-rc13.md`、`docs/ROLLBACK-v0.1.1-rc13.md`。

## 3. PR #3 具体改了什么（代码坐标）

### 3.1 Notebook 投递的既有契约（不要破坏）

- 状态常量：`STATE_PENDING / STATE_SENT / STATE_READABLE / STATE_FAILED / STATE_UNKNOWN`（在 `bigfish/notebook_bridge.py`）。
- 投递记录键：按 `(任务, 笔记本)` 存 meta，`_record_key(tid, notebook)`；旧 rc12 的 `notebook_feed` 单条记录只保留 legacy 只读（`_legacy_record`）。
- 每次占位生成 `delivery_id = "dl-" + uuid4().hex[:12]`，结算必须带上自己的编号。
- 发送的是「确认框里冻结的那串 Markdown」，不是重新读库（`feed_confirmed(markdown=...)`）；这是审计第 1 条的要求。
- `feed_confirmed` 只写 meta 和 audit，不碰 tasks/reviews/approvals/tickets/executors 等业务表。
- 远端工具白名单：写只有 `create_notebook` / `create_source`；读 `get_notebook/get_source/list_sources/list_notebooks`；`update_notebook` 和所有 `delete_*` 有意不在白名单。
- 令牌只从 `BFC_NOTEBOOK_TOKEN` 或 `BFC_NOTEBOOK_TOKEN_FILE` 读；不读 argv，不进日志/仓库。可选 `BFC_NOTEBOOK_QUOTA_PROJECT` → 请求头 `x-goog-user-project`。
- 脱敏表 `SECRET_PREFIXES`（`bigfish/security.py`）：`bfc_tk_` + 所有角色 `bfc_ex_ / bfc_rv_ / bfc_ad_ / bfc_mb_`；角色前缀由 `ROLE_TOKEN_PREFIXES` 推导，签发与脱敏共用。

### 3.2 rc13b（分支上第一个修复提交：派蒙三条边界）

- 旧 rc12 记录没有 `delivery_id`：`_settle` 在无编号时必须用调用方读到的 `base` 整条记录指纹比较（`_record_fingerprint`）；无编号又无 base 拒绝写入。
- 非 `BridgeError` 的意外异常（`urlopen` 的 TimeoutError、`IncompleteRead` 等）要结算成 UNKNOWN 再抛 `TransientError`，不能绕过结算留 pending。
- 退出码：`exit_code_for` / `exit_code_for_record` / `exit_code_for_error`。0 成功或跳过；2 「确定被拒」（definitive）；3 待核对/未知/stale；4 失败。

### 3.3 rc13c（`bf383f1`，PR #3 三项 P1）

**P1-1 不再靠自由文本判定「可重试」**

- `RemoteRejected.definitive` 类默认值由 `True` 改为 `False`（fail-closed）。
- 删除 `_PRE_EXEC_MARKERS` 与 `_definitive_tool_error(text)`。
- 新增 `_tool_error_code(result)` + `_codes_in` + `_norm_code`：只读 `structuredContent` 或可 `json.loads` 的 text，取 `error.code/status`、`source.error.*`、`code/status`，`google.rpc.Code.X` 归一化到末段。
- `_TOOL_PRE_EXEC_CODES = {INVALID_ARGUMENT, OUT_OF_RANGE, NOT_FOUND, PERMISSION_DENIED, UNAUTHENTICATED, FAILED_PRECONDITION, UNIMPLEMENTED}`。
- `_HTTP_PRE_EXEC = frozenset({400,404,405,406,413,414,415,422})`；`_post` 里 401/403→AuthError；408/429→`definitive=False`；白名单→`definitive=True`；其余 4xx→`definitive=False`。

**P1-2 异常响应也必须结算**

- `_text_of`：`result` 非 dict 或 `content` 不是 list 时返回空串，不抛 TypeError。
- `_parse_source` 只收字符串字段；`state` 非字符串时打 `__bad_state__` 标记。
- 新增 `_interpret_result(result, transport, injected)`：状态推导与 PROCESSING 追查都在里面；`__bad_state__` 抛 ValueError。
- `feed_confirmed` 把解析段包进 try；异常 → 写 UNKNOWN 记录（保留 `delivery_id`/`sha256`/`version`，`error='UnparseableResult'`）→ 抛 `TransientError`。
- `_post` 的 `result` 非 dict 抛 `TransientError`（None 当空字典）。
- `confirm_source` 探测到坏 state 记 `probe_error` 并降 UNKNOWN。

**P1-3 并发复查 CAS**

- `_settle` 在有 `delivery_id` 且传了 `base` 时追加：`_record_fingerprint(cur) != _record_fingerprint(base)` → 返回 False（晚到的超时结果写不进已变成 readable 的记录）。

**P2**

- `_reserve`：`state == STATE_UNKNOWN` 一律返回 `review`（不同正文也拦），只有 `--force` 越过。
- `exit_code_for`：`stale` 判定放在 `failed` 之前 → 3。

### 3.4 关键函数坐标（`bigfish/notebook_bridge.py`，HEAD bde99e4）

`RemoteRejected` :100、`McpTransport._post` :205、`call` :296、`_text_of` :316、`_tool_error_code` :363、`build_task_digest` :405、`plan_feed` :650、`_reserve` :678、`_record_fingerprint` :718、`_settle` :723、`feed_task` :761、`feed_confirmed` :784、`_interpret_result` :910、`confirm_source` :947、`exit_code_for` :1026、`exit_code_for_record` :1044、`exit_code_for_error` :1062、`probe_remote` :1133。

CLI（`bigfish/cli.py`）：`notebook-probe` / `notebook-feed <task_id> --notebook notebooks/x [--dry-run] [--force]` / `notebook-status <task_id> [--notebook] [--refresh]`。
GUI（`bigfish/gui.py`）：`NotebookFeedDialog` :492、`TaskPage.feed_notebook` :385、工具栏按钮 `btn_feed` :340。

## 4. 测试怎么跑（权威数字）

```bash
cd <clone 目录>
LD_LIBRARY_PATH=<GL 库目录> QT_QPA_PLATFORM=offscreen \
  .venv/bin/python -m unittest discover -s tests -t .
```

- 全量 **472 项**，`OK (skipped=1)`；skip 的那 1 项是 `tests/test_v011_rc11.py` 里真联网探测 Google MCP（无令牌时自动 skip），不是失败。
- 本地 Linux（Debian 12 / Py 3.11.2）实测 `Ran 472 tests in 163.862s`。
- 单跑本轮：`tests.test_v011_rc13c` 18 项；`rc11+rc13+rc13b+rc13c` 105 项。
- `pyflakes bigfish tests tools` 零输出；`compileall -q` 通过。
- CI：run `47312811190`（head `bf383f1a`）五个 job 全 success：ubuntu py3.11/py3.13、windows py3.11/py3.13、边界自检；windows py3.11（job `144972194556`）`Ran 472 tests in 204.076s / OK (skipped=1)`，随后 selfcheck 16/16、gui_smoke 9/9。
- 文档提交 `bde99e4f` 的 CI（run `47313969056` / `47313960274`）也是 success。
- 注意：`run_code` 有 120s 上限，跑全量要放后台（`run_in_background` 或 nohup）再轮询日志。
- 没装 `LD_LIBRARY_PATH=<GL 库目录>` 时 GUI 相关测试可能跳过或报 `libglib-2.0` 错，别当成通过。

## 5. 已验证 vs 未验证（**别把未验证说成已验证**）

已验证：
- Linux 全量 472 项全绿；CI 双平台 472 项全绿。
- PR #3 三项 P1 + 两条 P2 各自的离线回归（`tests/test_v011_rc13c.py` 18 项，全用假 transport 或 monkeypatch，不联网）。
- 只写 meta+audit、白名单、脱敏、幂等、固定确认稿等行为有测试覆盖。

未验证（都是空白，下一棒最该补的）：
1. **真实 Google 令牌端到端投递从头到尾没跑过**——没有 Google OAuth 令牌，所有 472 项都是离线测试。验收口径（用户原话）：拿一条无敏感内容的任务发到空白测试本，只看三件事——远端变成可读、正文与预览一致、再发同稿不会多一份。
2. PR #3（rc13b/rc13c）在**真实 Windows 机器**上没复跑：CI windows runner 过了，但家里机 CLIENT-A（Win11 / Py 3.13.11）和公司机 Py 3.14.6 都没重跑。
3. GUI 真窗口人工验收没做（只有 offscreen `gui_smoke` 9/9）。
4. exe 打包没做（PyInstaller 脚本在，未在 Windows 上产出）。
5. rc13 的跨设备 MCP 闭环没重跑（rc9 通过过一轮）。

## 6. 建议的下一步（按优先级）

### P1 · 真实令牌端到端（用户最想要的验收）

1. 在 Google Cloud 项目启用 `notebook.googleapis.com`，建一个空白笔记本「议事厅联调」，再建一条无敏感内容的测试任务（正文可写「联调标记：蓝鲸 42」）。
2. 桌上/电脑上配环境（令牌只在当前进程，不贴聊天、不进仓库、不进截图）：
   - `$env:BFC_NOTEBOOK_QUOTA_PROJECT = '<项目ID>'`（ADC 令牌需要）
   - `gcloud auth application-default login --scopes="https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/notebook"`
   - `$env:BFC_NOTEBOOK_TOKEN = gcloud auth application-default print-access-token`
3. `python -m bigfish.cli notebook-probe` 先确认能握手（只 initialize + tools/list，不会发工具）；再 `notebook-feed <task_id> --notebook notebooks/xxx --dry-run` 预览全文；确认无误后去掉 `--dry-run` 发送。
4. 验证三件事，最好隔几秒再发一次同稿，确认远端只有一份资料且记录是 readable。
5. 把结果写进 `docs/RC13-REVIEW-PATCH.md` §7.7 或新建 `docs/HANDOFF-E2E-rc13.md`，注明用什么环境、返回的 source name/state、第二次的结论。

### P2 · 代码上还没收口的边界（派蒙可能会再挑）
6. `_record_fingerprint` 是整条记录 JSON 的指纹：以后若往记录里加会自变的字段（时间戳、重试计数），同日并发 CAS 会变脆，需要重新审。
7. 记录可能变陈旧的情形：笔记本被删/改名、远端 source 被删、PROCESSING 永久不到终态。目前只有 `notebook-status --refresh` 人工复查这条路径。
8. 「unknown 一律拦」比较保守（换稿也拦，只有 `--force` 越过）：这是安全取舍，需派蒙确认；若改，必须保留「不自动重发」。
9. `exit_code_for` 对 `stale+failed` 从 4 改成 3，语义是「过时结果不算失败」，也需确认。
10. 旧版 legacy `notebook_feed` 单条记录只读、一律视作待核对；跨版本升级的用户路径尚未在真机验证。

### P3 · 工程收尾
11. Windows 家里机（CLIENT-A，SSH 见下）复跑 472 项 + selfcheck 16/16 + gui_smoke 9/9；公司机（Py 3.14.6）同理。
12. GUI 真窗口人工验收（防「Restore / 停服确认 / 喂料确认框」的交互与文案问题）；exe 打包（`build.ps1`，PyInstaller，注意 hiddenimports 与 PySide6）。
13. 上述做完后：Astra 复审 → 人类决定是否合并 PR #3 到 main、是否升 rc14 / 打 tag / 发 Release。**未经授权不要合并、发版、部署。**

## 7. 红线（写死，别踩）

- 不读、不写、不提交任何真实密钥/令牌（Google token、GitHub PAT、ticket.key、Bearer）。测试只用假值（如 `bfc_ex_test`），且注意 CI 的凭据扫描正则 `bfc_(tk|ex|rv|ad|mb)_[A-Za-z0-9_-]{10,}` 会把像真票据的字面量拦下来——假票据要拆段拼。
- 不改生产 DSH 容器，不开公网端口，不动 SSH/Clash/nginx，不重启现役服务。
- 没用户授权不向 Notebook 实投；不合并 PR、不打 tag、不发 Release。
- 不为过测试删/跳过/放宽断言；如果被测规则本身变了，必须把「旧断言是什么、现在改成什么」写进提交说明与文档。
- 不确定的投递结果记 `unknown` 并要求人工核对，**绝不自动重发**；只有显式 `--force` 才能越过。
- 「配置失败」（未配置/AuthError/已知 pre-exec 拒绝）可以普通重试；「不确定是否已执行」（超时、5xx、408/429、未知 4xx、含糊 isError、异常结构）必须按 unknown 处理。
- 提交前先 `git status` / `git log` 看有没有别人的改动，别覆盖。

## 8. 已知环境/工具坑（省时间）

- GitHub 推送：token 在 `<GitHub 令牌文件>`（40 字符，scopes repo/workflow/write:packages）。**push 用内联 URL，不要把 token 写进 remote 配置**：`git push https://x-access-token:$TOK@github.com/dreamobserver/BigFish-Council-.git HEAD:review/rc13-notebook-delivery`。
- 仓库历史是线性 clone + 整树替换 + push，`main` 与本地历史可能不是同一祖先链；`docs/RC13-REVIEW-PATCH.md` 的基线是 PR 分支自己的链。
- GitHub API：给**不存在的** tag 发 `PATCH /git/refs/tags/x` 会 422；要 `POST /git/tags`（拿 tag object sha）→ `POST /git/refs {ref, sha}`。改 Release 附件要在 published 状态下 DELETE 旧 asset 再 POST 上传（`upload_url` 是 uploads.github.com，不是 api.github.com）。
- 容器里没有 `unzip` / `bc`；用 `python3 -c "import zipfile..."` 与 `awk`。`grep` 不支持 `\|` 做 OR，要用 `grep -E`。
- Windows 远程（家里机 CLIENT-A，Tailscale `100.64.0.12`，用户名 `user-a`，私钥 `<SSH 私钥>`）：`ssh ... user-a@100.64.0.12 "chcp 65001 >nul && powershell -NoProfile -ExecutionPolicy Bypass -File D:\\BFC\\_inbox\\x.ps1"`。
- Windows `.ps1` 必须带 **UTF-8 BOM + CRLF**，否则中文/全角引号被按 GBK 读并报 `TerminatorExpectedAtEndOfString`；写脚本落 `D:/BFC/_inbox/` 用 scp，别用嵌套单引号。
- 抓 Windows 输出用 `chcp 65001 >nul` 直连 stdout；`| Out-String` + `Set-Content -Encoding utf8` 会双重编码且不可逆。
- PowerShell 里 `Start-Process` 派生后台进程会继承 stdout 管道把手，堵死 windows-mcp 的单队列执行器；要用 WMI `Invoke-CimMethod -ClassName Win32_Process -MethodName Create` 或 `schtasks` 的 .cmd 包装，并重定向到日志文件。
- Windows 上 `time.time()` 只有约 15.6ms 粒度：**测试不要靠时钟排序**，要用显式 `UPDATE ... updated_at=?` 定序（rc10 踩过，反例测试偶发红）。
- `httpx` 只认 `NO_PROXY` 环境变量，不认 Windows 的 `ProxyOverride`；回环测试要显式 `trust_env=False`，自定义 `httpx_client_factory` 必须自己转发 `headers`（否则 Authorization 丢、全 401）。
- MCP 官方 SDK + 真 socket 测试在 `tests/test_v011_rc9_socket.py`；假 transport 要提供 `endpoint`/`quota_project` 属性。
- 跑全量单测约 165–205 秒，`run_code` 单次上限 120s，必须后台跑再查日志。
- 公开副本打包前必须清 `__pycache__` 与 `*.pyc`，否则会被一起推到 GitHub。

## 9. 给 Astra 的开场提示词（可直接复制）

```text
仓库：https://github.com/dreamobserver/BigFish-Council-（public）
先看草稿 PR #3：https://github.com/dreamobserver/BigFish-Council-/pull/3
分支 review/rc13-notebook-delivery，HEAD 25b70a320881ad70dd7443b747b0f306670347f5。

这是 BigFish Council（多模型议事 → 人类审批 → DSH 执行器）。当前版本 0.1.1-rc13，472 项测试全绿。
PR #3 是 Gemini Notebook 外发通道的复审修补：派蒙审计的三条 P1 + 两条 P2。请先读：
  1) docs/AUDIT-PAIMON-RC13-DELIVERY.md
  2) docs/RC13-REVIEW-PATCH.md（以 §7 为最新）
  3) docs/HANDOFF-ASTRA-rc13.md（本交接）
  4) AUDIT.md 的 §7 Q1–Q17
然后按 bigfish/notebook_bridge.py 逐行核对：
  - 错误分类是否真的 fail-closed（不靠自由文本、HTTP 预执行白名单、结构化工具码）
  - 异常响应是否一定结算、不会卡 pending、不会自动重发
  - 同一 delivery_id 的并发复查是否可能覆盖新结果
  - feed_confirmed 是否只发确认稿、只写 meta+audit、工具白名单无越界
接下来请：A) 用你自己的测试账号做真实端到端（不要提交任何令牌，不要把令牌贴进对话/代码）；
B) 找出还需修的 P1/P2 并带离线回归；C) 跑全量 472 项与 CI；D) 把结果和提交 SHA 回报。
约束：不要合并 PR、不要发版、不要部署、不要读/写生产凭据、不要真实投递到生产笔记本。
不知道就写不知道，未验证就写未验证；一切结论带 文件:行号 与测试证据。
```

## 10. 快速对照表

| 问题 | 答案 |
| --- | --- |
| 现在最新代码在哪 | PR #3 分支 `review/rc13-notebook-delivery`，HEAD `25b70a32` |
| 版本号 | 0.1.1-rc13（PR #3 未升版本） |
| 全量测试 | 472 项，OK (skipped=1)，约 164s（Linux）/ 204s（CI Windows py3.11） |
| schema | v4，rc13 没有迁移 |
| 唯一没做的端到端 | 真实 Google 令牌把任务喂进空白笔记本并核验可读/一致/不重复 |
| 还没做的人工作业 | Windows 真机复跑、GUI 真窗口验收、exe 打包 |
| 禁止 | 合并/发版/部署、真实凭据落盘、自动重发未知投递 |
