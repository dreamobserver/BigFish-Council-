"""Gemini Notebook（原 NotebookLM）单向喂料桥.

这个模块只做一件事：把议事厅里某条任务的**快照**作为一份资料，推进用户的
Gemini Notebook 笔记本，好让 Gemini 网页版能直接读到上下文，而不用人肉
复制粘贴。除此之外什么也不做。

为什么把边界写死在这个文件里（而不是靠文档承诺）：

1. **只核对投递状态。** get_source 的回执只用于匹配资料和确认状态，
   不把远端正文当成票，也不写回任务。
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

2026-12-20 匿名复查另见 read_source_content / upload_source。本桥不开放这两项。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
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
    """喂料失败。消息里永远不含凭据。

    每条错误都带一个 definitive 判断：True 表示「有证据表明请求没有执行」，
    改完配置可以直接重试；False 表示「可能已经建出资料」，必须先人工核对。
    rc13 复审第 3 条：不能因为「是 4xx」或「有 error 字段」就一律当成没建。
    """

    definitive = False

    def __init__(self, message='', definitive=None):
        super().__init__(message)
        if definitive is not None:
            self.definitive = bool(definitive)


class NotConfigured(BridgeError):
    """没有配置 Google OAuth 访问令牌。请求根本没发出去。"""

    definitive = True


class PreviewChanged(BridgeError):
    """预览与当前稿件不同，未开始投递。"""

    definitive = True


class AuthError(BridgeError):
    """令牌无效或过期（HTTP 401/403）。服务端在执行前就拒绝了。"""

    definitive = True


class ToolNotAllowed(BridgeError):
    """请求了白名单之外的工具。本地就拦住了，请求没发出去。"""

    definitive = True


class RemoteRejected(BridgeError):
    """远端拒绝了请求，但**默认按「可能已执行」处理**。

    PR #3 复审第 3 条：只有拿到可验证的「请求在分发前就被拒」的证据，才由
    调用方显式传 definitive=True（HTTP 400/404/405/406/413/414/415/422、
    JSON-RPC 协议层错误、结构化的 INVALID_ARGUMENT 等）。其余一律 False：
    未知 4xx、含糊的 isError、只有自由文本的报错都记 unknown，要求人工核对
    而不是直接重试。默认值必须 fail-closed，否则以后新加的 4xx 分支会自动
    变成「可以重试」。
    """

    definitive = False


class TransientError(BridgeError):
    """传输过程中出现未预期异常（超时、连接被重置、响应截断）。

    请求可能已经到达远端，所以默认不可重试。
    """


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
        request_id = self._next()
        body = json.dumps({"jsonrpc": "2.0", "id": request_id,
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
            # 服务端错误页可能回显凭据或稿件。只用状态码，不将响应体写进异常或 meta。
            exc.close()
            if exc.code in (401, 403):
                raise AuthError(
                    'Google 拒绝了凭据（HTTP %d）。令牌可能过期，请重新获取。'
                    % exc.code) from None
            if exc.code in (408, 429):
                # 408 = 网关等上游超时，429 = 限流：都可能发生在请求已被受理
                # 之后。不能当成「没建」直接重试（rc13 复审第 3 条）。
                raise RemoteRejected(
                    '远端没有给出明确结果（HTTP %d）' % exc.code) from None
            if exc.code in _HTTP_PRE_EXEC:
                # 这几类 4xx 属于协议层/参数层拒绝，请求没有进入业务处理。
                raise RemoteRejected(
                    '远端在分发前就拒绝了请求（HTTP %d）' % exc.code,
                    definitive=True) from None
            if 400 <= exc.code < 500:
                # 其余 4xx 不能当成「没建」：网关或中间层也可能在处理之后回 4xx。
                raise RemoteRejected(
                    '远端返回 4xx，无法确认请求是否执行（HTTP %d）' % exc.code) from None
            # 5xx：服务端可能在执行到一半时失败，按「不明」处理。
            raise BridgeError('HTTP %d' % exc.code) from None
        except urllib.error.URLError as exc:
            raise BridgeError('连接失败（%s）' % type(exc.reason).__name__) from None
        except Exception as exc:
            # 读超时、连接被重置、响应截断（IncompleteRead）都不继承 URLError，
            # 不接住就会绕过结算、把记录永远留在 pending（rc13 复审第 2 条）。
            raise TransientError(
                '请求结果不明（%s）' % type(exc).__name__
            ) from None
        if "text/event-stream" in ctype:
            raw = _parse_sse(raw)
        try:
            payload = json.loads(raw)
        except ValueError:
            raise TransientError("服务端返回的不是 JSON") from None
        if (not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0"
                or type(payload.get("id")) is not int or payload["id"] != request_id
                or ("error" in payload) == ("result" in payload)):
            raise TransientError("无法将 JSON-RPC 回执与本次请求对应")
        if 'error' in payload:
            err = payload['error']
            if not isinstance(err, dict) or type(err.get('code')) is not int:
                raise TransientError("无法识别的 JSON-RPC 错误")
            code = err.get('code')
            # 协议层错误（解析失败 / 非法请求 / 方法不存在 / 参数不合法）在分发
            # 前就被拒了，可以判定没执行。其余（含 -32000 服务端内部错误）可能
            # 是执行到一半失败，按「不明」处理（rc13 复审第 3 条）。
            pre_exec = code in (-32700, -32600, -32601, -32602)
            raise RemoteRejected(
                'MCP 错误 %d' % code,
                definitive=pre_exec)
        result = payload.get('result')
        if result is None:
            return {}
        if not isinstance(result, dict):
            # 结构异常 = 不知道工具到底跑没跑，交上层按「结果不明」结算。
            raise TransientError(
                '服务端返回了无法识别的 result（%s）' % type(result).__name__)
        return result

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
        if not isinstance(res.get('isError', False), bool):
            raise TransientError("工具回执的 isError 字段格式异常")
        if res.get('isError'):
            # 只有**结构化错误码**能证明「分发前就拒了」。rc13 复审第 3 条：
            # 不能再靠自由文本里出现过某个词来判断 —— 复合报错（先超时后参数
            # 错误）会被误判成可重试。
            code = _tool_error_code(res)
            raise RemoteRejected(
                '远端工具报错（%s）' % (code if code in _TOOL_PRE_EXEC_CODES else '结果不明确'),
                definitive=code in _TOOL_PRE_EXEC_CODES)
        return res


def _result_objects(result: dict):
    """按优先级读结构化结果和各个 JSON 文本块，不拼接不同的回执。"""
    content = result.get("content", [])
    structured = result.get("structuredContent", {})
    if not isinstance(content, list) or not isinstance(structured, dict):
        return
    if structured:
        yield structured
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "text":
            continue
        try:
            obj = json.loads(block.get("text"))
        except (TypeError, ValueError):
            continue
        if isinstance(obj, dict):
            yield obj


# 只有这些 4xx 能证明请求在分发前就被拒了；其余 4xx 一律按「可能已执行」。
_HTTP_PRE_EXEC = frozenset({400, 404, 405, 406, 413, 414, 415, 422})

# 工具层同义：只有结构化码命中这些，才允许普通重试。
_TOOL_PRE_EXEC_CODES = frozenset({
    'INVALID_ARGUMENT', 'OUT_OF_RANGE', 'NOT_FOUND', 'PERMISSION_DENIED',
    'UNAUTHENTICATED', 'FAILED_PRECONDITION', 'UNIMPLEMENTED',
})


def _codes_in(obj):
    """列出可能承载错误码的字段（只认结构化 JSON，不认自由文本）。"""
    if not isinstance(obj, dict):
        return
    source = obj.get('source')
    for holder in (obj.get('error'), source,
                   source.get('error') if isinstance(source, dict) else None):
        if isinstance(holder, dict):
            yield holder.get('code')
            yield holder.get('status')
    yield obj.get('code')
    yield obj.get('status')


def _norm_code(value) -> str:
    if not isinstance(value, str):
        return ''
    text = value.strip().upper()
    if not text:
        return ''
    # google.rpc.Code.INVALID_ARGUMENT -> INVALID_ARGUMENT
    return text.removeprefix("GOOGLE.RPC.CODE.")


def _tool_error_code(result: dict) -> str:
    """从工具结果里取结构化错误码；取不到返回空串。

    rc13 复审第 3 条：判定「请求没执行」不能靠文本里出现某个词。这里只读
    structuredContent 与**能解析成 JSON** 的 text 块；纯自然语言报错一律
    返回空，上层按 unknown 结算。
    """
    if not isinstance(result, dict):
        return ''
    codes = set()
    for holder in _result_objects(result):
        source = holder.get("source")
        if holder.get("name") or (isinstance(source, dict) and source.get("name")):
            return ''  # 同时返回资料名，不能证明写入未执行。
        codes.update(_norm_code(code) for code in _codes_in(holder) if code is not None)
    return codes.pop() if len(codes) == 1 else ''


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
DELIVERY_PREFIX = "dl-"              # rc13：每次投递一个独立编号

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
    if row is None:
        return {}
    return _delivery_record(row["value"])


def _delivery_record(blob: Any) -> dict:
    """有记录却无法解析时保留去重屏障。"""
    return _load_record(blob) or {"state": STATE_UNKNOWN, "error": "InvalidRecord"}


def _legacy_record(council, tid: str, notebook: str) -> dict:
    """读取 rc11 的单键格式。旧指纹含生成时间，只能拿来做「待核对」判断。"""
    row = council.db.one("SELECT value FROM meta WHERE key=?", (META_KEY,))
    if row is None:
        return {}
    rec = (_load_record(row["value"]) or {}).get(tid)
    if not isinstance(rec, dict) or rec.get("notebook") != notebook:
        return {}
    return dict(rec, state=STATE_UNKNOWN, legacy=True)


def feed_status(council, tid: str, notebook: str | None = None) -> dict:
    """某个 (任务, 笔记本) 的最后一条投递记录；没有就返回空 dict。"""
    if notebook:
        rec = _record_get(council, tid, notebook)
        if rec:
            return rec
        return _legacy_record(council, tid, notebook)
    prefix = RECORD_PREFIX + str(tid) + ":"
    rows = council.db.query(
        "SELECT key, value FROM meta WHERE substr(key,1,?)=? ORDER BY key",
        (len(prefix), prefix))
    out = {}
    for r in rows:
        out[r["key"][len(RECORD_PREFIX):]] = _delivery_record(r["value"])
    legacy = council.db.one("SELECT value FROM meta WHERE key=?", (META_KEY,))
    if legacy:
        rec = (_load_record(legacy["value"]) or {}).get(tid)
        if isinstance(rec, dict) and isinstance(rec.get("notebook"), str) and rec["notebook"]:
            out.setdefault(str(tid) + ":" + rec["notebook"],
                           dict(rec, state=STATE_UNKNOWN, legacy=True))
    return out


def describe_state(rec: dict) -> str:
    """只有对应本次投递的有效回执才能显示为成功。"""
    if not rec:
        return "未投递"
    if rec.get("legacy"):
        return "待核对（旧版记录，无法确认正文）"
    if rec.get("probe_error"):
        if rec.get("state") in (STATE_READABLE, STATE_FAILED):
            return "复查失败，待核对。上次确认：" + STATE_LABELS[rec["state"]]
        return "复查失败，待核对"
    if rec.get("state") == STATE_UNKNOWN:
        return "待核对（无法确认远端资料状态）"
    remote = str(rec.get("remote_state") or "").upper()
    if remote in REMOTE_STATE_LABELS:
        return "%s（远端 %s）" % (REMOTE_STATE_LABELS[remote], remote)
    return STATE_LABELS.get(str(rec.get("state") or ""), "未知")


SOURCE_TITLE = "大肥鱼议事厅 · {title} · v{version}"


def _check_notebook(notebook: str) -> str:
    notebook = (notebook or "").strip()
    suffix = notebook.removeprefix("notebooks/")
    if (suffix == notebook or suffix in ("", ".", "..")
            or any(c.isspace() or c in "/?#\\" for c in suffix)):
        raise BridgeError("笔记本名要写成 notebooks/{id}，当前是 %r" % notebook)
    return notebook


def _decision(last: dict, sha: str) -> str:
    """预览与事务内占位共用。旧版、损坏和未决记录都不能当作首次投递。"""
    if not last:
        return "ok"
    state = last.get("state")
    if last.get("probe_error") or state not in (STATE_SENT, STATE_READABLE, STATE_FAILED):
        return "review"
    if state in (STATE_SENT, STATE_READABLE) and last.get("sha256") == sha:
        return "skip"
    return "ok"


def plan_feed(council, tid: str, notebook: str) -> dict:
    """算出「该不该喂」，**不联网**。dry-run 与真发共用这一套判断。"""
    digest = build_task_digest(council, tid)
    notebook = _check_notebook(notebook)
    last = feed_status(council, tid, notebook)
    decision = _decision(last, digest["sha256"])
    return dict(digest, notebook=notebook, last=last, unchanged=decision == "skip",
                needs_review=decision == "review",
                busy=(last.get("state") == STATE_PENDING),
                should_feed=decision == "ok",
                status_label=describe_state(last))


def _reserve(council, tid: str, notebook: str, sha: str, version: Any,
             chars: int, force: bool, force_base: dict | None = None) -> tuple[str, dict, str]:
    """在**同一个写事务**里判断 + 占位，因此并发只有一方能继续往下走。

    返回 (verdict, 旧记录, 本次投递编号)：
      ok      = 占位成功，可以发
      skip    = 同稿已投递成功，不必再发
      review  = 结果未知，或已有另一次投递在途，需人工核对（--force 可越过）
      stale   = 人工确认时看到的记录已变化，不沿用旧授权

    rc13：只要存在 pending 记录就拦（无论正文是否相同）。否则同一任务同一
    笔记本的两个不同稿会同时在途，各建一份资料。PR #3 复审 P2：unknown
    记录同样一律拦（换稿也不行），必须先人工核对再 --force。
    """
    with council.db.tx() as c:
        rec = feed_status(council, tid, notebook)
        if (force and force_base is not None
                and _record_fingerprint(rec) != _record_fingerprint(force_base)):
            return "stale", rec, ""
        decision = _decision(rec, sha)
        if not force and decision != "ok":
            return decision, rec, ""
        did = DELIVERY_PREFIX + uuid.uuid4().hex[:12]
        placeholder = {
            "at": time.time(), "started_at": time.time(), "state": STATE_PENDING,
            "sha256": sha, "chars": chars, "version": version,
            "notebook": notebook, "delivery_id": did,
        }
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?,?)",
                  (_record_key(tid, notebook),
                   json.dumps(placeholder, ensure_ascii=False, sort_keys=True)))
        return "ok", rec, did


def _record_fingerprint(rec: dict) -> str:
    """整条记录的稳定序列化，用来做无 ID 记录的 CAS 比较。"""
    return json.dumps(rec or {}, ensure_ascii=False, sort_keys=True)


def _settle(council, tid: str, notebook: str, delivery_id: str,
            rec: dict | None, base: dict | None = None) -> bool:
    """写回结算结果，**只在自己那次占位还在位时**才写。

    两种 CAS（rc13 复审第 1 条）：
      * 有 delivery_id：当前记录的 ID 必须等于自己的；
      * 没有 delivery_id（rc12 升级来的旧记录）：拿调用方读到的 base 做整条
        记录比较。空 ID 不能当成「不用比较」——否则旧状态查询会盖掉 rc13
        刚写下的新占位。
    返回 False 表示记录已被别人改过，本次结果作废。
    """
    with council.db.tx() as c:
        row = c.execute("SELECT value FROM meta WHERE key=?",
                        (_record_key(tid, notebook),)).fetchone()
        cur = _load_record(row["value"]) if row else {}
        if delivery_id:
            if cur.get('delivery_id') != delivery_id:
                return False
            # 编号相同还不够：同一个 delivery_id 下可能有两次并发复查（一次
            # 超时、一次已经写成 readable）。传了 base 就再做一次整条比较，
            # 晚到的旧结论不能盖掉新结论（PR #3 第 3 条）。
            if base is not None and _record_fingerprint(cur) != _record_fingerprint(base):
                return False
        else:
            if base is None:
                # 既没有编号也没有基线，无法证明还在原位：宁可不写。
                return False
            if _record_fingerprint(cur) != _record_fingerprint(base):
                return False
        if rec is None:
            c.execute("DELETE FROM meta WHERE key=?", (_record_key(tid, notebook),))
        else:
            c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?,?)",
                      (_record_key(tid, notebook),
                       json.dumps(rec, ensure_ascii=False, sort_keys=True)))
        return True


def feed_task(council, tid: str, notebook: str, transport: "McpTransport | None" = None,
              trace: bool = True, force: bool = False, expect_sha256: str | None = None) -> dict:
    """按库里当前内容生成快照并发送（CLI 路径）。

    GUI 不走这里：GUI 在确认框里冻结正文后调 feed_confirmed()，保证
    「看到的」和「发出去的」是同一串字节。
    """
    notebook = _check_notebook(notebook)
    plan = plan_feed(council, tid, notebook)
    if expect_sha256 is not None and expect_sha256.strip().lower() != plan["sha256"]:
        raise PreviewChanged("当前稿件与预览指纹不一致，未发送。请重新运行 --dry-run 核对全文。")
    if not plan["should_feed"] and not force:
        return {"task_id": tid, "version": plan["version"], "fed": False,
                "reason": ("同版本同笔记本已喂过，指纹一致"
                           if plan["unchanged"] else
                           "上一次投递结果未知，请先核对笔记本再决定是否重发"),
                "needs_review": plan["needs_review"],
                "busy": plan.get("busy", False),
                "sha256": plan["sha256"], "notebook": notebook,
                "status_label": plan["status_label"], "last": plan["last"]}
    return feed_confirmed(council, tid, notebook, plan["text"],
                          version=plan["version"], transport=transport,
                          trace=trace, force=force, scrubbed=plan["scrubbed"],
                          force_base=plan["last"] if force else None)


def feed_confirmed(council, tid: str, notebook: str, markdown: str,
                   version: Any = None, transport: "McpTransport | None" = None,
                   trace: bool = True, force: bool = False,
                   scrubbed: int | None = None, force_base: dict | None = None) -> dict:
    """发送**调用方已确认过的那串正文**，不再回头读数据库。

    GUI 与 CLI 都收口到这里：确认框里显示什么，发出去的就是什么。
    去重按 (任务, 笔记本, 正文指纹)，占位与判断在同一个写事务里完成。

    rc13 三条语义：
      * 令牌在占位之前就检查 —— 没配好不会留下「待核对」把同一稿卡死；
      * 每次投递有独立 delivery_id，结算只写自己那一次；
      * fed 只在远端确实受理时为真，明确失败 / 空响应一律不算「已发送」。
    """
    notebook = _check_notebook(notebook)
    if not isinstance(markdown, str) or not markdown.strip():
        raise BridgeError("确认稿为空，拒绝发送")
    sha = hashlib.sha256(markdown.encode("utf-8")).hexdigest()
    chars = len(markdown)
    injected = transport is not None
    origin = "injected"
    if not injected:
        # 只有真正要发请求时才读令牌，而且必须读在占位之前。rc12 是先占位再读，
        # 没配令牌时一个字都没发，却把这一稿记成 pending，补好配置后普通发送
        # 仍被「待核对」拦住 —— 这是 rc13 第 1 条要修的坑。
        token, origin = load_token()
        transport = McpTransport(token, timeout=60.0)

    verdict, prev, delivery_id = _reserve(council, tid, notebook, sha, version, chars,
                                          force, force_base)
    if verdict == "stale":
        return {"task_id": tid, "notebook": notebook, "fed": False, "stale": True,
                "needs_review": True, "last": prev, "sha256": sha,
                "reason": "确认后投递记录已变化，未发送。请重新核对。"}
    if verdict == "skip":
        return {"task_id": tid, "version": prev.get("version"), "fed": False,
                "reason": "同版本同笔记本已喂过，指纹一致", "sha256": sha,
                "notebook": notebook, "needs_review": False, "busy": False,
                "status_label": describe_state(prev), "last": prev,
                "delivery_id": prev.get("delivery_id") or ""}
    if verdict == "review":
        pending = prev.get("state") == STATE_PENDING
        return {"task_id": tid, "version": prev.get("version"), "fed": False,
                "reason": ("另一次投递还没有结算（正在发送，或上次进程中途退出）。"
                           "先到笔记本里核对，确认没有再用 --force 重发"
                           if pending else
                           "上一次投递结果未知（远端可能已经建了资料），"
                           "请先在笔记本里核对；确认没有再去 CLI 加 --force"),
                "sha256": sha, "notebook": notebook, "needs_review": True,
                "busy": pending,
                "status_label": describe_state(prev), "last": prev}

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
    except Exception as exc:
        # 分清「确定没发出去」和「可能已经发出去了」：前者的正确反应是让人
        # 改完配置直接重试，后者必须先把这一稿记成待核对、绝不自动重发。
        # 异常自带 definitive 判定；非 BridgeError（读超时、断连、响应截断）
        # 一律按「不明」处理，并转成 BridgeError 交给上层（rc13 复审第 2 条）。
        definitive = isinstance(exc, BridgeError) and exc.definitive is True
        rec = {'at': time.time(), 'delivery_id': delivery_id,
               'state': STATE_FAILED if definitive else STATE_UNKNOWN,
               'sha256': sha, 'chars': chars, 'version': version,
               'notebook': notebook, 'error': exc.__class__.__name__,
               'token_origin': origin,
               'definitive': definitive}
        rec['status_label'] = describe_state(rec)
        if not _settle(council, tid, notebook, delivery_id, rec):
            raise TransientError("本次错误已过时，请先核对最新投递记录") from None
        if isinstance(exc, BridgeError):
            raise
        raise TransientError(
            '发送过程中出现未预期错误（%s），远端可能已建资料，请先核对'
            % type(exc).__name__) from None

    try:
        source, remote_state, state = _interpret_result(result, transport, injected, notebook)
    except Exception as exc:
        # 响应结构异常时**也要结算**：不能解析就说明不知道远端建没建，记
        # unknown、保留本次尝试编号，并且绝不自动重发（PR #3 第 2 条）。
        rec = {"at": time.time(), "delivery_id": delivery_id,
               "state": STATE_UNKNOWN, "sha256": sha, "chars": chars,
               "version": version, "notebook": notebook,
               "error": "UnparseableResult",
               "detail": type(exc).__name__,
               "token_origin": origin, "definitive": False}
        rec["status_label"] = describe_state(rec)
        _settle(council, tid, notebook, delivery_id, rec)
        raise TransientError(
            "远端返回了无法识别的结果（%s），资料可能已经建了，请先核对"
            % exc.__class__.__name__) from None
    rec = {
        "at": time.time(), "delivery_id": delivery_id, "state": state,
        "sha256": sha, "chars": chars, "scrubbed": scrubbed, "version": version,
        "notebook": notebook, "source": source, "remote_state": remote_state,
        "status_label": describe_state({"state": state, "remote_state": remote_state}),
        "token_origin": origin, "fetched": transport.calls,
    }
    applied = _settle(council, tid, notebook, delivery_id, rec)
    fed = state in (STATE_SENT, STATE_READABLE) and applied
    out = {"task_id": tid, "version": version, "fed": fed,
           "notebook": notebook, "source": source,
           "chars": chars, "scrubbed": scrubbed, "sha256": sha,
           "state": state, "remote_state": remote_state,
           "status_label": rec["status_label"],
           "failed": state == STATE_FAILED,
           "needs_review": (state == STATE_UNKNOWN) or (not applied),
           "applied": applied, "delivery_id": delivery_id,
           "token_origin": origin, "fetched": transport.calls}
    if not applied:
        out["stale"] = True
        out["reason"] = "期间有更新的投递，本次结果已作废（远端可能已建，请到笔记本核对）"
    elif state == STATE_FAILED:
        out["reason"] = "远端报告这份资料失败，没有可用内容"
    elif state == STATE_UNKNOWN:
        out["reason"] = "无法确认目标资料及其状态，请先核对笔记本"
    if trace:
        council.db.audit("notebook_bridge", "notebook.feed", tid,
                          "v%s %d 字符 指纹 %s %s%s"
                          % (version, chars, sha[:12], state,
                             "" if applied else "（已被后一次投递覆盖）"))
    return out


_REMOTE_STATES = {"PROCESSING": STATE_SENT, "ACTIVE": STATE_READABLE,
                  "FAILED": STATE_FAILED}


def _in_notebook(name: str, notebook: str) -> bool:
    prefix = notebook + "/sources/"
    suffix = name.removeprefix(prefix)
    return (name.startswith(prefix) and suffix not in ("", ".", "..")
            and not any(c.isspace() or c in "/?#\\" for c in suffix))


def _probe_source(transport, name: str) -> dict:
    """只接受被查询资料本身的回执，绝不拿另一份资料的状态或名字覆盖它。"""
    probe = _parse_source(transport.call("get_source", {"name": name}))
    if probe.get("name") != name or _state_str(probe.get("state")) not in _REMOTE_STATES:
        raise TransientError("复查回执缺少匹配的资料名或可识别的状态")
    return probe


def _interpret_result(result: dict, transport, injected: bool, notebook: str) -> tuple:
    """把 tools/call 的响应翻译成 (source, 远端状态, 本地状态)。

    任何形状异常都在这里冒泡，由调用方统一收口成 unknown；绝不能因为解析
    失败就把记录丢在 pending（PR #3 复审第 2 条）。
    """
    source = _parse_source(result)
    if source.pop("__bad_state__", False):
        raise ValueError("远端返回的 state 不是字符串")
    remote_state = _state_str(source.get("state"))
    if not _in_notebook(source.get("name", ""), notebook):
        return {}, "", STATE_UNKNOWN
    # 只解析到「已受理」不够：官方资料还有 PROCESSING/ACTIVE/FAILED，
    # 受理不等于可读。用 get_source 追一次（注入 transport 时由调用方决定，
    # 免得测试里的假 transport 被额外调用）。
    if not injected and remote_state == "PROCESSING":
        try:
            source.update(_probe_source(transport, source["name"]))
            remote_state = _state_str(source["state"])
        except Exception:
            return source, "", STATE_UNKNOWN
    return source, remote_state, _REMOTE_STATES.get(remote_state, STATE_UNKNOWN)


def confirm_source(council, tid: str, notebook: str,
                   transport: "McpTransport | None" = None) -> dict:
    """用 get_source 复查上一次投递到底可读了没有（CLI notebook-status --refresh）。

    rc13 复审第 1 条：CAS 基线是**读到的整条记录**，不只是 delivery_id。
    rc12 升级来的旧记录没有 ID，空 ID 不能当成「不用比较」，否则旧查询
    会盖掉期间新写入的占位。
    rc13 复审第 2 条：探测失败（含超时 / 断连 / 响应截断）一律记 unknown，
    不谎报可读；已经是终态的记录不因为一次探测失败而倒退。
    """
    notebook = _check_notebook(notebook)
    rec = _record_get(council, tid, notebook)
    src = _str_fields(rec.get("source"))
    name = src.get("name", "")
    if not _in_notebook(name, notebook):
        raise BridgeError('本地没有匹配的资料名，无法复查；请到笔记本里人工核对')
    delivery_id = str(rec.get('delivery_id') or '')
    if transport is None:
        token, origin = load_token()
        transport = McpTransport(token, timeout=60.0)
    else:
        origin = 'injected'

    probe: dict = {}
    probe_error = ''
    try:
        probe = _probe_source(transport, name)
    except Exception as exc:
        # 探测本身就失败了：远端状态未知，既不能沿用 sent，更不能升成 readable。
        probe_error = type(exc).__name__

    remote = _state_str(probe.get('state'))
    prev_state = str(rec.get('state') or '')
    if probe_error:
        # 可读 / 失败是已经拿到的结论，不因一次探测失败而倒退；
        # 在途、未知、已受理的记录才降级为待核对。
        state = (prev_state if prev_state in (STATE_READABLE, STATE_FAILED)
                 else STATE_UNKNOWN)
    else:
        state = _REMOTE_STATES[remote]

    src.update(probe)
    updated = dict(rec)
    updated.update({'state': state, 'remote_state': remote, 'source': src,
                    'checked_at': time.time(), 'token_origin': origin})
    if probe_error:
        updated['probe_error'] = probe_error
    else:
        updated.pop('probe_error', None)
    updated['status_label'] = describe_state(updated)
    applied = _settle(council, tid, notebook, delivery_id, updated, base=rec)
    if not applied:
        cur = _record_get(council, tid, notebook)
        out = dict(cur)
        out.update({'applied': False, 'stale': True, 'probe_state': state,
                    'status_label': describe_state(cur)})
        return out
    out = dict(updated, applied=True)
    if probe_error:
        out.update({'needs_review': True, 'failed': False,
                    'reason': '状态探测失败，无法确认远端是否可读；稍后再查或人工核对'})
    return out

# --------------------------------------------------------------- 退出码
EXIT_OK = 0
EXIT_PARAM_ERROR = 2          # 确定没生效：配置/参数问题，改完可以正常重试
EXIT_NEEDS_REVIEW = 3         # 不确定有没有生效：先去核对，别当成功也别盲目重试
EXIT_FAILED = 4               # 远端明确失败：资料可能建了但坏了


def exit_code_for(out: dict) -> int:
    """CLI 退出码跟着**实际投递状态**走，不能只看函数有没有返回。

    rc13 第 3 条：远端明确失败或返回空结果时，之前仍然 fed=True、退出码 0，
    脚本会以为发出去了。现在：明确失败 4，结果未知/在途 3，其余 0。
    """
    if not isinstance(out, dict):
        return EXIT_OK
    # 过时结果先判：它没有被采纳，既不能算成功，也不该报成「远端失败」。
    if out.get("stale"):
        return EXIT_NEEDS_REVIEW
    if out.get("failed") or out.get("state") == STATE_FAILED:
        return EXIT_FAILED
    if out.get("needs_review") or out.get("busy"):
        return EXIT_NEEDS_REVIEW
    return EXIT_OK


def exit_code_for_record(rec: dict) -> int:
    """按记录里的状态给退出码（notebook-status 用）。

    rc13 复审第 3 条补漏：pending 和「复查被后一次投递顶掉」也属于
    「还不能当成已完成」，必须返回 3，不能一律 0。
    """
    if not isinstance(rec, dict):
        return EXIT_OK
    if rec.get('stale') or rec.get('probe_error'):
        return EXIT_NEEDS_REVIEW
    state = str(rec.get('state') or '')
    if state == STATE_FAILED:
        return EXIT_FAILED
    if rec and state not in (STATE_SENT, STATE_READABLE):
        return EXIT_NEEDS_REVIEW
    return EXIT_OK


def exit_code_for_error(exc: BaseException) -> int:
    """异常路径的退出码：按「请求有没有可能已经生效」分档。

    rc13 复审第 3 条补漏：CLI 之前遇 BridgeError 一律返回 2，把「配置没填好、
    一个字都没发」和「POST 已经发出去但没等到响应」混成同一档。前者改完配置
    就能重发（2）；后者必须先去笔记本核对，因为远端可能已经建了资料（3）。
    """
    if bool(getattr(exc, 'definitive', False)):
        return EXIT_PARAM_ERROR
    return EXIT_NEEDS_REVIEW


def _parse_source(result: dict) -> dict:
    """从 tools/call 结果里挑出资料名与状态。拿不到就返回空，绝不猜。

    优先 structuredContent（官方示例的形状），再退回 text 块；两者都没有
    就返回空 —— 调用方据此判「待核对」，不会把空响应当成功。
    """
    if not isinstance(result, dict) or result.get("isError") or result.get("error"):
        return {}
    source = {}
    for obj in _result_objects(result):
        candidate = obj.get("source", obj)
        if not isinstance(candidate, dict) or ("source" in obj and obj.get("error")):
            return {}
        # Source 本身可携带处理失败的 google.rpc.Status；只采纳 FAILED，
        # 不保存其中的 message/details。ACTIVE 与错误并存则不算成功。
        if candidate.get("error") and _state_str(candidate.get("state")) != "FAILED":
            return {}
        fields = _str_fields(candidate)
        if fields.get("__bad_state__"):
            return fields
        if not source:
            source = fields
        elif any(k in fields and fields[k] != source.get(k) for k in ("name", "state")):
            # 不能从两份互相矛盾的回执中挑一份报告成功。
            return {}
    return source


_SOURCE_STR_FIELDS = ("name", "displayName", "state", "mimeType")


def _str_fields(obj) -> dict:
    """只收字符串字段。

    形状异常时（name 是 dict、state 是数字等）宁可当「没解析到」，也不能拿
    一个奇怪的值去判 readable，那等于把异常响应当成功（PR #3 第 2 条）。
    """
    if not isinstance(obj, dict):
        return {}
    out = {}
    for k in _SOURCE_STR_FIELDS:
        v = obj.get(k)
        if isinstance(v, str) and v.strip():
            out[k] = v.strip()
    state = obj.get("state")
    if state is not None and not isinstance(state, str):
        # 状态字段是 dict/数字之类：形状不对，交给上层按「结果不明」处理，
        # 不能默默当成 sent（PR #3 第 2 条）。
        out["__bad_state__"] = True
    return out


def _state_str(value) -> str:
    """远端状态只认字符串，统一大写；其他类型一律视为「没给」。"""
    return value.strip().upper() if isinstance(value, str) else ''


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
