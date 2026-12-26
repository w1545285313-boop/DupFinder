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

from ..theme.tokens import MOTION, RADIUS

BASE_MS = MOTION["base"]

# 每种 kind 对应的主题语义色键（真实取当前主题色板，不再写死 pastel）
_ACCENT_KEYS = {
    "info": "primary",
    "success": "success",
    "warning": "warning",
    "error": "error",
}
# 色板缺键时的兜底（与 config 色板同族，深浅主题都可读）
_ACCENT_FALLBACK = {
    "info": "#008292",
    "success": "#2E7D32",
    "warning": "#C84F00",
    "error": "#D32F2F",
}

_toasts = {}   # parent(id) -> list[Toast]


def _theme_colors(widget: QWidget) -> dict:
    """取当前主题色板；拿不到返回空 dict，由调用方走兜底。"""
    win = widget.window()
    tm = getattr(win, "_tm", None)
    theme = getattr(win, "_theme", None)
    colors = getattr(tm, "colors", None)
    if isinstance(colors, dict) and theme in colors:
        return colors[theme] or {}
    return {}


def _opaque(color: QColor, backdrop: QColor) -> QColor:
    """带 alpha 的颜色按 backdrop 合成成不透明色。

    Toast 浮在内容之上，若直接用主题 surface（毛玻璃主题是 #A6F4F5F7 这类半透），
    QSS 的 background 会让底下的结果树透上来，字压在图片缩略图上直接不可读。
    """
    if color.alpha() >= 255:
        return QColor(color)
    a = color.alphaF()
    return QColor(
        round(color.red() * a + backdrop.red() * (1 - a)),
        round(color.green() * a + backdrop.green() * (1 - a)),
        round(color.blue() * a + backdrop.blue() * (1 - a)),
    )


class Toast(QWidget):
    """无边框通知浮层（父窗口子部件，随父窗口移动/关闭）。"""

    def __init__(self, parent: QWidget, text: str, kind: str = "info",
                 duration: int = 2200):
        super().__init__(parent)
        self._duration = duration
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        pal = parent.palette()
        colors = _theme_colors(parent)
        # 底色：主题 surface 优先（与卡片同一层色），按 Window 合成 alpha 后不透明显示
        backdrop = pal.color(QPalette.ColorRole.Window)
        bg = QColor(colors.get("surface") or pal.color(QPalette.ColorRole.Base))
        bg = _opaque(bg, backdrop)
        fg = QColor(colors.get("text_primary") or pal.color(QPalette.ColorRole.Text))
        fg = _opaque(fg, bg)
        accent = QColor(colors.get(_ACCENT_KEYS.get(kind, "primary"))
                        or _ACCENT_FALLBACK.get(kind, _ACCENT_FALLBACK["info"]))
        accent = _opaque(accent, bg)

        self.setStyleSheet(
            f"QWidget {{ background: {bg.name()}; color: {fg.name()};"
            f" border: 1px solid {accent.name()}; border-radius: {RADIUS['sm']}px; }}")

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
        op.setDuration(BASE_MS)
        op.setStartValue(0.0)
        op.setEndValue(1.0)
        group.addAnimation(op)
        mv = QPropertyAnimation(self, b"pos", self)
        mv.setDuration(BASE_MS)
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
        out.setDuration(BASE_MS)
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
