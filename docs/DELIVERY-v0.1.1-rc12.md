# rc12 交付说明

> 版本 0.1.1-rc12　日期 2026-12-03
> 定位：**rc11 那条外发通道的第二轮硬化**。没有新功能，只修「已经写出去的东西不可靠」这一类问题。

---

## 1. 本轮做了什么

rc11 加了一条通往 Gemini Notebook 的单向喂料通道。GPT 审了它，指出的五条全部落在同一类：**通道本身不可靠**。不是功能缺，是「你以为你发的是 A，发出去的可能是 B」。

| 你可能会遇到的现象 | 根因 | 本轮处置 |
| --- | --- | --- |
| 确认框里看到的是旧正文，发出去的却是新的 | 发送时按任务 ID 重读数据库 | 冻结成 `self.markdown`，只发这一串 |
| 移动端令牌跟着快照上了 Google | 签发表有 `bfc_mb_`，脱敏表没列 | 合并成一张表，正则由表生成 |
| 同一份内容重发一次，笔记本里多了一份 | 正文里写了生成时间 → 指纹每次都变 | 正文去掉时间，指纹只由内容决定 |
| 界面说「已上传」，但笔记本里问不出东西 | 把「接口返回 200」当成「可读了」 | 五态状态机 + `get_source` 复查 |
| 某些 OAuth 配置下直接被 403 | 少了 `x-goog-user-project` | 新增可选 `BFC_NOTEBOOK_QUOTA_PROJECT` |

### 1.1 边界（这几条是硬约束，本轮没动）

| 边界 | 状态 |
| --- | --- |
| 单向：只新增资料，不读回内容 | 不变。仍然没有任何「读取回答」的通道 |
| 喂料不构成投票 | 不变。审查意见必须人在议事厅录入 |
| 只允许 `create_notebook` / `create_source` 两个写工具 | 不变，白名单在发请求**之前**校验 |
| 凭据只从环境变量或文件来，绝不走命令行参数 | 不变（argv 会进 shell 历史与 `ps`） |
| schema 不变 | v4，无需迁移 |

---

## 2. 交付物清单

### 2.1 源码

| 文件 | 变化 |
| --- | --- |
| `bigfish/notebook_bridge.py` | 532 → 763 行（主体改动） |
| `bigfish/gui.py` | 1565 → 1601 行（确认框重写 + 线程信号） |
| `bigfish/security.py` | 347 → 378 行（前缀单一定义源） |
| `bigfish/cli.py` | 302 → 327 行（`--force` / `--notebook` / `--refresh`） |
| `bigfish/core.py` | 去掉两处硬编码前缀 |
| `bigfish/__init__.py` | `0.1.1-rc12` |
| `tests/test_v011_rc11.py` | 406 → 722 行（25 → 48 项） |
| `.github/workflows/ci.yml` | 扫描正则补 `mb` |

### 2.2 本轮新增文档

| 文档 | 内容 |
| --- | --- |
| `docs/FIX-MATRIX-v0.1.1-rc12.md` | 五条审计意见逐条处置 + 代码位置 + 未验证项 |
| `docs/TEST-REPORT-v0.1.1-rc12.md` | 415 项分组 + 新增 23 项逐条 + 测试质检 |
| `docs/DIFF-SUMMARY-v0.1.1-rc12.md` | 实际 diff 摘要，含「看起来该改但没改」的理由 |
| `docs/DELIVERY-v0.1.1-rc12.md` | 本文件 |
| `docs/MIGRATION-v0.1.1-rc12.md` | 升级与降级 |
| `docs/ROLLBACK-v0.1.1-rc12.md` | 回滚与退化 |
| `docs/SECURITY-REVIEW-v0.1.1-rc12.md` | 威胁模型增量 |

---

## 3. 验证证据

### 3.1 平台 A（Debian 12 / Python 3.11.2 / SQLite 3.40.1）

```
$ LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen \
    .venv/bin/python -m unittest discover -s tests -t .
Ran 415 tests in 162.904s
OK (skipped=1)
EXIT=0
```

| 检查 | 结果 |
| --- | --- |
| `tools/selfcheck.py` | 通过 16 项，失败 0 项 |
| `tools/gui_smoke.py` | 通过 9 项，失败 0 项 |
| `pyflakes bigfish tools tests` | 零输出 |
| `cli init` / `task-create` / `notebook-status` / `notebook-feed --dry-run` | 全部走通 |

### 3.2 界面上能看到的差别

确认框里多了一个状态行，直接告诉你这次会不会真的发：

```
任务 task-a38baa30ea · v1 · 627 字符 · 指纹 8597d5b4de41 · 脱敏命中 0 处 · 状态：未投递
```

如果上一次结果不明，状态会写成「待核对」，并且**发送前会先问你**：

```
上一次发送没有拿到明确结果，远端可能已经建了这份资料。
先去笔记本里核对过了、确认没有，才重发。要重发吗？   [是] [否(默认)]
```

默认按钮是「否」。这条不是啰嗦——外发方向上，多发一份比少发一份难收拾。

---

## 4. 怎么用

### 4.1 只想看看会发什么（不需要令牌）

```bash
cd /home/dsh/bigfish-council
.venv/bin/python -m bigfish.cli --data-dir <数据目录> \
  notebook-feed <task-id> --notebook notebooks/xxxx --dry-run
```

打印完整快照、字符数、sha256、脱敏命中数，**不联网、不写库**。

### 4.2 真的要喂

先配令牌（只进当前进程环境，不要写进仓库、不要贴进聊天或截图）：

```powershell
$env:BFC_NOTEBOOK_QUOTA_PROJECT = '替换为你的项目 ID'
gcloud auth application-default login --scopes="https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/notebook"
$env:BFC_NOTEBOOK_TOKEN = gcloud auth application-default print-access-token
```

或者写进一个只有自己能读的文件，用 `BFC_NOTEBOOK_TOKEN_FILE` 指过去。

然后：

```bash
# 探一下接口（只 initialize + tools/list，不调任何工具）
.venv/bin/python -m bigfish.cli --data-dir <dir> notebook-probe

# 真发
.venv/bin/python -m bigfish.cli --data-dir <dir> \
  notebook-feed <task-id> --notebook notebooks/xxxx

# 几秒后复查远端是不是真的可读
.venv/bin/python -m bigfish.cli --data-dir <dir> \
  notebook-status <task-id> --notebook notebooks/xxxx --refresh
```

界面路径：任务页选中一条 → 「喂给 Gemini」→ 填笔记本名 → 核对全文 → 发送。

---

## 5. 上线前仍需人工做的（需授权）

| 项 | 为什么需要人 |
| --- | --- |
| 配 Google 令牌并做**首次真实投递** | 本机没有 Google 凭据。这一步会把任务正文送到 Google，得你点头 |
| GUI 真窗口点一遍 | 离屏冒烟只证明控件存在、能建能切，没证明「人看着舒服」 |
| 家里 Windows 真机跑 415 项 | **已做**（`Ran 415 tests in 190.257s` + `OK (skipped=1)`，selfcheck 16/16、gui_smoke 9/9） |
| 推送 GitHub 让 CI 双平台跑 | **已做**（run `47152213015`，五个 job 全 success） |

---

## 6. 明确未做（不粉饰）

| 项 | 状态 |
| --- | --- |
| 真实 Google 令牌下的端到端投递 | **未做**。没有令牌，一次都没真发过 |
| 平台 B（Windows 真机）415 项 | **已跑通**：`Ran 415 tests in 190.257s` + `OK (skipped=1)` |
| 平台 B（CI）415 项 | **已跑通**：py3.11 `Ran 415 tests in 206.063s`、py3.13 `197.241s`，均 `OK (skipped=1)` |
| GUI 真窗口人工验收 | **未做**（离屏 9/9） |
| 把 Gemini 的回答自动拉回来 | **没做，也不打算在近期做**。那会新增一条入站路径，得单独设计 |

「没有令牌所以没真发过」这件事必须写在最显眼的地方：一个外发通道，测试全绿但一次真实调用都没跑过，仍然属于未验证。
