# -*- coding: utf-8 -*-
"""媒体元数据快速对比面板：卡片外观 + 共享行模型，字段横向严格逐行对齐。

设计要点：
- 复用 MediaInfoAnalyzer 解析与相似度算法，后台线程解析、token 丢弃过期结果；
- 各文件仍是一张卡片（CompareCard），但卡片内 QTableWidget 共享同一行序列、固定行高，
  滚动条按像素值同步（不再按比例映射），任一字段在所有卡片里严格同一 y 坐标；
- 缺失与有值不一致计入差异，并支持“含缺失”开关区分纯值不同；
- 相同非缺失值用同色圆点归组；存在多数值时突出少数派；
- 底部除平均相似度外，给出最高/最低配对与内部高相似分组提示。
"""
import logging
import os
import threading

from PyQt6.QtCore import (
    QEvent, QEasingCurve, QParallelAnimationGroup, QPropertyAnimation, Qt, QTimer,
    QVariantAnimation, pyqtSignal,
)
from PyQt6.QtGui import QBrush, QColor, QFont, QPalette
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QFrame, QGraphicsOpacityEffect, QHBoxLayout,
    QHeaderView, QLabel, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from core.fileutils import IMAGE_EXTS, VIDEO_EXTS
from core.media_info import MediaInfoAnalyzer
from ..icons import bind_icon
from ..theme.tokens import MOTION
from .diff_style import analyze_values, apply_group_style, _blend
from .drop_support import DropPathsMixin
from .empty_state import EmptyState
from .gradient_progressbar import GradientProgressBar
from .toast import Toast

FAST_MS = MOTION["fast"]
SLOW_MS = MOTION["slow"]
logger = logging.getLogger("dupfinder")

_MAX_FILES = 4
_DIFF_FG = "#E53950"
_OK_FG = "#43A047"
_SIM_COLORS = ((90.0, "#43A047"), (70.0, "#FB8C00"), (0.0, _DIFF_FG))

_TRACK_ORDER = ["General", "Video", "Audio", "Image", "Text", "Subtitle",
                "Caption", "Menu", "Chapters", "Data", "3D Video", "Panorama"]
_TRACK_META = {
    "General": "常规", "Video": "视频", "Audio": "音频", "Text": "字幕",
    "Subtitle": "字幕", "Caption": "字幕", "Image": "图像", "Menu": "菜单",
    "Chapters": "章节", "Data": "数据", "3D Video": "3D 视频", "Panorama": "全景视频",
}
_MEDIA_FILTER = "媒体文件 (" + " ".join(
    "*" + e for e in (VIDEO_EXTS + IMAGE_EXTS +
                      [".mp3", ".flac", ".wav", ".aac", ".m4a", ".ogg", ".srt", ".ass"])) + ");;所有文件 (*.*)"

_SEC_ROW_H = 32
_FIELD_ROW_H = 30


class _SlideHost(QWidget):
    """卡片手动托管容器：给滑入动画提供 y 偏移，平时铺满父布局。"""

    def __init__(self, card: QWidget, parent=None):
        super().__init__(parent)
        self._offset = 0
        self._card = card
        card.setParent(self)

    def set_slide_offset(self, y):
        self._offset = max(0, int(y))
        self._relayout()

    def resizeEvent(self, event):
        self._relayout()
        super().resizeEvent(event)

    def _relayout(self):
        self._card.setGeometry(0, self._offset, self.width(), max(0, self.height() - self._offset))


def similarity_structure(paths, sims, threshold_pct=85.0):
    """纯函数：把两两相似度序列整理为最高/最低配对与“内部高相似分组”提示。

    只描述相似度分布结构，不把它等同于文件字节/内容上的真实重复簇。
    """
    pairs = [(i, j) for i in range(len(paths)) for j in range(i + 1, len(paths))]
    if not pairs or len(sims) != len(pairs):
        return ""
    scores = [max(0.0, min(100.0, float(s) * 100.0)) for s in sims]

    def short(p):
        n = os.path.basename(p)
        return n if len(n) <= 14 else n[:6] + "…" + n[-7:]

    names = [short(p) for p in paths]
    lo_i = min(range(len(scores)), key=lambda k: scores[k])
    hi_i = max(range(len(scores)), key=lambda k: scores[k])
    i_lo, j_lo = pairs[lo_i]
    i_hi, j_hi = pairs[hi_i]
    if scores[hi_i] - scores[lo_i] < 4.0:
        head = f"两两接近（约 {scores[lo_i]:.0f}%）"
    else:
        head = (f"最高 {scores[hi_i]:.0f}%（{names[i_hi]} ↔ {names[j_hi]}） · "
                f"最低 {scores[lo_i]:.0f}%（{names[i_lo]} ↔ {names[j_lo]}）")

    # 贪心完全连接分组：组内每一对相似度都达到 threshold_pct，杜绝链式串联误报
    remaining = list(range(len(paths)))
    groups = []
    while remaining:
        seed = remaining.pop(0)
        g = [seed]
        keep = []
        for idx in remaining:
            if all(scores[pairs.index((min(idx, m), max(idx, m)))] >= threshold_pct for m in g):
                g.append(idx)
            else:
                keep.append(idx)
        groups.append(g)
        remaining = keep
    sizes = sorted((len(g) for g in groups), reverse=True)
    if 1 < len(groups) < len(paths):
        head += f" ｜ 内部 ≥{int(threshold_pct)}% 分组：{'+'.join(str(s) for s in sizes)} 个文件"
    tip = "\n".join(
        f"{os.path.basename(paths[i])} ↔ {os.path.basename(paths[j])}：{s:.1f}%"
        for (i, j), s in zip(pairs, scores))
    return head, tip


class MediaComparePanel(QWidget):
    """媒体元数据快速对比面板（卡片容器 + 共享行模型）。"""

    _rendered = pyqtSignal(int, list, list, list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._analyzer = MediaInfoAnalyzer()
        self._token = 0
        self._files = []
        self._datas = []
        self._diff_rows = set()
        self._only_diff = False
        self._include_missing = True
        self._all_rows = []      # [(track_key, prop, values, info), ...]
        self._cols = []          # [(host, card, title, QTableWidget), ...]
        self._syncing_scroll = False
        self._anims = []
        self._anim_gen = 0
        self._skel_timer = QTimer(self)
        self._skel_timer.setSingleShot(True)
        self._skel_timer.timeout.connect(self._show_skeletons)
        self._build_ui()
        self._rendered.connect(self._render)

    # ---------------------------------------------------------- UI

    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        top_wrap = QWidget()
        top = QHBoxLayout(top_wrap)
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)
        self._file_label = QLabel("未选择文件")
        self._file_label.setProperty("role", "caption")
        self._file_label.setWordWrap(True)
        top.addWidget(self._file_label, 1)
        self._diff_label = QLabel("")
        self._diff_label.setProperty("role", "badge")
        top.addWidget(self._diff_label)
        self._only_diff_check = QCheckBox("仅显示不同项")
        self._only_diff_check.setToolTip("默认包含“部分文件缺字段”的差异；可配右侧开关调整")
        self._only_diff_check.toggled.connect(self._on_only_diff_toggled)
        top.addWidget(self._only_diff_check)
        self._include_missing_check = QCheckBox("含缺失")
        self._include_missing_check.setChecked(True)
        self._include_missing_check.setEnabled(False)
        self._include_missing_check.setToolTip("勾选：部分有值、部分缺失也算不同；取消：只看非空值本身不同")
        self._include_missing_check.toggled.connect(self._on_include_missing_toggled)
        top.addWidget(self._include_missing_check)
        lay.addWidget(top_wrap)
        self._top_wrap = top_wrap

        self._col_wrap = QWidget()
        self._col_lay = QHBoxLayout(self._col_wrap)
        self._col_lay.setContentsMargins(0, 0, 0, 0)
        self._col_lay.setSpacing(10)
        lay.addWidget(self._col_wrap, 1)

        bottom_wrap = QWidget()
        bl = QVBoxLayout(bottom_wrap)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(4)
        brow = QHBoxLayout()
        brow.setSpacing(10)
        self._sim_bar = GradientProgressBar()
        brow.addWidget(self._sim_bar, 1)
        self._sim_label = QLabel("—")
        self._sim_label.setMinimumWidth(145)
        self._sim_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        brow.addWidget(self._sim_label)
        bl.addLayout(brow)
        self._sim_detail = QLabel("")
        self._sim_detail.setProperty("role", "caption")
        self._sim_detail.setWordWrap(True)
        bl.addWidget(self._sim_detail)
        lay.addWidget(bottom_wrap)
        self._bottom_wrap = bottom_wrap

        self._empty = EmptyState(
            "search", "还没有选择对比文件",
            "在结果列表选中一组重复文件，这里会并排展示它们的元数据，"
            "并高亮出各文件之间不一致的字段。")
        lay.addWidget(self._empty, 1)
        self._set_empty(True)

    def _set_empty(self, empty: bool):
        self._empty.setVisible(empty)
        self._top_wrap.setVisible(not empty)
        self._col_wrap.setVisible(not empty)
        self._bottom_wrap.setVisible(not empty)

    def _ensure_cols(self, count):
        while len(self._cols) < count:
            card = QFrame(objectName="CompareCard")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(0, 0, 0, 0)
            cl.setSpacing(0)
            title = QLabel("")
            title.setObjectName("CompareCardTitle")
            table = QTableWidget()
            table.setObjectName("CompareTable")
            table.setColumnCount(2)
            table.horizontalHeader().setVisible(False)
            table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
            table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            table.setWordWrap(False)
            table.setVerticalScrollMode(QTableWidget.ScrollMode.ScrollPerPixel)
            table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
            table.setShowGrid(False)
            table.verticalHeader().setVisible(False)
            table.verticalHeader().setDefaultSectionSize(_FIELD_ROW_H)
            table.horizontalHeader().setStretchLastSection(True)
            table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
            table.setColumnWidth(0, 128)
            table.itemDoubleClicked.connect(self._copy_cell)
            self._hook_scroll_sync(table)
            cl.addWidget(title)
            cl.addWidget(table, 1)
            host = _SlideHost(card)
            self._col_lay.addWidget(host, 1)
            self._cols.append((host, card, title, table))
        for i in range(len(self._cols)):
            self._cols[i][0].setVisible(i < count)

    def _clear_edits(self):
        for _, _, title, table in self._cols:
            title.setText("")
            table.setRowCount(0)

    def _copy_cell(self, item):
        val = item.data(Qt.ItemDataRole.UserRole)
        if val is not None:
            from PyQt6.QtWidgets import QApplication
            QApplication.clipboard().setText(str(val))
            Toast.popup(self, "已复制完整字段值", "success")

    # ---------------------------------------------------------- 骨架占位（解析中整表占位）

    def _show_skeletons(self):
        for i, (_, _, _, table) in enumerate(self._cols[:len(self._files)]):
            table.setRowCount(1)
            it = QTableWidgetItem("正在解析元数据…")
            it.setFlags(Qt.ItemFlag.ItemIsEnabled)
            it.setForeground(QBrush(self.palette().color(QPalette.ColorRole.PlaceholderText)))
            table.setItem(0, 0, it)
            table.setRowHeight(0, 38)

    def _hide_skeletons(self):
        self._skel_timer.stop()

    def _hook_scroll_sync(self, table):
        table.verticalScrollBar().valueChanged.connect(
            lambda v, src=table: self._sync_scroll(src, v))

    def _sync_scroll(self, src, value):
        """像素级同步：行模型与行高完全一致，直接传同一滚动值。"""
        if self._syncing_scroll:
            return
        self._syncing_scroll = True
        try:
            for _, _, _, table in self._cols:
                if table is src or not table.isVisible():
                    continue
                table.verticalScrollBar().setValue(value)
        finally:
            self._syncing_scroll = False

    # ---------------------------------------------------------- 对外接口

    def set_files(self, paths):
        paths = [p for p in (paths or []) if p][:_MAX_FILES]
        self._files = list(paths)
        if not paths:
            self._token += 1
            self._datas = []
            self._all_rows = []
            self._diff_rows = set()
            self._file_label.setText("未选择文件")
            self._diff_label.setText("")
            self._hide_skeletons()
            self._clear_edits()
            self._sim_bar.set_value(0)
            self._set_sim_label("—")
            self._sim_detail.setText("")
            self._sim_detail.setToolTip("")
            self._set_empty(True)
            return
        self._token += 1
        token = self._token
        self._set_empty(False)
        self._file_label.setText(f"共 {len(paths)} 个文件")
        self._diff_label.setText("")
        self._ensure_cols(len(paths))
        for i, (_, _, title, table) in enumerate(self._cols[:len(paths)]):
            title.setText(os.path.basename(paths[i]))
            title.setToolTip(paths[i])
            table.setRowCount(0)
        self._sim_bar.set_value(0)
        self._sim_detail.setText("")
        self._set_sim_label("解析中…")
        self._diff_label.setProperty("diff", "0")
        self._diff_label.style().unpolish(self._diff_label)
        self._diff_label.style().polish(self._diff_label)
        self._hide_skeletons()
        self._skel_timer.start(120)
        threading.Thread(target=self._worker, args=(paths, token), daemon=True).start()

    # ---------------------------------------------------------- 后台解析

    def _worker(self, paths, token):
        datas = []
        for p in paths:
            try:
                datas.append(self._analyzer.parse_file(p))
            except Exception as e:
                logger.warning("媒体元数据解析失败：%s - %s", p, e)
                datas.append(None)
        sims = []
        for i in range(len(datas)):
            for j in range(i + 1, len(datas)):
                try:
                    sims.append(float(self._analyzer.calculate_similarity(datas[i], datas[j])))
                except Exception:
                    sims.append(0.0)
        if token != self._token:
            return
        try:
            self._rendered.emit(token, paths, datas, sims)
        except RuntimeError:
            pass   # 窗口已销毁

    # ---------------------------------------------------------- 行模型

    def _build_model(self):
        """按固定轨道顺序 + 字段并集建共享模型；缺失与值差异分开标注。"""
        n = len(self._datas)
        tracks = set()
        for data in self._datas:
            if data:
                tracks.update((data.get("tracks") or {}).keys())
        t_index = {t: i for i, t in enumerate(_TRACK_ORDER)}
        ordered_tracks = sorted(tracks, key=lambda t: (t_index.get(t, 99), t))
        rows = []
        diff_keys = set()
        for t in ordered_tracks:
            props = []
            for data in self._datas:
                for k in ((data or {}).get("tracks", {}).get(t, {}) or {}):
                    if k not in props:
                        props.append(k)
            for name in props:
                values = []
                for data in self._datas:
                    td = (data or {}).get("tracks", {}).get(t, {}) or {}
                    values.append(td.get(name))
                info = analyze_values(values)
                if info["is_diff"]:
                    diff_keys.add((t, name))
                rows.append((t, name, values, info))
        self._all_rows = rows
        self._diff_rows = diff_keys

    def _visible_rows(self):
        """返回 [(kind, payload, info), ...]，所有卡片共用同一列表。"""
        out = []
        last_t = None
        for t, name, values, info in self._all_rows:
            if self._only_diff:
                if self._include_missing:
                    keep = info["is_diff"]
                else:
                    keep = info["value_diff"]
                if not keep:
                    continue
            if t != last_t:
                out.append(("section", _TRACK_META.get(t, t), None))
                last_t = t
            out.append(("field", (name, values), info))
        return out

    # ---------------------------------------------------------- 渲染

    def _render(self, token, paths, datas, sims):
        if token != self._token:
            return
        self._hide_skeletons()
        self._datas = list(datas)
        self._files = list(paths)
        self._build_model()

        valid_n = len([d for d in datas if d])
        if valid_n >= 2:
            n = len(self._diff_rows)
            self._diff_label.setText(f"差异 {n} 项" if n else "全部一致")
            self._diff_label.setProperty("diff", "1" if n else "0")
            self._diff_label.style().unpolish(self._diff_label)
            self._diff_label.style().polish(self._diff_label)
            v_cnt = sum(1 for _t, _k, _v, inf in self._all_rows if inf["value_diff"])
            m_only = sum(1 for _t, _k, _v, inf in self._all_rows
                         if inf["missing_diff"] and not inf["value_diff"])
            self._diff_label.setToolTip(f"含非空值不同 {v_cnt} 项；纯部分缺失差异 {m_only} 项")
        else:
            self._diff_label.setText("")

        if len(datas) >= 2:
            avg = sum(sims) / len(sims) if sims else 0.0
            pct = round(avg * 100, 1)
            self._sim_bar.set_value(pct)
            self._set_sim_label(f"元数据平均相似度 {pct}%", pct)
            detail = similarity_structure(self._files, sims)
            if detail:
                self._sim_detail.setText(detail[0])
                self._sim_detail.setToolTip(detail[1])
        elif len(datas) == 1:
            self._sim_bar.set_value(0)
            self._set_sim_label("需至少 2 个文件")
        else:
            self._sim_bar.set_value(0)
            self._set_sim_label("—")

        self._refresh_texts()
        self._slide_fade_in()

    def _set_sim_label(self, text, pct=None):
        self._sim_label.setText(text)
        if pct is None:
            self._sim_label.setStyleSheet("")
            return
        color = next(c for th, c in _SIM_COLORS if pct >= th)
        self._sim_label.setStyleSheet(f"color: {color}; font-weight: bold;")

    def _refresh_texts(self):
        rows = self._visible_rows()
        pal = self.palette()
        base = pal.color(QPalette.ColorRole.Base)
        text_col = pal.color(QPalette.ColorRole.Text)
        zebra_bg = _blend(base, text_col, 0.035)
        sec_bg = pal.brush(QPalette.ColorRole.AlternateBase)
        accent = pal.brush(QPalette.ColorRole.Highlight)
        sub = pal.brush(QPalette.ColorRole.PlaceholderText)
        normal_fg = pal.brush(QPalette.ColorRole.Text)

        for i, (_, _, _, table) in enumerate(self._cols):
            table.clear()
            table.setRowCount(0)
            if i >= len(self._files):
                continue
            # 即使该文件解析失败也按共享模型铺满相同行，缺失值显示“—”，绝不单独缩行导致错位
            table.setRowCount(len(rows))
            zebra = False
            r = 0
            for kind, payload, info in rows:
                if kind == "section":
                    table.setRowHeight(r, _SEC_ROW_H)
                    it = QTableWidgetItem(str(payload))
                    it.setFlags(Qt.ItemFlag.ItemIsEnabled)
                    f = QFont(it.font())
                    f.setBold(True)
                    it.setFont(f)
                    it.setForeground(accent)
                    it.setBackground(sec_bg)
                    table.setItem(r, 0, it)
                    table.setItem(r, 1, QTableWidgetItem(""))
                    table.setSpan(r, 0, 1, 2)
                    zebra = False
                else:
                    name, values = payload
                    table.setRowHeight(r, _FIELD_ROW_H)
                    kt = QTableWidgetItem(str(name))
                    kt.setFlags(Qt.ItemFlag.ItemIsEnabled)
                    kt.setToolTip(f"{name}\n{info['summary']}")
                    kt.setForeground(sub if not info["is_diff"] else normal_fg)
                    if zebra:
                        kt.setBackground(zebra_bg)
                    table.setItem(r, 0, kt)
                    raw = info["norm"][i]
                    vt = QTableWidgetItem("—" if raw is None else raw)
                    vt.setFlags(Qt.ItemFlag.ItemIsEnabled)
                    vt.setData(Qt.ItemDataRole.UserRole, raw)
                    self._style_single_value_item(vt, info, i, pal, zebra_bg if zebra else None)
                    if self._datas[i] is None and raw is None:
                        vt.setToolTip("该文件解析失败或不可用（此行按共享行模型对齐显示）")
                    table.setItem(r, 1, vt)
                    zebra = not zebra
                r += 1
        # 初次渲染时把各列滚动位置归零，之后联动按像素严格跟随

    def _style_single_value_item(self, item, info, file_idx, pal, zebra_brush):
        """QTableWidget 单列 item 样式（不依赖 item 所在列号）。"""
        from PyQt6.QtGui import QIcon
        from .diff_style import dot_icon, _GROUP_HEX
        v = info["norm"][file_idx]
        f = QFont(item.font())
        f.setBold(False)
        f.setItalic(False)
        if v is None:
            item.setBackground(QBrush())
            item.setIcon(QIcon())
            item.setForeground(pal.brush(QPalette.ColorRole.PlaceholderText))
            f.setItalic(True)
            item.setFont(f)
            item.setToolTip("该文件无此字段" if not info["is_diff"] else f"该文件无此字段 · {info['summary']}")
            return
        gi = info["group_idx"][file_idx]
        cnt = info["counts"][gi]
        total_nm = max(1, len(info["norm"]) - info["n_missing"])
        is_min = gi in info["minority_groups"]
        base = pal.color(QPalette.ColorRole.Base)
        accent = pal.color(QPalette.ColorRole.Highlight)
        if not info["is_diff"]:
            if zebra_brush is not None:
                item.setBackground(zebra_brush)
            else:
                item.setBackground(QBrush())
            item.setIcon(QIcon())
            item.setForeground(pal.brush(QPalette.ColorRole.Text))
            item.setFont(f)
            item.setToolTip(str(v) + "\n（双击复制完整值）")
            return
        gcol = accent if gi == 0 else QColor(_GROUP_HEX[min(gi, len(_GROUP_HEX) - 1)])
        item.setIcon(dot_icon(gcol))
        item.setForeground(pal.brush(QPalette.ColorRole.Text))
        if info["value_diff"] and info["majority"]:
            ratio = 0.26 if is_min else 0.08
            f.setBold(is_min)
            tag = "少数值" if is_min else "多数值"
        elif info["value_diff"]:
            ratio, f_bold, tag = 0.15, True, "同值组"
            f.setBold(f_bold)
        else:
            ratio, tag = 0.11, "有值组"
            f.setBold(True)
        item.setBackground(_blend(base, gcol, ratio))
        item.setFont(f)
        item.setToolTip(f"{tag} {gi + 1} · {cnt}/{total_nm} 个文件为此值\n{info['summary']}\n{raw_hint(v)}")


    # ---------------------------------------------------------- 动画

    def _stop_anims(self):
        self._anim_gen += 1
        for grp in self._anims:
            try:
                grp.stop()
                grp.deleteLater()
            except RuntimeError:
                pass
        self._anims = []
        for _, card, _, _ in self._cols:
            try:
                card.setGraphicsEffect(None)
            except RuntimeError:
                pass

    def _start_group(self, grp):
        self._anims.append(grp)
        grp.start()

    def _slide_fade_in(self):
        self._stop_anims()
        gen = self._anim_gen
        i = 0
        for host, card, _, _ in self._cols:
            if not host.isVisible():
                continue
            eff = QGraphicsOpacityEffect(card)
            card.setGraphicsEffect(eff)
            grp = QParallelAnimationGroup(self)
            fade = QPropertyAnimation(eff, b"opacity", grp)
            fade.setDuration(SLOW_MS)
            fade.setStartValue(0.0)
            fade.setEndValue(1.0)
            fade.setEasingCurve(QEasingCurve.Type.OutCubic)
            grp.addAnimation(fade)
            slide = QVariantAnimation(grp)
            slide.setDuration(SLOW_MS)
            slide.setStartValue(20.0)
            slide.setEndValue(0.0)
            slide.setEasingCurve(QEasingCurve.Type.OutCubic)
            slide.valueChanged.connect(host.set_slide_offset)
            grp.addAnimation(slide)

            def finish(c=card, h=host, g=grp):
                c.setGraphicsEffect(None)
                h.set_slide_offset(0)
                if g in self._anims:
                    self._anims.remove(g)
                g.deleteLater()

            grp.finished.connect(finish)
            QTimer.singleShot(60 * i, lambda g=grp, mk=gen: self._start_group(g)
                              if mk == self._anim_gen else None)
            i += 1

    def _soft_flash(self):
        self._stop_anims()
        for _host, card, _, _table in self._cols:
            if not _host.isVisible():
                continue
            eff = QGraphicsOpacityEffect(card)
            card.setGraphicsEffect(eff)
            anim = QPropertyAnimation(eff, b"opacity", self)
            anim.setDuration(FAST_MS)
            anim.setStartValue(0.35)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._anims.append(anim)

            def done(c=card, a=anim):
                c.setGraphicsEffect(None)
                if a in self._anims:
                    self._anims.remove(a)
                a.deleteLater()

            anim.finished.connect(done)
            anim.start()

    # ---------------------------------------------------------- 事件

    def changeEvent(self, event):
        if event.type() == QEvent.Type.PaletteChange and self._datas:
            self._refresh_texts()
        super().changeEvent(event)

    def _on_only_diff_toggled(self, checked):
        self._only_diff = bool(checked)
        self._include_missing_check.setEnabled(self._only_diff)
        if self._datas:
            self._refresh_texts()
            self._soft_flash()

    def _on_include_missing_toggled(self, checked):
        self._include_missing = bool(checked)
        if self._datas and self._only_diff:
            self._refresh_texts()
            self._soft_flash()


def raw_hint(v):
    return v


class MediaCompareDialog(DropPathsMixin, QDialog):
    """快速元数据对比弹窗：严格对齐的卡片行 + 差异过滤 + 拖放追加 + 跳转详细对比。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("媒体元数据对比")
        self.resize(1120, 740)
        self.setMinimumSize(880, 520)
        self._paths = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(10)
        title = QLabel("媒体元数据对比")
        title.setProperty("role", "title")
        head.addWidget(title)
        self._count_label = QLabel("尚未选择文件")
        self._count_label.setProperty("role", "caption")
        head.addWidget(self._count_label)
        head.addStretch(1)
        lay.addLayout(head)

        sub = QLabel("卡片共享行模型，字段横向严格对齐；相同值圆点归组、少数派突出显示。拖入文件可追加（最多 4 个）。")
        sub.setProperty("role", "caption")
        lay.addWidget(sub)
        hair = QFrame()
        hair.setProperty("role", "hairline")
        hair.setFixedHeight(1)
        lay.addWidget(hair)

        self.panel = MediaComparePanel()
        lay.addWidget(self.panel, 1)

        row = QHBoxLayout()
        row.setSpacing(8)
        tip = QLabel("双击任意字段值复制完整内容；更多筛选与导出可用详细对比。")
        tip.setProperty("role", "caption")
        row.addWidget(tip)
        row.addStretch(1)
        btn_add = QPushButton("添加文件")
        bind_icon(btn_add, "plus")
        btn_add.clicked.connect(self._choose_files)
        btn_detail = QPushButton("在新窗口详细对比")
        bind_icon(btn_detail, "compare")
        btn_detail.setProperty("role", "primary")
        btn_detail.setToolTip("打开详细对比大窗口（会关闭本快速对比窗口，避免模态遮挡）")
        btn_detail.clicked.connect(self._open_detail)
        btn_close = QPushButton("关闭")
        bind_icon(btn_close, "close")
        btn_close.clicked.connect(self.accept)
        for b in (btn_add, btn_detail, btn_close):
            row.addWidget(b)
        lay.addLayout(row)

        self.install_drop(self._on_drop_files, "松开即可追加对比文件（最多 4 个）")

    def set_files(self, paths):
        self._paths = self._unique(paths)[:_MAX_FILES]
        self.panel.set_files(self._paths)
        self._count_label.setText(f"{len(self._paths)} / {_MAX_FILES} 个文件"
                                  if self._paths else "尚未选择文件")

    @staticmethod
    def _unique(paths):
        return list(dict.fromkeys(str(p) for p in (paths or []) if p))

    def _choose_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "选择对比文件", "", _MEDIA_FILTER)
        if files:
            merged = self._unique(self._paths + files)
            if len(merged) > _MAX_FILES:
                Toast.popup(self, f"快速对比最多 {_MAX_FILES} 个文件，已取前 {_MAX_FILES} 个", "warning")
            self.set_files(merged)

    def _on_drop_files(self, paths):
        files = [p for p in paths if os.path.isfile(p)]
        if not files:
            Toast.popup(self, "请拖入媒体文件（不支持文件夹）", "warning")
            return
        merged = self._unique(self._paths + files)
        if len(merged) > _MAX_FILES:
            Toast.popup(self, f"快速对比最多 {_MAX_FILES} 个文件，超出部分未加入", "warning")
        self.set_files(merged[:_MAX_FILES])

    def _open_detail(self):
        if not self._paths:
            Toast.popup(self, "请先添加要对比的文件", "info")
            return
        owner = self.parent().window() if self.parent() is not None else None
        from ..dialogs.media_info_compare import show_media_info_compare
        show_media_info_compare(owner, self._paths)
        self.accept()
