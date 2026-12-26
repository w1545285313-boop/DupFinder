# -*- coding: utf-8 -*-
"""不可读文件详情：路径 / 大小 / 精确原因 + 原因分类筛选、搜索、打开位置、复制路径、导出清单。

这些文件在扫描阶段特征提取失败，不进入重复组，也不参与删除/移动/对比；
这里只做只读展示与基础操作，避免误删无法校验内容的文件。
"""
import os
import subprocess

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QApplication, QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTreeWidget, QTreeWidgetItem, QFileDialog, QHeaderView, QLineEdit,
    QButtonGroup, QFrame,
)

from core.fileutils import format_file_size
from ..widgets.toast import Toast


class UnreadableDialog(QDialog):
    """items: [(path, reason), ...]

    原因由 FeatureExtractor.explain_failure 生成，统一为「类别：细节」格式；
    这里按类别前缀归纳成可点的筛选条，避免几十条原因各说各话。
    """

    # (展示名, 命中前缀关键词)；顺序即筛选条顺序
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
        self.resize(900, 580)
        self.setMinimumSize(760, 440)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(10)

        # ---- 标题区 ----
        head = QHBoxLayout()
        head.setSpacing(10)
        title = QLabel("不可读文件")
        title.setProperty("role", "title")
        head.addWidget(title)
        head.addStretch(1)
        self._count = QLabel("")
        self._count.setProperty("role", "caption")
        head.addWidget(self._count)
        lay.addLayout(head)

        tip = QLabel(
            "这些文件在特征提取阶段失败，未参与查重、对比与删除，也不会出现在结果树中。"
            "原因按类别归纳，可筛选后定位。")
        tip.setProperty("role", "caption")
        tip.setWordWrap(True)
        lay.addWidget(tip)

        hair = QFrame()
        hair.setProperty("role", "hairline")
        hair.setFixedHeight(1)
        lay.addWidget(hair)

        # ---- 搜索 + 原因筛选条 ----
        search_row = QHBoxLayout()
        search_row.setSpacing(6)
        self._search = QLineEdit()
        self._search.setPlaceholderText("搜索文件名 / 路径 / 原因…")
        self._search.setClearButtonEnabled(True)
        self._search.setFixedWidth(280)
        self._search.textChanged.connect(self._apply_filter)
        search_row.addWidget(self._search)
        search_row.addStretch(1)
        lay.addLayout(search_row)

        chips_row = QHBoxLayout()
        chips_row.setSpacing(6)
        self._chip_group = QButtonGroup(self)
        self._chip_group.setExclusive(True)
        self._chips = {}
        for cat, count in self._category_counts():
            btn = QPushButton(f"{cat} {count}")
            btn.setProperty("role", "filter")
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
        lay.addLayout(chips_row)

        # ---- 列表 ----
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["文件名", "大小", "原因", "完整路径"])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        self.tree.setMouseTracking(True)
        self.tree.itemDoubleClicked.connect(lambda *_: self._open_folder())
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.tree.setColumnWidth(0, 220)
        self.tree.setColumnWidth(2, 320)

        self._rows = []   # [(item, category, 搜索用文本), ...]
        for path, reason in self._items:
            try:
                size = format_file_size(os.path.getsize(path))
            except OSError:
                size = "—"
            item = QTreeWidgetItem([os.path.basename(path), size, reason, path])
            item.setToolTip(2, reason)
            item.setToolTip(3, path)
            self.tree.addTopLevelItem(item)
            cat = self._category_of(reason)
            hay = f"{os.path.basename(path)}\n{path}\n{reason}".lower()
            self._rows.append((item, cat, hay))
        lay.addWidget(self.tree, 1)

        # ---- 底部操作 ----
        row = QHBoxLayout()
        row.setSpacing(8)
        self._shown = QLabel("")
        self._shown.setProperty("role", "caption")
        row.addWidget(self._shown)
        row.addStretch(1)
        btn_open = QPushButton("打开所在文件夹")
        btn_open.setToolTip("在资源管理器中定位选中项（未选中则取第一条）")
        btn_open.clicked.connect(self._open_folder)
        btn_copy = QPushButton("复制路径")
        btn_copy.setToolTip("复制选中行路径，未选中时复制全部")
        btn_copy.clicked.connect(self._copy_paths)
        btn_export = QPushButton("导出清单")
        btn_export.setToolTip("把当前筛选结果导出为制表符分隔的文本")
        btn_export.clicked.connect(self._export)
        row.addWidget(btn_open)
        row.addWidget(btn_copy)
        row.addWidget(btn_export)
        btn_close = QPushButton("关闭")
        btn_close.setProperty("role", "primary")
        btn_close.clicked.connect(self.accept)
        row.addWidget(btn_close)
        lay.addLayout(row)

        self._apply_filter()

    # ------------------------------------------------------------- 分类

    @classmethod
    def _category_of(cls, reason: str) -> str:
        head = str(reason).split("：", 1)[0]
        for cat, keys in cls._CATEGORY_RULES:
            if any(k in head for k in keys):
                return cat
        return "其他"

    def _category_counts(self):
        """按出现顺序统计类别 → 生成「全部 + 有内容的类别」筛选条。"""
        order = [cat for cat, _ in self._CATEGORY_RULES] + ["其他"]
        counts = {}
        for _path, reason in self._items:
            cat = self._category_of(reason)
            counts[cat] = counts.get(cat, 0) + 1
        chips = [("全部", len(self._items))]
        chips += [(cat, counts[cat]) for cat in order if counts.get(cat)]
        return chips

    # ------------------------------------------------------------- 筛选

    def _active_category(self) -> str:
        btn = self._chip_group.checkedButton()
        if btn is None:
            return "全部"
        text = btn.text().rsplit(" ", 1)[0]   # 去掉尾部计数
        return text

    def _apply_filter(self):
        kw = self._search.text().strip().lower()
        cat = self._active_category()
        shown = 0
        for item, item_cat, hay in self._rows:
            ok = (cat == "全部" or item_cat == cat) and (not kw or kw in hay)
            item.setHidden(not ok)
            shown += 1 if ok else 0
        total = len(self._rows)
        self._count.setText(f"共 {total} 个")
        self._shown.setText(f"显示 {shown} / {total}" if shown != total else f"共 {total} 条")

    # ------------------------------------------------------------- 操作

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
