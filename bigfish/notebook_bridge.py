"""Gemini Notebook（原 NotebookLM）单向喂料桥.

这个模块只做一件事：把议事厅里某条任务的**快照**作为一份资料，推进用户的
Gemini Notebook 笔记本，好让 Gemini 网页版能直接读到上下文，而不用人肉
复制粘贴。除此之外什么也不做。

为什么把边界写死在这个文件里（而不是靠文档承诺）：

1. **只写不读。** 官方 MCP 有 get_notebook / get_source / list_sources 三个读
   工具，这个模块一个都不用它们的内容去做判断——读回来的东西不能变成票。
2. **不投票、不审批、不推进状态。** 票必须由人（GUI / CLI / MCP）录入。
   这条有测试直接钉住：feed 前后对比 tasks / reviews / approvals 行数必须一致。
3. **工具白名单是硬编码常量。** 只允许 create_notebook 与 create_source，
   加几个只读的用于自检；除此之外的工具一律 ToolNotAllowed。这样即使
   以后 Google 加了 delete_notebook 之类，也不会被这里误调。
4. **凭据只从环境变量/文件读，永不落盘、永不出现在返回值和日志里。**

已知事实（2026-11-30 实测 notebook.googleapis.com/mcp）：

- 服务端 serverInfo 为 StatelessServer，接受 2025-03-26 与 2025-06-18，
  initialize 必须带 protocolVersion，否则 -32602；
- tools/list 匿名可读，tools/call 无凭据回 HTTP 401 + isError:true；
- 工具共 7 个：create_notebook / get_notebook / list_notebooks /
  update_notebook / create_source / get_source / list_sources；
- 没有「让模型生成回答」的工具 —— 所以这里也做不出自动评审，只能喂料。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import __version__
from .security import SCRUB_KINDS, _PATTERNS  # 复用同一套脱敏正则，不另立一套

SERVICE = "bigfish-council"
DEFAULT_ENDPOINT = "https://notebook.googleapis.com/mcp"
PROTOCOL = "2025-03-26"

# 工具白名单：**写只允许新增，读只用于自检**。改这个常量等于改边界，
# 必须同时改 docs/NOTEBOOK-BRIDGE.md 与 tests/test_v011_rc11.py。
WRITE_TOOLS = frozenset({"create_notebook", "create_source"})
READ_TOOLS = frozenset({"get_notebook", "get_source", "list_sources", "list_notebooks"})
ALLOWED_TOOLS = WRITE_TOOLS | READ_TOOLS

ENV_TOKEN = "BFC_NOTEBOOK_TOKEN"
ENV_TOKEN_FILE = "BFC_NOTEBOOK_TOKEN_FILE"
ENV_ENDPOINT = "BFC_NOTEBOOK_ENDPOINT"
ENV_MAX_CHARS = "BFC_NOTEBOOK_MAX_CHARS"

# ADC（Application Default Credentials）签发的令牌必须带项目请求头，
# 否则 Google 回 403 说配额项目未设置。可选：不配就不发这个头（OAuth
# 用户令牌不需要）。
ENV_QUOTA_PROJECT = "BFC_NOTEBOOK_QUOTA_PROJECT"

DEFAULT_MAX_CHARS = 200_000
LOG_NAME = "notebook-feed.jsonl"


class BridgeError(RuntimeError):
    """喂料失败。消息里永远不含凭据。"""


class NotConfigured(BridgeError):
    """没有配置 Google OAuth 访问令牌。"""


class AuthError(BridgeError):
    """令牌无效或过期（HTTP 401/403）。不重试、不静默。"""


class ToolNotAllowed(BridgeError):
    """请求了白名单之外的工具。"""


# --------------------------------------------------------------- 脱敏
def scrub_counted(text: str) -> tuple[str, int]:
    """按 security 的同一套正则脱敏，并返回命中次数。

    不用 security.scrub 是因为它只返回字符串；这里需要知道「到底改过」
    几处，才能在资料里诚实标注「已脱敏 N 处」，而不是默默改掉。
    """
    if not isinstance(text, str):
        return text, 0
    out = text
    hits = 0
    for pat, repl, _kind in _PATTERNS:
        out, n = pat.subn(repl, out)
        hits += n
    return out, hits


# --------------------------------------------------------------- 传输层
def load_token() -> tuple[str, str]:
    """返回 (token, 来源说明)。找不到就抛 NotConfigured，消息不含任何密钥。

    token 只从进程环境或指定文件读；不从数据库读，也不从 argv 读 ——
    argv 会进 shell 历史和 ps，属于泄漏路径。
    """
    tok = (os.environ.get(ENV_TOKEN) or "").strip()
    if tok:
        return tok, "env:" + ENV_TOKEN
    path = (os.environ.get(ENV_TOKEN_FILE) or "").strip()
    if path:
        p = Path(path).expanduser()
        try:
            tok = p.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise NotConfigured("读取令牌文件失败：%s" % exc.__class__.__name__) from None
        if tok:
            return tok, "file:" + str(p)
    raise NotConfigured(
        "未配置 Google 访问令牌。请把 OAuth access token 放进环境变量 %s "
        "（或 %s 指向的文件），不要写进命令行参数。"
        % (ENV_TOKEN, ENV_TOKEN_FILE))


def _endpoint() -> str:
    return (os.environ.get(ENV_ENDPOINT) or DEFAULT_ENDPOINT).strip()


def _parse_sse(raw: str) -> str:
    """从 text/event-stream 体里取最后一条 data: 负载。

    服务端实测回 JSON；但规范允许 SSE，客户端不该因为换了返回形态就崩。
    """
    payload = ""
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            payload = line[5:].strip()
    return payload or raw


class McpTransport:
    """极小的 MCP 客户端：只够 initialize / tools/list / tools/call。

    为什么不用官方 SDK：这里只有一个出站客户端、三个方法，且需要在
    tools/call 之前做工具白名单拦截。用 SDK 反而要在 session 生命周期
    上绕一圈；而议事厅**自己对外提供** MCP 的那一层（mcp_adapter.py）
    早已换成官方 SDK，两件事不冲突。
    """

    def __init__(self, token: str, endpoint: str | None = None, timeout: float = 45.0,
                 quota_project: str | None = None):
        self.token = token or ""
        self.endpoint = endpoint or _endpoint()
        self.timeout = timeout
        self.quota_project = (quota_project
                             if quota_project is not None
                             else (os.environ.get(ENV_QUOTA_PROJECT) or "").strip())
        self._rid = 0
        self._ready = False
        self.calls = 0  # 供测试断言「有没有真的发请求」

    def _next(self) -> int:
        self._rid += 1
        return self._rid

    def _post(self, method: str, params: dict | None = None) -> dict:
        body = json.dumps({"jsonrpc": "2.0", "id": self._next(),
                           "method": method, "params": params or {}},
                          ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.endpoint, data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json, text/event-stream")
        req.add_header("MCP-Protocol-Version", PROTOCOL)
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        if self.quota_project:
            # ADC 路径（gcloud auth application-default）必需。用户 OAuth
            # 令牌不需要，所以只是可选。
            req.add_header("x-goog-user-project", self.quota_project)
        self.calls += 1
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
                ctype = (resp.headers.get("Content-Type") or "").lower()
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            if exc.code in (401, 403):
                raise AuthError(
                    "Google 拒绝了凭据（HTTP %d）。令牌可能过期，请重新获取。"
                    % exc.code) from None
            raise BridgeError("HTTP %d" % exc.code) from None
        except urllib.error.URLError as exc:
            raise BridgeError("连不上 %s（%s）" % (self.endpoint, exc.reason)) from None
        if "text/event-stream" in ctype:
            raw = _parse_sse(raw)
        try:
            payload = json.loads(raw)
        except ValueError:
            raise BridgeError("服务端返回的不是 JSON（前 120 字符）：%r" % raw[:120]) from None
        err = payload.get("error")
        if err:
            raise BridgeError("MCP 错误 %s：%s"
                             % (err.get("code"), err.get("message") or ""))
        return payload.get("result") or {}

    def initialize(self) -> dict:
        res = self._post("initialize", {
            "protocolVersion": PROTOCOL,
            "capabilities": {},
            "clientInfo": {"name": SERVICE, "version": __version__},
        })
        self._ready = True
        return res

    def tools_list(self) -> list[dict]:
        return list((self._post("tools/list") or {}).get("tools") or [])

    def call(self, name: str, arguments: dict) -> dict:
        if name not in ALLOWED_TOOLS:
            raise ToolNotAllowed(
                "工具 %s 不在白名单内（只允许：%s）。这个桥只新增资料，不改不删。"
                % (name, ", ".join(sorted(ALLOWED_TOOLS))))
        if not self._ready:
            self.initialize()
        res = self._post("tools/call", {"name": name, "arguments": arguments})
        if res.get("isError"):
            raise BridgeError("远端工具报错：%s" % _text_of(res))
        return res


def _text_of(result: dict) -> str:
    parts = []
    for blk in result.get("content") or []:
        if isinstance(blk, dict) and blk.get("type") == "text":
            parts.append(str(blk.get("text") or ""))
    return "".join(parts).strip()


# --------------------------------------------------------------- 快照生成
def _max_chars() -> int:
    try:
        return max(2000, int(os.environ.get(ENV_MAX_CHARS) or DEFAULT_MAX_CHARS))
    except ValueError:
        return DEFAULT_MAX_CHARS


def _fmt_ts(ts: Any) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return str(ts)


def build_task_digest(council, tid: str) -> dict:
    """把一条任务渲染成可外发的中文 Markdown 快照。

    **白名单出字段**：只取下面显式列出的键。tickets / executors.token_hash /
    幂等响应 / 审批 evidence 一律不进来 —— 不是因为「应该没有」，而是因为
    代码里根本没有读取它们的语句。
    """
    task = council.get_task(tid)
    version = task["current_version"]
    hits = 0

    def clean(value: Any) -> str:
        nonlocal hits
        text = "" if value is None else str(value)
        out, n = scrub_counted(text)
        hits += n
        return out

    versions = [v for v in council.versions(tid)]
    votes = task.get("votes") or {}
    reviews = task.get("reviews") or []
    approval = task.get("latest_approval")

    lines: list[str] = []
    lines.append("# 大肥鱼议事厅 · 任务快照")
    lines.append("")
    lines.append("- 任务 ID：`%s`" % clean(task.get("id")))
    lines.append("- 标题：%s" % clean(task.get("title")))
    lines.append("- 当前版本：v%s" % clean(version))
    lines.append("- 状态：%s（%s）" % (clean(task.get("status")),
                                     clean(task.get("status_label"))))
    lines.append("- 更新时间：%s" % _fmt_ts(task.get("updated_at")))
    # 刻意**不**写生成时间：它进了正文就进了指纹，同一份内容在不同秒
    # 生成会得到不同 sha256，去重永远失效（rc10 审计第 3 条）。时间只写在
    # 本地投递记录里。
    lines.append("- 快照服务版本：%s" % __version__)
    lines.append("")
    lines.append("## 目标")
    lines.append("")
    lines.append(clean(task.get("goal")) or "（未填写）")
    lines.append("")
    lines.append("## 范围")
    lines.append("")
    lines.append(clean(task.get("scope")) or "（未填写）")
    lines.append("")
    lines.append("## 风险")
    lines.append("")
    lines.append(clean(task.get("risk")) or "（未填写）")
    lines.append("")
    lines.append("## 当前 Prompt（v%s）" % clean(version))
    lines.append("")
    lines.append("```text")
    lines.append(clean(task.get("prompt")) or "（空）")
    lines.append("```")
    lines.append("")
    lines.append("## 版本历史")
    lines.append("")
    if versions:
        lines.append("| 版本 | 创建时间 | 说明 | 字符数 |")
        lines.append("| --- | --- | --- | --- |")
        for v in versions:
            body = str(v.get("prompt") or "")
            lines.append("| v%s | %s | %s | %d |"
                         % (clean(v.get("version")), _fmt_ts(v.get("created_at")),
                            clean(v.get("note")) or "-", len(body)))
    else:
        lines.append("（无）")
    lines.append("")
    lines.append("## 审查与投票（v%s）" % clean(version))
    lines.append("")
    for model in ("gpt", "gemini"):
        slot = votes.get(model) or {}
        verdict = slot.get("verdict")
        label = {"approve": "通过", "reject": "驳回"}.get(verdict, "未投")
        if slot.get("revoked"):
            label = "已撤票"
        lines.append("- %s：%s" % (model.upper(), label))
    lines.append("")
    if reviews:
        for r in reviews:
            body = clean(r.get("content"))
            if len(body) > 4000:
                body = body[:4000] + "\n…（截断，全文请回议事厅查看）"
            lines.append("### %s · %s · %s"
                         % (clean(r.get("model_label") or r.get("model")),
                            clean(r.get("kind")), _fmt_ts(r.get("created_at"))))
            if r.get("verdict"):
                lines.append("")
                lines.append("票型：%s%s"
                             % (clean(r.get("verdict")),
                                "（已撤销）" if r.get("revoked") else ""))
            if body:
                lines.append("")
                lines.append(body)
            lines.append("")
    else:
        lines.append("（尚无审查记录）")
        lines.append("")
    lines.append("## 人类审批")
    lines.append("")
    if approval:
        # 刻意不导出 evidence 字段：那是给人看的证据摘要，可能贴了外部链接
        # 或整段日志，属于「能不能外发」需要人判断的东西，不由本模块决定。
        lines.append("- 决定：%s" % clean(approval.get("decision")))
        lines.append("- 版本：v%s" % clean(approval.get("version")))
        lines.append("- 操作者：%s" % clean(approval.get("actor")))
        lines.append("- 时间：%s" % _fmt_ts(approval.get("created_at")))
        lines.append("- 是否仍生效：%s"
                     % ("是" if approval.get("effective") else "否（已被撤票或版本已变）"))
        note = clean(approval.get("note"))
        if note:
            lines.append("")
            lines.append("备注：%s" % note)
    else:
        lines.append("（尚无审批）")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 边界声明")
    lines.append("")
    lines.append("这份文件由议事厅机器单向生成，只包含任务正文与审查记录，"
                 "不包含任何凭据、执行票、令牌哈希或幂等缓存。")
    lines.append("")
    lines.append("导出前会按项目内同一套规则扫描并替换：%s"
                 % "、".join(SCRUB_KINDS))
    lines.append("")
    lines.append("**它不构成投票。** 审查结论必须由人在议事厅界面或命令行里"
                 "录入；在这里写下的评审意见不会自动计入票数。")
    if hits:
        lines.append("")
        lines.append("> 生成时命中 %d 处疑似凭据形态，已替换为占位符。" % hits)
    text = "\n".join(lines) + "\n"
    limit = _max_chars()
    if len(text) > limit:
        raise BridgeError(
            "快照 %d 字符，超过上限 %d。宁可拒绝也不截断 —— 截断后的评审意见"
            "会给出错误结论。请先精简该任务的审查记录，或用 %s 调大上限。"
            % (len(text), limit, ENV_MAX_CHARS))
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return {
        "task_id": task.get("id"),
        "version": version,
        "status": task.get("status"),
        "text": text,
        "sha256": sha,
        "chars": len(text),
        "scrubbed": hits,
    }

# --------------------------------------------------------------- 编排队列
# 投递记录按 (任务, 笔记本) 各存一行，不再「每任务只存最近一次」。
# 原因（rc10 审计第 3 条）：只存最新一条时，A 本喂过 → 换 B 本 → 再回 A 本，
# 记录已被 B 覆盖，A 会被当成没喂过，于是同一份内容在 A 里出现第二份。
# 指纹只由**正文**算，不含生成时间：跨秒重试才匹配得上同一份内容。
META_KEY = "notebook_feed"           # rc11 旧格式：单键，每任务只留最新一条
RECORD_PREFIX = "notebook_feed:"     # 新格式：(任务, 笔记本) 一行

STATE_PENDING = "pending"    # 已占位，正在发（并发第二次看到这个就该停）
STATE_SENT = "sent"          # 远端受理，但未必可读
STATE_READABLE = "readable"  # get_source 确认 ACTIVE
STATE_FAILED = "failed"      # 远端明确失败
STATE_UNKNOWN = "unknown"    # 网络中断：不知道远端到底建没建

STATE_LABELS = {
    STATE_PENDING: "待核对（正在发送，或上一条没有结果）",
    STATE_SENT: "已受理（远端仍在处理，尚不可读）",
    STATE_READABLE: "可读（远端确认 ACTIVE）",
    STATE_FAILED: "失败（远端明确报错）",
    STATE_UNKNOWN: "待核对（网络中断，不知道远端是否已建）",
}
REMOTE_STATE_LABELS = {"PROCESSING": "已受理（远端处理中）", "ACTIVE": "可读",
                       "FAILED": "失败", "DELETING": "删除中"}


def _record_key(tid: str, notebook: str) -> str:
    return RECORD_PREFIX + str(tid) + ":" + str(notebook)


def _load_record(blob: Any) -> dict:
    try:
        rec = json.loads(blob) if blob else {}
    except (TypeError, ValueError):
        return {}
    return rec if isinstance(rec, dict) else {}


def _record_get(council, tid: str, notebook: str) -> dict:
    row = council.db.one("SELECT value FROM meta WHERE key=?",
                         (_record_key(tid, notebook),))
    return _load_record(row["value"]) if row else {}


def _legacy_record(council, tid: str, notebook: str) -> dict:
    """读取 rc11 的单键格式。旧指纹含生成时间，只能拿来做「待核对」判断。"""
    row = council.db.one("SELECT value FROM meta WHERE key=?", (META_KEY,))
    if row is None:
        return {}
    rec = (_load_record(row["value"]) or {}).get(tid)
    if not isinstance(rec, dict) or rec.get("notebook") != notebook:
        return {}
    return dict(rec)


def feed_status(council, tid: str, notebook: str | None = None) -> dict:
    """某个 (任务, 笔记本) 的最后一条投递记录；没有就返回空 dict。"""
    if notebook:
        rec = _record_get(council, tid, notebook)
        if rec:
            return rec
        return _legacy_record(council, tid, notebook)
    rows = council.db.query(
        "SELECT key, value FROM meta WHERE key LIKE ? ORDER BY key",
        (RECORD_PREFIX + str(tid) + ":%",))
    out = {}
    for r in rows:
        out[r["key"][len(RECORD_PREFIX):]] = _load_record(r["value"])
    legacy = council.db.one("SELECT value FROM meta WHERE key=?", (META_KEY,))
    if legacy:
        rec = (_load_record(legacy["value"]) or {}).get(tid)
        if isinstance(rec, dict) and rec.get("notebook"):
            out.setdefault(rec["notebook"], rec)
    return out


def describe_state(rec: dict) -> str:
    """给人看的一句话状态。远端状态优先于本地记录。"""
    if not rec:
        return "未投递"
    remote = str(rec.get("remote_state") or "").upper()
    if remote in REMOTE_STATE_LABELS:
        return "%s（远端 %s）" % (REMOTE_STATE_LABELS[remote], remote)
    return STATE_LABELS.get(str(rec.get("state") or ""), "未知")


SOURCE_TITLE = "大肥鱼议事厅 · {title} · v{version}"


def _check_notebook(notebook: str) -> str:
    notebook = (notebook or "").strip()
    if not notebook.startswith("notebooks/") or len(notebook) < 12:
        raise BridgeError("笔记本名要写成 notebooks/{id}，当前是 %r" % notebook)
    return notebook


def plan_feed(council, tid: str, notebook: str) -> dict:
    """算出「该不该喂」，**不联网**。dry-run 与真发共用这一套判断。"""
    digest = build_task_digest(council, tid)
    notebook = (notebook or "").strip()
    rec = _record_get(council, tid, notebook)
    legacy = {} if rec else _legacy_record(council, tid, notebook)
    last = rec or legacy
    same = bool(last) and last.get("sha256") == digest["sha256"]
    needs_review = False
    unchanged = False
    if same and last.get("state") in (STATE_SENT, STATE_READABLE):
        unchanged = True
    elif same and last.get("state") in (STATE_PENDING, STATE_UNKNOWN):
        needs_review = True
    elif last and not last.get("state") and last.get("version") == digest["version"]:
        # 旧格式的 sha256 里混着生成时间，和当前指纹对不上。同一版本却对不上
        # 时无法判断是不是同一份内容 —— 交给人核对，不自动再建一份。
        needs_review = True
    return dict(digest, notebook=notebook, last=last, unchanged=unchanged,
                needs_review=needs_review,
                should_feed=(not unchanged) and (not needs_review),
                status_label=describe_state(last))


def _reserve(council, tid: str, notebook: str, sha: str, version: Any,
             chars: int, force: bool) -> tuple[str, dict]:
    """在**同一个写事务**里判断 + 占位，因此并发只有一方能继续往下走。

    返回 (verdict, 旧记录)：ok=可以发 / skip=已喂过 / review=结果未知需核对。
    """
    with council.db.tx() as c:
        row = c.execute("SELECT value FROM meta WHERE key=?",
                        (_record_key(tid, notebook),)).fetchone()
        rec = _load_record(row["value"]) if row else {}
        same = bool(rec) and rec.get("sha256") == sha
        state = rec.get("state")
        if same and not force:
            if state in (STATE_SENT, STATE_READABLE):
                return "skip", rec
            if state in (STATE_PENDING, STATE_UNKNOWN):
                return "review", rec
        placeholder = {
            "at": time.time(), "state": STATE_PENDING, "sha256": sha,
            "chars": chars, "version": version, "notebook": notebook,
        }
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?,?)",
                  (_record_key(tid, notebook),
                   json.dumps(placeholder, ensure_ascii=False, sort_keys=True)))
        return "ok", rec


def _finish(council, tid: str, notebook: str, rec: dict) -> None:
    with council.db.tx() as c:
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?,?)",
                  (_record_key(tid, notebook),
                   json.dumps(rec, ensure_ascii=False, sort_keys=True)))


def feed_task(council, tid: str, notebook: str, transport: "McpTransport | None" = None,
              trace: bool = True, force: bool = False) -> dict:
    """按库里当前内容生成快照并发送（CLI 路径）。

    GUI 不走这里：GUI 在确认框里冻结正文后调 feed_confirmed()，保证
    「看到的」和「发出去的」是同一串字节。
    """
    notebook = _check_notebook(notebook)
    plan = plan_feed(council, tid, notebook)
    if not plan["should_feed"] and not force:
        return {"task_id": tid, "version": plan["version"], "fed": False,
                "reason": ("同版本同笔记本已喂过，指纹一致"
                           if plan["unchanged"] else
                           "上一次投递结果未知，请先核对笔记本再决定是否重发"),
                "needs_review": plan["needs_review"],
                "sha256": plan["sha256"], "notebook": notebook,
                "status_label": plan["status_label"], "last": plan["last"]}
    return feed_confirmed(council, tid, notebook, plan["text"],
                          version=plan["version"], transport=transport,
                          trace=trace, force=force, scrubbed=plan["scrubbed"])


def feed_confirmed(council, tid: str, notebook: str, markdown: str,
                   version: Any = None, transport: "McpTransport | None" = None,
                   trace: bool = True, force: bool = False,
                   scrubbed: int | None = None) -> dict:
    """发送**调用方已确认过的那串正文**，不再回头读数据库。

    GUI 与 CLI 都收口到这里：确认框里显示什么，发出去的就是什么。
    去重按 (任务, 笔记本, 正文指纹)，占位与判断在同一个写事务里完成。
    """
    notebook = _check_notebook(notebook)
    if not isinstance(markdown, str) or not markdown.strip():
        raise BridgeError("确认稿为空，拒绝发送")
    sha = hashlib.sha256(markdown.encode("utf-8")).hexdigest()
    chars = len(markdown)
    injected = transport is not None
    verdict, prev = _reserve(council, tid, notebook, sha, version, chars, force)
    if verdict == "skip":
        return {"task_id": tid, "version": prev.get("version"), "fed": False,
                "reason": "同版本同笔记本已喂过，指纹一致", "sha256": sha,
                "notebook": notebook, "needs_review": False,
                "status_label": describe_state(prev), "last": prev}
    if verdict == "review":
        return {"task_id": tid, "version": prev.get("version"), "fed": False,
                "reason": "上一次投递结果未知（远端可能已经建了资料），"
                          "请先在笔记本里核对；确认没有再去 CLI 加 --force",
                "sha256": sha, "notebook": notebook, "needs_review": True,
                "status_label": describe_state(prev), "last": prev}

    if transport is None:
        # 只有真正要发请求时才读令牌。调用方注入了 transport 就说明它自己负责
        # 鉴权（测试、或未来的其他后端），这里不该再逼它配一个用不上的令牌。
        token, origin = load_token()
        transport = McpTransport(token, timeout=60.0)
    else:
        origin = "injected"
    title = SOURCE_TITLE.format(title=str(tid), version=version if version is not None else "?")
    try:
        result = transport.call("create_source", {
            "parent": notebook,
            "source": {
                "displayName": title,
                "mimeType": "text/markdown",
                "textContent": {"content": markdown},
            },
        })
    except BridgeError as exc:
        # 远端到底建没建？不知道。留一条待核对记录，绝不自动重发。
        rec = {"at": time.time(), "state": STATE_UNKNOWN, "sha256": sha,
               "chars": chars, "version": version, "notebook": notebook,
               "error": exc.__class__.__name__, "token_origin": origin}
        _finish(council, tid, notebook, rec)
        raise

    source = _parse_source(result)
    remote_state = str(source.get("state") or "").upper()
    state = STATE_SENT
    if remote_state == "FAILED":
        state = STATE_FAILED
    elif remote_state == "ACTIVE":
        state = STATE_READABLE
    # 只解析到「已受理」不够：官方资料还有 PROCESSING/ACTIVE/FAILED，
    # 受理不等于可读。用 get_source 追一次（注入 transport 时由调用方决定，
    # 免得测试里的假 transport 被额外调用）。
    if (not injected) and remote_state == "PROCESSING" and source.get("name"):
        try:
            probe = _parse_source(transport.call("get_source", {"name": source["name"]}))
            if probe.get("state"):
                remote_state = str(probe["state"]).upper()
                source.update(probe)
                if remote_state == "ACTIVE":
                    state = STATE_READABLE
                elif remote_state == "FAILED":
                    state = STATE_FAILED
        except BridgeError:
            state = STATE_UNKNOWN
    if not source.get("name"):
        # 没拿到资源名就无从核对，按待核对记账而不是「成功」。
        state = STATE_UNKNOWN if state != STATE_FAILED else state
    rec = {
        "at": time.time(), "state": state, "sha256": sha,
        "chars": chars, "scrubbed": scrubbed, "version": version,
        "notebook": notebook, "source": source, "remote_state": remote_state,
        "status_label": describe_state({"state": state, "remote_state": remote_state}),
        "token_origin": origin, "fetched": transport.calls,
    }
    _finish(council, tid, notebook, rec)
    if trace:
        council.db.audit("notebook_bridge", "notebook.feed", tid,
                          "v%s %d 字符 指纹 %s %s"
                          % (version, chars, sha[:12], state))
    return {"task_id": tid, "version": version, "fed": True,
            "notebook": notebook, "source": source,
            "chars": chars, "scrubbed": scrubbed, "sha256": sha,
            "state": state, "remote_state": remote_state,
            "status_label": rec["status_label"],
            "needs_review": state == STATE_UNKNOWN,
            "token_origin": origin, "fetched": transport.calls}


def confirm_source(council, tid: str, notebook: str,
                   transport: "McpTransport | None" = None) -> dict:
    """用 get_source 复查上一次投递到底可读了没有（CLI notebook-status --refresh）。"""
    notebook = _check_notebook(notebook)
    rec = _record_get(council, tid, notebook)
    name = ((rec.get("source") or {}).get("name") or "").strip()
    if not name:
        raise BridgeError("本地没有记录到资料名，无法复查；请到笔记本里人工核对")
    if transport is None:
        token, origin = load_token()
        transport = McpTransport(token, timeout=60.0)
    else:
        origin = "injected"
    probe = _parse_source(transport.call("get_source", {"name": name}))
    remote = str(probe.get("state") or "").upper()
    state = STATE_SENT
    if remote == "ACTIVE":
        state = STATE_READABLE
    elif remote == "FAILED":
        state = STATE_FAILED
    src = dict(rec.get("source") or {})
    src.update(probe)
    rec.update({"state": state, "remote_state": remote, "source": src,
                "checked_at": time.time(), "token_origin": origin})
    rec["status_label"] = describe_state(rec)
    _finish(council, tid, notebook, rec)
    return rec


def _parse_source(result: dict) -> dict:
    """从 tools/call 结果里挑出资料名与状态。拿不到就返回空，绝不猜。

    优先 structuredContent（官方示例的形状），再退回 text 块；两者都没有
    就返回空 —— 调用方据此判「待核对」，不会把空响应当成功。
    """
    out: dict[str, Any] = {}
    sc = result.get("structuredContent")
    if isinstance(sc, dict):
        cand = sc.get("source") if isinstance(sc.get("source"), dict) else sc
        for k in ("name", "displayName", "state", "mimeType"):
            if cand.get(k) is not None:
                out[k] = cand[k]
        if not out:
            for k in ("name", "displayName", "state", "mimeType"):
                if sc.get(k) is not None:
                    out[k] = sc[k]
    if out:
        return out
    raw = _text_of(result)
    if not raw:
        return {}
    try:
        payload = json.loads(raw)
    except ValueError:
        # 服务端也可能回一行「Created source notebooks/x/sources/y」之类纯文本。
        return {"raw": raw[:160]}
    if not isinstance(payload, dict):
        return {"raw": raw[:160]}
    for k in ("name", "displayName", "state", "mimeType"):
        if payload.get(k) is not None:
            out[k] = payload[k]
    if not out:
        out["raw"] = raw[:160]
    return out


def probe_remote(token: str | None = None, timeout: float = 20.0) -> dict:
    """只读自检：不带令牌也要能拿到工具清单（tools/list 匿名可读）。

    这个函数**不调用任何工具**，只做 initialize + tools/list，
    所以没有副作用，可以随时跑。
    """
    t = McpTransport(token or "", timeout=timeout)
    info = t.initialize()
    tools = t.tools_list()
    names = [str(x.get("name")) for x in tools]
    missing = sorted(WRITE_TOOLS - set(names))
    return {
        "endpoint": t.endpoint,
        "server": (info.get("serverInfo") or {}),
        "protocol": info.get("protocolVersion"),
        "tools": names,
        "missing_write_tools": missing,
        "usable": not missing,
        "read_tools_present": sorted(set(names) & READ_TOOLS),
        "quota_project": getattr(t, "quota_project", "") or "",
        "authenticated": bool(token),
    }
