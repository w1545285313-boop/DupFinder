# -*- coding: utf-8 -*-
"""右侧预览区：按显示顺序把每个重复组的全部图片并排展示，跟组挂钩、无需点击。

从左到右铺，放不下自动换行。每个缩略图：
- 悬停：高亮描边动画 + 触发放大悬浮预览；
- 单击：不选中（预览区不参与结果选择）；
- 双击：打开大图预览对话框。
并提供与左侧结果树联动的滚动定位（按组 key）。
"""
import os
import subprocess
import sys
import threading
from collections import OrderedDict

from PyQt6.QtCore import (
    QEvent, QPoint, QRect, QRectF, QSize, Qt, QTimer, QVariantAnimation, pyqtSignal,
)
from PyQt6.QtGui import (
    QColor, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPalette,
    QPen, QPixmap,
)
from PyQt6.QtWidgets import (
    QScrollArea, QWidget, QFrame, QVBoxLayout, QLabel, QLayout,
    QDialog, QPushButton, QHBoxLayout, QSizeGrip, QComboBox, QCheckBox,
)

from ..icons import icon as _icon, bind_icon
from ..motion import FAST_MS, fade_in
from ..utils import load_preview_qimage, pil_to_qimage
from core.fileutils import IMAGE_EXTS, VIDEO_EXTS
from .scroll_fade import ScrollFade
from .skeleton import SkeletonBlock
from .toast import Toast
from .soft_card import paint_glow, paint_card, start_breathing

THUMB = 96          # 每张预览图边长
RING = 6            # 贴图与描边之间的留白


class FlowLayout(QLayout):
    """简单的流式布局：放不下就换行。"""

    def __init__(self, parent=None, margin=0, spacing=8):
        super().__init__(parent)
        self.setContentsMargins(margin, margin, margin, margin)
        self._items = []

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do_layout(self, rect, test_only):
        x, y = rect.x(), rect.y()
        line_height = 0
        m = self.contentsMargins()
        for item in self._items:
            hint = item.sizeHint()
            w = min(hint.width(), rect.width())
            if x + w > rect.right() and line_height > 0:
                x = rect.x()
                y += line_height + self.spacing()
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), QSize(w, hint.height())))
            x += w + self.spacing()
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + m.top() + m.bottom()


class ThumbCell(QFrame):
    """单张交互缩略图：悬停预览，双击放大；不保留选中状态。"""

    def __init__(self, path, on_hover=None, on_leave=None, on_click=None, parent=None):
        super().__init__(parent)
        self.path = path
        self._on_hover = on_hover
        self._on_leave = on_leave
        self._on_click = on_click

        self.setFixedSize(THUMB, THUMB)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self._img = QLabel()
        self._img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._img)
        # 解码期间的骨架占位：颜色跟随主题，图片就绪后隐藏（不再有硬编码灰块）
        self._skel = SkeletonBlock(self, radius=4)
        self._skel.setGeometry(RING, RING, THUMB - RING * 2, THUMB - RING * 2)
        self._skel.raise_()

        self._highlight = 0.0
        self._hovering = False
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(FAST_MS)
        self._anim.valueChanged.connect(self._on_anim)
        self.setToolTip(f"{path}\n双击放大查看")

    # ---- 图片 ----
    def _set_img(self, pm):
        if pm is None or pm.isNull():
            # 无图：退回骨架占位（而不是固定灰块）
            self._img.clear()
            self._skel.show()
            self._skel.raise_()
            return
        self._img.setPixmap(pm.scaled(THUMB - RING * 2, THUMB - RING * 2,
                                      Qt.AspectRatioMode.KeepAspectRatio,
                                      Qt.TransformationMode.SmoothTransformation))
        if self._skel.isVisible():
            self._skel.hide()
            fade_in(self._img, FAST_MS)

    def set_image(self, pm):
        self._set_img(pm)

    # ---- 高亮动画 ----
    def _on_anim(self, v):
        self._highlight = float(v)
        self.update()

    def animate_to(self, target):
        self._anim.stop()
        self._anim.setStartValue(self._highlight)
        self._anim.setEndValue(target)
        self._anim.start()

    # ---- 鼠标事件 ----
    def enterEvent(self, event):
        self._hovering = True
        self.animate_to(0.85)
        if self._on_hover is not None:
            self._on_hover(self.path, self._global_pos())
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovering = False
        self.animate_to(0.0)
        if self._on_leave is not None:
            self._on_leave(self.path)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        # 预览图不参与结果选择；左键单击也不抢在大图对话框之前弹模态窗口。
        # 必须 accept 而不交 super()，否则事件忽略后会往父控件传播。
        if event.button() == Qt.MouseButton.LeftButton:
            self.animate_to(1.0)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if not self._hovering:
                self.animate_to(0.0)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.animate_to(1.0)
            if self._on_click is not None:
                self._on_click(self.path)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _global_pos(self):
        return self.mapToGlobal(QPoint(self.width() // 2, self.height() // 2))

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._highlight > 0.01:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            col = QColor(self.palette().color(QPalette.ColorRole.Highlight))
            col.setAlphaF(min(1.0, self._highlight))
            pen = QPen(col, 1 + 2 * min(1.0, self._highlight))
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(self.rect().adjusted(2, 2, -2, -2), 4, 4)
            p.end()


class _CanvasPane(QWidget):
    """自绘缩放/平移视口：QLabel 只放已缩放缓冲位图，拖动时仅 move()，不每帧重采样。

    手势：滚轮围绕光标缩放；左键/中键按住拖动平移；双击在适配与 1:1 之间切换。
    """

    viewChanged = pyqtSignal(float, float, float)   # zoom(相对原图像素), center_x_ratio, center_y_ratio

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pm = None
        self._mode = "fit"          # "fit" | "manual"
        self._zoom = 1.0
        self._pan_x = 0.0           # 相对默认居中位置的额外像素偏移
        self._pan_y = 0.0
        self._drag = None
        self.setMinimumSize(280, 240)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setToolTip("滚轮缩放（以光标为中心） · 按住左键拖动平移 · 双击切换适配 / 1:1")

        self.image = QLabel(self)
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.image.setScaledContents(False)

        self._skel = SkeletonBlock(self, radius=8)
        self._skel.hide()
        self._msg = QLabel("", self)
        self._msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._msg.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._msg.hide()

    # ---------------------------------------------------------- 尺寸与位置

    def _fit_scale(self):
        if self._pm is None or self._pm.isNull() or self.width() <= 0 or self.height() <= 0:
            return 1.0
        # 适配 = 铺满当前画框；需要看原始锐利像素时切 1:1
        return min(self.width() / self._pm.width(), self.height() / self._pm.height())

    def current_scale(self):
        return self._fit_scale() if self._mode == "fit" else self._zoom

    def zoom_text(self):
        return "适配" if self._mode == "fit" else f"{round(self._zoom * 100)}%"

    def _dims(self):
        if self._pm is None or self._pm.isNull():
            return 0, 0
        z = self.current_scale()
        return max(1, round(self._pm.width() * z)), max(1, round(self._pm.height() * z))

    def _clamp_pan(self):
        dw, dh = self._dims()
        lx = max(0.0, (dw - self.width()) / 2.0) + 24.0 if dw > 0 else 0.0
        ly = max(0.0, (dh - self.height()) / 2.0) + 24.0 if dh > 0 else 0.0
        self._pan_x = max(-lx, min(lx, self._pan_x))
        self._pan_y = max(-ly, min(ly, self._pan_y))

    def _refresh_label(self, resample=True):
        if self._pm is None or self._pm.isNull():
            self.image.clear()
            return
        dw, dh = self._dims()
        if resample or self.image.pixmap() is None:
            scaled = self._pm.scaled(dw, dh, Qt.AspectRatioMode.KeepAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation)
            self.image.setPixmap(scaled)
        else:
            self.image.setGeometry(self._left_top()[0], self._left_top()[1], dw, dh)
        self._apply_geometry()

    def _left_top(self):
        dw, dh = self._dims()
        left = round((self.width() - dw) / 2.0 + self._pan_x)
        top = round((self.height() - dh) / 2.0 + self._pan_y)
        return left, top

    def _apply_geometry(self):
        dw, dh = self._dims()
        left, top = self._left_top()
        self.image.setGeometry(left, top, dw, dh)
        self.image.show()

    def _center_ratio(self):
        dw, dh = self._dims()
        if dw <= 0 or dh <= 0:
            return 0.5, 0.5
        left, top = self._left_top()
        cx = (self.width() / 2.0 - left) / dw
        cy = (self.height() / 2.0 - top) / dh
        return max(0.0, min(1.0, cx)), max(0.0, min(1.0, cy))

    def _emit_view(self):
        cx, cy = self._center_ratio()
        self.viewChanged.emit(self.current_scale(), cx, cy)

    def reposition_overlays(self):
        w, h = self.width(), self.height()
        sw, sh = max(120, int(w * 0.44)), max(80, int(h * 0.32))
        self._skel.setGeometry((w - sw) // 2, (h - sh) // 2, sw, sh)
        self._msg.setGeometry(16, max(0, h // 2 - 22), max(10, w - 32), 44)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pal = self.palette()
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        fill = pal.color(QPalette.ColorRole.Base)
        p.setBrush(fill)
        p.setPen(QPen(pal.color(QPalette.ColorRole.Mid), 1))
        p.drawRoundedRect(r, 8, 8)
        p.end()

    # ---------------------------------------------------------- 对外控制

    def set_loading(self):
        self._skel.show()
        self._skel.raise_()
        self.reposition_overlays()
        self._msg.hide()
        self.image.hide()

    def clear_to_message(self, text):
        self._pm = None
        self.image.clear()
        self.image.hide()
        self._skel.hide()
        self._msg.setText(text)
        self._msg.show()
        self._msg.raise_()

    def set_pixmap(self, pm):
        self._pm = pm
        self._skel.hide()
        self._msg.hide()
        self._pan_x = self._pan_y = 0.0
        self._refresh_label(resample=True)
        self._emit_view()

    def set_fit(self):
        self._mode = "fit"
        self._pan_x = self._pan_y = 0.0
        self._refresh_label(resample=True)
        self._emit_view()

    def set_one_to_one(self, anchor=None):
        self._set_manual_zoom(1.0, anchor)

    def _set_manual_zoom(self, z, anchor=None):
        z = max(0.05, min(32.0, float(z)))
        if self._pm is None or self._pm.isNull():
            self._mode = "manual"
            self._zoom = z
            return
        old_dw, old_dh = self._dims()
        old_left, old_top = self._left_top()
        ax, ay = (self.width() / 2.0, self.height() / 2.0) if anchor is None else anchor
        rx = (ax - old_left) / max(1, old_dw)
        ry = (ay - old_top) / max(1, old_dh)

        self._mode = "manual"
        self._zoom = z
        new_dw, new_dh = self._dims()
        new_left = ax - rx * new_dw
        new_top = ay - ry * new_dh
        self._pan_x = new_left - (self.width() - new_dw) / 2.0
        self._pan_y = new_top - (self.height() - new_dh) / 2.0
        self._clamp_pan()
        self._refresh_label(resample=True)
        self._emit_view()

    def zoom_by(self, factor):
        self._set_manual_zoom(self.current_scale() * factor)

    def apply_sync(self, zoom, cx_ratio, cy_ratio):
        """被另一侧同步：同缩放比例 + 同一相对视野中心（不回发信号）。"""
        if self._pm is None or self._pm.isNull():
            return
        self._mode = "manual"
        self._zoom = max(0.05, min(32.0, float(zoom)))
        dw, dh = self._dims()
        left = self.width() / 2.0 - cx_ratio * dw
        top = self.height() / 2.0 - cy_ratio * dh
        self._pan_x = left - (self.width() - dw) / 2.0
        self._pan_y = top - (self.height() - dh) / 2.0
        self._clamp_pan()
        self._refresh_label(resample=True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.reposition_overlays()
        if self._pm is not None:
            self._clamp_pan()
            self._refresh_label(resample=(self._mode == "fit"))

    def showEvent(self, event):
        super().showEvent(event)
        self.reposition_overlays()
        if self._pm is not None:
            self._refresh_label(resample=True)

    # ---------------------------------------------------------- 手势

    def wheelEvent(self, event):
        if self._pm is None or self._pm.isNull():
            event.ignore()
            return
        dy = event.angleDelta().y()
        if not dy:
            event.ignore()
            return
        factor = 1.2 ** (dy / 120.0)
        self._set_manual_zoom(self.current_scale() * factor, (event.position().x(), event.position().y()))
        event.accept()

    def mousePressEvent(self, event):
        if self._pm is None or self._pm.isNull():
            event.ignore()
            return
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            self._drag = (event.globalPosition().toPoint(), self._pan_x, self._pan_y)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag is not None:
            g0, px, py = self._drag
            g = event.globalPosition().toPoint()
            self._pan_x = px + (g.x() - g0.x())
            self._pan_y = py + (g.y() - g0.y())
            self._clamp_pan()
            self._apply_geometry()
            self._emit_view()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._drag is not None and event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            self._drag = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self._pm is None or self._pm.isNull():
            event.ignore()
            return
        if self._mode == "fit":
            self._set_manual_zoom(1.0, (event.position().x(), event.position().y()))
        else:
            self.set_fit()
        event.accept()


class LargePreviewDialog(QDialog):
    """大图预览：1:1 / 滚轮缩放 / 拖动平移 / 双图并排同步对比 / 系统默认程序打开。"""

    _decoded = pyqtSignal(int, object)
    _decoded_b = pyqtSignal(int, object)
    _decoded_slot = pyqtSignal(int, int, str, object)

    RADIUS = 14
    HEAD_H = 56

    def __init__(self, paths, start_index=0, parent=None):
        super().__init__(parent)
        self._paths = list(paths)
        self._index = max(0, min(start_index, len(self._paths) - 1)) if self._paths else 0
        self._compare_index = self._default_b_index()
        self._compare_mode = False
        self._shown_b_path = ""
        self._combos_ready = False
        self._syncing_view = False
        self._decoding = False
        self._token = 0
        self._name_full = ""
        self._drag_offset = None
        self._orig_pm = None
        self._img_cache = OrderedDict()
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(860, 620)
        self.resize(920, 680)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(10)
        self._lbl_name = QLabel()
        self._lbl_name.setProperty("role", "title")
        head.addWidget(self._lbl_name, 1)
        self._lbl_index = QLabel()
        self._lbl_index.setProperty("role", "caption")
        head.addWidget(self._lbl_index, 0)
        btn_close = QPushButton()
        bind_icon(btn_close, "close")
        btn_close.setIconSize(QSize(14, 14))
        btn_close.setObjectName("PreviewClose")
        btn_close.setFixedSize(28, 28)
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.setToolTip("关闭（Esc）")
        btn_close.clicked.connect(self.reject)
        head.addWidget(btn_close, 0)
        lay.addLayout(head)
        hair = QFrame()
        hair.setProperty("role", "hairline")
        hair.setFixedHeight(1)
        lay.addWidget(hair)

        # 并排模式左右选图行（默认隐藏，不拖慢单图预览）
        self._cmp_bar = QWidget()
        cb = QHBoxLayout(self._cmp_bar)
        cb.setContentsMargins(0, 0, 0, 0)
        cb.setSpacing(8)
        cb.addWidget(QLabel("左图"))
        self._combo_a = QComboBox()
        self._combo_a.setMinimumWidth(210)
        self._combo_a.setMaximumWidth(270)
        self._combo_a.setMinimumContentsLength(10)
        self._combo_a.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._combo_a.activated.connect(self._on_combo_a)
        cb.addWidget(self._combo_a)
        cb.addSpacing(8)
        cb.addWidget(QLabel("右图"))
        self._combo_b = QComboBox()
        self._combo_b.setMinimumWidth(210)
        self._combo_b.setMaximumWidth(270)
        self._combo_b.setMinimumContentsLength(10)
        self._combo_b.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._combo_b.activated.connect(self._on_combo_b)
        cb.addWidget(self._combo_b)
        cb.addStretch(1)
        self._sync_check = QCheckBox("同步缩放与视野")
        self._sync_check.setChecked(True)
        self._sync_check.setToolTip("左图缩放或拖动时，右图同步到相同像素倍率与相对中心位置")
        self._sync_check.toggled.connect(self._on_sync_toggled)
        cb.addWidget(self._sync_check)
        self._cmp_bar.setVisible(False)
        lay.addWidget(self._cmp_bar)

        self._stage = QFrame()
        self._stage.setObjectName("PreviewStage")
        self._stage.setMinimumSize(640, 420)
        stage_lay = QHBoxLayout(self._stage)
        stage_lay.setContentsMargins(12, 12, 12, 12)
        stage_lay.setSpacing(10)
        self._pane_a = _CanvasPane(self._stage)
        self._pane_b = _CanvasPane(self._stage)
        self._pane_b.setVisible(False)
        stage_lay.addWidget(self._pane_a, 1)
        stage_lay.addWidget(self._pane_b, 1)
        lay.addWidget(self._stage, 1)

        # 兼容旧引用：_image 指向主图 QLabel，_skel 指向主图骨架
        self._image = self._pane_a.image
        self._skel = self._pane_a._skel
        self._pane_a.viewChanged.connect(self._on_a_view_changed)

        # 底部工具栏：导航 + 精确缩放 + 并排 + 系统打开
        bar = QHBoxLayout()
        bar.setSpacing(7)
        self._btn_prev = QPushButton("上一张")
        bind_icon(self._btn_prev, "arrow-left")
        self._btn_prev.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_prev.clicked.connect(self._go_prev)
        bar.addWidget(self._btn_prev)
        self._btn_next = QPushButton("下一张")
        bind_icon(self._btn_next, "arrow-right")
        self._btn_next.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_next.clicked.connect(self._go_next)
        bar.addWidget(self._btn_next)

        self._btn_fit = QPushButton("适配")
        self._btn_fit.setToolTip("完整显示在当前画框内（快捷键 0）")
        self._btn_fit.clicked.connect(lambda: self._pane_a.set_fit())
        bar.addWidget(self._btn_fit)
        self._btn_11 = QPushButton("1:1")
        self._btn_11.setToolTip("按原始像素 1:1 查看（快捷键 1）")
        self._btn_11.clicked.connect(lambda: self._pane_a.set_one_to_one())
        bar.addWidget(self._btn_11)
        btn_zout = QPushButton()
        bind_icon(btn_zout, "minus")
        btn_zout.setFixedSize(30, 30)
        btn_zout.setToolTip("缩小一级（快捷键 -）")
        btn_zout.clicked.connect(lambda: self._pane_a.zoom_by(1 / 1.25))
        bar.addWidget(btn_zout)
        self._lbl_zoom = QLabel("适配")
        self._lbl_zoom.setProperty("role", "caption")
        self._lbl_zoom.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_zoom.setMinimumWidth(48)
        bar.addWidget(self._lbl_zoom)
        btn_zin = QPushButton()
        bind_icon(btn_zin, "plus")
        btn_zin.setFixedSize(30, 30)
        btn_zin.setToolTip("放大一级（快捷键 +）")
        btn_zin.clicked.connect(lambda: self._pane_a.zoom_by(1.25))
        bar.addWidget(btn_zin)

        bar.addStretch(1)
        self._btn_compare = QPushButton("并排对比")
        bind_icon(self._btn_compare, "compare")
        self._btn_compare.setCheckable(True)
        self._btn_compare.setToolTip("左右并排查看两张图，可分别选图并同步缩放/拖动")
        self._btn_compare.toggled.connect(self._toggle_compare)
        bar.addWidget(self._btn_compare)
        btn_open = QPushButton("系统打开")
        bind_icon(btn_open, "export")
        btn_open.setToolTip("用 Windows 默认看图程序打开当前左图")
        btn_open.clicked.connect(self._open_external)
        bar.addWidget(btn_open)
        grip = QSizeGrip(self)
        grip.setFixedSize(14, 14)
        bar.addWidget(grip, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        lay.addLayout(bar)

        self._decoded.connect(self._on_decoded)
        self._decoded_b.connect(self._on_decoded_b)
        self._decoded_slot.connect(self._on_slot_decoded)
        self._set_index()
        self._decode_current()

    # ------------------------------------------------------------- 自绘卡片 / 拖动

    def paintEvent(self, event):
        pal = self.palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, self.RADIUS, self.RADIUS)
        grad = QLinearGradient(0, rect.top(), 0, rect.bottom())
        c0 = QColor(pal.color(QPalette.ColorRole.Base))
        c1 = QColor(pal.color(QPalette.ColorRole.Window))
        c0.setAlpha(255)
        c1.setAlpha(255)
        grad.setColorAt(0.0, c0)
        grad.setColorAt(1.0, c1)
        p.setPen(QPen(pal.color(QPalette.ColorRole.Mid), 1))
        p.setBrush(grad)
        p.drawPath(path)

    def mousePressEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and event.position().y() <= self.HEAD_H):
            self._drag_offset = (event.globalPosition().toPoint()
                                 - self.frameGeometry().topLeft())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (self._drag_offset is not None
                and event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._pane_a.reposition_overlays()
        self._pane_b.reposition_overlays()
        self._elide_name()
        self._rescale_image()

    def showEvent(self, event):
        super().showEvent(event)
        self._pane_a.reposition_overlays()
        self._pane_b.reposition_overlays()

    def _center_skeleton(self):
        self._pane_a.reposition_overlays()

    def _elide_name(self):
        if not self._name_full or self._lbl_name.width() <= 0:
            return
        fm = QFontMetrics(self._lbl_name.font())
        self._lbl_name.setText(fm.elidedText(
            self._name_full, Qt.TextElideMode.ElideMiddle, self._lbl_name.width()))

    def _default_b_index(self):
        n = len(self._paths)
        if n < 2:
            return 0
        b = (self._index + 1) % n
        if self._paths[b] == self._paths[self._index] and n > 2:
            for k in range(n):
                if k != self._index and self._paths[k] != self._paths[self._index]:
                    return k
        return b

    def _ensure_combos(self):
        if self._combos_ready:
            return
        for combo in (self._combo_a, self._combo_b):
            combo.blockSignals(True)
            combo.clear()
            for p in self._paths:
                combo.addItem(os.path.basename(p), p)
                combo.setItemData(combo.count() - 1, p, Qt.ItemDataRole.ToolTipRole)
            combo.blockSignals(False)
        self._combos_ready = True

    def _sync_combos(self):
        if not self._combos_ready:
            return
        for combo, idx in ((self._combo_a, self._index), (self._combo_b, self._compare_index)):
            combo.blockSignals(True)
            combo.setCurrentIndex(idx)
            combo.blockSignals(False)

    def _set_index(self):
        n = len(self._paths)
        self._btn_prev.setEnabled(n > 1 and self._index > 0)
        self._btn_next.setEnabled(n > 1 and self._index < n - 1)
        self._lbl_index.setText(f"{self._index + 1} / {n}" if n else "")
        cur = self._paths[self._index] if self._paths else ""
        self._name_full = os.path.basename(cur) if cur else "预览"
        self._lbl_name.setToolTip(cur)
        self.setWindowTitle(self._name_full)
        self._elide_name()
        self._sync_combos()

    # ------------------------------------------------------------- 解码缓存与加载

    def _request_image(self, path, slot):
        if path in self._img_cache:
            qimg = self._img_cache.pop(path)
            self._img_cache[path] = qimg
            if slot == 0:
                self._show(qimg)
            else:
                self._show_b(qimg)
            return
        token = self._token
        if slot == 0:
            self._pane_a.set_loading()
        else:
            self._pane_b.set_loading()
        t = threading.Thread(target=self._decode_worker,
                             args=(path, token, slot), daemon=True)
        t.start()

    def _decode_worker(self, path, token, slot):
        """全分辨率后台解码：大图查看器的 1:1 必须是原始像素，不能用 400px 缩略图冒充。"""
        ext = os.path.splitext(path)[1].lower()
        qimg = None
        try:
            if ext in IMAGE_EXTS:
                from PIL import Image
                with Image.open(path) as im:
                    im.load()
                    qimg = pil_to_qimage(im.convert("RGB"))
            elif ext in VIDEO_EXTS:
                from core.ffmpeg import get_video_preview_frame
                frame = get_video_preview_frame(path)
                if frame is not None:
                    qimg = pil_to_qimage(frame)
            if qimg is None or qimg.isNull():
                qimg = load_preview_qimage(path)
        except Exception:
            qimg = load_preview_qimage(path)
        try:
            self._decoded_slot.emit(token, slot, path, qimg)
        except RuntimeError:
            pass

    def _cache_put(self, path, qimg):
        self._img_cache[path] = qimg
        while len(self._img_cache) > 4:
            self._img_cache.popitem(last=False)

    def _decode_current(self):
        if not self._paths:
            return
        self._token += 1
        self._orig_pm = None
        self._request_image(self._paths[self._index], 0)
        if self._compare_mode and 0 <= self._compare_index < len(self._paths):
            self._request_image(self._paths[self._compare_index], 1)

    def _on_decoded(self, token, qimg):
        if token != self._token or not self._paths:
            return
        self._cache_put(self._paths[self._index], qimg)
        self._show(qimg)

    def _on_decoded_b(self, token, qimg):
        if token != self._token or not (0 <= self._compare_index < len(self._paths)):
            return
        self._cache_put(self._paths[self._compare_index], qimg)
        self._show_b(qimg)

    def _on_slot_decoded(self, token, slot, path, qimg):
        """按实际解码路径缓存；仅当该槽当前仍指向该路径时才上屏（防右图快选竞态）。"""
        self._cache_put(path, qimg)
        if token != self._token:
            return
        if slot == 0:
            if self._paths and self._paths[self._index] == path:
                self._show(qimg)
        elif self._compare_mode and 0 <= self._compare_index < len(self._paths):
            if self._paths[self._compare_index] == path:
                self._show_b(qimg)

    def _show(self, qimg):
        if qimg is not None and not qimg.isNull():
            self._orig_pm = QPixmap.fromImage(qimg)
            self._pane_a.set_pixmap(self._orig_pm)
            if not self._compare_mode or self._sync_check.isChecked():
                pass
            fade_in(self._pane_a, FAST_MS)
        else:
            self._orig_pm = None
            self._pane_a.clear_to_message("无法预览该图片")

    def _show_b(self, qimg):
        self._shown_b_path = self._paths[self._compare_index] if 0 <= self._compare_index < len(self._paths) else ""
        if qimg is not None and not qimg.isNull():
            self._pane_b.set_pixmap(QPixmap.fromImage(qimg))
            if self._sync_check.isChecked():
                self._sync_b_now()
        else:
            self._pane_b.clear_to_message("右图无法预览")

    def _rescale_image(self):
        # _CanvasPane 自己在 resizeEvent 里按模式重排；这里保留接口兼容
        self._pane_a.reposition_overlays()
        self._pane_b.reposition_overlays()

    def _go_prev(self):
        if self._index > 0:
            self._index -= 1
            self._after_nav()

    def _go_next(self):
        if self._index < len(self._paths) - 1:
            self._index += 1
            self._after_nav()

    def _after_nav(self):
        if self._compare_mode and self._paths[self._compare_index] == self._paths[self._index]:
            self._compare_index = self._default_b_index()
        self._set_index()
        self._decode_current()

    # ------------------------------------------------------------- 缩放 / 并排 / 外部打开

    def _on_a_view_changed(self, _z, _cx, _cy):
        self._lbl_zoom.setText(self._pane_a.zoom_text())
        if (self._compare_mode and self._sync_check.isChecked()
                and not self._syncing_view and self._pane_b.isVisible()):
            self._sync_b_now()

    def _sync_b_now(self):
        if self._pane_a._pm is None:
            return
        self._syncing_view = True
        try:
            cx, cy = self._pane_a._center_ratio()
            self._pane_b.apply_sync(self._pane_a.current_scale(), cx, cy)
        finally:
            self._syncing_view = False

    def _on_sync_toggled(self, checked):
        if checked:
            self._sync_b_now()

    def _toggle_compare(self, checked):
        if checked and len(self._paths) < 2:
            self._btn_compare.blockSignals(True)
            self._btn_compare.setChecked(False)
            self._btn_compare.blockSignals(False)
            Toast.popup(self, "至少需要 2 张图片才能并排对比", "info")
            return
        self._compare_mode = bool(checked)
        self._ensure_combos()
        if self._compare_mode:
            self._compare_index = self._default_b_index()
            self._cmp_bar.setVisible(True)
            self._pane_b.setVisible(True)
            self._sync_combos()
            self._request_image(self._paths[self._compare_index], 1)
            QTimer.singleShot(0, self._sync_b_now)
        else:
            self._cmp_bar.setVisible(False)
            self._pane_b.setVisible(False)

    def _on_combo_a(self, idx):
        if 0 <= idx < len(self._paths):
            self._index = idx
            self._after_nav()

    def _on_combo_b(self, idx):
        if 0 <= idx < len(self._paths):
            self._compare_index = idx
            self._request_image(self._paths[idx], 1)

    def _open_external(self):
        if not self._paths:
            return
        path = self._paths[self._index]
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as e:
            Toast.popup(self, f"无法调用系统看图程序：{e}", "warning")

    def keyPressEvent(self, event):
        k = event.key()
        if k == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
            return
        if k in (Qt.Key.Key_Left, Qt.Key.Key_Up):
            self._go_prev()
            event.accept()
            return
        if k in (Qt.Key.Key_Right, Qt.Key.Key_Down):
            self._go_next()
            event.accept()
            return
        if k == Qt.Key.Key_0:
            self._pane_a.set_fit()
            event.accept()
            return
        if k == Qt.Key.Key_1:
            self._pane_a.set_one_to_one()
            event.accept()
            return
        if k in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self._pane_a.zoom_by(1.25)
            event.accept()
            return
        if k == Qt.Key.Key_Minus:
            self._pane_a.zoom_by(1 / 1.25)
            event.accept()
            return
        super().keyPressEvent(event)


class _PreviewCard(QFrame):
    """预览块卡片：自绘软边（实底 + 上下淡出的渐变边框），与左侧结果树同一套参数。

    外溢柔光不能画在自己身上（会被子控件矩形裁掉），由父级 _PreviewCanvas 统一画。
    """

    RADIUS = 10

    def __init__(self, parent=None):
        super().__init__(parent)
        # 不再走 QSS 的 #Card 规则，底色/边框全部自绘
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        fill = QColor(self.palette().color(QPalette.ColorRole.Base))
        paint_card(p, rect, self.RADIUS, fill=fill)
        p.end()


class _PreviewCanvas(QWidget):
    """滚动内容容器：在卡片之下统一画外溢柔光，卡片本身只画实底和边框。"""

    def __init__(self, panel):
        super().__init__()
        self._panel = panel
        # 卡片柔光呼吸：与左侧结果树共用同一份时钟，两栏节奏一致（隐藏时自动停表）
        start_breathing(self)

    def paintEvent(self, event):
        super().paintEvent(event)
        panel = self._panel
        keys = panel._order_keys
        if not keys:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(event.rect())
        radius = _PreviewCard.RADIUS

        if panel._filter_text:
            # 筛选态块不齐整：按真实几何逐个判断（组数已被筛选压小）
            for key in keys:
                frame = panel._block_frames.get(key)
                if frame is None or frame.isHidden():
                    continue
                box = QRectF(frame.geometry())
                if box.intersects(rect):
                    paint_glow(p, box, radius)
        else:
            # 未筛选时块等距：只算可见下标，不为几千个空壳做无谓绘制
            m = panel._list.contentsMargins()
            period = panel.BLOCK_H + panel._list.spacing()
            x = m.left()
            w = self.width() - m.left() - m.right()
            first = max(0, int((rect.top() - m.top()) // period))
            last = min(len(keys), int((rect.bottom() - m.top()) // period) + 1)
            for i in range(first, last):
                frame = panel._block_frames.get(keys[i])
                if frame is None or frame.isHidden():
                    continue
                box = QRectF(x, m.top() + i * period, w, panel.BLOCK_H)
                if box.intersects(rect):
                    paint_glow(p, box, radius)
        p.end()


class PreviewPanel(QWidget):
    """右侧预览区：固定标题 + 可滚动区块，每块等高的单行缩略图，与左侧树组逐行对齐。

    滚动联动用纯比例映射：块高+块距=168px，与左侧树“6行×28px=168px”等构，组顶即自动对齐。
    """
    MAX_IMG = 4      # 与 ResultTree.MAX_ROWS 一致：每组最多显示 4 张
    # 上边距 2 + 块高 158 + 块距 10 + 下边距 8 = 168px，与左侧每组 6×28=168px 严格等构。
    # 块高 158（原 152）：把左树卡片顶部内缩从 8 收到 2，给组标题留呼吸位，两栏仍顶底对齐。
    BLOCK_H = 158

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(444)   # 保证 4 张 96px 图在单行放得下
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        # 固定标题（不随内容滚动，避免破坏左侧对齐）；样式与左侧结果树表头同款
        self._head = QLabel("预览图")
        self._head.setProperty("role", "preview_head")
        outer.addWidget(self._head)
        # 可滚动图区
        self._area = QScrollArea()
        self._area.setWidgetResizable(True)
        self._area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)  # 不需要水平滚动条，保持与左树垂直 viewport 高度对称
        self._area.setFrameShape(QFrame.Shape.NoFrame)   # 去掉 QScrollArea 默认上下各1px 边框，使 viewport 与左树等高（右369→371）
        outer.addWidget(self._area, 1)
        content = _PreviewCanvas(self)
        self._list = QVBoxLayout(content)
        # 上 2 / 下 8 / 左右 8：块顶 = 2+168*i，与左树卡片（顶部内缩 2、高 158）精确对齐。
        # 内容总高 = 2 + 158N + 10(N-1) + 8 = 168N，与左侧 6×28×N 一致。
        self._list.setContentsMargins(8, 2, 8, 8)
        self._list.setSpacing(10)
        self._list.addStretch(1)
        self._area.setWidget(content)
        # 上下边缘渐隐：图片滚出视口时柔和淡出，不再被硬切
        self._edge_fade = ScrollFade(self._area)

        self._path_to_label = {}     # path -> ThumbCell（仅已建块内的单元格）
        self._block_frames = {}      # key -> QFrame
        self._order_keys = []
        self._order_paths = []       # 按显示顺序的全部路径（未建块也包含）
        self._filter_text = ""       # 与结果树同步的筛选词（空 = 不过滤）
        # 首屏登场节奏：装完结果后前 8 张缩略图按 30ms 依次淡入，之后恢复即时显示
        self._stagger_left = 0
        self._thumb_request = None   # 惰性建块后补请求缩略图的回调
        self._on_hover_img = None
        self._on_leave_img = None
        self._on_click_img = None
        # 视口滚动 → 只在可见范围内把块“实体化”，避免几千组一次性建控件；
        # 滚动范围变化（首次布局/内容增减）也刷新一次，覆盖“还没滚动但范围刚就绪”的情况。
        self._area.verticalScrollBar().valueChanged.connect(
            lambda _v: self._refresh_visible())
        self._area.verticalScrollBar().rangeChanged.connect(
            lambda _a, _b: self._refresh_visible())

    def set_thumb_request(self, request):
        """注入缩略图请求函数（惰性建块后为新建单元格补发请求）。"""
        self._thumb_request = request

    def set_filter(self, text):
        """与结果树同步筛选：不匹配的组整块隐藏，保证左右两栏始终同构。

        隐藏块会让"每块 168px"的等距假设失效，因此筛选态下 _refresh_visible
        退回全量遍历（筛选后组数通常很少）。
        """
        self._filter_text = (text or "").strip().lower()
        q = self._filter_text
        for key, frame in self._block_frames.items():
            if not q:
                frame.setVisible(True)
                continue
            hit = False
            for p in frame._paths:
                base = os.path.basename(p).lower()
                if q in base or q in p.lower():
                    hit = True
                    break
            frame.setVisible(hit)
        self._refresh_visible()

    def verticalScrollBar(self):
        """供上层滚动联动使用（代理给内部 QScrollArea）。"""
        return self._area.verticalScrollBar()

    def align_head_height(self, h):
        """固定标题高度对齐左树表头，消除两栏顶部的恒定高度差。"""
        self._head.setFixedHeight(max(int(h), 1))

    # ---- 回调（供上层接线） ----
    def set_image_callbacks(self, on_hover=None, on_leave=None, on_click=None):
        self._on_hover_img = on_hover
        self._on_leave_img = on_leave
        self._on_click_img = on_click

    def ordered_paths(self):
        """当前预览区展示的全部路径（按显示顺序），供大图预览切换使用。"""
        return list(self._order_paths)

    # ---- 装载 ----
    def load_groups(self, order):
        """order: [(key, [paths]), ...]，与结果树显示顺序一致（每组最多取前 MAX_IMG 张）。

        只为每个组建空块（标题 + 空条），缩略图单元格等块进入视口才创建，
        避免上千组一次性创建上万控件拖慢扫描完成的首帧。
        """
        while self._list.count() > 1:
            it = self._list.takeAt(0)
            w = it.widget() if it else None
            if w is not None:
                w.deleteLater()
        self._path_to_label.clear()
        self._block_frames.clear()
        self._order_keys = [k for k, _ in order]
        self._order_paths = []
        for _, paths in order:
            self._order_paths.extend(paths[:self.MAX_IMG])

        for idx, (key, paths) in enumerate(order):
            block = self._make_block(idx, key, paths[:self.MAX_IMG], len(paths))
            self._list.insertWidget(self._list.count() - 1, block)
            self._block_frames[key] = block
        # 新一轮结果：首屏缩略图重新排队做登场节奏
        self._stagger_left = 8
        # 新建的块默认可见，需要按当前筛选词重新隐藏不匹配的组
        if self._filter_text:
            self.set_filter(self._filter_text)
        else:
            self._refresh_visible()

    def _make_block(self, index, key, paths, total):
        frame = _PreviewCard()
        frame.setFixedHeight(self.BLOCK_H)   # 固定块高，保证各组等高
        frame._paths = list(paths)           # 待建单元格的路径
        frame._built = False
        v = QVBoxLayout(frame)
        v.setContentsMargins(8, 8, 8, 8)
        v.setSpacing(6)

        tag = f"（{total} 个，仅显示前 {self.MAX_IMG} 个）" if total > self.MAX_IMG else f"（{total} 个）"
        title = QLabel(f"重复组 {index + 1}{tag}")
        title.setProperty("role", "preview_title")
        v.addWidget(title)

        strip = QWidget()
        h = QHBoxLayout(strip)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        h.addStretch(1)
        frame._strip_lay = h
        v.addWidget(strip)
        return frame

    def _build_cells(self, frame):
        """把块的缩略图单元格实体化（每块只做一次），并为新单元格补请求缩略图。"""
        if frame._built:
            return
        frame._built = True
        lay = frame._strip_lay
        for path in frame._paths:
            cell = ThumbCell(path,
                             on_hover=self._on_hover_img,
                             on_leave=self._on_leave_img,
                             on_click=self._on_click_img)
            lay.insertWidget(lay.count() - 1, cell)   # 末尾弹簧之前
            self._path_to_label[path] = cell
            if self._thumb_request is not None:
                self._thumb_request(path, self.on_thumb)
            # 首屏登场：前 8 张按 30ms 递增延迟淡入；之后（滚动新建的块）直接显示
            if self._stagger_left > 0:
                delay = (8 - self._stagger_left) * 30
                self._stagger_left -= 1
                QTimer.singleShot(delay, lambda c=cell: self._fade_cell_in(c))

    @staticmethod
    def _fade_cell_in(cell):
        """延迟淡入单个缩略图；期间控件可能已被回收（重扫/清空），忽略即可。"""
        try:
            fade_in(cell, FAST_MS)
        except RuntimeError:
            pass

    def _refresh_visible(self):
        """把视口内（含前后各一块余量）的块实体化；其余保持空壳，滚到再建。

        用“块序号 × 固定块周期”推算位置，不依赖 QFrame.geometry()——刚 load_groups
        时布局尚未激活，所有 frame 都停在 (0,0)，靠几何判断会把全部块误判为可见。
        块等距（上边距 2 + i×周期），首尾下标直接算出来：滚动时只遍历可见的十几块，
        不再每次滚动都扫全部组（几千组时每次滚动都是几万次循环）。
        """
        keys = self._order_keys
        if not keys:
            return
        sb = self._area.verticalScrollBar()
        top = sb.value()
        bottom = top + self._area.viewport().height()
        period = self.BLOCK_H + self._list.spacing()
        pad = self.BLOCK_H
        if self._filter_text:
            # 筛选态块高度不齐整，按顺序遍历（组数已被筛选压小）
            for key in keys:
                frame = self._block_frames.get(key)
                if frame is None or frame._built or frame.isHidden():
                    continue
                self._build_cells(frame)
            return
        half = self.BLOCK_H / 2
        mt = self._list.contentsMargins().top()
        first = max(0, int((top - pad - mt - half) // period))
        last = min(len(keys), int((bottom + pad - mt + half) // period) + 1)
        for i in range(first, last):
            frame = self._block_frames.get(keys[i])
            if frame is None or frame._built:
                continue
            y = mt + i * period
            if y + self.BLOCK_H >= top - pad and y <= bottom + pad:
                self._build_cells(frame)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh_visible()

    # ---- 缩略图就绪 ----
    def on_thumb(self, path, pm):
        cell = self._path_to_label.get(path)
        if cell is not None:
            cell.set_image(pm)

    # ---- 移除组（删除组时同步移除对应预览块） ----
    def remove_groups(self, keys):
        if not keys:
            return
        gone = set(keys)
        for key in keys:
            frame = self._block_frames.pop(key, None)
            if frame is not None:
                self._list.removeWidget(frame)
                frame.deleteLater()
        if keys:
            self._order_keys = [k for k in self._order_keys if k not in gone]

    # ---- 离开面板时收起悬浮预览 ----
    def leaveEvent(self, event):
        if self._on_leave_img is not None:
            self._on_leave_img(None)
        super().leaveEvent(event)