# 回滚说明：v0.1.1-rc10 → v0.1.1-rc9

## 0. 结论先行

**数据侧什么都不用做。** schema 未变、备份格式未变、密钥文件未变、执行票派生未变。
回滚 = 换回旧代码 = 停服务 → 覆盖 `bigfish/` `tests/` `tools/` → 起服务。

唯一需要人工看一眼的是：**rc10 期间投过的票**。

---

## 1. 代码回滚（三种方式）

### 1.1 从源码包解包（最保险，不碰 git）

```bash
cd /path/to
unzip -q bfc-src-v011rc9.zip -d /tmp/rc9
# 确认版本
/tmp/rc9/bigfish/__init__.py   # 应含 __version__ = "0.1.1-rc9"

cd /path/to/bigfish-council
# 停服务后执行
cp -a bigfish tests tools /tmp/rc10-backup/    # 先留一份现场
cp -a /tmp/rc9/bigfish /tmp/rc9/tests /tmp/rc9/tools ./
.venv/bin/python -c "import bigfish; print(bigfish.__version__)"
# 期望：0.1.1-rc9
```

### 1.2 git revert（rc10 是一个提交的话）

```bash
cd /path/to/bigfish-council
git log --oneline -3         # 找到 rc10 那个提交
git revert --no-edit <rc10-commit>
# 或者直接切回 tag
git checkout v0.1.1-rc9 -- bigfish tests tools
```

### 1.3 只回滚最危险的那一条

如果只是想关掉版本校验（不想整体降级），改一处即可：

```python
# bigfish/gui.py  save()
# 把 version=loaded_version 删掉，退回 rc9 的行为
self.win.council.add_review(tid, model, content, verdict, kind="vote")
```

**不推荐**。这等于把「票可能投给没读过的版本」重新打开，而 rc9 里这个洞是真实存在且被复现过的。

## 2. 数据侧：什么都不用做

| 项目 | rc10 改了吗 | 回滚要做吗 |
| --- | --- | --- |
| schema（表/列/索引） | 否，仍 v4 | 否 |
| 备份格式 | 否，仍 3 | 否 |
| 密钥文件 `secrets/ticket.key` | 否 | 否 |
| 执行票派生算法 | 否 | 否 |
| 恢复 epoch | 否 | 否 |
| 现有票/任务/审查行 | 否 | 否 |

验证 schema 未变：

```bash
.venv/bin/python -c "from bigfish.db import SCHEMA_VERSION, BACKUP_FORMAT_VERSION; print(SCHEMA_VERSION, BACKUP_FORMAT_VERSION)"
# rc9 与 rc10 都是：4 3
```

## 3. 回滚前必须检查的事项

### 3.1 rc10 期间有没有投过票

这是**唯一**真正需要看的。rc10 拦下了「旧页面投给新版本」的票，回滚后这个拦截消失——但**已经被拦下的票不会凭空出现**，所以问题不是「回滚会产生错票」，而是「rc10 运行期间有没有本该被拦、却因为某种原因落进去的票」。

```bash
# 导出审查记录，人工看有没有 version 与 current_version 不符的
.venv/bin/python -m bigfish.cli audit-export ./audit-before-rollback.zip

# 或者直接查库
.venv/bin/python - <<'PY'
import sqlite3
c = sqlite3.connect('data/council.db')
rows = c.execute('''
  SELECT r.task_id, r.version, t.current_version, r.model, r.verdict
  FROM reviews r JOIN tasks t ON t.id = r.task_id
  WHERE r.kind = 'vote' AND r.version <> t.current_version
''').fetchall()
print('版本不符的票:', rows)
PY
```

**如果结果非空**：说明这些票是在任务被改版之后投的。回到 rc9 后它们的语义仍是「对那个版本投的票」，不会自动失效——但 rc9 的 `_recompute_review` 只算当前版本的票，所以它们本来就不参与审批。真正的风险是**当前版本上是否有「没被读就投的票」**，这个从数据里看不出来，只能问人。

### 3.2 服务是否处于维护态

```bash
curl -s http://127.0.0.1:3096/health | python3 -m json.tool
```

| 看到什么 | 意味着 | 回滚前要做什么 |
| --- | --- | --- |
| `"maintenance": true` | rc10 保留了维护态（因为租约没抢回来） | **先人工确认库是好的**，再回滚；否则 rc9 起不来或起来也是坏的 |
| `"db_open": false` | 连接是关的 | 同上，可能上一次恢复没完成 |
| `"lease": false` | 有别的进程握着租约 | 先找到那个进程，否则 rc9 也抢不到 |
| `"status": "ok"` | 一切正常 | 直接回滚 |

**这条很重要**：rc10 的改动之一就是「恢复失败后保留维护态」。如果你正好在一个失败恢复之后想回滚，直接换代码会让 rc9 在维护态下启动，然后你会发现什么都写不进去——而且 rc9 的 `/health` 不显示 `db_open`/`lease`，排查更难。

### 3.3 有没有依赖 `/health` 的新字段

如果你的监控/脚本读了 `db_open` 或 `lease`，回滚后会 `KeyError` 或拿到 `None`。检查：

```bash
grep -rn 'db_open\|lease_held' --include=*.py --include=*.sh --include=*.ps1 . | grep -v '.venv'
```

## 4. 回滚验证

```bash
cd /path/to/bigfish-council

# 版本
.venv/bin/python -c "import bigfish; print(bigfish.__version__)"
# 期望：0.1.1-rc9

# 测试
LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen \
  .venv/bin/python -m unittest discover -s tests -t .
# 期望：Ran 346 tests in ~176s / OK (skipped=1)
```

注意用例数会从 367 掉回 346（rc10 的 21 项随代码一起消失，这是**正常的**，不是测试被删）。

起服务后：

```bash
curl -s http://127.0.0.1:3096/health
# rc9 的响应没有 db_open / lease，这是预期的
# {"status":"ok","service":"bigfish-council","version":"0.1.1-rc9",...}
```

## 5. 回滚后已知会退化的行为

| 行为 | 回滚后的样子 |
| --- | --- |
| 旧页面投票 | **重新可以投给新版本**（rc9 不校验） |
| 恢复失败 | **重新可能误报成功**（租约失败被吞、维护态被解除） |
| `/health` 的 `degraded` | 只反映 `SELECT 1`，连接关闭 / 租约丢失看不出来 |
| 审批页 | 200 条以上的草稿会重新把待审批挤掉 |
| 监控页 | 重新刷新两次 |
| 状态轮询 | 重新跑 6 条 SQL |
| 恢复失败后的锁 | **重新占着写者租约不放**（RC10-FIX-1 退回）：失败后 `council.db.access.lock` 句柄常驻，Windows 上重试恢复或删数据目录都要先重启进程 |

如果你回滚是因为 rc10 引入了新问题，而不是因为要整批退回，建议**只回滚出问题的那一条**（见 §1.3 的思路），而不是全部退回。

## 6. 紧急情况：服务起不来

如果换回 rc9 后服务起不来，按这个顺序查：

1. **锁文件**：`data/council.db.access.lock`。rc10 的实例可能没退干净就持着锁。`ps` 找 `bigfish` 进程，杀掉再起。
2. **维护态残留**：维护态是**进程内**的 `_maint_depth`（`bigfish/db.py:312-330`），不落库。所以「停干净 → 重新起」就自动解除，没有单独的解除命令。若重启后仍报「正在维护」，说明还有另一个进程握着它，回到第 1 步查进程。
3. **备份**：`data/council.db.prerestore` 是上一次恢复前的原库，可以直接改名回 `council.db` 试。

最后兜底：从 `backup-*.zip` 恢复（rc9 的恢复逻辑与 rc10 相同，只是没有租约检查）。
