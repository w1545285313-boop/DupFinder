# -*- coding: utf-8 -*-
"""渐变进度条：QPainter 绘制，值变化时带动画，主题色取自适应配色。"""
from PyQt6.QtCore import Qt, QRectF, QVariantAnimation, QEasingCurve, pyqtProperty
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPen, QPalette
from PyQt6.QtWidgets import QWidget


def _resolve_color(app, key, fallback):
    """从当前 QPalette 取色；取不到时用 fallback。"""
    pal = app.palette()
    role_map = {
        "primary": QPalette.ColorRole.Highlight,
        "text": QPalette.ColorRole.Text,
        "bg": QPalette.ColorRole.Window,
        "surface": QPalette.ColorRole.Base,
        # 轨道用分隔线色：Window 与页面底色相同，0% 时整条看不见
        "track": QPalette.ColorRole.Mid,
    }
    role = role_map.get(key)
    if role is not None:
        return pal.color(role)
    return QColor(fallback)


class GradientProgressBar(QWidget):
    """支持 0~100 数值（value 属性）或 进度对（set_range_progress）的渐变进度条。"""

    def __init__(self, parent=None, height=12, paused=False):
        super().__init__(parent)
        self._value = 0.0          # 0~100
        self._paused = paused
        self._sweep = -1.0         # 完成扫光位置：-1 表示不画
        self.setFixedHeight(height)
        self.setMinimumWidth(80)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(220)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)

        # 到 100% 时的一次高光扫过：比静态停在满格更有"完成"反馈
        self._sweep_anim = QVariantAnimation(self)
        self._sweep_anim.setDuration(320)
        self._sweep_anim.setStartValue(0.0)
        self._sweep_anim.setEndValue(1.0)
        self._sweep_anim.valueChanged.connect(self._on_sweep)

    def _on_sweep(self, v):
        self._sweep = float(v)
        self.update()

    # ---- 属性 ----
    @pyqtProperty(float)
    def value(self):
        return self._value

    @value.setter
    def value(self, v):
        self.set_value(v)

    def set_value(self, v, animate=True):
        v = max(0.0, min(100.0, float(v)))
        was_done = self._value >= 99.5
        if animate and abs(v - self._value) > 0.5:
            self._anim.stop()
            self._anim.setStartValue(self._value)
            self._anim.setEndValue(v)
            self._anim.start()
        else:
            self._anim.stop()
            self._value = v
            self.update()
        if v >= 99.5 and not was_done:
            self._sweep_anim.stop()
            self._sweep = 0.0
            self._sweep_anim.start()

    def set_progress(self, processed, total, animate=True):
        pct = (processed / total * 100) if total > 0 else 0.0
        self.set_value(pct, animate)

    def set_paused(self, paused: bool):
        self._paused = paused
        self.update()

    def _on_anim(self, v):
        self._value = v
        self.update()

    # ---- 绘制 ----
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        radius = r.height() / 2.0

        track = _resolve_color(self.window(), "track", "#3A3A3A")
        fg_a = _resolve_color(self.window(), "primary", "#90CAF9")
        # 渐变末端色：取主色加深
        fg_b = fg_a.darker(135)

        # 背景轨道
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(r, radius, radius)

        # 进度填充（渐变）
        w = r.width() * (self._value / 100.0)
        if w > 1:
            fill = QRectF(r.left(), r.top(), w, r.height())
            grad = QLinearGradient(fill.topLeft(), fill.topRight())
            grad.setColorAt(0.0, fg_a)
            grad.setColorAt(1.0, fg_b)
            p.setBrush(grad)
            p.drawRoundedRect(fill, radius, radius)

            # 高光条
            hl = QRectF(fill.left() + radius * 0.4, fill.top() + 1.5,
                        fill.width() - radius * 0.8, fill.height() * 0.35)
            p.setBrush(QColor(255, 255, 255, 60))
            p.drawRoundedRect(hl, hl.height() / 2, hl.height() / 2)

            # 完成扫光：一条斜向高光从左侧扫到右侧（只在到达 100% 时触发一次）
            if 0.0 <= self._sweep <= 1.0:
                band_w = max(40.0, fill.width() * 0.28)
                x = fill.left() + (fill.width() + band_w) * self._sweep - band_w
                sweep = QLinearGradient(x, fill.top(), x + band_w, fill.top())
                sweep.setColorAt(0.0, QColor(255, 255, 255, 0))
                sweep.setColorAt(0.5, QColor(255, 255, 255, 150))
                sweep.setColorAt(1.0, QColor(255, 255, 255, 0))
                p.setBrush(sweep)
                p.drawRoundedRect(fill, radius, radius)
                if self._sweep >= 1.0:
                    self._sweep = -1.0

        # 暂停遮罩：加个斜纹
        if self._paused:
            p.setPen(QPen(QColor(255, 255, 255, 70), 1))
            y = 0
            while y < self.height() + r.width():
                p.drawLine(r.left(), y, r.left() + r.width(), y - r.height())
                y += 6

        p.end()
