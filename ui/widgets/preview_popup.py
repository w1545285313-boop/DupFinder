# -*- coding: utf-8 -*-
"""悬浮预览：跟随鼠标的置顶小窗，展示大图 / 视频帧。

解码在后台线程完成（视频 ffmpeg 抽帧可能耗时数秒），完成后经信号
桥回 GUI 线程显示，避免阻塞界面与缩略图事件队列。

过渡（v62）：
- 首次出现整窗淡入，不再"啪"一下弹出来；
- 鼠标离开后延迟隐藏，在相邻缩略图之间移动时窗口不闪；
- 解码期间沿用上一张图，不出现空白小窗（只有真没有图时才等）。
"""
import os
import threading

from PyQt6.QtCore import (
    Qt, QObject, QTimer, QPropertyAnimation, QAbstractAnimation,
    QEasingCurve, pyqtSignal,
)
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QLabel

from ..motion import BASE_MS, FAST_MS, EASE_ENTER, EASE_EXIT
from ..utils import load_preview_qimage


class PreviewSignals(QObject):
    ready = pyqtSignal(int, str, object)  # (请求序号, path, QImage|None)


class PreviewPopup(QWidget):
    # 鼠标离开后延迟隐藏：给"鼠标移到相邻缩略图"留出重新入场的窗口
    HIDE_DELAY_MS = 140

    def __init__(self, parent=None):
        super().__init__(
            parent,
            Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        self._label = QLabel()
        self._label.setProperty("role", "preview")
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._label)

        self._signals = PreviewSignals()
        self._signals.ready.connect(self._on_ready)
        self._request_id = 0
        self._pending_pos = None
        self._threads = []
        self._fade = None              # 当前整窗淡入/淡出动画
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._fade_hide)

    def show_path(self, path, at_pos):
        """后台解码预览图；完成后若仍是最新请求则显示。"""
        self._hide_timer.stop()
        self._cancel_fade()            # 若正在淡出：立即拦下，恢复可见
        self._request_id += 1
        rid = self._request_id
        self._pending_pos = at_pos
        t = threading.Thread(target=self._decode, args=(rid, path), daemon=True)
        t.start()
        # 仅保留最近引用防止线程对象被回收；旧线程结束即丢弃
        self._threads.append(t)
        if len(self._threads) > 8:
            self._threads = self._threads[-8:]

    def _decode(self, rid, path):
        qimg = load_preview_qimage(path)
        self._signals.ready.emit(rid, path, qimg)

    def _on_ready(self, rid, path, qimg):
        if rid != self._request_id:
            return  # 已有更新的悬停请求
        if self._hide_timer.isActive():
            return  # 已安排隐藏，这次结果直接丢弃（避免刚淡出又弹回来）
        if qimg is None:
            self._fade_hide()
            return
        pm = QPixmap.fromImage(qimg)
        self._label.setPixmap(pm)
        self._label.setToolTip(os.path.basename(path))
        self.adjustSize()

        # 放在鼠标右下方，越界时翻转到另一侧
        at_pos = self._pending_pos
        scr = self.screen()
        geo = scr.availableGeometry() if scr else None
        w, h = self.sizeHint().width(), self.sizeHint().height()
        x, y = at_pos.x() + 16, at_pos.y() + 16
        if geo is not None:
            if x + w > geo.right():
                x = at_pos.x() - w - 16
            if y + h > geo.bottom():
                y = at_pos.y() - h - 16
            x = max(geo.left(), min(x, geo.right() - w))
            y = max(geo.top(), min(y, geo.bottom() - h))
        self.move(x, y)

        if self.isVisible():
            return  # 已在显示：直接换图（解码期间窗口里一直是上一张，不空窗）
        self.setWindowOpacity(0.0)
        self.show()
        self.raise_()
        self._fade_window(1.0, BASE_MS)

    # ------------------------------------------------------------- 显隐过渡

    def _fade_window(self, target: float, duration: int):
        self._cancel_fade()
        anim = QPropertyAnimation(self, b"windowOpacity", self)
        anim.setDuration(duration)
        anim.setStartValue(self.windowOpacity())
        anim.setEndValue(target)
        anim.setEasingCurve(EASE_ENTER if target > 0.5 else EASE_EXIT)
        anim.finished.connect(lambda: self._on_fade_done(target))
        self._fade = anim
        anim.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)

    def _on_fade_done(self, target: float):
        self._fade = None
        if target <= 0.0:
            self.hide()
            self.setWindowOpacity(1.0)   # 复位，下次淡入从 0 开始

    def _cancel_fade(self):
        anim, self._fade = self._fade, None
        if anim is None:
            return
        try:
            anim.stop()                  # 淡出途中被叫停：直接恢复不透明
        except RuntimeError:
            pass
        self.setWindowOpacity(1.0)

    def _fade_hide(self):
        if not self.isVisible():
            return
        self._request_id += 1            # 使在途解码结果作废
        self._fade_window(0.0, FAST_MS)

    def hide_preview(self):
        """鼠标离开：延迟隐藏，避免在相邻缩略图之间移动时窗口闪烁。"""
        if not self.isVisible():
            self._request_id += 1        # 使在途解码结果作废
            return
        self._hide_timer.start(self.HIDE_DELAY_MS)

    def hide_now(self):
        """立即隐藏（切页/最小化）：停掉延迟计时并在途请求。"""
        self._hide_timer.stop()
        self._request_id += 1
        self._cancel_fade()
        self.hide()
        self.setWindowOpacity(1.0)
