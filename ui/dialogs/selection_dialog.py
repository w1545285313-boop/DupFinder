# -*- coding: utf-8 -*-
"""选择策略对话框：8 种规则一行一项，阈值控件内联在对应规则右侧。"""
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QRadioButton, QButtonGroup,
    QSpinBox, QLabel, QPushButton, QFrame, QWidget,
)

from ..icons import bind_icon

STRATEGIES = {
    "largest": "保留每个组中最大的文件",
    "smallest": "保留每个组中最小的文件",
    "first": "保留每个组中扫描到的第一个文件",
    "size": "保留大小大于阈值的文件（其余删除）",
    "newest": "保留每个组中修改时间最新的文件",
    "oldest": "保留每个组中修改时间最旧的文件",
    "regular": "保留文件名含 2+ 位数字的唯一文件（否则保留第一个）",
    "nth": "保留排序后第 N 个文件（次要）",
}


class SelectionDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("选择策略")
        self.resize(600, 590)
        self.setMinimumSize(520, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel("选择策略")
        title.setProperty("role", "title")
        head.addWidget(title)
        head.addStretch(1)
        tag = QLabel("仅预勾选，不立即删除")
        tag.setProperty("role", "badge")
        head.addWidget(tag)
        lay.addLayout(head)

        hint = QLabel("按选定规则标记待删除文件：每组保留规则内的文件，其余勾选为待删除，应用后仍可手动调整。")
        hint.setProperty("role", "caption")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        hair = QFrame()
        hair.setProperty("role", "hairline")
        hair.setFixedHeight(1)
        lay.addWidget(hair)

        card = QFrame(objectName="DialogCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(6)

        self._group = QButtonGroup(self)
        self._radio_by_key = {}
        self._size_row = None
        self._nth_row = None
        for i, (key, label) in enumerate(STRATEGIES.items()):
            row_w = QWidget()
            rh = QHBoxLayout(row_w)
            rh.setContentsMargins(0, 0, 0, 0)
            rh.setSpacing(10)
            rb = QRadioButton(label)
            rb.setProperty("strategy", key)
            rb.setCursor(Qt_PointingHand())
            rb.setMinimumHeight(36)
            self._group.addButton(rb, i)
            rh.addWidget(rb, 1)
            self._radio_by_key[key] = rb
            if key == "largest":
                rb.setChecked(True)
            if key == "size":
                self._size_spin = QSpinBox()
                self._size_spin.setRange(0, 1024 * 1024 * 1024)
                self._size_spin.setValue(1024 * 1024)
                self._size_spin.setSingleStep(1024 * 1024)
                self._size_spin.setSuffix(" 字节")
                self._size_spin.setFixedWidth(158)
                self._size_spin.setToolTip("仅选中“按大小阈值保留”时生效")
                rh.addWidget(self._size_spin, 0)
                self._size_row = row_w
            if key == "nth":
                self._n_spin = QSpinBox()
                self._n_spin.setRange(1, 999)
                self._n_spin.setValue(2)
                self._n_spin.setSingleStep(1)
                self._n_spin.setFixedWidth(86)
                self._n_spin.setToolTip("仅选中“保留排序后第 N 个文件”时生效")
                rh.addWidget(self._n_spin, 0)
                self._nth_row = row_w
            cl.addWidget(row_w)
        cl.addStretch(1)

        lay.addWidget(card, 1)

        row = QHBoxLayout()
        row.setSpacing(8)
        note = QLabel("仅作用于当前结果列表中已解析的分组。")
        note.setProperty("role", "caption")
        row.addWidget(note)
        row.addStretch(1)
        btn_ok = QPushButton("应用")
        bind_icon(btn_ok, "ok")
        btn_ok.setProperty("role", "primary")
        btn_ok.setDefault(True)
        btn_ok.clicked.connect(self.accept)
        btn_cancel = QPushButton("取消")
        bind_icon(btn_cancel, "close")
        btn_cancel.clicked.connect(self.reject)
        row.addWidget(btn_ok)
        row.addWidget(btn_cancel)
        lay.addLayout(row)

        self._group.idToggled.connect(lambda _i, _on: self._sync_sub_controls())
        self._sync_sub_controls()

    def _sync_sub_controls(self):
        rb = self._group.checkedButton()
        key = rb.property("strategy") if rb else "largest"
        if hasattr(self, "_size_spin"):
            self._size_spin.setEnabled(key == "size")
        if hasattr(self, "_n_spin"):
            self._n_spin.setEnabled(key == "nth")

    def result_strategy(self):
        rb = self._group.checkedButton()
        key = rb.property("strategy") if rb else "largest"
        threshold = 0
        if key == "size" and hasattr(self, "_size_spin"):
            threshold = self._size_spin.value()
        elif key == "nth" and hasattr(self, "_n_spin"):
            threshold = self._n_spin.value()
        return key, threshold


def Qt_PointingHand():
    from PyQt6.QtCore import Qt
    return Qt.CursorShape.PointingHandCursor
