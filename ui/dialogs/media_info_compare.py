# -*- coding: utf-8 -*-
"""MediaInfo 风格元数据查看/对比：可嵌入页面，也可作为独立大窗口。

- MediaInfoCompareView：文件胶囊 + 搜索/只看差异 + 字段 × 文件 对齐表 + 状态栏；
  拖入/添加文件即可查看，再拖入自动追加成左右分屏（最多 5 个文件）。
- MediaInfoCompareWindow：非模态大窗口，供扫描页"详细对比"使用。

数据仍来自 core.media_info.MediaInfoAnalyzer（pymediainfo + 随包 MediaInfo.dll），
不依赖外部 MediaInfo 图形程序；解析放在后台线程，避免大视频卡住界面。
"""
import csv
import os

from PyQt6.QtCore import QEvent, QModelIndex, Qt, QThread, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QKeySequence, QPalette, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QPushButton, QScrollArea, QSizePolicy, QStackedWidget,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from core.fileutils import IMAGE_EXTS, VIDEO_EXTS
from core.media_info import MediaInfoAnalyzer
from ..icons import bind_icon
from ..widgets.drop_support import DropPathsMixin
from ..widgets.empty_state import EmptyState
from ..widgets.toast import Toast
from ..widgets.diff_style import analyze_values, apply_group_style

MAX_FILES = 5

# 没有父窗口时保留一个常驻窗口引用，避免被 Python 回收
_ORPHAN_WINDOW = None

# 轨道分区：显示顺序 + 中文名（MediaInfo 原始 track_type 为英文）
_SECTIONS = [
    ("General", "常规"),
    ("Video", "视频"),
    ("Audio", "音频"),
    ("Text", "字幕"),
    ("Subtitle", "字幕"),
    ("Caption", "字幕"),
    ("Image", "图像"),
    ("Menu", "菜单"),
    ("Data", "数据"),
    ("3D Video", "3D 视频"),
    ("Panorama", "全景视频"),
]
_SECTION_ORDER = {key: i for i, (key, _) in enumerate(_SECTIONS)}
_SECTION_LABEL = dict(_SECTIONS)
_MEDIA_FILTER = "媒体文件 (" + " ".join(
    "*" + e for e in (VIDEO_EXTS + IMAGE_EXTS +
                      [".mp3", ".flac", ".wav", ".aac", ".m4a", ".ogg", ".srt", ".ass"])) + ");;所有文件 (*.*)"


def _section_label(key):
    return _SECTION_LABEL.get(key, key)


class _ParseWorker(QThread):
    """后台解析：逐个文件调用 MediaInfoAnalyzer.parse_file。"""

    progress = pyqtSignal(int, int, str)   # token, 已完成数, 当前文件名
    done = pyqtSignal(int, list)           # token, [data or None, ...]

    def __init__(self, paths, token, parent=None):
        super().__init__(parent)
        self._paths = list(paths)
        self._token = token

    def run(self):
        # 在子线程里创建分析器：其内部持有模块级锁，多线程调用是安全的
        analyzer = MediaInfoAnalyzer()
        results = []
        total = len(self._paths)
        for i, path in enumerate(self._paths):
            self.progress.emit(self._token, i, os.path.basename(path))
            try:
                results.append(analyzer.parse_file(path))
            except Exception:
                results.append(None)
        self.progress.emit(self._token, total, "")
        self.done.emit(self._token, results)


class MediaInfoCompareView(DropPathsMixin, QWidget):
    """字段 × 文件 的详细对比视图（最多 5 列），页面与大窗口共用。"""

    files_changed = pyqtSignal(int)     # 当前文件数
    parsed = pyqtSignal(int, int)       # 成功数, 总数

    def __init__(self, parent=None):
        super().__init__(parent)
        self._paths = []
        self._token = 0
        self._worker = None
        self._datas = []
        self._rows = []          # [(section_item, child_item, is_diff, hay), ...]
        self._row_info = {}      # id(child_item) -> analyze_values 详情
        self._shown_rows = 0
        self._parsing = False
        self._pending = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        self._stack = QStackedWidget()
        root.addWidget(self._stack, 1)

        # ---- 空状态（拖入引导） ----
        self._empty = EmptyState(
            "file-info", "拖入文件查看元数据",
            f"拖入文件即可添加，再次拖入自动加入对比，最多 {MAX_FILES} 个文件；"
            "支持图片、视频、音频与字幕文件。")
        self._empty.add_action("选择文件", self.choose_files, primary=True)
        self._stack.addWidget(self._empty)

        # ---- 对比区 ----
        content = QWidget()
        cl = QVBoxLayout(content)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(8)

        tools = QHBoxLayout()
        tools.setSpacing(8)
        self._search = QLineEdit()
        self._search.setPlaceholderText("搜索字段名、值或轨道…")
        self._search.setClearButtonEnabled(True)
        self._search.setMinimumWidth(220)
        self._search.setMaximumWidth(360)
        self._search.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        # 不让输入框自己吞掉文件拖放：拖到搜索框也应交给整页/窗口处理
        self._search.setAcceptDrops(False)
        self._search.textChanged.connect(self._apply_filter)
        tools.addWidget(self._search)
        self._only_diff = QCheckBox("只看差异")
        self._only_diff.setToolTip("默认包含“部分文件缺字段”的差异；下方“含缺失”可切换严格值差异")
        self._only_diff.toggled.connect(self._on_only_diff_toggled)
        tools.addWidget(self._only_diff)
        self._include_missing = QCheckBox("含缺失")
        self._include_missing.setChecked(True)
        self._include_missing.setEnabled(False)
        self._include_missing.setToolTip("勾选：缺失不一致也显示；取消：仅显示非空值本身不同的字段")
        self._include_missing.toggled.connect(self._apply_filter)
        tools.addWidget(self._include_missing)
        self._minority_check = QCheckBox("突出少数值")
        self._minority_check.setChecked(True)
        self._minority_check.setToolTip("圆点同色代表值相同；有明确多数值时加亮少数派")
        self._minority_check.toggled.connect(self._restyle_rows)
        tools.addWidget(self._minority_check)
        self._btn_copy = QPushButton("复制选中")
        bind_icon(self._btn_copy, "file")
        self._btn_copy.setToolTip("复制选中字段行（Ctrl+C）")
        self._btn_copy.clicked.connect(self.copy_selection)
        tools.addWidget(self._btn_copy)
        tools.addStretch(1)
        cl.addLayout(tools)

        self._chip_scroll = QScrollArea()
        self._chip_scroll.setObjectName("ChipScroll")
        self._chip_scroll.setWidgetResizable(True)
        self._chip_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._chip_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._chip_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._chip_scroll.setFixedHeight(48)
        self._chip_host = QWidget()
        self._chip_lay = QHBoxLayout(self._chip_host)
        self._chip_lay.setContentsMargins(0, 0, 4, 0)
        self._chip_lay.setSpacing(6)
        self._chip_scroll.setWidget(self._chip_host)
        cl.addWidget(self._chip_scroll)

        self._tree = QTreeWidget()
        self._tree.setRootIsDecorated(True)
        self._tree.setAlternatingRowColors(True)
        self._tree.setUniformRowHeights(True)
        self._tree.setWordWrap(False)
        self._tree.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        header = self._tree.header()
        header.setStretchLastSection(True)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        cl.addWidget(self._tree, 1)

        self._status = QLabel("")
        self._status.setProperty("role", "caption")
        cl.addWidget(self._status)

        self._stack.addWidget(content)
        self._refresh_mode()

        self._copy_shortcut = QShortcut(QKeySequence("Ctrl+C"), self._tree)
        self._copy_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        self._copy_shortcut.activated.connect(self.copy_selection)
        self.install_drop(self._on_drop_files, f"松开即可添加媒体文件（最多 {MAX_FILES} 个）")

        # 应用退出时等解析线程收尾（窗口/页面两种宿主都覆盖）
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    # ------------------------------------------------------------- 文件集合

    def paths(self):
        return list(self._paths)

    def set_files(self, paths):
        """替换对比文件：去重、截断到 5 个，然后重新解析。"""
        out = self._dedupe(paths)
        if len(out) > MAX_FILES:
            Toast.popup(self, f"最多同时对比 {MAX_FILES} 个文件，已取前 {MAX_FILES} 个", "warning")
            out = out[:MAX_FILES]
        self._paths = out
        self._reload()

    def add_paths(self, paths):
        """追加文件（拖入用）：返回实际新增数量。"""
        incoming = self._dedupe(paths)
        existing = set(self._paths)
        fresh = [p for p in incoming if p not in existing]
        if not fresh:
            return 0
        merged = self._paths + fresh
        truncated = len(merged) > MAX_FILES
        if truncated:
            merged = merged[:MAX_FILES]
        self._paths = merged
        self._reload()
        if truncated:
            Toast.popup(self, f"最多同时对比 {MAX_FILES} 个文件，超出部分未加入", "warning")
        return len(merged) - len(existing)

    @staticmethod
    def _dedupe(paths):
        seen, out = set(), []
        for p in paths or []:
            p = str(p or "")
            if not p or p in seen:
                continue
            seen.add(p)
            out.append(p)
        return out

    def choose_files(self):
        if len(self._paths) >= MAX_FILES:
            Toast.popup(self, f"最多同时对比 {MAX_FILES} 个文件", "warning")
            return
        files, _sel = QFileDialog.getOpenFileNames(self, "选择要查看元数据的文件", "", _MEDIA_FILTER)
        if files:
            self.add_paths(files)

    def remove_file(self, path):
        self._paths = [p for p in self._paths if p != path]
        self._reload()

    def clear(self):
        self._paths = []
        self._reload()

    def _refresh_mode(self):
        self._stack.setCurrentIndex(1 if self._paths else 0)
        self.files_changed.emit(len(self._paths))

    def _refresh_chips(self):
        while self._chip_lay.count():
            it = self._chip_lay.takeAt(0)
            w = it.widget() if it else None
            if w is not None:
                w.deleteLater()
        for p in self._paths:
            name = os.path.basename(p)
            if len(name) > 28:          # 长文件名截断，避免胶囊把整行撑出横向滚动
                name = name[:25] + "…"
            chip = QPushButton(f"{name}  ×")
            chip.setProperty("role", "filter")
            bind_icon(chip, "file")
            chip.setToolTip(f"{p}\n点击移除这个文件")
            chip.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
            chip.clicked.connect(lambda _=False, _p=p: self.remove_file(_p))
            self._chip_lay.addWidget(chip)
        self._chip_lay.addStretch(1)
        need = sum(self._chip_lay.itemAt(i).widget().sizeHint().width()
                   for i in range(self._chip_lay.count() - 1) if self._chip_lay.itemAt(i).widget())
        need += max(0, len(self._paths) - 1) * 6 + 12
        self._chip_host.setMinimumWidth(need if self._paths else 0)

    # ------------------------------------------------------------- 解析

    def _reload(self):
        """重建列并异步解析；解析期间显示占位行。"""
        self._refresh_mode()
        self._refresh_chips()
        self._token += 1
        token = self._token
        self._datas = []
        self._rows = []
        if self._worker is not None and self._worker.isRunning():
            # 上一轮还在跑：不并发开新线程，等它结束后由 _cleanup_worker 重来
            self._pending = True
            self._status.setText("解析中…")
            return
        self._pending = False
        self._rebuild_columns()
        self._tree.clear()
        if not self._paths:
            self._status.setText("")
            return
        self._show_placeholder("解析中…")
        self._status.setText("解析中…")
        self._parsing = True
        worker = _ParseWorker(self._paths, token, parent=self)
        worker.progress.connect(self._on_progress)
        worker.done.connect(self._on_done)
        worker.finished.connect(lambda w=worker: self._cleanup_worker(w))
        self._worker = worker
        worker.start()

    def _cleanup_worker(self, worker):
        if self._worker is worker:
            self._worker = None
        worker.deleteLater()
        if getattr(self, "_pending", False):
            self._pending = False
            self._reload()

    def _on_progress(self, token, done, name):
        if token != self._token or not self._paths:
            return
        total = len(self._paths)
        self._status.setText(f"解析中 {done}/{total}…" if name else f"解析完成 {total}/{total}")

    def _on_done(self, token, datas):
        self._parsing = False
        if token != self._token:
            return
        self._datas = datas
        self._rebuild_columns()
        self._build_rows()
        failed = sum(1 for d in datas if not d)
        text = f"已解析 {len(datas) - failed}/{len(datas)} 个文件"
        if failed:
            text += f"，{failed} 个解析失败"
        self._status.setText(text)
        if not self._rows:
            self._show_placeholder("没有可显示的元数据：文件可能不受支持、已损坏或被占用")
        self._apply_filter()
        self.parsed.emit(len(datas) - failed, len(datas))

    # ------------------------------------------------------------- 构建

    def _rebuild_columns(self):
        labels = ["字段"] + [os.path.basename(p) for p in self._paths]
        self._tree.setColumnCount(len(labels))
        self._tree.setHeaderLabels(labels)
        header = self._tree.header()
        # 字段列固定可拖拽；文件列等宽均分剩余宽度，5 个文件也能一屏看全
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self._tree.setColumnWidth(0, 230)
        for i, p in enumerate(self._paths, start=1):
            header.setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch)
            headerItem = self._tree.headerItem()
            if headerItem is not None:
                headerItem.setToolTip(i, p)

    def _span_row(self, item):
        """让一行横跨所有列（分区标题/占位行）。"""
        row = self._tree.indexOfTopLevelItem(item)
        if row >= 0:
            self._tree.setFirstColumnSpanned(row, QModelIndex(), True)

    def _show_placeholder(self, text):
        item = QTreeWidgetItem([text])
        item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self._tree.addTopLevelItem(item)
        self._span_row(item)

    def _build_rows(self):
        """把 [data...] 合并成 分区 → 字段 → 各文件值 的树。"""
        self._tree.clear()
        self._rows = []
        self._row_info = {}
        n = len(self._datas)
        if n == 0:
            self._show_placeholder("添加文件开始对比")
            return

        sections = []
        for data in self._datas:
            if not data:
                continue
            for key in data.get("tracks", {}):
                if key not in sections:
                    sections.append(key)
        sections.sort(key=lambda k: (_SECTION_ORDER.get(k, 99), k))

        for key in sections:
            label = _section_label(key)
            sec_item = QTreeWidgetItem([f"{label}  {key}" if label != key else key])
            f = QFont(sec_item.font(0))
            f.setBold(True)
            sec_item.setFont(0, f)
            sec_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            pal = QApplication.palette()
            sec_item.setBackground(0, pal.brush(QPalette.ColorRole.AlternateBase))
            sec_item.setForeground(0, pal.brush(QPalette.ColorRole.Text))
            self._tree.addTopLevelItem(sec_item)
            self._span_row(sec_item)

            # 字段并集（保持首次出现顺序）
            fields = []
            for data in self._datas:
                props = (data or {}).get("tracks", {}).get(key, {})
                for name in props:
                    if name not in fields:
                        fields.append(name)

            for name in fields:
                values = []
                for data in self._datas:
                    props = (data or {}).get("tracks", {}).get(key, {})
                    values.append(props.get(name))
                info = analyze_values(values)
                is_diff = info["is_diff"]
                child = QTreeWidgetItem([name] + [("—" if v in (None, "") else str(v))
                                                  for v in values])
                pal = QApplication.palette()
                child.setToolTip(0, f"{label} · {name}\n{info['summary']}")
                for col_idx in range(len(values)):
                    apply_group_style(child, col_idx, info, pal,
                                      self._minority_check.isChecked())
                sec_item.addChild(child)
                hay = f"{label} {key} {name} " + " ".join(str(v) for v in values if v)
                self._row_info[id(child)] = info
                self._rows.append((sec_item, child, is_diff, hay.lower()))
            sec_item.setExpanded(True)

    # ------------------------------------------------------------- 过滤

    def _apply_filter(self):
        kw = self._search.text().strip().lower()
        only_diff = self._only_diff.isChecked()
        shown = diffs = 0
        visible_sections = set()
        inc_missing = self._include_missing.isChecked()
        vdiff_shown = mdiff_shown = 0
        for sec, child, is_diff, hay in self._rows:
            info = self._row_info.get(id(child), {})
            diff_ok = (info.get("is_diff", is_diff) if inc_missing
                       else info.get("value_diff", False))
            ok = (not only_diff or diff_ok) and (not kw or kw in hay)
            child.setHidden(not ok)
            if ok:
                shown += 1
                if info.get("value_diff"):
                    vdiff_shown += 1
                    diffs += 1
                if info.get("missing_diff") and not info.get("value_diff"):
                    mdiff_shown += 1
                    diffs += 1
                elif is_diff and not info:
                    diffs += 1
                visible_sections.add(id(sec))
        for i in range(self._tree.topLevelItemCount()):
            item = self._tree.topLevelItem(i)
            if item.childCount() > 0:
                item.setHidden(id(item) not in visible_sections)
        self._shown_rows = shown
        if self._rows and not self._parsing:
            base = self._status.text().split(" · ")[0]
            if shown == 0:
                self._status.setText(f"{base} · 无匹配字段（可关闭“只看差异”或清空搜索）")
            else:
                extra = f"（值不同 {vdiff_shown} · 纯缺失 {mdiff_shown}）" if only_diff and diffs else ""
                self._status.setText(f"{base} · 字段 {shown} · 差异 {diffs}{extra}")

    def _on_only_diff_toggled(self, checked):
        self._include_missing.setEnabled(bool(checked))
        self._apply_filter()

    def _restyle_rows(self):
        pal = QApplication.palette()
        hm = self._minority_check.isChecked()
        for _sec, child, _d, _h in self._rows:
            info = self._row_info.get(id(child))
            if info:
                for col_idx in range(len(self._paths)):
                    apply_group_style(child, col_idx, info, pal, hm)

    def _on_drop_files(self, paths):
        files = [p for p in paths or [] if os.path.isfile(p)]
        dirs = len(paths or []) - len(files)
        if not files:
            Toast.popup(self, "请拖入媒体文件（暂不支持文件夹）", "warning")
            return
        if self.add_paths(files) == 0:
            Toast.popup(self, "这些文件已在对比列表中", "info")
        elif dirs:
            Toast.popup(self, f"已加入文件，{dirs} 个文件夹已忽略", "info")

    def copy_selection(self):
        selected = {item for item in self._tree.selectedItems() if item.childCount() == 0}
        ordered = [(sec.text(0), child) for sec, child, _d, _h in self._rows if child in selected]
        if not ordered:
            Toast.popup(self, "请先点击要复制的字段行", "info")
            return
        lines = ["分区\t字段\t" + "\t".join(os.path.basename(p) for p in self._paths)]
        for sec_name, child in ordered:
            vals = [child.text(c) for c in range(1, len(self._paths) + 1)]
            lines.append("\t".join([sec_name, child.text(0)] + vals))
        QApplication.clipboard().setText("\n".join(lines))
        Toast.popup(self, f"已复制 {len(ordered)} 行", "success")

    def changeEvent(self, event):
        if event.type() == QEvent.Type.PaletteChange and self._datas:
            self._build_rows()
            self._apply_filter()
        super().changeEvent(event)

    # ------------------------------------------------------------- 导出

    def export(self):
        if not self._datas:
            Toast.popup(self, "没有可导出的内容", "info")
            return
        if not self._shown_rows:
            Toast.popup(self, "当前筛选没有可导出的字段", "info")
            return
        default = os.path.join(os.path.expanduser("~"), "媒体信息对比.txt")
        path, _sel = QFileDialog.getSaveFileName(
            self, "导出媒体信息对比", default, "制表符文本 (*.txt);;CSV (*.csv)")
        if not path:
            return
        try:
            def _cell(v):
                """单元格去掉制表符/换行，避免破坏表格结构。"""
                return str(v).replace("\t", " ").replace("\r", " ").replace("\n", " ")

            # 选 CSV 就写逗号分隔，选 TXT 写制表符分隔
            is_csv = path.lower().endswith(".csv")
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                writer = csv.writer(f, delimiter="," if is_csv else "\t", lineterminator="\n")
                writer.writerow(["分区", "字段"] + [os.path.basename(p) for p in self._paths])
                for i in range(self._tree.topLevelItemCount()):
                    sec = self._tree.topLevelItem(i)
                    if sec.childCount() == 0 or sec.isHidden():
                        continue
                    sec_name = sec.text(0).split("  ")[0]
                    for j in range(sec.childCount()):
                        row = sec.child(j)
                        if row.isHidden():
                            continue
                        writer.writerow([_cell(sec_name), _cell(row.text(0))] +
                                        [_cell(row.text(c))
                                         for c in range(1, len(self._paths) + 1)])
        except OSError as e:
            Toast.popup(self, f"导出失败：{e}", "warning")
            return
        Toast.popup(self, f"已导出对比表（{os.path.basename(path)}）", "success")

    # ------------------------------------------------------------- 生命周期

    def shutdown(self):
        """控件销毁前等待解析线程收尾（调用方负责在 close/destroy 时触发）。"""
        if self._worker is not None and self._worker.isRunning():
            self._worker.wait(5000)


class MediaInfoCompareWindow(QDialog):
    """独立非模态大窗口：包一层标题与操作按钮，主体复用 MediaInfoCompareView。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("媒体信息详细对比")
        self.setModal(False)
        self.resize(1320, 820)
        self.setMinimumSize(900, 560)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel("媒体信息详细对比")
        title.setProperty("role", "title")
        head.addWidget(title)
        self._count = QLabel("")
        self._count.setProperty("role", "caption")
        head.addWidget(self._count)
        head.addStretch(1)
        self._btn_add = QPushButton("添加文件")
        bind_icon(self._btn_add, "plus")
        self._btn_add.setProperty("role", "primary")
        self._btn_add.clicked.connect(self._choose)
        self._btn_clear = QPushButton("清空")
        bind_icon(self._btn_clear, "trash")
        self._btn_clear.clicked.connect(lambda: self.view.clear())
        self._btn_export = QPushButton("导出表格")
        bind_icon(self._btn_export, "export")
        self._btn_export.clicked.connect(lambda: self.view.export())
        btn_close = QPushButton("关闭")
        bind_icon(btn_close, "close")
        btn_close.clicked.connect(self.close)
        for b in (self._btn_add, self._btn_clear, self._btn_export, btn_close):
            head.addWidget(b)
        lay.addLayout(head)

        sub = QLabel("圆点同色代表值相同，多数对少数时突出少数值；默认将部分缺失计入差异。支持拖入、搜索、只看差异与导出。")
        sub.setProperty("role", "caption")
        lay.addWidget(sub)
        hair = QFrame()
        hair.setProperty("role", "hairline")
        hair.setFixedHeight(1)
        lay.addWidget(hair)

        self.view = MediaInfoCompareView(self)
        self.view.files_changed.connect(self._on_files_changed)
        lay.addWidget(self.view, 1)

        self._on_files_changed(0)

    def _choose(self):
        self.view.choose_files()

    def _on_files_changed(self, n):
        self._count.setText(f"{n} / {MAX_FILES} 个文件" if n else "尚未添加文件")
        self._btn_clear.setEnabled(n > 0)
        self._btn_export.setEnabled(n > 0)
        self._btn_add.setEnabled(n < MAX_FILES)

    def set_files(self, paths):
        self.view.set_files(paths)

    def closeEvent(self, event):
        # 不在关窗路径 worker.wait(5000)：大文件解析中点关闭会卡住主线程。
        # 窗口关闭只是隐藏（可复用），真正退出由 aboutToQuit -> shutdown 等线程。
        super().closeEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)


def show_media_info_compare(parent, paths=None):
    """打开（复用）详细对比窗口；parent 为空时退回一个常驻独立窗口。"""
    global _ORPHAN_WINDOW
    if parent is None:
        win = _ORPHAN_WINDOW
        try:
            if win is not None:
                win.isVisible()
        except RuntimeError:
            win = None
        if win is None:
            win = MediaInfoCompareWindow(None)
            _ORPHAN_WINDOW = win
    else:
        win = getattr(parent, "_media_info_compare_win", None)
        if win is not None:
            try:
                win.isVisible()
            except RuntimeError:
                win = None
        if win is None:
            win = MediaInfoCompareWindow(parent)
            try:
                parent._media_info_compare_win = win
            except Exception:
                pass
    if paths:
        win.set_files(paths)
    win.show()
    win.raise_()
    win.activateWindow()
    return win
