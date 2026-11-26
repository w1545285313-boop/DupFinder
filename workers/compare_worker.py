# -*- coding: utf-8 -*-
"""文件夹对比后台线程：QThread 桥接 core.compare.compare_folders。

compare_folders 支持 progress_cb（0~100），worker 直接桥到 Qt 信号。
"""
import logging
import threading

from PyQt6.QtCore import QThread, QObject, pyqtSignal

from core.compare import compare_folders

logger = logging.getLogger("dupfinder")


class CompareSignals(QObject):
    status = pyqtSignal(str)        # 阶段状态文字
    progress = pyqtSignal(int)      # 0~100
    finished = pyqtSignal(object, object, object, object)  # (only_in1, only_in2, common_diff, common_same)
    failed = pyqtSignal(str)


class CompareWorkerThread(QThread):
    def __init__(self, folder1, folder2, parent=None):
        super().__init__(parent)
        self.signals = CompareSignals()
        self.folder1 = folder1
        self.folder2 = folder2
        self._stop = threading.Event()

    def stop(self):
        self._stop.set()

    def run(self):
        try:
            self.signals.status.emit("正在对比两个文件夹…")
            self.signals.progress.emit(0)
            only_in1, only_in2, common_diff, common_same = compare_folders(
                self.folder1, self.folder2, progress_cb=self.signals.progress.emit,
                stop_event=self._stop)
            self.signals.finished.emit(only_in1, only_in2, common_diff, common_same)
        except Exception as e:
            logger.exception("对比线程异常: %s", e)
            self.signals.failed.emit(f"对比失败：{e}")
