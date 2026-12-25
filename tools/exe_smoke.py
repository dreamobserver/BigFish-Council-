"""验证本次构建的 onedir 产物。两个入口都只使用随机回环端口和一次性数据库。"""
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bigfish.config import Settings
from bigfish.runtime import open_council


def request(port, method=None, token=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        if method:
            headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
            if token:
                headers["Authorization"] = "Bearer " + token
            params = {"protocolVersion": "2025-03-26", "capabilities": {},
                      "clientInfo": {"name": "smoke", "version": "1"}} if method == "initialize" else {}
            packet = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
            conn.request("POST", "/mcp", json.dumps(packet), headers)
        else:
            conn.request("GET", "/health")
        response = conn.getresponse()
        data = response.read()
        return response.status, json.loads(data) if response.status == 200 else {}
    finally:
        conn.close()


def smoke(exe, headless):
    with tempfile.TemporaryDirectory(prefix="bfc-exe-") as tmp:
        settings = Settings.load(Path(tmp))
        settings.ensure_dirs()
        db, council = open_council(settings)
        try:
            credential = council.register_executor("smoke", "executor")["token"]
        finally:
            db.close()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith(("BFC_", "BIGFISH_", "PYTHON", "QT_"))}
        env.update(QT_QPA_PLATFORM="offscreen", BIGFISH_DATA_DIR=tmp)
        args = ["--headless"] if headless else []
        proc = subprocess.Popen([exe, *args, "--host", "127.0.0.1", "--port", str(port),
                                 "--data-dir", tmp], cwd=tmp, env=env)
        try:
            deadline = time.monotonic() + 35
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError("程序启动后提前退出")
                try:
                    status, health = request(port)
                    if status == 200 and health.get("watchdog"):
                        break
                except OSError:
                    pass
                time.sleep(0.2)
            else:
                raise RuntimeError("服务未按时就绪")
            if health.get("service") != "bigfish-council" or health.get("status") != "ok":
                raise RuntimeError("服务身份或状态错误")
            if request(port, "initialize")[0] != 401:
                raise RuntimeError("未拒绝匿名 MCP 请求")
            status, init = request(port, "initialize", credential)
            if status != 200 or init.get("result", {}).get("serverInfo", {}).get("name") != "bigfish-council":
                raise RuntimeError("MCP 初始化失败，HTTP %d" % status)
            status, listing = request(port, "tools/list", credential)
            names = {t["name"] for t in listing.get("result", {}).get("tools", [])}
            if status != 200 or names != {"council_list_tasks", "council_claim_task",
                                          "council_heartbeat", "council_submit_result",
                                          "council_task_status"}:
                raise RuntimeError("执行器工具列表异常，HTTP %d" % status)
            print("headless" if headless else "Qt offscreen",
                  "OK: health, watchdog, anonymous 401, MCP initialize and 5 executor tools")
        finally:
            # 只终止本测试创建的子进程。它使用独立临时库，不能借此推断正常退出行为。
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=10)


if __name__ == "__main__":
    for key in ("BIGFISH_CONFIG", "BIGFISH_API_HOST", "BIGFISH_API_PORT"):
        os.environ.pop(key, None)
    target = (ROOT / "dist" / "BigFishCouncil" / "BigFishCouncil.exe").resolve(strict=True)
    for mode in (True, False):
        smoke(target, mode)
