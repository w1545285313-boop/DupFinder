# -*- coding: utf-8 -*-
"""图标工厂：SVG 优先 → emoji 回退 → 纯文本回退。

- SVG 一律单色（stroke #000000），渲染后按当前主题着色（set_tint）；
- 主题切换时调用 set_tint(颜色) 并重建已挂载图标即可，调用方接口不变。
"""
import os

from PyQt6.QtCore import Qt, QRectF
from PyQt6.QtGui import QIcon, QPixmap, QPainter, QColor, QFont
from PyQt6.QtSvg import QSvgRenderer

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

# emoji 回退表（name → emoji）
_EMOJI = {
    "scan": "🔍", "cluster": "🧠", "compare": "📁", "history": "🕘",
    "settings": "⚙️", "about": "ℹ️", "folder": "📂", "trash": "🗑️",
    "undo": "↩️", "play": "▶️", "pause": "⏸️", "stop": "⏹️", "refresh": "🔄",
    "delete": "🗑️", "locate": "📌", "export": "💾", "theme": "🌙", "search": "🔎",
    "filter": "🧹", "sort": "↕️", "move": "➡️", "merge": "🔀", "info": "ℹ️",
    "warning": "⚠️", "ok": "✅", "speed": "🚀", "file": "📄", "image": "🖼️",
    "video": "🎬", "audio": "🎵", "thumb": "🖼️", "plus": "➕", "minus": "➖",
}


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

        # 2) emoji 回退
        emoji = _EMOJI.get(name)
        if emoji:
            return _emoji_icon(emoji)

        # 3) 纯文本回退
        return _text_icon(fallback_text or name)


def _emoji_icon(emoji: str) -> QIcon:
    return _text_icon(emoji, font_size=40)


def _text_icon(text: str, font_size: int = 16) -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    font = QFont("Segoe UI Emoji" if text and ord(text[0]) > 0x2000 else "Microsoft YaHei")
    font.setPixelSize(font_size)
    p.setFont(font)
    # 跟随主题着色（emoji 本身自带彩色，此色主要用于纯文本兜底图标）
    p.setPen(QColor(_factory.tint))
    p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, text)
    p.end()
    return QIcon(pm)


_factory = IconFactory()


def icon(name: str, fallback_text: str = None) -> QIcon:
    return _factory.icon(name, fallback_text)


def set_tint(color: str):
    """全局着色色（主题切换时调用，随后重建已挂载的图标）。"""
    _factory.set_tint(color)
