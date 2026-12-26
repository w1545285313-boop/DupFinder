# -*- coding: utf-8 -*-
"""文件夹对比页：两个文件夹 → 同名/差异/独有文件对比（后台线程）。

- CompareWorkerThread 跑 core.compare.compare_folders（带进度回调）；
- 结果分四组展示：仅在左侧 / 仅在右侧 / 同名但大小不同 / 同名且大小相同；
- 支持一键导出对比结果。
"""
import logging
import os

from PyQt6.QtCore import Qt, QThread
from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QLineEdit,
    QFileDialog, QTreeWidget, QTreeWidgetItem, QMessageBox, QGroupBox,
)

from core import config
from core.fileutils import format_file_size
from core.export import export_result
from workers.compare_worker import CompareWorkerThread
from ..icons import bind_icon, icon
from ..widgets.gradient_progressbar import GradientProgressBar
from ..widgets.toast import Toast
from ..widgets.drop_support import DropPathsMixin
from ..widgets.empty_state import EmptyState

logger = logging.getLogger("dupfinder")


class ComparePage(DropPathsMixin, QWidget):
    """文件夹对比子页（可独立使用，也可作为 ClusterPage 的一个标签页）。"""

    def __init__(self, app_cfg=None, parent=None):
        super().__init__(parent)
        self._cfg = app_cfg or config.load()
        self._thread = None
        self._result = None
        self._build_ui()
        self._set_running(False)
        self.install_drop(self._on_drop_folder, "松开即可添加对比文件")

        # 退出前停掉对比线程，否则 QThread 运行中被销毁会原生崩溃（0xC0000409）
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)
        self.destroyed.connect(self.shutdown)

    # ------------------------------------------------------------- UI

    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(8)

        # ---- 文件夹选择 ----
        group = QGroupBox("选择对比文件夹")
        gl = QVBoxLayout(group)
        gl.setSpacing(6)

        row1 = QHBoxLayout()
        self.folder1_edit = QLineEdit()
        self.folder1_edit.setPlaceholderText("左文件夹（基准）…")
        self.btn_folder1 = QPushButton("选择")
        self.btn_folder1.clicked.connect(lambda: self._pick_folder(self.folder1_edit))
        row1.addWidget(self.folder1_edit, 1)
        row1.addWidget(self.btn_folder1)

        swap_row = QHBoxLayout()
        self.btn_swap = QPushButton("交换左右")
        bind_icon(self.btn_swap, "swap")
        self.btn_swap.clicked.connect(self._swap_folders)
        swap_row.addStretch(1)
        swap_row.addWidget(self.btn_swap)

        row2 = QHBoxLayout()
        self.folder2_edit = QLineEdit()
        self.folder2_edit.setPlaceholderText("右文件夹（对比）…")
        self.btn_folder2 = QPushButton("选择")
        self.btn_folder2.clicked.connect(lambda: self._pick_folder(self.folder2_edit))
        row2.addWidget(self.folder2_edit, 1)
        row2.addWidget(self.btn_folder2)

        gl.addLayout(row1)
        gl.addLayout(swap_row)
        gl.addLayout(row2)

        ctrl_row = QHBoxLayout()
        self.btn_compare = QPushButton("开始对比")
        self.btn_compare.setProperty("role", "primary")
        bind_icon(self.btn_compare, "compare")
        self.btn_compare.clicked.connect(self._start_compare)
        self.btn_export = QPushButton("导出结果")
        bind_icon(self.btn_export, "export")
        self.btn_export.clicked.connect(self._export_result)
        self.btn_export.setEnabled(False)
        ctrl_row.addWidget(self.btn_compare)
        ctrl_row.addWidget(self.btn_export)
        ctrl_row.addStretch(1)
        gl.addLayout(ctrl_row)
        lay.addWidget(group)

        # ---- 进度 ----
        self.progress = GradientProgressBar()
        lay.addWidget(self.progress)
        self.status_label = QLabel("就绪")
        self.status_label.setProperty("role", "caption")
        lay.addWidget(self.status_label)

        # ---- 结果树（与空状态互斥：无结果时显示引导）----
        self._empty = EmptyState(
            "compare", "把两个文件夹放进来开始对比",
            "把文件夹拖进本页会自动填入左右两栏；对比完成后，这里按"
            "「仅在左 / 仅在右 / 同名不同大小 / 完全相同」四类展示结果。")
        self._empty.add_action("选择左文件夹", lambda: self._pick_folder(self.folder1_edit), True)
        self._empty.add_action("选择右文件夹", lambda: self._pick_folder(self.folder2_edit))
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["相对路径", "说明", "大小"])
        self.tree.setColumnWidth(0, 380)
        self.tree.setColumnWidth(1, 180)
        self.tree.setAlternatingRowColors(True)
        lay.addWidget(self._empty, 1)
        lay.addWidget(self.tree, 1)
        self._show_empty(True)

    def _show_empty(self, show: bool):
        """空状态与结果树互斥：未开始/无结果时只显示引导，避免一片空白表格。"""
        self._empty.setVisible(show)
        self.tree.setVisible(not show)

    # ------------------------------------------------------------- 动作

    def _pick_folder(self, edit: QLineEdit):
        folder = QFileDialog.getExistingDirectory(self, "选择对比文件夹")
        if folder:
            edit.setText(folder)

    def _on_drop_folder(self, paths):
        """拖入文件夹/文件：目录直接选用，文件取所在目录；左空填左，否则填右。"""
        target = None
        for p in paths:
            if os.path.isdir(p):
                target = p
                break
            if os.path.isfile(p):
                target = os.path.dirname(p)
                break
        if not target:
            return
        if not self.folder1_edit.text().strip():
            self.folder1_edit.setText(target)
        else:
            self.folder2_edit.setText(target)

    def _swap_folders(self):
        a = self.folder1_edit.text()
        self.folder1_edit.setText(self.folder2_edit.text())
        self.folder2_edit.setText(a)

    def _start_compare(self):
        if self._thread and self._thread.isRunning():
            return
        f1 = self.folder1_edit.text().strip()
        f2 = self.folder2_edit.text().strip()
        if not f1 or not f2:
            Toast.popup(self, "请先选择两个对比文件夹", "warning")
            return
        if not os.path.isdir(f1):
            QMessageBox.warning(self, "提示", f"文件夹不存在：\n{f1}")
            return
        if not os.path.isdir(f2):
            QMessageBox.warning(self, "提示", f"文件夹不存在：\n{f2}")
            return

        self.tree.clear()
        self._result = None
        self.btn_export.setEnabled(False)
        self._show_empty(False)
        self._thread = CompareWorkerThread(f1, f2, parent=self)
        t = self._thread
        t.signals.status.connect(self.status_label.setText)
        t.signals.progress.connect(self._on_progress)
        t.signals.finished.connect(self._on_finished)
        t.signals.failed.connect(self._on_failed)
        t.finished.connect(t.deleteLater)

        self._set_running(True)
        self.progress.set_value(0)
        t.start()

    def _on_progress(self, pct):
        self.progress.set_value(pct)

    def _on_finished(self, only_in1, only_in2, common_diff, common_same):
        # 线程已结束：置空引用（finished.connect(deleteLater) 已删 C++ 对象，
        # 不置 None 则再点"开始对比"时 isRunning() 对悬挂引用抛 RuntimeError）
        self._thread = None
        self._set_running(False)
        self._result = (only_in1, only_in2, common_diff, common_same)
        self.progress.set_value(100)

        def add_group(title, rows, desc_fn):
            top = QTreeWidgetItem([f"{title}（{len(rows)}）", "", ""])
            top.setExpanded(True)
            for row in rows:
                rel = row[0]
                full = row[1]           # 左右侧均以 path1 为完整路径代表
                desc, size_text = desc_fn(row)
                child = QTreeWidgetItem([rel, desc, size_text])
                child.setData(0, Qt.ItemDataRole.UserRole, full)
                child.setToolTip(0, full)
                top.addChild(child)
            self.tree.addTopLevelItem(top)

        add_group("仅在左侧", only_in1,
                  lambda r: ("仅左侧", format_file_size(self._safe_size(r[1]))))
        add_group("仅在右侧", only_in2,
                  lambda r: ("仅右侧", format_file_size(self._safe_size(r[1]))))
        add_group("同名但大小不同", common_diff,
                  lambda r: ("左右大小不同",
                             f"{format_file_size(self._safe_size(r[1]))} / "
                             f"{format_file_size(self._safe_size(r[2]))}"))
        add_group("同名且大小相同", common_same,
                  lambda r: ("完全相同", format_file_size(self._safe_size(r[1]))))

        self.status_label.setText(
            f"对比完成：仅左侧 {len(only_in1)} · 仅右侧 {len(only_in2)} · "
            f"同名不同大小 {len(common_diff)} · 完全相同 {len(common_same)}")
        self.btn_export.setEnabled(True)

    @staticmethod
    def _safe_size(path):
        try:
            return os.path.getsize(path)
        except Exception:
            return 0

    def _on_failed(self, msg):
        self._thread = None
        self._set_running(False)
        self.status_label.setText(msg)
        self._show_empty(True)
        QMessageBox.warning(self, "对比失败", msg)

    def shutdown(self):
        """退出/销毁前停掉对比线程（幂等，aboutToQuit/destroyed 可重复触发）。"""
        try:
            if self._thread is not None:
                try:
                    is_running = self._thread.isRunning()
                except RuntimeError:
                    # deleteLater 已删 C++ 对象，属性仍悬挂 视为已停
                    is_running = False
                if is_running:
                    self._thread.stop()
                    if not self._thread.wait(3000):
                        logger.warning("对比线程未能及时退出")
                self._thread = None
        except Exception as e:
            logger.warning("停止对比线程异常：%s", e)

    def _set_running(self, running: bool):
        self.btn_compare.setEnabled(not running)
        self.btn_folder1.setEnabled(not running)
        self.btn_folder2.setEnabled(not running)
        self.btn_swap.setEnabled(not running)

    def _export_result(self):
        if self._result is None:
            return
        only_in1, only_in2, common_diff, common_same = self._result
        default = os.path.join(os.path.expanduser("~"), "文件夹对比结果.txt")
        path, selected = QFileDialog.getSaveFileName(
            self, "导出对比结果", default,
            "纯文本 (*.txt);;JSON (*.json);;CSV (*.csv)")
        if not path:
            return

        # 组装 {组名: [完整路径...]}，复用导出器
        groups = {}
        if only_in1:
            groups["仅在左侧"] = [p for _, p in only_in1]
        if only_in2:
            groups["仅在右侧"] = [p for _, p in only_in2]
        if common_diff:
            groups["同名但大小不同"] = [p for _, p, _ in common_diff]
        if common_same:
            groups["同名且大小相同"] = [p for _, p, _ in common_same]
        if not groups:
            Toast.popup(self, "没有可导出的内容", "info")
            return

        fmt = "txt"
        if "(*.json)" in selected:
            fmt = "json"
        elif "(*.csv)" in selected:
            fmt = "csv"
        ok = export_result(groups, path, fmt)
        if ok:
            Toast.popup(self, f"对比结果已导出（{len(groups)} 类，{os.path.basename(path)}）",
                        "success")
        else:
            QMessageBox.warning(self, "导出失败", "导出过程中发生错误。")

    def page_activated(self):
        """切到本页时刷新（无特殊需求，占位保持接口一致）。"""
        pass
