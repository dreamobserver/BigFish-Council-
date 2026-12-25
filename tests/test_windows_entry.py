"""用子进程模拟 pythonw，不影响测试运行器的日志流。"""
import subprocess
import sys
import unittest
from pathlib import Path

from tools.windows_entry import ensure_standard_streams


class TestWindowsEntry(unittest.TestCase):
    def test_respects_console_streams(self):
        original = (sys.stdin, sys.stdout, sys.stderr)
        ensure_standard_streams()
        self.assertEqual((sys.stdin, sys.stdout, sys.stderr), original)

    def test_windowed_server_logging_initializes(self):
        result = subprocess.run([sys.executable, "-B", "-c", """
import sys
from tools.windows_entry import ensure_standard_streams
sys.stdin = sys.stdout = sys.stderr = None
ensure_standard_streams()
import uvicorn
uvicorn.Config("bigfish.server:app", log_level="warning", access_log=False)
"""], cwd=Path(__file__).resolve().parents[1], timeout=30)
        self.assertEqual(result.returncode, 0)
