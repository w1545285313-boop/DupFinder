# -*- coding: utf-8 -*-
"""智能聚类后台线程：QThread 桥接 core.clustering.ClusterEngine。

约定同 scan_worker：core 层零 Qt 依赖，此处把进度回调桥到 Qt 信号；
进度回调来自工作线程内部（as_completed 循环），pyqtSignal.emit 跨线程安全，
连接类型自动为 QueuedConnection，主线程槽函数在事件循环中执行。
"""
import logging
import os
import threading

from PyQt6.QtCore import QThread, QObject, pyqtSignal

from core.clustering import ClusterEngine, ClusterCancelled
from core.fileutils import IMAGE_EXTS, VIDEO_EXTS

logger = logging.getLogger("dupfinder")


class ClusterSignals(QObject):
    progress = pyqtSignal(int)              # 0~100
    status = pyqtSignal(str)                # 阶段状态文字
    finished = pyqtSignal(object, int, int, object)  # (sorted_clusters, noise, total_valid, features)
    failed = pyqtSignal(str)                # 失败原因


class ClusterWorkerThread(QThread):
    """在 QThread 中执行一次聚类。stop() 为线程安全取消。"""

    def __init__(self, extractor, folder, feature_type='phash',
                 algorithm='DBSCAN', eps=0.5, min_samples=2,
                 linkage='average', max_workers=8, media_type='image', parent=None):
        super().__init__(parent)
        self.signals = ClusterSignals()
        self.folder = folder
        self.feature_type = feature_type
        self.algorithm = algorithm
        self.eps = eps
        self.min_samples = min_samples
        self.linkage = linkage
        self.max_workers = max_workers
        self.media_type = media_type
        self._engine = ClusterEngine(extractor, max_workers=max_workers)
        self._stop = threading.Event()

    def stop(self):
        self._stop.set()

    def _target_exts(self):
        if self.media_type == 'video':
            return VIDEO_EXTS
        if self.media_type == 'all':
            return IMAGE_EXTS + VIDEO_EXTS
        return IMAGE_EXTS

    def _collect_files(self):
        """收集文件夹内目标媒体文件（跳过隐藏目录与不可读文件）。"""
        exts = self._target_exts()
        paths = []
        for root, dirs, files in os.walk(self.folder):
            dirs[:] = [d for d in dirs if not d.startswith('.')]
            for f in files:
                ext = os.path.splitext(f)[1].lower()
                if ext in exts:
                    full = os.path.join(root, f)
                    try:
                        if os.access(full, os.R_OK):
                            paths.append(full)
                    except Exception:
                        continue
        return paths

    def _on_progress(self, pct):
        if self._stop.is_set():
            raise ClusterCancelled()
        self.signals.progress.emit(pct)

    def run(self):
        try:
            self.signals.status.emit("正在收集文件…")
            paths = self._collect_files()
            if not paths:
                label = {"video": "视频", "all": "图片或视频"}.get(self.media_type, "图片")
                self.signals.failed.emit(f"该文件夹下未找到{label}文件。")
                return
            self.signals.status.emit(f"共 {len(paths)} 个文件，提取特征中…")
            sorted_clusters, noise, total_valid, features = self._engine.run(
                paths,
                feature_type=self.feature_type,
                algorithm=self.algorithm,
                eps=self.eps,
                min_samples=self.min_samples,
                linkage=self.linkage,
                progress_cb=self._on_progress,
                cancel_event=self._stop,
            )
            if sorted_clusters is None:
                self.signals.failed.emit("有效特征不足 2 个，无法聚类。")
                return
            self.signals.finished.emit(sorted_clusters, noise, total_valid, features)
        except ClusterCancelled:
            self.signals.failed.emit("已取消")
        except Exception as e:
            logger.exception("聚类线程异常: %s", e)
            self.signals.failed.emit(f"聚类失败：{e}")
