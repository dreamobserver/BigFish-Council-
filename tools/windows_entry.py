"""Windows 无控制台程序入口。在导入 Uvicorn / Qt 前补齐缺失的标准流。"""
import multiprocessing
import os
import sys


def ensure_standard_streams():
    # PyInstaller --windowed 和 pythonw 的标准流可能是 None。
    # Uvicorn 初始化日志时调用 sys.stdout.isatty()，此时尚未启动监听。
    for attr, mode in (("stdin", "r"), ("stdout", "w"), ("stderr", "w")):
        if getattr(sys, attr) is None:
            setattr(sys, attr, open(os.devnull, mode, encoding="utf-8"))


if __name__ == "__main__":
    multiprocessing.freeze_support()
    ensure_standard_streams()
    from bigfish.__main__ import main
    sys.exit(main())
