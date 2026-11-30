# 安全复审：v0.1.1-rc11

> 本轮新增了一条**对外发送**的通道。全文围绕一个问题：**这条通道会不会把不该出去的东西送出去，会不会让外部影响回流成决策。**

---

## 1. 新增威胁：T9 外发通道

rc1–rc10 的所有数据流都是**向内**的（人 → 议事厅 → 执行器）。rc11 第一次有了主动向外发送的能力，威胁模型里必须补一类。

### 1.1 威胁枚举

| 编号 | 威胁 | 后果 | 现有防线 | 残余风险 |
| --- | --- | --- | --- | --- |
| T9-1 | 快照里带执行票 / 令牌，被上传到 Google | 凭据外泄，且对方是外部服务 | `scrub_counted()` 复用 `security._PATTERNS` 的 11 条正则，先洗后发 | **正则总有漏的**。缓解：快照字段是白名单出的，`tickets` / `token_hash` / 幂等响应根本不在取材范围 |
| T9-2 | 上传内容被当成「Gemini 的意见」回填成票 | 外部文本篡改成决策 | 代码层面**没有任何回填路径**：`feed_task` 只写 `meta` 与 `audit`；五个 MCP 工具里没有写审查的工具 | 低。要变成票必须有人手工复制粘贴再走一遍正常流程 |
| T9-3 | 笔记本 ID 写错，资料进了别人的笔记本 | 数据错投 | 只接受 `notebooks/` 前缀；但**无法验证该笔记本是否属于当前账号**（API 没有这个查询能力） | **中**。缓解：GUI 确认框会显示笔记本名，发送前有人眼确认 |
| T9-4 | 令牌泄漏到日志 / 报错 / 审计 | 凭据出现在不该出现的地方 | 令牌只从 env/文件读；`AuthError` 消息不含令牌；`audit` 只记版本/字符数/指纹前 12 位 | 低。有测试 `test_token_never_lands_in_db_or_audit` 钉住 |
| T9-5 | 反复喂料把笔记本塞爆 / 触发配额 | 服务被限流 | 幂等：同版本同笔记本不重发 | 低。不同版本会重发，这是设计意图 |

### 1.2 为什么不给「读取」开通道

官方有 `get_notebook` / `list_sources` / `get_source` 三个读工具，本方只把它们放在 `READ_TOOLS` 里用于**自检**（确认接口还在、工具集没变），**从不把读回来的内容写进库**。

理由：一旦读回来的文本能落库，就必然要回答「这段外部文本能不能当证据」——那不是技术问题，是信任边界问题。这条边界一旦松动，`approvals` 表和 `reviews` 表的可信度就没了。

## 2. 凭据处理（不变，但新增一处）

| 凭据 | 存放 | rc11 是否会读 |
| --- | --- | --- |
| 执行器令牌（`bfc_ex_`） | `executors.token_hash`（只存哈希） | 否。快照白名单不含此列 |
| 执行票（`bfc_tk_`） | `tickets.token_hash` + HMAC 派生 | 否。且 `scrub_counted` 会洗掉误入正文的 |
| Google OAuth token | 环境变量 / 令牌文件 | **是**（唯一新增加的凭据读取） |
| `ticket.key` | `secrets/ticket.key`（0600 / NTFS ACL） | 否 |

Google 令牌的处理规则：
1. **只从 `BFC_NOTEBOOK_TOKEN` 或 `BFC_NOTEBOOK_TOKEN_FILE` 读**，无 argv 入口，CLI 无 `--token` 参数。
2. **不落盘**：不写配置文件、不写数据库、不写缓存。
3. **不出现在任何输出里**：`probe_remote()` 的返回只有 `authenticated: true/false`，没有令牌本身。
4. **报错不带**：`AuthError` 的消息固定是「Google 拒绝了凭据（HTTP %d）」。

## 3. 四角色权限（不变）

rc11 **没有新增任何角色，也没有放宽任何工具的权限**。

| 角色 | 能否喂料 | 说明 |
| --- | --- | --- |
| `human_owner` | 能（GUI / CLI） | 喂料是本地能力，不走 API，不需要额外授权 |
| `architect_gpt` / `reviewer_gemini` | 不能 | 它们通过 MCP 只有那 5 个执行器工具，其中没有喂料 |
| `executor_dsh` | 不能 | 同上 |
| `mobile_viewer` | 不能 | 只读 |

**MCP 工具集仍是 5 个**（list / claim / heartbeat / submit / status）。rc11 刻意不新增 MCP 工具——如果加了「喂料工具」，那么任何持有执行器令牌的进程都能把任务内容推到外部，这就把 T9-1 的风险放大了。

## 4. 数据完整性

「喂料不是投票」在代码与测试两层被钉住：

| 层 | 证据 |
| --- | --- |
| 代码 | `feed_task` 只 `INSERT`/`REPLACE` `meta`，只 `db.audit(...)`，全函数没有对 `tasks`/`reviews`/`approvals` 的写语句 |
| 测试 | `TestNoSideEffects.test_feed_does_not_touch_task_or_review_tables`：喂料前后六张表行数全等、状态不变、`votes.all_approved` 仍 False |
| 测试 | `TestNoSideEffects.test_feed_adds_only_meta_audit_and_no_event`：`events` 行数不变（喂料不是业务事件） |

## 5. 残余风险（诚实清单）

| 编号 | 风险 | 为什么现在接受 | 什么时候必须处理 |
| --- | --- | --- | --- |
| R9 | 快照脱敏靠正则，可能漏新形态的密钥 | 正则与 `security._PATTERNS` 同一套，已经覆盖 `bfc_*`、`Bearer`、`sk-`、PEM 等 11 类；单一来源意味着改一处两边都改 | 出现新密钥格式时补 `_PATTERNS`（改一处即可） |
| R10 | 无法验证笔记本归属 | Google API 没提供这个查询 | 若将来加了，应在发送前校验 |
| R11 | 喂出去的内容无法撤回 | `delete_notebook` / `delete_source` 不在白名单 | 这是**设计选择**：宽进（能喂）严出（不能删），避免误删。真要删只能去网页端 |
| R12 | 端到端从未跑通 | 本机没有任何 Google 令牌 | 拿到令牌后必须先跑一次 `notebook-probe`，再喂一本**测试笔记本** |
| R13 | 快照可能仍含业务敏感信息（非凭据） | 这是喂料的目的本身：让 Gemini 看到完整上下文 | 机密任务不该喂；GUI 确认框会显示正文预览，发送前能看到全文 |

## 6. 明确没做的安全措施

| 项 | 为什么没做 |
| --- | --- |
| 令牌自动刷新 | 需要 client_id / client_secret / refresh_token 一整套，超出本轮范围；现在用短期 access token |
| 笔记本白名单（只允许喂到某几本） | 需要额外配置与新数据结构；当前靠 GUI 确认 + 前缀校验 |
| 上传内容留本地副本 | 会让本地库膨胀，且快照本身可由任务重算（`plan_feed` 是纯函数） |
| 喂料频率限制 | 幂等已经挡掉重复；真被限流会由 Google 回 429 并抛 `BridgeError` |

