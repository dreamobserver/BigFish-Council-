"""本地审批演示。临时数据库、虚构任务，不创建 API、托盘、计时器或外部连接。"""
import secrets
import sys
import tempfile
from pathlib import Path

from PySide6.QtWidgets import QApplication, QDialog, QLabel, QVBoxLayout

from .core import Council
from .db import Database
from .gui import ApprovalPage, DARK_QSS


def seed_demo(council: Council) -> str:
    executor = council.register_executor("demo-local")

    def reviewed(title, goal, scope, prompt, risk="low"):
        tid = council.create_task(title, goal, scope, risk, prompt)["id"]
        council.submit_for_review(tid)
        council.add_review(tid, "gpt", "任务边界清楚，建议保留修改前的对照记录。",
                           "approve", kind="vote")
        council.add_review(tid, "gemini", "同意本次范围。验收时请检查回传结果和异常分支。",
                           "approve", kind="vote")
        return tid

    blocked = reviewed("整理重复备份", "只保留已核对的备份", "演示目录内的副本",
                       "对照文件清单，不确定的文件保持原样。", "high")
    council.approve(blocked, "approve")
    ticket = council.claim(blocked, executor)["ticket"]
    council.submit_result(ticket, executor, "blocked", log="已停止，未删除任何文件。",
                          note="两份备份的校验值不同，需要人工核对。")

    reviewed("补充离线使用说明", "记录首次启动的操作步骤", "仅修改使用说明",
             "补充启动、退出和打开本地演示的步骤。")
    reviewed("为任务列表增加筛选", "按任务风险筛选", "仅修改桌面端任务列表",
             "增加风险下拉框，并在切换筛选条件后重置页码。", "medium")
    tid = reviewed("调整验收页文案", "明确区分待验收和已完成", "桌面状态标签和对应测试",
                   "在人工验收前显示待验收，验收通过后显示已完成。")
    council.approve(tid, "approve")
    ticket = council.claim(tid, executor)["ticket"]
    council.submit_result(ticket, executor, "completed", log="已更新状态标签。未改动任务状态机。",
                          diff='- SUBMITTED: "已完成"\n+ SUBMITTED: "待验收"',
                          tests="演示结果\n✓ 提交结果后显示待验收\n✓ 验收通过后显示已完成",
                          note="已调整状态文字，请查看测试和差异后决定是否通过。")
    return tid


class DemoDialog(QDialog):
    def __init__(self, council, tid):
        super().__init__()
        self.council = council
        self.setWindowTitle("大肥鱼议事厅  ·  本地审批演示")
        self.resize(1040, 740)
        self.setStyleSheet(DARK_QSS)
        layout = QVBoxLayout(self)
        banner = QLabel("本地演示    ·    任务与执行结果均为示例。操作只在本窗口生效，关闭后清空。")
        banner.setStyleSheet("background: #20354c; color: #adceff; padding: 10px; border-radius: 6px;")
        layout.addWidget(banner)
        self.page = ApprovalPage(self)
        layout.addWidget(self.page)
        self.page.show_group("", tid)

    def refresh_all(self):
        self.page.refresh()


def run_demo() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    with tempfile.TemporaryDirectory(prefix="bigfish-demo-") as directory:
        db = Database(Path(directory) / "demo.db")
        try:
            db.init_schema()
            council = Council(db, key=secrets.token_bytes(32))
            dialog = DemoDialog(council, seed_demo(council))
            dialog.show()
            return app.exec()
        finally:
            db.close()
