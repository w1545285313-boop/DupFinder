# -*- coding: utf-8 -*-
"""引导式空状态：无数据/未开始时替代空白表格，给出图标 + 说明 + 主操作按钮。

视觉全走 QSS（QWidget#EmptyState / QLabel[role="empty_icon"] / [role="empty_title"]），
尺寸只由代码控制（沿用“QSS 不写尺寸”的约定）。
"""
from PyQt6.QtCore import QRect, Qt
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from ..icons import icon as _icon
from .spinner import Spinner


class EmptyState(QFrame):
    """居中引导块：icon + 标题 + 说明 + 可选操作按钮行。

    支持"加载形态"：长时间任务期间隐藏图标/按钮、显示转圈与进度文案，
    避免结果区只剩一块空框被误认为卡死。
    """

    # 说明文案固定宽度：QLabel 的 wordWrap 在 QVBoxLayout 里不会自动按宽换行
    # （sizeHint 给的是单行宽度，高度只分到一行导致文字被截断），
    # 这里给死宽度并按 fontMetrics 反算所需高度，换行稳定且不会来回跳。
    _HINT_W = 460

    def __init__(self, icon: str, title: str, hint: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("EmptyState")
        self._actions = []
        self._default_title = title
        self._default_hint = hint

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 32, 24, 32)
        root.setSpacing(8)
        root.addStretch(1)

        # 图标：优先按 SVG 名称渲染成位图（单色、随主题着色、跨字体一致）；
        # 传进来的若不是图标名（含非 ASCII 字符，比如老调用点的 emoji），退回文字显示，
        # 保证既有调用点不会因为改签名而崩。
        self._icon_name = icon
        self._icon = QLabel()
        self._icon.setProperty("role", "empty_icon")
        self._icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._apply_icon()
        root.addWidget(self._icon)

        # 加载形态的转圈：与图标互斥，仅 set_loading(True) 时显示并走帧
        self._spinner = Spinner(44, 4)
        root.addWidget(self._spinner, 0, Qt.AlignmentFlag.AlignHCenter)

        self._title = QLabel(title)
        self._title.setProperty("role", "empty_title")
        self._title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._title.setWordWrap(True)
        root.addWidget(self._title)

        self._hint = QLabel("")
        self._hint.setProperty("role", "empty_hint")
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hint.setWordWrap(True)
        self._hint.setFixedWidth(self._HINT_W)
        root.addWidget(self._hint, 0, Qt.AlignmentFlag.AlignHCenter)
        self._set_hint(hint)

        # 按钮行居中：外层两侧弹簧 + 内层等距排列
        self._row = QHBoxLayout()
        self._row.setSpacing(8)
        wrap = QHBoxLayout()
        wrap.addStretch(1)
        wrap.addLayout(self._row)
        wrap.addStretch(1)
        root.addLayout(wrap)
        root.addStretch(2)

    def _apply_icon(self):
        """把图标名渲染成 56px 位图；不是合法图标名时退回纯文字。"""
        name = self._icon_name or ""
        if name and name.isascii():
            pm = _icon(name).pixmap(56, 56)
            if not pm.isNull():
                self._icon.setPixmap(pm)
                return
        self._icon.setText(name)

    def retint(self):
        """主题切换后重取图标（56px 位图里烘焙的是旧主题色，不重取就留旧色）。"""
        self._apply_icon()

    def add_action(self, text: str, callback, primary: bool = False) -> QPushButton:
        """添加一个操作按钮（primary=True 用主色，一屏最多一个）。"""
        btn = QPushButton(text)
        if primary:
            btn.setProperty("role", "primary")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda _=False: callback())
        self._row.addWidget(btn)
        self._actions.append(btn)
        return btn

    def set_text(self, title: str = None, hint: str = None):
        """按场景改文案（同一空状态复用于“未开始/无结果”等不同情形）。"""
        if title is not None:
            self._title.setText(title)
        if hint is not None:
            self._set_hint(hint)

    def set_loading(self, loading: bool, title: str = None, hint: str = None):
        """切到/退出加载形态：转圈 + 文案，隐藏引导图标与操作按钮。

        退出时恢复构造时给的默认文案，不影响其他页面复用。
        """
        if loading:
            self._spinner.start()
        else:
            self._spinner.stop()
        self._icon.setVisible(not loading)
        for btn in self._actions:
            btn.setVisible(not loading)
        if loading:
            if title is not None:
                self._title.setText(title)
            if hint is not None:
                self._set_hint(hint)
        else:
            self._title.setText(self._default_title)
            self._set_hint(self._default_hint)

    def _set_hint(self, text: str):
        """写入说明文案并按当前字体反算换行后所需高度。"""
        self._hint_text = text
        self._hint.setText(text)
        self._fit_hint()

    def _fit_hint(self):
        if not getattr(self, "_hint_text", ""):
            return
        fm = self._hint.fontMetrics()
        flags = int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap)
        rect = fm.boundingRect(QRect(0, 0, self._HINT_W, 10000), flags, self._hint_text)
        self._hint.setMinimumHeight(rect.height() + 2)

    def showEvent(self, event):
        super().showEvent(event)
        # 主题切换会改字号，显示时按最新字体重算高度
        self._fit_hint()
