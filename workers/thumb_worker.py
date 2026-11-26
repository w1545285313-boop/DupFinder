# -*- coding: utf-8 -*-
"""异步缩略图：多 QThread 并行队列生成 QImage，主线程转 QPixmap 并缓存。

线程安全约定：
- worker 线程只做 IO/解码（PIL/ffmpeg），不触碰 GUI 对象；
- 信号只传递 QImage（跨线程安全），QPixmap 在接收方（GUI 线程）转换；
- 退出前必须调用 shutdown()（等所有 worker 停止），否则 QThread 仍在运行时被
  销毁会触发 0xC0000409 原生崩溃（GS 栈校验失败）。
"""
import logging
import os
import threading
from collections import OrderedDict
from queue import Queue, Empty

from PyQt6.QtCore import QThread, QObject, pyqtSignal
from PyQt6.QtGui import QPixmap

from core.fileutils import MAX_THUMB_CACHE

logger = logging.getLogger("dupfinder")

# 并行生成缩略图的线程数（大图 PIL 解码较慢，单线程铺 736 张需数分钟）
THUMB_WORKER_COUNT = 4


class ThumbSignals(QObject):
    ready = pyqtSignal(str, object)  # (path, QImage|None)


class ThumbWorkerThread(QThread):
    """单个消费者：从共享队列取路径生成缩略图。"""

    def __init__(self, generator, queue, pending, lock, parent=None):
        super().__init__(parent)
        self.signals = ThumbSignals()
        self._generator = generator
        self._queue = queue
        self._pending = pending
        self._lock = lock
        self._stop = threading.Event()

    def enqueue(self, path):
        with self._lock:
            if path in self._pending:
                return
            self._pending.add(path)
        self._queue.put(path)

    def run(self):
        ok = fail = total = 0
        fail_first = []
        while not self._stop.is_set():
            try:
                path = self._queue.get(timeout=0.1)
            except Empty:
                continue
            with self._lock:
                self._pending.discard(path)
            total += 1
            try:
                img = self._generator(path)
            except Exception as e:
                img = None
                if len(fail_first) < 5:
                    fail_first.append(f"{os.path.basename(path)}：{type(e).__name__}: {e}")
            if img is not None:
                ok += 1
            else:
                fail += 1
            if total % 50 == 0:
                logger.info(f"[缩略图] 线程{threading.current_thread().ident} 已处理 {total} 个：成功 {ok}，失败 {fail}")
            self.signals.ready.emit(path, img)
        logger.info(f"[缩略图] 线程退出：共 {total}，成功 {ok}，失败 {fail}"
                    + (f"，失败样例：{' | '.join(fail_first)}" if fail_first else ""))

    def shutdown(self):
        self._stop.set()


class ThumbManager(QObject):
    """路径 → QPixmap LRU 缓存 + 多线程异步生成 + 回调分发。"""

    def __init__(self, generator, max_cache=None, parent=None):
        super().__init__(parent)
        self._generator = generator
        self._cache = OrderedDict()
        self._max = max_cache or MAX_THUMB_CACHE
        self._callbacks = {}
        self._queue = Queue()
        self._pending = set()
        self._lock = threading.Lock()
        # 多个 QThread 共享同一队列并行消费；信号全部桥回 GUI 线程
        self._threads = [
            ThumbWorkerThread(generator, self._queue, self._pending, self._lock)
            for _ in range(THUMB_WORKER_COUNT)
        ]
        for t in self._threads:
            t.signals.ready.connect(self._on_ready)
            t.start()

    def request(self, path, callback):
        """请求缩略图：命中缓存立即回调，否则入队异步生成。"""
        pm = self._cache.get(path)
        if pm is not None:
            callback(path, pm)
            return
        self._callbacks[path] = callback
        # 任意 worker 负责入队（带 pending 去重）
        self._threads[0].enqueue(path)

    def cached(self, path):
        return self._cache.get(path)

    def _on_ready(self, path, qimg):
        cb = self._callbacks.pop(path, None)
        pm = None
        if qimg is not None:
            pm = QPixmap.fromImage(qimg)
            if pm.isNull():
                pm = None
            else:
                self._cache[path] = pm
                while len(self._cache) > self._max:
                    self._cache.popitem(last=False)
        if cb:
            cb(path, pm)

    def shutdown(self):
        """停止所有 worker 并等待退出；幂等，可在 aboutToQuit/closeEvent 重复调用。"""
        for t in self._threads:
            t.shutdown()
        for t in self._threads:
            # 生成中的文件解码最多数秒（视频 ffmpeg 限时 5s），等待足够长避免
            # 线程仍在运行时被销毁导致 0xC0000409 原生崩溃
            t.wait(10000)
