# -*- coding: utf-8 -*-
"""选择策略对话框：保留最大 / 最小 / 首个 / 自定义大小阈值。"""
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QRadioButton, QButtonGroup,
    QSpinBox, QLabel, QDialogButtonBox,
)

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
        self.setMinimumWidth(380)
        lay = QVBoxLayout(self)

        hint = QLabel("标记待删除文件：每组保留一个文件，其余勾选为待删除。")
        hint.setProperty("role", "caption")
        lay.addWidget(hint)

        self._group = QButtonGroup(self)
        for i, (key, label) in enumerate(STRATEGIES.items()):
            rb = QRadioButton(label)
            rb.setProperty("strategy", key)
            self._group.addButton(rb, i)
            lay.addWidget(rb)
            if key == "largest":
                rb.setChecked(True)
            if key == "size":
                row = QHBoxLayout()
                row.addSpacing(24)
                row.addWidget(QLabel("阈值："))
                self._size_spin = QSpinBox()
                self._size_spin.setRange(0, 1024 * 1024 * 1024)
                self._size_spin.setValue(1024 * 1024)
                self._size_spin.setSingleStep(1024 * 1024)
                self._size_spin.setSuffix(" 字节")
                row.addWidget(self._size_spin)
                row.addStretch(1)
                lay.addLayout(row)
            if key == "nth":
                row = QHBoxLayout()
                row.addSpacing(24)
                row.addWidget(QLabel("第 N 个 (1 开始)："))
                self._n_spin = QSpinBox()
                self._n_spin.setRange(1, 999)
                self._n_spin.setValue(2)
                self._n_spin.setSingleStep(1)
                row.addWidget(self._n_spin)
                row.addStretch(1)
                lay.addLayout(row)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("应用")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def result_strategy(self):
        rb = self._group.checkedButton()
        key = rb.property("strategy") if rb else "largest"
        threshold = 0
        if key == "size" and hasattr(self, "_size_spin"):
            threshold = self._size_spin.value()
        elif key == "nth" and hasattr(self, "_n_spin"):
            threshold = self._n_spin.value()
        return key, threshold
