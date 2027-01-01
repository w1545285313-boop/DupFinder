# -*- coding: utf-8 -*-
"""扫描与查重页：文件夹选择 + 模式选择 + 扫描控制 + 渐变进度 + 结果树。

线程模型：ScanWorkerThread(QThread) 跑 core.scanner，信号桥接回 UI；
缩略图：ThumbManager(QThread) 异步生成，主线程转 QPixmap；
结果操作：全选/反选/选择策略/删除到回收站(可撤销)/移动/导出/搜索/排序/悬浮预览。
"""
import logging
import os
import shutil
import time

from PyQt6.QtCore import Qt, QThread, QTimer, QEvent, QPoint, QSize, pyqtSignal
from PyQt6.QtGui import QCursor, QShortcut, QKeySequence, QAction
from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QListWidget, QComboBox, QSpinBox, QCheckBox, QFileDialog, QMessageBox,
    QFrame, QSplitter, QLineEdit, QDialog, QMenu, QToolButton, QSizePolicy,
    QGraphicsOpacityEffect,
)

from core import config, deps
from core.sysinfo import detect_optimal_threads
from core.fileutils import (
    DEFAULT_THREADS, MAX_THREADS, format_file_size, get_file_size_safe,
)
from core.history import save_scan_history, load_scan_history
from core.models import ScanSettings
from core.recycle import move_to_recycle, restore_from_recycle_bin, permanent_delete
from core.cache_db import get_setting, set_setting
from core.export import export_result
from core.selection import total_size
from workers.scan_worker import ScanWorkerThread
from workers.thumb_worker import ThumbManager
from .result_tree import ResultTree
from ..widgets.gradient_progressbar import GradientProgressBar
from ..widgets.preview_popup import PreviewPopup
from ..widgets.preview_panel import PreviewPanel, LargePreviewDialog
from ..widgets.media_compare import MediaCompareDialog
from ..widgets.property_panel import PropertyPanel
from ..widgets.stat_chip import StatChip
from ..icons import bind_icon, icon as _icon
from ..widgets.spinner import Spinner
from ..widgets.collapsible import CollapsibleSection
from ..icons import icon
from .. import motion
from ..widgets.toast import Toast
from ..widgets.drop_support import DropPathsMixin
from ..dialogs.selection_dialog import SelectionDialog
from ..dialogs.unreadable_dialog import UnreadableDialog
from ..utils import load_thumb_qimage

logger = logging.getLogger("dupfinder")

# 查重模式（label, key, 类别）——对照 44.py 全量补齐（引擎均已实现，仅 UI 暴露）
# 深度特征 image_deep 依赖 TF，缺 TF 时引擎返回 None（文件标记为不可读，不崩溃）。
MODES = [
    ("图片 MD5（精确）", "image_md5"),
    ("图片 AHash（平均哈希）", "image_hash"),
    ("图片 pHash（感知哈希）", "image_phash"),
    ("图片 dHash（差异哈希）", "image_dhash"),
    ("图片 颜色直方图", "image_hist"),
    ("图片 结构感知指纹 (SSIM)", "image_ssim"),
    ("图片 大小", "image_size"),
    ("图片 ORB 特征点", "image_orb"),
    ("图片 SIFT 特征点", "image_sift"),
    ("图片 深度特征（需 TF 扩展）", "image_deep"),
    ("视频 MD5（精确）", "video_md5"),
    ("视频 pHash（中间帧）", "video_phash"),
    ("视频 固定间隔指纹", "video_fixed_interval"),
    ("视频 模糊哈希", "video_fuzzy"),
    ("视频 时长", "only_time"),
    ("视频 大小", "video_size"),
    ("视频 大小+时长", "size+time"),
    ("视频 总帧数", "total_frames"),
    ("视频 四元组(时长/宽/高/帧率)", "four_tuple"),
    ("视频 关键帧序列", "key_sequence"),
    ("视频 指纹", "video_fingerprint"),
    ("视频 关键帧(单帧)", "keyframe"),
    ("视频 多帧指纹", "video_multi_frame"),
    ("视频 音视频融合", "av_fusion"),
    ("视频 三重差分", "video_triple_diff"),
    ("视频 音频指纹", "video_audio_fp"),
    ("视频 签名", "video_signature"),
    ("音频 时长", "audio_time"),
    ("音频 指纹", "audio_fingerprint"),
]


class ScanPage(DropPathsMixin, QWidget):
    # 内容区有/无结果：供主窗口做"内容就位 → 侧栏让位"的自适应收窄
    content_changed = pyqtSignal(bool)

    def __init__(self, extractor, app_cfg=None, parent=None):
        super().__init__(parent)
        self._extractor = extractor
        self._cfg = app_cfg or config.load()
        self._thread = None
        self._undo_stack = []
        self._scan_summary = ""
        self._stats_scan = None   # 扫描统计快照（_refresh_stats 用），None 表示无已完成的扫描
        self._unreadable_items = []   # [(path, reason)]，供"不可读文件"详情对话框
        self._hovered_path = None
        # 折叠分组与摘要条状态（_build_ui 后填充）
        self._fold_sections = {}
        self._manual_folds = set()
        self._fold_state_applied = False
        # 可释放空间数字滚动（count-up）
        self._countup_anim = None
        self._countup_value = None

        # 扫描中按钮动画：✓ 开始扫描按钮上的旋转指示器（进度条之外的补充可视化）
        self._scan_frames = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
        self._scan_frame_i = 0
        self._scan_timer = QTimer(self)
        self._scan_timer.setInterval(120)
        self._scan_timer.timeout.connect(self._on_scan_anim_tick)

        self._build_ui()
        # 属性面板显隐联动需在左右两个面板都建好后安装：事件过滤器里会访问
        # _result_wrap 等字段，过早安装会在构建期收到 polish 事件时抛异常而崩溃。
        self.property_panel.installEventFilter(self)
        # 启动即显示属性面板占位：配置分组收起后左侧底部不会留一片空白，
        # 选中结果文件后直接换成真实属性（面板高度由 stretch 联动撑满）
        self.property_panel.set_placeholder(
            "选中结果中的文件查看详细属性\n"
            "分辨率 · 编码 · 比特率 · EXIF 拍摄信息")
        self._set_result_actions(False)
        # 应用鼠标手势自定义（左/右单击与双击动作）
        self.result_tree.set_mouse_actions(self._cfg.get("MOUSE_ACTIONS", {}))
        self.install_drop(self._on_drop_folders, "松开即可添加要扫描的文件夹")
        self._bind_fixed_shortcuts()

        # 异步缩略图（供右侧预览区使用）
        self.thumb_manager = ThumbManager(self._thumb_generator, parent=self)
        # 退出前必须停掉扫描线程与缩略图线程，否则 QThread 仍在运行时被销毁会原生崩溃
        # （0xC0000409）。destroyed 在解释器关闭时不可靠，额外挂 aboutToQuit。
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)
        self.destroyed.connect(self.shutdown)

        # 悬浮预览
        self._preview_popup = PreviewPopup(self)
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(350)
        self._preview_timer.timeout.connect(self._show_preview)
        self.result_tree.viewport().setMouseTracking(True)
        self.result_tree.setMouseTracking(True)
        self.result_tree.itemEntered.connect(self._on_tree_hover)
        self.result_tree.viewport().installEventFilter(self)
        # 右键菜单删除请求（路径列表 + 方式 recycle/permanent）→ 回收站删除/永久删除 + 撤销记账
        self.result_tree.delete_requested.connect(self._delete_files)

        # 右侧预览区交互：悬停放大 / 离开收起 / 双击放大预览（大图内可前后切换）
        self.preview_panel.set_image_callbacks(
            on_hover=self._on_img_hover,
            on_leave=self._on_img_leave,
            on_click=self._open_large_preview)
        # 预览区按视口惰性建块：滚到可见时才建单元格，这里注入补请求回调
        self.preview_panel.set_thumb_request(self.thumb_manager.request)

        # 双栏挂钩：左右滚动联动
        self._syncing_scroll = False
        self.result_tree.verticalScrollBar().valueChanged.connect(self._on_result_scroll)
        self.preview_panel.verticalScrollBar().valueChanged.connect(self._on_preview_scroll)

        # 键盘快捷键（编辑/选择 + 结果操作），键位来自 config.SHORTCUTS，设置页可自定义
        self._shortcuts = []
        self.refresh_shortcuts(config.load().get("SHORTCUTS", {}))

    # ------------------------------------------------------------- UI

    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)

        title = QLabel("扫描与查重")
        title.setProperty("role", "title")
        lay.addWidget(title)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self._build_control_panel())
        splitter.addWidget(self._build_result_panel())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([360, 900])
        lay.addWidget(splitter, 1)

    def _build_control_panel(self) -> QWidget:
        panel = QFrame(objectName="Card")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)

        # ---- 配置摘要条：扫描开始后分组自动收起，这里一行摘要 + 重新配置 ----
        self._summary_bar = QWidget(objectName="SummaryBar")
        sb = QHBoxLayout(self._summary_bar)
        sb.setContentsMargins(10, 6, 8, 6)
        sb.setSpacing(6)
        self._summary_text = QLabel("")
        self._summary_text.setProperty("role", "caption")
        self._summary_text.setWordWrap(True)
        sb.addWidget(self._summary_text, 1)
        self._btn_reconfigure = QPushButton("重新配置")
        bind_icon(self._btn_reconfigure, "refresh")
        self._btn_reconfigure.clicked.connect(self._reconfigure)
        sb.addWidget(self._btn_reconfigure)
        self._summary_bar.setVisible(False)
        lay.addWidget(self._summary_bar)

        # ---- 文件夹 ----
        self.sec_folders = CollapsibleSection("扫描文件夹", "folder", summary="未添加")
        gl = self.sec_folders.content_layout()
        self.folder_list = QListWidget()
        self.folder_list.setMaximumHeight(140)
        gl.addWidget(self.folder_list)
        btn_row = QHBoxLayout()
        btn_add = QPushButton("添加文件夹")
        bind_icon(btn_add, "plus")
        btn_add.clicked.connect(self._add_folders)
        btn_del = QPushButton("移除")
        bind_icon(btn_del, "minus")
        btn_del.clicked.connect(self._remove_folder)
        btn_row.addWidget(btn_add)
        btn_row.addWidget(btn_del)
        gl.addLayout(btn_row)
        lay.addWidget(self.sec_folders)

        # ---- 模式 ----
        self.sec_mode = CollapsibleSection("查重模式", "search")
        self.mode_combo = QComboBox()
        for label, key in MODES:
            self.mode_combo.addItem(label, key)
        self.sec_mode.content_layout().addWidget(self.mode_combo)
        lay.addWidget(self.sec_mode)

        # ---- 选项（基础）----
        self.sec_options = CollapsibleSection("扫描选项", "sliders")
        ol = self.sec_options.content_layout()
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(QLabel("线程数:"))
        self.thread_spin = QSpinBox()
        self.thread_spin.setRange(1, MAX_THREADS)
        self.thread_spin.setValue(int(self._cfg.get("DEFAULT_THREADS", 16)))
        row.addWidget(self.thread_spin)
        row.addStretch(1)
        # 自动匹配硬件线程：勾选时按 CPU 核数回填线程数并写回配置；
        # 手动改线程数（勾选状态下）自动取消勾选并关闭自动匹配。
        self.auto_thread_check = QCheckBox("自动匹配硬件线程")
        self.auto_thread_check.setToolTip("勾选后按 CPU 核数自动设置最优线程数（核数×2，上限 32）")
        self._auto_tune_flag = True
        self.auto_thread_check.setChecked(bool(self._cfg.get("AUTO_TUNE_THREADS", True)))
        row.addWidget(self.auto_thread_check)
        ol.addLayout(row)
        self.auto_thread_check.stateChanged.connect(self._on_auto_thread_toggled)
        self.thread_spin.valueChanged.connect(self._on_thread_spin_changed)
        lay.addWidget(self.sec_options)

        # ---- 高级选项（默认收起，避免常规使用被技术项淹没）----
        self.sec_advanced = CollapsibleSection("高级选项", "spark", collapsed=True, summary="默认")
        al = self.sec_advanced.content_layout()
        self.ahash_check = QCheckBox("AHash 内容预过滤（实验性）")
        # 默认关：实测占图片模式 67%~95% 的耗时，且在相似类模式（hist/phash/dHash/
        # ORB/SIFT/深度特征）会按错误口径把真重复提前剔掉，打开即可能漏判。
        self.ahash_check.setChecked(False)
        self.ahash_check.setToolTip(
            "仅在实测确认口径一致的模式上有效；其余模式打开后会漏判（真重复被提前过滤）。"
            "当前版本默认不启用，源码白名单 scanner.AHASH_PREFILTER_MODES 为空。")
        self.ahash_check.stateChanged.connect(self._update_section_summaries)
        al.addWidget(self.ahash_check)
        self.incr_check = QCheckBox("增量扫描（缓存复用）")
        self.incr_check.setChecked(True)
        self.incr_check.stateChanged.connect(self._update_section_summaries)
        al.addWidget(self.incr_check)
        lay.addWidget(self.sec_advanced)

        # 折叠状态：用户点击 → 记为手动并持久化；程序化自动收起不污染手动状态
        self._fold_sections = {
            "folders": self.sec_folders,
            "mode": self.sec_mode,
            "options": self.sec_options,
            "advanced": self.sec_advanced,
        }
        for key, sec in self._fold_sections.items():
            sec.toggled.connect(lambda collapsed, k=key: self._on_section_toggled(k, collapsed))
        # 摘要联动放在所有控件就绪之后再连接，避免构建期信号访问未创建的控件
        self.mode_combo.currentIndexChanged.connect(self._update_section_summaries)
        self._update_section_summaries()

        # ---- 扫描控制 ----
        self.btn_scan = QPushButton("开始扫描")
        bind_icon(self.btn_scan, "play")
        self.btn_scan.setProperty("role", "primary")
        self.btn_scan.clicked.connect(self._start_scan)
        lay.addWidget(self.btn_scan)

        ctrl_row = QHBoxLayout()
        self.btn_pause = QPushButton("暂停")
        bind_icon(self.btn_pause, "pause")
        self.btn_pause.clicked.connect(self._toggle_pause)
        self.btn_pause.setEnabled(False)
        self.btn_stop = QPushButton("停止")
        bind_icon(self.btn_stop, "stop")
        self.btn_stop.clicked.connect(self._stop_scan)
        self.btn_stop.setEnabled(False)
        ctrl_row.addWidget(self.btn_pause)
        ctrl_row.addWidget(self.btn_stop)
        lay.addLayout(ctrl_row)

        # ---- 进度 ----
        self.progress = GradientProgressBar(style="rich")
        lay.addWidget(self.progress)
        self.status_label = QLabel("就绪")
        self.status_label.setProperty("role", "caption")
        lay.addWidget(self.status_label)
        self.file_label = QLabel("")
        self.file_label.setProperty("role", "caption")
        self.file_label.setWordWrap(True)
        lay.addWidget(self.file_label)
        # 统计区：图标 + 文本的紧凑项（替代 emoji 前缀，字形与宽度更稳定）
        self.stats_box = QWidget()
        sb = QVBoxLayout(self.stats_box)
        sb.setContentsMargins(0, 2, 0, 0)
        sb.setSpacing(4)
        self._stat_row1 = QHBoxLayout()
        self._stat_row1.setContentsMargins(0, 0, 0, 0)
        self._stat_row1.setSpacing(12)
        self.stat_folders = StatChip("folder")
        self.stat_files = StatChip("file")
        self._stat_row1.addWidget(self.stat_folders)
        self._stat_row1.addWidget(self.stat_files)
        self._stat_row1.addStretch(1)
        sb.addLayout(self._stat_row1)
        self._stat_row2 = QHBoxLayout()
        self._stat_row2.setContentsMargins(0, 0, 0, 0)
        self._stat_row2.setSpacing(12)
        self.stat_groups = StatChip("repeat")
        self.stat_release = StatChip("recycle")
        self.stat_release.set_tooltip("删除当前勾选的重复文件后可释放的空间")
        self._stat_row2.addWidget(self.stat_groups)
        self._stat_row2.addWidget(self.stat_release)
        self._stat_row2.addStretch(1)
        sb.addLayout(self._stat_row2)
        self._stat_row3 = QHBoxLayout()
        self._stat_row3.setContentsMargins(0, 0, 0, 0)
        self._stat_row3.setSpacing(12)
        self.stat_unreadable = StatChip("warning", tone="warning")
        self.stat_unreadable.set_clickable(True)
        self.stat_unreadable.set_tooltip(
            "查看不可读文件：未能提取特征的文件，未参与查重与对比")
        self.stat_unreadable.clicked.connect(self._show_unreadable_files)
        self.stat_filtered = StatChip("filter")
        self._stat_row3.addWidget(self.stat_unreadable)
        self._stat_row3.addWidget(self.stat_filtered)
        self._stat_row3.addStretch(1)
        sb.addLayout(self._stat_row3)
        self.stats_box.setVisible(False)
        lay.addWidget(self.stats_box)

        # 占位弹簧：属性面板可见时让位给它（配置分组收起后不留大片空白）
        self._side_layout = lay
        self._side_stretch_idx = lay.count()
        lay.addStretch(1)
        # 文件属性详情面板：钉在面板底部；有选中结果时向上占满配置分组收起后空出的区域
        self.property_panel = PropertyPanel()
        self._prop_idx = lay.count()
        lay.addWidget(self.property_panel, 0)
        self._sync_side_stretch()

        # 属性提取防抖：快速连续选中只计算最后一次
        self._prop_timer = QTimer(self)
        self._prop_timer.setSingleShot(True)
        self._prop_timer.setInterval(250)
        self._prop_timer.timeout.connect(self._on_prop_timer)
        return panel

    def _build_result_panel(self) -> QWidget:
        wrap = QWidget()
        self._result_wrap = wrap  # 供 eventFilter 重定位悬浮按钮
        lay = QVBoxLayout(wrap)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        self.result_tree = ResultTree()
        # 勾选变化 → 刷新状态栏与工具栏按钮上的勾选数字
        self.result_tree.checksChanged.connect(self._refresh_result_status)
        # 选中变化 → 防抖后展示文件属性详情
        self.result_tree.itemSelectionChanged.connect(self._on_tree_selection_changed)
        # 鼠标手势"对比元数据" → 弹窗（携带所在组文件）
        self.result_tree.compare_meta_requested.connect(self._on_compare_metadata)
        self.preview_panel = PreviewPanel()

        # 空状态：无结果时占满结果区（拖放引导 + 两个入口）
        self._empty_state = self._build_empty_state()
        lay.addWidget(self._empty_state, 1)

        # ---- 结果工具栏（两行：动作 / 排序与搜索）----
        # 原来 15 个控件挤一行，sizeHint 约 1080px；而结果区在 1400 窗口下只有约 900，
        # 按钮会被压到 sizeHint 以下导致文字被省略号截断（"选择策…"）。分两行后
        # 动作排一行、筛选排一行，各自的横向预算都够，窄窗口也不会互相抢位。
        bar = QFrame(objectName="Card")
        bar_lay = QVBoxLayout(bar)
        bar_lay.setContentsMargins(10, 8, 10, 8)
        bar_lay.setSpacing(6)
        bl = QHBoxLayout()
        bl.setSpacing(6)

        self.btn_select_all = QPushButton("全选")
        bind_icon(self.btn_select_all, "ok")
        self.btn_select_all.clicked.connect(lambda: (
            self.result_tree.select_all_files(), self._refresh_result_status()))
        self.btn_invert = QPushButton("反选")
        bind_icon(self.btn_invert, "repeat")
        self.btn_invert.clicked.connect(lambda: (
            self.result_tree.invert_checks(), self._refresh_result_status()))
        self.btn_strategy = QPushButton("策略")
        bind_icon(self.btn_strategy, "filter")
        self.btn_strategy.setToolTip(
            "自动勾选：每组保留最新 / 最旧 / 最大 / 最小，其余标记为待删除")
        self.btn_strategy.clicked.connect(self._apply_strategy)
        self.btn_delete = QPushButton("删除")
        bind_icon(self.btn_delete, "trash")
        self.btn_delete.setProperty("role", "danger")
        self.btn_delete.clicked.connect(self._delete_checked)
        self.btn_undo = QPushButton("撤销")
        bind_icon(self.btn_undo, "undo")
        self.btn_undo.clicked.connect(self._undo_last)
        self.btn_move = QPushButton("移动")
        bind_icon(self.btn_move, "move")
        self.btn_move.clicked.connect(self._move_checked)
        self.btn_export = QPushButton("导出")
        bind_icon(self.btn_export, "export")
        self.btn_export.clicked.connect(self._export_result)
        for b in (self.btn_select_all, self.btn_invert, self.btn_strategy,
                  self.btn_delete, self.btn_undo, self.btn_move, self.btn_export):
            bl.addWidget(b)
        # 工具栏按钮原始文本（刷新时动态拼接当前勾选文件数）
        self._btn_base = {
            self.btn_select_all: "全选",
            self.btn_invert: "反选",
            self.btn_strategy: "策略",
            self.btn_delete: "删除",
            self.btn_move: "移动",
        }
        # 原右键菜单选项移入“更多”菜单（见下方），这里不再单独建第二行工具栏

        bl.addStretch(1)
        self.btn_more = QToolButton()
        self.btn_more.setText("更多")
        self.btn_more.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        bind_icon(self.btn_more, "more")
        self.btn_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.btn_more.setObjectName("MoreActions")
        bl.addWidget(self.btn_more)
        bar_lay.addLayout(bl)

        # 第二行：排序 + 搜索（搜索拉伸占满剩余宽度，窄窗口优先压缩搜索而不是动作按钮）
        row2 = QHBoxLayout()
        row2.setSpacing(6)
        self.sort_combo = QComboBox()
        self.sort_combo.addItem("排序：默认", "default")
        self.sort_combo.addItem("按文件名", "name")
        self.sort_combo.addItem("按大小", "size")
        self.sort_combo.addItem("按相似度", "sim")
        self.sort_combo.setFixedWidth(120)
        self.sort_combo.setToolTip("只改变展示顺序，不影响勾选结果")
        self.sort_combo.currentIndexChanged.connect(self._on_sort_changed)
        row2.addWidget(self.sort_combo)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索文件名 / 路径")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMinimumWidth(140)
        self.search_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.search_edit.textChanged.connect(self._on_filter_changed)
        row2.addWidget(self.search_edit, 1)
        bar_lay.addLayout(row2)

        # 次要动作收进“更多”菜单：原来两行工具栏 15 个按钮，信息密度过高；
        # 主操作（全选/反选/策略/删除/撤销/移动）留在行内，其余按使用频率排序进菜单。
        menu = QMenu(self.btn_more)
        for text, slot, icon_name in (
            ("勾选选中", self.result_tree.check_selected, "ok"),
            ("取消勾选", self.result_tree.uncheck_selected, "close"),
            ("展开全部", self.result_tree.expandAll, "plus"),
            ("折叠全部", self.result_tree.collapseAll, "minus"),
            (None, None, None),
            ("复制路径", self.result_tree.copy_selected_paths, "file"),
            ("在资源管理器中显示", self.result_tree.show_selected_in_explorer, "folder"),
            ("打开文件", self.result_tree.open_selected_files, "play"),
            (None, None, None),
            ("对比元数据", lambda: self._on_compare_metadata(), "compare"),
            ("详细对比（MediaInfo）", self._on_media_info_compare, "info"),
            ("查看不可读文件", self._show_unreadable_files, "warning"),
        ):
            if text is None:
                menu.addSeparator()
                continue
            act = QAction(text, menu)
            # 记下图标名，切主题时 retint_tree() 能按新着色色重取（菜单项不在
            # findChildren(QWidget) 里，靠控件 actions() 反查）
            act.setProperty("dupIcon", icon_name)
            act.setIcon(_icon(icon_name))
            act.triggered.connect(lambda _checked=False, _s=slot: _s())
            menu.addAction(act)
            # 保留同名按钮对象：工具栏外的入口（快捷键/测试/内部调用）仍按属性访问
            if text == "展开全部":
                self.btn_expand_all = QPushButton(text)  # 兼容旧引用，不加入布局
                self.btn_expand_all.clicked.connect(self.result_tree.expandAll)
            elif text == "折叠全部":
                self.btn_collapse_all = QPushButton(text)
                self.btn_collapse_all.clicked.connect(self.result_tree.collapseAll)
            elif text == "复制路径":
                self.btn_copy_path = QPushButton(text)
                self.btn_copy_path.clicked.connect(self.result_tree.copy_selected_paths)
            elif text == "在资源管理器中显示":
                self.btn_explorer = QPushButton(text)
                self.btn_explorer.clicked.connect(self.result_tree.show_selected_in_explorer)
            elif text == "打开文件":
                self.btn_open = QPushButton(text)
                self.btn_open.clicked.connect(self.result_tree.open_selected_files)
            elif text == "对比元数据":
                self.btn_compare_meta = QPushButton(text)
                self.btn_compare_meta.clicked.connect(lambda _=False: self._on_compare_metadata())
            elif text == "勾选选中":
                self.btn_check_sel = QPushButton(text)
                self.btn_check_sel.clicked.connect(self.result_tree.check_selected)
            elif text == "取消勾选":
                self.btn_uncheck_sel = QPushButton(text)
                self.btn_uncheck_sel.clicked.connect(self.result_tree.uncheck_selected)
        self.btn_more.setMenu(menu)

        lay.addWidget(bar)
        # 次级按钮对象保留（不加入布局），供快捷键与内部逻辑访问
        self._secondary_buttons = (self.btn_expand_all, self.btn_collapse_all,
                                   self.btn_copy_path, self.btn_explorer, self.btn_open,
                                   self.btn_compare_meta, self.btn_check_sel,
                                   self.btn_uncheck_sel)

        # 左：结果树（内容）；右：预览区（每组图片），可拖动分割线调整
        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.result_tree)
        split.addWidget(self.preview_panel)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([700, 460])
        lay.addWidget(split, 1)
        self._result_split = split  # 悬浮按钮定位基准（结果区分栏区域）
        # 右侧预览标题高度对齐左树表头，消除两栏顶部恒定高度差
        self.preview_panel.align_head_height(self.result_tree.header().height())

        self.result_status = QLabel("")
        self.result_status.setProperty("role", "caption")
        self.result_status.setWordWrap(True)
        lay.addWidget(self.result_status)

        # 结果区控件集合：与空状态互斥显示
        self._result_widgets = [bar, split, self.result_status]
        self._set_empty_state(True)

        # 返回顶部悬浮按钮：覆盖在结果区分栏右下角，滚动超过阈值才显示。
        # 不放布局，用 move 手动定位（eventFilter 监听 wrap Resize 重定位）；
        # 尺寸用 setFixedSize 固定（手动 move 的控件几何由 sizeHint 决定，
        # QSS 的 min/max 宽高约束不作用于 move 定位的几何）。
        self._top_btn = QPushButton("", wrap)
        self._top_btn.setObjectName("BackToTop")
        bind_icon(self._top_btn, "arrow-up", color="#FFFFFF")
        self._top_btn.setIconSize(QSize(16, 16))
        self._top_btn.setProperty("role", "floattop")
        self._top_btn.setToolTip("返回顶部（半透明显示，悬停变实）")
        self._top_btn.setFixedSize(38, 38)
        # 常驻整体透明度：默认 0.58，悬停 0.92，尽量透出底下的文字/卡片。
        # 只有 38×38 的小按钮带 effect，开销可忽略。
        self._top_btn_eff = QGraphicsOpacityEffect(self._top_btn)
        self._top_btn_eff.setOpacity(0.58)
        self._top_btn.setGraphicsEffect(self._top_btn_eff)
        self._top_btn.setVisible(False)
        self._top_btn.clicked.connect(self._scroll_to_top)
        self._top_btn.raise_()
        self._top_btn.installEventFilter(self)
        wrap.installEventFilter(self)
        return wrap

    # --------------------------------------------------- 空状态 / 折叠 / 摘要

    def retint(self):
        """主题切换后重取空状态大图标（56px 位图里烘焙的是旧主题色）。"""
        icon_lbl = getattr(self, "_empty_icon", None)
        if icon_lbl is not None:
            icon_lbl.setPixmap(_icon("folder").pixmap(56, 56))

    def _build_empty_state(self) -> QWidget:
        """结果区空状态：日常是拖放引导 + 添加入口；扫描期间切换为加载动画。"""
        frame = QFrame(objectName="EmptyState")
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(24, 24, 24, 24)
        lay.setSpacing(10)
        lay.addStretch(1)

        # 图标与加载动画互斥（扫描中只转圈，不再显示"添加文件夹"）。
        # 用 SVG 位图而不是 emoji：emoji 走彩色 emoji 字体，大小/基线不受控。
        self._empty_icon = QLabel()
        self._empty_icon.setPixmap(_icon("folder").pixmap(56, 56))
        self._empty_icon.setProperty("role", "empty_icon")
        self._empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._empty_icon, 0, Qt.AlignmentFlag.AlignHCenter)
        self._empty_spinner = Spinner(44, 4)
        lay.addWidget(self._empty_spinner, 0, Qt.AlignmentFlag.AlignHCenter)

        self._empty_title = QLabel("把文件夹拖进来开始扫描")
        self._empty_title.setProperty("role", "empty_title")
        self._empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._empty_title)

        self._empty_hint = QLabel("支持整目录拖放，也可以点下面的按钮选择文件夹；"
                                  "扫描完成后这里会显示重复文件分组与预览。")
        self._empty_hint.setProperty("role", "caption")
        self._empty_hint.setWordWrap(True)
        self._empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._empty_hint)

        # 最近扫描过的文件夹：直接从历史里取，省掉"每次都要重新选目录"
        self._recent_wrap = QWidget()
        self._recent_lay = QHBoxLayout(self._recent_wrap)
        self._recent_lay.setContentsMargins(0, 4, 0, 0)
        self._recent_lay.setSpacing(6)
        self._recent_lay.addStretch(1)
        self._recent_wrap.setVisible(False)
        lay.addWidget(self._recent_wrap)

        self._empty_actions = QWidget()
        row = QHBoxLayout(self._empty_actions)
        row.setContentsMargins(0, 0, 0, 0)
        row.addStretch(1)
        btn_add = QPushButton("添加文件夹")
        bind_icon(btn_add, "plus")
        btn_add.setProperty("role", "primary")
        btn_add.clicked.connect(self._add_folders)
        btn_history = QPushButton("查看历史记录")
        bind_icon(btn_history, "history")
        btn_history.clicked.connect(self._open_history_page)
        row.addWidget(btn_add)
        row.addWidget(btn_history)
        row.addStretch(1)
        lay.addWidget(self._empty_actions)
        lay.addStretch(1)
        return frame

    def _set_empty_loading(self, loading: bool):
        """空状态在"引导"与"扫描中加载"两种形态间切换（互斥，无布局跳动）。"""
        self._empty_spinner.setVisible(loading)
        if loading:
            self._empty_spinner.start()
        else:
            self._empty_spinner.stop()
        self._empty_icon.setVisible(not loading)
        self._empty_actions.setVisible(not loading)
        self._recent_wrap.setVisible(not loading and self._recent_lay.count() > 1)
        if loading:
            self._empty_title.setText("正在扫描，请稍候")
            self._empty_hint.setText("正在遍历文件并比对重复内容，完成后这里会显示分组结果与预览。")
        else:
            self._empty_title.setText("把文件夹拖进来开始扫描")
            self._empty_hint.setText("支持整目录拖放，也可以点下面的按钮选择文件夹；"
                                     "扫描完成后这里会显示重复文件分组与预览。")

    def _on_filter_changed(self, text):
        """筛选：结果树与右侧预览区同步，保证左右两栏组数与顺序一致。"""
        self.result_tree.set_filter(text)
        self.preview_panel.set_filter(text)

    def _open_history_page(self):
        win = self.window()
        if hasattr(win, "set_current_page"):
            win.set_current_page("history")

    def _refresh_recent_folders(self):
        """空状态里的"最近文件夹"：取历史记录里出现过的目录，最多 3 个。"""
        if not hasattr(self, "_recent_lay"):
            return
        # 整块重建（两端弹簧也在内），避免重复调用后弹簧越叠越多
        while self._recent_lay.count():
            it = self._recent_lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
        seen = []
        try:
            for rec in load_scan_history()[:5]:
                for folder in (rec.get("folders") or []):
                    f = str(folder)
                    if os.path.isdir(f) and f not in seen:
                        seen.append(f)
                    if len(seen) >= 3:
                        break
                if len(seen) >= 3:
                    break
        except Exception as e:
            logger.warning("读取最近文件夹失败：%s", e)
        self._recent_lay.addStretch(1)
        if seen:
            label = QLabel("最近：")
            label.setProperty("role", "caption")
            self._recent_lay.addWidget(label)
            for f in seen:
                name = os.path.basename(f.rstrip("\\/")) or f
                btn = QPushButton(name)
                btn.setToolTip(f)
                btn.clicked.connect(lambda _=False, _f=f: self._use_recent_folder(_f))
                self._recent_lay.addWidget(btn)
            self._recent_lay.addStretch(1)
        self._recent_wrap.setVisible(bool(seen))

    def _use_recent_folder(self, folder):
        """点最近文件夹：填入左侧列表（去重）并提示。"""
        exist = [self.folder_list.item(i).text() for i in range(self.folder_list.count())]
        if folder not in exist:
            self.folder_list.addItem(folder)
        Toast(self, f"已填入：{os.path.basename(folder.rstrip(chr(92) + '/')) or folder}")

    # ---- 响应式工具栏：窄窗口把次要主操作让给“更多”菜单 ----
    _COMPACT_WIDTH = 1180

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_toolbar_compact()

    def _update_toolbar_compact(self):
        if not hasattr(self, "btn_more"):
            return
        narrow = self.width() < self._COMPACT_WIDTH
        if narrow == getattr(self, "_toolbar_compact", None):
            return
        self._toolbar_compact = narrow
        # 窄窗口保留"全选/反选/删除/撤销"，策略与移动收窄（两者在菜单里也有入口）
        self.btn_strategy.setVisible(not narrow)
        self.btn_move.setVisible(not narrow)
        self.search_edit.setFixedWidth(160 if narrow else 220)

    def _set_empty_state(self, show: bool):
        """空状态与结果区互斥：无结果时显示引导，有结果时恢复结果控件。"""
        if show:
            self._set_empty_loading(False)   # 回到引导形态，不残留加载动画
        self._empty_state.setVisible(show)
        for w in self._result_widgets:
            w.setVisible(not show)

    # ---------------- 折叠分组与配置摘要 ----------------

    def _on_section_toggled(self, key: str, collapsed: bool):
        """用户手动点击标题栏：记为手动（本次会话不再自动收起）并持久化。"""
        self._manual_folds.add(key)
        try:
            set_setting(f"scan.fold.{key}", bool(collapsed))
        except Exception as e:
            logger.warning("保存折叠状态失败：%s", e)

    def _apply_saved_folds(self):
        """首次进入本页时恢复上次的折叠状态（延迟执行，避开数据库初始化顺序）。"""
        if self._fold_state_applied:
            return
        self._fold_state_applied = True
        for key, sec in self._fold_sections.items():
            try:
                saved = get_setting(f"scan.fold.{key}", None)
            except Exception:
                saved = None
            if isinstance(saved, bool):
                sec.set_collapsed(saved, animate=False)

    def _update_section_summaries(self, *args):
        """折叠后标题栏右侧摘要：文件夹数 / 模式 / 线程 / 高级是否改动。"""
        if not getattr(self, "sec_folders", None):
            return
        count = self.folder_list.count()
        self.sec_folders.set_summary(f"{count} 个" if count else "未添加")
        self.sec_mode.set_summary(self._short_mode(self.mode_combo.currentText()))
        threads = self.thread_spin.value()
        auto = " · 自动" if self.auto_thread_check.isChecked() else ""
        self.sec_options.set_summary(f"{threads} 线程{auto}")
        custom = (not self.ahash_check.isChecked()) or (not self.incr_check.isChecked())
        self.sec_advanced.set_summary("已改动" if custom else "默认")

    @staticmethod
    def _short_mode(text: str, limit: int = 12) -> str:
        return text if len(text) <= limit else text[:limit] + "…"

    def _collapse_config_sections(self):
        """扫描开始：自动收起配置分组，只留执行区；用户手动展开过的分组不动。"""
        for key, sec in self._fold_sections.items():
            if key in self._manual_folds:
                continue
            sec.set_collapsed(True)

    def _show_summary_bar(self):
        folders = self.folder_list.count()
        mode = self._short_mode(self.mode_combo.currentText(), 8)
        threads = self.thread_spin.value()
        self._summary_text.setText(f"{folders} 个文件夹 · {mode} · {threads} 线程")
        self._summary_bar.setVisible(True)

    def _reconfigure(self):
        """摘要条"重新配置"：展开全部分组并隐藏摘要条，下次扫描重新自动收起。"""
        self._manual_folds.clear()
        for sec in self._fold_sections.values():
            sec.set_collapsed(False)
        self._summary_bar.setVisible(False)

    # ---------------- 可释放空间 count-up ----------------

    def _start_release_countup(self, total: int):
        self._stop_release_countup()
        self._countup_value = 0
        anim = motion.count_up(self, 0, int(total))
        anim.valueChanged.connect(lambda v: self._on_countup_tick(int(v)))
        anim.finished.connect(self._on_countup_done)
        self._countup_anim = anim
        anim.start()

    def _on_countup_tick(self, value: int):
        self._countup_value = value
        self._refresh_result_status()

    def _on_countup_done(self):
        self._countup_value = None
        self._countup_anim = None
        self._refresh_result_status()

    def _stop_release_countup(self):
        if getattr(self, "_countup_anim", None) is not None:
            self._countup_anim.stop()
            self._countup_anim.deleteLater()
        self._countup_anim = None
        self._countup_value = None

    # ------------------------------------------------------------- 动作

    def _add_folders(self):
        folder = QFileDialog.getExistingDirectory(self, "选择扫描文件夹")
        if folder:
            existing = {self.folder_list.item(i).text() for i in range(self.folder_list.count())}
            if folder not in existing:
                self.folder_list.addItem(folder)
        self._update_section_summaries()

    def _on_drop_folders(self, paths):
        """拖入文件夹/文件的回调：目录直接加入，文件取其所在目录，去重追加。"""
        existing = {self.folder_list.item(i).text() for i in range(self.folder_list.count())}
        added = 0
        for p in paths:
            if os.path.isdir(p):
                target = p
            elif os.path.isfile(p):
                target = os.path.dirname(p)
            else:
                continue
            if target and target not in existing:
                existing.add(target)
                self.folder_list.addItem(target)
                added += 1
        if added:
            Toast.popup(self, f"已添加 {added} 个文件夹", "success")
        elif paths:
            Toast.popup(self, "未添加：拖入项均已存在或不是有效路径", "info")
        self._update_section_summaries()

    def _remove_folder(self):
        for item in self.folder_list.selectedItems():
            self.folder_list.takeItem(self.folder_list.row(item))
        self._update_section_summaries()

    def _settings(self) -> ScanSettings:
        return ScanSettings(
            mode=self.mode_combo.currentData(),
            folders=tuple(self.folder_list.item(i).text() for i in range(self.folder_list.count())),
            thread_count=self.thread_spin.value(),
            use_ahash=self.ahash_check.isChecked(),
            use_incremental=self.incr_check.isChecked(),
        )

    # ------------------------------------------------------------- 自动线程

    def _on_auto_thread_toggled(self, state):
        """自动匹配开关：勾选 → 按 CPU 核数回填线程数并写回配置；取消 → 只关开关。

        stateChanged 在 PyQt6 中回调收到 int（0/2），需与 Checked(2) 比较。
        详见方法内注释（本机不能用 int(Qt.CheckState.Checked) 换算，会原生崩溃）。
        """
        self._auto_tune_flag = False
        try:
            # stateChanged 在 PyQt6 中回调收到 int（0/2）。注意不能用
            # int(Qt.CheckState.Checked) 换算：本机 PyQt6 在信号槽链中对
            # 作用域枚举取 int() 会原生崩溃（0xC0000409），直接用字面量 2。
            if int(state) == 2:  # Qt.CheckState.Checked
                tuned = detect_optimal_threads()
                self.thread_spin.setValue(tuned)
                self._cfg = config.update(AUTO_TUNE_THREADS=True, DEFAULT_THREADS=tuned)
            else:
                self._cfg = config.update(AUTO_TUNE_THREADS=False)
        finally:
            self._auto_tune_flag = True
        self._update_section_summaries()

    def _on_thread_spin_changed(self, value):
        """手动改线程数（勾选状态下）→ 取消自动匹配并写回 AUTO_TUNE_THREADS=False。"""
        if self._auto_tune_flag and self.auto_thread_check.isChecked():
            self.auto_thread_check.setChecked(False)
            self._cfg = config.update(AUTO_TUNE_THREADS=False)
        self._update_section_summaries()

    def _start_scan(self):
        if self._thread and self._thread.isRunning():
            return
        if self.folder_list.count() == 0:
            Toast.popup(self, "请先添加至少一个文件夹", "warning")
            return

        settings = self._settings()
        logger.info(f"开始扫描：{settings.folders} 模式={settings.mode} 线程={settings.thread_count}")

        # 主次分层：扫描开始 → 收起配置分组（用户手动展开过的保留），露出执行区与摘要条
        self._stop_release_countup()
        self._collapse_config_sections()
        self._show_summary_bar()

        self._thread = ScanWorkerThread(self._extractor, settings, parent=self)
        t = self._thread
        t.signals.status.connect(self.status_label.setText)
        t.signals.file_processed.connect(self._on_file)
        t.signals.progress.connect(self._on_progress)
        t.signals.stats.connect(self._on_scan_stats)
        t.signals.finished.connect(self._on_finished)
        t.finished.connect(t.deleteLater)

        self._set_scanning(True)
        self.progress.set_value(0)
        self.progress.set_right_text("")
        self.file_label.setText("")
        self._scan_t0 = None        # 首个进度信号到达时才开始算速率（排除收集/预过滤阶段）
        self._scan_rate = 0.0
        self._live_groups = 0
        self._stats_scan = None   # 新扫描开始：清空统计快照，统计区留白
        self._unreadable_items = []
        self.stats_box.setVisible(False)
        self.result_status.setText("扫描中…")
        # 扫描期间：内容区切加载动画；属性面板改为提示文案并顺势占满左侧空白
        self._set_empty_loading(True)
        self.property_panel.set_placeholder("扫描进行中…\n完成后选中结果文件即可查看详细属性")
        self._prop_timer.stop()
        t.start()

    def _on_file(self, folder_short, file_short):
        self.file_label.setText(f"{folder_short}\n{file_short}")

    def _on_progress(self, processed, total):
        self.progress.set_progress(processed, total)
        # ETA 放进进度条右侧（内嵌，18px 档），状态行只留计数，避免同一句话出现两次
        self.progress.set_right_text(self._eta_text(processed, total))
        self.status_label.setText(f"已处理 {processed}/{total} 个文件")

    def _eta_text(self, processed, total):
        """粗略剩余时间：只用"开始处理文件之后"的速率推算，避免把收集/预过滤算进去。

        少于 30 个文件或刚起步（<1.5s）不报，波动太大反而误导。
        """
        if processed < 30 or total <= processed:
            return ""
        now = time.time()
        if self._scan_t0 is None:
            self._scan_t0 = now
            return ""
        elapsed = now - self._scan_t0
        if elapsed < 1.5:
            return ""
        rate = processed / elapsed
        if rate <= 0:
            return ""
        remain = (total - processed) / rate
        if remain < 1:
            return "即将完成"
        if remain < 60:
            return f"约剩 {int(remain)} 秒"
        return f"约剩 {int(round(remain / 60))} 分钟"

    def _on_scan_stats(self, groups, extra, reclaim):
        """扫描中的实时重复统计：把"看不见的等待"变成"能看见的进展"。"""
        self._live_groups = groups
        if groups > 0:
            self._empty_hint.setText(
                f"已发现 {groups} 组重复 · {extra} 个冗余文件 · "
                f"约可释放 {format_file_size(reclaim)}")
        else:
            self._empty_hint.setText(
                "正在遍历文件并比对内容，暂未发现重复；结果会在完成后显示在这里。")

    # --------------------------------------------------------- 文件属性详情

    def _on_tree_selection_changed(self):
        """结果树选中变化：防抖后提取并展示选中文件的详细属性。"""
        if self._thread and self._thread.isRunning():
            return
        self._prop_timer.stop()
        self._prop_timer.start()

    def _on_prop_timer(self):
        """防抖到期：取首个选中的文件行，异步提取属性（过期结果自动丢弃）。"""
        paths = self.result_tree.selected_file_paths()
        if not paths:
            self.property_panel.set_placeholder(
                "选中结果中的文件查看详细属性\n"
                "分辨率 · 编码 · 比特率 · EXIF 拍摄信息")
            return
        self.property_panel.update_async(paths[0])

    def _toggle_pause(self):
        if self._thread is None:
            return
        if self._thread.is_paused:
            self._thread.resume()
            self.btn_pause.setText("暂停")
            bind_icon(self.btn_pause, "pause")
            self.progress.set_paused(False)
        else:
            self._thread.pause()
            self.btn_pause.setText("继续")
            bind_icon(self.btn_pause, "play")
            self.progress.set_paused(True)

    def _stop_scan(self):
        if self._thread is not None:
            self._thread.stop()
            self.btn_stop.setEnabled(False)
            self.status_label.setText("正在停止…")

    def shutdown(self):
        """退出/销毁前停掉后台线程：先停扫描线程（stop+wait），再停缩略图线程。

        幂等，可被 aboutToQuit / destroyed 重复触发。扫描线程在运行中被销毁会原生
        崩溃（QThread: Destroyed while thread is still running），必须 stop+wait。
        """
        try:
            if self._thread is not None:
                try:
                    is_running = self._thread.isRunning()
                except RuntimeError:
                    # _on_finished 后 deleteLater 已删 C++ 对象，Python 属性仍悬挂
                    # → 视为已停止，绝不能在此抛异常跳过缩略图线程停机（否则退出崩溃）
                    is_running = False
                if is_running:
                    self._thread.stop()
                    if not self._thread.wait(3000):
                        logger.warning("扫描线程未能及时退出")
                self._thread = None
        except Exception as e:
            logger.warning("停止扫描线程异常：%s", e)
        self.thumb_manager.shutdown()

    def _on_finished(self, result):
        # 线程已结束：置空引用。start_scan 里 finished.connect(deleteLater) 会删除
        # C++ 对象，若此处不置 None，shutdown() 里 isRunning() 将访问悬挂引用抛
        # RuntimeError，导致缩略图线程停机被跳过 → 退出时原生崩溃。
        self._thread = None
        self._set_scanning(False)
        elapsed = result.elapsed
        groups, files = self.result_tree.load_result(result)
        # 右侧预览区：跟组挂钩，按显示顺序铺每组图片。
        # 预览区按视口惰性建单元格并自行请求缩略图，无需在此一次性排队上千个解码任务。
        order = self.result_tree.preview_groups()
        self.preview_panel.load_groups(order)

        status = f"扫描完成：{result.total_files} 个文件 · 重复组 {groups} · 耗时 {elapsed:.1f}s"
        # 预过滤会压缩候选数：把"收集 → 候选"和缓存复用一并说清，避免用户以为文件丢了
        if getattr(result, "collected_files", 0) > result.total_files:
            status = (f"扫描完成：收集 {result.collected_files} 个 → 候选 {result.total_files} 个"
                      f" · 重复组 {groups} · 耗时 {elapsed:.1f}s")
        if getattr(result, "cached_files", 0):
            status += f" · 缓存复用 {result.cached_files}"
        if result.release_size:
            status += f" · 可释放 {format_file_size(result.release_size)}"
        if result.stopped:
            status = f"已停止（处理 {result.processed_files}/{result.total_files}）"
        if result.unreadable_files:
            status += f" · 不可读 {len(result.unreadable_files)} 个"
            details = getattr(result, "unreadable_details", {}) or {}
            self._unreadable_items = [
                (p, details.get(p, "原因未知")) for p in result.unreadable_files]
        self._scan_summary = status
        self.progress.set_value(100 if not result.stopped else self.progress.value)
        self.progress.set_right_text("")
        self.status_label.setText("就绪")

        # 主次分层：有结果 → 撤掉空状态引导，结果区整体淡入；可释放空间数字滚动
        self._set_empty_loading(False)
        self._set_empty_state(False)
        self.content_changed.emit(True)
        motion.fade_in(self._result_split)
        if not result.stopped and result.release_size:
            self._start_release_countup(result.release_size)

        # 统计区快照：静态项（文件夹/文件总数/不可读/过滤）存快照，动态项
        # （重复组数/可释放空间）由 _refresh_stats 实时联动（勾选/删除/撤销/移动即时更新）
        try:
            folder_count = len(self._settings().folders)
        except Exception:
            folder_count = 0
        self._stats_scan = {
            "folders": folder_count,
            "total": result.total_files,
            "unreadable": len(result.unreadable_files) if result.unreadable_files else 0,
            "filtered": result.filtered_files,
            "release": result.release_size,
        }

        # 写扫描历史
        try:
            record = {
                "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "folders": list(self._settings().folders),
                "folder_count": len(self._settings().folders),
                "file_count": result.total_files,
                "dup_groups": groups,
                "release_size": result.release_size,
                "mode": result.mode,
                "thread_count": self._settings().thread_count,
            }
            save_scan_history(record)
        except Exception as e:
            logger.warning(f"保存扫描历史失败：{e}")

        # 重新应用搜索过滤
        self._on_filter_changed(self.search_edit.text())
        self._set_result_actions(True)
        self._refresh_result_status()

    def _set_scanning(self, scanning: bool):
        self.btn_scan.setEnabled(not scanning)
        self.btn_pause.setEnabled(scanning)
        self.btn_stop.setEnabled(scanning)
        if scanning:
            # 扫描中：按钮文案改为"扫描中" + 旋转动画指示器（进度条的有效补充可视化）
            self._scan_frame_i = 0
            self.btn_scan.setText(f"扫描中 {self._scan_frames[0]}")
            bind_icon(self.btn_scan, "refresh")
            self._scan_timer.start()
        else:
            self._scan_timer.stop()
            self.btn_scan.setText("开始扫描")
            bind_icon(self.btn_scan, "play")
            self.btn_pause.setText("暂停")
            bind_icon(self.btn_pause, "pause")
            self.progress.set_paused(False)

    def _on_scan_anim_tick(self):
        """扫描中按钮旋转指示器帧动画。"""
        self._scan_frame_i = (self._scan_frame_i + 1) % len(self._scan_frames)
        self.btn_scan.setText(f"扫描中 {self._scan_frames[self._scan_frame_i]}")

    def _set_result_actions(self, enabled: bool):
        for b in (self.btn_select_all, self.btn_invert, self.btn_strategy,
                  self.btn_delete, self.btn_move, self.btn_export,
                  self.btn_check_sel, self.btn_uncheck_sel, self.btn_expand_all,
                  self.btn_collapse_all, self.btn_copy_path, self.btn_explorer, self.btn_open,
                  self.btn_compare_meta):
            b.setEnabled(enabled)
        self._update_undo_btn()

    def _update_undo_btn(self):
        self.btn_undo.setEnabled(bool(self._undo_stack) and not (self._thread and self._thread.isRunning()))

    # ------------------------------------------------------------- 缩略图

    def _thumb_generator(self, path):
        """后台线程回调：path → QImage（PIL/ffmpeg），失败返回 None。"""
        return load_thumb_qimage(path)

    # ------------------------------------------------------------- 悬浮预览

    def eventFilter(self, obj, event):
        if obj is getattr(self, "_top_btn", None):
            if event.type() == QEvent.Type.Enter:
                self._top_btn_eff.setOpacity(0.92)
            elif event.type() == QEvent.Type.Leave:
                self._top_btn_eff.setOpacity(0.58)
        if obj is self._result_wrap and event.type() == QEvent.Type.Resize:
            # 布局尺寸变化后重定位悬浮按钮（singleShot 确保 splitter geometry 已更新）
            QTimer.singleShot(0, self._position_top_btn)
            return super().eventFilter(obj, event)
        if obj is self.property_panel and event.type() in (QEvent.Type.Show,
                                                          QEvent.Type.Hide):
            # 属性面板显隐后重算左右伸缩分配（布局在下一拍才生效）
            QTimer.singleShot(0, self._sync_side_stretch)
            return super().eventFilter(obj, event)
        if obj is self.result_tree.viewport() and event.type() == QEvent.Type.Leave:
            self._preview_timer.stop()
            self._preview_popup.hide_preview()
        return super().eventFilter(obj, event)

    def _sync_side_stretch(self):
        """属性面板可见 → 由它吃满配置区收起后的空白；隐藏 → 空白交给弹簧。"""
        if not hasattr(self, "_side_layout"):
            return
        visible = self.property_panel.isVisible()
        self._side_layout.setStretch(self._side_stretch_idx, 0 if visible else 1)
        self._side_layout.setStretch(self._prop_idx, 1 if visible else 0)

    def _on_tree_hover(self, item, col):
        # 悬停整行任意列都触发预览（不再限定勾选/缩略图列）
        path = None
        if item is not None:
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data and data[0] == "file":
                path = data[1]
        self._hovered_path = path
        if path is None:
            self._preview_timer.stop()
            self._preview_popup.hide_preview()
        else:
            self._preview_timer.start()

    def _show_preview(self):
        if self._hovered_path:
            self._preview_popup.show_path(self._hovered_path, QCursor.pos())

    # ---- 右侧预览区图像交互 ----

    def _on_img_hover(self, path, pos):
        """悬停某张图片 → 放大悬浮预览。"""
        if path:
            self._preview_timer.stop()
            self._preview_popup.show_path(path, pos)

    def _on_img_leave(self, path):
        self._preview_timer.stop()
        self._preview_popup.hide_preview()

    def _open_large_preview(self, path):
        """双击预览图 → 打开大图预览；大图内支持前后切换（同一预览区全部图片）。"""
        if path:
            self._preview_popup.hide_now()   # 避免悬浮大图压在对话框上
            paths = self.preview_panel.ordered_paths()
            try:
                start = paths.index(path)
            except ValueError:
                start = 0
            dlg = LargePreviewDialog(paths or [path], start, self)
            try:
                motion.exec_fade(dlg)
            finally:
                dlg.deleteLater()

    # ---- 双栏滚动联动（直接按"顶部内容像素偏移"对等映射，组边界任意位置精确对齐） ----

    def _update_top_button(self, value):
        """滚动超过阈值才显示返回顶部悬浮按钮（滚动条 value 即顶部内容偏移）。"""
        if getattr(self, "_top_btn", None) is not None:
            self._top_btn.setVisible(value > 240)

    def _position_top_btn(self):
        """悬浮按钮定位到左树（结果树）右下角。

        不放右侧预览区：按钮会遮挡预览卡片，破坏左右两栏卡片对齐
        （用户反馈）。左树是行文本列表，遮住底部一行无碍。
        """
        b = self._top_btn
        if b is None:
            return
        w, h = self.result_tree.width(), self.result_tree.height()
        if w <= 0:
            return
        tl = self.result_tree.mapTo(self._result_wrap, QPoint(0, 0))
        b.move(tl.x() + w - b.width() - 10, tl.y() + h - b.height() - 10)

    def _scroll_to_top(self):
        """点击返回顶部：左右两栏滚动同步回到顶部。"""
        self.result_tree.verticalScrollBar().setValue(0)
        self.preview_panel.verticalScrollBar().setValue(0)

    def _sync_to(self, src_sb, tgt_sb):
        if self._syncing_scroll:
            return
        if src_sb.maximum() <= 0:
            return
        self._syncing_scroll = True
        try:
            # 直接按"顶部内容像素偏移"映射：两侧内容同为 N×168px 网格，scrollbar value 即
            # 顶部内容偏移，直接对等赋值可让组边界在任意位置精确对齐，不受两侧 viewport/maximum
            # 差异影响（用 value/max 比例归一化在真实屏上会因左右可滚动范围差放大成漂移）。
            tgt_sb.setValue(src_sb.value())
        finally:
            self._syncing_scroll = False

    def _on_result_scroll(self, value):
        """左树滚动 → 右侧预览区按比例联动 + 更新返回顶部按钮。"""
        self._update_top_button(value)
        self._sync_to(self.result_tree.verticalScrollBar(),
                      self.preview_panel.verticalScrollBar())

    def _on_preview_scroll(self, value):
        """右侧预览区滚动 → 左树按比例联动 + 更新返回顶部按钮。"""
        self._update_top_button(value)
        self._sync_to(self.preview_panel.verticalScrollBar(),
                      self.result_tree.verticalScrollBar())

    # ------------------------------------------------------------- 结果操作

    def _on_sort_changed(self, index):
        self.result_tree.apply_sort(self.sort_combo.itemData(index))

    def _compare_paths(self):
        """元数据对比的候选文件：勾选集优先，其次选中行所在组。"""
        checked = self.result_tree.checked_file_paths()
        if len(checked) >= 2:
            return list(checked)
        sel = self.result_tree.selected_file_paths()
        group = self.result_tree._group_of(sel[0]) if sel else None
        if group and len(group) >= 2:
            return list(group)
        return list(checked or sel)

    def _on_compare_metadata(self, paths=None):
        """对比元数据：小窗口快速粗筛（详细版走“详细对比（MediaInfo）”）。

        文件来源优先级：
        1. 显式传入（鼠标手势"对比元数据"携带所在组全部文件）；
        2. 已勾选 ≥2 个文件 → 对比勾选集；
        3. 选中行所在组（≥2 个文件）→ 对比整组；
        否则提示用户。
        """
        if paths is None:
            paths = self._compare_paths()
        if not paths or len(paths) < 2:
            Toast.popup(self, "请先勾选至少 2 个文件，或选中某个重复组内的文件再对比", "info")
            return
        dlg = MediaCompareDialog(self)
        dlg.set_files(paths)
        try:
            motion.exec_fade(dlg)
        finally:
            dlg.deleteLater()

    def _on_media_info_compare(self):
        """打开独立大窗口的 MediaInfo 风格详细对比（最多 5 个文件）。"""
        paths = self._compare_paths()
        if not paths:
            Toast.popup(self, "请先勾选或选中要对比的文件", "info")
            return
        if len(paths) > 5:
            Toast.popup(self, "详细对比最多 5 个文件，已取前 5 个", "info")
            paths = paths[:5]
        from ..dialogs.media_info_compare import show_media_info_compare
        show_media_info_compare(self.window(), paths)

    def _apply_strategy(self):
        if self.result_tree.last_result() is None:
            return
        dlg = SelectionDialog(self)
        code = motion.exec_fade(dlg)
        if code != QDialog.DialogCode.Accepted:
            dlg.deleteLater()
            return
        strategy, threshold = dlg.result_strategy()
        dlg.deleteLater()
        to_del, to_keep = self.result_tree.apply_keep_strategy(strategy, threshold)
        if not to_del:
            Toast.popup(self, "没有可删除的文件", "info")
            return
        Toast.popup(
            self,
            f"已勾选 {len(to_del)} 个待删除（保留 {len(to_keep)} 个，可释放约 "
            f"{format_file_size(total_size(to_del))}）",
            "success")
        self._refresh_result_status()

    def _delete_method(self):
        """全局删除方式（设置页配置）："recycle" 回收站 / "permanent" 永久删除。"""
        try:
            return config.load().get("DELETE_METHOD", "recycle")
        except Exception:
            return "recycle"

    def _delete_checked(self):
        paths = self.result_tree.checked_file_paths()
        if not paths:
            Toast.popup(self, "请先勾选要删除的文件（可用“选择策略”自动勾选）", "warning")
            return
        count, size, groups = self.result_tree.checked_stats()
        method = self._delete_method()
        if not self._confirm_delete(count, size, groups, method):
            return
        self._do_delete(paths, method)

    def _delete_files(self, paths):
        """右键菜单删除：按全局删除方式（设置页）直接确认并删除。"""
        if not paths:
            return
        paths = [p for p in paths if not self.result_tree.is_marked_deleted(p)]
        if not paths:
            return
        count = len(paths)
        size = sum(get_file_size_safe(p) for p in paths)
        method = self._delete_method()
        if not self._confirm_delete(count, size, 0, method):
            return
        self._do_delete(paths, method)

    def _confirm_delete(self, count, size, groups, method):
        """删除确认对话框：两种方式（回收站/永久）都带"不再提示"，状态存 config。

        method: "recycle"（到回收站，可撤销）或 "permanent"（永久删除，不可恢复）。
        返回 True 表示用户确认继续（或已免确认）。

        免确认开关放 config["ASK_BEFORE_DELETE"]（不是 sqlite settings）：设置页的
        「恢复默认设置」会整份重置 config，开关能被自然覆盖回来；存 sqlite 的话这个
        开关就是单向门——勾一次以后永远零确认，连恢复默认都够不到。
        """
        if not config.load().get("ASK_BEFORE_DELETE", True):
            return True
        if method == "permanent":
            text = (f"将永久删除 {count} 个文件（约 {format_file_size(size)}），"
                    f"此操作不可恢复。\n是否继续？")
        else:
            text = f"将删除 {count} 个文件（约 {format_file_size(size)}）到回收站，可撤销。\n是否继续？"
        if groups:
            text += f"\n涉及 {groups} 个重复组。"
        box = QMessageBox(self)
        box.setWindowTitle("确认删除")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(text)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        chk = QCheckBox("不再提示（以后删除直接执行，可在设置页「恢复默认设置」恢复）", box)
        box.setCheckBox(chk)
        ret = box.exec()
        if ret == QMessageBox.StandardButton.Yes:
            if chk.isChecked():
                config.update(ASK_BEFORE_DELETE=False)
            return True
        return False

    def _remove_rows_soft(self, paths):
        """永久移除行：先做渐隐软过渡，结束再真正删行并同步右侧预览区（保证左右对齐）。"""
        if not paths:
            return

        def do_remove():
            gone = self.result_tree.remove_file_items(paths)
            if gone:
                self.preview_panel.remove_groups(gone)
            self._refresh_result_status()

        self.result_tree.fade_out_file_rows(paths, do_remove)

    def _do_delete(self, paths, method="recycle"):
        """删除核心逻辑：回收站（记账撤销+标记删除态）或永久（直接移除行）。

        失败项一律保留在树中并告知原因，绝不误删。
        """
        existing = [p for p in paths if os.path.exists(p)]
        missing = [p for p in paths if not os.path.exists(p)]
        if missing:
            # 已不在磁盘上的文件：从树中移除（无法删除/撤销），组因此不再重复则整组移除
            self._remove_rows_soft(missing)
        if not existing:
            self._refresh_result_status()
            return

        if method == "permanent":
            ok, deleted, errors = permanent_delete(existing)
            if deleted:
                # 永久删除不可撤销：从树中移除行，不进撤销栈；组剩余≤1则整组移除
                self._remove_rows_soft(deleted)
                Toast.popup(self, f"已永久删除 {len(deleted)} 个文件", "success")
            if errors:
                detail = "\n".join(f"  {p}：{err}" for p, err in errors[:5])
                QMessageBox.warning(
                    self, "删除失败",
                    f"{len(errors)} 个文件未能删除，保留在树中：\n{detail}")
            self._refresh_result_status()
            return

        # 回收站删除：send2trash 缺失时要说清楚，而不是抛 ImportError 到槽函数里静默失败
        if not deps.HAS_SEND2TRASH:
            QMessageBox.warning(
                self, "无法删除到回收站",
                "缺少 send2trash 组件，回收站删除不可用。\n"
                "可在设置页改用「永久删除」，或安装 send2trash 后重试。")
            return

        sizes = {p: get_file_size_safe(p) for p in existing}
        _, moved, errors = move_to_recycle(existing)
        if moved:
            # 已成功移入回收站的部分：记账撤销 + 树内标记删除态
            self._undo_stack.append({
                "type": "trash",
                "paths": moved,
                "sizes": [sizes[p] for p in moved],
            })
            self.result_tree.mark_deleted(moved, tip="已删除到回收站（可用撤销恢复）")
        if errors:
            # 失败项绝不直接删除：保留在树中，明确告知原因。
            # 注意部分成功的情况：moved 可能非空，不能笼统说"未删除任何文件"。
            detail = "\n".join(f"  {p}：{err}" for p, err in errors[:5])
            if moved:
                head = (f"{len(errors)} 个文件未能移入回收站"
                        f"（另有 {len(moved)} 个已成功删除到回收站，可用撤销恢复）")
            else:
                head = f"{len(errors)} 个文件未能移入回收站，未删除任何文件"
            QMessageBox.warning(self, "删除失败", f"{head}：\n{detail}")
        elif moved:
            Toast.popup(self, f"已删除 {len(moved)} 个文件到回收站", "success")
        self._trim_undo()
        self._refresh_result_status()

    def _undo_last(self):
        if not self._undo_stack:
            return
        entry = self._undo_stack.pop()
        restored = []

        if entry["type"] == "trash":
            for p, size in zip(entry["paths"], entry["sizes"]):
                if restore_from_recycle_bin(p, {"size": size}):
                    restored.append(p)
            if restored:
                self.result_tree.mark_restored(restored)
            failed = [p for p in entry["paths"] if p not in restored]
            if failed:
                # 失败项**回栈**：原来先 pop 再还原，失败项从此没有任何入口，
                # 用户只能在资源管理器里自己翻回收站。留在栈里才能再点一次撤销。
                keep = [(p, s) for p, s in zip(entry["paths"], entry["sizes"]) if p not in restored]
                self._undo_stack.append({
                    "type": "trash",
                    "paths": [p for p, _ in keep],
                    "sizes": [s for _, s in keep],
                })
                extra = ""
                if not restored:
                    # 本机常见情况：安全策略/防护软件拦下了对 $Recycle.Bin 内文件的
                    # 移动与删除（实测 WinError 5），这类拦截不是本程序权限能绕过的
                    extra = ("\n\n如果每次都失败，说明系统或安全软件禁止程序从回收站还原文件："
                             "请打开回收站，右键这些文件选“还原”。")
                QMessageBox.warning(
                    self, "撤销失败",
                    f"{len(failed)} 个文件未能从回收站还原：\n"
                    + "\n".join(failed[:5])
                    + (f"\n…共 {len(failed)} 个" if len(failed) > 5 else "")
                    + extra
                    + "\n\n（失败项已保留在撤销记录里，可稍后再试）")
            else:
                Toast.popup(self, f"已撤销 {len(restored)} 个文件", "success")
        else:  # move
            for p, dest in zip(entry["paths"], entry["dest_paths"]):
                try:
                    if os.path.exists(dest):
                        shutil.move(dest, p)
                        restored.append(p)
                except Exception as e:
                    logger.warning(f"撤销移动失败：{dest} → {p} - {e}")
            if restored:
                self.result_tree.mark_restored(restored)
            if len(restored) < len(entry["paths"]):
                keep = [(p, d) for p, d in zip(entry["paths"], entry["dest_paths"])
                        if p not in restored]
                self._undo_stack.append({
                    "type": "move",
                    "paths": [p for p, _ in keep],
                    "dest_paths": [d for _, d in keep],
                })
                QMessageBox.warning(self, "撤销失败",
                                    "部分文件未能移回原位置。\n（失败项已保留在撤销记录里，可稍后再试）")

        self._refresh_result_status()

    def _move_checked(self):
        paths = self.result_tree.checked_file_paths()
        if not paths:
            Toast.popup(self, "请先勾选要移动的文件", "warning")
            return
        dest_dir = QFileDialog.getExistingDirectory(self, "选择移动目标文件夹")
        if not dest_dir:
            return

        moved, dest_paths = [], []
        for p in paths:
            target = os.path.join(dest_dir, os.path.basename(p))
            if os.path.abspath(target) == os.path.abspath(p):
                continue
            base, ext = os.path.splitext(target)
            i = 1
            while os.path.exists(target):
                target = f"{base} ({i}){ext}"
                i += 1
            try:
                shutil.move(p, target)
                moved.append(p)
                dest_paths.append(target)
            except Exception as e:
                logger.warning(f"移动失败：{p} → {target} - {e}")

        if moved:
            self._undo_stack.append({"type": "move", "paths": moved, "dest_paths": dest_paths})
            self.result_tree.mark_deleted(moved, tip=f"已移动到：{dest_dir}")
            self._trim_undo()
            Toast.popup(self, f"已移动 {len(moved)} 个文件到目标文件夹", "success")
        else:
            QMessageBox.warning(self, "移动失败", "没有文件被成功移动。")
        self._refresh_result_status()

    def _show_unreadable_files(self):
        """打开不可读文件详情（只读展示 + 打开位置/复制/导出，不参与查重操作）。"""
        if not self._unreadable_items:
            Toast.popup(self, "没有不可读文件", "info")
            return
        dlg = UnreadableDialog(self._unreadable_items, self)
        try:
            dlg.exec()
        finally:
            dlg.deleteLater()

    def _export_result(self):
        if self.result_tree.last_result() is None:
            return
        default = os.path.join(os.path.expanduser("~"), "重复文件结果.txt")
        path, selected = QFileDialog.getSaveFileName(
            self, "导出重复结果", default,
            "JSON (*.json);;CSV (*.csv);;纯文本 (*.txt)")
        if not path:
            return
        fmt = None
        if "(*.json)" in selected:
            fmt = "json"
        elif "(*.csv)" in selected:
            fmt = "csv"
        elif "(*.txt)" in selected:
            fmt = "txt"
        ok = export_result(self.result_tree.last_result().duplicates, path, fmt)
        if ok:
            self._scan_summary = f"已导出 {len(self.result_tree.last_result().duplicates)} 组结果到：{path}"
            Toast.popup(self, f"已导出 {len(self.result_tree.last_result().duplicates)} 组结果"
                              f"（{os.path.basename(path)}）", "success")
        else:
            QMessageBox.warning(self, "导出失败", "导出过程中发生错误。")
        self._refresh_result_status()

    # ------------------------------------------------------------- 键盘快捷键

    def _bind_fixed_shortcuts(self):
        """固定快捷键（不可配置）：Ctrl+F 聚焦筛选、Esc 清筛选/取消选中。"""
        sc_find = QShortcut(QKeySequence("Ctrl+F"), self)
        sc_find.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        sc_find.activated.connect(self._focus_filter)
        sc_esc = QShortcut(QKeySequence("Esc"), self)
        sc_esc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        sc_esc.activated.connect(self._escape_filter)
        self._fixed_shortcuts = [sc_find, sc_esc]

    def _focus_filter(self):
        """Ctrl+F：聚焦结果筛选框并全选已有文字。"""
        if not self.search_edit.isVisible():
            return
        self.search_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search_edit.selectAll()

    def _escape_filter(self):
        """Esc：先清空筛选，没有筛选时取消结果区的选中。"""
        if self.search_edit.text():
            self.search_edit.clear()
            return
        self.result_tree.clearSelection()

    def refresh_shortcuts(self, shortcuts):
        """按配置销毁并重建快捷键绑定（设置页改动后调用）。shortcuts: {功能id: 键位字符串}。"""
        for sc in self._shortcuts:
            try:
                sc.setParent(None)
                # QShortcut 无 setParent(None) 语义异常兜底：直接断开
            except Exception:
                pass
        self._shortcuts.clear()
        if not shortcuts:
            return
        actions = {
            "select_all": self._shortcut_select_all,
            "invert": self._shortcut_invert,
            "strategy": self._apply_strategy,
            "delete": self._delete_checked,
            "undo": self._undo_last,
            "move": self._move_checked,
            "export": self._export_result,
            "clear": self._clear_result,
            # 原右键菜单选项上移后的快捷键（设置页可自定义）
            "check_selected": self.result_tree.check_selected,
            "uncheck_selected": self.result_tree.uncheck_selected,
            "open": self.result_tree.open_selected_files,
            "copy_path": self.result_tree.copy_selected_paths,
            "explorer": self.result_tree.show_selected_in_explorer,
            "expand_all": self.result_tree.expandAll,
            "collapse_all": self.result_tree.collapseAll,
        }
        for sid, handler in actions.items():
            seq = shortcuts.get(sid, "")
            if not seq:
                continue
            try:
                sc = QShortcut(QKeySequence(seq), self)
                sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
                sc.activated.connect(handler)
                self._shortcuts.append(sc)
            except Exception as e:
                logger.warning("快捷键 %s（%s）绑定失败：%s", sid, seq, e)

    def _shortcut_select_all(self):
        self.result_tree.select_all_files()
        self._refresh_result_status()

    def _shortcut_invert(self):
        self.result_tree.invert_checks()
        self._refresh_result_status()

    def _clear_result(self):
        """清空结果（快捷键触发）：清空左树与右侧预览区，复位结果操作状态。"""
        if self.result_tree.last_result() is None:
            return
        keys = [k for k, _ in self.result_tree.preview_groups()]
        self.result_tree.clear_result()
        self.preview_panel.remove_groups(keys)
        # 撤销栈一并清空：结果行已经没了，留着"可撤销"状态会让按钮亮着，
        # 点下去虽然改不回界面，却会真的把文件从回收站还原/从目标目录移回来。
        self._undo_stack.clear()
        self._scan_summary = ""
        self._set_result_actions(False)
        self._stop_release_countup()
        self._set_empty_state(True)
        self.content_changed.emit(False)
        self._refresh_result_status()
        Toast.popup(self, "已清空结果", "success")

    def _trim_undo(self):
        if len(self._undo_stack) > 20:
            self._undo_stack = self._undo_stack[-20:]
        self._update_undo_btn()

    def _refresh_result_status(self):
        count, size, groups = self.result_tree.checked_stats()
        deleted = self.result_tree.deleted_count()
        # 工具栏按钮动态显示当前勾选文件数（勾选 0 时只显示原文本）
        if getattr(self, "_btn_base", None):
            for b, base in self._btn_base.items():
                b.setText(f"{base} {count}" if count else base)
        parts = []
        if count:
            parts.append(f"已勾选 {count} 个 · {format_file_size(size)}")
            if groups:
                parts.append(f"涉及 {groups} 组")
        if deleted:
            parts.append(f"已删除/移动 {deleted} 个（可撤销）")
        if self._scan_summary:
            parts.insert(0, self._scan_summary)
        self.result_status.setText(" | ".join(parts))
        self._refresh_stats(count, size, deleted)

    def _refresh_stats(self, count: int, size: int, deleted: int = 0):
        """统计区实时联动：静态项取扫描快照，动态项随勾选/删除/撤销/移动即时更新。

        count/size/deleted 由调用方传入（勾选文件数、总大小、已删除数），避免重复遍历树。
        无已完成的扫描（_stats_scan 为 None）时整块隐藏。
        """
        s = self._stats_scan
        if not s:
            self.stats_box.setVisible(False)
            return
        self.stats_box.setVisible(True)
        self.stat_folders.set_text(f"文件夹 {s['folders']}")
        self.stat_files.set_text(f"文件 {s['total']}")

        # 取"真实重复组数"：既不会把空结果提示行算成 1 组，也不受分批装载进度影响
        live_groups = self.result_tree.group_count()
        self.stat_groups.set_text(f"重复 {live_groups} 组" if live_groups else "")

        if count:
            # 有勾选：可释放 = 当前勾选文件总大小（删除即释放这么多）
            self.stat_release.set_text(f"可释放 {format_file_size(size)}")
        elif s.get("release") and not deleted:
            # 未勾选且未执行过删除/移动：回退显示扫描总可释放量（fresh 状态）；
            # 数字滚动进行中优先显示当前滚动值
            release = self._countup_value if self._countup_value is not None else s["release"]
            self.stat_release.set_text(f"可释放 {format_file_size(release)}")
        else:
            self.stat_release.set_text("")

        self.stat_unreadable.set_text(
            f"不可读 {s['unreadable']}" if s["unreadable"] else "")
        self.stat_filtered.set_text(f"过滤 {s['filtered']}" if s["filtered"] else "")

    # ------------------------------------------------------------- 外部

    def page_activated(self):
        """切到本页时刷新。"""
        self._apply_saved_folds()
        self._update_undo_btn()
        self._refresh_recent_folders()

    def hideEvent(self, event):
        """切页/最小化：立即收起悬浮预览（延迟隐藏会让它残留在桌面上）。"""
        self._preview_popup.hide_now()
        super().hideEvent(event)
