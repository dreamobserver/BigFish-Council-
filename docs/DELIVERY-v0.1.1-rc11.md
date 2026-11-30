# 交付说明：bigfish-council v0.1.1-rc11

> 日期 2026-11-30　上一版 rc10（367 项）　本版 **392 项**
> 主题：把任务快照单向喂进 Gemini Notebook（原 NotebookLM），让哈基米能看到完整上下文。**喂料不是投票。**

---

## 1. 本轮做了什么

| 项 | 内容 |
| --- | --- |
| 新模块 | `bigfish/notebook_bridge.py`（532 行）：白名单、脱敏、快照构造、幂等、MCP 传输、探测 |
| CLI | 新增 `notebook-probe` / `notebook-feed --dry-run` / `notebook-status`（21 → 24 个子命令） |
| GUI | 任务页新增「喂给 Gemini」按钮 + 确认对话框；上传在后台线程 |
| 测试 | `tests/test_v011_rc11.py` 25 项 |
| 依赖 | **零新增**，只用标准库 |
| schema | **不变，仍为 4**，无需迁移 |

### 1.1 边界（这三条是硬约束，不是建议）

| 约束 | 怎么保证 |
| --- | --- |
| 只写不读，读到的内容不能变成票 | 读工具只用于自检；`feed_task` 只调 `create_source` |
| 喂料不动任务状态 | 前后 `tasks`/`reviews`/`approvals` 行数全等，`votes.all_approved` 仍 False（有测试） |
| 凭据不外发 | 快照先过 `security._PATTERNS` 同一套正则；令牌只从 env/文件读，无 argv 入口 |

## 2. 交付物清单

### 2.1 源码

```text
bigfish/notebook_bridge.py       532 行（新增）
bigfish/cli.py                   +38 行（3 个子命令）
bigfish/gui.py                   +129 行（对话框 + 按钮 + 后台线程）
bigfish/__init__.py              __version__ = 0.1.1-rc11
tests/test_v011_rc11.py          406 行 / 25 项（新增）
```

### 2.2 本轮新增文档

| 文件 | 内容 |
| --- | --- |
| `docs/FIX-MATRIX-v0.1.1-rc11.md` | 5 个实现点 + 1 个缺口，逐条给代码位置与反向验证 |
| `docs/TEST-REPORT-v0.1.1-rc11.md` | 392 项分层结果 + 25 项逐条 + 三次破坏性反向验证 |
| `docs/DIFF-SUMMARY-v0.1.1-rc11.md` | 含 Google MCP 实测报文（initialize / tools/list / tools/call 401 / 工具集） |
| `docs/MIGRATION-v0.1.1-rc11.md` | 无 schema 迁移；三处新增语义 |
| `docs/ROLLBACK-v0.1.1-rc11.md` | 回滚到 rc10 的三条路径 |
| `docs/SECURITY-REVIEW-v0.1.1-rc11.md` | 新增威胁 T9（外发通道）与残余风险 |
| `docs/DELIVERY-v0.1.1-rc11.md` | 本文件 |

## 3. 验证证据

### 3.1 平台 A（Debian 12 / Python 3.11.2 / SQLite 3.40.1）

```text
$ LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen \
    .venv/bin/python -m unittest discover -s tests -t .
Ran 392 tests in 191.830s
OK (skipped=1)
EXIT=0

$ .venv/bin/python -m pyflakes bigfish tools tests
（零输出）PF_RC=0

$ .venv/bin/python tools/selfcheck.py
通过 16 项，失败 0 项

$ QT_QPA_PLATFORM=offscreen .venv/bin/python tools/gui_smoke.py
通过 9 项，失败 0 项
```

### 3.2 探针直录（不靠测试断言，直接打印现场）

**① Google MCP 探测（匿名，无令牌）**

```text
$ .venv/bin/python -m bigfish.cli notebook-probe
endpoint      : https://notebook.googleapis.com/mcp
server        : StatelessServer / ESF
protocol      : 2025-03-26
tools (7)     : create_notebook, create_source, get_notebook, get_source,
                list_notebooks, list_sources, update_notebook
missing_write : （无）
usable        : True
authenticated : False
```

**② 干跑一份快照（不联网、不写库）**

```text
$ .venv/bin/python -m bigfish.cli notebook-feed task-3563e98835 \
      --notebook notebooks/abc123 --dry-run --data-dir /tmp/nbtest
任务   : task-3563e98835  v1
字符数 : 580（上限 200000）
指纹   : c78a7618…
脱敏   : 0 处
可喂   : True
```

**③ 无令牌时的真实行为（这是本机默认状态）**

```text
$ .venv/bin/python -m bigfish.cli notebook-feed task-xxx \
      --notebook notebooks/abc123
错误: 未配置 Google 访问令牌。请把 OAuth access token 放进环境变量
      BFC_NOTEBOOK_TOKEN（或 BFC_NOTEBOOK_TOKEN_FILE 指向的文件），
      不要写进命令行参数。
（退出码 2，未发任何网络请求）
```

### 3.3 新增的 25 项测试

见 `docs/TEST-REPORT-v0.1.1-rc11.md` §3 逐条表。要点：
- `TestNoSideEffects`：喂料前后 6 张表行数全等 —— 这条是「喂料不是投票」的机器证据。
- `TestToolWhitelist`：调 `delete_notebook` 抛错且 `transport.calls` 不增 —— 白名单拦在发请求之前。
- `TestGuiFeedDialog`：构造对话框后 `meta` 行数不变 —— 打开界面本身不写库、不联网。
- 三次破坏性反向验证（拆脱敏 / 拆白名单 / 拆幂等）各自都能让测试变红。

## 4. 怎么用

### 4.1 只想看看（不需要令牌）


```bash
# 远端接口还活着吗
python -m bigfish.cli notebook-probe

# 这条任务会喂什么出去（不联网）
python -m bigfish.cli notebook-feed task-xxx --notebook notebooks/abc123 --dry-run
```

### 4.2 真的要喂


```bash
# 取得一个 Google OAuth access token（scope 需要 Notebook 写权限），
# 放进环境变量，不要写进命令行：
export BFC_NOTEBOOK_TOKEN='ya29....'

python -m bigfish.cli notebook-feed task-xxx --notebook notebooks/abc123
python -m bigfish.cli notebook-status task-xxx
```

Windows PowerShell：

```powershell
$env:BFC_NOTEBOOK_TOKEN = 'ya29....'
D:\BigFishCouncil\bigfish-council\.venv\Scripts\python.exe -m bigfish.cli notebook-feed task-xxx --notebook notebooks/abc123
```

GUI 路径：任务页选中任务 → 点「喂给 Gemini」→ 输入 `notebooks/xxx` → 看确认框里的字符数与脱敏命中数 → 发送。

## 5. 上线前仍需人工做的（需授权）

| 项 | 说明 |
| --- | --- |
| 申请 Google OAuth 令牌 | 需要 Notebook 的写 scope；这一步只能在 Google 侧做 |
| 把令牌交给程序 | 只走环境变量或 `BFC_NOTEBOOK_TOKEN_FILE`，不要贴进聊天、不要写进配置文件 |
| 拿一本真实笔记本做一次端到端 | 目前**没做过**，见 §6 |

## 6. 明确未做（不粉饰）

| 项 | 状态 |
| --- | --- |
| 真实令牌下的端到端喂料 | ⬜ **没做**。本机 `/data/.credentials.yaml` 与进程环境里没有任何 Google 令牌 |
| Gemini 网页端读到资料后给出的评审意见 | ⬜ 依赖上一条 |
| 平台 B（CI windows-latest）392 项 | ✅ 已跑：run `46438793890` 五个 job 全 success，py3.11 `Ran 392 tests in 205.635s`、py3.13 `193.232s`，均 `OK (skipped=1)`，随后 selfcheck 16/16、gui_smoke 9/9 |
| 平台 B（本人 Windows 11 真机）392 项 | ✅ 已跑：`Ran 392 tests in 213.753s` + `OK (skipped=1)`，退出码 0（Windows 11 `10.0.26200` / Py 3.13.11 / SQLite 3.51.0），同机 `selfcheck` 16/16、`gui_smoke` 9/9 |
| 从 Gemini 回读评审意见自动落库 | ⬜ **刻意不做**：官方接口没有生成工具，回读靠人；自动落库等于让外部文本变成票 |

## 7. 一句话总结

rc11 把「哈基米也能看到完整上下文」这件事做成了，但只做到**伸手能拿到**这一步：
**喂进去可以自动，票仍然只能由人投。** 谁要说它已经能让 Gemini 自动评审，先让它把 Google 令牌放上去跑一遍再说。

