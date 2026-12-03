# rc12 修复总表

> 版本 0.1.1-rc12　日期 2026-12-03
> 本轮是 **rc11 外发通道的第二轮硬化**：rc11 建了一条通往 Google 的单向通道，GPT 审了它，指出五个「通道本身不可靠」的地方。全部按审计意见修，没有一条被降级或跳过。
> 状态口径：**已验证（Linux）** = 平台 A 415 项全绿；**未验证** = 需要平台 B / 真机 / 真实 Google 令牌才算数。

审计出处：`docs/AUDIT-CODEX-rc11-Gemini-Notebook.md`（审计对象提交 `6523422c`，发布 v0.1.1-rc11）。

---

## 一、五条审计意见与处置

| ID | 级别 | 审计原文指出的问题 | 修改文件 | 方案 | 回归测试 | 状态 |
| --- | --- | --- | --- | --- | --- | --- |
| AUDIT-RC11-01 | 严重 | 确认框只展示前 3000 字符，后台发送按任务 ID **重读数据库**。确认期间任务被改，发出去的就是另一份内容 | `bigfish/gui.py` | 确认框打开时把正文与版本**冻结**进 `self.markdown`，发送走新增的 `feed_confirmed(...)` 直接发这串字节，不再回库里取；预览改为全文不截断；后台线程改控件一律走 `Signal` | `TestConfirmedBytes` 3 项 + `TestWorkerThreadDoesNotTouchWidgets` 2 项 | 已验证（Linux） |
| AUDIT-RC11-02 | 严重 | 外发脱敏表只列了四类令牌，**漏了项目自己的 mobile 前缀** `bfc_mb_` | `bigfish/security.py`、`bigfish/core.py` | 前缀改为单一定义源 `ROLE_TOKEN_PREFIXES` + `token_prefix_for_role()`，签发与脱敏共用；正则表由 `SECRET_PREFIXES` 生成；快照尾注如实列出被扫的 11 类 | `TestOwnTokenClasses` 5 项 | 已验证（Linux） |
| AUDIT-RC11-03 | 一般 | 快照里写进了生成时间 → 时间进了正文就进了 SHA-256，跨秒重试指纹不同，会重复上传 | `bigfish/notebook_bridge.py` | 正文去掉生成时间（改为只写服务版本）；记录键从「每任务一条」改为 `(任务, 笔记本)` 一条；新增 `_reserve()` 在**同一写事务**内占位，并发只有一方能发 | `TestStableFingerprint` 4 项 | 已验证（Linux） |
| AUDIT-RC11-04 | 一般 | 只解析 `content` 文本块，空响应也记成功；「已上传」被当成「可阅读」 | `bigfish/notebook_bridge.py`、`bigfish/cli.py` | `_parse_source()` 优先读官方 `structuredContent`，退回文本块；新增 `STATE_PENDING/SENT/READABLE/FAILED/UNKNOWN` 五态；新增 `confirm_source()` 用 `get_source` 复查 ACTIVE；空响应判 `needs_review` 而不是成功 | `TestDeliveryState` 6 项 | 已验证（Linux） |
| AUDIT-RC11-05 | 一般 | ADC 令牌少了 `x-goog-user-project`，部分 OAuth 配置会 403 | `bigfish/notebook_bridge.py` | `McpTransport` 新增 `quota_project` 参数，回落读 `BFC_NOTEBOOK_QUOTA_PROJECT`；`_post()` 里按需加头 | `TestQuotaProjectHeader` 3 项 | 已验证（Linux） |

合计新增 **23 项测试**，rc11 的 25 项一条未删、一条未放宽。全量从 392 → **415**。

---

## 二、逐条代码位置

### 2.1 AUDIT-RC11-01　确认稿冻结

改之前（`bigfish/gui.py` 的 `NotebookFeedDialog._send`）调的是 `NB.feed_task(council, tid, notebook, transport=...)`，而这个函数内部会 `build_task_digest()` **重新读库**。所以：

```
t0  用户看到预览（前 3000 字符，截断的）
t1  另一个人在别的窗口改了 prompt / 新增了审查
t2  用户点「确认发送」
t3  feed_task() 回库 → 造出一份**包含 t1 修改**的新快照 → 上传
```

用户确认的是 A，发出去的是 B。这在「外发」这条线上是最严重的一类缺陷——本地库改了还能回滚，已经上传到 Google 的资料不能。

改之后：

```python
self.plan = NB.plan_feed(council, tid, notebook)
self.markdown = self.plan['text']        # 冻结，之后不再变
self.preview.setPlainText(self.markdown) # 不再 [:3000]
```

发送时调 `NB.feed_confirmed(..., self.markdown, version=self.plan['version'], ...)`，这个函数**只发传进来的字符串**，不读库。

顺带修掉的两处相关的坑：

- **后台线程直接碰 Qt 控件**是未定义行为。改成 `done = Signal(object)` / `failed = Signal(str)`，线程只 emit，`_on_done` / `_on_failed` 在主线程更新界面。
- 预览截断到 3000 字符本身就是「没让人看清」。6000 字符 prompt 的用例断言 `preview.toPlainText() == markdown`。

### 2.2 AUDIT-RC11-02　令牌类别只有一处定义

改之前有两套互相不知情的表：

```python
# core.py 签发时
{"executor": "bfc_ex_", "reviewer": "bfc_rv_", "admin": "bfc_ad_", "mobile": "bfc_mb_"}[role]

# security.py 脱敏时
_PATTERNS = [(re.compile(r"bfc_(?:tk_|ex_|rv_|ad_)..."), "bfc-token"), ...]  # 没有 mb
```

签发端知道有 `bfc_mb_`，脱敏端不知道。移动端令牌一旦出现在 prompt 或审查正文里，就会**原样外发到 Google**。

改之后只有一个源：

```python
ROLE_TOKEN_PREFIXES = {"executor": "bfc_ex_", "reviewer": "bfc_rv_",
                      "admin": "bfc_ad_", "mobile": "bfc_mb_"}
TICKET_PREFIX = "bfc_tk_"
SECRET_PREFIXES = (TICKET_PREFIX,) + tuple(sorted(set(ROLE_TOKEN_PREFIXES.values())))
```

正则**由这张表生成**，不再手写：

```python
_BFC_ALT = "|".join(re.escape(p[len(TOKEN_PREFIX):]) for p in SECRET_PREFIXES)
```

实测生成出来的是 `bfc_(?:tk_|ad_|ex_|mb_|rv_)[A-Za-z0-9_\-]{8,}`。以后加角色只改一处，签发与脱敏自动同步——**这类缺陷的结构性修法是把两份表合并，不是补上漏掉那一项**。

测试里每一种前缀都单独验一遍，而且令牌串是拼出来的（`prefix + ('A1b2C3d4E5f6G7h8' * 2)`），仓库里不出现长得像真票据的字面量——CI 的凭据扫描会正确地把那种字面量拦下来（rc9 踩过一次）。

### 2.3 AUDIT-RC11-03　指纹稳定 + 每本笔记本一条记录

改之前快照头部写着 `- 快照生成：<时间戳> · 服务 <版本>`。时间进了正文，SHA-256 就跟着变，于是「同一份内容隔两秒再发」被判成「内容变了」，重复上传。

改成只写 `- 快照服务版本：%s`。现在 `sha256` 只由内容决定。

第二个问题是记录粒度：原来 `meta` 里每个任务只存**最近一次**投递，且以任务为键。A 笔记本发过、再发 B，A 的记录就被覆盖；两个人同时对 A 预检，两边都读到「没发过」。

改成 `RECORD_PREFIX = "notebook_feed:"` + `_record_key(tid, notebook)`，每个 `(任务, 笔记本)` 一条。旧格式保留只读兼容（`_legacy_record`），因为它的指纹含时间，只能判「待核对」不能判「已发过」——这个判断必须诚实。

原子占用靠 `_reserve()`：

```python
with council.db.tx():          # BEGIN IMMEDIATE
    rec = 读记录
    if 不该发: return skip/review
    写 pending 占位            # 事务内，别人插不进来
return ok
```

`TestStableFingerprint.test_concurrent_double_send_creates_one_source` 用 `threading.Barrier(2)` 让两个线程同时进，断言 `len(t1.sent) + len(t2.sent) == 1`。

### 2.4 AUDIT-RC11-04　受理 ≠ 可读

改之前 `_parse_source()` 只看 `content` 文本块里的 JSON，解析不出就当成功；空列表也算成功。可「上传接口返回 200」和「这本资料已经能被问到」是两件事：官方状态有 `PROCESSING / ACTIVE / FAILED / DELETING`。

改之后两件事分开：

| 层 | 判据 |
| --- | --- |
| 解析 | 优先 `result['structuredContent']`（官方形状），退回 `content` 文本块 JSON，都没有就 `{}` |
| 状态 | `{}` → `STATE_UNKNOWN`（待核对）；`PROCESSING` → `STATE_SENT`（已受理）；`ACTIVE` → `STATE_READABLE`；`FAILED` → `STATE_FAILED` |
| 复查 | `confirm_source()` 调 `get_source` 再判，能把 `sent` 升到 `readable` |

关键在**空响应不再等于成功**：`needs_review=True`，界面会问「上次没拿到明确结果，要重发吗」，默认不重发。

网络异常时写 `STATE_UNKNOWN` 记录后**原样抛出**，绝不自动重试——外发通道下手重发比不重发危险得多。人工确认后可以 `--force` / 界面点 Yes。

### 2.5 AUDIT-RC11-05　quota project 头

```python
McpTransport(token, endpoint=None, timeout=45.0, quota_project=None)
# quota_project 为空时回落读 BFC_NOTEBOOK_QUOTA_PROJECT
if self.quota_project:
    req.add_header("x-goog-user-project", self.quota_project)
```

测试用猴子补丁把 `urllib.request.Request` 换成能记录 header 的假类，断言头确实出现在构造出的请求上，同时断言 `Authorization` 没被挤掉。

---

## 三、为什么这不是「改测试让它过」

| 检查 | 结果 |
| --- | --- |
| rc11 的 25 项有没有被删/改断言 | 没有。25 项原样保留，新增 23 项追加在后面 |
| 有没有把严格断言放松 | 没有。`test_concurrent_double_send` 断言「恰好 1 次」，不是「至少 1 次」 |
| 有没有把失败用例 skip 掉 | 没有。唯一 skip 是既有的 `test_live_probe_against_google`（无网时） |
| 有没有用「捕获所有异常」糊过去 | 没有。异常路径反而**加严**了：网络错必须抛、必须留 `UNKNOWN`、必须不自动重发 |
| 反证用例 | `test_repository_path_would_have_picked_up_the_change` 主动证明「走老路径会带上新内容」，说明冻结不是多余的 |

---

## 四、未验证项（不许当成做完了）

| 项 | 为什么没做 | 怎么才算做完 |
| --- | --- | --- |
| **真实 Google 令牌下的端到端投递** | 本机 `/data/.credentials.yaml` 与进程环境里都没有任何 Google 令牌 | 配 `BFC_NOTEBOOK_TOKEN` + `BFC_NOTEBOOK_QUOTA_PROJECT` 后，对一本真笔记本发一次，再用 `notebook-status --refresh` 看到 `readable` |
| 平台 B（Windows 真机）415 项 | **已做**：本人 Windows 11（Py 3.13.11 / SQLite 3.51.0）`Ran 415 tests in 190.257s` + `OK (skipped=1)`，退出码 0；同机 selfcheck 16/16、gui_smoke 9/9 | — |
| 平台 B（CI）415 项 | **已做**：run `47152213015`（head `9f95c23`）五个 job 全 success，`windows-latest` py3.11 `Ran 415 tests in 206.063s`、py3.13 `197.241s`，均 `OK (skipped=1)`；两档随后 selfcheck 16/16、gui_smoke 9/9 | — |
| GUI 真窗口人工验收 | 只有离屏冒烟 9/9 | 人眼看着点一遍「喂给 Gemini」 |

---

## 五、与上一版（rc11）的对照

| 项 | rc11 | rc12 |
| --- | --- | --- |
| 测试总数 | 392 | **415** |
| 确认后发送的字节 | 回库重造（可能不同） | 冻结的那串（必然相同） |
| 令牌类别来源 | 两份表，漏 mobile | 一份表，正则由表生成 |
| 指纹 | 含生成时间 | 只含内容 |
| 投递记录粒度 | 每任务一条（会被覆盖） | 每 (任务,笔记本) 一条 |
| 投递状态 | 成功/失败 | pending/sent/readable/failed/unknown 五态 |
| 空响应的判定 | 成功 | 待核对，且默认不重发 |
| schema | v4 | v4（未变） |
