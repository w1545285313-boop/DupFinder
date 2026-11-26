# -*- coding: utf-8 -*-
"""主题感知骨架占位：等待异步内容（缩略图 / 大图解码 / 元数据解析）时展示。

设计要点：
- 颜色实时取自 QPalette（surface_variant 向文字色低比例混合），四套主题自动跟随，
  主题切换动画期间也会逐帧跟随调色板变化；
- 呼吸相位由一份共享 QTimer 统一推进，只推可见控件，避免每格各开一个动画；
- 不用 QGraphicsOpacityEffect，纯 paintEvent 取色，隐藏即彻底停算，无残留开销。
"""
import math
import weakref

from PyQt6.QtCore import QObject, QRectF, QTimer, Qt, QEvent
from PyQt6.QtGui import QColor, QPainter, QPalette
from PyQt6.QtWidgets import QApplication, QWidget


def _blend(a: QColor, b: QColor, t: float) -> QColor:
    """a→b 按 t 线性混合（保留 a 的 alpha）。"""
    return QColor(
        round(a.red() + (b.red() - a.red()) * t),
        round(a.green() + (b.green() - a.green()) * t),
        round(a.blue() + (b.blue() - a.blue()) * t),
        a.alpha())


def skeleton_colors(widget):
    """骨架的(底色, 高光色)：surface_variant 向文字色轻混，明暗主题下都是柔和的中性灰。

    ThemeManager 把 surface_variant 灌进 AlternateBase，故这里用调色板取色，
    毛玻璃主题带 alpha 也会自然透出下层卡片。

    注意：取应用级调色板而不是 widget.palette()——应用 QSS 会让控件在 polish 时
    缓存一份自己的调色板快照，主题切换后控件级调色板会落后一版，取应用级才实时准确。
    """
    app = QApplication.instance()
    pal = app.palette() if app is not None else widget.palette()
    base = pal.color(QPalette.ColorRole.AlternateBase)
    text = pal.color(QPalette.ColorRole.Text)
    return _blend(base, text, 0.07), _blend(base, text, 0.15)


class _Pulse(QObject):
    """共享呼吸时钟：所有骨架控件共用一个 40ms 定时器，相位统一。"""

    _INSTANCE = None

    @classmethod
    def instance(cls):
        if cls._INSTANCE is None:
            cls._INSTANCE = _Pulse()
        return cls._INSTANCE

    def __init__(self):
        super().__init__()
        self._blocks = weakref.WeakSet()
        self._phase = 0.0
        self._step = 0.03
        self._timer = QTimer(self)
        self._timer.setInterval(40)   # 约 25fps，骨架呼吸足够
        self._timer.timeout.connect(self._tick)

    def add(self, w):
        self._blocks.add(w)
        if not self._timer.isActive():
            self._timer.start()

    def remove(self, w):
        self._blocks.discard(w)
        if not self._blocks:
            self._timer.stop()

    def _tick(self):
        self._phase += self._step
        if self._phase >= 1.0:
            self._phase, self._step = 1.0, -abs(self._step)
        elif self._phase <= 0.0:
            self._phase, self._step = 0.0, abs(self._step)
        v = 0.5 - 0.5 * math.cos(self._phase * 2 * math.pi)   # 余弦缓动，呼吸更柔和
        for w in list(self._blocks):
            try:
                w.set_pulse_phase(v)
            except RuntimeError:
                # 控件已被销毁：从集合里摘掉
                self._blocks.discard(w)


class _PulseWidget(QWidget):
    """呼吸骨架基类：自动管理可见性注册，子类只实现 paintEvent。"""

    def __init__(self, parent=None, pulse=True):
        super().__init__(parent)
        self._phase = 0.0
        self._pulse = bool(pulse)
        # 骨架纯装饰，不拦截鼠标（悬浮/点击仍由下层缩略图等控件接收）
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_pulse_enabled(self, on):
        """开关呼吸动画（静态占位时可关掉，省一次定时器唤醒）。"""
        self._pulse = bool(on)
        self._sync()

    def set_pulse_phase(self, v):
        self._phase = v
        self.update()

    def _sync(self):
        if self._pulse and self.isVisible():
            _Pulse.instance().add(self)
        else:
            _Pulse.instance().remove(self)

    def showEvent(self, event):
        super().showEvent(event)
        self._sync()

    def hideEvent(self, event):
        _Pulse.instance().remove(self)
        super().hideEvent(event)

    def changeEvent(self, event):
        # 主题切换（调色板变化）时立即重绘，不等下一次呼吸节拍
        if event.type() == QEvent.Type.PaletteChange:
            self.update()
        super().changeEvent(event)

    def _color(self):
        base, hi = skeleton_colors(self)
        return _blend(base, hi, self._phase)


class SkeletonBlock(_PulseWidget):
    """单个圆角骨架块（缩略图 / 大图占位）。"""

    def __init__(self, parent=None, radius=4, pulse=True):
        super().__init__(parent, pulse)
        self._radius = int(radius)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._color())
        r = float(self._radius)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), r, r)
        p.end()


class SkeletonText(_PulseWidget):
    """多行骨架文本（元数据解析期占位）：按行画圆角条，长度按固定节律错落。"""

    _WIDTHS = (0.92, 0.68, 0.84, 0.55, 0.88, 0.72, 0.9, 0.6, 0.8, 0.5)

    def __init__(self, rows=10, parent=None, pulse=True):
        super().__init__(parent, pulse)
        self._rows = max(1, int(rows))

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._color())
        bar_h, gap = 10, 12
        x, y = 4, 6
        avail = max(20, self.width() - 8)
        for i in range(self._rows):
            if y + bar_h > self.height() - 4:
                break
            w = avail * self._WIDTHS[i % len(self._WIDTHS)]
            p.drawRoundedRect(QRectF(x, y, w, bar_h), 4, 4)
            y += bar_h + gap
        p.end()
