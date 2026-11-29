# rc10 发布复核与下一步

2026-11-30，基线为 `v0.1.1-rc10`（`1786a105`）。rc9 发现的三处产品问题和两处重复工作都已修正。下一轮只需补强一条真实页面用例，防止审批队列再次漏项。[rc10 修复矩阵](https://github.com/dreamobserver/BigFish-Council-/blob/1786a10594906ed81af722964d2450f523553d34/docs/FIX-MATRIX-v0.1.1-rc10.md) · [上轮审计原始提交](https://github.com/dreamobserver/BigFish-Council-/commit/d55e2a45ca5173b48c64d9a0a299a58913d85561)

## 独立核验

| 核验对象 | 结果 |
| --- | --- |
| 最终发布附件 | 下载的 ZIP 为 994,951 字节，SHA-256 为 `ead876d5f65c1cef2f6a5e671cfa491b9749f63bd6cf7320daca68afbba63b77`。展开的 135 个文件全部匹配清单的 SHA-256 和标签树的 Git blob。树共 136 个文件，含清单自身。[发布页](https://github.com/dreamobserver/BigFish-Council-/releases/tag/v0.1.1-rc10) · [清单](https://github.com/dreamobserver/BigFish-Council-/blob/1786a10594906ed81af722964d2450f523553d34/SHA256SUMS) |
| Windows，Python 3.13.11 | 在上述附件上独立运行，`Ran 367 tests in 185.156s / OK (skipped=1)`，退出码 0。366 项通过，1 项 Unix SIGINT 用例按平台跳过。随后运行自检 16/16、离屏 GUI 9/9。维护者原始 Windows 日志为 172.637 秒，对应本地较早的夹具；本次复跑覆盖了最终夹具。 |
| CI 与标签 | 第三轮只有 Windows / Python 3.11 的单测步骤失败。夹具修订后的 `46255197567` 和标签提交上的 `46255977488` 都是 5/5 成功。rc10 标签有父提交 `c1d7ed8e`，rc8 标签仍指向原根提交 `5f8cd5a7`。[失败记录](https://github.com/dreamobserver/BigFish-Council-/actions/runs/46252774564) · [夹具修订后 CI](https://github.com/dreamobserver/BigFish-Council-/actions/runs/46255197567) · [最终提交 CI](https://github.com/dreamobserver/BigFish-Council-/actions/runs/46255977488) |

## 审批页还缺的一条回归保障

`ApprovalPage.refresh()` 已把状态筛选交给 SQL。时间戳修订也成立：待审批任务固定为 1000，201 条草稿依次为 1001 到 1201，旧查询的前 200 项必然都是草稿。`assertNotIn` 在提交前后一致。真实页面测试单独传了 `_seed(60)`，61 条记录全部落在窗口内，因此无法区分筛选发生在分页前还是分页后。[页面](https://github.com/dreamobserver/BigFish-Council-/blob/1786a10594906ed81af722964d2450f523553d34/bigfish/gui.py#L841) · [夹具改动](https://github.com/dreamobserver/BigFish-Council-/commit/0f84ccd3f9) · [页面测试](https://github.com/dreamobserver/BigFish-Council-/blob/1786a10594906ed81af722964d2450f523553d34/tests/test_v011_rc10.py#L342)

用临时 SQLite 库和真实离屏页面，仅在测试进程内把 `ApprovalPage.refresh` 换回 rc9 方法，结果如下。每次使用独立的回环端口。

| 页面实现 | 随包的三项审批测试 | 真实页面使用 201 条草稿 |
| --- | --- | --- |
| rc10，先过滤再分页 | 3/3 通过 | 通过，显示目标任务 |
| rc9，先取 200 条再过滤 | 3/3 通过 | 按预期失败，页面遗漏目标任务 |

**给执行者的最小改动**：在 `test_gui_approval_page_shows_it` 复用夹具已有的默认数量，保留当前的页面断言。

```diff
-        t = self._seed(60)
+        t = self._seed()
```

验收时沿用上表两个页面实现，要求旧实现红、现实现绿。同步更正测试报告第 96 行及 AUDIT Q14 对这几条用例的描述：旧写法反例检验数据是否能暴露问题，核心查询用例检验 SQL 筛选，真实页面的大数据量用例才能发现页面调用方式回退。审批页这项已有足够的产品实现，无需引入分页组件或新的查询层。[测试报告](https://github.com/dreamobserver/BigFish-Council-/blob/1786a10594906ed81af722964d2450f523553d34/docs/TEST-REPORT-v0.1.1-rc10.md#L96) · [Q14](https://github.com/dreamobserver/BigFish-Council-/blob/1786a10594906ed81af722964d2450f523553d34/AUDIT.md#L895)

时间精度也应按实际运行时记录。本次 Windows / Python 3.13.11 的 `time.get_clock_info("time")` 报告 `GetSystemTimePreciseAsFileTime()`，标称分辨率为 100 ns。可验证的失效条件是多条记录同一时间，次排序键为随机生成的任务 ID。若恰好 202 条时间全同且 ID 排名均匀，目标进入前 200 的概率为 200/202，约 99%。只有部分记录同时时，概率随并列组变化。第三轮 CI 的实际并列数量和失败频率未知。[排序查询](https://github.com/dreamobserver/BigFish-Council-/blob/1786a10594906ed81af722964d2450f523553d34/bigfish/core.py#L370) · [任务 ID](https://github.com/dreamobserver/BigFish-Council-/blob/1786a10594906ed81af722964d2450f523553d34/bigfish/core.py#L323)

## 上轮问题的收尾

- 旧页面投票与评论现在传入已加载的版本。写事务拒绝过期输入，页面提示后刷新到当前版本，回归用例检查 v2 的票数。[GUI 保存](https://github.com/dreamobserver/BigFish-Council-/blob/1786a10594906ed81af722964d2450f523553d34/bigfish/gui.py#L719) · [事务内检查](https://github.com/dreamobserver/BigFish-Council-/blob/1786a10594906ed81af722964d2450f523553d34/bigfish/core.py#L529) · [真实页面用例](https://github.com/dreamobserver/BigFish-Council-/blob/1786a10594906ed81af722964d2450f523553d34/tests/test_v011_rc10.py#L147)
- 恢复失败检查已覆盖连接重开失败、租约重取失败、维护状态和锁释放。监控页单次刷新及 REST、MCP 复用轻量状态查询也已落地。保留现有事务、租约与官方 MCP SDK。[恢复测试](https://github.com/dreamobserver/BigFish-Council-/blob/1786a10594906ed81af722964d2450f523553d34/tests/test_v011_rc10.py#L195) · [监控用例](https://github.com/dreamobserver/BigFish-Council-/blob/1786a10594906ed81af722964d2450f523553d34/tests/test_v011_rc10.py#L367) · [REST](https://github.com/dreamobserver/BigFish-Council-/blob/1786a10594906ed81af722964d2450f523553d34/bigfish/server.py#L379) · [MCP](https://github.com/dreamobserver/BigFish-Council-/blob/1786a10594906ed81af722964d2450f523553d34/bigfish/mcp_adapter.py#L225)

---

以下为 rc9、rc5 的历史审计，按各段所列版本阅读。

# BigFish Council rc9 验证复核与开发交接

2026-11-29，复核 `main` 的 `4f34311f`。此前 rc6 清单中的 Windows 完整回归、跨进程锁验证和 MCP 协议对接已有新证据。下一轮优先修议事页的版本归属和数据库恢复失败的收尾，再接通审批页已有的 SQL 筛选。

## 哪些验证已经完成

| 证据来源 | 结果 | 覆盖范围 |
| --- | --- | --- |
| 大肥鱼的家庭 Windows 11，Python 3.13.11 | 原始日志为 `Ran 346 tests in 176.258s / OK (skipped=1)`。自检 16/16，离屏 GUI 9/9，三项退出码均为 0 | 原始 GUI 日志的“待审批任务被识别”读取了核心业务状态。切页检查每页访问一次。[测试报告](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/docs/TEST-REPORT-v0.1.1-rc9.md#L187) · [GUI 冒烟断言](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/tools/gui_smoke.py) |
| 本次独立 Windows 复跑 | Python 3.13.11，`Ran 346 tests in 180.577s / OK (skipped=1)`。345 项通过，1 项 Unix SIGINT 退出语义用例在 Windows 跳过。 | `bigfish/`、`tests/`、`tools/` 的 47 个文件逐一匹配远程 Git blob，本机使用临时数据库与回环端口。 |
| GitHub Actions | 此提交 5 个任务全部成功 | Ubuntu 和 Windows 各跑 Python 3.11、3.13，另有一项仓库边界检查。[CI 记录](https://github.com/dreamobserver/BigFish-Council-/actions/runs/46214629321) |
| 大肥鱼的跨设备 MCP 记录 | A 的心跳重放成功，随后超时进入 `BLOCKED`。B、C 确认取消后进入 `CANCELLED`，其中 C 使用 DSH 原生连接器 | 以上来自维护者记录。本次独立运行限于本机。`completed → SUBMITTED` 有本机真实 socket 用例。跨设备正常完成、公司机 Python 3.14.6、真窗口交互和 exe 安装仍待验。[跨设备记录](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/docs/CROSS-HOST-MCP-LOOP-rc9.md#L92) · [本机正常回传](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/tests/test_v011_rc9_socket.py#L239) |

上次把 rc6 测试等待归因于 `Content-Length` 的结论缺少对照证据，撤回。rc9 的系统代理隔离修复有专门的真实 socket 用例，适用于该版 SDK 客户端。rc6 那次等待的成因仍未知。[代理回归测试](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/tests/test_v011_rc9_socket.py#L292)

## 下一轮按这个顺序改

| 优先级 | 本次在 rc9 观察到的行为 | 最小修改与验收 |
| --- | --- | --- |
| 1 · 审查票和草稿 | 同一任务第二次刷新议事页即报 `expected 3, got 2`。另外，打开 v1、在另一入口更新为 v2、从原编辑器保存，实测数据库中的批准票记为 v2，保存后的刷新才报错。|`_loaded` 统一保存任务和版本，按模型分别保存两个编辑器的文字。评论与投票都传入已加载版本。最小做法是传 `version=loaded_version`，沿用核心已有的历史意见规则。若产品要求改版后重新审查，则在写事务内拒绝旧版提交并保留草稿。两种做法均须保证 v2 有效票数保持 0。用真实页面覆盖二次刷新、切任务及外部改版。[草稿与加载](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/gui.py#L613) · [保存](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/gui.py#L698) · [业务写入](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/core.py#L489) |
| 1 · 恢复后的可写状态 | 临时库故障注入有三种结果。安装新密钥失败时，旧密钥和快照后新增的标记任务均恢复。替换后两次重开连接都失败时，维护标志已清除，普通查询却报数据库已关闭。重新取得写者租约失败时，恢复仍返回 `restored=True`。 | 在现有错误列表记录回滚重开失败。租约重取失败须保留维护状态并返回明确错误。若文件已切换，说明当前生效的备份和密钥和恢复服务的下一步，避免操作员盲目重试。保留成功回滚用例，再分别断言两条失败路径的返回值、维护标志和读写行为。[回滚与租约收尾](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/backup.py#L624) |
| 2 · 审批队列 | 先创建一条待审批任务，再创建 201 条草稿。核心筛选能查到该任务，真实审批页显示空待办。 | 页面直接传 `statuses=`，让 SQLite 先过滤再分页。用同一组数据断言页面列表里含目标 ID。若同类待办本身超过 200，再加翻页。[页面](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/gui.py#L819) · [已有查询](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/core.py#L350) |
| 3 · 状态轮询 | 对同一条有一次运行记录的任务，REST 与 MCP 的状态处理函数各执行 7 次 SELECT。已有轻量查询只执行 1 次，三者均读到 `RUNNING`。 | 两个入口复用 `get_task_status_row()`，保留已有字段和错误协议。覆盖已分配、未分配、其他执行器和不存在四种情况。[REST](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/server.py#L363) · [MCP](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/mcp_adapter.py#L220) · [轻量查询](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/core.py#L374) |

审批页可以直接复用现有实现。下段可替换页面里的列表推导，原来的分页大小和排序由 `list_tasks` 负责。

```python
rows = self.win.council.list_tasks(
    statuses=(S.PENDING_APPROVAL, S.REVIEW_PASSED, S.BLOCKED, S.SUBMITTED)
)
```

监控页还有一处可单独删掉的重复工作。`MainWindow.goto("monitor")` 先按通用逻辑调用 `page.refresh()`，随后在监控页分支再次调用同一方法。删去后一个分支，用一次页面切换断言只刷新一次即可。[切页入口](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/gui.py#L1223) · [监控刷新](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/gui.py#L938)

## rc6 建议到 rc9 如何取舍

- **GUI 与 CLI 已共享初始化。** 两端都调用 `runtime.open_council()` 创建同一套数据库与业务对象。审批在现有写事务内核对版本，`Database.tx()` 已处理嵌套保存点与回滚。当前页面漏传版本，修复点在提交参数和对应断言。保留现有模块边界。[公共入口](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/runtime.py#L11) · [CLI](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/cli.py#L28) · [GUI](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/gui.py#L1399) · [审批事务](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/core.py#L698) · [数据库事务](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/db.py#L483)

- **保留现有 MCP SDK 和数据库租约。** rc9 已由官方 SDK 承担传输，已有真客户端和跨机记录。跨进程锁现在也有独立子进程用例，Windows 句柄另有 100 轮并发回归。恢复收尾的两处失败可以在现有函数中修复，新增锁管理器或重写 MCP 都会扩大验证范围。[SDK 适配](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/mcp_adapter.py#L385) · [子进程用例](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/tests/test_v011_rc7.py#L165) · [并发回归](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/tests/test_v011_rc8.py#L94)
- **继续复用状态机、事务、审计列白名单。** 审计包已有 `pattern-scrubbed-unverified` 声明。审批队列、草稿归属和状态轮询可以在各自现有入口修复，无需新增 ORM、通用状态机或第二套服务层。[审计包声明](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/backup.py#L221)
- **低优先级项随相关改动处理。** GUI 暂停失败时按进入前的状态接回服务和信号连接。整理结果回传中已被前置检查拒绝的 `BLOCKED` 分支前，保留原错误语义。这些项目不阻塞前两项修复。[暂停服务](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/gui.py#L1235) · [状态检查](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/core.py#L952) · [结果回传](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/bigfish/core.py#L1070)
- **交接以可观察结果为准。** 给二审者的材料只需受影响的函数、一个修前失败的用例和修后结果。已有 CI、跨设备日志和 [rc8 独立审计](https://github.com/dreamobserver/BigFish-Council-/blob/4f34311f28ddab1ef3f06c3f428210bbc003b801/docs/AUDIT-CODEX-v0.1.1-rc8.md) 可直接复用。没有按仓库或任务拆分的用量明细，无法把账单月的 token 总量归给本项目。

---

以下保留 rc5 审计原文，其中的版本和测试数字均指当时的审计基线。

# BigFish Council v0.1.1-rc5 — 独立代码审计与修复记录

- 审计基线：main @ c6d663d
- 审计分支：review/rc5-hardening-20261120
- 版本基线：0.1.1-rc5
- 基线测试口径：244 项（Linux 结果由项目维护者提供；本次审计环境未执行测试）
- 本分支新增回归测试：5 项；预期总数 249 项，必须实际运行后才能确认
- 状态：Draft review；不构成 rc5 发布签署，不创建 tag

## 结论

rc5 的状态机、审批事务、执行票吊销、幂等重放校验和审计列白名单整体有明确设计，代码注释与测试覆盖也比普通个人项目完整。但恢复路径的两个关键安全保证在实现层面没有完全成立：

1. 维护检查与锁获取存在 TOCTOU 竞态；
2. 恢复世代在维护模式中读取失败后被静默降为 0。

另有密钥自愈失败仍继续启动、CLI 端口预检晚于数据库初始化等问题。本分支对上述四项做了小范围修复并补充五个回归测试。本分支代码尚未执行测试，不能把这些修复视为已验证。

## 本分支已修改

### F-01 — P1：维护模式 guard 与锁获取不是原子操作

位置：bigfish/db.py 的 query / one / execute / _Tx.__enter__。

原实现先调用 _guard()，再获取 _lock。线程 A 可以先通过 guard 并暂停；线程 B 随后取得锁、开启维护并释放锁；A 再取得锁继续访问数据库。这样维护屏障可能放过一个已经排队的读写操作。

修复：所有普通访问改为先获取同一把锁，再在锁内调用 _guard()；事务入口在 guard、BEGIN 或 SAVEPOINT 失败时统一释放锁。

新增测试：
- test_query_guard_is_atomic_with_lock
- test_transaction_guard_is_atomic_with_lock

### F-02 — P1：restore_epoch 读取异常被吞掉，单调递增保证失效

位置：bigfish/backup.py 的 restore_bundle()。

原实现先 enter_maintenance()，再调用 db.restore_epoch()。后者经过普通数据库访问 guard，因此在维护模式中抛出 MaintenanceError；外层 except Exception 把它吞掉并设为 0。随后 _prepare_staging() 计算 max(captured_epoch, staged_epoch)+1，但 captured_epoch 已经不是活库真实世代。

修复：在取得跨恢复锁并进入 _allow_during_maintenance() 后读取当前世代；不再吞掉异常或用 0 兜底。

新增测试：先导出 epoch=0 的快照，再把活库 epoch 提升到 7，恢复后必须得到 epoch=8。

### F-03 — P1：密钥一致性自愈失败时启动流程 fail-open

位置：bigfish/runtime.py:17-20。

原实现捕获 ensure_key_consistency() 的所有异常后直接继续加载密钥并启动 Council。若磁盘密钥与数据库指纹不一致，而修复在换钥前失败，应用可能继续使用未核验的旧密钥；这与该检查负责阻止旧执行票复活的安全职责冲突。原注释还声称失败会留在 audit/log，但这个 except 分支本身没有写日志。

修复：校验失败时关闭已打开的数据库连接并拒绝启动，抛出带原始异常链的明确错误。

新增测试：模拟密钥修复抛错，要求 open_council() 失败，且不得继续调用 load_or_create_key()。

### F-04 — P2：CLI restore 的端口预检发生在打开数据库之后

位置：bigfish/cli.py 的 main()。

原实现先执行 build()，而 build() 会调用 open_council()，其中包括打开数据库、初始化/迁移 schema、检查密钥一致性；之后才检查 API 端口是否被占用。端口保护来得太晚。

修复：restore 命令先加载 Settings 并做端口预检，通过后才调用 open_council()。

新增测试：模拟端口占用，断言在返回拒绝码之前没有打开数据库。

## 仍未解决、发布前必须处理

### F-05 — P1/P2：GUI 停服失败可能被当成成功

位置：bigfish/gui.py 的 MainWindow.pause_services() 与 ApiServer.stop()。

ApiServer.stop() 在 join 超时后没有检查线程是否仍存活；pause_services() 又吞掉 stop/watchdog 的异常，并在操作开始前就设置 _services_paused=True。恢复流程可能在 API 线程未确认退出时继续替换数据库；恢复结束时 ApiServer.start() 若看到旧线程仍活着会直接返回，服务可能无法重新启动。

建议：
- stop 超时后检查 thread.is_alive()，未退出就抛出明确错误；
- pause 只有在 API 与 watchdog 都确认停止后才置为 paused；
- 部分停服失败时要么可靠回滚已停止的服务，要么中止恢复并明确报告；
- 增加真实线程生命周期测试，不能只用 TestClient 或离屏窗口替代。

### F-06 — P1：跨进程恢复互斥仍然只是尽力而为

位置：bigfish/backup.py::_restore_lock、bigfish/cli.py 的端口检查。

恢复锁只互斥多个 restore 调用，不会阻止另一个普通 Database 实例继续写入。端口探测存在 TOCTOU；其他实例可以在探测后启动，或使用不同端口/直接打开同一数据目录。POSIX 下替换文件后，旧连接可能继续写旧 inode，造成数据分叉；Windows 通常表现为替换失败。CLI 的 --force 更是显式绕过端口预检。

本分支把预检前移，但没有声称解决跨进程互斥。建议在所有数据库写者与恢复者之间建立同一套 OS 级进程锁/维护租约；恢复持独占锁，普通进程启动与写入前也必须遵守。仅增加第二次端口探测不能消除竞态。

### F-07 — P1/P2：审计包的“无明文凭据”声明过强

位置：bigfish/backup.py:148-202、bigfish/security.py:34-93。

审计包白名单比列黑名单可靠，这是正确方向。但白名单仍包含 task_versions.prompt 等自由文本，脱敏仅覆盖 BFC token、Bearer、部分 sk-/GitHub/AWS key 和 PEM 私钥。Google API key、Slack token、Stripe sk_live_、通用 password=...、数据库连接串、换行/拆分/编码后的凭据等可能漏过。

因此 manifest 直接写 contains_plaintext_credentials=false，并标注“可外发”，无法由当前正则证明。建议改为明确的 pattern-based 检测声明、加入 manual_review_required=true，并考虑默认不导出 prompt 正文或提供显式 opt-in。不能把“未命中已知正则”表述成“保证无凭据”。

### F-08 — P2：create_app 本身不限制监听地址

serve()、GUI 与 CLI 启动入口有回环校验；但 create_app() 只返回 ASGI app，第三方代码仍可直接用 uvicorn.run(create_app(...), host="0.0.0.0")。这不是当前官方入口的直接漏洞，但应在 API 文档中明确 create_app 不负责 socket bind，部署必须经过 serve()，或提供封装后的唯一启动接口。

### F-09 — P2：自由文本请求没有统一 body size 限制

MCP/HTTP 的 log、diff、tests、detail 等自由文本进入 scrub 和截断前，整个请求体已经被解析进内存。当前部署假设是本机回环/Tailscale 私网，风险有所降低，但错误配置或被控制的执行器仍可能提交超大请求造成内存压力。建议在 ASGI 层设置请求体上限，并在字段 schema 增加长度限制。

## 对 AUDIT.md 中 Q1–Q8 的复核

- Q1 approve：目前看是安全的。核心更新处于 BEGIN IMMEDIATE 事务内，第二个并发审批会读到已变更状态；条件 UPDATE 是额外防线。可选 expected_version 是调用方陈旧版本保护，不是唯一并发锁。
- Q2 secret：仍是模式脱敏，不是拒写或完整 DLP；尤其不能把审计包的 false 声明当作保证。
- Q3 bind host：官方 serve/GUI/CLI 入口做了校验；直接用 ASGI app 自行绑定仍可绕过。
- Q4 restore epoch：基线实现存在 F-02；本分支修复并补充旧快照回滚测试。
- Q5 watchdog/restore：数据库维护竞态由 F-01 修复；GUI 停服确认仍有 F-05。
- Q6 heartbeat：时间戳已在事务锁内获取，当前实现方向正确。
- Q7 audit allowlist：白名单列控制有效；但 allowlist 不能证明自由文本没有凭据，且 dropped_tables 是静态清单。
- Q8 review revoke：撤票会对当前版本重算；对 DISPATCHED/RUNNING/CANCELLING 有显式阻断与吊销逻辑。已提交/已完成任务不自动回滚，属于需要在产品语义中明确的不可逆边界。

## 发布门槛

不要在这些项目完成前打 v0.1.1-rc5 tag：

1. 在 Linux 与 Windows 分别运行完整测试；本分支预期 249 项，实际数量和结果以运行输出为准。
2. 验证 F-01 两个并发回归测试、F-02 epoch=7 恢复旧快照得到 8、F-03 密钥自愈失败时拒绝启动、F-04 端口占用时数据库尚未打开。
3. 完成 Windows 真实 GUI 窗口验收，并验证 API/watchdog 停服超时路径。
4. 完成至少一次跨设备 MCP 闭环回归；注意此前 rc2 的 11/11 不能替代 rc5 验收。
5. 明确跨进程 restore lock 的处理方案，或把它作为有明确限制的发布阻断项。

本分支仅包含可追溯的窄范围修复和审计记录；没有修改 main，没有打 tag，也没有宣称测试已通过。