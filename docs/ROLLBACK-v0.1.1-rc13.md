# rc13 回滚说明

> 版本 0.1.1-rc13　日期 2026-12-03
> 回滚目标：v0.1.1-rc12。**数据不需要迁移**——rc12 会忽略本轮新增的两个 JSON 字段。

---

## 1. 什么时候该回滚

| 现象 | 判断 |
| --- | --- |
| 普通发送在**没配令牌**的情况下也留下「待核对」 | 说明跑的是 rc12 的代码，不是 rc13 |
| CLI 在远端明确失败时仍然退出 0 | 同上 |
| GUI 在失败时仍显示「已发送」 | 同上 |

反过来，如果 rc13 之后出现下面这些，属于**预期行为**，不该回滚：

- 同一稿第二次发送返回 `fed=False`、退出码 0（跳过是成功的一种）；
- 结果未知时普通发送被拦、要求 `--force`；
- 旧投递的晚到结果被标成「作废」。

## 2. 回滚步骤（源码方式）

```bash
cd /home/dsh/bigfish-council

# 1. 留一份现场
git status --short > /tmp/rc13-rollback-status.txt
cp -a bigfish /tmp/rc13-bigfish-backup
cp -a tests /tmp/rc13-tests-backup

# 2. 退回到 rc12 的内容（工作区未提交时用 checkout）
git checkout -- bigfish/__init__.py bigfish/cli.py bigfish/gui.py bigfish/notebook_bridge.py
rm -f tests/test_v011_rc13.py

# 3. 确认版本与测试
grep __version__ bigfish/__init__.py        # 应为 0.1.1-rc12
LD_LIBRARY_PATH=/home/dsh/.local/libbfc QT_QPA_PLATFORM=offscreen \
  .venv/bin/python -m unittest discover -s tests -t .   # rc12 应 415 项 OK
```

如果 rc13 已经 commit，把 `git checkout --` 换成 `git checkout <rc12 的 tag 或 commit> -- bigfish/ tests/`。

## 3. 回滚后数据会怎样

| 数据 | 回滚后 |
| --- | --- |
| `meta` 里的投递记录（含 `delivery_id`） | 正常读取，rc12 忽略多出来的字段 |
| 记录 `state=pending` 的条目 | **保持 pending**，rc12 的 `plan_feed()` 不处理 pending → 会被当成「上次结果」参与判断，表现为普通发送可能被拦，需要 `--force` 或手工把该条改成 `unknown`/`failed` |
| 记录 `state=unknown` | 同 rc12 语义：需要 `--force` |
| 数据库其他表 | 完全不受影响（本轮零 DDL） |

如果回滚时正好有 `pending` 记录，又没有正在运行的发送，说明它是残留（进程被杀留下的）。处理办法：

```bash
# 只读看一眼
.venv/bin/python -m bigfish.cli notebook-status <task_id>

# 确认远端没有这份资料后，用 --force 重发一次让它变成 sent/readable
.venv/bin/python -m bigfish.cli notebook-feed <task_id> --notebook <nb> --force
```

## 4. 回滚会丢掉什么

| 丢掉 | 影响 |
| --- | --- |
| 配置失败可直接重试 | 又变回「没配令牌也留 pending」 |
| 不同稿并发拦截 | 两个不同稿可同时在途，远端可能出现两份 |
| 旧结果不覆盖新记录 | 晚到的结算会覆盖新记录（状态可能张冠李戴） |
| CLI 退出码 3/4 | 所有结果又是 0，脚本无法区分 |
| GUI 五分支文案 | 失败又显示成「已发送」 |

换句话说：回滚到 rc12 等于接受 m16504 里「Notebook 外发不能签收」的判定。

## 5. 不建议的回滚方式

- **不要把 `meta` 表整体清空**：会丢掉所有投递历史，之后再发同一稿不会跳过，可能在远端重复建资料。
- **不要降 schema 版本号**：本轮没有 DDL，动版本号只会让 rc12 以为库是「更旧的」或「更新的」，两种都不对。
- **不要用旧的数据库备份覆盖现在这个库**：那会把任务、审批、执行器令牌一起退回去，远超过本轮的改动范围。
