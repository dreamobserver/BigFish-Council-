# rc13 复审补丁（派蒙三条边界，本地未发布）

> 状态：**未打 tag、未发 Release、未部署、未读写任何凭据、未实投 Google。**
> 基线：v0.1.1-rc13（tag 指向 commit `1241550d`）。本补丁不升版本号、不加功能。
>
> 本文档记录两轮：第 1 轮（派蒙 rc13 复审三条边界，§1–§6）与第 2 轮（PR #3 复审三项 P1 + 两项 P2，§7）。**当前代码以 §7 为准**，§2.3 的分类表已按第 2 轮收紧后的语义改写。

## 1. 为什么有这一轮

派蒙独立复审 rc13 时认可三项主修方向，但指出三个边界仍然会漏：

| 编号 | 问题 | 后果 |
| --- | --- | --- |
| ① | rc12 升级来的投递记录没有 `delivery_id`，结算时「空 ID 跳过比较」等于不做 CAS | 旧查询晚到会覆盖 rc13 的新占位记录 |
| ② | `urlopen`/`read` 的 `TimeoutError`、响应截断不是 `BridgeError` | 逃出结算分支，记录永久停在 `pending`，之后每次发送都被「在途」挡住 |
| ③ | 所有 HTTP 4xx、JSON-RPC `error`、MCP `isError` 都当成「没建」 | 408/429 这类「可能已经执行」的情况被误判成可以重试，导致重复资料 |

另外顺带查了 CLI 退出码：原来所有异常一律 `2`，把「没发出去」和「不知道发没发出去」混成一档。

## 2. 改了什么（`bigfish/notebook_bridge.py`）

### 2.1 旧记录也能做 CAS（`_record_fingerprint` / `_settle`）

- `_settle(council, tid, notebook, delivery_id, rec, base=None)` 分两条路：
  - 记录里有 `delivery_id`：只有和本次投递的编号相同才写，否则返回 `False`；
  - 记录里没有 `delivery_id`（rc12 遗留）：必须传入事务内读到的 `base`，用整条记录的 JSON 指纹比对，相等才写；**既没有编号又没有 base 一律拒绝落盘**。
- `confirm_source()` 现在先读记录，把那份原记录作为 `base` 传给 `_settle()`。旧查询晚到时会因为指纹对不上而返回 `applied=False, stale=True`，不会覆盖新占位。

### 2.2 任何异常都必须结算

- 新增 `TransientError(BridgeError)`（第 111 行），默认 `definitive=False`。
- `_post()` 的 `except Exception` 兜底把读超时、连接重置、`IncompleteRead` 统一转成 `TransientError`（第 202 行）。
- `feed_confirmed()` 的异常分支从 `except BridgeError` 改成 `except Exception`：非 `BridgeError` 先写 `unknown` 再抛 `TransientError`，绝不会留在 `pending`。
- 成功路径里 `get_source` 状态探测同样 `except Exception` → 记 `unknown`。
- `confirm_source()` 探测失败时：终态（可读/失败）保持，其余降为 `unknown`，并带 `needs_review`/`reason`。

### 2.3 「确定没执行」才允许正常重试

`BridgeError` 家族新增 `definitive` 标记，只有 `True` 才允许当作「没建、可重试」：

| 情况 | 分类 | definitive |
| --- | --- | --- |
| 没配令牌 / 401 / 403 | `NotConfigured` / `AuthError` | True |
| 工具不在白名单 | `ToolNotAllowed` | True |
| HTTP 408 / 429 | `RemoteRejected(definitive=False)` | **False** |
| 其余 4xx（400/404/405/406/413/414/415/422 之外，如 418/409/410） | `RemoteRejected` | **False**（第 2 轮收紧） |
| 5xx / 连接失败 / 解析失败 / 读超时 | `BridgeError` / `TransientError` | False |
| JSON-RPC `error` -32700/-32600/-32601/-32602 | `RemoteRejected` | True（请求没进业务层） |
| JSON-RPC `error` 其它（含 -32000） | `RemoteRejected` | False |
| `isError` + **结构化**错误码命中 INVALID_ARGUMENT/OUT_OF_RANGE/NOT_FOUND/PERMISSION_DENIED/UNAUTHENTICATED/FAILED_PRECONDITION/UNIMPLEMENTED | `RemoteRejected` | True |
| `isError` 只有自由文本（哪怕写着 INVALID_ARGUMENT）或其它码 | `RemoteRejected` | False（第 2 轮收紧） |

判据是「有没有证据表明请求根本没执行」，不是「返回码是不是 4xx」。

## 3. CLI 退出码

| 码 | 含义 | 谁给的 |
| --- | --- | --- |
| 0 | 已送达 / 明确跳过 | `exit_code_for(out)`、`exit_code_for_record(rec)` |
| 2 | 确定没生效（配置/参数问题，改完可重试） | `exit_code_for_error(exc)`，`definitive=True` |
| 3 | 不确定有没有生效（在途/待核对/复查被顶掉/结果不明） | `exit_code_for_error()` 的 `definitive=False`；记录的 `unknown`/`pending`/`stale` |
| 4 | 远端明确失败（资料可能建了但坏了） | 记录的 `failed` |

`notebook-feed` 与 `notebook-status` 两处 `except NB.BridgeError` 都改成走 `NB.exit_code_for_error(exc)`。

## 4. 测试

新增 `tests/test_v011_rc13b.py`，**24 项**，全程离线（假 transport + `mock.patch.object(NB.urllib.request, 'urlopen', ...)`）：

| 类 | 项数 | 覆盖 |
| --- | --- | --- |
| `TestLegacyRecordCas` | 4 | rc12 老记录正常复查；探测途中被新占位顶掉不覆盖；无 ID 无 base 拒写；base 指纹 CAS |
| `TestUnexpectedException` | 5 | TimeoutError / IncompleteRead → unknown；晚到错误不覆盖新投递；探测超时 → unknown；探测超时不下调终态 |
| `TestRetryClassification` | 9 | 默认 flag、408/429、400、500、-32602、-32000、isError 两种文本 |
| `TestExitCodes` | 6 | pending→3；unknown/failed/stale；busy 不联网；异常分档；CLI 超时→3；CLI 未配置→2 |
| `tests/test_v011_rc13c.py`（第 2 轮） | 18 | 见 §7.5 |

跑法（Linux 需要 GL 库，否则 GUI 用例导入失败）：

```bash
cd bigfish-council
# Linux 无显示器时先补 GL 库（Windows 不需要），路径按本机实际情况填：
export LD_LIBRARY_PATH=<GL 库目录> QT_QPA_PLATFORM=offscreen
.venv/bin/python -m unittest tests.test_v011_rc13b          # 24 项
.venv/bin/python -m unittest discover -s tests -t .        # 全量
```

## 5. 待验项（这些没做，不要当成已验证）

1. **真实 Google 令牌端到端**：没有令牌，本轮全部是离线验证。真投递仍需 `BFC_NOTEBOOK_TOKEN`，并核对「远端可读 / 正文与预览一致 / 同稿重发不加资料」。
2. **GUI 真窗口人工验收**：只跑了离屏 `tools/gui_smoke.py`。
3. **Windows 真机与 CI**：本轮没推，451 项只在 Linux 跑过；Windows 侧需按 rc13 的跑法复跑。
4. **exe 打包**：仍未做。
5. 代码注释里引用的 `docs/NOTEBOOK-BRIDGE.md` 在仓库里不存在（悬空引用），本轮未创建、未改注释。

## 6. 边界声明

本轮没有改数据库 schema（仍 v4）、没有新增对外工具、没有改 MCP 工具集、没有动审批与执行票逻辑；
第 1 轮改动落在 `bigfish/notebook_bridge.py`、`bigfish/cli.py`、`tests/test_v011_rc13b.py` 与本文件；
第 2 轮改动落在 `bigfish/notebook_bridge.py`、新增 `tests/test_v011_rc13c.py`、`tests/test_v011_rc13b.py` 与 `tests/test_v011_rc13.py`（仅旧断言随规则收紧同步）与本文件。

## 7. PR #3 复审（第二轮）：三项 P1 + 两项 P2

派蒙复审第 1 轮补丁后，认可方向但指出三项 P1 仍未闭合。本轮按「宁可记 unknown，不要猜」的原则全部收紧。

### 7.1 P1-1：不再靠错误文本判断「请求没执行」

- `RemoteRejected.definitive` 的**默认值从 True 改为 False**（fail-closed）。以后新增的 4xx/工具错误分支什么都不传时，默认就是「可能已执行」。
- 删除 `_PRE_EXEC_MARKERS` 与 `_definitive_tool_error(text)`：文本匹配无法区分「参数错」和「先写成功、后参数错」。
- 新增 `_tool_error_code(result)`：只从 `structuredContent`，或**能解析成 JSON** 的 text 块里取 `error.code` / `error.status` / `code` / `status`（含 `source.error`）；`google.rpc.Code.INVALID_ARGUMENT` 会归一化成 `INVALID_ARGUMENT`。命中 `_TOOL_PRE_EXEC_CODES` 才允许 `definitive=True`。
- HTTP 4xx：只有 `_HTTP_PRE_EXEC = {400, 404, 405, 406, 413, 414, 415, 422}` 显式 `definitive=True`；418/409/410 等默认 False；408/429 保持 False。

### 7.2 P1-2：远端返回异常结构也要结算

- `_text_of`：`content` 不是 list 时返回空串，不再抛 `TypeError`（`{'content': 5}` 这一类）。
- `_parse_source`：只收字符串字段（`_str_fields`）；`state` 存在但不是字符串时打 `__bad_state__` 标记，上层判为结构异常。
- 新增 `_interpret_result(result, transport, injected)`，把「解析 + 状态机 + PROCESSING 追查」收成一段；`feed_confirmed` 用 `try` 包住，任何异常都写 `STATE_UNKNOWN`（`error=UnparseableResult`，**保留 delivery_id**）后抛 `TransientError`。
- `_post` 对非 dict 的 `result` 直接抛 `TransientError`：结构异常等于「不知道跑没跑」。
- 结果：`{'content': 5}`、`state` 是 dict、`result` 是 list 都**不再留在 pending**，也不会自动重发；`plan_feed` 给 `needs_review=True`。

### 7.3 P1-3：同一个 delivery_id 下的并发复查

- `_settle`：编号相同且调用方传了 `base` 时，**再比较一次整条记录的指纹**；不同就返回 False。
- 晚到的 `confirm_source` 拿到 False 后只回读当前记录并返回 `stale=True`，不覆盖新结论；退出码 3。

### 7.4 P2 两项

- `_reserve`：只要记录是 `STATE_UNKNOWN`，**不论正文是否相同**都返回 `review`，只能 `--force` 越过（换稿重发同样可能在远端多一份）。
- `exit_code_for`：`stale` 先判 → 3，不再被 `failed` 抢成 4。

### 7.5 第 2 轮测试（`tests/test_v011_rc13c.py`，18 项，离线）

| 类 | 项数 | 覆盖 |
| --- | --- | --- |
| `TestErrorClassification` | 7 | 纯文本（即使写了 INVALID_ARGUMENT）不算证据；结构化 INVALID_ARGUMENT 算；INTERNAL 不算；`google.rpc.Code.X` 归一化；418 不算；白名单 415 算；`result` 非 dict → `TransientError` |
| `TestMalformedResponseSettles` | 5 | `content` 非 list → unknown 且保留 delivery_id；不自动重发；`name` 非字符串不判 readable；`state` 非字符串按结构异常；空响应 unknown |
| `TestConcurrentConfirm` | 3 | 同 ID 旧 base 写不进；探测超时不能覆盖并发写入的 readable；`stale` 时返回当前记录 |
| `TestReserveAndExit` | 3 | unknown 阻止不同正文；`--force` 可越过；stale 退出码优先于 failed |

同时把 4 条旧断言改到收紧后的语义（改的是被测规则本身，没有放宽断言）：

| 文件 | 用例 | 变化 |
| --- | --- | --- |
| `tests/test_v011_rc13b.py` | `test_default_flags` | `RemoteRejected` 默认改为 False，另断言显式 True 仍生效 |
| `tests/test_v011_rc13b.py` | 原 `test_iserror_invalid_argument_is_definitive` → `test_iserror_plain_text_is_ambiguous` | 纯文本不再算 definitive |
| `tests/test_v011_rc13b.py` | `test_error_codes_split_by_uncertainty` | 只有显式 `definitive=True` 才是 2，默认 3 |
| `tests/test_v011_rc13.py` | `test_remote_rejection_is_definitive` | 注入异常改为显式 `definitive=True`（模拟真正的分发前拒绝） |

### 7.6 验证

| 项 | 结果 |
| --- | --- |
| `tests.test_v011_rc13c` | `Ran 18 tests / OK` |
| rc11 + rc13 + rc13b + rc13c | `Ran 105 tests / OK` |
| 全量 `unittest discover` | `Ran 472 tests in 163.862s / OK (skipped=1)`，exit 0 |
| pyflakes | 见提交说明（本轮跑过，零输出） |
| GitHub CI（run 47312811190，5 job） | 全 success：ubuntu py3.11/py3.13、windows py3.11/py3.13、边界自检 |
| CI / windows-latest py3.11（job 144972194556） | `Ran 472 tests in 204.076s / OK (skipped=1)`，随后 selfcheck 16/16、gui_smoke 9/9 |

本地那行 `163.862s` 是在 Linux 容器里跑的；上面的 204.076s 是 CI 的 Windows 跑分，两者都是 472 项、都只跳过 1 项（真联网探测 Google MCP）。

### 7.7 仍未做（不要当成已验证）

1. 真实 Google 令牌端到端投递（本轮不读凭据、不实投）。
2. Windows 真机与 CI 双平台（本轮只在本机 Linux 跑）。
3. GUI 真窗口人工验收、exe 打包。