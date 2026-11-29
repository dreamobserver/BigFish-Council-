# 迁移说明：v0.1.1-rc9 → v0.1.1-rc10

## 0. 一句话

**数据库不用动。** schema 仍是 v4，`SCHEMA_VERSION` 没改，备份格式也没改。
变的是四处**语义**：审查票的版本归属、恢复失败时的返回值、`/health` 的字段与判定顺序、REST 状态接口的 404 行为。

---

## 1. 为什么没有 schema 迁移

rc10 的七条改动全部在**行为层**，没有新增表、没有新增列、没有改索引：

| 改动 | 落点 | 是否动人数据库结构 |
| --- | --- | --- |
| 审查票版本校验 | `core.py` 事务内的 `if` | 否（`reviews.version` 列 rc3 就有） |
| `allow_stale` 参数 | 函数签名 | 否 |
| `is_open` / `lease_held` | `db.py` property，读内存标志 | 否 |
| 恢复结果诚实性 | `backup.py` 控制流 | 否 |
| `/health` 新字段 | `server.py` 响应体 | 否 |
| REST 404 | `server.py` 抛 `HTTPException(404)` | 否 |
| 轻量状态查询 | `get_task_status_row()`，rc9 已有 | 否 |

验证：

```bash
cd /path/to/bigfish-council
.venv/bin/python -c "
from bigfish.db import SCHEMA_VERSION, BACKUP_FORMAT_VERSION
print(SCHEMA_VERSION, BACKUP_FORMAT_VERSION)"
# rc9 与 rc10 都应输出：4 3
```

## 2. 五处语义变化，逐条说清

### 2.1 审查票会因版本过期被拒

**变化**：`add_review(tid, model, content, version=N)` 中，若 `N != task['current_version']`，抛 `CouncilError`。

**谁受影响**：

| 调用方 | 影响 |
| --- | --- |
| GUI（rc10 起） | 传装载版本，冲突时弹提示并自动刷新 |
| CLI `review` | rc5 起就透传 `--version`，**不受影响** |
| 不传 `version` 的调用方 | 仍按当前版本落票，**行为与 rc9 相同** |

**这意味着什么**：只要你的调用方不传 `version`，升级 rc10 后行为完全不变。这不是一个破坏性变更，是一个**新增的可行保护**——只有明确声明「我审的是 vN」的调用方才享受保护。

想做「审阅和投票严格绑定」的，升级后请开始传 `version`。

### 2.2 恢复失败时可能抛 `RestoreError` 而不是返回 dict

**变化**：`restore_from_bundle()` 在两种情况下现在抛异常，而 rc9 会返回 `{restored: True, ...}`：

1. 恢复后 `db.is_open` 为假（连接没打开）。
2. `finally` 里租约抢不回来。

**谁受影响**：任何 `try: r = restore(...)` 并假设「不抛就是成功」的代码。好消息是抛异常更严格，坏消息是**如果你原来的代码只看返回值不看异常，现在会崩**。

**迁移动作**：

```python
# rc9 的写法（危险）
r = council.restore_from_bundle(path)
print("恢复成功")   # 即使 r 里 lease_held 是 False

# rc10 的正确写法
try:
    r = council.restore_from_bundle(path)
except CouncilError as exc:      # RestoreError 是 CouncilError 的子类
    print("恢复失败或不安全，请人工确认:", exc)
    # 此时服务处于 maintenance，写请求被 503 挡住
else:
    assert r["db_open"] and r["lease_held"]
    print("恢复成功")
```

### 2.3 `/health` 多了两个字段，`degraded` 的含义变宽

**rc9**：`status` 的 `degraded` 只由 `SELECT 1` 失败触发（基本等于「库文件坏了」）。

**rc10**：`degraded` 还覆盖「库没关闭但连接不可用」与「租约不在手上」。

| 字段 | rc9 | rc10 |
| --- | --- | --- |
| `status` | `ok` / `degraded` / `maintenance` | 同，但 `degraded` 覆盖面更宽 |
| `db` | `ok` / `error` | 同 |
| `db_open` | 无 | **新增**，布尔 |
| `lease` | 无 | **新增**，布尔，描述本进程 |
| `maintenance` | 有 | 同 |

**谁受影响**：把 `/health` 的 `status == 'ok'` 当作「能干活」的探针。这个判断在 rc10 依然成立，而且更可靠。反过来说，如果你有告警规则是「`degraded` 就 paging」，升级后可能会因为租约抖动多响几次——建议先观察一周再调阈值。

**判定顺序**：`maintenance` 优先于 `degraded`。维护期不会因为租约暂时不在就报成故障。

### 2.4 REST 状态接口对不存在的任务返回 404

**rc9**：`GET /api/v1/tasks/{id}/status` 对不存在的任务 → `get_task` 抛 `CouncilError` → 全局 handler 转成 400。

**rc10**：走 `get_task_status_row()`，返回 `None` 时抛 `HTTPException(404, "任务不存在")`。

**谁受影响**：客户端如果按 400 分支处理「任务不存在」，升级后要加 404 分支。MCP 侧同理由 `isError` 内容变化（文案仍是「任务不存在」）。

### 2.5 恢复失败后服务会停在维护态，不会自己恢复

**变化**：恢复失败（重开失败 / 租约抢不回来）之后，进程**保持在 maintenance**，所有写请求继续回 503，直到人工处理。rc9 会静默退维护、装成没事。

**另外**：失败的恢复现在不再留下锁文件句柄（RC10-FIX-1）。这条对升级无感，但如果你之前遇到过「恢复失败后连重试都做不了、非得重启进程」，那就是这个缺陷。

**迁移动作**：如果你的自动化脚本里有类似 `restore && echo ok` 的串联，注意失败时它停在维护态，需要显式重启进程（维护态是进程内 `_maint_depth`，不落库）才能解除——没有 CLI 解除命令。
## 3. 升级步骤

```bash
cd /path/to/bigfish-council

# 1) 停服务（GUI 和 headless 都要停，否则锁冲突）
#    任务管理器 / pkill -f 'bigfish --headless'

# 2) 备份（rc10 没改备份逻辑，但升级前总该备一次）
.venv/bin/python -m bigfish.cli export ./backup-before-rc10.zip
.venv/bin/python -m bigfish.cli inspect ./backup-before-rc10.zip

# 3) 换代码（解包 rc10 源码包，覆盖 bigfish/ tests/ tools/）
.venv/bin/python -c "import bigfish; print(bigfish.__version__)"
# 期望：0.1.1-rc10

# 4) 确认 schema 没变
.venv/bin/python -c "from bigfish.db import SCHEMA_VERSION; print(SCHEMA_VERSION)"
# 期望：4

# 5) 跑测试
LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen \
  .venv/bin/python -m unittest discover -s tests -t .
# 期望：Ran 367 tests, OK (skipped=1)

# 6) 起服务并看 /health 的新字段
.venv/bin/python -m bigfish --headless --data-dir ./data --port 3096 &
curl -s http://127.0.0.1:3096/health
# 期望：{"status":"ok",...,"db_open":true,"lease":true,...}
```

**如果第 6 步看到 `lease: false`**：说明有别的进程还握着写者租约。检查是不是上一版没停干净（`ps` 找 `bigfish` 进程）。

## 4. 依赖变化

**无。** `requirements.txt` 与 `requirements.lock` 都没动。rc10 不引入任何新的第三方包。

## 5. 降级到 rc9

见 [ROLLBACK-v0.1.1-rc10.md](ROLLBACK-v0.1.1-rc10.md)。核心是：**数据不用回滚**（schema 没变），只换代码。

唯一要注意的是：rc10 期间如果操作者用旧页面投过票，那些票在 rc9 里看起来完全正常（rc9 不校验版本）。所以**回滚前先导出一次审查记录**，人工核对有没有落错版本的票。

```bash
.venv/bin/python -m bigfish.cli audit-export ./audit-after-rc10.zip
```

## 6. 跨版本

| 场景 | 结果 |
| --- | --- |
| rc9 库 → rc10 打开 | 直接可用，无需迁移 |
| rc10 库 → rc9 打开 | 直接可用（schema 相同） |
| rc8 及更早的库 → rc10 | 走原有的 v1→v2→v3→v4 迁移链，与 rc9 完全相同 |
| rc10 备份在 rc9 上恢复 | 可以，备份格式未变（BACKUP_FORMAT_VERSION=3） |
