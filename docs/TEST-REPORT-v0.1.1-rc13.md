# rc13 测试报告

> 版本 0.1.1-rc13　日期 2026-12-03
> 平台 A：Debian 12 / Python 3.11.2 / SQLite 3.40.1　**430 项，OK (skipped=1)**
> 平台 B：Windows 11 / Python 3.13.11 —— 见第 6 节（本文件首次写下时为待跑）

---

## 1. 平台 A 全量

```bash
cd /home/dsh/bigfish-council
export LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen
.venv/bin/python -m unittest discover -s tests -t .
```

```
Ran 430 tests in 172.860s

OK (skipped=1)
```

- 那个 `skipped=1` 是 `tests/test_v011_rc11.py` 里那条**真的联网探测 Google MCP** 的用例（`test_v011_rc11.py:345`）：本机没有 Google 令牌，`probe_remote` 抛 `AuthError`/`BridgeError` 时它 `skipTest("联网探测不可用：…")`。这条从 rc11 起一直是跳过的 1 项，不是跑挂了被跳过。
- 去掉 `LD_LIBRARY_PATH` 会变成 `skipped=9`（PySide6 缺 libGL.so.1），看起来「全绿」其实少跑了 GUI 组，不能用那个数。

## 2. 分组

| 文件 | 用例 | 内容 |
| --- | --- | --- |
| test_core.py | 15 | 状态机、双票、审批 |
| test_api.py | 6 | REST + MCP 骨架 |
| test_v011_p0.py | 16 | 备份 WAL、审批漂移、票明文 |
| test_v011_p1.py | 24 | 取消语义、监听闸门、恢复 |
| test_v011_p2.py | 26 | 角色、审计、迁移 |
| test_v011_p3.py | 20 | 进程、GUI、网络 |
| test_v011_rc3.py | 26 | rc3 状态机与并发 |
| test_v011_rc4.py | 33 | 工具脚本与备份 |
| test_v011_rc5_*.py（6 个） | 82 | 恢复后身份、票据、回执、代理 |
| test_v011_rc6.py | 16 | 跨进程租约、上限 |
| test_v011_rc7.py | 28 | Windows 槽位锁、移动只读角色 |
| test_v011_rc8.py | 27 | 句柄表竞争、控制台解码 |
| test_v011_rc9.py | 15 | 未知 reviewer 失败关闭 |
| test_v011_rc9_socket.py | 9 | 官方 SDK 打真 socket |
| test_v011_rc10.py | 21 | 审批页漏、恢复态、去重 |
| test_v011_rc11.py | 48 | Notebook 桥（rc11 + rc12 硬化） |
| **test_v011_rc13.py** | **15** | **本轮三条** |
| 合计 | **430** | |

## 3. 本轮新增的 15 项

### 3.1 `TestConfigFailureIsRetryable`（5 项，对应 RC13-01）

| 用例 | 断言的是「行为」不是「字段」 |
| --- | --- |
| `test_missing_token_writes_nothing` | 没令牌时 `feed_task` 抛 `NotConfigured`；**前后 `meta` 表行数相等**；`feed_status` 返回空；`plan_feed.should_feed` 为真 |
| `test_retry_after_configuring_needs_no_force` | 先失败一次，配上令牌后**不加 `--force`** 就能发出去，且假传输只被调用 1 次 |
| `test_auth_error_is_a_failure_not_a_pending_trap` | `AuthError` 后记录是 `failed` 且 `definitive=True`，`plan_feed.should_feed` 为真，随后直接重试成功 |
| `test_remote_rejection_is_definitive` | `RemoteRejected` 同样落 `failed`，不被当成「可能已发出」 |
| `test_network_error_still_blocks_until_forced` | 网络中断落 `unknown`，`should_feed` 为假、`needs_review` 为真；普通发送被拦，`force=True` 才发 |

最后一条是反面对照：不能把「修了配置卡死」理解成「所有失败都自动重试」。可能已经发出的请求仍然必须等人核对。

### 3.2 `TestDeliveryIdentity`（5 项，对应 RC13-02）

| 用例 | 手法 |
| --- | --- |
| `test_pending_record_carries_delivery_id` | 假传输在 `call()` 中途回读库，断言此刻记录是 `pending` 且带 `dl-` + 12 位编号 |
| `test_late_result_cannot_overwrite_newer_delivery` | 第一条还在发送时，在同一线程里嵌套完成第二次投递（`force=True`）；断言第一条回来时 `fed=False`、`stale=True`、`applied=False`，且库里的 sha256 是**第二份**的 |
| `test_settle_refuses_foreign_delivery_id` | 直接拿 `dl-000000000000` 去结算，返回 False，记录**逐字段不变** |
| `test_confirm_source_cannot_clobber_newer_delivery` | `--refresh` 复查期间插入一次新投递；断言复查结果 `applied=False`、库里仍是新投递的正文 |
| `test_different_drafts_do_not_overlap` | 真线程 + `threading.Event`：第一条卡在 `call()` 里持有 pending，此时第二条不同稿只能拿到 `busy`，**假传输调用次数为 0** |

`test_different_drafts_do_not_overlap` 不是 sleep 出来的时序：第一条线程进入 `call()` 后 `holding.set()`，主线程等到这个事件才发起第二条，第二条走完后 `release.set()` 放行第一条。顺序是确定的。

### 3.3 `TestNoFalseSent`（5 项，对应 RC13-03）

| 用例 | 断言 |
| --- | --- |
| `test_remote_failure_is_not_fed` | 远端 `FAILED` → `fed=False`、`failed=True`、退出码 4、`reason` 含「失败」 |
| `test_empty_payload_is_unknown_not_sent` | `content: []` → `unknown`、`needs_review=True`、退出码 3 |
| `test_skip_and_success_are_exit_zero` | 首次成功与再次跳过都是 0 |
| `test_gui_status_never_starts_with_sent_on_bad_outcome` | 真 `NotebookFeedDialog`，三种坏结果的状态文字**都不以「已发送」开头**；只有 `fed=True` 时才是 |
| `test_cli_exit_code_follows_real_state` | 走 `CLI.main`：失败返回 4、空结果返回 3、成功与跳过返回 0 |

CLI 那条用例把 `NB.McpTransport` 换成了工厂函数再调 `CLI.main`，所以**真的走完了** `load_token()` → `McpTransport(...)` → `feed_task` → 退出码 这条路径，不是直接测 `exit_code_for()` 这个纯函数。

## 4. 静态检查

```bash
.venv/bin/python -m py_compile bigfish/notebook_bridge.py bigfish/cli.py bigfish/gui.py
.venv/bin/python -m pyflakes bigfish/ tools/ tests/
```

- `py_compile`：三个改动文件全部通过。
- `pyflakes`：零输出（PF_RC=0）。

## 5. 已知噪音（都不代表失败）

| 输出 | 来源 | 说明 |
| --- | --- | --- |
| `Fontconfig error: Cannot load default config file` | Qt 离屏跑 | 容器里没装字体配置，不影响行为 |
| `StarletteDeprecationWarning: Using httpx with starlette.testclient` | TestClient | 上游弃用提示 |
| `This plugin does not support propagateSizeHints()` | Qt 离屏 | 无显示服务器时的正常提示 |
| `拒绝恢复：127.0.0.1:PORT 上还有服务在监听…` | rc5 恢复闸门用例 | 用例本身就是在验证这条拒绝逻辑，属于预期输出 |

## 6. 平台 B（Windows）

本节在 2026-12-03 复跑完成，两条独立证据都全绿。

| 证据 | 环境 | 结果 |
| --- | --- | --- |
| 真机 | 本人 Windows 11 `10.0.26200` / Python 3.13.11 / SQLite 3.51.0 | `Ran 430 tests in 193.342s` + `OK (skipped=1)`，退出码 0；同机 `selfcheck` 16/16、`gui_smoke` 9/9 |
| CI | GitHub Actions `windows-latest` / Python 3.11 | `Ran 430 tests in 198.791s` + `OK (skipped=1)` |
| CI | GitHub Actions `windows-latest` / Python 3.13 | `Ran 430 tests in 213.216s` + `OK (skipped=1)` |

CI run `47168278882`（head `5ff6e13`）五个 job 全 success：边界自检 / ubuntu py3.11 / ubuntu py3.13 / windows py3.11 / windows py3.13；两个 Windows job 随后 `selfcheck` 16/16、`gui_smoke` 9/9。

真机跑法：源码包解到 `D:\BigFishCouncil\rc13home`（159 文件，`__version__ = "0.1.1-rc13"`），复用 rc9 的 venv（Python 3.13.11），`chcp 65001` + `powershell -NoProfile -ExecutionPolicy Bypass -File` 跑同一套命令。唯一跳过项与平台 A 相同（没有 Google 令牌的那条联网探测）。

平台差异没有新增：Windows 上 `chmod` 无效（靠 icacls）、`subprocess.terminate()` 退出码是 1 而非 -15、`time.time()` 约 15.6ms 粒度——三条都是 rc8/rc10 已经踩过并写进测试的。

## 7. 未验证清单

| 项 | 状态 | 说明 |
| --- | --- | --- |
| 平台 B 真机 430 项 | 已跑 | `Ran 430 tests in 193.342s` + `OK (skipped=1)`，见第 6 节 |
| CI 双平台 | 已跑 | run `47168278882` 五个 job 全 success，Windows 两档 430 全绿（198.791s / 213.216s） |
| 真实 Google 令牌的端到端投递 | 未做 | 需要 OAuth 令牌；验收三条见 DELIVERY 第 4 节 |
| GUI 真窗口人工验收 | 未做 | 离屏用例只证明逻辑对，不证明好看 |
