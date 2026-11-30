# 回滚说明：v0.1.1-rc11 → v0.1.1-rc10

> rc11 是**纯新增能力**，没有修改任何既有业务逻辑。所以回滚的风险面很小。

---

## 0. 结论先行

| 项 | 要不要动 |
| --- | --- |
| 数据库 | **不用动**。schema 仍是 4，没有 DDL |
| 已有任务 / 审查 / 审批 | 不受影响。rc11 从不写这些表 |
| `meta` 表 | 会多出 `notebook_feed:*` 行。rc10 不认识也无害；想清可以删 |
| 配置 / 密钥 | 不受影响。`ticket.key` 没有轮换 |
| 外部副作用 | **已喂进 Google 笔记本的资料删不掉**（delete 工具不在白名单），只能去网页端手动删 |

## 1. 代码回滚（三种方式）

### 1.1 从 rc10 源码包解包（最保险）

```bash
# 先停服务
python -c "import bigfish; print(bigfish.__version__)"   # 期望 0.1.1-rc10
# 把 rc10 的 bigfish/ tests/ tools/ 覆盖回来
```

### 1.2 git 回退

```bash
cd <仓库>
git log --oneline -3          # 找到 rc11 的提交
git revert <rc11-commit>      # 或者 git checkout <rc10-tag> -- bigfish tests tools
python -c "import bigfish; print(bigfish.__version__)"
```

### 1.3 只关掉新能力（不想退版本）

这是最轻的做法：**不删代码，只是不用它**。

| 手段 | 效果 |
| --- | --- |
| 不设 `BFC_NOTEBOOK_TOKEN` | `feed_task` 直接抛 `NotConfigured`，不发任何请求；GUI 点发送会提示未配置 |
| 不点「喂给 Gemini」按钮 | 完全等价于 rc10 |
| 防火墙层面禁 `notebook.googleapis.com` | 双保险；探测也会失败，但业务不受影响 |

## 2. 数据侧：需要清什么

```sql
-- 看有没有残留（有记录就说明真的喂过）
SELECT key, length(value) AS n FROM meta WHERE key LIKE 'notebook_feed:%';

-- 确认没有任何业务表被 rc11 动过：下面这些数字在喂料前后应完全一致
SELECT 'tasks' AS t, COUNT(*) FROM tasks
UNION ALL SELECT 'task_versions', COUNT(*) FROM task_versions
UNION ALL SELECT 'reviews', COUNT(*) FROM reviews
UNION ALL SELECT 'approvals', COUNT(*) FROM approvals;

-- 想清掉喂料记录（可选，不影响正确性）
DELETE FROM meta WHERE key LIKE 'notebook_feed:%';
```

## 3. 回滚前必须检查的事项

### 3.1 有没有真的喂出去过

```sql
-- 审计表里 notebook.feed 的条目就是已外发的记录
SELECT created_at, target, detail FROM audit WHERE action = 'notebook.feed';
```

**有记录 = 有资料离开过本机。** 回滚不会把 Google 那边的资料收回来，需要人自己去笔记本里删。

### 3.2 审计记录不要删

`audit` 表里的 `notebook.feed` 是「什么时候把哪条任务的哪一版发出去了」的唯一证据。回滚时**保留它**——出问题时要靠它追溯。

### 3.3 回滚后跑一次全量

```bash
LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen \
  .venv/bin/python -m unittest discover -s tests -t .
# 回滚到 rc10 时期望：Ran 367 tests, OK (skipped=1)
```

## 4. 回滚后的退化

| 能力 | rc11 | 回滚到 rc10 |
| --- | --- | --- |
| 把任务快照推进 Gemini Notebook | 有 | **没有**，只能人肉复制粘贴 |
| `notebook-probe` / `notebook-feed` / `notebook-status` | 3 个子命令 | 命令不存在（argparse 直接报错） |
| GUI「喂给 Gemini」按钮 | 有 | 消失 |
| 其余全部功能 | — | **完全不变** |

