# -*- coding: utf-8 -*-
"""图标工厂：SVG 优先 → 纯文本回退。

- SVG 一律单色（stroke #000000），渲染后按当前主题着色（set_tint）；
- 主题切换时调用 set_tint(颜色) 并重建已挂载图标即可，调用方接口不变。
"""
import os

from PyQt6.QtCore import Qt, QRectF
from PyQt6.QtGui import QIcon, QPixmap, QPainter, QColor, QFont
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import QWidget

_ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets")
_SVG_DIR = os.path.join(_ASSETS, "icons")

# 同名别名：语义相同/相近的图标共用同一份 SVG
_ALIAS = {
    "delete": "trash",   # 删除 = 回收站
    "thumb": "image",    # 缩略图 = 图片
    "info": "about",     # 信息 = 关于
}


def _resolve_svg(name: str):
    """返回 SVG 文件路径（含别名解析）；不存在返回 None。"""
    real = _ALIAS.get(name, name)
    path = os.path.join(_SVG_DIR, f"{real}.svg")
    return path if os.path.exists(path) else None


def _render_svg(path: str, size: int = 64) -> QPixmap:
    """把 SVG 渲染到透明底色 QPixmap。"""
    renderer = QSvgRenderer(path)
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    renderer.render(p, QRectF(0, 0, size, size))
    p.end()
    return pm


def _tint_pixmap(src: QPixmap, color: str) -> QPixmap:
    """单色图标着色：先画原图，再以 SourceIn 按 alpha 填充目标色。"""
    out = QPixmap(src.size())
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.drawPixmap(0, 0, src)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    p.fillRect(out.rect(), QColor(color))
    p.end()
    return out

# emoji 回退表已移除：不同 Windows 字体版本下 emoji 字形/宽度不一致（★ 变方块、
# 彩色变体不统一），全部图标名都有对应 SVG，缺失时直接退纯文本。
# 这里保留一份全量名称清单，供测试校验"每个名字都能解析到 SVG"。
# 规格：viewBox 24×24、stroke-width 2、stroke #000000、fill none、round 端点；
# 只允许 r≤1.6 的实心装饰点（调色盘/鼠标滚轮这类，纯描边在 14px 会糊成环）。
_ICON_NAMES = (
    "scan", "cluster", "compare", "result", "history",
    "settings", "about", "folder", "trash",
    "undo", "play", "pause", "stop", "refresh", "repeat",
    "delete", "locate", "export", "theme", "search",
    "filter", "sort", "move", "merge", "info",
    "warning", "ok", "speed", "file", "image",
    "video", "audio", "thumb", "plus", "minus",
    "close", "arrow-left", "arrow-right", "arrow-up",
    "chevron-down", "chevron-right", "more",
    # v82：替换掉被清理的 emoji 位置，按现有单色描边规格新绘的一组
    # （v82 收尾时按 14px 实测重绘：chip/keyboard 减细节，folder-off→folder-minus，
    #   tune→spark，palette/file-info 的装饰点放大到 r=1.6）
    "palette", "sliders", "database", "chip", "keyboard",
    "mouse", "folder-minus", "file-info", "swap", "spark",
)


class IconFactory:
    def __init__(self):
        self._raw = {}        # name → 原始渲染 QPixmap（未着色）
        self._icons = {}      # (name, tint) → QIcon（着色后缓存）
        self._tint = "#757575"   # 默认灰（浅色主题 text_secondary）

    def set_tint(self, color: str):
        """主题切换：更新着色色并清空图标缓存。"""
        color = str(color)
        if color.lower() != self._tint.lower():
            self._tint = color
            self._icons.clear()

    @property
    def tint(self):
        return self._tint

    def icon(self, name: str, fallback_text: str = None) -> QIcon:
        # 1) SVG 优先（渲染后按当前主题着色）
        svg_path = _resolve_svg(name)
        if svg_path:
            key = (name, self._tint)
            ic = self._icons.get(key)
            if ic is None:
                raw = self._raw.get(name)
                if raw is None:
                    raw = _render_svg(svg_path)
                    self._raw[name] = raw
                ic = QIcon(_tint_pixmap(raw, self._tint))
                self._icons[key] = ic
            return ic

        # 2) 纯文本回退（不再有 emoji 回退）
        return _text_icon(fallback_text or name, self._tint)


def _text_icon(text: str, tint: str, font_size: int = 16) -> QIcon:
    """兜底：没有对应 SVG 时画一个字符图标（用当前着色色）。

    tint 由调用方传入而不是读模块级 `_factory`：原来那样是前向引用，
    以后拆模块或换单例名就会断。
    """
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    font = QFont("Microsoft YaHei")
    font.setPixelSize(font_size)
    p.setFont(font)
    p.setPen(QColor(tint))
    p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, text)
    p.end()
    return QIcon(pm)


_factory = IconFactory()


def icon(name: str, fallback_text: str = None, color: str = None) -> QIcon:
    if color:
        svg_path = _resolve_svg(name)
        if svg_path:
            raw = _factory._raw.get(name)
            if raw is None:
                raw = _render_svg(svg_path)
                _factory._raw[name] = raw
            return QIcon(_tint_pixmap(raw, color))
    return _factory.icon(name, fallback_text)


def set_tint(color: str):
    """全局着色色（主题切换时调用，随后重建已挂载的图标）。"""
    _factory.set_tint(color)


def bind_icon(widget, name: str, color: str = None):
    """给按钮/动作挂图标，并把图标名记在控件上。

    color 传入时固定使用该色（如实心青绿底按钮配白箭头），切主题 retint 时仍保持该色。
    """
    try:
        widget.setProperty("dupIcon", str(name))
        widget.setProperty("dupIconTint", str(color) if color else "")
    except Exception:
        pass
    widget.setIcon(icon(name, color=color))


def retint_tree(root):
    """主题切换后：把 `bind_icon` 挂过的图标全部按当前着色色重取。

    只处理 QAbstractButton / QAction 这类有 setIcon 的控件；QLabel 上的 pixmap
    图标由各控件自己的 retint() 处理。
    """
    if root is None:
        return
    for w in root.findChildren(QWidget):
        name = w.property("dupIcon")
        if not name:
            continue
        try:
            tint = w.property("dupIconTint")
            w.setIcon(icon(str(name), color=str(tint) if tint else None))
        except Exception:
            pass
    # 控件自身的 QAction（右键菜单/工具菜单）不在 findChildren(QWidget) 里
    for w in root.findChildren(QWidget):
        for act in getattr(w, "actions", lambda: [])():
            name = act.property("dupIcon")
            if name:
                try:
                    act.setIcon(icon(str(name)))
                except Exception:
                    pass
