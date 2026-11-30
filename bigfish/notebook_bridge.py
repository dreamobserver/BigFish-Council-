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
from .security import _PATTERNS  # 复用同一套脱敏正则，不另立一套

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

    def __init__(self, token: str, endpoint: str | None = None, timeout: float = 45.0):
        self.token = token or ""
        self.endpoint = endpoint or _endpoint()
        self.timeout = timeout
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
    lines.append("- 快照生成：%s · 服务 %s" % (_fmt_ts(time.time()), __version__))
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
# 同一任务 + 同一版本只喂一次：重复推同样的资料只会把笔记本撑满，
# 而 Gemini 侧看到的是同一份内容。指纹存在 meta 表里（随库备份、随库恢复），
# 不新建表 —— schema 版本保持 4，rc11 不需要迁移。
META_KEY = "notebook_feed"


def _feed_state(council) -> dict:
    row = council.db.one("SELECT value FROM meta WHERE key=?", (META_KEY,))
    if row is None:
        return {}
    try:
        state = json.loads(row["value"])
    except (TypeError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def feed_status(council, tid: str) -> dict:
    """某条任务最后一次成功喂料的记录（没有就返回空 dict）。"""
    state = _feed_state(council)
    rec = state.get(tid)
    return dict(rec) if isinstance(rec, dict) else {}


def plan_feed(council, tid: str, notebook: str) -> dict:
    """算出「该不该喂」，**不联网**。先算后发，让 dry-run 与真发共用同一判断。"""
    digest = build_task_digest(council, tid)
    last = feed_status(council, tid)
    same = (last.get("sha256") == digest["sha256"]
            and last.get("version") == digest["version"]
            and last.get("notebook") == notebook)
    return dict(digest, notebook=notebook, last=last, unchanged=same,
                should_feed=not same)


SOURCE_TITLE = "大肥鱼议事厅 · {title} · v{version}"


def _record_feed(council, tid: str, rec: dict) -> None:
    current = _feed_state(council)
    current[tid] = rec
    blob = json.dumps(current, ensure_ascii=False, sort_keys=True)
    with council.db.tx() as c:
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?,?)",
                  (META_KEY, blob))


def feed_task(council, tid: str, notebook: str, transport: "McpTransport | None" = None,
              trace: bool = True) -> dict:
    """把任务快照作为一份 text/markdown 资料推进笔记本。

    notebook 形如 ``notebooks/abc123``。返回值里**没有 token、没有原始响应**，
    只有「喂了什么、多大、脱敏几处、指纹多少」。

    重复调用同版本同笔记本是幂等的：命中指纹直接返回 fed=False，不联网。
    """
    notebook = (notebook or "").strip()
    if not notebook.startswith("notebooks/") or len(notebook) < 12:
        raise BridgeError("笔记本名要写成 notebooks/{id}，当前是 %r" % notebook)
    plan = plan_feed(council, tid, notebook)
    if not plan["should_feed"]:
        return {"task_id": tid, "version": plan["version"], "fed": False,
                "reason": "同版本同笔记本已喂过，指纹一致",
                "sha256": plan["sha256"], "notebook": notebook,
                "last": plan["last"]}

    if transport is None:
        # 只有真正要发请求时才读令牌。调用方注入了 transport 就说明它自己负责
        # 鉴权（测试、或未来的其他后端），这里不该再逼它配一个用不上的令牌。
        token, origin = load_token()
        transport = McpTransport(token, timeout=60.0)
    else:
        origin = "injected"
    title = SOURCE_TITLE.format(title=(plan.get("task_id") or ""),
                                version=plan["version"])
    result = transport.call("create_source", {
        "parent": notebook,
        "source": {
            "displayName": title,
            "mimeType": "text/markdown",
            "textContent": {"content": plan["text"]},
        },
    })
    source = _parse_source(result)
    rec = {
        "at": time.time(),
        "version": plan["version"],
        "sha256": plan["sha256"],
        "chars": plan["chars"],
        "scrubbed": plan["scrubbed"],
        "notebook": notebook,
        "source": source,
        "token_origin": origin,
    }
    _record_feed(council, tid, rec)
    if trace:
        council.db.audit("notebook_bridge", "notebook.feed", tid,
                          "v%s %d 字符 指纹 %s"
                          % (plan["version"], plan["chars"], plan["sha256"][:12]))
    return {"task_id": tid, "version": plan["version"], "fed": True,
            "notebook": notebook, "source": source,
            "chars": plan["chars"], "scrubbed": plan["scrubbed"],
            "sha256": plan["sha256"], "token_origin": origin,
            "fetched": transport.calls}


def _parse_source(result: dict) -> dict:
    """从 tools/call 结果里挑出资料名与状态。拿不到就返回空，绝不猜。"""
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
    out: dict[str, Any] = {}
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
        "authenticated": bool(token),
    }
