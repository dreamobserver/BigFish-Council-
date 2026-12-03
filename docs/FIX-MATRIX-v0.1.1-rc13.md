# rc13 修复总表

> 版本 0.1.1-rc13　日期 2026-12-03
> 本轮**只修三件事，不加功能**：投递失败后的恢复、每次投递一个独立编号、不许把失败说成「已发送」。
> 状态口径：**已验证（Linux）** = 平台 A 430 项全绿；**未验证** = 只剩真实 Google 令牌那一项（平台 B 与 CI 本轮已补齐）。

审计出处：用户 m16504 对 rc12 的判定——主流程可继续用，Notebook 外发不签收，三条问题集中在「投递失败之后」。

---

## 一、三条修复与处置

| ID | 级别 | 问题（原审计口径） | 修改文件 | 方案 | 回归测试 | 状态 |
| --- | --- | --- | --- | --- | --- | --- |
| RC13-01 | 严重 | 先写 pending 再读令牌：没配令牌时**一个字都没发**，却把这一稿记成「待核对」，补好配置后普通发送仍被拦 | `bigfish/notebook_bridge.py` | 令牌读取提到占位**之前**；异常分两类——确定没发出去（`NotConfigured`/`AuthError`/`ToolNotAllowed`/`RemoteRejected`）记 `failed` 且允许直接重试，可能已发出（网络中断/5xx/响应解析失败）才记 `unknown` 等人工核对 | `TestConfigFailureIsRetryable` 5 项 | 已验证（Linux） |
| RC13-02 | 严重 | 同任务同笔记本的**不同稿**仍可能同时在途；晚回来的旧结果或旧状态查询会覆盖新记录 | `bigfish/notebook_bridge.py`、`bigfish/cli.py` | 每次投递发 `delivery_id`（`dl-` + 12 hex）；占位与判断同一事务、存在 pending 即拦；新增 `_settle()` 只写自己那一次的记录 | `TestDeliveryIdentity` 5 项 | 已验证（Linux） |
| RC13-03 | 一般 | 远端明确失败或返回空结果时，桥仍给 `fed=True`；GUI 以「已发送」开头，CLI 退出码 0 | `bigfish/notebook_bridge.py`、`bigfish/gui.py`、`bigfish/cli.py` | 新增 `RemoteRejected`；空响应判 `unknown`；`fed` 只在「远端受理且本次结算被采纳」时为真；新增退出码 `0/3/4`；GUI 按 failed/stale/needs_review/fed/skip 五分支显示 | `TestNoFalseSent` 5 项 | 已验证（Linux） |

合计新增 **15 项测试**，rc12 的 415 项一条未删、一条未放宽。全量 415 → **430**。

---

## 二、逐条代码位置

### 2.1 RC13-01　配置失败不许把同一稿钉死

rc12 的顺序（`bigfish/notebook_bridge.py` `feed_confirmed`）：

```
_reserve()      # 先写 pending 占位
load_token()    # 再读令牌 ← 没配就在这里抛 NotConfigured
```

结果是：一条请求都没发出去，库里却留着 `state=pending` 的记录。下一次 `plan_feed()` 看到 pending → `needs_review=True` → 普通 `notebook-feed` 直接被拦，只能 `--force`。

rc13 改成：

```python
injected = transport is not None
if not injected:
    token, origin = load_token()        # 读令牌在占位之前
    transport = McpTransport(token, timeout=60.0)
verdict, prev, delivery_id = _reserve(...)
```

并且把异常分成两堆：

```python
definitive = isinstance(exc, (NotConfigured, AuthError, ToolNotAllowed,
                              RemoteRejected))
rec = {... "state": STATE_FAILED if definitive else STATE_UNKNOWN,
       "definitive": definitive ...}
```

「确定没发出去」和「可能已经发出去」的正确反应完全不同：前者应该让人改完配置直接重试，后者必须先到笔记本里核对、绝不自动重发。rc12 把两种都记成 pending，等于把前者也当成了后者。

### 2.2 RC13-02　每次投递一个独立编号

`_reserve()` 现在返回三元组 `(verdict, 旧记录, delivery_id)`，占位记录里的编号形如 `dl-1a2b3c4d5e6f`。判断规则也收紧了一条：**只要存在 pending 记录就返回 review，不管正文是否相同**。

```python
if not force:
    if state == STATE_PENDING:
        return "review", rec, ""          # 另一次在途，不管同不同稿
    if same and state in (STATE_SENT, STATE_READABLE):
        return "skip", rec, ""
    if same and state == STATE_UNKNOWN:
        return "review", rec, ""
```

rc12 只在「同稿」时挡住并发，不同稿会各建一份资料。

结算改成只认自己的编号：

```python
def _settle(council, tid, notebook, delivery_id, rec):
    with council.db.tx() as c:
        cur = _load_record(...)
        if delivery_id and cur.get("delivery_id") != delivery_id:
            return False                  # 已被后一次投递顶掉
        ...写回或删除...
        return True
```

`feed_confirmed` 的成功路径：`applied = _settle(...)`，`fed = state in (SENT, READABLE) and applied`。旧结果回来时 `applied=False`，返回里带 `stale=True` 和一句「期间有更新的投递，本次结果已作废」。`confirm_source()`（`notebook-status --refresh`）走同一套：复查期间有新投递占了位，就丢弃这次复查结果，而不是让旧状态覆盖新记录。

历史记录的兼容：rc12 之前写下的记录没有 `delivery_id`，`_settle` 拿到的编号是空串，`if delivery_id` 为假 → 照旧写回。也就是老数据不会被这条新规则锁死。

### 2.3 RC13-03　失败就是失败

新增异常 `RemoteRejected(BridgeError)`，表示「请求到了远端，但远端明确拒绝，什么都没建出来」。三处触发：

- `_post()` 收到 HTTP 4xx（401/403 已先归为 `AuthError`）；
- JSON-RPC 响应里有 `error`；
- `tools/call` 返回 `isError: true`。

5xx、连接中断、响应解析失败仍然是普通 `BridgeError`（可能已经发出去了）。

失败与不确定分开记账：

| 情形 | 状态 | `fed` | GUI 文案 | CLI 退出码 |
| --- | --- | --- | --- | --- |
| 远端报告 FAILED | `failed` | False | 「失败（没有发出可用资料）」 | 4 |
| 远端拒绝 / 凭据错 / 没配令牌 | `failed` | False | 「失败…」 | 4（抛异常时 2） |
| 空响应、没拿到资料名 | `unknown` | False | 「待核对（不能当作已发送）」 | 3 |
| 网络中断（可能已发） | `unknown` | False | 「待核对…」 | 3 |
| 结算被后一次投递顶掉 | 记录归新的那份 | False | 「结果作废」 | 3 |
| 同稿已投过 | 不变 | False | 「跳过」 | 0 |
| 远端受理 / 可读 | `sent` / `readable` | True | 「已发送：v…」 | 0 |

退出码集中在一个函数里，避免 CLI 两个子命令各写一套：

```python
EXIT_OK, EXIT_NEEDS_REVIEW, EXIT_FAILED = 0, 3, 4
def exit_code_for(out):
    if out.get("failed") or out.get("state") == STATE_FAILED: return EXIT_FAILED
    if out.get("stale") or out.get("needs_review") or out.get("busy"):
        return EXIT_NEEDS_REVIEW
    return EXIT_OK
```

GUI 的 `_on_done` 原来是 `if fed: 已发送 / elif: 跳过 / else: 已发送`——最后那个兜底分支就是「调用返回了就当发出去了」。现在按上面那张表分五支，兜底改成「结果不明」。

---

## 三、没做的事

- **没有加任何新功能**。没有新工具、没有新状态、没有新命令（`notebook-feed --force` 与 `notebook-status --refresh` 是 rc12 就有的）。
- **没有碰 Google 的接口**。桥能做的到此为止：远端 STATUS 由 Google 决定，本地只负责不再说谎。
- **真实令牌下的端到端投递仍未做**（需要用户给 OAuth 令牌）。用户给的验收标准是三条：远端变成可读、正文与预览一致、再发同稿不会多一份。这三条只能在真账号上验。
- **平台 B（Windows 真机）已复跑**：`Ran 430 tests in 193.342s` + `OK (skipped=1)`，同机 selfcheck 16/16、gui_smoke 9/9；CI run `47168278882` 五 job 全 success，Windows 两档 430 全绿（198.791s / 213.216s）。见 TEST-REPORT 第 6 节。
