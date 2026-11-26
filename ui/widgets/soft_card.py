# -*- coding: utf-8 -*-
"""卡片"软边"绘制：外溢柔光 + 上下淡出的渐变边框（左右两栏共用同一套参数）。

- 取色一律用应用级调色板：QSS polish 后控件级 AlternateBase 是近透明占位色，
  拿它做混色会把边框越混越黑（详见 project_memory v71）。
- 渐变必须用浮点坐标重载：QLinearGradient(QPoint, QPoint) 在当前 PyQt6 会硬崩。
- 柔光最外 6px，落在卡片四周 8px 内衬里，不会串到相邻卡片。
- 柔光强度由一份共享呼吸时钟统一推进（12.5fps）：只重绘登记的可见控件，
  边框保持静态，避免整卡亮度抖动像在闪。窗口失焦/最小化时不推进相位，
  全部隐藏时自动停表，恢复可见后由下一次 paint_glow 重新起表。
"""
import math
import weakref

from PyQt6.QtCore import QObject, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPalette, QPen
from PyQt6.QtWidgets import QApplication

# (外扩像素, alpha) 由外向内叠加
GLOW_LAYERS = ((6, 8), (4, 14), (2, 22))
BORDER_ALPHA = 170      # 渐变边框中段不透明度（上下两端淡出到 0）

BREATH_TICK_MS = 80     # 12.5fps：柔光变化极慢，这个帧率已看不出台阶，还能把常驻重绘开销压到 ~6%
BREATH_PERIOD_MS = 4200  # 一次完整呼吸（明→暗→明）
BREATH_MIN = 0.45       # 柔光强度系数下限（几乎收干）
BREATH_MAX = 1.75       # 上限（最外圈 alpha 22 → 39，仍在外衬 8px 内）


class _BreathClock(QObject):
    """共享呼吸时钟：相位统一，只推已登记且可见的控件重绘。"""

    _INSTANCE = None

    @classmethod
    def instance(cls):
        if cls._INSTANCE is None:
            # 挂到 QApplication 名下：解释器退出时由 Qt 先销毁它，
            # 否则 QTimer/QObject 会在 QApplication 之后被 GC，偶发访问冲突。
            cls._INSTANCE = _BreathClock(QApplication.instance())
        return cls._INSTANCE

    def __init__(self, parent=None):
        super().__init__(parent)
        self._widgets = weakref.WeakSet()
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(BREATH_TICK_MS)
        self._timer.timeout.connect(self._tick)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._timer.stop)

    def add(self, widget):
        self._widgets.add(widget)
        self.ensure()

    def remove(self, widget):
        self._widgets.discard(widget)

    def ensure(self):
        """绘制时调用：控件重新可见后由第一帧把停掉的表重新起起来。"""
        if not self._timer.isActive():
            self._timer.start()

    def intensity(self) -> float:
        v = 0.5 - 0.5 * math.cos(self._phase * 2 * math.pi)   # 余弦缓动
        return BREATH_MIN + (BREATH_MAX - BREATH_MIN) * v

    def _tick(self):
        shown = False
        active = False
        for w in list(self._widgets):
            try:
                if not w.isVisible():
                    continue
                shown = True
                # 窗口最小化/失去焦点时不重绘也不推进相位：柔光停在当前亮度，
                # 回到前台从同一亮度续上（避免跳变），也避免挂机时白耗 CPU。
                win = w.window()
                if win.isActiveWindow() and not win.isMinimized():
                    active = True
                    w.update()
            except RuntimeError:
                self._widgets.discard(w)   # 控件已销毁
        if active:
            self._phase = (self._phase + BREATH_TICK_MS / BREATH_PERIOD_MS) % 1.0
        if not shown:
            # 全部隐藏（切到别的页面）：停表，等下次绘制再起
            self._timer.stop()


def start_breathing(widget):
    """登记一个"承载柔光绘制"的控件（如树的 viewport、预览区内容画布）。"""
    _BreathClock.instance().add(widget)


def stop_breathing(widget):
    _BreathClock.instance().remove(widget)


def breath_intensity() -> float:
    return _BreathClock.instance().intensity()


def _mix(a: QColor, b: QColor, t: float) -> QColor:
    """a → b 线性混合（保留 a 的 alpha）。"""
    return QColor(
        round(a.red() + (b.red() - a.red()) * t),
        round(a.green() + (b.green() - a.green()) * t),
        round(a.blue() + (b.blue() - a.blue()) * t),
        a.alpha())


def _palette_color(role: QPalette.ColorRole) -> QColor:
    """应用级调色板取色（控件级在 QSS polish 后会失真）。"""
    return QColor(QApplication.instance().palette().color(role))


def paint_glow(p: QPainter, rect: QRectF, radius: float, intensity: float = None):
    """外溢柔光。调用方须在画卡片实底之前调用（父层绘制则由子控件自然覆盖内侧）。

    intensity 平时不传，内部按共享呼吸相位取值，整屏所有卡片同步呼吸。
    """
    if intensity is None:
        intensity = breath_intensity()
    _BreathClock.instance().ensure()
    glow_color = _palette_color(QPalette.ColorRole.Highlight)
    for spread, alpha in GLOW_LAYERS:
        glow = QColor(glow_color)
        glow.setAlpha(max(1, min(255, round(alpha * intensity))))
        p.setPen(QPen(glow, spread))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(
            rect.adjusted(-spread / 2, -spread / 2, spread / 2, spread / 2),
            radius + spread / 2, radius + spread / 2)


def paint_card(p: QPainter, rect: QRectF, radius: float, fill: QColor = None):
    """画卡片实底 + 上下淡出的渐变边框（不含外溢柔光）。"""
    if fill is None:
        fill = _palette_color(QPalette.ColorRole.AlternateBase)
    border = _palette_color(QPalette.ColorRole.Mid)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(fill)
    p.drawRoundedRect(rect, radius, radius)
    # 边框向卡片底色靠拢（化进背景），纵向 alpha 0→BORDER_ALPHA→0
    edge = _mix(border, fill, 0.35)
    grad = QLinearGradient(float(rect.left()), float(rect.top()),
                           float(rect.left()), float(rect.bottom()))
    for stop, alpha in ((0.0, 0), (0.5, BORDER_ALPHA), (1.0, 0)):
        c = QColor(edge)
        c.setAlpha(alpha)
        grad.setColorAt(stop, c)
    p.setPen(QPen(grad, 1))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(rect, radius, radius)
