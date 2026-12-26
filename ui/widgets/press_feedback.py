# -*- coding: utf-8 -*-
"""按钮按压反馈：按下 1→0.86（90ms），松手回弹 1.0（130ms）。

QSS 的 :pressed 只能换颜色，给不出"按下去有重量"的触感。这里用极小的 opacity
变化代替位移——不动 geometry 就不会触发布局重算，代价只有一个小面积 offscreen
合成。空闲时把 effect 摘掉，不长期占用缓存层。
"""
from __future__ import annotations

import logging

from PyQt6.QtCore import QEasingCurve, QEvent, QObject, QPropertyAnimation
from PyQt6.QtWidgets import QGraphicsOpacityEffect, QPushButton, QToolButton

_log = logging.getLogger("dupfinder")

# PyQt6 6.11 的 QEvent.Type 里没有 Destroy（Qt6 改成了 DeferredDelete 语义），
# 取不到就退化成只靠 id 复用兜底
_DESTROY = getattr(QEvent.Type, "Destroy", None)

PRESS_OPACITY = 0.86
PRESS_MS = 90
RELEASE_MS = 130


class PressFeedbackFilter(QObject):
    """装在 QApplication 上的全局过滤器，只管 QPushButton / QToolButton。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._states: dict = {}

    @staticmethod
    def _eligible(obj) -> bool:
        if not isinstance(obj, (QPushButton, QToolButton)):
            return False
        try:
            return obj.isEnabled() and not obj.isCheckable()
        except RuntimeError:
            return False

    def _state(self, w):
        st = self._states.get(id(w))
        if st is not None:
            return st
        eff = QGraphicsOpacityEffect(w)
        eff.setOpacity(1.0)
        anim = QPropertyAnimation(eff, b"opacity", w)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        st = [eff, anim]
        anim.finished.connect(lambda: self._on_finished(w, st))
        self._states[id(w)] = st
        return st

    def _on_finished(self, w, st):
        try:
            if st[0].opacity() >= 0.999 and w.graphicsEffect() is st[0]:
                # setGraphicsEffect(None) 会把 effect 一起 delete，状态必须同步丢掉，
                # 否则下次按压拿到的是已销毁的 C++ 对象
                w.setGraphicsEffect(None)
                self._states.pop(id(w), None)
        except RuntimeError:
            self._states.pop(id(w), None)

    def _run(self, w, target: float, duration: int):
        st = self._state(w)
        eff, anim = st
        cur = w.graphicsEffect()
        if cur is not None and cur is not eff:
            return   # 控件上已有别的 effect，不去抢
        w.setGraphicsEffect(eff)
        anim.stop()
        anim.setDuration(duration)
        anim.setStartValue(eff.opacity())
        anim.setEndValue(target)
        anim.start()

    def eventFilter(self, obj, ev):
        # 过滤器的 uncaught 异常在 PyQt6 里会直接 abort 进程（0xC0000409），
        # 一律兜住：宁可这次没动画，也不能崩客户端。
        try:
            t = ev.type()
            if t == QEvent.Type.MouseButtonPress:
                if self._eligible(obj):
                    self._run(obj, PRESS_OPACITY, PRESS_MS)
            elif t in (QEvent.Type.MouseButtonRelease, QEvent.Type.Leave):
                st = self._states.get(id(obj))
                if st is not None:
                    if obj.graphicsEffect() is st[0] and st[0].opacity() < 0.999:
                        self._run(obj, 1.0, RELEASE_MS)
            elif _DESTROY is not None and t == _DESTROY:
                self._states.pop(id(obj), None)
        except Exception:
            _log.warning("按压反馈过滤器异常（已忽略）", exc_info=True)
        return False


_INSTALLED = None


def install(app) -> PressFeedbackFilter:
    """全局只装一份。"""
    global _INSTALLED
    if _INSTALLED is None:
        _INSTALLED = PressFeedbackFilter(app)
        app.installEventFilter(_INSTALLED)
    return _INSTALLED
