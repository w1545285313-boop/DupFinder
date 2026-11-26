# -*- coding: utf-8 -*-
"""历史记录页（阶段5）：加载 scan_history.json → 列表 + 详情面板。

- 列表：每条扫描记录一行（时间 + 文件数 + 重复组 + 可释放空间）；
- 选中 → 右侧详情面板（文件夹、模式、线程数等）；
- 双击或"重新扫描" → scan_requested 信号（主窗口回填扫描页并跳转）；
- 刷新 / 清空历史。
"""
import logging
import os

from PyQt6.QtCore import Qt, pyqtSignal, QSize
from PyQt6.QtGui import QFont, QFontMetrics, QPalette
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QListWidget,
    QListWidgetItem, QTextBrowser, QMessageBox, QSplitter, QStyledItemDelegate,
    QStyleOptionViewItem, QStyle, QApplication,
)

from core.history import load_scan_history
from core.fileutils import format_file_size, get_history_file
from ..widgets.empty_state import EmptyState
from ..widgets.toast import Toast

logger = logging.getLogger("dupfinder")


class _HistoryDelegate(QStyledItemDelegate):
    """历史条目两行绘制：时间用主文字、统计行降一档字号 + 次要色。

    纯文本条目两行同字号同级，看起来是一坨；这里按行区分层级，
    选中/悬停底色仍由样式表经 CE_ItemViewItem 绘制（把文本清空避免重复画）。
    """

    ROW_H = 52
    PAD_X = 10
    PAD_Y = 7

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = index.data(Qt.ItemDataRole.DisplayRole) or ""
        opt.text = ""
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)

        lines = str(text).split("\n")
        rect = option.rect.adjusted(self.PAD_X, self.PAD_Y, -self.PAD_X, -self.PAD_Y)
        if not lines or rect.width() <= 0:
            return
        pal = option.palette
        flags = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        painter.save()
        painter.setFont(option.font)
        painter.setPen(pal.color(QPalette.ColorRole.Text))
        fm1 = QFontMetrics(option.font)
        top_h = rect.height() if len(lines) == 1 else rect.height() // 2
        painter.drawText(rect.adjusted(0, 0, 0, -(rect.height() - top_h)), flags,
                         fm1.elidedText(lines[0], Qt.TextElideMode.ElideRight,
                                        rect.width()))
        if len(lines) > 1:
            small = QFont(option.font)
            if small.pointSizeF() > 0:
                small.setPointSizeF(max(8.0, small.pointSizeF() - 1.0))
            painter.setFont(small)
            painter.setPen(pal.color(QPalette.ColorRole.PlaceholderText))
            fm2 = QFontMetrics(small)
            painter.drawText(rect.adjusted(0, top_h, 0, 0), flags,
                             fm2.elidedText(lines[1], Qt.TextElideMode.ElideRight,
                                            rect.width()))
        painter.restore()

    def sizeHint(self, option, index):
        return QSize(option.rect.width(), self.ROW_H)


class HistoryPage(QWidget):
    # 请求用某条历史记录中的文件夹重新扫描（主窗口监听）
    scan_requested = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._records = []
        self._build_ui()
        self.refresh()

    # ------------------------------------------------------------- UI

    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)

        title = QLabel("🕘 扫描历史")
        title.setProperty("role", "title")
        lay.addWidget(title)

        bar = QHBoxLayout()
        self.btn_refresh = QPushButton("🔄 刷新")
        self.btn_refresh.clicked.connect(self.refresh)
        self.btn_rescan = QPushButton("🚀 重新扫描")
        self.btn_rescan.setProperty("role", "primary")
        self.btn_rescan.clicked.connect(self._rescan_selected)
        self.btn_rescan.setEnabled(False)
        self.btn_clear = QPushButton("🗑️ 清空历史")
        self.btn_clear.setProperty("role", "danger")
        self.btn_clear.clicked.connect(self._clear_history)
        bar.addWidget(self.btn_refresh)
        bar.addWidget(self.btn_rescan)
        bar.addWidget(self.btn_clear)
        bar.addStretch(1)
        lay.addLayout(bar)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.list_widget = QListWidget()
        # 不自动折行：超宽一律省略号截断，行高稳定为两行（否则长模式名会被折到第 3 行躲起来）
        self.list_widget.setWordWrap(False)
        self.list_widget.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list_widget.setAlternatingRowColors(False)
        self.list_widget.setItemDelegate(_HistoryDelegate(self.list_widget))
        self.list_widget.itemSelectionChanged.connect(self._on_selection)
        self.list_widget.itemDoubleClicked.connect(lambda _item: self._rescan_selected())
        splitter.addWidget(self.list_widget)

        self.detail = QTextBrowser()
        self.detail.setPlaceholderText("选中左侧记录查看详情…")
        splitter.addWidget(self.detail)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([520, 640])
        self._splitter = splitter
        lay.addWidget(splitter, 1)

        # 无记录时用引导式空状态替代空列表（与分栏互斥）
        self._empty = EmptyState(
            "🕘", "还没有扫描记录",
            "每次扫描完成后会自动记录时间、文件数、重复组与可释放空间，"
            "方便回头对比，也可一键重新扫描。")
        self._empty.add_action("🔍 去扫描一次", self._go_scan, True)
        lay.addWidget(self._empty, 1)
        self._show_empty(True)

        self.empty_label = QLabel("")
        self.empty_label.setProperty("role", "caption")
        lay.addWidget(self.empty_label)

    def _show_empty(self, show: bool):
        """空状态与历史分栏互斥：无记录时显示引导。"""
        self._empty.setVisible(show)
        self._splitter.setVisible(not show)

    def _go_scan(self):
        """跳回扫描页（主窗口提供 set_current_page）。"""
        win = self.window()
        setter = getattr(win, "set_current_page", None)
        if callable(setter):
            setter("scan")

    # ------------------------------------------------------------- 数据

    def refresh(self):
        self._records = load_scan_history()
        self.list_widget.clear()
        if not self._records:
            self.empty_label.setText("")
            self.btn_rescan.setEnabled(False)
            self.detail.clear()
            self._show_empty(True)
            return
        self._show_empty(False)
        self.empty_label.setText(f"共 {len(self._records)} 条记录（仅保留最近 5 条）")
        for rec in self._records:
            time_str = rec.get("time", "未知时间")
            count = rec.get("file_count", 0)
            groups = rec.get("dup_groups", 0)
            release = rec.get("release_size", 0)
            mode = rec.get("mode", "")
            item = QListWidgetItem(
                f"{time_str}\n"
                f"{count} 个文件 · 重复组 {groups} · 可释放 {format_file_size(release)}"
                + (f" · 模式 {mode}" if mode else ""))
            # 两行固定高度：行高统一，长模式名走省略号而不是把某一行撑高
            item.setSizeHint(QSize(0, 52))
            item.setData(Qt.ItemDataRole.UserRole, rec)
            self.list_widget.addItem(item)

    def _on_selection(self):
        items = self.list_widget.selectedItems()
        self.btn_rescan.setEnabled(bool(items))
        if not items:
            self.detail.clear()
            return
        rec = items[0].data(Qt.ItemDataRole.UserRole)
        self._show_detail(rec)

    def _show_detail(self, rec):
        lines = [
            f"<b>扫描时间：</b>{rec.get('time', '')}",
            f"<b>查重模式：</b>{rec.get('mode', '')}",
            f"<b>文件总数：</b>{rec.get('file_count', 0)}",
            f"<b>重复组数：</b>{rec.get('dup_groups', 0)}",
            f"<b>可释放空间：</b>{format_file_size(rec.get('release_size', 0))}",
            f"<b>线程数：</b>{rec.get('thread_count', '')}",
            "<br><b>扫描文件夹：</b>",
        ]
        for folder in rec.get("folders", []):
            lines.append(f"  • {folder}")
        self.detail.setHtml("<br>".join(lines))

    def _rescan_selected(self):
        items = self.list_widget.selectedItems()
        if not items:
            Toast.popup(self, "请先选择一条历史记录", "info")
            return
        rec = items[0].data(Qt.ItemDataRole.UserRole)
        folders = rec.get("folders", [])
        if not folders:
            QMessageBox.warning(self, "提示", "该记录没有有效的文件夹路径。")
            return
        self.scan_requested.emit(list(folders))

    def _clear_history(self):
        ret = QMessageBox.question(
            self, "确认清空",
            "确定要清空全部扫描历史吗？此操作不可恢复。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if ret != QMessageBox.StandardButton.Yes:
            return
        try:
            path = get_history_file()
            if os.path.exists(path):
                os.remove(path)
            self.refresh()
            Toast.popup(self, "扫描历史已清空", "success")
        except Exception as e:
            logger.warning(f"清空历史失败：{e}")
            QMessageBox.warning(self, "清空失败", f"无法删除历史文件：\n{e}")

    def page_activated(self):
        """切到本页时刷新列表（可能有新扫描记录）。"""
        self.refresh()
