# -*- coding: utf-8 -*-
"""主题管理器：QSS 模板渲染 + QPalette 兜底 + 明暗切换过渡动画。

- 唯一色源：core.config 的 COLORS 字典；
- 切换动画：QVariantAnimation 对两套主题的同名字颜色做线性插值，逐帧重渲染 QSS。
"""
import os
from string import Template

from PyQt6.QtCore import QElapsedTimer, QVariantAnimation, QEasingCurve, Qt
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication, QWidget

from core import config
from . import tokens
from .tokens import MOTION

BASE_MS = MOTION["base"]

_QSS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qss", "template.qss")
_QSS_DIR = os.path.dirname(_QSS_PATH)


def _asset(name):
    """QSS 里引用的资源文件绝对路径（正斜杠，打包后从 _MEIPASS 同级读取）。"""
    return os.path.join(_QSS_DIR, name).replace("\\", "/")


_THEME_ORDER = ["light", "dark", "frost_light", "frost_dark"]

# 主题切换动画的最小重渲染间隔（毫秒）
# 单次全量 re-polish 实测约 75ms（见 _render_raw 的清空再设置），60ms 节流可稳定出 3-4 帧
_FRAME_MIN_MS = 60


def _load_template():
    with open(_QSS_PATH, "r", encoding="utf-8") as f:
        return Template(f.read())


def _apply_palette(app, colors):
    """QPalette 兜底：原生对话框/菜单等 QSS 覆盖不到的地方保底。"""
    pal = app.palette()
    bg = QColor(colors["background"])
    surface = QColor(colors["surface"])
    text = QColor(colors["text_primary"])
    sub = QColor(colors["text_secondary"])
    divider = QColor(colors["divider"])

    pal.setColor(QPalette.ColorRole.Window, bg)
    pal.setColor(QPalette.ColorRole.WindowText, text)
    pal.setColor(QPalette.ColorRole.Base, surface)
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(colors["surface_variant"]))
    pal.setColor(QPalette.ColorRole.Text, text)
    pal.setColor(QPalette.ColorRole.Button, QColor(colors["btn_normal_bg"]))
    pal.setColor(QPalette.ColorRole.ButtonText, text)
    pal.setColor(QPalette.ColorRole.ToolTipBase, surface)
    pal.setColor(QPalette.ColorRole.ToolTipText, text)
    pal.setColor(QPalette.ColorRole.Highlight, QColor(colors["primary"]))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(colors["btn_primary_text"]))
    pal.setColor(QPalette.ColorRole.PlaceholderText, sub)
    pal.setColor(QPalette.ColorRole.Mid, divider)
    pal.setColor(QPalette.ColorRole.Link, QColor(colors["title_color"]))
    app.setPalette(pal)


class ThemeManager:
    def __init__(self, app: QApplication, colors: dict):
        self._app = app
        self._colors = colors          # {"light": {...}, "dark": {...}}
        self._template = _load_template()
        self._anim = None

    @property
    def colors(self):
        return self._colors

    def apply(self, theme: str, animate: bool = True):
        if theme not in self._colors:
            theme = "frost_light"
        if not animate:
            self._render(theme)
            return
        # 取当前主题做插值过渡
        old = self._last_theme()
        self._current = theme
        if old is None or old == theme:
            self._render(theme)
            return
        # 连续点主题按钮时先停掉上一段动画，避免多段 valueChanged 叠加放大重绘
        if self._anim is not None:
            try:
                self._anim.stop()
            except RuntimeError:
                pass
            self._anim = None
        self._anim = QVariantAnimation(self._app)
        self._anim.setDuration(BASE_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        new_colors = self._colors[theme]
        # 插值起点必须是"屏幕上真正在用的那套颜色"，即上次 _render 的结果。
        # 之前用 self._colors[old]：old 是上一个目标主题，连点两下主题时起点就跳了。
        start_colors = dict(getattr(self, "_rendered", None) or self._colors[old])
        # 节流：每帧 setStyleSheet 会触发全量 re-polish，大结果树下开销可观；
        # 画面 20fps 完全够看，末帧由 finished 里的 _render 精确收尾。
        clock = QElapsedTimer()
        clock.start()

        def frame(v):
            if clock.elapsed() < _FRAME_MIN_MS:
                return
            clock.restart()
            mix = {k: _lerp_color(start_colors[k], new_colors[k], v)
                   for k in new_colors if k in start_colors}
            self._render_raw(mix)

        self._anim.valueChanged.connect(frame)
        self._anim.finished.connect(lambda: self._render(theme))
        self._anim.start()

    def _last_theme(self):
        return getattr(self, "_current", None)

    def _render(self, theme):
        self._current = theme
        self._render_raw(self._colors[theme])

    def _render_raw(self, palette: dict):
        # 顺序很重要：先灌应用调色板，再刷 QSS。
        # QSS 在 polish 时会让控件缓存一份“当时的应用调色板”快照，读 widget.palette()
        # 拿到的是这份快照；若先刷 QSS 再改调色板，控件级调色板会落后一版，
        # 任何用 widget.palette() 取主题色的自绘控件都会显示上一套主题的颜色。
        _apply_palette(self._app, palette)
        params = dict(palette)
        # 与 ResultTree.row_band 同源的主题强调色色带（18% 选中 / 7% 悬停），避免灰底选中
        pc = QColor(palette["primary"])
        params["sel_band_bg"] = f"rgba({pc.red()}, {pc.green()}, {pc.blue()}, {round(255 * 0.18)})"
        params["sel_hover_bg"] = f"rgba({pc.red()}, {pc.green()}, {pc.blue()}, {round(255 * 0.07)})"
        # 普通 QDialog 没有 WA_TranslucentBackground，不能把带 alpha 的 $background 直接刷上去
        # （会叠在系统灰底上变成 #D6D6D9 脏灰）。改用 surface 实色混入少量主题主色，保证各主题都不偏原生灰。
        sc = QColor(palette["surface"])
        dark_surface = sc.lightness() < 128
        ratio = 0.10 if dark_surface else 0.07
        dc = QColor(
            round(sc.red() * (1 - ratio) + pc.red() * ratio),
            round(sc.green() * (1 - ratio) + pc.green() * ratio),
            round(sc.blue() * (1 - ratio) + pc.blue() * ratio),
        )
        params["dialog_bg"] = dc.name()
        # 设计 token（间距/圆角/字号）：QSS 只写语义档位，数值统一从这里来
        params.update(tokens.qss_params())
        # 勾选/单选指示器的矢量图形（QSS 无法画勾，用白色 SVG 叠在主题色底上）
        params["check_icon"] = _asset("check.svg")
        params["radio_icon"] = _asset("radio_dot.svg")
        params["chevron_down"] = _asset("chevron_down.svg")
        params["chevron_up"] = _asset("chevron_up.svg")
        qss = self._template.safe_substitute(**params)
        # 关键：先清空再写新 QSS。
        # Qt 在"非空样式表 → 另一份非空样式表"时会走一条极慢的替换路径
        # （实测 580 个控件约 450ms/次）；先 setStyleSheet("") 再设置只要约 75ms。
        # 两次调用之间不回到事件循环，所以不会出现无样式闪烁。
        self._app.setStyleSheet("")
        self._app.setStyleSheet(qss)
        # 记录"当前真正渲染出来的色板"，供下一次过渡动画取插值起点
        self._rendered = dict(palette)
        # 通知可见窗口重绘（隐藏页/弹窗不刷，避免每帧为不可见控件买单）
        for w in self._app.topLevelWidgets():
            if isinstance(w, QWidget) and w.isVisible():
                w.update()


def _lerp_color(a: str, b: str, t: float) -> str:
    ca, cb = QColor(a), QColor(b)
    c = QColor(
        round(ca.red() + (cb.red() - ca.red()) * t),
        round(ca.green() + (cb.green() - ca.green()) * t),
        round(ca.blue() + (cb.blue() - ca.blue()) * t),
        round(ca.alpha() + (cb.alpha() - ca.alpha()) * t),
    )
    # 必须用 HexArgb（#AARRGGBB）：毛玻璃主题的底色本来是 #A6F4F5F7 这类带 alpha 的，
    # 用 HexRgb 会把 alpha 抹掉 → 过渡的 240ms 里整窗背景突然变不透明，看着像闪白。
    return c.name(QColor.NameFormat.HexArgb)


def current_theme(config_dict) -> str:
    theme = config_dict.get("THEME", "frost_light")
    return theme if theme in _THEME_ORDER else "frost_light"
