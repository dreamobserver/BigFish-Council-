# rc11 修复总表

> 版本 0.1.1-rc11　日期 2026-11-30
> 本轮不是「修 bug」，是新增一条**单向喂料**通道：把任务快照推进 Gemini Notebook，让哈基米能读到完整上下文再回话。
> 状态口径：**已验证（Linux）** = 平台 A 392 项全绿 + 探针直录；**未验证** = 需要平台 B / 真机 / 真实 Google 令牌才算数。

---

## 一、需求的真实形态（先弄清边界再写代码）

用户 m15573 的表态是「让哈基米也可以参加」，同时转贴了一份二手分析。我没有采信那份分析，而是直接打了 `notebook.googleapis.com/mcp` 核实（详见 `docs/DIFF-SUMMARY-v0.1.1-rc11.md` §1 的原始报文）。

核实后的结论和二手分析有三处不同，直接决定了设计：

| 二手说法 | 实测 | 对设计的影响 |
| --- | --- | --- |
| 官方只开放「存」，没有读 | **有** `get_notebook` / `get_source` / `list_sources` 三个读工具 | 读工具可以做自检，但**不能**拿它的返回值去推票 |
| 可以自动评审 | **没有**任何「让模型生成回答」的工具 | 自动评审做不出来，只能喂料 + 人肉把回复搬回来 |
| 传 base64 / 走 REST | MCP 端口 `tools/call` 收 base64 会 `INVALID_ARGUMENT`；`/v1beta1` 不存在 | 只走 MCP，只允许 `text/plain` 与 `text/markdown` |

所以本轮的目标被收窄成一句话：**能喂，喂得安全，喂得可追溯；投票仍然只能由人录入。**

## 二、修复总表（本轮的 5 个实现点 + 1 个必须承认的缺口）

| ID | 级别 | 要解决的问题 | 修改文件 | 方案 | 回归测试 | 状态 |
| --- | --- | --- | --- | --- | --- | --- |
| RC11-01 | P1 | 喂料本身可能把凭据（执行票、Bearer、`sk-` key）一起上传到 Google | `bigfish/notebook_bridge.py` | `scrub_counted()` 复用 `security._PATTERNS` 同一套 11 条正则，并在快照里写明「命中 N 处已替换」 | `TestScrubbing` 3 项 | 已验证（Linux） |
| RC11-02 | P1 | 喂料若顺带动了状态，等于让外部模型间接投票 | `bigfish/notebook_bridge.py` `feed_task()` | 只调 `create_source`，只写 `meta` 与 `audit`，不碰 `tasks` / `reviews` / `approvals` | `TestNoSideEffects` 2 项（前后 6 张表行数全等 + `votes.all_approved` 仍 False） | 已验证（Linux） |
| RC11-03 | P1 | 远端工具集变了（比如以后加 `delete_notebook`），本方可能误调 | `notebook_bridge.py:47-49` | `WRITE_TOOLS` / `READ_TOOLS` 硬编码 frozenset，`call()` **先查白名单再发**，越界直接 `ToolNotAllowed` 且不消耗请求 | `TestToolWhitelist` 4 项 | 已验证（Linux） |
| RC11-04 | P2 | 重复喂同一版本会污染笔记本（同一份上下文出现两次，评审会看到重复证据） | `notebook_bridge.py` `plan_feed()` / `feed_task()` | 以 `(version, text sha256)` 为指纹存 `meta`；未变化直接 `{fed: False}` 且**不联网** | `TestIdempotentFeed` 4 项 | 已验证（Linux） |
| RC11-05 | P2 | 令牌可能被写进命令行（进 shell 历史、进 `ps`） | `notebook_bridge.py` `load_token()` | 只读 `BFC_NOTEBOOK_TOKEN` / `BFC_NOTEBOOK_TOKEN_FILE`，**不提供 argv 入口**；CLI 也没有 `--token` | `TestCredentialHandling` 4 项 | 已验证（Linux） |
| RC11-GAP | 缺口 | 端到端真的喂进一本笔记本 | — | **无法完成**：本机 `/data/.credentials.yaml` 与进程环境里没有任何 Google 令牌 | — | **未验证（缺凭据）** |

## 三、逐条代码位置

| 文件 | 位置 | 改动 |
| --- | --- | --- |
| `bigfish/notebook_bridge.py` | 新增，532 行 | 白名单、脱敏、快照构造、幂等、传输层、探测 |
| `bigfish/cli.py` | `notebook-probe` / `notebook-feed` / `notebook-status` 三个子命令（21 → 24） | 干跑不联网、失败统一 `return 2` |
| `bigfish/gui.py` | `NotebookFeedDialog`（约 :483）、`TaskPage.btn_feed`（:338）与 `feed_notebook()`（:385） | 确认框展示快照与边界；上传在后台线程；UI 线程零网络 |
| `bigfish/__init__.py` | `__version__` | `0.1.1-rc11` |
| `tests/test_v011_rc11.py` | 新增 406 行 / 25 项 | 六个测试类 |

## 四、为什么这不是「改测试让它过」

| 检查 | 结论 |
| --- | --- |
| 删除了任何既有测试吗 | 没有。rc10 的 367 项全在位，392 = 367 + 25 |
| 放宽了任何既有断言吗 | 没有。rc11 是**纯新增模块**，没有改动任何既有行为 |
| 跳过失败测试了吗 | 没有。唯一新增的 skip 是 `test_live_probe_against_google` 在无网络时 `skipTest`，并在消息里写清原因 |
| 捕获所有异常了吗 | 没有。`BridgeError` 家族是显式抛出的；GUI 里 catch 是为了把错误显示在框里而不是让窗口崩掉 |
| 新测试是恒真的吗 | 不是。反向验证已经做过：把 `scrub_counted` 换成直通、把 `call()` 的白名单检查删掉，对应测试立刻变红（见 TEST-REPORT §4） |

## 五、未验证项

| 项 | 状态 |
| --- | --- |
| 真实 Google OAuth 令牌下喂进一本真笔记本 | ⬜ 缺凭据，未跑 |
| 平台 B（Windows CI）跑 392 项 | ✅ 已跑（run `46438793890`，py3.11 205.635s / py3.13 193.232s，均 `OK (skipped=1)`） |
| 平台 B（本人 Windows 11 真机）跑 392 项 | ✅ 已跑（`Ran 392 tests in 213.753s` + `OK (skipped=1)`，Py 3.13.11，同机 selfcheck 16/16、gui_smoke 9/9） |
| Gemini 网页端实际读到资料并给出评审意见 | ⬜ 依赖上面第一条 |

## 六、与上一版（rc10）的对照

| 维度 | rc10 | rc11 |
| --- | --- | --- |
| 测试总数 | 367 | **392** |
| schema 版本 | 4 | **4（未变）** |
| 新增模块 | 无 | `bigfish/notebook_bridge.py` |
| 新增 CLI 子命令 | 0（21 个） | 3（24 个） |
| 新增 GUI 入口 | 0 | 1 个按钮 + 1 个确认对话框 |
| 外部服务依赖 | 无 | 可选：`notebook.googleapis.com/mcp`（不配令牌则完全不联网） |

