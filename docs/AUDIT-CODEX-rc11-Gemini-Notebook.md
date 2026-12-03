# rc11 的 Gemini 审查与 Notebook 外发

审计日期为 2026-12-03，发布提交为 `6523422cfb49b92fda74ac49a7aabbf0f6e49af0`。结论是可以预览和发送任务快照，Gemini 审查意见仍由人录入。第一次真实投递应以目标笔记本里可读的测试资料为验收结果。[发布记录](https://github.com/dreamobserver/BigFish-Council-/releases/tag/v0.1.1-rc11)

## 你本人要做的事

1. 现在，用个人 Google 账号登录一次 [Gemini Notebook](https://notebook.google.com/)，新建空笔记本「议事厅联调」。选定一个你有权使用的 Google Cloud 项目，记下项目 ID，并在该项目启用 [Gemini Notebook API](https://console.cloud.google.com/apis/library/notebook.googleapis.com)。项目 ID 和测试笔记本名称可以告诉大肥鱼。
2. 等大肥鱼交付下列补丁和本机启动命令后，在运行议事厅的 Windows 上授权。同一台机器、同一 PowerShell 窗口、有 Google Cloud CLI 的前提下执行下方命令，再从该窗口启动修复版。浏览器授权请本人完成。令牌仅进入当前进程环境，聊天、截图和仓库都无需出现令牌。首测用的短期令牌约一小时有效。[官方本地授权流程](https://developers.google.com/notebook/docs/authentication) · [官方令牌说明](https://developers.google.com/notebook/docs/mcp)

```powershell
$env:BFC_NOTEBOOK_QUOTA_PROJECT = '替换为你的项目ID'
gcloud auth application-default login --scopes="https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/notebook"
if ($LASTEXITCODE -ne 0) { throw 'Google 授权未完成' }
$env:BFC_NOTEBOOK_TOKEN = gcloud auth application-default print-access-token
if ($LASTEXITCODE -ne 0 -or !$env:BFC_NOTEBOOK_TOKEN) { throw '获取短期令牌失败' }
```

`BFC_NOTEBOOK_QUOTA_PROJECT` 是下列补丁约定的新配置名。GUI 需要填写 `notebooks/{id}`。若页面只显示标题，可让大肥鱼在本机复用已允许的 `list_notebooks` 按测试本名查资源名。
3. 在议事厅建一条无敏感信息的任务，正文写「联调标记：蓝鲸 42」。选择测试本、核对全文后发送。打开笔记本资料看见这句话，几秒后再发送同一任务，确认仍只有一份资料。把“可读、资料数、版本号”告诉大肥鱼即可。

## 大肥鱼从这里开工

直接读这五项，只打开列出的源码和现有测试。若某项已修，跑对应断言后跳过。沿用现有 Notebook 桥、数据库、Qt 对话框和测试替身；这次无需重写 MCP、接入新框架或另写一套发布文档。

| 顺序 | 最小改动 | 完成条件 |
| --- | --- | --- |
| 1 | 在 `notebook_bridge.py` 复用 `plan_feed`，从正文移出生成时间。GUI 完整展示并冻结目标和已脱敏正文，CLI 与 GUI 共用同一发送函数。Qt 后台结果用信号更新界面。 | 打开确认框后修改任务，实际发送字节仍与确认稿一致。 |
| 2 | 在 `security.py` 复用现有共享脱敏规则，补齐移动端令牌；签发和匹配复用前缀定义。 | 用无效占位数据验证每种自家令牌均被替换。 |
| 3 | 按任务、笔记本和稳定指纹记录投递。在已有 SQLite 事务中原子登记发送中，事务外联网。保留旧成功记录；旧哈希含时间，无法可靠匹配时显示待核对。 | 跨秒重试、A→B→A、并发双击都通过；远端结果未知时提示核对，避免自动再建一份。 |
| 4 | 复用 `McpTransport`，从可选的 `BFC_NOTEBOOK_QUOTA_PROJECT` 加入 ADC 项目请求头。优先解析 `structuredContent`，兼容已有文本格式，沿用 `get_source` 查询状态。 | PROCESSING 显示处理中，ACTIVE 显示可读，FAILED 显示失败。缺资料名或超时显示待核对。 |
| 5 | 在 `tests/test_v011_rc11.py` 用现有 `FakeTransport` 补上述回归。开发时只跑相关用例，交付时跑一轮现有 CI。 | 回复提交号、测试结果、适用于用户机器的一条启动命令，以及需要用户授权的时点。真实投递由用户确认后进行。 |

## 使用者已有的能力

| 入口 | rc11 的行为 |
| --- | --- |
| 议事厅 → Gemini 审查 | 可粘贴输出，分别保存为评论或当前版本的投票。角色绑定 Gemini，GPT 与 Gemini 对同一版本投通过后，人类才能批准。 |
| 任务页 → 喂给 Gemini | 选择任务，输入已有的 `notebooks/{id}`，查看快照预览、脱敏次数与大小，确认后调用 `create_source`。 |
| CLI | `notebook-feed --dry-run` 生成本地预览，`notebook-feed` 发送，`notebook-status` 查本地上次记录，`notebook-probe` 匿名发现工具。 |
| 预留工具 | 写白名单含创建笔记本和添加资料。上传流程仅调用添加资料。另有四个读取工具获准调用，探测本身只初始化并列出工具。 |

快照含当前 Prompt、目标、范围、风险、历版日期/说明/字数、当前版本双模型票态与审查正文、最近一次人工审批摘要。每条审查正文最多保留 4,000 字符。旧版 Prompt 全文不随版本表上传。Notebook 内的回答没有自动回写路径。[快照](<https://github.com/dreamobserver/BigFish-Council-/blob/6523422cfb49b92fda74ac49a7aabbf0f6e49af0/bigfish/notebook_bridge.py#L240-L371>) · [GUI 录票](<https://github.com/dreamobserver/BigFish-Council-/blob/6523422cfb49b92fda74ac49a7aabbf0f6e49af0/bigfish/gui.py#L845-L854>) · [审批](<https://github.com/dreamobserver/BigFish-Council-/blob/6523422cfb49b92fda74ac49a7aabbf0f6e49af0/bigfish/core.py#L710-L747>) · [命令入口](<https://github.com/dreamobserver/BigFish-Council-/blob/6523422cfb49b92fda74ac49a7aabbf0f6e49af0/bigfish/cli.py#L191-L215>)

## 需要大肥鱼修改的地方

1. **【严重】确认后可能发送另一份内容。** 确认框保存 `self.plan`，仅展示前 3,000 字符。后台发送用任务 ID 重新读取数据库。确认期间新增的审查或修改后的正文可能随新快照外发。建议允许查看完整脱敏正文，后台直接发送确认时冻结的正文与目标。若要发送更新版，重新预览确认。后台对 Qt 控件的更新也应通过信号交回主线程。[GUI](<https://github.com/dreamobserver/BigFish-Council-/blob/6523422cfb49b92fda74ac49a7aabbf0f6e49af0/bigfish/gui.py#L501-L576>) · [重建快照](<https://github.com/dreamobserver/BigFish-Council-/blob/6523422cfb49b92fda74ac49a7aabbf0f6e49af0/bigfish/notebook_bridge.py#L432-L465>)
2. **【严重】外发脱敏缺少项目自身的移动端令牌类别。** 签发逻辑定义了 mobile 前缀，快照依赖的共享匹配表只列另外四类。若正文中单独出现移动端令牌，项目自身的令牌规则会漏检。建议签发与脱敏共用前缀定义，逐种用无效占位测试数据验证导出，并把快照尾注改为如实说明匹配范围。[签发](<https://github.com/dreamobserver/BigFish-Council-/blob/6523422cfb49b92fda74ac49a7aabbf0f6e49af0/bigfish/core.py>) · [共享规则](<https://github.com/dreamobserver/BigFish-Council-/blob/6523422cfb49b92fda74ac49a7aabbf0f6e49af0/bigfish/security.py#L32-L55>) · [快照尾注](<https://github.com/dreamobserver/BigFish-Council-/blob/6523422cfb49b92fda74ac49a7aabbf0f6e49af0/bigfish/notebook_bridge.py#L353-L365>)
3. **【一般 · 本地复测确认】跨秒重试会重复添加资料。** 用发布源码、内存 SQLite、固定任务和仓库的 FakeTransport，分别在 T、T、T+2 秒调用同一发送入口。累计调用次数为 1、1、2。生成时间进入快照正文和 SHA-256，原测试连续调用，容易在同一秒内通过。另一个问题是每个任务只存最近一本笔记本的记录，两个发送者也可能同时通过预检。按任务、目标笔记本和稳定内容指纹记录发送，原子占用发送记录；网络结果未知时保留待核对状态。[生成与指纹](<https://github.com/dreamobserver/BigFish-Council-/blob/6523422cfb49b92fda74ac49a7aabbf0f6e49af0/bigfish/notebook_bridge.py#L266-L273>) · [记录与发送](<https://github.com/dreamobserver/BigFish-Council-/blob/6523422cfb49b92fda74ac49a7aabbf0f6e49af0/bigfish/notebook_bridge.py#L391-L481>) · [现有测试](<https://github.com/dreamobserver/BigFish-Council-/blob/6523422cfb49b92fda74ac49a7aabbf0f6e49af0/tests/test_v011_rc11.py#L206-L238>)
4. **【一般】“已上传”与“可以阅读”之间缺少确认。** 发送后只解析 MCP 的文本块，即使解析结果为空也记录成功。官方示例使用 `structuredContent`，资料另有 PROCESSING、ACTIVE、FAILED 状态。应优先读取结构化资源名，保留文本兼容，按需用 `get_source` 确认 ACTIVE。GUI 和 CLI 分别显示已受理、可读、失败或待核对。[本地解析](<https://github.com/dreamobserver/BigFish-Council-/blob/6523422cfb49b92fda74ac49a7aabbf0f6e49af0/bigfish/notebook_bridge.py#L458-L509>) · [Google MCP 示例](https://developers.google.com/notebook/docs/mcp) · [资料状态](https://developers.google.com/notebook/docs/sources)
5. **【一般】部分 OAuth 配置还差项目请求头。** `create_source` 的 Markdown 字段与 Google 官方契约一致。若令牌来自 Application Default Credentials，官方还要求 `x-goog-user-project`。rc11 的请求构造未设置该头。建议提供可选的配额项目配置并覆盖 ADC 路径。探测成功只证明能发现工具。[请求头](<https://github.com/dreamobserver/BigFish-Council-/blob/6523422cfb49b92fda74ac49a7aabbf0f6e49af0/bigfish/notebook_bridge.py#L156-L169>) · [Google 鉴权要求](https://developers.google.com/notebook/docs/mcp)

## 最小改动方向

把流程收敛为“生成稳定正文 → 预览并冻结 → 按任务和目标去重 → 发送同一份正文 → 记录资源名与处理状态”。下面的片段只表示数据边界，生成时间保存在本地投递记录中。

```python
from dataclasses import dataclass
from hashlib import sha256

@dataclass(frozen=True)
class ConfirmedSource:
    task_id: str
    notebook: str
    markdown: str

    @property
    def fingerprint(self) -> str:
        return sha256(self.markdown.encode("utf-8")).hexdigest()
```

先补跨秒重试与预览期间修改任务两条回归，再用一份无敏感内容的测试任务做真实投递。验收时记录 source 资源名、处理状态以及打开对应笔记本后能否看到预期正文。本次核对到发布提交对应的 CI 成功，另外独立执行了跨秒离线用例。392 项是发布方的全量测试口径，本次没有重跑全套或向 Google 发送任务。[CI 记录](https://github.com/dreamobserver/BigFish-Council-/actions/runs/46445358641)
