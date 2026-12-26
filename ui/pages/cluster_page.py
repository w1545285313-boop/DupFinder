# -*- coding: utf-8 -*-
"""智能工具页（阶段5）：三标签 —— 智能聚类 / 文件夹对比 / 媒体详情。

- 智能聚类：文件夹 → ClusterEngine 后台线程（pHash/MobileNet/ResNet50/VGG16，
  DBSCAN/Agglomerative），K-distance 参数推荐，聚类组树 + 导出；
- 文件夹对比：嵌入 ComparePage；
- 媒体详情：选择媒体文件 → MediaDetailDialog 展示分轨道信息。
"""
import logging
import os
import subprocess

from PyQt6.QtCore import Qt, QThread, QEvent
from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QLineEdit,
    QComboBox, QDoubleSpinBox, QSpinBox, QFileDialog, QMessageBox,
    QTreeWidget, QTreeWidgetItem, QGroupBox, QGridLayout, QListWidget,
    QTabWidget, QMenu, QHeaderView,
)

from core import config, deps
from core.fileutils import format_file_size
from core.export import export_result
from workers.cluster_worker import ClusterWorkerThread
from .compare_page import ComparePage
from ..dialogs.media_detail_dialog import MediaDetailDialog
from ..icons import bind_icon, icon
from ..widgets.gradient_progressbar import GradientProgressBar
from ..widgets.toast import Toast
from ..widgets.drop_support import DropPathsMixin
from ..widgets.empty_state import EmptyState

logger = logging.getLogger("dupfinder")

# 特征提取模式（label, key, 是否需深度学习）
FEATURE_MODES = [
    ("pHash（感知哈希）", "phash", False),
    ("MobileNetV2 深度特征", "mobilenet", True),
    ("ResNet50 深度特征", "resnet50", True),
    ("VGG16 深度特征", "vgg16", True),
]


class ClusterPage(DropPathsMixin, QWidget):
    def __init__(self, extractor=None, app_cfg=None, parent=None):
        super().__init__(parent)
        self._extractor = extractor
        self._cfg = app_cfg or config.load()
        self._thread = None
        self._clusters = None          # {组名: [路径...]}，供导出
        self._build_ui()
        self.install_drop(self._on_drop_folder, "松开即可添加要分组的文件夹")

        # 退出前停掉聚类线程，否则 QThread 运行中被销毁会原生崩溃（0xC0000409）。
        # 聚类特征提取耗时长，关窗/切页销毁时线程多半仍在运行。
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)
        self.destroyed.connect(self.shutdown)

    # ------------------------------------------------------------- UI

    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)

        title = QLabel("智能工具")
        title.setProperty("role", "title")
        lay.addWidget(title)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_cluster_tab(), "智能聚类")
        self.tabs.addTab(ComparePage(app_cfg=self._cfg, parent=self), "文件夹对比")
        self.tabs.addTab(self._build_media_tab(), "媒体详情")
        lay.addWidget(self.tabs, 1)

    # ---------- 聚类标签 ----------

    def _build_cluster_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)

        # ---- 文件夹 ----
        group = QGroupBox("聚类文件夹")
        gl = QHBoxLayout(group)
        self.folder_edit = QLineEdit()
        self.folder_edit.setPlaceholderText("选择包含图片/视频的文件夹…")
        self.media_combo = QComboBox()
        self.media_combo.addItem("图片", "image")
        self.media_combo.addItem("视频", "video")
        self.media_combo.addItem("图片 + 视频", "all")
        self.media_combo.setFixedWidth(128)
        self.media_combo.setToolTip(
            "聚类对象：视频按 10%/50%/90% 三帧感知哈希拼接比对，"
            "深度特征取中间帧")
        self.btn_folder = QPushButton("选择")
        self.btn_folder.clicked.connect(self._pick_folder)
        gl.addWidget(self.folder_edit, 1)
        gl.addWidget(self.media_combo)
        gl.addWidget(self.btn_folder)
        lay.addWidget(group)

        # ---- 参数 ----
        # 标签窄列右对齐、控件列伸缩：否则四列被平均分配，标签框会被撑到 240px，
        # 读完标签到控件之间空出 100~170px，且左右两半控件宽度不等。
        param = QGroupBox("聚类参数")
        pl = QGridLayout(param)
        pl.setHorizontalSpacing(8)
        pl.setVerticalSpacing(8)
        pl.setColumnStretch(0, 0)
        pl.setColumnStretch(1, 1)
        pl.setColumnStretch(2, 0)
        pl.setColumnStretch(3, 1)

        def _param_label(text):
            lbl = QLabel(text)
            lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            return lbl

        pl.addWidget(_param_label("特征提取:"), 0, 0)
        self.feature_combo = QComboBox()
        for label, key, need_tf in FEATURE_MODES:
            self.feature_combo.addItem(label, key)
        self.feature_combo.setToolTip(
            "pHash 最快，适合找视觉近似；MobileNet / ResNet50 / VGG16 需 TensorFlow，"
            "越往后越准、越慢")
        self._apply_feature_gating()
        self.feature_combo.currentIndexChanged.connect(self._on_feature_changed)
        pl.addWidget(self.feature_combo, 0, 1)

        pl.addWidget(_param_label("聚类算法:"), 0, 2)
        self.alg_combo = QComboBox()
        self.alg_combo.addItem("DBSCAN（密度）", "DBSCAN")
        self.alg_combo.addItem("层次聚类（Agglomerative）", "Agglomerative")
        self.alg_combo.currentIndexChanged.connect(self._on_alg_changed)
        pl.addWidget(self.alg_combo, 0, 3)

        pl.addWidget(_param_label("eps 距离阈值:"), 1, 0)
        self.eps_spin = QDoubleSpinBox()
        self.eps_spin.setRange(0.05, 2.0)
        self.eps_spin.setSingleStep(0.05)
        self.eps_spin.setDecimals(3)
        self.eps_spin.setValue(0.5)
        # 数字框不跟着伸缩列拉满；高度与下拉框对齐（QSpinBox 自带步进器，默认高 3px）
        self.eps_spin.setMaximumWidth(140)
        self.eps_spin.setFixedHeight(28)
        self.eps_spin.setToolTip(
            "DBSCAN 邻域半径：越小分组越严（组更少更纯），常用 0.3–0.6")
        pl.addWidget(self.eps_spin, 1, 1, Qt.AlignmentFlag.AlignLeft)

        pl.addWidget(_param_label("min_samples:"), 1, 2)
        self.min_samples_spin = QSpinBox()
        self.min_samples_spin.setRange(2, 20)
        self.min_samples_spin.setValue(2)
        self.min_samples_spin.setMaximumWidth(120)
        self.min_samples_spin.setFixedHeight(28)
        self.min_samples_spin.setToolTip("核心点所需最少邻居数：越大越不容易成组")
        pl.addWidget(self.min_samples_spin, 1, 3, Qt.AlignmentFlag.AlignLeft)

        pl.addWidget(_param_label("链接方式:"), 2, 0)
        self.linkage_combo = QComboBox()
        for label, key in (("average（平均）", "average"), ("single（单链）", "single"),
                           ("complete（全链）", "complete"), ("ward（离差平方和）", "ward")):
            self.linkage_combo.addItem(label, key)
        self.linkage_combo.setToolTip(
            "仅层次聚类生效：average 抗噪、single 易串组、complete 更紧、ward 方差最小")
        pl.addWidget(self.linkage_combo, 2, 1)

        self.btn_recommend = QPushButton("推荐参数（K-distance）")
        bind_icon(self.btn_recommend, "spark")
        self.btn_recommend.setToolTip(
            "按 K-distance 曲线估算 eps / min_samples；需先完成一次聚类")
        self.btn_recommend.clicked.connect(self._apply_recommended)
        self.btn_recommend.setEnabled(False)
        pl.addWidget(self.btn_recommend, 2, 2, 1, 2)
        lay.addWidget(param)

        # ---- 控制 ----
        ctrl = QHBoxLayout()
        self.btn_start = QPushButton("开始聚类")
        self.btn_start.setProperty("role", "primary")
        bind_icon(self.btn_start, "cluster")
        self.btn_start.clicked.connect(self._start_cluster)
        self.btn_stop = QPushButton("停止")
        bind_icon(self.btn_stop, "stop")
        self.btn_stop.clicked.connect(self._stop_cluster)
        self.btn_stop.setEnabled(False)
        self.btn_export = QPushButton("导出聚类")
        bind_icon(self.btn_export, "export")
        self.btn_export.clicked.connect(self._export_cluster)
        self.btn_export.setEnabled(False)
        ctrl.addWidget(self.btn_start)
        ctrl.addWidget(self.btn_stop)
        ctrl.addWidget(self.btn_export)
        ctrl.addStretch(1)
        lay.addLayout(ctrl)

        self.progress = GradientProgressBar()
        lay.addWidget(self.progress)
        self.status_label = QLabel("就绪")
        self.status_label.setProperty("role", "caption")
        self.status_label.setWordWrap(True)
        lay.addWidget(self.status_label)

        # ---- 结果树（与空状态互斥）----
        self._empty = EmptyState(
            "cluster", "把文件夹拖进来开始智能分组",
            "支持图片与视频；视频会抽取 10%/50%/90% 三帧做指纹，"
            "选好特征与算法后点「开始聚类」，相似文件会按组展示在这里，可一键导出。")
        self._empty.add_action("选择文件夹", self._pick_folder, True)
        self._empty.add_action("开始聚类", self._start_cluster)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["文件", "完整路径", "大小"])
        self.tree.setColumnWidth(0, 240)
        # 路径列吸收余量；大小列按内容收窄，避免默认 stretchLastSection
        # 把"大小"撑到几百像素、右侧留一条空列
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.setAlternatingRowColors(True)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_tree_menu)
        lay.addWidget(self._empty, 1)
        lay.addWidget(self.tree, 1)
        self._show_empty(True)

        self._on_alg_changed(self.alg_combo.currentIndex())
        self._on_feature_changed(self.feature_combo.currentIndex())
        return tab

    def _show_empty(self, show: bool):
        """空状态与结果树互斥：未开始/无结果时显示引导。"""
        self._empty.setVisible(show)
        self.tree.setVisible(not show)

    # ---------- 媒体详情标签 ----------

    def _build_media_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)

        caption = QLabel("选择视频 / 音频 / 图片文件，查看详细的媒体信息（基于 pymediainfo）。")
        caption.setProperty("role", "caption")
        caption.setWordWrap(True)
        lay.addWidget(caption)

        btn_row = QHBoxLayout()
        self.btn_add_media = QPushButton("添加媒体文件")
        self.btn_add_media.clicked.connect(self._add_media_files)
        self.btn_del_media = QPushButton("移除选中")
        self.btn_del_media.clicked.connect(self._remove_media_files)
        self.btn_view_media = QPushButton("查看详情")
        self.btn_view_media.setProperty("role", "primary")
        self.btn_view_media.clicked.connect(self._view_media_detail)
        self.btn_view_media.setEnabled(False)
        btn_row.addWidget(self.btn_add_media)
        btn_row.addWidget(self.btn_del_media)
        btn_row.addWidget(self.btn_view_media)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)

        self.media_list = QListWidget()
        self.media_list.itemDoubleClicked.connect(lambda _item: self._view_media_detail())
        self.media_list.itemSelectionChanged.connect(
            lambda: self.btn_view_media.setEnabled(bool(self.media_list.selectedItems())))
        # 空列表时在框内显示引导文案，避免一整块空框看起来像加载失败
        self._media_empty = QLabel("拖入或点「添加媒体文件」开始查看媒体信息",
                                   self.media_list.viewport())
        self._media_empty.setProperty("role", "caption")
        self._media_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._media_empty.setWordWrap(True)
        self._media_empty.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.media_list.viewport().installEventFilter(self)
        lay.addWidget(self.media_list, 1)

        tip = QLabel("提示：双击列表项可直接打开详情。")
        tip.setProperty("role", "caption")
        lay.addWidget(tip)
        self._update_media_empty()
        return tab

    # ------------------------------------------------------------- 聚类动作

    def _apply_feature_gating(self):
        """按 TF 可用性置灰深度特征项（启动时 TF 可能在后台探测，尚未就绪）。"""
        for i, (label, key, need_tf) in enumerate(FEATURE_MODES):
            if not need_tf:
                continue
            item = self.feature_combo.model().item(i)
            item.setEnabled(bool(deps.HAS_TF))
            item.setText(label if deps.HAS_TF else f"{label}（需 TF 扩展）")

    def refresh_dep_gating(self):
        """重型依赖后台探测完成 → 重新放开/置灰相关功能项。"""
        self._apply_feature_gating()

    def _pick_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择聚类文件夹")
        if folder:
            self.folder_edit.setText(folder)

    def _on_drop_folder(self, paths):
        """拖入文件夹/文件：目录直接选用，文件取所在目录。"""
        for p in paths:
            if os.path.isdir(p):
                self.folder_edit.setText(p)
                break
            if os.path.isfile(p):
                self.folder_edit.setText(os.path.dirname(p))
                break

    def _on_feature_changed(self, index):
        key = self.feature_combo.itemData(index)
        need_tf = dict((k, tf) for _, k, tf in FEATURE_MODES)[key]
        if need_tf and not deps.HAS_TF:
            self.status_label.setText("该特征需要 TensorFlow，未检测到，功能将不可用。")

    def _on_alg_changed(self, index):
        # 链接方式仅对层次聚类有意义
        is_agglomerative = self.alg_combo.itemData(index) == "Agglomerative"
        self.linkage_combo.setEnabled(is_agglomerative)

    def _start_cluster(self):
        if self._thread and self._thread.isRunning():
            return
        folder = self.folder_edit.text().strip()
        if not folder:
            Toast.popup(self, "请先选择聚类文件夹", "warning")
            return
        if not os.path.isdir(folder):
            QMessageBox.warning(self, "提示", f"文件夹不存在：\n{folder}")
            return

        feature_type = self.feature_combo.currentData()
        algorithm = self.alg_combo.currentData()
        media_type = self.media_combo.currentData()
        if feature_type != 'phash' and not deps.HAS_TF:
            QMessageBox.warning(self, "提示", "所选特征需要 TensorFlow，当前环境未安装。")
            return

        self.tree.clear()
        self._clusters = None
        self.btn_export.setEnabled(False)
        self.btn_recommend.setEnabled(False)
        # 特征提取可能很久：结果区保持空状态并切到加载形态，
        # 避免只露出一棵空树、看起来像没反应
        self._empty.set_loading(
            True, "正在聚类，请稍候",
            "正在提取特征并分组，完成后这里会按组显示相似文件。")
        self._show_empty(True)

        self._thread = ClusterWorkerThread(
            self._extractor, folder,
            feature_type=feature_type,
            algorithm=algorithm,
            eps=self.eps_spin.value(),
            min_samples=self.min_samples_spin.value(),
            linkage=self.linkage_combo.currentData(),
            # 视频解码比图片重，线程数压到 4；图片沿用原配置
            max_workers=(min(4, int(self._cfg.get("DEFAULT_THREADS", 16) // 2) or 1)
                         if media_type != 'image'
                         else int(self._cfg.get("DEFAULT_THREADS", 16) // 2) or 1),
            media_type=media_type,
            parent=self,
        )
        t = self._thread
        t.signals.progress.connect(self._on_cluster_progress)
        t.signals.status.connect(self.status_label.setText)
        t.signals.finished.connect(self._on_cluster_finished)
        t.signals.failed.connect(self._on_cluster_failed)
        t.finished.connect(t.deleteLater)

        self._set_cluster_running(True)
        self.progress.set_value(0)
        t.start()

    def _on_cluster_progress(self, pct):
        self.progress.set_value(pct)

    def _on_cluster_finished(self, sorted_clusters, noise, total_valid, features):
        # 线程已结束：置空引用（finished.connect(deleteLater) 已删 C++ 对象，
        # 不置 None 则再点"开始聚类"时 isRunning() 对悬挂引用抛 RuntimeError）
        self._thread = None
        self._set_cluster_running(False)
        self.progress.set_value(100)
        self._empty.set_loading(False)

        # 组装展示 + 导出字典
        cluster_dict = {}
        for label, paths in sorted_clusters:
            group_name = f"组 {label + 1}"
            cluster_dict[group_name] = list(paths)
            top = QTreeWidgetItem([f"{group_name}（{len(paths)} 个文件）", "", ""])
            for p in paths:
                size = self._safe_size(p)
                child = QTreeWidgetItem(
                    [os.path.basename(p), p, format_file_size(size)])
                child.setData(0, Qt.ItemDataRole.UserRole, p)
                child.setToolTip(0, p)
                top.addChild(child)
            self.tree.addTopLevelItem(top)
            top.setExpanded(True)   # 必须在插入视图后设置，否则不生效
        self._clusters = cluster_dict
        # 有结果才让结果树让位；空结果回到引导空态（不残留一块空树）
        self._show_empty(not bool(cluster_dict))

        parts = [f"聚类完成：{len(cluster_dict)} 组 · 噪声 {noise} · 有效 {total_valid} 个"]
        if total_valid:
            ratio = total_valid - noise
            parts.append(f"聚类覆盖率 {ratio}/{total_valid}")
        self.status_label.setText(" · ".join(parts))
        self.btn_export.setEnabled(bool(cluster_dict))

        # K-distance 参数推荐（复用本次特征，无需重复提取）
        try:
            rec = None
            if features is not None and len(features) >= 2:
                from core.clustering import ClusterEngine
                rec = ClusterEngine(self._extractor).recommend_params(features)
            if rec:
                eps, min_samples, avg_dist = rec
                self.eps_spin.setValue(max(0.05, min(2.0, eps)))
                self.min_samples_spin.setValue(int(min_samples))
                self.btn_recommend.setEnabled(True)
                self.status_label.setText(
                    self.status_label.text() +
                    f" · 已按 K-distance 推荐 eps={eps} min_samples={min_samples}")
        except Exception as e:
            logger.warning(f"参数推荐失败：{e}")

    def _on_cluster_failed(self, msg):
        self._thread = None
        self._set_cluster_running(False)
        self.status_label.setText(msg)
        self._empty.set_loading(False)
        self._show_empty(True)
        if msg != "已取消":
            QMessageBox.warning(self, "聚类失败", msg)

    def shutdown(self):
        """退出/销毁前停掉聚类线程（幂等，aboutToQuit/destroyed 可重复触发）。"""
        try:
            if self._thread is not None:
                try:
                    is_running = self._thread.isRunning()
                except RuntimeError:
                    # deleteLater 已删 C++ 对象，属性仍悬挂 视为已停
                    is_running = False
                if is_running:
                    self._thread.stop()
                    # 视频抽帧（3 次 seek + 解码）比图片慢，等待上限放宽到 10s；
                    # 线程仍在运行时被销毁会触发原生崩溃。
                    if not self._thread.wait(10000):
                        logger.warning("聚类线程未能及时退出")
                self._thread = None
        except Exception as e:
            logger.warning("停止聚类线程异常：%s", e)

    def _set_cluster_running(self, running: bool):
        self.btn_start.setEnabled(not running)
        self.btn_stop.setEnabled(running)
        self.btn_folder.setEnabled(not running)
        self.folder_edit.setEnabled(not running)
        self.media_combo.setEnabled(not running)   # 运行中不允许切换对象类型

    def _stop_cluster(self):
        if self._thread is not None:
            self._thread.stop()
            self.btn_stop.setEnabled(False)
            self.status_label.setText("正在停止…")

    def _apply_recommended(self):
        """无特征时的兜底：用上一轮推荐值（已在 finished 中回填），仅提示。"""
        self.status_label.setText(
            f"推荐参数已生效：eps={self.eps_spin.value()} min_samples={self.min_samples_spin.value()}")

    @staticmethod
    def _safe_size(path):
        try:
            return os.path.getsize(path)
        except Exception:
            return 0

    def _export_cluster(self):
        if not self._clusters:
            return
        default = os.path.join(os.path.expanduser("~"), "聚类结果.txt")
        path, selected = QFileDialog.getSaveFileName(
            self, "导出聚类结果", default,
            "纯文本 (*.txt);;JSON (*.json);;CSV (*.csv)")
        if not path:
            return
        fmt = "txt"
        if "(*.json)" in selected:
            fmt = "json"
        elif "(*.csv)" in selected:
            fmt = "csv"
        ok = export_result(self._clusters, path, fmt)
        if ok:
            Toast.popup(self, f"已导出 {len(self._clusters)} 个聚类组（{os.path.basename(path)}）",
                        "success")
        else:
            QMessageBox.warning(self, "导出失败", "导出过程中发生错误。")

    # ------------------------------------------------------------- 结果右键菜单

    def _on_tree_menu(self, pos):
        item = self.tree.itemAt(pos)
        if item is None or item.parent() is None:   # 仅文件行
            return
        path = item.data(0, Qt.ItemDataRole.UserRole)
        if not path:
            return
        menu = QMenu(self)
        act_open = menu.addAction("打开所在文件夹")
        act_media = menu.addAction("查看媒体详情")
        act_copy = menu.addAction("复制路径")
        act = menu.exec(self.tree.viewport().mapToGlobal(pos))
        if act is act_open:
            self._open_in_explorer(path)
        elif act is act_media:
            MediaDetailDialog.show_for(self, path)
        elif act is act_copy:
            from PyQt6.QtWidgets import QApplication
            QApplication.clipboard().setText(path)

    @staticmethod
    def _open_in_explorer(path):
        try:
            if os.name == "nt":
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            else:
                subprocess.Popen(["xdg-open", os.path.dirname(path)])
        except Exception as e:
            logger.warning(f"打开所在文件夹失败：{e}")

    # ------------------------------------------------------------- 媒体详情动作

    def _add_media_files(self):
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择媒体文件", "",
            "媒体文件 (*.mp4 *.avi *.mkv *.mov *.flv *.wmv *.ts *.mp3 *.flac *.wav *.aac *.jpg *.jpeg *.png *.bmp *.gif *.heic);;所有文件 (*.*)")
        existing = {self.media_list.item(i).text() for i in range(self.media_list.count())}
        for f in files:
            if f not in existing:
                self.media_list.addItem(f)
        self._update_media_empty()

    def _remove_media_files(self):
        for item in self.media_list.selectedItems():
            self.media_list.takeItem(self.media_list.row(item))
        self._update_media_empty()

    def _update_media_empty(self):
        """列表为空时把引导文案铺满视口，有内容时隐藏。"""
        empty = self.media_list.count() == 0
        if empty:
            self._media_empty.setGeometry(self.media_list.viewport().rect())
        self._media_empty.setVisible(empty)

    def eventFilter(self, obj, event):
        if obj is self.media_list.viewport() and event.type() == QEvent.Type.Resize:
            self._update_media_empty()
        return super().eventFilter(obj, event)

    def _view_media_detail(self):
        items = self.media_list.selectedItems()
        if not items:
            Toast.popup(self, "请先选择要查看的媒体文件", "info")
            return
        MediaDetailDialog.show_for(self, items[0].text())

    def page_activated(self):
        """切到本页时刷新（无特殊需求，保持接口一致）。"""
        pass
