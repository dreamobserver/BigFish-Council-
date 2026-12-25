"""Notebook 投递验收的本机版本。临时库 + 独立 CLI 进程 + 内存 HTTP 服务。

不连接 Google，不接受外部目标或令牌。仅验证自己的协议栈和去重逻辑。
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BOOK = "notebooks/loopback"
SOURCE = BOOK + "/sources/one"


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def main():
    documents, calls = [], []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != "/mcp" or self.headers.get("Authorization") != "Bearer local-only":
                self.send_error(403)
                return
            packet = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method, params = packet["method"], packet["params"]
            if method == "initialize":
                result = {"protocolVersion": params["protocolVersion"],
                          "serverInfo": {"name": "local-only", "version": "1"}}
            elif method == "tools/call":
                name, args = params["name"], params["arguments"]
                calls.append(name)
                if name == "create_source" and args["parent"] == BOOK:
                    documents.append(args["source"]["textContent"]["content"])
                    state = "PROCESSING"
                elif name == "get_source" and args["name"] == SOURCE and documents:
                    state = "ACTIVE"
                else:
                    self.send_error(400)
                    return
                result = {"structuredContent": {"state": state, "name": SOURCE}}
            else:
                self.send_error(400)
                return
            body = json.dumps({"jsonrpc": "2.0", "id": packet["id"], "result": result}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with tempfile.TemporaryDirectory(prefix="bfc-notebook-") as tmp, \
            HTTPServer(("127.0.0.1", 0), Handler) as server:
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith(("BFC_", "BIGFISH_")) and not k.upper().endswith("_PROXY")}
        env.update(BIGFISH_DATA_DIR=tmp, BFC_NOTEBOOK_TOKEN="local-only", NO_PROXY="*",
                   BFC_NOTEBOOK_ENDPOINT="http://127.0.0.1:%d/mcp" % server.server_port,
                   PYTHONUTF8="1", PYTHONIOENCODING="utf-8")

        def run(*args):
            output = subprocess.check_output(
                [sys.executable, "-B", "-m", "bigfish.cli", "--data-dir", tmp, *args],
                cwd=ROOT, env=env, timeout=30, encoding="utf-8")
            return json.loads(output)

        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            task = run("task-create", "--title", "议事厅联调", "--prompt", "联调标记：蓝鲸 42")
            feed = ("notebook-feed", task["id"], "--notebook", BOOK)
            plan = run(*feed, "--dry-run")
            check(not calls, "预览不应调用工具")
            pin = ("--expect-sha256", plan["sha256"])
            first = run(*feed, *pin)
            checked = run("notebook-status", task["id"], "--notebook", BOOK, "--refresh")
            second = run(*feed, *pin)
            check(first["fed"] and checked["state"] == "readable"
                  and checked["source"]["name"] == SOURCE, "回执不可读")
            check(documents == [plan["text"]] and "蓝鲸 42" in plan["text"]
                  and hashlib.sha256(documents[0].encode()).hexdigest() == plan["sha256"],
                  "收到的正文与预览不同或文档数量不符")
            check(not second["fed"] and not second["needs_review"]
                  and second["last"]["delivery_id"] == first["delivery_id"]
                  and calls == ["create_source", "get_source", "get_source"], "同稿重复投递")
            print("LOCAL ONLY: readable, preview bytes match, 1 create, 2 reads, replay skipped")
        finally:
            server.shutdown()
            worker.join()


if __name__ == "__main__":
    main()
