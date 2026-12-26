# -*- coding: utf-8 -*-
"""元数据页：独立查看/对比媒体元数据（拖入文件即可，最多 5 个）。

- 拖入第一个文件 → 单文件完整元数据；
- 再拖入文件 → 自动追加成左右分屏（字段逐行对齐，差异高亮）；
- 支持手动选择文件、移除单个文件、导出表格。

与扫描页的"快速预览小窗"、右键"详细对比大窗"共用同一个对比视图组件。
"""
import os

from PyQt6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..dialogs.media_info_compare import MAX_FILES, MediaInfoCompareView
from ..widgets.drop_support import DropPathsMixin
from ..widgets.toast import Toast


class MetaPage(DropPathsMixin, QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel("元数据")
        title.setProperty("role", "title")
        head.addWidget(title)
        self._count = QLabel("")
        self._count.setProperty("role", "caption")
        head.addWidget(self._count)
        head.addStretch(1)
        self._btn_add = QPushButton("添加文件")
        self._btn_add.clicked.connect(lambda: self.view.choose_files())
        self._btn_clear = QPushButton("清空")
        self._btn_clear.clicked.connect(lambda: self.view.clear())
        self._btn_export = QPushButton("导出表格")
        self._btn_export.clicked.connect(lambda: self.view.export())
        for b in (self._btn_add, self._btn_clear, self._btn_export):
            head.addWidget(b)
        lay.addLayout(head)

        self.view = MediaInfoCompareView()
        self.view.files_changed.connect(self._on_files_changed)
        lay.addWidget(self.view, 1)
        self._on_files_changed(0)

        # 整页接收拖放：拖入文件直接加入对比（文件夹会被忽略）
        self.install_drop(self._on_drop, f"松开即可查看元数据（最多 {MAX_FILES} 个文件）")

        # 关窗前等解析线程收尾，避免 QThread 运行中被销毁
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.view.shutdown)
        # 页面销毁时等解析线程收尾（控件可能已先被销毁，这里吞掉 RuntimeError）
        self.destroyed.connect(self._shutdown_view)

    def _shutdown_view(self):
        try:
            self.view.shutdown()
        except RuntimeError:
            pass

    def _on_files_changed(self, n):
        self._count.setText(f"{n} / {MAX_FILES} 个文件" if n else "拖入文件即可查看")
        self._btn_clear.setEnabled(n > 0)
        self._btn_export.setEnabled(n > 0)
        self._btn_add.setEnabled(n < MAX_FILES)

    def _on_drop(self, paths):
        files = [p for p in paths if os.path.isfile(p)]
        dirs = len(paths) - len(files)
        if not files:
            Toast.popup(self, "请拖入文件（暂不支持文件夹）", "warning")
            return
        if len(self.view.paths()) >= MAX_FILES:
            Toast.popup(self, f"最多同时对比 {MAX_FILES} 个文件，请先移除再添加", "warning")
            return
        added = self.view.add_paths(files)
        if added == 0:
            Toast.popup(self, "这些文件已在列表中", "info")
        elif dirs:
            Toast.popup(self, f"已加入 {added} 个文件，{dirs} 个文件夹已忽略", "info")
