# rc12 回滚说明

> 版本 0.1.1-rc12　日期 2026-12-03
> 只讲怎么退，不讲为什么要退。

---

## 0. 结论先行

| 想退掉什么 | 怎么退 | 会不会丢数据 |
| --- | --- | --- |
| 整个 rc12 | 换回 rc11 源码，数据目录不动 | 不丢。但**旧的投递记录会给 rc11 看不见**，见 §2.1 |
| 只关掉喂料能力 | 不配 `BFC_NOTEBOOK_TOKEN`，界面上的按钮点不动 | 不丢 |
| 单次投递记录 | 删 `meta` 里那条键 | 只丢这条记录，不丢任务 |

**没有不可逆的操作**。rc12 没改 schema、没删列、没换密钥格式。

---

## 1. 代码回滚（三种方式）

### 1.1 从 rc11 源码包解包（最保险）

```bash
# 停服
tools/stop-headless.ps1          # Windows
# 或直接关 GUI

# 解到新目录，不要覆盖现有目录（留着对比）
unzip bfc-src-v011rc11.zip -d /path/to/rc11

# 用旧源码 + 原来的数据目录启动
/path/to/rc11/.venv/bin/python -m bigfish --headless \
  --data-dir <原数据目录> --port 3096
```

### 1.2 git 回退

```bash
cd <仓库>
git checkout v0.1.1-rc11      # 或对应 commit
git checkout -b back-to-rc11  # 别在 main 上直接改
```

### 1.3 只关掉新能力（不想退版本）

rc12 的喂料能力只有在配了令牌时才可用。什么都不配就是**完全关闭**：

```bash
unset BFC_NOTEBOOK_TOKEN
unset BFC_NOTEBOOK_TOKEN_FILE
unset BFC_NOTEBOOK_QUOTA_PROJECT
```

界面上「喂给 Gemini」按钮仍然在，但点了会报「未配置令牌」。命令行 `notebook-feed` 退出码非 0。

`--dry-run` 不用令牌也能跑，只打印不发送。

---

## 2. 数据侧：需要清什么

### 2.1 投递记录（可选，通常不用清）

rc12 的键是 `notebook_feed:<tid>|<notebook>`，rc11 只认 `notebook_feed`。退回去之后 rc12 记的那些 rc11 看不见——**表现是「喂过的笔记本变成没喂过」**，再发一次就会多建一份资料。

如果你在降级后还要继续用 rc11 喂料，先把记录导出留底：

```sql
SELECT key, value FROM meta WHERE key LIKE 'notebook_feed%';
```

### 2.2 不要删的东西

| 表 | 为什么不能删 |
| --- | --- |
| `audit` | 里面有 `notebook.feed` 事件。删了等于抹掉「东西发出去过」的证据 |
| `tasks` / `task_versions` | 任务本体，与喂料无关 |
| `secrets/ticket.key` | 换它会让所有已签发的执行票失效（见 rc5 的教训） |

### 2.3 已经发到 Google 的资料

**回滚不会撤回已经发出去的资料。** rc12 只做 `create_source`，没有任何删除工具在白名单里。要删得去 Google 那边手动删。

如果是因为「发错了内容」才回滚，先去那边删，再回滚代码。

---

## 3. 回滚前必须检查的事项

### 3.1 有没有真的喂出去过

```bash
.venv/bin/python -m bigfish.cli --data-dir <dir> notebook-status <task-id>
```

输出里 `state` 是 `readable` 或 `sent` 的，就是真发出去了。

### 3.2 审计记录不要删

```sql
SELECT * FROM audit WHERE action LIKE 'notebook.%';
```

### 3.3 回滚后跑一次全量

```bash
cd <rc11 目录>
.venv/bin/python -m unittest discover -s tests -t .   # 期望 392 项
.venv/bin/python tools/selfcheck.py
```

---

## 4. 回滚后的退化

| 能力 | rc12 | 退回 rc11 / 关掉令牌后 |
| --- | --- | --- |
| 确认后发的字节 == 看到的字节 | 保证 | **退化**：回库重造，期间改动会跟着出去 |
| 移动端令牌被脱敏 | 会 | **退化**：`bfc_mb_` 原样外发 |
| 跨秒重试不重复上传 | 会 | **退化**：指纹含时间，重试就多一份 |
| 「已受理」与「可读」区分 | 区分 | **退化**：都算成功 |
| `x-goog-user-project` 头 | 支持 | **退化**：部分 OAuth 配置 403 |

一句话：回滚到 rc11 意味着**重新接受 GPT 审出来的那五条**。如果只是暂时不想用，用 §1.3（不配令牌）比退版本安全得多。

---

## 5. 常见误判

| 现象 | 是不是回滚没成功 |
| --- | --- |
| 界面按钮还在 | 不是。按钮是常驻控件，没配令牌时会报错 |
| `notebook-status` 说「待核对」 | 不是。这是降级后旧记录（§2.1）的正常表现 |
| `--version` 显示 rc12 | 是。说明还在跑新代码 |
| 日志里有 `notebook.feed` | 不是。历史审计记录不会因为回滚消失 |
