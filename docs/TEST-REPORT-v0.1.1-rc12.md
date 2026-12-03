# rc12 测试报告

> 版本 0.1.1-rc12　日期 2026-12-03
> 平台 A = Debian 12 / Python 3.11.2 / 有 GL 库的离屏 Qt；平台 B = Windows（CI windows-latest + 本人 Windows 11 真机）。

---

## 1. 结论

| 项 | 数字 |
| --- | --- |
| 平台 A 全量 | **415 项，OK (skipped=1)，162.904s，exit 0** |
| rc12 新增 | **23 项，全绿**（`tests/test_v011_rc11.py` 单文件 48 项 4.205s） |
| rc11 遗留 | 392 项全数在位，未删未改 |
| `tools/selfcheck.py` | 16/16 |
| `tools/gui_smoke.py` | 9/9 |
| `pyflakes bigfish tools tests` | 零输出，`PF_RC=0` |
| CLI 冒烟 | `init` / `task-create` / `notebook-status` / `notebook-feed --dry-run` 全部走通 |

唯一 skip 是既有的 `test_live_probe_against_google`（本机无 Google 令牌时跳过并写明原因）。

---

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
| `tests/test_v011_rc11.py` | **48**（原 25 + 本轮 23） |
| **合计** | **415** |

---

## 3. rc12 新增 23 项逐条

### 3.1 `TestConfirmedBytes`（3 项）——发出去的就是确认过的

| 用例 | 断言 |
| --- | --- |
| `test_dialog_freezes_text_and_sends_exactly_it` | 打开确认框 → 改任务 prompt → 发送 → 发出的字节 `== frozen` 且**不含**新 prompt |
| `test_repository_path_would_have_picked_up_the_change` | 反证：同样改一次，走 `feed_task()` 老路径**确实**会带上新 prompt |
| `test_preview_shows_whole_document` | 6000 字符 prompt，`preview.toPlainText() == markdown`，长度 > 6000 |

第二条是**故意保留的反证用例**。它证明的不是产品有问题，而是「如果 GUI 不冻结，审计说的那件事就会真的发生」。没有它，冻结这件事看起来像是过度设计。

### 3.2 `TestStableFingerprint`（4 项）——指纹只由内容决定

| 用例 | 断言 |
| --- | --- |
| `test_digest_has_no_generation_time` | 隔 1.1 秒两次 `build_task_digest()`，`sha256` 与 `text` 完全相同 |
| `test_same_content_next_second_sends_once` | 同一内容跨秒重试，第二次 `fed=False`，发送次数仍是 1 |
| `test_a_then_b_then_a_does_not_resend_to_a` | A→B→A 总共只发 2 次（A 一次、B 一次） |
| `test_concurrent_double_send_creates_one_source` | `threading.Barrier(2)` 双线程同时发，`len(t1.sent) + len(t2.sent) == 1` |

第一条的 1.1 秒不是装饰：审计实测的复现条件是 T/T/T+2 秒，跨秒才有差别。用 `sleep(0)` 或连调两次，修复前也会过——那就变成恒真测试了。

最后一条是真并发（`Barrier` 让两个线程在同一个点一起释放），不是 `time.sleep` 假装并发。

### 3.3 `TestOwnTokenClasses`（5 项）——自家每一类令牌都要洗

| 用例 | 断言 |
| --- | --- |
| `test_every_role_prefix_is_scrubbed` | 遍历 `SECRET_PREFIXES` 每一种前缀，造占位串，全部被替换且 `hits >= 1` |
| `test_mobile_token_in_prompt_does_not_leave` | prompt 里塞 `bfc_mb_` 令牌 → 快照里没有它，出现 `bfc_…[REDACTED]` |
| `test_issuance_and_scrubbing_share_one_table` | `register_executor(role='mobile')` 的令牌前缀 == `token_prefix_for_role('mobile')`，且该前缀在 `SECRET_PREFIXES` 里 |
| `test_footer_states_what_was_scanned` | 尾注含「导出前会按项目内同一套规则扫描并替换」与 `bearer` |
| （同上类内）未知角色 | `token_prefix_for_role('no-such-role')` 抛 `ValueError` |

令牌串写成 `prefix + ('A1b2C3d4E5f6G7h8' * 2)`，不是一整串字面量。rc9 有过一次教训：测试里写 `bfc_ex_` 开头的完整票据字面量，被 CI 的凭据扫描拦下来了——**那次是扫描规则对，该改的是测试**。

### 3.4 `TestQuotaProjectHeader`（3 项）——头要真的出现在请求上

| 用例 | 断言 |
| --- | --- |
| `test_header_is_sent_when_configured` | 猴子补丁 `urllib.request.Request` 抓构造出的请求，`x-goog-user-project == 'proj-123'`，且 `Authorization == 'Bearer tok'` |
| `test_env_is_read` | 只设环境变量不传参，`t.quota_project == 'env-proj'`，头也在 |
| `test_unset_means_no_header` | 都不设时请求上**没有**这个头 |

只断言 `t.quota_project` 属性是不够的——那只能证明「参数存下来了」，证明不了「发出去了」。所以假 `Request` 里捕获 `add_header` 的实际调用，`urlopen` 换成抛 `URLError` 的桩，这样请求构造完就断，不会真的联网。

### 3.5 `TestDeliveryState`（6 项）——受理不等于可读

| 用例 | 断言 |
| --- | --- |
| `test_structured_content_is_preferred` | `structuredContent` + `ACTIVE` → `STATE_READABLE`，`status_label` 含「可读」，资料名解析正确 |
| `test_processing_is_sent_not_readable` | `PROCESSING` → `STATE_SENT`，标签含「已受理」，`needs_review` 为假 |
| `test_failed_state_is_failed` | `FAILED` → `STATE_FAILED`，标签含「失败」 |
| `test_empty_payload_is_needs_review_not_success` | `{'content': []}` → `needs_review=True`、`STATE_UNKNOWN`；再次 feed 不重发且仍 `needs_review` |
| `test_network_error_leaves_unknown_and_does_not_resend` | `BridgeError` 抛出后记录是 `UNKNOWN`；再发不重发；`force=True` 才能重发 |
| `test_confirm_source_uses_get_source` / `test_confirm_source_without_name_refuses` | `confirm_source` 只调 `get_source` 且能把 `sent` 升 `readable`；没有资料名时抛含「资料名」的错 |

`test_network_error_leaves_unknown_and_does_not_resend` 是这一组里最要紧的：它同时验证了「异常必须冒泡」和「冒泡之后不许自动重试」。外发通道上「重试一下就好了」是很危险的本能。

### 3.6 `TestWorkerThreadDoesNotTouchWidgets`（2 项）——线程边界用源码守住

| 用例 | 断言 |
| --- | --- |
| `test_send_worker_only_emits` | `work()` 函数体里不许出现 `self.status.setText` / `self.btn_send.setEnabled` / `self.preview.set*`，必须走 `self.progress.emit` |
| `test_progress_signal_is_wired_to_status` | `__init__` 里确实有 `self.progress.connect(self.status.setText)` |

为什么要用 `inspect.getsource` 而不是跑一次界面：跨线程改控件**大多数时候不报错**，只是随机崩或随机不刷新。跑一次通过说明不了什么，源码级检查才能守住这条线。

只检查 `work()` 的函数体，不检查整个 `_send`：函数体外（主线程）用 `self.status.setText` 是合法的。

---
## 4. 测试质检（「这测试是不是恒真」）

| 检查项 | 结论 |
| --- | --- |
| 有没有只查字段不查业务结果的 | 没有。`TestDeliveryState` 查的是落库的 `state` 与 `status_label`，不是 transport 的返回值 |
| 有没有只模拟异常没真并发的 | 没有。并发那条用 `threading.Barrier(2)` + 两个独立 transport，断言真实发送次数 |
| 有没有不验证 DB 最终状态的 | 没有。`TestNoSideEffects`（rc11）查 6 张表行数；本轮 `TestStableFingerprint` 查 `meta` 记录 |
| 有没有跨秒才能区分的用例用了同秒 | 没有。1.1 秒是刻意的 |
| 有没有反向用例 | 有。`test_repository_path_would_have_picked_up_the_change` |

---

## 5. 平台差异

| 项 | 平台 A（Linux） | 平台 B（Windows） |
| --- | --- | --- |
| 415 项全量 | ✅ 162.904s | ✅ CI 两档全绿：py3.11 `Ran 415 tests in 206.063s`、py3.13 `197.241s`，均 `OK (skipped=1)`（run `47152213015`，五个 job 全 success）；两档随后 selfcheck 16/16、gui_smoke 9/9。真机也已复跑：本人 Windows 11 `10.0.26200` / Python 3.13.11 / SQLite 3.51.0 → `Ran 415 tests in 190.257s` + `OK (skipped=1)`，退出码 0；同机 selfcheck 16/16、gui_smoke 9/9 |
| Qt 离屏 | 需要 `LD_LIBRARY_PATH=/home/dsh/.local/libbfc` + `QT_QPA_PLATFORM=offscreen` | `QT_QPA_PLATFORM=offscreen` 即可 |
| 中转代理 | 无 | 家里机开着系统代理 127.0.0.1:7890，socket 测试靠 `trust_env=False` 隔离（rc9 已修） |

---

## 6. 复现命令

```bash
cd /home/dsh/bigfish-council

# 全量
LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen \
  .venv/bin/python -m unittest discover -s tests -t .

# 本轮新增的 23 项（含 rc11 的 25 项，单文件 48 项）
LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen \
  .venv/bin/python -m unittest tests.test_v011_rc11

# 自检与界面冒烟
LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen \
  .venv/bin/python tools/selfcheck.py
LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen \
  .venv/bin/python tools/gui_smoke.py

# 静态检查
.venv/bin/python -m pyflakes bigfish tools tests
```
