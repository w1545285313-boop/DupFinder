# -*- coding: utf-8 -*-
"""自绘标题栏：无边框(毛玻璃)窗口的顶部栏 + 窗口控制按钮 + 拖拽/双击最大化。

- 拖拽：点中栏内空白（非按钮区）按住左键移动 → QWindow.startSystemMove()；
- 双击空白：最大化/还原切换；
- 右侧三按钮：最小化 / 最大化·还原 / 关闭，Win11 风格自绘（46×32、1px 矢量图形；
  文字色取 QPalette.ButtonText = QSS 里的 $text_primary，而不是原来的次要灰），
  毛玻璃主题下背面是桌面壁纸，次要灰色实心符号对比度不足、看不清；
- 普通(非无边框)窗口下窗口控制按钮自动隐藏（由主窗口 setVisible 控制）。
"""
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPalette, QPen
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QToolButton, QWidget

_GLYPH_SPAN = 5.0        # 图形半径（10×10 的图形，与 Win11 视觉尺寸对齐）
_BTN_W, _BTN_H = 46, 32  # Win11 标准标题栏按钮尺寸


def _toggle_max(win):
    """最大化/还原统一走主窗口的 toggle_maximized（它负责记住/取回还原态几何）。"""
    fn = getattr(win, "toggle_maximized", None)
    if callable(fn):
        fn()
        return
    zoomed = getattr(win, "is_zoomed", None)
    if (callable(zoomed) and zoomed()) or win.isMaximized():
        win.showNormal()
    else:
        win.showMaximized()


class _CaptionButton(QToolButton):
    """标题栏控制按钮：自绘 1px 矢量图形，不依赖字体符号与 SVG 资源。

    颜色全部走调色板：`ButtonText` 由 QSS 的 `color:` 注入（$text_primary）；
    悬停蒙层用同色低透明度叠一层——浅色主题=深字叠深蒙层，深色主题=浅字叠白蒙层，
    极性自动跟随主题，不需要按主题写两套颜色。关闭键悬停用 Win11 的 #C42B1C 红底白叉。
    """

    MIN, MAX, RESTORE, CLOSE = "min", "max", "restore", "close"

    def __init__(self, glyph: str, tooltip: str, parent=None):
        super().__init__(parent)
        self._glyph = glyph
        self._hover = False
        self.setProperty("role", "winctl_close" if glyph == self.CLOSE else "winctl")
        self.setToolTip(tooltip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(_BTN_W, _BTN_H)

    def set_glyph(self, glyph: str):
        if glyph != self._glyph:
            self._glyph = glyph
            self.update()

    # ----------------------------------------------------------- 悬停/按下

    def enterEvent(self, e):
        self._hover = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hover = False
        self.update()
        super().leaveEvent(e)

    # ----------------------------------------------------------- 绘制

    def paintEvent(self, event):
        pal = self.palette()
        fg = pal.color(QPalette.ColorRole.ButtonText)
        if not fg.isValid():
            fg = pal.color(QPalette.ColorRole.WindowText)

        p = QPainter(self)
        if self._hover or self.isDown():
            if self._glyph == self.CLOSE:
                p.fillRect(self.rect(), QColor("#C42B1C") if self._hover else QColor("#B01F12"))
                fg = QColor("#FFFFFF")
            else:
                bg = QColor(fg)
                bg.setAlphaF(0.16 if self.isDown() else 0.10)
                p.fillRect(self.rect(), bg)

        # 关掉抗锯齿：1px 直线落在整数像素格上才是锐利的实线，否则会糊成一团灰
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        pen = QPen(fg, 1)
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        p.setPen(pen)

        # +0.5 半像素对齐，避免 1px 线被劈成两条半透明的线
        cx = int(self.width() / 2) + 0.5
        cy = int(self.height() / 2) + 0.5
        s = _GLYPH_SPAN
        g = self._glyph

        if g == self.MIN:
            p.drawLine(QPointF(cx - s, cy), QPointF(cx + s, cy))
        elif g == self.MAX:
            p.drawRect(QRectF(cx - s, cy - s, s * 2, s * 2))
        elif g == self.RESTORE:
            # 还原：前窗（右下）+ 后窗的两条可见边（左上）
            p.drawRect(QRectF(cx - s + 2, cy - s + 2, s * 2 - 2, s * 2 - 2))
            p.drawLine(QPointF(cx - s + 2, cy - s), QPointF(cx + s, cy - s))
            p.drawLine(QPointF(cx + s, cy - s), QPointF(cx + s, cy + s - 2))
        else:  # CLOSE
            p.drawLine(QPointF(cx - s, cy - s), QPointF(cx + s, cy + s))
            p.drawLine(QPointF(cx + s, cy - s), QPointF(cx - s, cy + s))
        p.end()


class WindowControls(QWidget):
    """窗口控制按钮组：最小化 / 最大化·还原 / 关闭。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)   # Win11 三个按钮是紧贴的连续块，不留缝

        self.btn_min = _CaptionButton(_CaptionButton.MIN, "最小化")
        self.btn_min.clicked.connect(self._on_min)
        lay.addWidget(self.btn_min)

        self.btn_max = _CaptionButton(_CaptionButton.MAX, "最大化 / 还原")
        self.btn_max.clicked.connect(self._on_max)
        lay.addWidget(self.btn_max)

        self.btn_close = _CaptionButton(_CaptionButton.CLOSE, "关闭")
        self.btn_close.clicked.connect(self._on_close)
        lay.addWidget(self.btn_close)

    def _win(self):
        return self.window()

    def _on_min(self):
        w = self._win()
        if w is not None:
            w.showMinimized()

    def _on_max(self):
        w = self._win()
        if w is None:
            return
        _toggle_max(w)
        # 必须在这里同步图形：点按钮最大化不会触发"双击标题栏"那条刷新路径，
        # 原来点完按钮图标还停在"最大化"方框上，用户看不出当前是还原态。
        self.refresh_max_state()

    def _on_close(self):
        w = self._win()
        if w is not None:
            w.close()

    def refresh_max_state(self):
        """最大化/还原状态变化时更新按钮图形（可选调用）。"""
        w = self._win()
        if w is None:
            return
        # 判"放大中"要用 is_zoomed：无边框窗口的软件最大化不是 OS 最大化态，
        # 只看 isMaximized() 会让按钮图形永远停在"最大化"方框上。
        zoomed = getattr(w, "is_zoomed", None)
        is_zoomed = zoomed() if callable(zoomed) else w.isMaximized()
        self.btn_max.set_glyph(
            _CaptionButton.RESTORE if is_zoomed else _CaptionButton.MAX)


class TitleBar(QWidget):
    """顶部栏（毛玻璃窗口也用此栏）：标题 + 主题切换 + 窗口控制 + 拖拽/双击。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("TopBar")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(12)

        self.title_label = QLabel("重复文件查找工具")
        self.title_label.setProperty("role", "title")
        lay.addWidget(self.title_label)

        lay.addStretch(1)

        self.theme_btn = QPushButton("深色")
        self.theme_btn.setProperty("role", "primary")
        self.theme_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        lay.addWidget(self.theme_btn)

        self.controls = WindowControls()
        lay.addWidget(self.controls)

    # ---------- 拖拽 / 双击 ----------

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            win = self.window()
            # 放大态下拖标题栏 = "还原并继续拖"（Windows 原生语义）。startSystemMove
            # 不认识软件最大化（窗口并没进 OS 最大化态），所以先自己还原、按光标
            # 在标题栏里的水平比例定位，否则一拖就跳回左上角。
            unzoom = getattr(win, "unzoom_for_drag", None)
            if callable(unzoom):
                unzoom(e.globalPosition().toPoint())
            handle = win.windowHandle()
            if handle is not None:
                handle.startSystemMove()
                e.accept()
                return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        # startSystemMove 成功后系统接管拖拽，这里保留空实现给子类覆盖
        super().mouseMoveEvent(e)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            win = self.window()
            if win is not None:
                _toggle_max(win)
                self.controls.refresh_max_state()
            e.accept()
            return
        super().mouseDoubleClickEvent(e)
