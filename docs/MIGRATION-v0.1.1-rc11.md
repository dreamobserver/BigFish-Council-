# 迁移说明：v0.1.1-rc10 → v0.1.1-rc11

> 目标：升级后旧库能直接打开，数据一条不少，**不需要任何 DDL**。

---

## 0. 一句话

**schema 不变，仍然是 4。** 升级就是换代码 + 跑测试，库里什么都不用动。

```bash
# 升级前后都应该是这一行
python -c "import sys; sys.path.insert(0,'.'); from bigfish.db import SCHEMA_VERSION; print(SCHEMA_VERSION)"
# 4
# 或者直接问库本身
python -c "import sys; sys.path.insert(0,'.'); from bigfish.config import Settings; from bigfish.runtime import open_council; s=Settings.load('<你的目录>'); db,c=open_council(s); print(db.schema_version())"
# 4
```

## 1. 为什么没有 schema 迁移

rc11 需要持久化的东西只有一件：**「某条任务喂到哪一版了」**。

这件事完全落在已有的通用键值表 `meta` 里：

```text
meta(key='notebook_feed:<task_id>', value=<JSON>)
  → {"notebook": "notebooks/xxx", "version": 3,
     "sha256": "e0952e42…", "chars": 4096,
     "at": 1796055430.2, "source": "…"}
```

已有的 `meta` 表是第一版就有的（存 schema 版本、恢复 epoch、密钥指纹等），复用它意味着：

| 后果 | 说明 |
| --- | --- |
| 零 DDL | 升级不用跑迁移脚本，也不会有「迁移一半」的中间态 |
| 降级安全 | 回退到 rc10 时，rc10 只是不认识这个 key，**不会因为多一列而报错** |
| 备份兼容 | rc10 的备份包在 rc11 里能恢复，rc11 的在 rc10 里也能恢复（`meta` 多一行不影响完整性校验） |

为什么不为它单独建表：只为一行状态建表，会让每一版都多一张表要维护，而这张表的信息量是「一列 JSON」。**能用已有结构表达的，就不加结构。**

## 2. 三处新增语义（升级后可能感觉不一样的地方）

### 2.1 「喂料失败」和「没配令牌」是两种错误，退出码不同

| 情况 | 表现 | 退出码 |
| --- | --- | --- |
| 没配令牌 | `错误: 未配置 Google 访问令牌…`，**不发网络请求** | 2 |
| 配了令牌但 Google 回 401 | `错误: Google 拒绝了凭据（HTTP 401）…` | 2 |
| 远端工具集缺 `create_source` | `错误: 远端缺少…` | 2 |
| 同一版本已喂过 | `{"fed": false, "reason": "同版本同笔记本已喂过，指纹一致"}` | **0** |

最后一条要注意：**「跳过」不是失败**。脚本里不要用退出码判断「喂没喂成」，要看返回 JSON 的 `fed` 字段。

### 2.2 快照超长会被**拒绝**，不会被截断

```text
错误: 快照 351204 字符，超过上限 200000。请缩短 Prompt 或提高
      BFC_NOTEBOOK_MAX_CHARS。这里不做截断：被截断的上下文会让
      Gemini 基于残缺证据下结论，比不喂更糟。
```

这是刻意的。旧版没有这个通道所以不存在兼容问题，但**第一反应不要是「把上限调大」**——先想想这条任务的 Prompt 是不是本来就该拆。

上限可通过 `BFC_NOTEBOOK_MAX_CHARS` 调整，但代码里硬性下限是 2000（配成 10 会被抬回 2000）。

### 2.3 GUI 多了一个按钮，多一个对话框

任务页工具栏出现「喂给 Gemini」。点它 → 输入笔记本名 → 弹出确认框（显示字符数、指纹、脱敏命中数、正文预览）→ 点发送才会上传。

**这个按钮不需要配置也不会报错**：它只会在点「发送」之后告诉你没配令牌，之前什么都不做。

## 3. 升级步骤

```bash
# 1) 停服务（GUI 与 headless 都要停，否则会抢写者租约）
#    Windows: 任务管理器结束 python.exe；Linux: pkill -f 'bigfish --headless'

# 2) 备份（rc11 没动备份逻辑，但升级前总该备一次）
python -m bigfish.cli --data-dir <目录> export backup-rc10.zip
python -m bigfish.cli --data-dir <目录> inspect backup-rc10.zip   # 应看到 integrity ok

# 3) 换代码（解包 rc11 源码包，覆盖 bigfish/ tests/ tools/ 与文档）

# 4) 确认版本与 schema
python -c "import bigfish; print(bigfish.__version__)"     # 0.1.1-rc11
python -m bigfish.cli --data-dir <目录> overview                     # 看任务统计（不含 schema）
python -m bigfish.cli --data-dir <目录> task-list                   # 旧任务还在

# 5) 跑测试（期望 Ran 392 tests, OK (skipped=1)）
LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen \
  .venv/bin/python -m unittest discover -s tests -t .

# 6) 起服务，看 /health 无变化（rc11 没动 /health）
curl -s http://127.0.0.1:3096/health

# 7) 可选：探测 Google 接口（不需要令牌）
python -m bigfish.cli notebook-probe
```

## 4. 依赖变化

**零新增。** rc11 只用了标准库：`hashlib` / `json` / `os` / `time` / `urllib.request` / `urllib.error` / `pathlib`。

`requirements.txt` 与 `requirements.lock` 均无改动。

## 5. 降级到 rc10

见 `docs/ROLLBACK-v0.1.1-rc11.md`。核心结论：**代码换回去就行，库不用动**。

唯一残留是 `meta` 表里多出的 `notebook_feed:*` 行。rc10 不会读它，也不会因此报错。想彻底清掉：

```sql
DELETE FROM meta WHERE key LIKE 'notebook_feed:%';
```

## 6. 跨版本

| 场景 | 结论 |
| --- | --- |
| rc10 备份 → rc11 恢复 | ✅ 正常，schema 未变 |
| rc11 备份 → rc10 恢复 | ✅ 正常，多出的 `meta` 行 rc10 忽略 |
| rc9 或更早的备份 → rc11 恢复 | ✅ 走既有有序迁移到 4（与 rc10 相同路径） |
| 未来版本（schema > 4）的备份 → rc11 恢复 | ✅ 拒绝打开，报「备份来自更新的版本」——这是 rc7 起就有的保护，不是 rc11 新增 |

