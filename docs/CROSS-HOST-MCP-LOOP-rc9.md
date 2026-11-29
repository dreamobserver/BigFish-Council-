# rc9 跨设备 MCP 闭环实测记录
# 时间：2026-11-29 09:2x-09:4x (CST) / 01:2x-01:4x (UTC)
# 链路：VPS 容器 (Debian 12, 100.64.0.21) → Tailscale → 家用 Windows 11 (CLIENT-A, 100.64.0.12:3096，Tailscale Serve 仅 tailnet)
# 无 Funnel、无公网入口。

## 0. 环境

| 项 | 值 |
|---|---|
| Windows 主机 | Windows 11 10.0.26200，主机名 CLIENT-A，用户 user-a |
| Python | 3.13.11（venv: D:\\BigFishCouncil\\rc9home\\.venv） |
| SQLite | 3.51.0 |
| 版本 | 0.1.1-rc9 |
| 数据目录 | D:\\BigFishCouncil\\data-rc9（独立库，非生产） |
| 执行器 | executor-e0f39a5e / dsh-vps-ssh / role=executor |
| 监听 | python -m bigfish --headless --port 3096（127.0.0.1） |
| 转发 | tailscale serve --bg --tcp 3096 tcp://127.0.0.1:3096 |

`tailscale serve status`：

```
|-- tcp://client-a.TAILNET.ts.net:3096 (tailnet only)
|-- tcp://100.64.0.12:3096
|-- tcp://[fd7a:115c:a1e0::6b01:48bb]:3096
|--> tcp://127.0.0.1:3096
```

## 1. VPS 直连 /health

```
$ curl -s -m 12 -w '\nHTTP=%{http_code} T=%{time_total}\n' http://100.64.0.12:3096/health
{"status":"ok","service":"bigfish-council","version":"0.1.1-rc9","time":1795915683.579013,"db":"ok","watchdog":true,"maintenance":false}
HTTP=200 T=0.299262
```

## 2. tools/remote_check.py 只读（无 --task-id）

```
通过 6 项，失败 0 项，跳过 1 项
本次范围：只读检查（未 claim/heartbeat/submit）
本脚本走的是真实跨机链路（http://100.64.0.12:3096），不是本地回环模拟。
```

关键项：/health 可达、无 token 被拒（HTTP 401）、MCP initialize（serverInfo=bigfish-council 0.1.1-rc9）、tools/list 返回 5 个工具、无审批/提权工具、council_list_tasks 可用。
闭环被显式 skip——脚本拒绝自动挑任务（rc3 P2-8.1 的约束）。

## 3. 闭环 A：remote_check.py --task-id（claim + heartbeat，不提交）

```
[ok]   council_claim_task 可用  ticket_id=tk-a563ea9a12ef
[ok]   council_heartbeat 可用  lease=1795916097.2860563
[ok]   心跳幂等重放生效  replayed=True lease_equal=True
[skip] council_submit_result 未执行：默认不提交
通过 9 项，失败 0 项，跳过 1 项
```

之后 120s 心跳超时，watchdog 把该任务判成 BLOCKED（`执行器心跳超时，副作用不明确，需人工确认`）——这是 P1-5.1 的预期行为，不是缺陷。

## 4. 闭环 B：claim → heartbeat → 人工取消 → 确认 → submit(cancelled)

```
claim isError= False   ticket=<redacted>  ticket_id=tk-fc7a368be3c7
heartbeat isError= False cancel= False lease= 1795916186.2928362
status= RUNNING

(Windows 侧人工执行 cli cancel，任务进 CANCELLING)

hb1 isError= False cancel= True cancel_ack_required= True
submit isError= False
{"ok": true, "task_id": "task-0f51422194", "run_id": "run-7357f9e07c", "task_status": "CANCELLED"}
final status= CANCELLED
after-cancel heartbeat isError= True err= 执行票已被撤销
```

## 5. 闭环 C：DSH 原生 MCP 工具调用（导入的 connector）

DSH 侧导入 `http://127.0.0.1:3098/mcp`（回环跳板 → 100.64.0.12:3096），
`mcp_connector_health_check` → `connectionState: healthy`、`httpStatus: 200`、`protocolVersion: 2025-03-26`。

MCP 工具连接状态：`Host 已注册 24 个工具`（该连接器整体，bigfish 自身 5 个）。

```
council_claim_task  -> ok  ticket_id=tk-54866bacff8f  expires_at=1795917481.63  max_expires_at=1795938181.63
council_heartbeat   -> ok  task_status=RUNNING  lease_expires_at=1795916784.29
council_heartbeat(同 idempotency_key=loopC-hb-1) -> replayed=true  server_time 与 lease 完全一致
   (Windows 侧人工 cancel → CANCELLING)
council_heartbeat   -> ok  cancel=true  cancel_ack_required=true  task_status=CANCELLING
council_submit_result(status=cancelled) -> ok  run_id=run-48234ecaf9  task_status=CANCELLED
council_task_status -> status=CANCELLED  status_label=已取消  version=1
```

## 6. Windows 侧数据库最终状态（证据）

```
--- tasks ---
('task-f40e5126bf', 'rc9 MCP cross-host loop',  'BLOCKED',   'executor-e0f39a5e', '执行器心跳超时，副作用不明确，需人工确认')
('task-0f51422194', 'rc9 MCP full loop B',      'CANCELLED', 'executor-e0f39a5e', '联调中止，非业务完成')
('task-1652a060b0', 'rc9 DSH-MCP loop C',       'CANCELLED', 'executor-e0f39a5e', '联调中止，非业务完成')
--- runs ---
('run-b84d4d4e21', 'task-f40e5126bf', 'running')
('run-7357f9e07c', 'task-0f51422194', 'cancelled')
('run-48234ecaf9', 'task-1652a060b0', 'cancelled')
--- audit ---
('db.key_healed',        'human_owner', 'ticket.key')
('executor.registered',  'human_owner', 'executor-e0f39a5e')
('approval.approve',     'human_owner', 'task-f40e5126bf')
('approval.approve',     'human_owner', 'task-0f51422194')
('task.cancelling',      'human_owner', 'task-0f51422194')
('approval.approve',     'human_owner', 'task-1652a060b0')
('task.cancelling',      'human_owner', 'task-1652a060b0')
--- tickets (revoked_at 全部已置) ---
3 张票，revoked_at 都有值
```

## 7. 结论

1. rc9 换了 MCP 传输层（官方 SDK）之后，**跨设备链路仍然可用**：协议协商 2025-03-26 / 2025-11-25 均成功。
2. 三个闭环里没有任何一步用 `completed`：A 停在心跳、B 与 C 收在 `cancelled`。**没有污染业务状态**。
3. 取消语义在真实跨机链路上成立：`CANCELLING` → 执行器心跳读到 `cancel_ack_required=true` → `submit(cancelled)` → `CANCELLED` → 之后票被吊销（`执行票已被撤销`）。
4. 心跳幂等在真实链路上成立：同 key 第二次返回 `replayed=true` 且 `server_time` / `lease_expires_at` 与首次完全一致。
5. 链路严格限定在 tailnet：Tailscale Serve `--tcp`（不是 Funnel），Windows 侧 3096 只绑 `127.0.0.1` + tailscaled 的两个转发地址，无公网监听。

## 8. 本轮没做的事（不当作已完成）

- 没有在这条链路上跑 `completed` 收尾（刻意：会污染看板）。
- 公司笔记本（Python 3.14.6）仍未跑。
- GUI 真窗口、exe 打包仍未做。