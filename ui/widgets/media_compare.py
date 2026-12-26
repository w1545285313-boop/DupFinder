# -*- coding: utf-8 -*-
"""媒体元数据横向对比面板：1~4 个文件并列展示元数据，可切换"仅显示不同项"。

设计要点：
- 复用核心引擎 core.media_info.MediaInfoAnalyzer（parse_file / compare_files /
  calculate_similarity），仅做 UI 与数据接线，不改动其算法。
- 解析是 IO 操作可能慢，放后台线程跑（threading.Thread），完成经信号回主线程
  渲染；快速连续 set_files 时用 token 丢弃过期结果（参考 property_panel）。
- 展示形态：每个文件一张卡片（文件名头部 + 无边框文本区），内容用 HTML 表格
  渲染——按轨道分节（主色小节标题）、键/值两列对齐、斑马纹、差异行红底+红粗值，
  颜色全部取当前 QPalette（跟随主题/毛玻璃切换）。
- 两形态切换："完整面板"显示全部字段；"仅显示不同项"只显示不一致的字段。
- 动画：解析完成后各卡片错峰"滑入+淡入"（轻微上移 + 透明度渐入）；
  切换"仅差异"时内容软闪烁过渡；底部相似度条自带渐变动画。
- 多列滚动联动：拖动任一列滚动条，其余可见列按滚动比例同步跟随，
  横向对比同一字段时无需逐列手动对齐。
"""
import html
import logging
import os
import threading

from PyQt6.QtCore import (
    QEasingCurve, QEvent, QParallelAnimationGroup, QPropertyAnimation, Qt, QTimer,
    QVariantAnimation, pyqtSignal,
)
from PyQt6.QtGui import QColor, QPalette
from ..theme.tokens import MOTION
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QFrame, QGraphicsOpacityEffect, QHBoxLayout,
    QLabel, QPushButton, QTextEdit, QVBoxLayout, QWidget,
)

from core.media_info import MediaInfoAnalyzer
from ..widgets.gradient_progressbar import GradientProgressBar
from .empty_state import EmptyState
from .skeleton import SkeletonText

FAST_MS = MOTION["fast"]
SLOW_MS = MOTION["slow"]

logger = logging.getLogger("dupfinder")

# 参与对比的最大文件数
_MAX_FILES = 4

# 不一致值前景色（深浅主题均清晰可见的红色）
_DIFF_FG = "#E53950"
# 无差异提示的完成绿（深浅主题均可读的中明度绿）
_OK_FG = "#43A047"

# 相似度百分比 → 颜色（高绿 / 中橙 / 低红，均为明暗主题可读的中明度色）
_SIM_COLORS = ((90.0, "#43A047"), (70.0, "#FB8C00"), (0.0, _DIFF_FG))

# 轨道类型 → 中文名；core.media_info 输出的轨道键为英文。
# 不再带 emoji 图标：富文本里 emoji 走系统的彩色 emoji 字体，与卡片其余单色文字
# 字重/基线都对不齐，且在缺字形字体版本上会显示成方块。
_TRACK_META = {
    "General": "常规",
    "Video": "视频",
    "Audio": "音频",
    "Text": "字幕",
    "Subtitle": "字幕",
    "Image": "图像",
    "Menu": "菜单",
    "Chapters": "章节",
    "Data": "数据",
}

# 文本区局部样式：透明底无边框融入卡片；滚动条略加宽便于拖按（颜色由全局主题 QSS 提供）
_EDIT_QSS = """
QTextEdit { background: transparent; border: none; }
QScrollBar:vertical { width: 12px; }
QScrollBar::handle:vertical { min-height: 36px; }
"""


def _blend(a: QColor, b: QColor, t: float) -> QColor:
    """a→b 按 t 线性混合（忽略 alpha，输出不透明色）。"""
    return QColor(
        round(a.red() + (b.red() - a.red()) * t),
        round(a.green() + (b.green() - a.green()) * t),
        round(a.blue() + (b.blue() - a.blue()) * t))


def _theme_colors(widget) -> dict:
    """从当前 QPalette 解析展示用色（ThemeManager 已把主题色灌进 palette）。"""
    pal = widget.palette()
    text = pal.color(QPalette.ColorRole.Text)
    sub = pal.color(QPalette.ColorRole.PlaceholderText)
    primary = pal.color(QPalette.ColorRole.Highlight)
    surface = pal.color(QPalette.ColorRole.Base)
    divider = pal.color(QPalette.ColorRole.Mid)
    return {
        "text": text.name(),
        "sub": sub.name(),
        "primary": primary.name(),
        "divider": divider.name(),
        # 斑马纹：向文字色微偏 5%；差异行底色：向差异红偏 15%（适配明暗/毛玻璃）
        "zebra": _blend(surface, text, 0.05).name(),
        "diff_bg": _blend(surface, QColor(_DIFF_FG), 0.15).name(),
        "diff_fg": _DIFF_FG,
        "ok": _OK_FG,
    }


class _SlideHost(QWidget):
    """卡片托管容器：卡片不进布局、由本容器手动定位，给滑入动画提供 y 偏移能力。

    动画期间 offset 从正值过渡到 0（卡片从下方滑上来）；resize 时保持卡片铺满。
    """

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
        self._card.setGeometry(
            0, self._offset, self.width(), max(0, self.height() - self._offset))


class MediaComparePanel(QWidget):
    """媒体元数据横向对比面板。"""

    # 后台解析完成 → 主线程渲染（token 用于丢弃过期结果）
    _rendered = pyqtSignal(int, list, list, list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._analyzer = MediaInfoAnalyzer()
        self._token = 0        # 令牌：set_files 自增，异变丢弃过期结果
        self._files = []       # 当前有效文件路径
        self._datas = []       # 当前解析结果（切换"仅显示不同项"时本地重渲染）
        self._diff_rows = set()  # 不一致行集合 {(轨道类型, 属性名)}
        self._only_diff = False  # 当前是否为"仅显示不同项"形态
        self._syncing_scroll = False  # 滚动联动递归保护
        self._skels = {}       # QTextEdit -> 解析期骨架占位（SkeletonText）
        # 解析通常几十毫秒；延迟 120ms 再铺骨架，避免一闪而过的闪烁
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

        # 顶部：参与对比的文件列表 + 差异统计 + "仅显示不同项"开关
        top_wrap = QWidget()
        top = QHBoxLayout(top_wrap)
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)
        self._file_label = QLabel("未选择文件")
        self._file_label.setProperty("role", "caption")
        self._file_label.setWordWrap(True)
        top.addWidget(self._file_label, 1)
        self._diff_label = QLabel("")
        top.addWidget(self._diff_label)
        self._only_diff_check = QCheckBox("仅显示不同项")
        self._only_diff_check.toggled.connect(self._on_only_diff_toggled)
        top.addWidget(self._only_diff_check)
        lay.addWidget(top_wrap)
        self._top_wrap = top_wrap

        # 中间：1~4 张并排卡片（文件名头部 + 文本区），动态增删
        self._col_wrap = QWidget()
        self._col_lay = QHBoxLayout(self._col_wrap)
        self._col_lay.setContentsMargins(0, 0, 0, 0)
        self._col_lay.setSpacing(10)
        self._cols = []        # [(卡片 QFrame, 标题 QLabel, QTextEdit), ...]
        lay.addWidget(self._col_wrap, 1)

        # 底部：两两相似度渐变进度条 + 百分比文本
        bottom_wrap = QWidget()
        bottom = QHBoxLayout(bottom_wrap)
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.setSpacing(8)
        self._sim_bar = GradientProgressBar()
        bottom.addWidget(self._sim_bar, 1)
        self._sim_label = QLabel("—")
        self._sim_label.setFixedWidth(200)
        bottom.addWidget(self._sim_label)
        lay.addWidget(bottom_wrap)
        self._bottom_wrap = bottom_wrap

        # 未选文件时整块换成引导空态：否则只剩一行"未选择文件"和一根空进度条，
        # 页面看起来像没做完
        self._empty = EmptyState(
            "search", "还没有选择对比文件",
            "在结果列表选中一组重复文件，这里会并排展示它们的元数据，"
            "并高亮出各文件之间不一致的字段。")
        lay.addWidget(self._empty, 1)
        self._set_empty(True)

    def _set_empty(self, empty: bool):
        """空态与对比区（顶栏 / 并排卡片 / 相似度条）互斥显示。"""
        self._empty.setVisible(empty)
        self._top_wrap.setVisible(not empty)
        self._col_wrap.setVisible(not empty)
        self._bottom_wrap.setVisible(not empty)

    def _ensure_cols(self, count):
        """确保并排卡片数量为 count（缺失补齐，多余隐藏）。"""
        while len(self._cols) < count:
            card = QFrame(objectName="Card")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(0, 0, 0, 6)
            cl.setSpacing(0)
            title = QLabel("")
            # 复用全局 preview_head 样式（surface_variant 底 + 底部分隔线），
            # 局部补圆角以贴合卡片顶部圆角
            title.setProperty("role", "preview_head")
            title.setStyleSheet(
                "border-top-left-radius: 10px; border-top-right-radius: 10px;")
            edit = QTextEdit()
            edit.setReadOnly(True)
            edit.setFrameShape(QFrame.Shape.NoFrame)
            edit.setStyleSheet(_EDIT_QSS)
            self._hook_scroll_sync(edit)
            # 解析期骨架占位（覆在文本区上，跟随主题呼吸；解析完成即隐藏）
            skel = SkeletonText(rows=12, parent=edit)
            skel.hide()
            self._skels[edit] = skel
            edit.installEventFilter(self)
            cl.addWidget(title)
            cl.addWidget(edit, 1)
            host = _SlideHost(card)
            self._col_lay.addWidget(host, 1)
            self._cols.append((host, card, title, edit))
        for i in range(len(self._cols)):
            self._cols[i][0].setVisible(i < count)

    def _clear_edits(self):
        """清空全部文本区与标题。"""
        for _, _, title, edit in self._cols:
            title.setText("")
            edit.clear()

    # ---------------------------------------------------------- 骨架占位

    def _show_skeletons(self):
        """解析超过阈值仍未完成：在参与对比的可见列上铺骨架文本。"""
        for edit in list(self._skels):
            skel = self._skels[edit]
            if not edit.isVisible():
                skel.hide()
                continue
            skel.setGeometry(edit.rect().adjusted(8, 8, -16, -8))
            skel.show()
            skel.raise_()

    def _hide_skeletons(self):
        """结果就绪/清空：收起全部骨架（隐藏即停呼吸，无残留开销）。"""
        self._skel_timer.stop()
        for skel in self._skels.values():
            skel.hide()

    def eventFilter(self, obj, event):
        """文本区尺寸变化时同步骨架几何，保证铺满可视区。"""
        skel = self._skels.get(obj)
        if skel is not None and event.type() == QEvent.Type.Resize and skel.isVisible():
            skel.setGeometry(obj.rect().adjusted(8, 8, -16, -8))
        return super().eventFilter(obj, event)

    # ---------------------------------------------------------- 滚动联动

    def _hook_scroll_sync(self, edit):
        """把该列的滚动条接入联动：任一列滚动 → 其余可见列按比例同步。"""
        edit.verticalScrollBar().valueChanged.connect(
            lambda v, src=edit: self._sync_scroll(src, v))
        edit.horizontalScrollBar().valueChanged.connect(
            lambda v, src=edit: self._sync_hscroll(src, v))

    def _sync_scroll(self, src, value):
        """垂直联动：按源列滚动比例同步其余可见列（比例同步对长短不一的列更平滑）。"""
        if self._syncing_scroll:
            return
        self._syncing_scroll = True
        try:
            sb = src.verticalScrollBar()
            ratio = value / sb.maximum() if sb.maximum() > 0 else 0.0
            for _, _, _, edit in self._cols:
                if edit is src or not edit.isVisible():
                    continue
                dsb = edit.verticalScrollBar()
                dsb.setValue(round(ratio * dsb.maximum()))
        finally:
            self._syncing_scroll = False

    def _sync_hscroll(self, src, value):
        """水平联动：各列内容等宽，直接用原始值同步。"""
        if self._syncing_scroll:
            return
        self._syncing_scroll = True
        try:
            for _, _, _, edit in self._cols:
                if edit is src or not edit.isVisible():
                    continue
                edit.horizontalScrollBar().setValue(value)
        finally:
            self._syncing_scroll = False

    # ---------------------------------------------------------- 对外接口

    def set_files(self, paths):
        """设置参与对比的文件路径列表（1~4 个）；解析在后台线程，过期结果自动丢弃。"""
        paths = [p for p in (paths or []) if p][:_MAX_FILES]
        self._files = list(paths)
        if not paths:
            self._token += 1
            self._datas = []
            self._diff_rows = set()
            self._file_label.setText("未选择文件")
            self._diff_label.setText("")
            self._hide_skeletons()
            self._clear_edits()
            self._sim_bar.set_value(0)
            self._set_sim_label("—")
            self._set_empty(True)
            return
        self._token += 1
        token = self._token
        self._set_empty(False)
        names = "、".join(os.path.basename(p) for p in paths)
        self._file_label.setText(f"对比文件（{len(paths)}）：{names}")
        self._diff_label.setText("")
        self._ensure_cols(len(paths))
        for i, (_, _, title, edit) in enumerate(self._cols[:len(paths)]):
            name = os.path.basename(paths[i])
            title.setText(name)
            title.setToolTip(paths[i])  # 头部宽度有限，完整路径放 tooltip
            edit.clear()
        self._sim_bar.set_value(0)
        self._set_sim_label("解析中…")
        self._hide_skeletons()
        self._skel_timer.start(120)   # 慢解析才铺骨架，避免快速解析时闪烁
        t = threading.Thread(target=self._worker, args=(paths, token), daemon=True)
        t.start()

    # ---------------------------------------------------------- 后台解析

    def _worker(self, paths, token):
        """后台线程：逐文件解析 + 两两相似度；token 过期则丢弃。（勿碰 UI）"""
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
                    sims.append(self._analyzer.calculate_similarity(datas[i], datas[j]))
                except Exception:
                    sims.append(0.0)
        if token != self._token:
            return  # 期间已有更新的选择，丢弃过期结果
        self._rendered.emit(token, paths, datas, sims)

    # ---------------------------------------------------------- 渲染

    def _render(self, token, paths, datas, sims):
        """主线程：应用解析结果并刷新各文本区与底部相似度。"""
        if token != self._token:
            return
        self._hide_skeletons()
        self._datas = datas
        self._files = list(paths)
        self._diff_rows = self._collect_diff_rows(datas)

        # 差异统计
        if len([d for d in datas if d]) >= 2:
            n = len(self._diff_rows)
            self._diff_label.setText(f"差异 {n} 项")
            color = _DIFF_FG if n else _OK_FG
            self._diff_label.setStyleSheet(f"color: {color}; font-weight: bold;")
        else:
            self._diff_label.setText("")

        # 底部两两相似度
        if len(datas) >= 2:
            avg = sum(sims) / len(sims) if sims else 0.0
            pct = round(avg * 100, 1)
            self._sim_bar.set_value(pct)
            self._set_sim_label(f"两两平均相似度：{pct}%", pct)
        elif len(datas) == 1:
            self._sim_bar.set_value(0)
            self._set_sim_label("需至少 2 个文件才可计算相似度")
        else:
            self._sim_bar.set_value(0)
            self._set_sim_label("—")

        self._refresh_texts()
        self._slide_fade_in()

    def _set_sim_label(self, text, pct=None):
        """相似度文本：带百分比时按阈值着色（高绿/中橙/低红），其余用次要文字色。"""
        self._sim_label.setText(text)
        if pct is None:
            self._sim_label.setStyleSheet("")
            return
        color = next(c for th, c in _SIM_COLORS if pct >= th)
        self._sim_label.setStyleSheet(f"color: {color}; font-weight: bold;")

    def _collect_diff_rows(self, datas):
        """聚合全部文件两两对比后不一致的行（轨道类型, 属性名）集合。"""
        diff = set()
        valid = [d for d in datas if d]
        if len(valid) < 2:
            return diff
        for i in range(len(datas)):
            for j in range(i + 1, len(datas)):
                d1, d2 = datas[i], datas[j]
                if not d1 or not d2:
                    continue
                try:
                    cmp_ = self._analyzer.compare_files(d1, d2)
                except Exception:
                    continue
                if not cmp_:
                    continue
                for item in cmp_.get("differences", []):
                    diff.add((item.get("track_type"), item.get("property")))
        return diff

    def _refresh_texts(self):
        """按当前形态（完整/仅差异）重写每个文件列的 HTML 内容。"""
        multi = len([d for d in self._datas if d]) >= 2
        colors = _theme_colors(self)
        for i in range(len(self._cols)):
            _, _, _, edit = self._cols[i]
            if i >= len(self._files):
                edit.clear()
                continue
            data = self._datas[i]
            if not data:
                edit.setHtml(
                    f"<div style='padding:18px 6px; color:{colors['sub']};'>"
                    "解析失败或不可用</div>")
                continue
            edit.setHtml(self._build_html(data, multi, colors))
            # 内容刷新后回到顶部，避免残留上次滚动位置
            edit.moveCursor(edit.textCursor().MoveOperation.Start)

    def _build_html(self, data, multi, colors):
        """生成单列 HTML：轨道分节标题 + 键/值两列表格 + 斑马纹 + 差异高亮。"""
        esc = html.escape
        parts = [
            "<html><body style='margin:0; padding:2px 6px; "
            f"color:{colors['text']}; "
            "font-family:Consolas, \"Microsoft YaHei UI\", sans-serif; "
            "font-size:10pt;'>"
        ]
        shown = False
        first = True
        for track_type, props in data.get("tracks", {}).items():
            rows = [(track_type, k, v) for k, v in props.items()
                    if not self._only_diff or (track_type, k) in self._diff_rows]
            if not rows:
                continue
            shown = True
            label = _TRACK_META.get(track_type, track_type)
            mt = 2 if first else 12
            parts.append(
                f"<div style='margin-top:{mt}px; padding:2px 2px 4px; "
                f"color:{colors['primary']}; font-weight:bold; font-size:11pt; "
                f"border-bottom:1px solid {colors['divider']};'>"
                f"{esc(label)}</div>")
            parts.append("<table width='100%' cellpadding='4' cellspacing='0'>")
            zebra = False
            for t, k, v in rows:
                is_diff = multi and (t, k) in self._diff_rows
                if is_diff:
                    bg = colors["diff_bg"]
                    vstyle = f"color:{colors['diff_fg']}; font-weight:bold;"
                else:
                    bg = colors["zebra"] if zebra else None
                    vstyle = ""
                zebra = not zebra
                bgattr = f" bgcolor='{bg}'" if bg else ""
                parts.append(
                    f"<tr><td{bgattr} width='34%' style='color:{colors['sub']};'>"
                    f"{esc(str(k))}</td>"
                    f"<td{bgattr} style='{vstyle}'>{esc(str(v))}</td></tr>")
            parts.append("</table>")
            first = False
        if not shown:
            parts.append(
                f"<div style='padding:18px 6px; color:{colors['ok']};'>"
                "与其他文件无差异字段</div>")
        parts.append("</body></html>")
        return "".join(parts)

    # ---------------------------------------------------------- 动画

    def _slide_fade_in(self):
        """解析完成后各卡片错峰"滑入+淡入"：y 偏移 26→0 同时透明度 0→1。"""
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
            slide.setStartValue(26.0)
            slide.setEndValue(0.0)
            slide.setEasingCurve(QEasingCurve.Type.OutCubic)
            slide.valueChanged.connect(host.set_slide_offset)
            grp.addAnimation(slide)

            # 结束后摘掉 effect / 归零偏移，避免持续光栅化开销与布局残影
            grp.finished.connect(
                lambda c=card, h=host: (c.setGraphicsEffect(None),
                                        h.set_slide_offset(0)))
            QTimer.singleShot(70 * i, grp.start)
            i += 1

    def _soft_flash(self):
        """切换形态时的软闪烁过渡（淡出一点再淡入，提示内容已换）。"""
        for host, card, _, _ in self._cols:
            if not host.isVisible():
                continue
            eff = QGraphicsOpacityEffect(card)
            card.setGraphicsEffect(eff)
            anim = QPropertyAnimation(eff, b"opacity", self)
            anim.setDuration(FAST_MS)
            anim.setStartValue(0.25)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.finished.connect(lambda c=card: c.setGraphicsEffect(None))
            anim.start()

    # ---------------------------------------------------------- 事件

    def _on_only_diff_toggled(self, checked):
        """"仅显示不同项"开关：切换完整面板 / 仅差异两形态。"""
        self._only_diff = bool(checked)
        if self._datas:
            self._refresh_texts()
            self._soft_flash()


class MediaCompareDialog(QDialog):
    """封装 MediaComparePanel 的弹窗，供右键快捷元数据对比使用。

    定位是"快速粗筛"：小窗、并排整段文本。需要逐字段核对时，
    底部按钮可拉起独立的大窗口（MediaInfo 风格，最多 5 个文件）。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("媒体元数据对比")
        self.resize(960, 680)
        self._paths = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)
        self.panel = MediaComparePanel()
        lay.addWidget(self.panel, 1)

        row = QHBoxLayout()
        row.setSpacing(8)
        tip = QLabel("快速预览：整段并排。需要逐字段核对请打开详细对比。")
        tip.setProperty("role", "caption")
        row.addWidget(tip)
        row.addStretch(1)
        btn_detail = QPushButton("在新窗口详细对比")
        btn_detail.setProperty("role", "primary")
        btn_detail.setToolTip("MediaInfo 风格：字段逐行对齐、差异高亮，最多 5 个文件")
        btn_detail.clicked.connect(self._open_detail)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.accept)
        row.addWidget(btn_detail)
        row.addWidget(btn_close)
        lay.addLayout(row)

    def set_files(self, paths):
        """委托给内部面板设置对比文件。"""
        self._paths = [p for p in (paths or []) if p]
        self.panel.set_files(paths)

    def _open_detail(self):
        if not self._paths:
            return
        # 以主窗口为父：小窗关闭后大窗口仍可继续使用。
        # 没有父级时传 None，让详细窗口独立存在（不可用 self.window()：
        # 那可能正是本弹窗，accept() 后会把它连同大窗口一起销毁）。
        owner = self.parent().window() if self.parent() is not None else None
        from ..dialogs.media_info_compare import show_media_info_compare
        show_media_info_compare(owner, self._paths[:5])
        self.accept()
