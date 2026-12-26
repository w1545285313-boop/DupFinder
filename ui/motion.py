# -*- coding: utf-8 -*-
"""统一动效：时长/缓动常量 + 通用动画封装。

约定：UI 动画统一走这里，避免各控件各写一套时长与缓动。
动画结束后必须摘掉 QGraphicsOpacityEffect，避免大列表持续光栅化掉帧。
"""
from PyQt6.QtCore import (
    QAbstractAnimation, QEasingCurve, QPropertyAnimation, QVariantAnimation,
)
from PyQt6.QtWidgets import QGraphicsOpacityEffect

# 时长（毫秒）：唯一来源是 ui/theme/tokens.MOTION，这里只是别名，
# 避免 tokens 与 motion 各写一套、改一处另一处不同步。
from .theme.tokens import MOTION

FAST_MS = MOTION["fast"]
BASE_MS = MOTION["base"]
SLOW_MS = MOTION["slow"]
COUNTUP_MS = 520

# 缓动：进入用 OutCubic（先快后慢），退出用 InCubic（先慢后快）
EASE_ENTER = QEasingCurve.Type.OutCubic
EASE_EXIT = QEasingCurve.Type.InCubic
EASE_STANDARD = QEasingCurve.Type.OutCubic

UNLIMITED_HEIGHT = 16777215  # QWIDGETSIZE_MAX


def animate_max_height(widget, start: int, end: int, duration: int = BASE_MS,
                       easing=EASE_STANDARD) -> QPropertyAnimation:
    """对控件的 maximumHeight 做动画；调用方负责持有引用并在下次动画前 stop。"""
    anim = QPropertyAnimation(widget, b"maximumHeight", widget)
    anim.setDuration(duration)
    anim.setStartValue(int(start))
    anim.setEndValue(int(end))
    anim.setEasingCurve(easing)
    return anim


def _stop_prev(widget):
    """停掉该控件上仍在跑的上一次淡入/淡出，避免两个 effect 互相摘掉对方。"""
    prev = getattr(widget, "_motion_fade", None)
    if prev is not None:
        try:
            prev.stop()
        except RuntimeError:
            pass
        widget._motion_fade = None


def fade_in(widget, duration: int = BASE_MS) -> QPropertyAnimation:
    """整体淡入；动画结束自动摘除 effect 并销毁动画对象。"""
    _stop_prev(widget)
    eff = QGraphicsOpacityEffect(widget)
    widget.setGraphicsEffect(eff)
    anim = QPropertyAnimation(eff, b"opacity", widget)
    anim.setDuration(duration)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(EASE_ENTER)

    def done():
        # 只有自己还是“当前动画”时才摘 effect（被后来者接管时不能动它）
        if getattr(widget, "_motion_fade", None) is anim:
            widget._motion_fade = None
            widget.setGraphicsEffect(None)

    anim.finished.connect(done)
    widget._motion_fade = anim
    anim.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)
    return anim


def count_up(parent, start: int, end: int, duration: int = COUNTUP_MS) -> QVariantAnimation:
    """整数递增动画（统计数字 count-up）；调用方连接 valueChanged 并在结束时销毁。"""
    anim = QVariantAnimation(parent)
    anim.setDuration(duration)
    anim.setStartValue(int(start))
    anim.setEndValue(int(end))
    anim.setEasingCurve(EASE_STANDARD)
    return anim


def fade_out(widget, duration: int = FAST_MS, on_finished=None) -> QPropertyAnimation:
    """整体淡出；结束摘除 effect 并执行回调（通常用来 hide()）。

    与 fade_in 对称：effect 只在这段时间内存在，不会常驻光栅化。
    """
    _stop_prev(widget)
    eff = QGraphicsOpacityEffect(widget)
    widget.setGraphicsEffect(eff)

    def done():
        if getattr(widget, "_motion_fade", None) is anim:
            widget._motion_fade = None
            widget.setGraphicsEffect(None)
            if on_finished is not None:
                on_finished()

    anim = QPropertyAnimation(eff, b"opacity", widget)
    anim.setDuration(duration)
    anim.setStartValue(1.0)
    anim.setEndValue(0.0)
    anim.setEasingCurve(EASE_EXIT)
    anim.finished.connect(done)
    widget._motion_fade = anim
    anim.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)
    return anim


def exec_fade(dlg) -> int:
    """模态对话框：整窗淡入后再 exec()，返回 exec() 的结果码。

    windowOpacity 动画由 Qt 定时器驱动，exec() 进入局部事件循环后仍会继续播放，
    因此不必先等待动画结束。关闭后强制复位为 1.0，避免不透明窗口被复用。
    """
    dlg.setWindowOpacity(0.0)
    anim = QPropertyAnimation(dlg, b"windowOpacity", dlg)
    anim.setDuration(BASE_MS)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(EASE_ENTER)
    anim.start()
    code = dlg.exec()
    dlg.setWindowOpacity(1.0)
    return code

