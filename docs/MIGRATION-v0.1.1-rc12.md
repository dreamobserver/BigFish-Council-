# rc12 迁移说明

> 版本 0.1.1-rc12　日期 2026-12-03
> rc11 → rc12。**schema 不变（仍 v4）**，不需要跑任何迁移。

---

## 0. 一句话

把 rc11 的源码换掉、重启进程即可。数据库、密钥、已有投递记录都能直接用。

---

## 1. 为什么没有 schema 迁移

本轮改的是**数据的形状与判据**，不是表结构：

| 变化 | 存在哪里 | 是否需要 DDL |
| --- | --- | --- |
| 投递记录从「每任务一条」变「每 (任务,笔记本) 一条」 | `meta` 表里的 JSON，键从 `notebook_feed` 变 `notebook_feed:<tid>\|<notebook>` | 否 |
| 状态从布尔变五态 | 同上 JSON 的 `state` 字段 | 否 |
| 令牌前缀表合并 | 纯代码常量 | 否 |
| 快照正文去掉生成时间 | 纯生成逻辑 | 否 |

`meta` 本来就是 `key TEXT PRIMARY KEY, value TEXT` 的通用 KV，加键不需要迁移。

---

## 2. 四处语义变化（升级后可能感觉不一样）

### 2.1 旧的投递记录会被判成「待核对」

rc11 写的是 `meta['notebook_feed']`，一份 JSON 里只有最近一次：

```json
{"sha256": "...", "version": 2, "notebook": "notebooks/x", "chars": 1234, "ts": 1795...}
```

它的 `sha256` 里含生成时间，跟新算法算出来的**永远不会相等**。所以：

| 情况 | 升级后的表现 |
| --- | --- |
| 旧记录对应的任务，升级后再发同一本笔记本 | 判为「待核对」，发送前会问你确认 |
| 旧记录对应的任务，发一本**没发过的**笔记本 | 正常发，不受影响 |

这是**故意的**：旧指纹不可比，既不能说「发过了」（可能重复上传的判断标准不对），也不能说「没发过」（可能重复）。只能由人确认一次。

一次确认之后，新记录落到 `notebook_feed:<tid>|<notebook>` 键上，之后就是正常判定。

### 2.2 「上传成功」不再等于「发完了」

rc11 的 `feed_task` 只要接口返回 200 就记成功。rc12 会看远端回来的 `state`：

| 远端 state | rc12 记什么 | 界面上写什么 |
| --- | --- | --- |
| `ACTIVE` | `readable` | 可读 |
| `PROCESSING` | `sent` | 已受理（远端处理中） |
| `FAILED` | `failed` | 失败 |
| 没有 / 解析不出 | `unknown` | 待核对 |

**升完级第一次用，可能会看到「已受理（远端处理中）」而不是以前的「成功」**。这是更准确的说法，不是退步。想确认到底能不能读，跑：

```bash
.venv/bin/python -m bigfish.cli --data-dir <dir> \
  notebook-status <task-id> --notebook notebooks/xxxx --refresh
```

### 2.3 网络错误后不会自动重发

rc11 遇到网络异常，行为取决于调用方。rc12 明确：**抛异常 + 记 `unknown` + 不重试**。

要重发必须显式：

```bash
... notebook-feed <task-id> --notebook notebooks/xxxx --force
```

或者在界面上，等它问「要重发吗」时点「是」。

### 2.4 令牌类别多了 `mobile`

如果你之前签发过移动端令牌、并且在 prompt 或审查正文里贴过，那它以前会**原样外发**。rc12 起会被替换成 `bfc_…[REDACTED]`。

已经发出去的历史资料没法回收。如果确实贴过，去 Google 那边手动删掉那一份。

---

## 3. 升级步骤

```bash
# 1. 停掉正在跑的服务（GUI 或 headless）
#    Windows: tools/stop-headless.ps1 或直接关 GUI

# 2. 换源码
unzip bfc-src-v011rc12.zip -d <新目录>

# 3. 依赖没变，不用重装
#    如果之前用的是 requirements.lock，也照旧

# 4. 自检
cd <新目录>
.venv/bin/python -m unittest discover -s tests -t .   # 期望 415 项
.venv/bin/python tools/selfcheck.py                    # 期望 16/16

# 5. 起服务
.venv/bin/python -m bigfish --headless --data-dir <旧数据目录> --port 3096
```

数据目录**不用动**，直接指向原来那个。

---

## 4. 依赖变化

**无**。本轮没有新增任何第三方依赖：

| 能力 | 用什么实现 |
| --- | --- |
| HTTP 请求 | 标准库 `urllib.request`（rc11 起就是） |
| 并发占位 | 已有的 `Database.tx()`（BEGIN IMMEDIATE） |
| 后台线程 | 标准库 `threading` |
| 界面信号 | 已有的 PySide6 `Signal` |

`requirements.txt` / `requirements.lock` 未改。

---

## 5. 降级到 rc11

数据库完全兼容，**不需要降级迁移**。rc11 不认识新的 `notebook_feed:<tid>|<notebook>` 键，会当它们不存在——表现是「喂过的笔记本变成没喂过」，再发一次就会多建一份资料。

所以降级前先做一件事：

```bash
# 记下当前所有投递记录，降级后人工比对
.venv/bin/python -m bigfish.cli --data-dir <dir> notebook-status <task-id>
```

还能力不够的话，直接看库：

```sql
SELECT key, value FROM meta WHERE key LIKE 'notebook_feed%';
```

---

## 6. 跨版本

| 起点 | 到 rc12 | 说明 |
| --- | --- | --- |
| rc11 | 直接换 | 本文档描述的就是这条路径 |
| rc10 及更早 | 先到 rc11 再到 rc12 | 但 rc12 不含任何 rc11 之前的修复，不能跳 |
| 未来版本 | 看那时的迁移文档 | schema 一旦变，必须走 `MIGRATIONS` |

备份格式 `BACKUP_FORMAT_VERSION` 未变。rc11 导出的备份可以恢复进 rc12，反之亦然（因为 schema 一样）。
