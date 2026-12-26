# -*- coding: utf-8 -*-
"""扫描后台线程：QThread + 信号桥接 core.scanner.ScanWorker。

core 层零 Qt 依赖，此处把回调桥到 Qt 信号（QueuedConnection 由 emit 保证），
UI 只管连信号，线程安全由 QThread + 信号机制兜底。
"""
from PyQt6.QtCore import QThread, pyqtSignal, QObject

from core.models import ScanResult
from core.scanner import ScanCallbacks, ScanWorker


class ScanSignals(QObject):
    status = pyqtSignal(str)          # 顶部状态文字
    file_processed = pyqtSignal(str, str)  # (目录短名, 文件名短名)
    progress = pyqtSignal(int, int)   # (processed, total)
    # (已成形重复组数, 冗余文件数, 可释放字节) —— 扫描过程中实时累计，用于边扫边报
    stats = pyqtSignal(int, int, object)
    finished = pyqtSignal(object)     # ScanResult


class ScanWorkerThread(QThread):
    """在 QThread 中运行一次扫描。stop/pause/resume 线程安全。"""

    def __init__(self, extractor, settings, parent=None):
        super().__init__(parent)
        self.signals = ScanSignals()
        callbacks = ScanCallbacks(
            on_status=self.signals.status.emit,
            on_file=self.signals.file_processed.emit,
            on_progress=self.signals.progress.emit,
            on_stats=self.signals.stats.emit,
        )
        self._worker = ScanWorker(extractor, settings, callbacks=callbacks)

    def run(self):
        try:
            result = self._worker.run()
        except Exception as e:
            import logging
            logging.getLogger("dupfinder").exception("扫描线程异常: %s", e)
            result = ScanResult(mode=self._worker.settings.mode, stopped=True)
        self.signals.finished.emit(result)

    def stop(self):
        self._worker.stop()

    def pause(self):
        self._worker.pause()

    def resume(self):
        self._worker.resume()

    @property
    def is_paused(self):
        return self._worker.is_paused
