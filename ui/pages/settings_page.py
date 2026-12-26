# -*- coding: utf-8 -*-
"""设置页（阶段5）：主题 / 扫描选项 / 缓存 / GPU / 排除目录。

- 主题切换即时生效（ThemeManager.apply），并写入 config.THEME；
- 扫描选项与缓存、GPU 开关保存到 config.json；
- 排除目录（SKIP_DIRS）列表编辑：重启扫描后生效（fileutils 在导入时读配置）；
- 恢复默认设置（回写 DEFAULT_CONFIG）。
"""
import logging

from PyQt6.QtCore import Qt, pyqtSignal, QEvent, QTimer
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QComboBox,
    QSpinBox, QCheckBox, QListWidget, QLineEdit,
    QMessageBox, QButtonGroup, QRadioButton, QTableWidget, QTableWidgetItem,
    QAbstractItemView, QHeaderView, QScrollArea, QFrame,
)
from PyQt6.QtGui import QPixmap, QImage, QIcon, QKeySequence

from core import config
from core import frost_backdrops
from core.cache_db import get_setting, set_setting
from ..icons import bind_icon, icon
from ..widgets.collapsible import CollapsibleSection
from ..widgets.scroll_fade import ScrollFade
from ..widgets.toast import Toast

logger = logging.getLogger("dupfinder")

# 背景缩略图缓存：单张生成 28-30ms，4 张 112ms，进程内只需算一次
_THUMB_CACHE: dict = {}

class SettingsPage(QWidget):
    # 主题变更（主窗口同步顶栏按钮文字）
    theme_changed = pyqtSignal(str)
    # 毛玻璃背景变更（自定义背景图开关, 背景序号）
    frost_backdrop_changed = pyqtSignal(bool, int)
    # 快捷键变更（扫码页即时重绑）
    shortcuts_changed = pyqtSignal(dict)
    # 鼠标操作变更（扫码页结果树即时重绑手势）
    mouse_actions_changed = pyqtSignal(dict)

    # 快捷键功能定义（id, 显示名），顺序即表格行序
    _SHORTCUT_DEFS = [
        ("select_all", "全选"),
        ("invert", "反选"),
        ("strategy", "选择策略"),
        ("delete", "删除"),
        ("undo", "撤销"),
        ("move", "移动"),
        ("export", "导出"),
        ("clear", "清空结果"),
        ("check_selected", "勾选选中文件"),
        ("uncheck_selected", "取消勾选"),
        ("open", "打开文件"),
        ("copy_path", "复制路径"),
        ("explorer", "在资源管理器中显示"),
        ("expand_all", "展开全部"),
        ("collapse_all", "折叠全部"),
    ]

    # 鼠标操作定义（手势 → 显示名），顺序即设置区行序
    _MOUSE_DEFS = [
        ("left_single", "左键单击"),
        ("left_double", "左键双击"),
        ("right_single", "右键单击"),
        ("right_double", "右键双击"),
    ]
    # 鼠标操作可选动作
    _MOUSE_ACTIONS = [
        ("check", "切换勾选"),
        ("open", "打开文件"),
        ("explorer", "资源管理器显示"),
        ("compare_meta", "对比元数据"),
        ("select", "仅选中"),
        ("none", "无操作"),
    ]

    def __init__(self, app_cfg=None, theme_manager=None, parent=None):
        super().__init__(parent)
        self._sections_ready = False
        self._cfg = app_cfg or config.load()
        self._tm = theme_manager
        self._backdrop_index = 0
        self._backdrop_group = None
        self._backdrop_buttons = []
        self._capture_row = None     # 正在捕获快捷键的行号（None=未捕获）
        self._loading = True         # 载入配置期间抑制自动保存
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(600)   # 连续改动合并成一次落盘
        self._save_timer.timeout.connect(self._autosave)
        self._build_ui()
        # 分组是分拍建的：_bind_autosave / _load_from_cfg 在 _finish_build 里收尾


    # ------------------------------------------------------------- UI

    # 每个分组一个图标名（对应 assets/icons 里的 SVG，v82 新绘，替代早前删掉的 emoji）
    _SECTION_ICONS = {
        "appearance": "palette",
        "scan_opts": "sliders",
        "cache": "database",
        "gpu": "chip",
        "delete": "trash",
        "shortcuts": "keyboard",
        "mouse": "mouse",
        "skip": "folder-minus",
    }

    def _mk_section(self, key: str, title: str) -> CollapsibleSection:
        """建一个折叠卡片并接入折叠状态持久化（键设置页独立命名空间）。"""
        if not hasattr(self, "_fold_sections"):
            self._fold_sections = {}
            self._fold_state_applied = False
        sec = CollapsibleSection(title, self._SECTION_ICONS.get(key, ""))
        sec.toggled.connect(
            lambda collapsed, k=key: self._on_section_toggled(k, collapsed))
        self._fold_sections[key] = sec
        return sec

    def _on_section_toggled(self, key: str, collapsed: bool):
        try:
            set_setting(f"settings.fold.{key}", bool(collapsed))
        except Exception as e:
            logger.warning("保存折叠状态失败：%s", e)

    def _apply_saved_folds(self):
        """首次进入本页时恢复上次折叠状态（延迟执行，避开数据库初始化顺序）。"""
        if getattr(self, "_fold_state_applied", True):
            return
        self._fold_state_applied = True
        self._restore_folds()

    # 设置内容区最大宽度：超宽窗口下居中收窄，避免输入框被拉成一条长带
    _CONTENT_MAX_W = 820
    # 行内控件统一宽度（尺寸只在代码里控制，QSS 不写尺寸属性）：
    # 同一列宽度一致，滚动时右侧控件形成整齐的"控件列"，不会每个框宽窄不一
    _CTRL_W = 172

    def _row(self, label: str, control: QWidget, hint: str = "",
             wide: bool = False) -> QWidget:
        """一行设置项：左标签 + 右控件，整行 hover 微亮（统一的设置页节奏）。"""
        row = QWidget(objectName="SettingRow")
        row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        rl = QHBoxLayout(row)
        rl.setContentsMargins(10, 4, 10, 4)
        rl.setSpacing(12)
        lab = QLabel(label)
        lab.setProperty("role", "setting_label")
        rl.addWidget(lab)
        rl.addStretch(1)
        if control is not None:
            if hint:
                control.setToolTip(hint)
            if not wide:
                control.setFixedWidth(self._CTRL_W)
            rl.addWidget(control, 0, Qt.AlignmentFlag.AlignRight)
        return row

    def _check_row(self, check: QCheckBox) -> QWidget:
        """勾选类设置行：复选框本身即文案，整行仍可 hover。"""
        row = QWidget(objectName="SettingRow")
        row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        rl = QHBoxLayout(row)
        rl.setContentsMargins(10, 4, 10, 4)
        rl.addWidget(check)
        rl.addStretch(1)
        return row

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ---- 页头：固定在顶部，滚动正文时不跟着滚走 ----
        head = QWidget(objectName="SettingsHead")
        hl = QVBoxLayout(head)
        hl.setContentsMargins(0, 16, 0, 10)
        hl.setSpacing(4)
        title = QLabel("设置")
        title.setProperty("role", "title")
        sub = QLabel("外观、扫描、缓存与操作习惯都在这里；改动保存后立即生效。")
        sub.setProperty("role", "caption")
        sub.setWordWrap(True)
        # 页头与正文同宽同中线，避免标题与卡片错位
        inner = QWidget()
        self._head_inner = inner
        il = QVBoxLayout(inner)
        il.setContentsMargins(16, 0, 16, 0)
        il.setSpacing(4)
        # 标题行右侧放搜索框：设置项一多，直接搜比逐组展开快
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(10)
        title_row.addWidget(title)
        title_row.addStretch(1)
        self._search = QLineEdit()
        self._search.setPlaceholderText("搜索设置项…")
        self._search.setClearButtonEnabled(True)
        self._search.setFixedWidth(196)
        self._search.textChanged.connect(self._apply_filter)
        title_row.addWidget(self._search, 0, Qt.AlignmentFlag.AlignVCenter)
        il.addLayout(title_row)
        il.addWidget(sub)
        head_row = QHBoxLayout()
        head_row.setContentsMargins(0, 0, 0, 0)
        head_row.addStretch(1)
        head_row.addWidget(inner, 0)
        head_row.addStretch(1)
        hl.addLayout(head_row)
        outer.addWidget(head)

        # 折叠卡片展开后总高会超过窗口，正文放进滚动区
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)

        # 居中承载：正文限宽，宽屏下两侧留白（Expanding + 两侧弹簧 = 真正居中，
        # 用 stretch 系数会因为最大宽度钳制而偏到一边）
        host = QWidget(objectName="SettingsBody")
        host_lay = QHBoxLayout(host)
        host_lay.setContentsMargins(0, 0, 0, 0)
        host_lay.setSpacing(0)
        body = QWidget(objectName="SettingsContent")
        self._body = body
        lay = QVBoxLayout(body)
        lay.setContentsMargins(16, 2, 16, 20)
        lay.setSpacing(10)
        host_lay.addStretch(1)
        host_lay.addWidget(body, 0)
        host_lay.addStretch(1)
        self._scroll.setWidget(host)
        outer.addWidget(self._scroll, 1)
        # 设置项多于一屏时，上下边缘渐隐提示"还有内容"
        self._scroll_fade = ScrollFade(self._scroll)
        # 正文宽度跟视口联动：留 24px 给滚动条与边距，超宽屏再钳到上限后居中
        self._scroll.viewport().installEventFilter(self)
        self._sync_content_width()

        # 8 个分组分拍构建：首帧只建前 2 个，其余每拍补 2 个。
        # 一次性建完实测 552ms（掉 33 帧）；分拍后首帧落到 80ms 以内，
        # 用户看到的是"设置页立刻出来、内容紧跟着长出来"。
        self._section_builders = [
            self._sec_appearance,
            self._sec_scan_opts,
            self._sec_cache,
            self._sec_gpu,
            self._sec_delete,
            self._sec_shortcuts,
            self._sec_mouse,
            self._sec_skip,
        ]
        # 推迟到下一拍：_build_ui 只负责把页头 + 滚动容器立起来，
        # 这样页面第一次 show 时 Qt 要 polish 的控件数最少（实测首帧 polish
        # 从 160ms 降到 shell 的量级），分组内容随后一帧一个长出来。
        QTimer.singleShot(0, self._build_sections_step)

        # ---- 底部状态栏：改动自动落盘，这里只报状态 + 提供恢复默认 ----
        footer = QFrame(objectName="SettingsFooter")
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(16, 8, 16, 8)
        fl.setSpacing(8)
        self._status = QLabel("所有更改已自动保存")
        self._status.setProperty("role", "caption")
        fl.addWidget(self._status)
        fl.addStretch(1)
        self.btn_reset = QPushButton("恢复默认")
        bind_icon(self.btn_reset, "undo")
        self.btn_reset.clicked.connect(self._reset_default)
        fl.addWidget(self.btn_reset)
        outer.addWidget(footer)

    # ------------------------------------------------- 分组分批构建

    def ensure_ready(self):
        """把还没建的分组同步建完（给"构造后立刻取控件"的调用方/测试用）。

        正常使用走分批驱动；这里只用于必须同步拿到控件的场合，
        例如测试脚本或需要立刻读 theme_combo 值的代码。
        """
        while self._section_builders:
            self._section_builders.pop(0)()
        self._finish_build()
        # 延后的两拍也补上，保证 _filter_units / 缩略图 / 折叠态都就绪
        if getattr(self, "_filter_units", None) is None or not self._filter_units:
            self._build_search_index()
        self._fill_backdrop_thumbs()
        self._apply_saved_folds()

    def _build_sections_step(self):
        """每拍建 1 个分组；建完转 _finish_build 收尾。

        每拍之间留 16ms：一帧的时间，让事件循环能处理一次输入/绘制，
        否则连续两拍会黏成一次 120ms 的冻结。
        """
        for _ in range(1):
            if not self._section_builders:
                break
            self._section_builders.pop(0)()
        if self._section_builders:
            QTimer.singleShot(16, self._build_sections_step)
        else:
            self._finish_build()

    def _finish_build(self):
        if getattr(self, "_finished", False):
            return
        self._finished = True
        """全部分组到位：补尾部节点、建搜索索引、载配置、置就绪标志。"""
        lay = self._body.layout()
        # 搜索无匹配时的提示（平时隐藏，不占位）
        self._no_match = QLabel("没有匹配的设置项，换个关键词试试")
        self._no_match.setProperty("role", "placeholder")
        self._no_match.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._no_match.setVisible(False)
        lay.addWidget(self._no_match)
        lay.addStretch(1)
        self._bind_autosave()
        self._load_from_cfg()
        self._update_save_status()
        self._sections_ready = True
        # 剩下三件事各自延后一拍/两拍：搜索索引 63ms、折叠复位 83ms、缩略图 112ms。
        # 挤在同一帧就是又一个 250ms 的冻结，摊开之后每帧只做一件。
        QTimer.singleShot(0, self._build_search_index)
        QTimer.singleShot(0, self._fill_backdrop_thumbs)
        QTimer.singleShot(32, self._apply_saved_folds)

    def _build_search_index(self):
        """搜索过滤单元 + 每个控件的文本缓存（首次搜索才用得到）。"""
        self._filter_units = {key: self._flatten_content(sec)
                              for key, sec in self._fold_sections.items()}
        self._blob = {id(w): self._search_blob(w)
                      for units in self._filter_units.values() for w in units}
        # 索引建好前用户可能已经打了字（那几次 _apply_filter 被守卫挡掉），这里重放一次
        text = self._search.text().strip() if hasattr(self, "_search") else ""
        if text:
            self._apply_filter(text)

    def _sec_appearance(self):
        # ---- 外观 ----
        group_app = self._mk_section("appearance", "外观")
        self.theme_combo = QComboBox()
        self.theme_combo.addItem("深色", "dark")
        self.theme_combo.addItem("浅色", "light")
        self.theme_combo.addItem("毛玻璃 · 浅", "frost_light")
        self.theme_combo.addItem("毛玻璃 · 深", "frost_dark")
        self.theme_combo.currentIndexChanged.connect(self._on_theme_changed)
        group_app.content_layout().addWidget(self._row("主题", self.theme_combo))

        self.backdrop_check = QCheckBox("开启（不透桌面，显示下方内置背景）")
        self.backdrop_check.toggled.connect(self._on_backdrop_enabled)
        group_app.content_layout().addWidget(
            self._row("自定义背景图", self.backdrop_check, wide=True))

        bg_wrap = QWidget()
        bg_row = QHBoxLayout(bg_wrap)
        bg_row.setContentsMargins(0, 0, 0, 0)
        bg_row.setSpacing(6)
        self._backdrop_group = QButtonGroup(self)
        self._backdrop_group.setExclusive(True)
        for i in range(frost_backdrops.count()):
            btn = QPushButton()
            btn.setCheckable(True)
            btn.setProperty("role", "backdrop")
            btn.setFixedSize(56, 40)
            btn.setIconSize(btn.size())
            btn.setToolTip(frost_backdrops.name(i))
            # 缩略图延后到首帧之后补（_fill_backdrop_thumbs）：单张 28ms×4=112ms，
            # 没必要挡在页面刚出现的那一帧里
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._backdrop_group.addButton(btn, i)
            self._backdrop_buttons.append(btn)
            bg_row.addWidget(btn)
        bg_row.addStretch(1)
        self._backdrop_group.idClicked.connect(self._on_backdrop_picked)
        group_app.content_layout().addWidget(self._row("内置背景", bg_wrap, wide=True))
        self._body.layout().addWidget(group_app)
        self._appearance_sec = group_app

    def _sec_scan_opts(self):
        # ---- 扫描选项 ----
        group_scan = self._mk_section("scan_opts", "扫描选项")
        self.threads_spin = QSpinBox()
        self.threads_spin.setRange(1, config.DEFAULT_CONFIG["MAX_THREADS"])
        group_scan.content_layout().addWidget(
            self._row("默认线程数", self.threads_spin,
                      hint="扫描时使用的并发线程数，留空按 CPU 自动匹配"))
        self.ahash_check = QCheckBox("AHash 内容预过滤（加速相似扫描）")
        group_scan.content_layout().addWidget(self._check_row(self.ahash_check))
        self.incr_check = QCheckBox("增量扫描（缓存复用，第二次更快）")
        group_scan.content_layout().addWidget(self._check_row(self.incr_check))
        self._body.layout().addWidget(group_scan)

    def _sec_cache(self):
        # ---- 缓存 ----
        group_cache = self._mk_section("cache", "缓存")
        self.thumb_cache_spin = QSpinBox()
        self.thumb_cache_spin.setRange(10, 10000)
        self.thumb_cache_spin.setSingleStep(50)
        group_cache.content_layout().addWidget(
            self._row("缩略图缓存上限（张）", self.thumb_cache_spin,
                      hint="内存中保留的缩略图数量，越大滚动预览越顺滑、占用越高"))
        self._body.layout().addWidget(group_cache)

    def _sec_gpu(self):
        # ---- GPU / 硬件加速 ----
        group_gpu = self._mk_section("gpu", "GPU / 硬件加速")
        self.gpu_check = QCheckBox("启用 GPU（TensorFlow / 视频解码）")
        group_gpu.content_layout().addWidget(self._check_row(self.gpu_check))
        self.gpu_type_combo = QComboBox()
        self.gpu_type_combo.addItems(["auto", "cuda", "cpu"])
        group_gpu.content_layout().addWidget(self._row("GPU 类型", self.gpu_type_combo))
        self.hwaccel_combo = QComboBox()
        self.hwaccel_combo.addItems(["auto", "cuda", "dxva2", "qsv"])
        group_gpu.content_layout().addWidget(
            self._row("视频硬解方式", self.hwaccel_combo))
        self._body.layout().addWidget(group_gpu)

    def _sec_delete(self):
        # ---- 删除方式 ----
        group_del = self._mk_section("delete", "删除方式（全局生效）")
        del_wrap = QWidget()
        dl = QHBoxLayout(del_wrap)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(16)
        self.del_recycle = QRadioButton("删除到回收站（可撤销）")
        self.del_permanent = QRadioButton("永久删除（不可恢复）")
        self._del_group = QButtonGroup(self)
        self._del_group.addButton(self.del_recycle)
        self._del_group.addButton(self.del_permanent)
        dl.addWidget(self.del_recycle)
        dl.addWidget(self.del_permanent)
        dl.addStretch(1)
        group_del.content_layout().addWidget(del_wrap)
        self._body.layout().addWidget(group_del)

    def _sec_shortcuts(self):
        # ---- 快捷键 ----
        group_sc = self._mk_section("shortcuts", "快捷键（编辑/选择 + 结果操作）")
        scl = QVBoxLayout()
        scl.setContentsMargins(0, 0, 0, 0)
        scl.setSpacing(6)
        sc_hint = QLabel("点击某行的快捷键，再按下新键即可绑定；Delete 键指单个按键；Esc 取消。")
        sc_hint.setProperty("role", "caption")
        sc_hint.setWordWrap(True)
        scl.addWidget(sc_hint)
        self.sc_table = QTableWidget(len(self._SHORTCUT_DEFS), 2)
        self.sc_table.setHorizontalHeaderLabels(["功能", "快捷键"])
        self.sc_table.horizontalHeader().setStretchLastSection(True)
        self.sc_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch)
        self.sc_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents)
        self.sc_table.verticalHeader().setVisible(False)
        self.sc_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.sc_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.sc_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.sc_table.setMaximumHeight(240)
        self.sc_table.verticalHeader().setDefaultSectionSize(28)
        # 不用斑马纹：暗色主题下两档灰差太大，行与行靠发丝线分隔更干净
        self.sc_table.setAlternatingRowColors(False)
        self.sc_table.setShowGrid(False)
        self.sc_table.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.sc_table.cellClicked.connect(self._on_shortcut_cell_clicked)
        scl.addWidget(self.sc_table)
        group_sc.content_layout().addLayout(scl)
        self._body.layout().addWidget(group_sc)
        # 捕获按键：事件过滤器覆盖表格本体及其 viewport
        self.sc_table.installEventFilter(self)
        self.sc_table.viewport().installEventFilter(self)

    def _sec_mouse(self):
        # ---- 鼠标操作 ----
        group_mouse = self._mk_section("mouse", "鼠标操作（结果列表）")
        self._mouse_combos = {}
        for mid, label in self._MOUSE_DEFS:
            cb = QComboBox()
            for val, txt in self._MOUSE_ACTIONS:
                cb.addItem(txt, val)
            cb.currentIndexChanged.connect(self._on_mouse_action_changed)
            self._mouse_combos[mid] = cb
            group_mouse.content_layout().addWidget(self._row(label, cb))
        hint = QLabel("单击勾选切换、双击打开文件、右键资源管理器显示为默认值，可自由调整。")
        hint.setProperty("role", "caption")
        hint.setWordWrap(True)
        group_mouse.content_layout().addWidget(hint)
        self._body.layout().addWidget(group_mouse)

    def _sec_skip(self):
        # ---- 排除目录 ----
        group_skip = self._mk_section("skip", "排除目录（重启扫描后生效）")
        self.skip_list = QListWidget()
        self.skip_list.setMaximumHeight(120)
        group_skip.content_layout().addWidget(self.skip_list)
        skip_row = QHBoxLayout()
        skip_row.setContentsMargins(0, 0, 0, 0)
        skip_row.setSpacing(6)
        self.skip_edit = QLineEdit()
        self.skip_edit.setPlaceholderText("输入要排除的目录名…")
        btn_add = QPushButton("添加")
        bind_icon(btn_add, "plus")
        btn_add.clicked.connect(self._add_skip_dir)
        btn_del = QPushButton("移除选中")
        bind_icon(btn_del, "minus")
        btn_del.clicked.connect(self._remove_skip_dir)
        skip_row.addWidget(self.skip_edit, 1)
        skip_row.addWidget(btn_add)
        skip_row.addWidget(btn_del)
        group_skip.content_layout().addLayout(skip_row)
        self._body.layout().addWidget(group_skip)



    # ------------------------------------------------------------- 搜索过滤

    @staticmethod
    def _flatten_content(sec) -> list:
        """取分组正文里的所有控件（子布局里的也摊平），作为搜索/过滤单元。"""
        out = []

        def walk(lay):
            for i in range(lay.count()):
                it = lay.itemAt(i)
                w = it.widget()
                if w is not None:
                    out.append(w)
                elif it.layout() is not None:
                    walk(it.layout())

        walk(sec.content_layout())
        return out

    @staticmethod
    def _search_blob(widget) -> str:
        """一个控件（或整行）里可用于匹配的文本：标签、勾选文案、下拉选项、提示。"""
        parts = []
        for lab in widget.findChildren(QLabel):
            parts.append(lab.text())
        for cb in widget.findChildren(QCheckBox):
            parts.append(cb.text())
        for rb in widget.findChildren(QRadioButton):
            parts.append(rb.text())
        if isinstance(widget, QComboBox):
            parts.extend(widget.itemText(i) for i in range(widget.count()))
        if isinstance(widget, QLineEdit):
            parts.append(widget.placeholderText())
        for attr in ("text", "placeholderText"):
            fn = getattr(widget, attr, None)
            if callable(fn):
                try:
                    parts.append(fn())
                except TypeError:
                    pass
        parts.append(widget.toolTip())
        return " ".join(p for p in parts if p).lower()

    def _apply_filter(self, text: str):
        if not getattr(self, "_sections_ready", False):
            return   # 分组还没建完
        if not getattr(self, "_filter_units", None):
            return   # 索引还没建完（延后一拍），下一拍搜索会重新触发
        """按关键词过滤设置项：命中行显示、未命中的隐藏，命中分组自动展开。"""
        q = (text or "").strip().lower()
        any_hit = False
        for key, sec in self._fold_sections.items():
            units = self._filter_units.get(key, [])
            title_hit = bool(q) and q in sec.title().lower()
            if not q:
                for w in units:
                    w.setVisible(True)
                sec.setVisible(True)
                continue
            hits = 0
            for w in units:
                match = title_hit or q in self._blob.get(id(w), "")
                w.setVisible(match)
                hits += 1 if match else 0
            matched = title_hit or hits > 0
            sec.setVisible(matched)
            if matched and sec.is_collapsed():
                sec.set_collapsed(False, animate=False)
            any_hit = any_hit or matched
        self._no_match.setVisible(bool(q) and not any_hit)
        if not q:
            self._restore_folds()

    def _restore_folds(self):
        """按上次保存的折叠状态复位各分组（清空搜索后回到用户原本的布局）。"""
        for key, sec in self._fold_sections.items():
            try:
                saved = get_setting(f"settings.fold.{key}", None)
            except Exception:
                saved = None
            sec.set_collapsed(bool(saved) if isinstance(saved, bool) else False,
                              animate=False)

    # ------------------------------------------------------------- 自动保存

    def _bind_autosave(self):
        """所有控件改动 → 去抖后自动落盘（不再需要手动点保存）。

        分组是分批建出来的，这个函数会被调用多次，用 _as_bound 标记去重，
        否则同一个控件会挂上多条连接（去抖能兜住重复落盘，但没必要）。
        """
        def bind(obj, sig):
            if getattr(obj, "_as_bound", False):
                return
            obj._as_bound = True
            sig.connect(self._on_changed)

        for cb in self.findChildren(QComboBox):
            bind(cb, cb.currentIndexChanged)
        for sb in self.findChildren(QSpinBox):
            bind(sb, sb.valueChanged)
        for ck in self.findChildren(QCheckBox):
            bind(ck, ck.toggled)
        for rb in self.findChildren(QRadioButton):
            bind(rb, rb.toggled)
        model = self.skip_list.model()
        bind(model, model.rowsInserted)
        bind(model, model.rowsRemoved)

    def _on_changed(self, *_args):
        if self._loading:
            return
        if not self._save_timer.isActive():
            self._status.setText("正在保存…")
        self._save_timer.start()

    def _update_save_status(self):
        self._status.setText("所有更改已自动保存（排除目录在下次扫描时生效）")

    def _autosave(self):
        """写入配置并把变更广播给其它页面（幂等，重复触发无副作用）。"""
        self._cfg.update(self._collect_updates())
        ok = config.save(self._cfg)
        self.shortcuts_changed.emit(dict(self._cfg.get("SHORTCUTS") or {}))
        self.mouse_actions_changed.emit(dict(self._cfg.get("MOUSE_ACTIONS") or {}))
        self._update_appearance_summary()
        if ok:
            self._update_save_status()
        else:
            # 写盘失败（目录只读/磁盘满/被安全软件拦）必须当场说，否则用户改了设置、
            # 重启后全部回退，会以为程序"自己乱改配置"。
            self._status.setText("保存失败：配置未能写入磁盘（详见日志），本次改动重启后会丢失")

    # ------------------------------------------------------------- 载入 / 保存

    def _load_from_cfg(self):
        self._loading = True
        cfg = self._cfg
        idx = self.theme_combo.findData(cfg.get("THEME", "frost_light"))
        if idx < 0:
            idx = self.theme_combo.findData("frost_light")  # 兜底默认毛玻璃·浅
        self.theme_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.threads_spin.setValue(int(cfg.get("DEFAULT_THREADS", 16)))
        self.thumb_cache_spin.setValue(int(cfg.get("MAX_THUMB_CACHE", 500)))
        self.ahash_check.setChecked(bool(cfg.get("ENABLE_AHASH_PRE_FILTER", True)))
        self.incr_check.setChecked(bool(cfg.get("ENABLE_INCREMENTAL_SCAN", True)))
        self.gpu_check.setChecked(bool(cfg.get("ENABLE_GPU", True)))
        self._set_combo(self.gpu_type_combo, cfg.get("GPU_TYPE", "auto"))
        self._set_combo(self.hwaccel_combo, cfg.get("HWACCEL_METHOD", "auto"))
        self.del_permanent.setChecked(cfg.get("DELETE_METHOD", "recycle") == "permanent")
        self.del_recycle.setChecked(not self.del_permanent.isChecked())
        self.skip_list.clear()
        for name in cfg.get("SKIP_DIRS", []):
            self.skip_list.addItem(name)
        # 毛玻璃自定义背景
        self.backdrop_check.setChecked(bool(cfg.get("FROST_BACKDROP_ENABLED", False)))
        self._select_backdrop(int(cfg.get("FROST_BACKDROP_INDEX", 0)))
        self._capture_row = None
        self._load_sc_table()
        self._load_mouse_actions()
        self._update_appearance_summary()
        self._loading = False

    def _load_mouse_actions(self):
        """从配置填充鼠标操作下拉框。"""
        ma = self._cfg.get("MOUSE_ACTIONS") or {}
        if not isinstance(ma, dict):
            ma = {}
        for mid, cb in self._mouse_combos.items():
            val = ma.get(mid, "check" if mid in ("left_single",) else
                         "open" if mid == "left_double" else "explorer")
            idx = cb.findData(val)
            cb.setCurrentIndex(idx if idx >= 0 else 0)

    def _on_mouse_action_changed(self):
        """鼠标操作下拉框改动 → 立即写配置并通知扫码页重绑手势。"""
        self._cfg["MOUSE_ACTIONS"] = self._collect_mouse_actions()
        config.save(self._cfg)
        self.mouse_actions_changed.emit(dict(self._cfg["MOUSE_ACTIONS"]))

    def _collect_mouse_actions(self) -> dict:
        return {mid: cb.currentData() for mid, cb in self._mouse_combos.items()}

    @staticmethod
    def _set_combo(combo, value):
        idx = combo.findText(str(value))
        combo.setCurrentIndex(idx if idx >= 0 else 0)

    # ---- 毛玻璃自定义背景 ----

    @staticmethod
    def _backdrop_thumb(index):
        """背景缩略图 → QIcon（PIL preview 转 QImage）。

        实测单张 28-30ms（PIL 读图 + 缩放），4 张就是 112ms，而且每次进设置页
        都重算一遍。按序号缓存，进程内只付一次；首次那四张也延后到首帧之后再算。
        """
        hit = _THUMB_CACHE.get(int(index))
        if hit is not None:
            return hit
        pil = frost_backdrops.preview(index, 56, 40)
        if pil is None:
            return QIcon()
        data = pil.tobytes("raw", "RGB")
        img = QImage(data, 56, 40, 56 * 3, QImage.Format.Format_RGB888).copy()
        icon = QIcon(QPixmap.fromImage(img))
        _THUMB_CACHE[int(index)] = icon
        return icon

    def _fill_backdrop_thumbs(self):
        """把外观组 4 个背景按钮的缩略图补上（延后到首帧之后）。"""
        for i, btn in enumerate(self._backdrop_buttons):
            if btn.icon().isNull():
                btn.setIcon(self._backdrop_thumb(i))

    def _select_backdrop(self, index):
        """选中某张背景（高亮按钮）。"""
        self._backdrop_index = index
        for i, btn in enumerate(self._backdrop_buttons):
            btn.setChecked(i == index)

    def _on_backdrop_enabled(self, checked):
        self._emit_backdrop()

    def _on_backdrop_picked(self, btn_id):
        self._backdrop_index = btn_id
        self._emit_backdrop()

    def _emit_backdrop(self):
        self.frost_backdrop_changed.emit(
            self.backdrop_check.isChecked(), self._backdrop_index)

    # ---- 排除目录编辑 ----

    def _add_skip_dir(self):
        name = self.skip_edit.text().strip()
        if not name:
            return
        existing = {self.skip_list.item(i).text() for i in range(self.skip_list.count())}
        if name not in existing:
            self.skip_list.addItem(name)
        self.skip_edit.clear()

    def _remove_skip_dir(self):
        for item in self.skip_list.selectedItems():
            self.skip_list.takeItem(self.skip_list.row(item))

    def _collect_updates(self) -> dict:
        return {
            "THEME": self.theme_combo.currentData(),
            "FROST_BACKDROP_ENABLED": self.backdrop_check.isChecked(),
            "FROST_BACKDROP_INDEX": self._backdrop_index,
            "DEFAULT_THREADS": self.threads_spin.value(),
            "MAX_THUMB_CACHE": self.thumb_cache_spin.value(),
            "ENABLE_AHASH_PRE_FILTER": self.ahash_check.isChecked(),
            "ENABLE_INCREMENTAL_SCAN": self.incr_check.isChecked(),
            "ENABLE_GPU": self.gpu_check.isChecked(),
            "GPU_TYPE": self.gpu_type_combo.currentText(),
            "HWACCEL_METHOD": self.hwaccel_combo.currentText(),
            "DELETE_METHOD": "permanent" if self.del_permanent.isChecked() else "recycle",
            "SKIP_DIRS": [self.skip_list.item(i).text()
                          for i in range(self.skip_list.count())],
            "MOUSE_ACTIONS": self._collect_mouse_actions(),
        }

    # ------------------------------------------------------------- 快捷键编辑

    def _load_sc_table(self):
        """从配置填充快捷键表格。"""
        sc = self._cfg.get("SHORTCUTS") or {}
        for r, (sid, label) in enumerate(self._SHORTCUT_DEFS):
            seq = sc.get(sid, "")
            if not isinstance(seq, str):
                seq = ""
            self.sc_table.setItem(r, 0, QTableWidgetItem(label))
            item = QTableWidgetItem(seq if seq else "（未设置）")
            item.setToolTip("点击后按下新键即可绑定")
            self.sc_table.setItem(r, 1, item)

    def _on_shortcut_cell_clicked(self, row, col):
        """点击快捷键单元格 → 进入捕获态。"""
        self._load_sc_table()            # 先还原上一条占位文案
        self.sc_table.setCurrentCell(row, 1)
        self._capture_row = row
        item = self.sc_table.item(row, 1)
        if item is not None:
            item.setText(f"按下新快捷键…（Esc 取消）")

    def _sync_content_width(self):
        """正文与页头同步宽度：视口宽 - 24（滚动条+边距），超宽时钳到上限并居中。"""
        vp = self._scroll.viewport().width()
        if vp <= 0:
            return
        w = max(360, min(self._CONTENT_MAX_W, vp - 24))
        self._body.setFixedWidth(w)
        self._head_inner.setFixedWidth(w)

    def eventFilter(self, obj, event):
        # 视口尺寸变化 → 重算正文宽度（保持居中与限宽）
        if obj is self._scroll.viewport() and event.type() == QEvent.Type.Resize:
            self._sync_content_width()
        # 表格聚焦时捕获按键（含 viewport 层级）
        sc = getattr(self, "sc_table", None)   # 分批构建期间可能还没建
        if sc is not None and obj in (sc, sc.viewport()) \
                and event.type() == QEvent.Type.KeyPress:
            if self._capture_row is not None:
                self._handle_capture(event)
                return True
        return super().eventFilter(obj, event)

    def _handle_capture(self, event):
        key = event.key()
        # 忽略纯修饰键（不构成快捷键）
        if key in (Qt.Key.Key_Control, Qt.Key.Key_Shift, Qt.Key.Key_Alt,
                   Qt.Key.Key_Meta, Qt.Key.Key_CapsLock, Qt.Key.Key_NumLock,
                   Qt.Key.Key_ScrollLock, Qt.Key.Key_unknown):
            return
        if key == Qt.Key.Key_Escape:
            self._cancel_capture()
            return
        seq = QKeySequence(event.keyCombination())
        text = seq.toString(QKeySequence.SequenceFormat.PortableText)
        if not text:
            self._cancel_capture()
            return
        self._apply_shortcut(self._capture_row, text)

    def _cancel_capture(self):
        self._capture_row = None
        self._load_sc_table()

    def _apply_shortcut(self, row, text):
        """绑定键位 → 写配置 → 发信号让扫码页即时重绑。"""
        sid = self._SHORTCUT_DEFS[row][0]
        sc = dict(self._cfg.get("SHORTCUTS") or {})
        # 同一键位若已被其他功能占用，先解除占用
        for other_sid, seq in sc.items():
            if seq == text and other_sid != sid:
                sc[other_sid] = ""
        sc[sid] = text
        self._cfg["SHORTCUTS"] = sc
        config.save(self._cfg)
        self._capture_row = None
        self._load_sc_table()
        self.shortcuts_changed.emit(dict(sc))

    def _save(self):
        """立即落盘（去抖计时器还在跑时也可以直接调用）。"""
        self._save_timer.stop()
        self._autosave()

    def _reset_default(self):
        ret = QMessageBox.question(
            self, "确认恢复默认",
            "确定要恢复所有设置为默认值吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if ret != QMessageBox.StandardButton.Yes:
            return
        self._cfg = config.load()
        # 用默认配置整体覆盖
        for k, v in config.DEFAULT_CONFIG.items():
            if k == 'COLORS':
                continue
            self._cfg[k] = v
        config.save(self._cfg)
        self._load_from_cfg()
        # 主题跟着 DEFAULT_CONFIG["THEME"] 回退，不能写死 "dark"：
        # 默认值其实是 frost_light，写死深色会让"界面深色 / 配置毛玻璃浅"打起来，
        # 重启又跳回去，期间任何一次自动保存都会把当前深色悄悄丢掉。
        self._apply_theme(config.DEFAULT_CONFIG.get("THEME", "frost_light"))
        self._update_save_status()
        Toast.popup(self.window(), "已恢复默认设置", "success")

    # ------------------------------------------------------------- 主题

    def _on_theme_changed(self, index):
        # 载入配置时组合框也会发 currentIndexChanged，此时不该真的切主题
        # （否则每次进设置页都会按配置色板重刷一遍，白跑一次动画）
        if self._loading:
            return
        theme = self.theme_combo.itemData(index)
        self._apply_theme(theme)
        self._update_appearance_summary()

    # 主题 key → 摘要里的纯文本名（组合框带 emoji，摘要行只放文字更干净）
    _THEME_NAMES = {"dark": "深色", "light": "浅色",
                    "frost_light": "毛玻璃·浅", "frost_dark": "毛玻璃·深"}

    def _update_appearance_summary(self):
        """折叠外观分组后，标题行仍能看出当前主题。"""
        if not hasattr(self, "_appearance_sec"):
            return
        key = self.theme_combo.currentData()
        self._appearance_sec.set_summary(self._THEME_NAMES.get(key, ""))

    def _apply_theme(self, theme):
        # 主题切换只发信号，由 MainWindow.set_theme 统一负责（重建窗口壳 + 快照交叉淡化）。
        # 以前这里还先调了一次 self._tm.apply(theme) 带动画，结果一次切换刷两遍全量 QSS，
        # 而且那个动画会把毛玻璃底色的 alpha 抹掉（见 theme_manager._lerp_color 注释）。
        self.theme_changed.emit(theme)

    def page_activated(self):
        """切到本页时重载配置（可能被其他页面/外部修改）。"""
        if not getattr(self, "_sections_ready", False):
            return   # 首进时分组还在分拍构建，_finish_build 会自己载入
        self._cfg = config.load()
        self._load_from_cfg()
        self._apply_saved_folds()
        self._update_save_status()
