# -*- coding: utf-8 -*-
"""侧栏导航列表：整行自绘，选中只"闪一下"，不长期占住一块底色。

- 当前页：文字用主题主色 + 加粗（图标保持统一灰度，不靠色块区分页面）；
- 点击切换时整条底色以主色淡出：停留片刻后 380ms 渐隐，避免长期处于"选中块"观感；
- 图标条（折叠/窄窗）模式：不画任何选中或悬停底色，保持无选中状态。
"""
from PyQt6.QtCore import (
    QAbstractAnimation, QEasingCurve, QRectF, QSize, Qt, QTimer,
    QVariantAnimation,
)
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPalette
from PyQt6.QtWidgets import (
    QAbstractItemView, QListWidget, QStyle, QStyledItemDelegate,
    QStyleOptionViewItem,
)


class _NavDelegate(QStyledItemDelegate):
    """导航项自绘：淡出的选中底色 + 主色加粗的当前项文字。"""

    PAD_X = 12       # 图标左内边距（文字态）
    GAP = 10         # 图标与文字的间距

    def __init__(self, view):
        super().__init__(view)
        self._view = view

    def sizeHint(self, option, index):
        return QSize(0, self._view.row_height())

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        view = self._view
        pal = opt.palette
        rect = opt.rect
        current = index.row() == view.currentRow()
        hovered = bool(opt.state & QStyle.StateFlag.State_MouseOver)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 底色：选中闪一下（强度由 view.pill_alpha 驱动，折叠态恒为 0）；悬停给极淡反馈
        pill = QRectF(rect.adjusted(6, 2, -6, -2))
        alpha = view.pill_alpha
        if current and alpha > 0.01:
            col = QColor(pal.color(QPalette.ColorRole.Highlight))
            col.setAlphaF(0.20 * alpha)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(col)
            painter.drawRoundedRect(pill, 8, 8)
        elif hovered:
            col = QColor(pal.color(QPalette.ColorRole.Highlight))
            col.setAlphaF(0.10)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(col)
            painter.drawRoundedRect(pill, 8, 8)

        # 图标：折叠态居中，否则靠左
        size = view.icon_size()
        if opt.icon.isNull():
            icon_rect = QRectF(rect.x() + self.PAD_X, rect.center().y() - size / 2,
                               size, size)
        else:
            if view.compact:
                icon_rect = QRectF(rect.center().x() - size / 2,
                                   rect.center().y() - size / 2, size, size)
            else:
                icon_rect = QRectF(rect.x() + self.PAD_X,
                                   rect.center().y() - size / 2, size, size)
            opt.icon.paint(painter, icon_rect.toRect().adjusted(0, 0, 0, 0))

        # 文字：折叠成图标条时不画（页名由 tooltip 兜住）
        text = "" if view.compact else (index.data(Qt.ItemDataRole.DisplayRole) or "")
        if text:
            font = QFont(opt.font)
            font.setBold(current)
            painter.setFont(font)
            # 选中项文字用主文字色（不是主色 Highlight）：主色字压 20% 主色蒙层
            # 实测只有 2.68:1，远低于 4.5:1；改用正文色 + 加粗，选中感由左侧蒙层承担，
            # 这也是 Win11 导航视图的做法（tinted 底 + 常规字色 + 强调条）
            painter.setPen(pal.color(
                QPalette.ColorRole.WindowText if current
                else QPalette.ColorRole.PlaceholderText))
            tx = icon_rect.right() + self.GAP
            avail = rect.right() - tx - self.PAD_X
            fm = QFontMetrics(font)
            painter.drawText(
                QRectF(tx, rect.y(), max(0, avail), rect.height()),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                fm.elidedText(text, Qt.TextElideMode.ElideRight, int(max(0, avail))))

        painter.restore()


class NavListWidget(QListWidget):
    """带"点击闪一下"选中反馈的导航列表。"""

    HOLD_MS = 320        # 选中底色停留时长（原 560ms 接近 1 秒，操作感偏拖沓）
    FADE_MS = 240        # 之后渐隐时长
    ROW_H = 40
    ROW_H_COMPACT = 46

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._compact = False
        self._alpha = 0.0
        self._fade = None
        self._hold = QTimer(self)
        self._hold.setSingleShot(True)
        self._hold.setInterval(self.HOLD_MS)
        self._hold.timeout.connect(self._start_fade)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)   # 悬停反馈依赖 viewport 的 move 事件
        self.setUniformItemSizes(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setItemDelegate(_NavDelegate(self))
        self.currentRowChanged.connect(self._on_current_changed)

    # ------------------------------------------------------------- 供委托读取

    @property
    def pill_alpha(self) -> float:
        return self._alpha

    @property
    def compact(self) -> bool:
        return self._compact

    def row_height(self) -> int:
        return self.ROW_H_COMPACT if self._compact else self.ROW_H

    def icon_size(self) -> int:
        return 22 if self._compact else 20

    # ------------------------------------------------------------- 选中闪烁

    def set_compact(self, compact: bool):
        """切换到图标条：清掉选中底色（无选中状态）。"""
        if compact == self._compact:
            return
        self._compact = compact
        if compact:
            self._stop_flash()
        self.doItemsLayout()
        self.viewport().update()

    def _on_current_changed(self, row: int):
        self._stop_flash()
        if self._compact or row < 0:
            return   # 折叠态/无选中：完全不画底色
        self._alpha = 1.0
        self.viewport().update()
        self._hold.start()

    def _start_fade(self):
        anim = QVariantAnimation(self)
        anim.setDuration(self.FADE_MS)
        anim.setStartValue(1.0)
        anim.setEndValue(0.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(self._on_fade_value)
        anim.finished.connect(self._on_fade_done)
        self._fade = anim
        anim.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)

    def _on_fade_value(self, value):
        self._alpha = float(value)
        self.viewport().update()

    def _on_fade_done(self):
        self._fade = None
        self._alpha = 0.0
        self.viewport().update()

    def _stop_flash(self):
        self._hold.stop()
        anim, self._fade = self._fade, None
        if anim is not None:
            try:
                anim.stop()
            except RuntimeError:
                pass
        self._alpha = 0.0
        self.viewport().update()
