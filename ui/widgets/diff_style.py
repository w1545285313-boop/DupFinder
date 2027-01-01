# -*- coding: utf-8 -*-
"""元数据差异判定与值分组着色（快速对比 / 详细对比共用，保证口径一致）。

- 缺失与有值不一致算差异，但单独拆出 value_diff（值本身不同）与 missing_only（纯缺字段差异）；
- 相同非缺失值归入同一值组：用实心圆点 SVG 风格图标 + 淡底色分组，不用文字符号；
- 存在多数值时突出少数派（更深底色+粗体），不存在明显多数时同组同色、不同组不同色。
"""
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPixmap

_DOT_CACHE = {}
_GROUP_HEX = ("", "#E67E22", "#2E9E6B", "#8B5CF6", "#D9485F")  # group0 用主题 Highlight


def norm_val(v):
    return None if v is None or v == "" else str(v)


def _blend(a: QColor, b: QColor, t: float) -> QColor:
    return QColor(
        round(a.red() * (1 - t) + b.red() * t),
        round(a.green() * (1 - t) + b.green() * t),
        round(a.blue() * (1 - t) + b.blue() * t))


def dot_icon(color: QColor) -> QIcon:
    """生成 10x10 实心圆点图标（小尺寸清晰，不是字符符号）。"""
    key = color.name().lower()
    ic = _DOT_CACHE.get(key)
    if ic is not None:
        return ic
    pm = QPixmap(12, 12)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    p.drawEllipse(QPointF(6, 6), 4.2, 4.2)
    p.end()
    ic = QIcon(pm)
    _DOT_CACHE[key] = ic
    return ic


def analyze_values(values):
    """分析一行各文件值，返回差异类型、分组、少数派与可解释摘要。"""
    norm = [norm_val(v) for v in values]
    nonmissing = [v for v in norm if v is not None]
    groups = []
    group_idx = []
    for v in norm:
        if v is None:
            group_idx.append(-1)
        else:
            if v not in groups:
                groups.append(v)
            group_idx.append(groups.index(v))
    n_nm = len(nonmissing)
    counts = [norm.count(v) for v in groups]
    value_diff = len(groups) > 1
    has_missing = len(norm) - n_nm > 0
    missing_diff = has_missing and n_nm > 0
    is_diff = value_diff or missing_diff

    majority = False
    minority_groups = set()
    if value_diff:
        mx = max(counts)
        if mx > n_nm / 2.0:
            majority = True
            minority_groups = {i for i, c in enumerate(counts) if c < mx}
        else:
            minority_groups = set(range(len(groups)))

    if not is_diff:
        summary = "全部一致"
    elif value_diff and missing_diff:
        summary = f"值不同且部分缺失（{len(groups)} 种值）"
    elif value_diff:
        summary = "多数派明确" if majority else "多值并列"
    else:
        summary = f"部分缺失（{n_nm} 有值 / {len(norm) - n_nm} 无值）"

    return {
        "norm": norm, "groups": groups, "group_idx": group_idx,
        "counts": counts, "value_diff": value_diff,
        "missing_diff": missing_diff, "is_diff": is_diff,
        "majority": majority, "minority_groups": minority_groups,
        "summary": summary, "n_missing": len(norm) - n_nm,
    }


def _font_of(item, col):
    try:
        return item.font(col)
    except TypeError:
        return item.font()


def _set_font(item, col, font):
    try:
        item.setFont(col, font)
    except TypeError:
        item.setFont(font)


def _set_bg(item, col, brush):
    try:
        item.setBackground(col, brush)
    except TypeError:
        item.setBackground(brush)


def _set_fg(item, col, brush):
    try:
        item.setForeground(col, brush)
    except TypeError:
        item.setForeground(brush)


def _clear_bg(item, col):
    from PyQt6.QtGui import QBrush
    _set_bg(item, col, QBrush())


def _set_icon(item, col, icon):
    try:
        item.setIcon(col, icon)
    except TypeError:
        item.setIcon(icon)


def apply_group_style(item, col_index, info, pal: QPalette, highlight_minority=True):
    """把 col_index（0 基，对应文件序号）的样式应用到 QTreeWidgetItem / QTableWidgetItem。"""
    col = col_index + 1  # 0 列留给字段名
    v = info["norm"][col_index]
    f = QFont(_font_of(item, col))
    f.setBold(False)
    f.setItalic(False)
    if v is None:
        _clear_bg(item, col)
        _set_icon(item, col, QIcon())
        _set_fg(item, col, pal.brush(QPalette.ColorRole.PlaceholderText))
        f.setItalic(True)
        _set_font(item, col, f)
        item.setToolTip(col, "该文件无此字段（部分文件缺失本身属于差异）" if info["is_diff"] else "该文件无此字段")
        return

    gi = info["group_idx"][col_index]
    cnt = info["counts"][gi]
    total_nm = max(1, len(info["norm"]) - info["n_missing"])
    is_min = gi in info["minority_groups"]
    base = pal.color(QPalette.ColorRole.Base)
    accent = pal.color(QPalette.ColorRole.Highlight)

    if not info["is_diff"]:
        _clear_bg(item, col)
        _set_icon(item, col, QIcon())
        _set_fg(item, col, pal.brush(QPalette.ColorRole.Text))
        _set_font(item, col, f)
        item.setToolTip(col, str(v))
        return

    # 值本身相同的组共用一个圆点颜色；纯缺失差异的有值列同样成组
    gcol = accent if gi == 0 else QColor(_GROUP_HEX[min(gi, len(_GROUP_HEX) - 1)])
    _set_icon(item, col, dot_icon(gcol))
    _set_fg(item, col, pal.brush(QPalette.ColorRole.Text))
    if info["value_diff"] and highlight_minority and info["majority"]:
        ratio = 0.26 if is_min else 0.08
        f.setBold(is_min)
        tag = "少数值" if is_min else "多数值"
    elif info["value_diff"]:
        ratio = 0.15
        f.setBold(True)
        tag = "同值组"
    else:
        ratio = 0.11
        f.setBold(True)
        tag = "有值组"
    _set_bg(item, col, _blend(base, gcol, ratio))
    _set_font(item, col, f)
    item.setToolTip(col, f"{tag} {gi + 1} · {cnt}/{total_nm} 个文件为此值\n{info['summary']}\n{v}")
