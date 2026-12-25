# RC13 Notebook 补丁与 Windows 实机验收

本轮从 [PR #3 的 2b49a2a](https://github.com/dreamobserver/BigFish-Council-/commit/2b49a2a399ef303cb4db43b497c3ce65a8ef5a22) 建立独立开发分支 `fix/rc13-notebook-confirmation`。保留版本号 `0.1.1-rc13` 和数据库 schema v4。文中 rc13d 仅用于区分测试轮次。

## 投递前如何核对

GUI 仍会冻结确认框当时的完整 Markdown。选择强制重发只对这次点击和看到的投递记录生效。若另一名操作者已经更新了记录，重新打开确认框核对，不沿用上次的同意。

命令行现在可以核对超过 4,000 字符的稿件。以下 PowerShell 示例只预览，请用实际的测试任务号和笔记本名替换占位值。完整稿件可能包含私人内容，不要把输出放进公共日志。

```powershell
$task = 'task-示例'
$book = 'notebooks/示例'
$preview = python -X utf8 -m bigfish.cli notebook-feed $task --notebook $book --dry-run | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or !$preview.sha256) { throw '未能生成预览' }
$preview.text
$preview | Select-Object notebook, chars, sha256, should_feed, needs_review
```

人工确认目标和全文后，在同一进程内给正式发送命令加上 `--expect-sha256 $preview.sha256`。该选项比对**正文**，笔记本由 `--notebook` 独立指定。正文变化将以 2 退出，不读令牌、不占位、不调用远端。`--force` 无法越过正文检查。旧调用不带这个参数时仍按发送时的数据库内容生成快照。

| 情况 | 操作与证据 |
| --- | --- |
| 无法确认是否建成 | `unknown`、在途、损坏记录和旧版单键记录均阻止普通发送。预览与事务内占位使用同一判定，见 [投递判断](../bigfish/notebook_bridge.py#L678)。 |
| 记录已变化 | 强制发送前检查确认时的记录，结算时检查尝试编号，复查还要比较基线。过时的错误无法授权普通重试。见 [占位](../bigfish/notebook_bridge.py#L703) 与 [单次确认](../bigfish/gui.py#L600)。 |
| HTTP、JSON-RPC 或工具错误 | 回执 ID 必须匹配，互相冲突的错误码不能证明写入未发生。异常和元数据不再回显 HTTP 错误页、工具文本、原始解析片段或异常正文。见 [传输层](../bigfish/notebook_bridge.py#L213)。 |
| 创建或复查取得异常回执 | 创建返回的资料名属于目标笔记本才可采纳，复查必须精确匹配原资料名。缺状态、未知值、删除中或冲突回执都不能报成功。明确的 `FAILED` 可带处理错误详情，详情不入库。见 [复查](../bigfish/notebook_bridge.py#L949) 与 [回执解析](../bigfish/notebook_bridge.py#L1099)。 |
| 上次可读，本次超时 | 保留上次结论，显示复查失败并返回 3。成功复查会清除这个标记。列表与单本查询都返回状态码，多本兼有待核对和失败时优先返回 3。 |

`0` 可以代表已受理、可读、跳过或尚无记录，不能单靠它判定可读。请同时核对 `state` 和 `probe_error`。`2` 表示配置或预览问题等确定未执行的情况，`3` 表示需人工核对，`4` 表示明确失败。没有新增自动重发、删除资料、写业务表或后台轮询路径。

## 独立复现

在仓库根目录使用项目虚拟环境。下列测试不需要个人凭据。全量套件包含一次匿名 Google 握手，不可达时测试会标注为跳过。只想做本机投递联调时，单独运行 `tools/notebook_loopback.py` 即可。

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
python -B -m unittest tests.test_v011_rc13d tests.test_windows_entry -v
python -B -m unittest discover -s tests -t . -v
python -B tools/selfcheck.py
python -B tools/gui_smoke.py
python -B tools/notebook_loopback.py
```

[回环联调](../tools/notebook_loopback.py) 在随机回环端口启动内存服务，通过独立 CLI 进程创建临时任务、预览、发送、复查、重放。目标固定为本机，使用假令牌，独立临时库，结束时清理。CI 也增加了该步骤。测试夹具 [test_v011_rc11.py](../tests/test_v011_rc11.py#L58) 原先永远回报笔记本 A，现按请求的 parent 回报资料名。保留了原有跨笔记本去重断言，新增错误归属的反例。

Windows 构建仍先跑全量测试。默认执行 `build.ps1` 时准备项目虚拟环境。已有完整依赖和 PyInstaller 时可用 `.\build.ps1 -PreparedPython (Get-Command python.exe).Source` 避免修改现有安装。请在独立构建目录中运行，打包会重建同名的 dist 子目录。

无控制台入口会补齐缺失的标准流，避免 Uvicorn 初始化日志时在空对象上调用 `isatty()`。运行 `python tools/exe_smoke.py` 可验证打包结果。脚本只启动刚生成的程序，使用临时数据库和随机回环端口，测试后终止自己启动的子进程。它不会验证自然退出、托盘操作或实际桌面的视觉效果。

## 2026-12-20 本机验证结果

Windows x64，Python 3.13.11，PySide6 6.12.0，Uvicorn 0.54.0，MCP SDK 1.30.0，PyInstaller 6.22.3。投递代码提交 `def54a2`，Windows 入口与打包提交 `e6bb608`。以下结果来自这台电脑，未触发新分支的远端 CI。

| 检查 | 实测结果 |
| --- | --- |
| 构建前完整 unittest | 494 项，492 通过，2 跳过，0 失败，209.553 秒。Windows 跳过 SIGINT 用例，隔离环境的匿名联网探测不可用。 |
| 放通匿名网络的专项复跑 | rc11、rc13、rc13b、rc13c、rc13d 和 Windows 入口共 127 项，全部通过，18.607 秒，含 Google 匿名探测。这些用例与全量重叠。 |
| 新增回归 | 投递 20 项、无控制台启动 2 项。包括错本、错资料、复查超时、矛盾回执、旧记录、同稿去重、预览变更、单次强制授权。 |
| 静态检查 | pyflakes、compileall、git diff --check 均通过。 |
| 自检与界面 | selfcheck 16/16，gui_smoke 离屏 9/9。 |
| 本机 Notebook HTTP | 模拟服务收到 1 次创建和 2 次读取，正文与完整预览及其 SHA-256 一致，复查可读，重放没有新增资料。 |
| 实际 exe | 无界面、Qt 离屏两种模式均能启动。健康检查、看门狗、匿名 MCP 401、临时执行器初始化和五项工具白名单均通过。 |

构建时 PyInstaller 提示缺少可选的 tzdata。已测路径没有因此报错，未验证依赖 IANA 时区数据的其他场景。另有上游测试客户端弃用提示。本机 exe 未做代码签名。

### 在独立目录试用

解压整个 Windows 包，在含有 `BigFishCouncil.exe` 的目录中打开 PowerShell。首次试用可以指定全新的数据目录及空闲的回环端口，避免打开正式数据库。

```powershell
$trial = Join-Path $env:LOCALAPPDATA ("BigFish-Trial-" + [guid]::NewGuid().ToString("N"))
& .\BigFishCouncil.exe --data-dir $trial --host 127.0.0.1 --port 13096
```

这个示例每次都会生成新目录。需要接着使用原来的试用数据时复用同一个目录。关闭窗口可能只会隐藏到托盘，结束测试请使用托盘菜单的退出操作。

## Google 验收边界

本次独立匿名探测曾因连接失败跳过，随后握手成功。服务报告 `StatelessServer`、协议 `2025-03-26` 和 9 个工具。`create_source` 输入要求 parent 和 source，`get_source` 要求 name。两者返回的 Source 都允许带有状态与错误字段。实际工具清单中的 `read_source_content`、`upload_source` 和 `update_notebook` 仍不在桥接白名单内。未调用任何 Google 工具。

未做真实 Google 账号投递。下一步需获授权后用空白测试本和无敏感内容的稿件，验证远端 ACTIVE、网页端正文与预览一致、重复发同稿时资料数量不增加。若回执无法确认，先人工核对，避免强制重发。未在生产 DSH、第二台电脑或跨设备环境执行。
