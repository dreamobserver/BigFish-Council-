# rc11 测试报告

> 版本 0.1.1-rc11　日期 2026-11-30
> 平台 A = Debian 12 / Python 3.11.2 / 有 GL 库的离屏 Qt；平台 B = Windows（CI windows-latest + 本人 Windows 11 真机）。

---

## 1. 结论

| 项 | 数字 |
| --- | --- |
| 平台 A 全量 | **392 项，OK (skipped=1)，191.830s，exit 0** |
| rc11 新增 | **25 项，全绿，单跑 4.0s** |
| rc10 遗留 | 367 项全数在位，未删未改 |
| `tools/selfcheck.py` | 16/16 |
| `tools/gui_smoke.py` | 9/9 |
| `pyflakes bigfish tools tests` | 零输出，`PF_RC=0` |
| 平台 B（CI `windows-latest`） | **392 项全绿**：py3.11 `Ran 392 tests in 205.635s`、py3.13 `193.232s`，均 `OK (skipped=1)`，五个 job 全 success（run `46438793890`，head `13cca05c`） |
| 平台 B（本人 Windows 11 真机） | **392 项全绿**：`Ran 392 tests in 213.753s` + `OK (skipped=1)`，退出码 0（Windows 11 `10.0.26200` / Python 3.13.11 / SQLite 3.51.0）；同机 `selfcheck` 16/16、`gui_smoke` 9/9 |

唯一 skip 是 `tests/test_v011_rc11.py::TestProbe::test_live_probe_against_google` 之外的既有历史 skip；本轮新增的 `test_live_probe_against_google` 在有网时**真的连了 Google**（见 §3.7），无网才 skip 并写明原因。

## 2. 逐文件统计

| 文件 | 用例数 |
| --- | --- |
| `tests/test_core.py` | 15 |
| `tests/test_api.py` | 6 |
| `tests/test_v011_p0.py` | 16 |
| `tests/test_v011_p1.py` | 24 |
| `tests/test_v011_p2.py` | 26 |
| `tests/test_v011_p3.py` | 20 |
| `tests/test_v011_rc3.py` | 26 |
| `tests/test_v011_rc4.py` | 33 |
| `tests/test_v011_rc5_cli_guard.py` | 4 |
| `tests/test_v011_rc5_dispatch_id.py` | 3 |
| `tests/test_v011_rc5_key_heal.py` | 8 |
| `tests/test_v011_rc5_proxy.py` | 9 |
| `tests/test_v011_rc5_receipts.py` | 24 |
| `tests/test_v011_rc5_restore_authority.py` | 24 |
| `tests/test_v011_rc5_review_audit.py` | 13 |
| `tests/test_v011_rc6.py` | 16 |
| `tests/test_v011_rc7.py` | 28 |
| `tests/test_v011_rc8.py` | 27 |
| `tests/test_v011_rc9.py` | 15 |
| `tests/test_v011_rc9_socket.py` | 9 |
| `tests/test_v011_rc10.py` | 21 |
| `tests/test_v011_rc11.py` | **25** |
| 合计 | **392** |

## 3. rc11 新增 25 项逐条

### 3.1 `TestToolWhitelist`（4 项）——白名单是硬约束，不是注释

| 用例 | 断言什么 |
| --- | --- |
| `test_write_allowlist_is_exactly_two` | `WRITE_TOOLS == {create_notebook, create_source}`，多一个少一个都红 |
| `test_destructive_tools_are_not_allowed` | `update_notebook` / `delete_notebook` / `delete_source` 均不在 `ALLOWED_TOOLS` |
| `test_call_rejects_tool_outside_allowlist_without_network` | 调 `delete_notebook` 抛 `ToolNotAllowed`，且 **`transport.calls` 不增加** —— 证明拦在发请求之前 |
| `test_feed_uses_only_create_source` | 一次完整 feed 后 `transport.sent` 恰好 1 条，名字是 `create_source`，`mimeType == text/markdown` |

### 3.2 `TestScrubbing`（3 项）——出去的东西必须先洗过

| 用例 | 断言什么 |
| --- | --- |
| `test_ticket_and_bearer_in_prompt_are_scrubbed` | prompt 里塞真实形态的 `bfc_tk_` 令牌与 `Bearer A1b2…`，快照里变 `bfc_…[REDACTED]`，`scrubbed >= 2`，正文含「已替换为占位符」 |
| `test_digest_never_contains_executor_or_ticket_secrets` | 先 claim 拿到执行器令牌与票，再建快照 → 明文令牌、`ticket`、`token_hash`、`ticket_hash` **一个都不出现** |
| `test_review_body_is_included_but_still_scrubbed` | 审查正文里的 `sk-ZZZ…` 变 `sk-[REDACTED]`，同段中文原样保留（脱敏不能把内容洗没） |

### 3.3 `TestNoSideEffects`（2 项）——喂料不是投票

| 用例 | 断言什么 |
| --- | --- |
| `test_feed_does_not_touch_task_or_review_tables` | 喂料前后 `tasks` / `task_versions` / `reviews` / `approvals` / `tickets` / `executors` **行数全等**；任务状态不变；`votes.all_approved` 仍为 `False` |
| `test_feed_adds_only_meta_audit_and_no_event` | `meta` 恰多一条、`audit` 恰多一条 `notebook.feed`（target = task_id）、`events` 行数不变 |

### 3.4 `TestIdempotentFeed`（4 项）——同一份上下文不重复上传

| 用例 | 断言什么 |
| --- | --- |
| `test_second_feed_is_noop_without_network` | 第二次 `fed == False`，`transport.calls` 不增，`sent` 仍是 1 条 |
| `test_version_change_forces_refeed` | `update_prompt` 到 v2 后再喂 → `version == 2`、`sent` 变 2 条、新 prompt 出现在正文里 |
| `test_different_notebook_forces_refeed` | 换一个 notebook 名要重新喂（不同笔记本各自一份） |
| `test_plan_feed_is_pure` | `plan_feed` 调用前后六张表行数与 `meta` 全等 —— 它只是算，不写 |

### 3.5 `TestCredentialHandling`（4 项）——凭据不进库、不进日志、不进报错

| 用例 | 断言什么 |
| --- | --- |
| `test_missing_token_refuses_without_network` | 无令牌 → `NotConfigured`，消息含「未配置 Google 访问令牌」且**不含任何 `ya29` 片段** |
| `test_auth_error_message_has_no_token` | 401 时抛的是 `AuthError`，消息里没有令牌明文 |
| `test_token_can_come_from_file` | `BFC_NOTEBOOK_TOKEN_FILE` 生效，读回到的 `origin` 含文件名 |
| `test_token_never_lands_in_db_or_audit` | 整库 dump 里搜不到 `FAKE_TOKEN`（含 `meta` 与 `audit` 的 JSON） |

### 3.6 `TestLimits`（3 项）——拒绝要留余地，但拒绝要明确

| 用例 | 断言什么 |
| --- | --- |
| `test_oversize_digest_is_rejected_not_truncated` | 超上限抛 `BridgeError` 含「超过上限」，**不返回被截断的快照** |
| `test_bad_notebook_name_is_rejected` | `notebooks` 名不合法（不带前缀 / 太短）直接报错，不联网 |
| `test_max_chars_floor_guards_tiny_values` | 环境变量设 `10` 时 `_max_chars()` 仍 ≥ 2000（下限保护，防止误配把快照掐成一句） |

### 3.7 `TestProbe`（2 项）——探测不许顺手调工具

| 用例 | 断言什么 |
| --- | --- |
| `test_probe_uses_only_initialize_and_list` | 假 transport 的 `call()` 直接 `self.fail()`：`probe_remote` 只要调一次工具就红 |
| `test_live_probe_against_google` | **真联网**打 `notebook.googleapis.com/mcp`，断言 `serverInfo.name == "StatelessServer"`、工具集含 `create_source`、`authenticated is False`；连不上时 `skipTest` 并写明原因 |

实测输出（真联网那次）：

```text
endpoint  = https://notebook.googleapis.com/mcp
server    = StatelessServer / ESF
protocol  = 2025-03-26
tools     = 7 个（create_notebook, create_source, get_notebook, get_source,
                 list_notebooks, list_sources, update_notebook）
usable    = True（含 create_source 与 create_notebook）
authenticated = False（无令牌）
```

### 3.8 `TestGuiFeedDialog`（3 项）——界面也要证明自己不联网

| 用例 | 断言什么 |
| --- | --- |
| `test_dialog_builds_preview_without_network` | 构造对话框后预览里有任务标题、`sent is None`、`meta` 行数不变 |
| `test_dialog_warns_when_already_fed` | 已喂过的任务再开框，`plan['should_feed']` 为假（会提示「发送会跳过」） |
| `test_task_page_has_feed_button` | `MainWindow` 的 tasks 页存在 `btn_feed`，文案含「Gemini」，且 `feed_notebook` 可调用 |

## 4. 测试质检（「这测试是不是恒真」）

本轮做了三次**破坏性反向验证**：把被测能力拆掉，看测试是否会红。

| 破坏 | 结果 | 说明 |
| --- | --- | --- |
| `scrub_counted` 改成直通（不脱敏） | `FAILED (failures=1)` | 脱敏测试不恒真 |
| `call()` 的白名单判断改成 `if False:` | `FAILED (errors=1)` | 白名单测试不恒真 |
| `feed_task` 的 `should_feed` 判断改成 `if False:` | `FAILED (failures=1)` | 幂等测试不恒真 |
| 三段全还原 | `OK`（25 项） | 还原后仍然全绿，说明红灯确实由被破坏点引起 |

反向验证脚本 `/tmp/rev11.py`，每段都是「改文件 → 跑 25 项 → 还原原文件」，原文件先备份到 `/tmp/nb.bak.py`。

## 5. 平台差异

| 项 | 平台 A（Linux） | 平台 B（Windows） |
| --- | --- | --- |
| 全量 392 项 | ✅ 191.830s | ✅ CI 两档 205.635s / 193.232s；✅ 真机 213.753s |
| 网络调用 | urllib + 系统 CA | 同（`ssl.create_default_context()` 走 Windows 证书库） |
| 文件权限 | `0600` 由 `secure_file()` 设置 | NTFS ACL，见 rc9 的 R2 结论 |
| GUI | 需要 `LD_LIBRARY_PATH=/home/dsh/.local/libbfc` + `QT_QPA_PLATFORM=offscreen` | 自带 Qt 依赖 |

## 6. 复现命令

```bash
# 平台 A 全量（约 190s，超过单次工具调用上限时用后台跑）
cd /home/dsh/bigfish-council
LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen \
  .venv/bin/python -m unittest discover -s tests -t .

# 只跑 rc11 新增
LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen \
  .venv/bin/python -m unittest tests.test_v011_rc11

# 静态检查与自检
.venv/bin/python -m pyflakes bigfish tools tests
.venv/bin/python tools/selfcheck.py
QT_QPA_PLATFORM=offscreen .venv/bin/python tools/gui_smoke.py
```

`tools/selfcheck.py` 与 `tools/gui_smoke.py` 在平台 A 的输出：

```text
selfcheck  → 通过 16 项，失败 0 项
gui_smoke  → 通过 9 项，失败 0 项
```

## 7. 未验证项

| 项 | 状态 | 原因 |
| --- | --- | --- |
| 真实令牌下喂进一本真笔记本 | ⬜ | 本机没有任何 Google 令牌 |
| Gemini 网页端读到资料后给出的评审意见 | ⬜ | 依赖上一条 |
| 平台 B（CI）392 项 | ✅ | run `46438793890` 五个 job 全 success |
| 平台 B（本人 Windows 11 真机）392 项 | ✅ | `Ran 392 tests in 213.753s` + `OK (skipped=1)`，Py 3.13.11，同机 selfcheck 16/16、gui_smoke 9/9 |

**这三条都不是「大概没问题」，是明确的没做。** 谁要说 rc11 能端到端跑通 Gemini 评审，先让它把令牌放上去跑一遍。

