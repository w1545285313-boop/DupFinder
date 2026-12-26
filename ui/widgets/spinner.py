# -*- coding: utf-8 -*-
"""旋转加载指示器：8 段弧逐段降透明度，主题感知（取 Highlight 色）。

不依赖图片资源，纯 QPainter 绘制；只在 start() 后按 60ms 走帧，stop() 即停表，
避免隐藏状态下空转。
"""
from PyQt6.QtCore import QEvent, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter, QPalette, QPen
from PyQt6.QtWidgets import QWidget

_SEGMENTS = 8          # 弧段数
_TICK_MS = 70          # 每帧间隔
# 每帧旋转角度：**必须为负**。QPainter.drawArc 的角度按数学正方向解释——
# 0° 在 3 点钟、正角度逆时针，所以角度递增在屏幕上是**逆时针转**（看着像倒转）。
# 取负值才会让亮段（拖尾头）顺时针推进，与系统/绝大多数加载动画一致。
_STEP_DEG = -12


class Spinner(QWidget):
    """圆形加载动画（固定方形，尺寸由代码给）。"""

    def __init__(self, size: int = 40, line: int = 3, parent=None):
        super().__init__(parent)
        self._line = max(1, int(line))
        self._angle = 0
        self.setFixedSize(int(size), int(size))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._timer = QTimer(self)
        self._timer.setInterval(_TICK_MS)
        self._timer.timeout.connect(self._tick)
        self.hide()

    # ------------------------------------------------------------- 控制

    def start(self):
        self.show()
        if not self._timer.isActive():
            self._timer.start()

    def stop(self):
        self._timer.stop()
        self.hide()

    def is_spinning(self) -> bool:
        return self._timer.isActive()

    def _tick(self):
        self._angle = (self._angle + _STEP_DEG) % 360
        self.update()

    # ------------------------------------------------------------- 绘制

    def changeEvent(self, event):
        # 主题切换后主色变了，立即按新色重绘
        if event.type() == QEvent.Type.PaletteChange:
            self.update()
        super().changeEvent(event)

    def paintEvent(self, event):
        pal = self.palette()
        base = pal.color(QPalette.ColorRole.Highlight)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        inset = self._line / 2 + 1
        rect = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        p.setBrush(Qt.BrushStyle.NoBrush)
        span = 360.0 / _SEGMENTS
        # 从最亮段（当前角度）向后逐段变淡，形成拖尾
        for i in range(_SEGMENTS):
            col = QColor(base)
            col.setAlphaF(max(0.10, 1.0 - i / _SEGMENTS))
            pen = QPen(col, self._line)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            start = int((self._angle + i * span) * 16)
            p.drawArc(rect, start, int(span * 0.75 * 16))
