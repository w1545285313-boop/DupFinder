# -*- coding: utf-8 -*-
"""Toast 轻量通知：右上角滑入 + 淡入淡出，用于删除/导出等操作反馈。

- Toast.show(parent, text, kind) 静态调用，多个 Toast 自动纵向堆叠；
- 样式取当前主题 QPalette（surface 背景 + 主题文字色），kind 决定描边色；
- 动画：QParallelAnimationGroup（位置右滑 + 透明度淡入）→ 停留 → 淡出销毁。
"""
from PyQt6.QtCore import (
    Qt, QPoint, QPropertyAnimation, QParallelAnimationGroup, QEasingCurve, QTimer,
)
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QWidget, QLabel, QHBoxLayout, QGraphicsOpacityEffect

# 每种 kind 的描边色（明暗主题均可辨认）
_ACCENTS = {
    "info": "#64B5F6",
    "success": "#81C784",
    "warning": "#FFB74D",
    "error": "#CF6679",
}

_toasts = {}   # parent(id) -> list[Toast]


class Toast(QWidget):
    """无边框通知浮层（父窗口子部件，随父窗口移动/关闭）。"""

    def __init__(self, parent: QWidget, text: str, kind: str = "info",
                 duration: int = 2200):
        super().__init__(parent)
        self._duration = duration
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        pal = parent.palette()
        bg = pal.color(QPalette.ColorRole.Base).name(QColor.NameFormat.HexRgb)
        fg = pal.color(QPalette.ColorRole.Text).name(QColor.NameFormat.HexRgb)
        accent = _ACCENTS.get(kind, _ACCENTS["info"])

        self.setStyleSheet(
            f"QWidget {{ background: {bg}; color: {fg};"
            f" border: 1px solid {accent}; border-radius: 8px; }}")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8, 14, 8)
        lay.setSpacing(8)
        label = QLabel(text)
        label.setWordWrap(True)
        label.setMaximumWidth(380)
        lay.addWidget(label)
        self.adjustSize()

    def showEvent(self, event):
        super().showEvent(event)
        self._run_animations()

    def _run_animations(self):
        """右滑入 + 淡入（并行），结束后停留 duration 再淡出。"""
        parent = self.parentWidget()
        if parent is None:
            return
        effect = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(effect)

        x0, y = parent.width(), self.y()
        x1 = max(12, parent.width() - self.width() - 16)
        self.move(x0, y)

        group = QParallelAnimationGroup(self)
        op = QPropertyAnimation(effect, b"opacity", self)
        op.setDuration(200)
        op.setStartValue(0.0)
        op.setEndValue(1.0)
        group.addAnimation(op)
        mv = QPropertyAnimation(self, b"pos", self)
        mv.setDuration(260)
        mv.setStartValue(QPoint(x0, y))
        mv.setEndValue(QPoint(x1, y))
        mv.setEasingCurve(QEasingCurve.Type.OutCubic)
        group.addAnimation(mv)
        self._anim_in = group          # 持有引用防止被回收
        group.finished.connect(self._schedule_close)
        group.start()

    def _schedule_close(self):
        QTimer.singleShot(self._duration, self._fade_out)

    def _fade_out(self):
        effect = self.graphicsEffect()
        if effect is None:
            self.close()
            return
        out = QPropertyAnimation(effect, b"opacity", self)
        out.setDuration(220)
        out.setStartValue(1.0)
        out.setEndValue(0.0)
        out.finished.connect(self.close)
        self._anim_out = out
        out.start()

    def closeEvent(self, event):
        super().closeEvent(event)
        # 从堆叠列表中移除自身
        parent = self.parentWidget()
        if parent is not None:
            stack = _toasts.get(id(parent))
            if stack and self in stack:
                stack.remove(self)

    @staticmethod
    def popup(parent: QWidget, text: str, kind: str = "info", duration: int = 2200):
        """在父窗口右上角弹出 Toast（自动纵向堆叠）。"""
        if parent is None:
            return
        stack = []
        for t in _toasts.get(id(parent), []):
            try:
                if t.isVisible():
                    stack.append(t)
            except RuntimeError:
                # 父控件销毁时旧 Toast 已随之删除：直接丢弃，避免访问悬挂对象
                pass
        if stack:
            _toasts[id(parent)] = stack
        else:
            _toasts.pop(id(parent), None)
        toast = Toast(parent, text, kind, duration)
        idx = len(stack)
        margin = 16
        toast.move(max(12, parent.width() - toast.width() - 16),
                   margin + idx * (toast.height() + 8))
        stack.append(toast)
        _toasts[id(parent)] = stack
        QWidget.show(toast)
