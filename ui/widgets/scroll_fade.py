# -*- coding: utf-8 -*-
"""滚动区边缘渐隐：内容在视口上下边界处柔和过渡到底色，避免文字被硬切。

实现为视口上的透明子控件（鼠标穿透），纯 paintEvent 画“底色 → 透明”的线性渐变；
显示强度用 QVariantAnimation 过渡（只是重绘，不产生 QGraphicsEffect 的离屏光栅化）。
只在“该方向还有内容”的一侧画：滚到顶不画上边、滚到底不画下边。
"""
from PyQt6.QtCore import QEvent, QRect, Qt, QVariantAnimation, QEasingCurve
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPalette
from PyQt6.QtWidgets import QApplication, QWidget

FADE_PX = 14        # 渐变带高度（像素）：20px 在密集内容上像压了一层膜，收窄更轻
FADE_ALPHA = 0.85   # 边界处不透明度：接近盖住内容，又保留一点过渡
ANIM_MS = 160       # 出现/消失的强度过渡时长


class ScrollFade(QWidget):
    """装到任意 QAbstractScrollArea 上，自动跟随滚动条状态显隐。

    base_role 指定"渐隐到哪个底色"：默认按内容区表面色（Base），
    因为这些滚动区几乎都嵌在卡片里；读应用调色板而不是控件调色板——
    QSS 给 QScrollArea 设透明背景后，viewport 自己的 palette 可能是纯黑，
    照它画就会在卡片上下压出两条黑边。
    """

    def __init__(self, area, edge: int = FADE_PX,
                 base_role=QPalette.ColorRole.Base):
        super().__init__(area.viewport())
        self._area = area
        self._base_role = base_role
        self._edge = max(8, int(edge))
        self._strength = 0.0
        self._target = 0.0
        self._anim = None
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        area.viewport().installEventFilter(self)
        sb = area.verticalScrollBar()
        sb.valueChanged.connect(self._sync)
        sb.rangeChanged.connect(self._sync)
        self.setGeometry(area.viewport().rect())
        self.hide()
        self._sync()

    # ------------------------------------------------------------- 事件

    def eventFilter(self, obj, event):
        if obj is self._area.viewport() and event.type() == QEvent.Type.Resize:
            self.setGeometry(self._area.viewport().rect())
        return False

    def changeEvent(self, event):
        # 主题切换后底色变了，立即按新色重绘（否则渐隐带会残留旧主题的颜色）；
        # QSS 重刷走 StyleChange，同样需要重绘
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange):
            self.update()
        super().changeEvent(event)

    # ------------------------------------------------------------- 状态

    def _sync(self, *_args):
        sb = self._area.verticalScrollBar()
        need = 1.0 if sb.maximum() > sb.minimum() else 0.0
        if need == self._target:
            self.update()   # 滚动位置变了：重新判断上下两侧是否需要画
            return
        self._target = need
        self._animate(need)

    def _animate(self, target: float):
        if self._anim is not None:
            try:
                self._anim.stop()
            except RuntimeError:
                pass
            self._anim = None
        if abs(self._strength - target) < 0.01:
            self._strength = target
            self.setVisible(target > 0.01)
            self.update()
            return
        anim = QVariantAnimation(self)
        anim.setDuration(ANIM_MS)
        anim.setStartValue(self._strength)
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(self._on_value)
        anim.finished.connect(self._on_done)
        self._anim = anim
        anim.start()

    def _on_value(self, v):
        self._strength = float(v)
        if self._strength > 0.0 and not self.isVisible():
            self.show()
            self.raise_()
        self.update()

    def _on_done(self):
        self._anim = None
        self._strength = self._target
        if self._strength <= 0.01:
            self.hide()
        self.update()

    # ------------------------------------------------------------- 绘制

    def paintEvent(self, event):
        s = self._strength
        if s <= 0.01:
            return
        h = min(self._edge, self.height() // 2)
        if h <= 0:
            return
        sb = self._area.verticalScrollBar()
        # 底色取应用调色板：控件的 palette 可能被 QSS 透明背景重置成纯黑
        base = QApplication.palette().color(self._base_role)
        p = QPainter(self)
        if sb.value() > sb.minimum():
            p.fillRect(QRect(0, 0, self.width(), h), self._gradient(base, s, 0, h))
        if sb.value() < sb.maximum():
            top = self.height() - h
            # 起点在下边缘（不透明）→ 向上渐隐，故坐标反向传入
            p.fillRect(QRect(0, top, self.width(), h),
                       self._gradient(base, s, self.height(), top))

    @staticmethod
    def _gradient(base: QColor, strength: float, y0: int, y1: int) -> QLinearGradient:
        """y0 处不透明（盖住内容）→ y1 处全透明；strength 控制整体强度。"""
        solid = QColor(base)
        solid.setAlphaF(FADE_ALPHA * strength)
        clear = QColor(base)
        clear.setAlphaF(0.0)
        g = QLinearGradient(0, y0, 0, y1)
        g.setColorAt(0.0, solid)
        g.setColorAt(1.0, clear)
        return g
