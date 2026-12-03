# rc13 复审补丁（派蒙三条边界，本地未发布）

> 状态：**只在本地改了代码与测试，未 push、未打 tag、未发 Release、未部署、未读写任何凭据、未实投 Google。**
> 基线：v0.1.1-rc13（tag 指向 commit `1241550d`）。本补丁不升版本号、不加功能。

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
| 其余 4xx | `RemoteRejected` | True |
| 5xx / 连接失败 / 解析失败 / 读超时 | `BridgeError` / `TransientError` | False |
| JSON-RPC `error` -32700/-32600/-32601/-32602 | `RemoteRejected` | True（请求没进业务层） |
| JSON-RPC `error` 其它（含 -32000） | `RemoteRejected` | False |
| `isError` 文本含 INVALID_ARGUMENT/NOT_FOUND/PERMISSION_DENIED/UNAUTHENTICATED/FAILED_PRECONDITION | `RemoteRejected` | True |
| `isError` 其它 | `RemoteRejected` | False |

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
改动只落在 `bigfish/notebook_bridge.py`、`bigfish/cli.py`、新增 `tests/test_v011_rc13b.py` 与本文件。