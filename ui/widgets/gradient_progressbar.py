# -*- coding: utf-8 -*-
"""进度条：两档视觉，QPainter 绘制，值变化带动画，配色取自适应 QPalette。

- style="thin"（默认，高度 6）：细轨道、圆头、色带锚定整条轨道、运行中端头微光。
  适合聚类、对比、相似度这类"知道在动就行"的场合。
- style="rich"（高度 18）：同一个填充逻辑，条内左侧百分比、右侧补充文本（速率/ETA）。
  只给主扫描这种长任务用，信息密度换高度。

两档共用 fill 的色带锚定方式：渐变坐标取整条轨道的 left→right，所以同一进度条在
任意进度下颜色一致（旧实现把渐变挂在 fill 上，进度一变颜色就跟着变）。
"""
from __future__ import annotations

from PyQt6.QtCore import (QEasingCurve, QRectF, QTimer, Qt, QVariantAnimation,
                          pyqtProperty)
from PyQt6.QtGui import (QColor, QFont, QLinearGradient, QPainter, QPalette,
                         QPen, QRadialGradient)
from PyQt6.QtWidgets import QWidget

from ..theme.tokens import FONT, MOTION

BASE_MS = MOTION["base"]
SLOW_MS = MOTION["slow"]

THIN_H = 6
RICH_H = 18
INDET_INTERVAL_MS = 16          # 不确定态重绘间隔（约 60fps）
INDET_CYCLE_MS = 1200           # 不确定态一个来回


def _mix(a: QColor, b: QColor, t: float) -> QColor:
    """按比例混色，t=0 全 a、t=1 全 b。"""
    t = max(0.0, min(1.0, t))
    return QColor(
        round(a.red() + (b.red() - a.red()) * t),
        round(a.green() + (b.green() - a.green()) * t),
        round(a.blue() + (b.blue() - a.blue()) * t),
        round(a.alpha() + (b.alpha() - a.alpha()) * t),
    )


class GradientProgressBar(QWidget):
    """0~100 进度条。value 属性 / set_progress(processed, total) / 不确定态。"""

    def __init__(self, parent=None, height=None, paused=False, style="thin"):
        super().__init__(parent)
        self._style = style if style in ("thin", "rich") else "thin"
        if height is None:
            height = RICH_H if self._style == "rich" else THIN_H
        self._value = 0.0
        self._paused = paused
        self._sweep = -1.0          # 完成扫光位置，-1 表示不画
        self._right_text = ""
        self._indet = False
        self._indet_phase = 0.0

        self.setFixedHeight(height)
        self.setMinimumWidth(80)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(BASE_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)

        # 到 100% 时一次高光扫过：比静态停在满格更有"完成"反馈
        self._sweep_anim = QVariantAnimation(self)
        self._sweep_anim.setDuration(SLOW_MS)
        self._sweep_anim.setStartValue(0.0)
        self._sweep_anim.setEndValue(1.0)
        self._sweep_anim.valueChanged.connect(self._on_sweep)

        # 不确定态：总量未知时的一段循环游标
        self._indet_timer = QTimer(self)
        self._indet_timer.setInterval(INDET_INTERVAL_MS)
        self._indet_timer.timeout.connect(self._on_indet_tick)

    # ---- 取值 ----
    @pyqtProperty(float)
    def value(self):
        return self._value

    @value.setter
    def value(self, v):
        self.set_value(v)

    def _on_sweep(self, v):
        self._sweep = float(v)
        self.update()

    def _on_anim(self, v):
        self._value = v
        self.update()

    def _on_indet_tick(self):
        self._indet_phase = (self._indet_phase + INDET_INTERVAL_MS / INDET_CYCLE_MS) % 1.0
        self.update()

    # ---- 写值 ----
    def set_value(self, v, animate=True):
        v = max(0.0, min(100.0, float(v)))
        was_done = self._value >= 99.5
        # 小于 0.5% 的变化不触发动画：高频进度信号下避免动画排队反而卡顿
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
        if self._paused != bool(paused):
            self._paused = bool(paused)
            self.update()

    def set_right_text(self, text: str):
        """rich 档右侧补充文本（速率 / ETA）。thin 档忽略。"""
        text = text or ""
        if text != self._right_text:
            self._right_text = text
            self.update()

    def set_indeterminate(self, on: bool):
        """总量未知时的循环游标。开启时进度值不参与绘制。"""
        on = bool(on)
        if on == self._indet:
            return
        self._indet = on
        if on:
            self._indet_phase = 0.0
            self._indet_timer.start()
        else:
            self._indet_timer.stop()
        self.update()

    # ---- 取色 ----
    def _pal(self, role, fallback):
        c = self.palette().color(role)
        return c if c.isValid() else QColor(fallback)

    def _colors(self):
        base = self._pal(QPalette.ColorRole.Base, "#1E2025")
        text = self._pal(QPalette.ColorRole.Text, "#E8EAF0")
        track = _mix(base, text, 0.14)          # 与页面底色不同又不抢眼
        fg = self._pal(QPalette.ColorRole.Highlight, "#5B9CF8")
        return base, text, track, fg

    # ---- 绘制 ----
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0, 0, -0.5, -0.5)
        radius = rect.height() / 2.0
        base, text, track, fg = self._colors()

        p.setOpacity(0.55 if self._paused else 1.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(rect, radius, radius)

        if self._indet:
            self._paint_indeterminate(p, rect, radius, fg)
        else:
            self._paint_fill(p, rect, radius, fg)

        p.setOpacity(1.0)
        if self._style == "rich" and not self._indet:
            self._paint_labels(p, rect, text, fg)
        p.end()

    def _paint_fill(self, p, rect, radius, fg):
        w = rect.width() * (self._value / 100.0)
        if w < 1:
            return
        fill = QRectF(rect.left(), rect.top(), w, rect.height())
        # 渐变锚定整条轨道：进度变化只改变裁切长度，不改变色带
        g = QLinearGradient(rect.left(), 0.0, rect.right(), 0.0)
        g.setColorAt(0.0, fg.lighter(112))
        g.setColorAt(0.55, fg)
        g.setColorAt(1.0, fg.darker(108))
        p.setBrush(g)
        p.drawRoundedRect(fill, radius, radius)

        # 运行中端头微光：强化"在推进"，两端都到头时不画
        if 0.0 < self._value < 99.5 and fill.width() > rect.height() * 1.2:
            cx, cy = fill.right(), rect.center().y()
            glow = QRadialGradient(cx, cy, rect.height() * 1.6)
            glow.setColorAt(0.0, QColor(255, 255, 255, 150))
            glow.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.setBrush(glow)
            p.drawEllipse(QRectF(cx - rect.height() * 1.6, cy - rect.height() * 1.6,
                                 rect.height() * 3.2, rect.height() * 3.2))

        # 完成扫光
        if 0.0 <= self._sweep <= 1.0:
            band = max(40.0, rect.width() * 0.3)
            x = fill.left() + (fill.width() + band) * self._sweep - band
            sg = QLinearGradient(x, 0.0, x + band, 0.0)
            sg.setColorAt(0.0, QColor(255, 255, 255, 0))
            sg.setColorAt(0.5, QColor(255, 255, 255, 140))
            sg.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.setBrush(sg)
            p.drawRoundedRect(fill, radius, radius)
            if self._sweep >= 1.0:
                self._sweep = -1.0

    def _paint_indeterminate(self, p, rect, radius, fg):
        band = rect.width() * 0.32
        x = rect.left() - band + (rect.width() + band) * self._indet_phase
        r_, g_, b_ = fg.red(), fg.green(), fg.blue()
        g = QLinearGradient(x, 0.0, x + band, 0.0)
        g.setColorAt(0.0, QColor(r_, g_, b_, 0))
        g.setColorAt(0.18, QColor(r_, g_, b_, 235))
        g.setColorAt(0.82, QColor(r_, g_, b_, 235))
        g.setColorAt(1.0, QColor(r_, g_, b_, 0))
        p.save()
        p.setClipRect(rect)
        p.setBrush(g)
        p.drawRect(QRectF(x, rect.top(), band, rect.height()))
        p.restore()

    def _paint_labels(self, p, rect, text_color, fg):
        font = QFont(self.font())
        font.setPixelSize(FONT["micro"])
        font.setBold(True)
        p.setFont(font)

        pct_text = f"{int(round(self._value))}%"
        pad = 12.0
        left_rect = QRectF(rect.left() + pad, rect.top(), 64.0, rect.height())
        fill_w = rect.width() * (self._value / 100.0)
        # 字落在填充区上时用底色压住，否则用次要文字色
        left_inside = fill_w > pad + 34
        p.setPen(QPen(self._on_fill_color(fg) if left_inside else text_color))
        p.drawText(left_rect,
                   int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                   pct_text)

        if self._right_text:
            right_w = min(rect.width() * 0.55, 240.0)
            right_rect = QRectF(rect.right() - pad - right_w, rect.top(),
                                right_w, rect.height())
            right_inside = fill_w > rect.width() - right_w - pad
            p.setPen(QPen(self._on_fill_color(fg) if right_inside else text_color))
            p.drawText(right_rect,
                       int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                       self._right_text)

    @staticmethod
    def _on_fill_color(fg: QColor) -> QColor:
        """填充色偏亮时用深字，否则白字——保证百分比在蓝底上可读。"""
        lum = 0.299 * fg.red() + 0.587 * fg.green() + 0.114 * fg.blue()
        return QColor("#12141A") if lum > 165 else QColor("#FFFFFF")
