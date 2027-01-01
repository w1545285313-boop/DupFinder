# -*- coding: utf-8 -*-
"""媒体详情对话框：单个文件的媒体信息卡片化只读展示。

与“快速元数据对比”“详细对比”共用标题/副标题/发丝线/工具行/主色分区语言。
双击字段行或点“复制可见”可把值取出，不需要在只读表格上保留刺眼选中色带。
"""
import logging
import os

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QFont, QPalette
from PyQt6.QtWidgets import (
    QApplication, QDialog, QFrame, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from core.media_info import MediaInfoAnalyzer
from ..icons import bind_icon
from ..motion import exec_fade
from ..widgets.toast import Toast

logger = logging.getLogger("dupfinder")

_TRACK_NAMES = {
    "General": "常规信息", "Video": "视频流", "Audio": "音频流",
    "Subtitle": "字幕流", "Text": "文本", "Menu": "菜单",
    "Chapters": "章节",
}


class MediaDetailDialog(QDialog):
    """解析单个媒体文件并展示分轨道信息。"""

    def __init__(self, path, analyzer=None, parent=None):
        super().__init__(parent)
        self._path = path
        self._analyzer = analyzer or MediaInfoAnalyzer()
        self._rows_info = []   # [(row, section_key or None, label, value), ...]
        self.setWindowTitle(f"媒体详情 - {os.path.basename(path)}")
        self.resize(720, 720)
        self.setMinimumSize(540, 460)
        self._build_ui()
        self._load()

    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(10)
        self.header_label = QLabel(os.path.basename(self._path))
        self.header_label.setProperty("role", "title")
        self.header_label.setToolTip(self._path)
        head.addWidget(self.header_label, 1)
        self._count_label = QLabel("")
        self._count_label.setProperty("role", "caption")
        head.addWidget(self._count_label)
        lay.addLayout(head)

        self._sub_label = QLabel(self._path)
        self._sub_label.setProperty("role", "caption")
        self._sub_label.setToolTip(self._path)
        self._sub_label.setWordWrap(True)
        lay.addWidget(self._sub_label)

        hair = QFrame()
        hair.setProperty("role", "hairline")
        hair.setFixedHeight(1)
        lay.addWidget(hair)

        tools = QHBoxLayout()
        tools.setSpacing(8)
        self._search = QLineEdit()
        self._search.setPlaceholderText("搜索属性名或值…")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._apply_filter)
        tools.addWidget(self._search, 1)
        self.btn_copy = QPushButton("复制可见")
        bind_icon(self.btn_copy, "file")
        self.btn_copy.setToolTip("复制当前筛选后可见的字段")
        self.btn_copy.clicked.connect(self._copy_visible)
        tools.addWidget(self.btn_copy)
        lay.addLayout(tools)

        self.table = QTableWidget(0, 2)
        self.table.setObjectName("MediaDetailTable")
        self.table.setHorizontalHeaderLabels(["属性", "值"])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(False)
        self.table.setShowGrid(False)
        self.table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        # 只读详情不是选文件列表：去掉整行蓝色选中色带，双击直接复制值
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.table.cellDoubleClicked.connect(self._copy_cell)
        lay.addWidget(self.table, 1)

        foot = QHBoxLayout()
        tip = QLabel("双击字段行复制值；分区标题不计入搜索结果。")
        tip.setProperty("role", "caption")
        foot.addWidget(tip)
        foot.addStretch(1)
        self.btn_close = QPushButton("关闭")
        bind_icon(self.btn_close, "close")
        self.btn_close.setProperty("role", "primary")
        self.btn_close.clicked.connect(self.accept)
        foot.addWidget(self.btn_close)
        lay.addLayout(foot)

    def _load(self):
        data = self._analyzer.parse_file(self._path)
        if data is None or not data.get("tracks"):
            self._sub_label.setText(
                "无法解析该文件的媒体信息（可能未安装 pymediainfo，或格式不受支持）")
            self._sub_label.setToolTip(f"{self._path}\n无法解析媒体信息")
            self.btn_copy.setEnabled(False)
            self._count_label.setText("0 个字段")
            self.btn_close.setFocus()
            return

        ftype = self._analyzer.get_file_type(data)
        analysis_time = data.get("analysis_time", "")
        folder = os.path.dirname(self._path)
        bits = [f"{ftype} · {folder}"]
        if analysis_time:
            bits.append(f"分析时间 {analysis_time}")
        self._sub_label.setText("  |  ".join(bits))
        self._sub_label.setToolTip(f"完整路径：{self._path}\n分析时间：{analysis_time}")

        total = 0
        tracks = data.get("tracks", {})
        self.table.setUpdatesEnabled(False)
        try:
            for track_type, props in tracks.items():
                if not props:
                    continue
                sec_row = self._add_section_row(_TRACK_NAMES.get(track_type, track_type))
                self._rows_info.append((sec_row, track_type, _TRACK_NAMES.get(track_type, track_type), ""))
                for key, value in props.items():
                    row = self._add_row(str(key), str(value))
                    self._rows_info.append((row, None, str(key), str(value)))
                    total += 1
        finally:
            self.table.setUpdatesEnabled(True)
            self.table.viewport().update()

        self._total_fields = total
        self._count_label.setText(f"{total} 个字段")
        self._apply_filter()
        self.btn_close.setFocus()

    def _add_section_row(self, text):
        row = self.table.rowCount()
        self.table.insertRow(row)
        item = QTableWidgetItem(text)
        font = QFont()
        font.setBold(True)
        item.setFont(font)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        item.setData(Qt.ItemDataRole.UserRole, "section")
        self._style_section(item)
        self.table.setItem(row, 0, item)
        empty = QTableWidgetItem("")
        empty.setFlags(Qt.ItemFlag.NoItemFlags)
        self.table.setItem(row, 1, empty)
        self.table.setSpan(row, 0, 1, 2)
        self.table.setRowHeight(row, 30)
        return row

    def _style_section(self, item):
        pal = QApplication.palette()
        item.setForeground(pal.brush(QPalette.ColorRole.Highlight))
        item.setBackground(pal.brush(QPalette.ColorRole.AlternateBase))

    def _elide_value_text(self, text):
        if len(text) <= 48:
            return text
        avail = max(260, self.table.columnWidth(1) - 32)
        s = self.table.fontMetrics().elidedText(
            text, Qt.TextElideMode.ElideMiddle, avail)
        return s if s else text[:48]

    def _refresh_elided_values(self):
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 1)
            if it is None:
                continue
            full = it.data(Qt.ItemDataRole.UserRole)
            if isinstance(full, str):
                it.setText(self._elide_value_text(full))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "table"):
            self._refresh_elided_values()

    def _add_row(self, key, value):
        row = self.table.rowCount()
        self.table.insertRow(row)
        k = QTableWidgetItem(key)
        v = QTableWidgetItem(self._elide_value_text(value))
        v.setData(Qt.ItemDataRole.UserRole, value)   # 存完整值，复制不取省略文本
        k.setToolTip(key)
        v.setToolTip(value)
        self.table.setItem(row, 0, k)
        self.table.setItem(row, 1, v)
        self.table.setRowHeight(row, 28)
        return row

    def _apply_filter(self):
        if not self._rows_info:
            return
        kw = self._search.text().strip().lower()
        data_rows = [(row, label, value) for row, sec, label, value in self._rows_info if sec is None]
        visible = {row: (not kw or kw in label.lower() or kw in value.lower())
                   for row, label, value in data_rows}
        shown = sum(1 for ok in visible.values() if ok)
        for row, sec, _label, _value in self._rows_info:
            if sec is not None:
                # 本分区下紧跟的数据行里有可见项才显示分区头
                children = [r for r, s, _l, _v in self._rows_info
                            if s is None and r > row]
                stop = next((r for r, s, _l, _v in self._rows_info if s is not None and r > row), 10**9)
                self.table.setRowHidden(row, not any(visible.get(r, False)
                                                    for r in children if r < stop))
            else:
                self.table.setRowHidden(row, not visible[row])
        self._visible_fields = shown
        self._count_label.setText(f"显示 {shown} / {self._total_fields} 个字段")
        self._refresh_elided_values()

    def _copy_cell(self, row, _col):
        sec = next((s for r, s, _l, _v in self._rows_info if r == row), None)
        item = self.table.item(row, 1) if not sec else self.table.item(row, 0)
        if item is not None and item.text():
            full = item.data(Qt.ItemDataRole.UserRole)
            QApplication.clipboard().setText(str(full) if full else item.text())
            Toast.popup(self, "已复制", "success")

    def _copy_visible(self):
        lines = []
        visible_map = {r: not self.table.isRowHidden(r) for r in range(self.table.rowCount())}
        for row, sec, label, value in self._rows_info:
            if not visible_map.get(row, False):
                continue
            if sec is not None:
                lines.append(f"[{label}]")
            else:
                lines.append(f"{label}\t{value}")
        if not lines:
            Toast.popup(self, "当前没有可复制的字段", "info")
            return
        QApplication.clipboard().setText("\n".join(lines))
        Toast.popup(self, f"已复制 {self._visible_fields} 个字段", "success")

    def changeEvent(self, event):
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "table"):
            for r in range(self.table.rowCount()):
                it = self.table.item(r, 0)
                if it is not None and it.data(Qt.ItemDataRole.UserRole) == "section":
                    self._style_section(it)
        super().changeEvent(event)

    @staticmethod
    def show_for(parent, path):
        if not os.path.exists(path):
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.warning(parent, "提示", f"文件不存在：\n{path}")
            return
        dlg = MediaDetailDialog(path, parent=parent)
        try:
            exec_fade(dlg)
        finally:
            dlg.deleteLater()
