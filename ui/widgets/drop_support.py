# -*- coding: utf-8 -*-
"""拖放支持：允许从资源管理器把文件夹/文件直接拖入页面。

用法：让目标页继承 DropPathsMixin（需放在 QWidget 之前），并在 __init__ 中
调用 install_drop(handler)；handler(paths) 会收到拖入的本地路径列表（目录或文件），
由页面自行决定如何消费（追加列表 / 填入输入框）。

拖入时会在页面整幅淡入一层高亮蒙层（主题感知的圆角虚线框 + 提示文案），
让用户明确知道“松手就会添加”，松手或离开即淡出。
"""
import os

from PyQt6.QtCore import QEvent, QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPalette, QPen
from PyQt6.QtWidgets import QWidget

from ..motion import FAST_MS, fade_in, fade_out


class DropOverlay(QWidget):
    """拖放高亮蒙层：半透明底 + 主色虚线圆角框 + 居中提示，鼠标穿透不影响拖放事件。"""

    def __init__(self, parent):
        super().__init__(parent)
        # 蒙层纯视觉：不接收鼠标/拖放事件，事件继续落到下层页面
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._hint = "松开即可添加"
        self.hide()
        self.setGeometry(parent.rect())
        parent.installEventFilter(self)

    def set_hint(self, text):
        self._hint = text
        if self.isVisible():
            self.update()

    def reveal(self):
        """显示并淡入（已在显示则只刷新文案）。"""
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())
        already = self.isVisible()
        self.show()
        self.raise_()
        if not already:
            fade_in(self, FAST_MS)

    def conceal(self):
        """淡出后隐藏（重复调用无副作用）。"""
        if not self.isVisible():
            return
        fade_out(self, FAST_MS, self.hide)

    def eventFilter(self, obj, event):
        # 跟随父页面尺寸变化，始终铺满
        if obj is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self.setGeometry(self.parentWidget().rect())
        return False

    def paintEvent(self, event):
        pal = self.palette()
        primary = pal.color(QPalette.ColorRole.Highlight)
        surface = pal.color(QPalette.ColorRole.Base)
        text = pal.color(QPalette.ColorRole.Text)

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # 底色：半透明 surface，压暗/提亮下层内容但不遮死
        fill = QColor(surface)
        fill.setAlpha(214)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawRect(self.rect())
        # 主色虚线框：只描边不留白
        pen = QPen(primary, 2, Qt.PenStyle.DashLine)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        rect = QRectF(self.rect()).adjusted(10.5, 10.5, -10.5, -10.5)
        p.drawRoundedRect(rect, 12, 12)
        # 居中提示
        font = p.font()
        font.setPixelSize(15)
        font.setBold(True)
        p.setFont(font)
        p.setPen(text)
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._hint)
        p.end()


class DropPathsMixin:
    """拖放混合类：把拖入的本地 URL 转为路径列表交给回调，并展示高亮蒙层。"""

    def install_drop(self, handler, hint=None):
        """启用页面级拖放，handler(paths) 接收本地路径列表。"""
        self._drop_handler = handler
        self._drop_hint = hint or "松开即可添加"
        self._drop_overlay = None
        self.setAcceptDrops(True)

    # ---- 内部 ----
    def _drop_paths(self, event):
        return [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]

    def _drop_overlay_widget(self):
        if getattr(self, "_drop_overlay", None) is None:
            self._drop_overlay = DropOverlay(self)
        return self._drop_overlay

    def _drop_overlay_show(self, paths):
        overlay = self._drop_overlay_widget()
        if paths:
            dirs = sum(1 for p in paths if p and os.path.isdir(p))
            files = len(paths) - dirs
            parts = []
            if dirs:
                parts.append(f"{dirs} 个文件夹")
            if files:
                parts.append(f"{files} 个文件")
            overlay.set_hint(f"松开即可添加 {'、'.join(parts)}" if parts else self._drop_hint)
        else:
            overlay.set_hint(self._drop_hint)
        overlay.reveal()

    def _drop_overlay_hide(self):
        overlay = getattr(self, "_drop_overlay", None)
        if overlay is not None:
            overlay.conceal()

    # ---- 拖放事件 ----
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self._drop_overlay_show(self._drop_paths(event))
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self._drop_overlay_hide()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self._drop_overlay_hide()
        mime = event.mimeData()
        if not mime.hasUrls():
            event.ignore()
            return
        paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile()]
        handler = getattr(self, "_drop_handler", None)
        if paths and handler:
            handler(paths)
        event.acceptProposedAction()
