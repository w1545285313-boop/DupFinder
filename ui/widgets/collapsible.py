# -*- coding: utf-8 -*-
"""可折叠分组卡片：标题栏点击收起/展开，maximumHeight 动画过渡。

样式约定：视觉全部交给 QSS（QWidget#SectionHeader / QLabel[role="section_*"]），
尺寸与动画只由代码控制（QSS 不写 min/max 尺寸，避免覆盖 setFixedSize 的历史坑）。
"""
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QFrame, QWidget, QVBoxLayout, QHBoxLayout, QLabel

from ..motion import (
    BASE_MS, EASE_ENTER, EASE_EXIT, UNLIMITED_HEIGHT, animate_max_height,
)


class _SectionHeader(QWidget):
    """标题栏：整行可点击，hover 有底色反馈（需 WA_StyledBackground 才吃 QSS 背景）。"""

    clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("SectionHeader")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and self.rect().contains(event.position().toPoint())):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class CollapsibleSection(QFrame):
    """标题 + 可收起的正文；toggled 只在用户点击时发出（程序化切换不打扰外部状态）。"""

    toggled = pyqtSignal(bool)  # 参数：是否已收起

    def __init__(self, title: str, icon: str = "", *, collapsed: bool = False,
                 summary: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("Section")
        self._collapsed = bool(collapsed)
        self._anim = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._header = _SectionHeader(self)
        self._header.setMinimumHeight(34)
        hl = QHBoxLayout(self._header)
        hl.setContentsMargins(8, 7, 8, 7)
        hl.setSpacing(6)
        self._icon = QLabel(icon)
        self._icon.setProperty("role", "section_icon")
        hl.addWidget(self._icon)
        self._title = QLabel(title)
        self._title.setProperty("role", "section_title")
        hl.addWidget(self._title)
        hl.addStretch(1)
        self._summary = QLabel(summary)
        self._summary.setProperty("role", "section_summary")
        hl.addWidget(self._summary)
        self._arrow = QLabel()
        self._arrow.setProperty("role", "section_arrow")
        hl.addWidget(self._arrow)
        root.addWidget(self._header)

        self._body = QWidget(self)
        self._body.setObjectName("SectionBody")
        self._body_lay = QVBoxLayout(self._body)
        self._body_lay.setContentsMargins(8, 2, 8, 8)
        self._body_lay.setSpacing(6)
        root.addWidget(self._body)

        self._header.clicked.connect(
            lambda: self.set_collapsed(not self._collapsed, notify=True))
        self._apply_state(self._collapsed, animate=False)

    # ---------------------------------------------------------- 对外

    def content_layout(self) -> QVBoxLayout:
        """正文布局：调用方把控件/子布局加到这里。"""
        return self._body_lay

    def is_collapsed(self) -> bool:
        return self._collapsed

    def title(self) -> str:
        """分组标题文本（设置页搜索时按标题匹配整组）。"""
        return self._title.text()

    def set_summary(self, text: str):
        self._summary.setText(text)

    def set_collapsed(self, collapsed: bool, animate: bool = True, notify: bool = False):
        collapsed = bool(collapsed)
        if collapsed == self._collapsed and self._body.isVisible() == (not collapsed):
            return
        self._apply_state(collapsed, animate)
        if notify:
            self.toggled.emit(collapsed)

    # ---------------------------------------------------------- 内部

    def _stop_anim(self):
        if self._anim is not None:
            self._anim.stop()
            self._anim.deleteLater()
            self._anim = None

    def _apply_state(self, collapsed: bool, animate: bool):
        self._stop_anim()
        self._collapsed = collapsed
        self._arrow.setText("▸" if collapsed else "▾")

        if not animate:
            self._body.setMaximumHeight(0 if collapsed else UNLIMITED_HEIGHT)
            self._body.setVisible(not collapsed)
            return

        if collapsed:
            if not self._body.isVisible():
                return
            start = max(1, self._body.height())
            self._body.setMaximumHeight(start)

            def done():
                self._body.setVisible(False)
                self._body.setMaximumHeight(UNLIMITED_HEIGHT)
        else:
            self._body.setVisible(True)
            self._body.setMaximumHeight(UNLIMITED_HEIGHT)
            self._body_lay.activate()
            end_hint = max(1, self._body.sizeHint().height())
            self._body.setMaximumHeight(0)
            start = 0

            def done():
                self._body.setMaximumHeight(UNLIMITED_HEIGHT)

        self._anim = animate_max_height(
            self._body, start, end_hint if not collapsed else 0,
            duration=BASE_MS, easing=EASE_EXIT if collapsed else EASE_ENTER)
        self._anim.finished.connect(done)
        self._anim.start()
