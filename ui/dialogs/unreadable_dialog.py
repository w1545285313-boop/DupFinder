# -*- coding: utf-8 -*-
"""不可读文件详情：统一卡片视觉、原因筛选、搜索、打开位置、复制路径、导出清单。

这些文件在扫描阶段特征提取失败，不进入重复组，也不参与删除/移动/对比；
这里只做只读展示与基础操作，避免误删无法校验内容的文件。
"""
import os
import subprocess

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTreeWidget, QTreeWidgetItem, QFileDialog, QHeaderView, QLineEdit,
    QButtonGroup, QFrame, QScrollArea, QWidget,
)

from core.fileutils import format_file_size
from ..icons import bind_icon, icon
from ..widgets.toast import Toast


class UnreadableDialog(QDialog):
    """items: [(path, reason), ...]"""

    _CATEGORY_RULES = (
        ("权限不足", ("权限不足",)),
        ("文件缺失", ("文件已不存在", "不存在")),
        ("格式不支持", ("格式不支持", "格式受限")),
        ("缺少依赖", ("缺少依赖",)),
        ("解码失败", ("解码失败", "系统读取错误", "解析异常", "无法提取特征")),
        ("未取到特征", ("特征为空",)),
    )

    def __init__(self, items, parent=None):
        super().__init__(parent)
        self._items = list(items)
        self.setWindowTitle("不可读文件")
        self.resize(980, 640)
        self.setMinimumSize(760, 460)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(10)
        title = QLabel("不可读文件")
        title.setProperty("role", "title")
        head.addWidget(title)
        self._count = QLabel("")
        self._count.setProperty("role", "caption")
        head.addWidget(self._count)
        head.addStretch(1)
        tag = QLabel("未参与查重与删除")
        tag.setProperty("role", "badge")
        tag.setProperty("diff", "0")
        head.addWidget(tag)
        lay.addLayout(head)

        tip = QLabel(
            "这些文件在特征提取阶段失败，不会进入结果树，也不会被删除或移动。"
            "可按原因类别筛选、双击在资源管理器中定位。")
        tip.setProperty("role", "caption")
        tip.setWordWrap(True)
        lay.addWidget(tip)

        hair = QFrame()
        hair.setProperty("role", "hairline")
        hair.setFixedHeight(1)
        lay.addWidget(hair)

        tools_card = QFrame(objectName="DialogCard")
        tc = QVBoxLayout(tools_card)
        tc.setContentsMargins(12, 10, 12, 10)
        tc.setSpacing(8)
        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self._search = QLineEdit()
        self._search.setPlaceholderText("搜索文件名、完整路径或失败原因…")
        self._search.setClearButtonEnabled(True)
        self._search.setMinimumWidth(240)
        self._search.setMaximumWidth(440)
        self._search.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self._search.textChanged.connect(self._apply_filter)
        search_row.addWidget(self._search)
        search_row.addStretch(1)
        tc.addLayout(search_row)

        chip_scroll = QScrollArea(objectName="ChipScroll")
        chip_scroll.setWidgetResizable(True)
        chip_scroll.setFrameShape(QFrame.Shape.NoFrame)
        chip_scroll.setFixedHeight(44)
        chip_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        chip_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._chip_host = QWidget()
        chips_row = QHBoxLayout(self._chip_host)
        chips_row.setContentsMargins(0, 0, 4, 0)
        chips_row.setSpacing(6)
        self._chip_group = QButtonGroup(self)
        self._chip_group.setExclusive(True)
        self._chips = {}
        for cat, count in self._category_counts():
            btn = QPushButton(f"{cat} {count}")
            btn.setProperty("role", "filter")
            btn.setProperty("category", cat)
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(self._apply_filter)
            self._chip_group.addButton(btn)
            self._chips[cat] = btn
            chips_row.addWidget(btn)
        all_btn = self._chips.get("全部")
        if all_btn is not None:
            all_btn.setChecked(True)
        chips_row.addStretch(1)
        chip_scroll.setWidget(self._chip_host)
        tc.addWidget(chip_scroll)
        lay.addWidget(tools_card)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["文件名", "大小", "原因", "完整路径"])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        self.tree.setMouseTracking(True)
        self.tree.setToolTip("双击在资源管理器中定位；Ctrl+C 复制路径")
        self.tree.itemDoubleClicked.connect(lambda *_: self._open_folder())
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.tree.setColumnWidth(0, 220)
        self.tree.setColumnWidth(2, 300)

        self._rows = []
        ficon = icon("file")
        for path, reason in self._items:
            try:
                size = format_file_size(os.path.getsize(path))
            except OSError:
                size = "—"
            item = QTreeWidgetItem([os.path.basename(path), size, reason, path])
            item.setIcon(0, ficon)
            item.setToolTip(0, path)
            item.setToolTip(2, reason)
            item.setToolTip(3, path)
            self.tree.addTopLevelItem(item)
            cat = self._category_of(reason)
            hay = f"{os.path.basename(path)}\n{path}\n{reason}".lower()
            self._rows.append((item, cat, hay))
        lay.addWidget(self.tree, 1)

        sc = QShortcut(QKeySequence("Ctrl+C"), self.tree)
        sc.setContext(Qt.ShortcutContext.WidgetShortcut)
        sc.activated.connect(self._copy_paths)

        row = QHBoxLayout()
        row.setSpacing(8)
        self._shown = QLabel("")
        self._shown.setProperty("role", "caption")
        row.addWidget(self._shown)
        row.addStretch(1)
        btn_open = QPushButton("打开所在文件夹")
        bind_icon(btn_open, "folder")
        btn_open.setToolTip("在资源管理器中定位选中项（未选中则取第一条）")
        btn_open.clicked.connect(self._open_folder)
        btn_copy = QPushButton("复制路径")
        bind_icon(btn_copy, "file")
        btn_copy.setToolTip("复制选中行完整路径（Ctrl+C），未选中时复制全部可见项")
        btn_copy.clicked.connect(self._copy_paths)
        btn_export = QPushButton("导出清单")
        bind_icon(btn_export, "export")
        btn_export.setToolTip("把当前筛选结果导出为制表符分隔的文本")
        btn_export.clicked.connect(self._export)
        for b in (btn_open, btn_copy, btn_export):
            row.addWidget(b)
        btn_close = QPushButton("关闭")
        bind_icon(btn_close, "close")
        btn_close.setProperty("role", "primary")
        btn_close.clicked.connect(self.accept)
        row.addWidget(btn_close)
        lay.addLayout(row)

        self._apply_filter()

    @classmethod
    def _category_of(cls, reason: str) -> str:
        head = str(reason).split("：", 1)[0]
        for cat, keys in cls._CATEGORY_RULES:
            if any(k in head for k in keys):
                return cat
        return "其他"

    def _category_counts(self):
        order = [cat for cat, _ in self._CATEGORY_RULES] + ["其他"]
        counts = {}
        for _path, reason in self._items:
            cat = self._category_of(reason)
            counts[cat] = counts.get(cat, 0) + 1
        return [("全部", len(self._items))] + [(cat, counts[cat]) for cat in order if counts.get(cat)]

    def _active_category(self) -> str:
        btn = self._chip_group.checkedButton()
        return btn.property("category") if btn is not None else "全部"

    def _apply_filter(self):
        kw = self._search.text().strip().lower()
        cat = self._active_category()
        shown = 0
        for item, item_cat, hay in self._rows:
            ok = (cat == "全部" or item_cat == cat) and (not kw or kw in hay)
            item.setHidden(not ok)
            shown += 1 if ok else 0
        total = len(self._rows)
        self._count.setText(f"{total} 个文件" if total else "0 个文件")
        self._shown.setText(f"显示 {shown} / {total}" if shown != total else f"共 {total} 条记录")

    def _selected_paths(self):
        items = [it for it in self.tree.selectedItems() if not it.isHidden()]
        if not items:
            items = [self.tree.topLevelItem(i)
                     for i in range(self.tree.topLevelItemCount())
                     if not self.tree.topLevelItem(i).isHidden()]
        return [it.text(3) for it in items]

    def _open_folder(self):
        paths = self._selected_paths()
        if not paths:
            return
        path = paths[0]
        try:
            if os.name == "nt":
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            else:
                subprocess.Popen(["xdg-open", os.path.dirname(path)])
        except Exception:
            Toast.popup(self, "无法打开所在文件夹", "warning")

    def _copy_paths(self):
        paths = self._selected_paths()
        if paths:
            QApplication.clipboard().setText("\n".join(paths))
            Toast.popup(self, f"已复制 {len(paths)} 条路径", "success")

    def _export(self):
        rows = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())
                if not self.tree.topLevelItem(i).isHidden()]
        if not rows:
            Toast.popup(self, "当前筛选结果为空，没有可导出的记录", "warning")
            return
        default = os.path.join(os.path.expanduser("~"), "不可读文件清单.txt")
        path, _sel = QFileDialog.getSaveFileName(
            self, "导出不可读文件清单", default, "文本文件 (*.txt)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8-sig") as f:
                f.write("路径\t大小\t原因\n")
                for item in rows:
                    f.write(f"{item.text(3)}\t{item.text(1)}\t{item.text(2)}\n")
        except OSError as e:
            Toast.popup(self, f"导出失败：{e}", "warning")
            return
        Toast.popup(self, f"已导出 {len(rows)} 条记录", "success")
