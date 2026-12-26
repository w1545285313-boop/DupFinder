# -*- coding: utf-8 -*-
"""媒体详情对话框：MediaInfoAnalyzer.parse_file → 分轨道表格展示。

pymediainfo 仅读取文件头，本地文件解析较快，直接在对话框打开时同步解析；
无 pymediainfo 或解析失败时给出明确提示而非崩溃。
"""
import logging
import os

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QTableWidget, QTableWidgetItem,
    QPushButton, QHeaderView, QMessageBox,
)

from core.media_info import MediaInfoAnalyzer
from ..motion import exec_fade

logger = logging.getLogger("dupfinder")

# 轨道类型的中文名（展示分组头用）
_TRACK_NAMES = {
    "General": "常规信息", "Video": "视频流", "Audio": "音频流",
    "Subtitle": "字幕流", "Image": "图像", "Text": "文本", "Menu": "菜单",
    "Chapters": "章节",
}


class MediaDetailDialog(QDialog):
    """解析单个媒体文件并展示详细信息。可复用：show_for(parent, path) 一步打开。"""

    def __init__(self, path, analyzer=None, parent=None):
        super().__init__(parent)
        self._path = path
        self._analyzer = analyzer or MediaInfoAnalyzer()
        self.setWindowTitle(f"媒体详情 - {os.path.basename(path)}")
        self.resize(560, 620)
        self._build_ui()
        self._load()

    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        self.header_label = QLabel(self._path)
        self.header_label.setProperty("role", "title")
        self.header_label.setWordWrap(True)
        lay.addWidget(self.header_label)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["属性", "值"])
        self.table.verticalHeader().setVisible(False)
        # 行分隔交给样式表的发丝线，不用斑马纹（暗色主题下两档灰对比过强）
        self.table.setAlternatingRowColors(False)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        lay.addWidget(self.table, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.btn_close = QPushButton("关闭")
        self.btn_close.setProperty("role", "primary")
        self.btn_close.clicked.connect(self.accept)
        btn_row.addWidget(self.btn_close)
        lay.addLayout(btn_row)

    def _load(self):
        """同步解析并填充表格（pymediainfo 只读文件头，速度可接受）。"""
        data = self._analyzer.parse_file(self._path)
        if data is None or not data.get("tracks"):
            self.header_label.setText(
                f"{self._path}\n\n无法解析该文件的媒体信息\n"
                f"（可能未安装 pymediainfo，或该文件不支持媒体分析）")
            self.btn_close.setFocus()
            return

        ftype = self._analyzer.get_file_type(data)
        self.header_label.setText(
            f"{os.path.basename(self._path)}\n"
            f"类型：{ftype} · 分析时间：{data.get('analysis_time', '')}")

        tracks = data.get("tracks", {})
        for track_type, props in tracks.items():
            if not props:
                continue
            self._add_section_row(_TRACK_NAMES.get(track_type, track_type))
            for key, value in props.items():
                self._add_row(str(key), str(value))

        self.table.resizeRowsToContents()

    def _add_section_row(self, text):
        row = self.table.rowCount()
        self.table.insertRow(row)
        item = QTableWidgetItem(f"◆ {text}")
        font = QFont()
        font.setBold(True)
        item.setFont(font)
        item.setForeground(Qt.GlobalColor.cyan if self._is_dark() else Qt.GlobalColor.darkCyan)
        self.table.setItem(row, 0, item)
        self.table.setSpan(row, 0, 1, 2)

    def _add_row(self, key, value):
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setItem(row, 0, QTableWidgetItem(key))
        self.table.setItem(row, 1, QTableWidgetItem(value))

    @staticmethod
    def _is_dark() -> bool:
        from PyQt6.QtGui import QPalette
        from PyQt6.QtWidgets import QApplication
        pal = QApplication.palette()
        return pal.color(QPalette.ColorRole.Window).lightness() < 128

    @staticmethod
    def show_for(parent, path):
        """便捷打开：解析失败时弹提示而不是空窗口。"""
        if not os.path.exists(path):
            QMessageBox.warning(parent, "提示", f"文件不存在：\n{path}")
            return
        dlg = MediaDetailDialog(path, parent=parent)
        exec_fade(dlg)
