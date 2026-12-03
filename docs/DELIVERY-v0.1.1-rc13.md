# rc13 交付说明

> 版本 0.1.1-rc13　日期 2026-12-03　基线：v0.1.1-rc12（预发布）
> 本轮范围：只修 Notebook 外发「投递失败之后」的三件事。**没有加功能。**

---

## 1. 已交付

| 项 | 位置 | 说明 |
| --- | --- | --- |
| 配置失败不再卡死 | `bigfish/notebook_bridge.py` `feed_confirmed()` | 令牌读取提前到占位之前；`NotConfigured`/`AuthError`/`ToolNotAllowed`/`RemoteRejected` 记 `failed`（可直接重试），网络不确定才记 `unknown` |
| 每次投递独立编号 | 同上 `_reserve()` / `_settle()` | `delivery_id = dl-<12 hex>`；结算与复查只写自己那一次；存在 pending 时不同稿也不许并发 |
| 失败不再谎报已发送 | `notebook_bridge.py` / `gui.py` / `cli.py` | 新增 `RemoteRejected`；`fed` 只在「远端受理且结算被采纳」时为真；GUI 五分支；CLI 退出码 0/3/4 |
| 回归测试 | `tests/test_v011_rc13.py` | 15 例，三组，每组带反面对照 |
| 文档 | `docs/FIX-MATRIX-v0.1.1-rc13.md` 等六份 | 见第 5 节 |

## 2. 已验证（平台 A）

```
Ran 430 tests in 172.860s
OK (skipped=1)
```

- 430 = rc12 的 415 + 本轮 15；rc12 的用例一条没删、一条没放宽。
- `pyflakes bigfish/ tools/ tests/` 零输出；`py_compile` 三个改动文件通过。
- 跳过的那 1 项是 rc11 里需要真 Google 令牌的联网探测，历史上一直是跳过。

## 3. 未完成（不当作已完成）

| 项 | 状态 | 卡在哪 |
| --- | --- | --- |
| **真实令牌的端到端投递** | 未做 | 需要用户提供 Google OAuth 令牌（见第 4 节） |
| 平台 B（Windows 真机）430 项 | 已跑 | `Ran 430 tests in 193.342s` + `OK (skipped=1)`；CI run `47168278882` 两档 430 全绿（198.791s / 213.216s） |
| CI 双平台 | 已跑 | run `47168278882` 五个 job 全 success |
| GUI 真窗口人工验收 | 未做 | 离屏 9/9 只证明逻辑，不证明好看 |
| exe 打包 | 未做 | 与前几轮同 |

## 4. 需要用户侧配合的事（唯一阻塞项）

要让这条外发链路真正签收，需要一次性做三件事。令牌只在当前进程环境里，**不要贴进聊天、截图或仓库**：

```powershell
$env:BFC_NOTEBOOK_QUOTA_PROJECT = "替换为你的 Google Cloud 项目 ID"
gcloud auth application-default login --scopes="https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/notebook"
$env:BFC_NOTEBOOK_TOKEN = gcloud auth application-default print-access-token
```

配套的环境准备：

1. 在该 Google Cloud 项目里启用 `notebook.googleapis.com`；
2. 建一本**空白**笔记本，名字形如 `notebooks/abc123`（鼓楼/议事厅联调专用）；
3. 在议事厅建一条**无敏感内容**的任务，正文写一句可辨认的标记（例如「联调标记：蓝鲸 42」）。

验收只看三条，缺一条就不算收工：

| # | 判据 | 怎么看 |
| --- | --- | --- |
| 1 | 远端变成可读 | `python -m bigfish.cli notebook-status <task> --notebook <nb> --refresh` 显示「可读」/ `state=readable` |
| 2 | 正文与预览一致 | 确认框里看到的全文，与笔记本里那份资料的内容逐字节一致 |
| 3 | 再发同稿不会多一份 | 同一任务再点一次发送 → `fed=False`、退出码 0（跳过），笔记本里仍只有一份资料 |

## 5. 文档清单

| 文件 | 内容 |
| --- | --- |
| `docs/FIX-MATRIX-v0.1.1-rc13.md` | 三条修复的完整对照表 + 代码位置 |
| `docs/TEST-REPORT-v0.1.1-rc13.md` | 430 项结果、分组、15 个新用例逐条说明 |
| `docs/DIFF-SUMMARY-v0.1.1-rc13.md` | 四个产品文件的真实 Diff 片段 |
| `docs/SECURITY-REVIEW-v0.1.1-rc13.md` | 三条修复的安全含义与残余风险 |
| `docs/MIGRATION-v0.1.1-rc13.md` | 无 schema 变化；记录字段与旧数据兼容 |
| `docs/ROLLBACK-v0.1.1-rc13.md` | 退回 rc12 的步骤与退化表现 |
| `docs/DELIVERY-v0.1.1-rc13.md` | 本文件 |

## 6. 与前几轮的关系

- rc12 的两个严重问题（确认稿冻结、脱敏前缀单一定义源）**没有回退任何一处**，本轮是在它之上加的。
- rc12 的 415 项全部仍然通过，说明这三条改动没有破坏已签收的行为。
- 议事厅主流程（建任务→双模型审→人类批→执行器领→回传）本轮零改动，可继续按 rc12 使用。
