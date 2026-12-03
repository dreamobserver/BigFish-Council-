# rc13 迁移说明

> 版本 0.1.1-rc13　日期 2026-12-03
> **schema 仍然 4，没有 DDL，没有迁移函数。** 本轮只改了 `meta` 表里一条 JSON 的字段含义。

---

## 1. 数据库

| 项 | rc12 | rc13 |
| --- | --- | --- |
| `SCHEMA_VERSION` | 4 | 4 |
| 表结构 | 12 张 | 12 张（未动） |
| 索引 | 未动 | 未动 |
| `bigfish/db.py` | — | **零改动** |

从 rc12 升到 rc13：直接换代码即可，不需要 `migrate`，也不会有「版本比代码新」的拒绝。

## 2. `meta` 里那条记录

键没变，仍是：

```
notebook_feed:<task_id>:<notebook>
```

值是多了一个字段的 JSON：

```json
{
  "state": "pending",
  "sha256": "…",
  "chars": 1234,
  "version": 2,
  "notebook": "notebooks/abc123",
  "delivery_id": "dl-1a2b3c4d5e6f",
  "started_at": 1796…,
  "at": 1796…
}
```

- `delivery_id` / `started_at` 是 rc13 新增；
- 其余字段含义与 rc12 相同；
- **没有写入 schema 版本号**，所以旧库打开后不会被判成「需要迁移」。

## 3. 旧记录的兼容

rc12 及以前写下的记录**没有 `delivery_id`**。代码里三处都做了兼容：

| 位置 | 行为 |
| --- | --- |
| `_settle()` | `if delivery_id and cur.get(...) != delivery_id` —— 传进来的编号是空串时条件为假，照旧写回 |
| `confirm_source()` | `delivery_id = str(rec.get("delivery_id") or "")` —— 空串照样能复查并写回 |
| `plan_feed()` | 只看 `state` / `sha256`，不看编号 |

所以升级后第一次对老记录做复查/重发，不会因为「编号缺失」被拒绝。

## 4. 语义变化（会影响人的操作习惯）

| # | 变化 | 之前 | 之后 |
| --- | --- | --- | --- |
| 1 | 没配令牌就发 | 留下 pending，之后普通发送被拦 | 一个字都不写，配好直接重发 |
| 2 | 凭据错 / 远端 4xx | 记 pending（待核对） | 记 `failed`，可直接重试 |
| 3 | 有 pending 时发不同稿 | 允许，两份同时在途 | 拒绝，提示先核对 |
| 4 | 旧结果/旧复查回来 | 覆盖新记录 | 丢弃并标 `stale` |
| 5 | CLI 退出码 | 一律 0 | 0 / 3 / 4（见 SECURITY-REVIEW 4.3） |

## 5. 回滚

不需要数据迁移就能退回 rc12：rc12 读这条 JSON 时只会忽略 `delivery_id` / `started_at` 两个多出来的键。
具体步骤与退化表现见 `docs/ROLLBACK-v0.1.1-rc13.md`。

## 6. 升级检查清单

```bash
# 1. 换代码后先确认版本
python -m bigfish.cli overview          # 页头应为 0.1.1-rc13

# 2. 确认 schema 没被要求迁移
python -m bigfish.cli inspect <某个备份.zip>   # schema_version 应为 4

# 3. 看一眼现有投递记录（只读）
python -m bigfish.cli notebook-status <task_id>
```

## 7. 不需要做的事

- 不需要重建数据库；
- 不需要重新签发执行器令牌；
- 不需要重跑备份恢复；
- 不需要清理 `meta` 里的旧记录（它们会被新逻辑正常处理）。
