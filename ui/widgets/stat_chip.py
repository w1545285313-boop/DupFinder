# -*- coding: utf-8 -*-
"""统计项小控件：14px 图标 + 一行文本，替代原来的 emoji 前缀。

emoji 在不同 Windows 字体版本下字形/宽度差异大（★ 变成方块、颜色变体不一致），
改用项目自带的单色 SVG（icons.icon 会按主题着色），视觉与侧栏图标同一套语言。
"""
from PyQt6.QtCore import QEvent, QSize, Qt, pyqtSignal
from PyQt6.QtWidgets import QWidget, QLabel, QHBoxLayout

from ..icons import icon as _icon

_ICON_PX = 14


class StatChip(QWidget):
    """一项统计：图标 + 文本；文本为空时自动隐藏，不占位。

    set_clickable(True) 后整块可点（如"不可读 N"打开详情），子标签不拦截鼠标。
    """

    clicked = pyqtSignal()

    def __init__(self, icon_name: str, text: str = "", tone: str = "", parent=None):
        super().__init__(parent)
        self._icon_name = icon_name
        self._clickable = False
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self._ico = QLabel()
        self._ico.setFixedSize(_ICON_PX, _ICON_PX)
        self._lab = QLabel(text)
        self._lab.setProperty("role", "caption")
        if tone:
            self._lab.setProperty("tone", tone)
        lay.addWidget(self._ico, 0)
        lay.addWidget(self._lab, 0)
        self._refresh_icon()
        self.setVisible(bool(text))

    # ---- 数据 ----
    def set_text(self, text: str):
        self._lab.setText(text)
        self.setVisible(bool(text))

    def text(self) -> str:
        return self._lab.text()

    def set_tooltip(self, text: str):
        """整块与子标签都挂同一提示：悬停在图标或文字上都能看到。"""
        self.setToolTip(text)
        self._ico.setToolTip(text)
        self._lab.setToolTip(text)

    def set_clickable(self, on: bool = True):
        self._clickable = bool(on)
        self.setCursor(Qt.CursorShape.PointingHandCursor if on
                       else Qt.CursorShape.ArrowCursor)
        for w in (self._ico, self._lab):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, bool(on))

    def mouseReleaseEvent(self, event):
        if (self._clickable and event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    # ---- 主题跟随 ----
    def _refresh_icon(self):
        self._ico.setPixmap(_icon(self._icon_name).pixmap(QSize(_ICON_PX, _ICON_PX)))

    def changeEvent(self, event):
        # 主题切换会改调色板 → 重新取一次着色后的图标
        if event.type() == QEvent.Type.PaletteChange:
            self._refresh_icon()
        super().changeEvent(event)
