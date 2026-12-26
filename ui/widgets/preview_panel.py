# -*- coding: utf-8 -*-
"""右侧预览区：按显示顺序把每个重复组的全部图片并排展示，跟组挂钩、无需点击。

从左到右铺，放不下自动换行。每个缩略图：
- 悬停：高亮描边动画 + 触发放大悬浮预览；
- 单击：选中高亮动画；
- 双击：打开大图预览对话框。
并提供与左侧结果树联动的滚动定位（按组 key）。
"""
import os
import threading

from PyQt6.QtCore import (
    QPoint, QRect, QRectF, QSize, Qt, QTimer, QVariantAnimation, pyqtSignal,
)
from PyQt6.QtGui import (
    QColor, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPalette,
    QPen, QPixmap,
)
from PyQt6.QtWidgets import (
    QScrollArea, QWidget, QFrame, QVBoxLayout, QLabel, QLayout,
    QDialog, QPushButton, QHBoxLayout, QSizeGrip,
)

from ..icons import icon as _icon
from ..motion import FAST_MS, fade_in
from ..utils import load_preview_qimage
from .scroll_fade import ScrollFade
from .skeleton import SkeletonBlock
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
    """单张可交互缩略图：悬停高亮动画 + 单击放大预览 + 双击放大预览。"""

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
        self._selected = False
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(FAST_MS)
        self._anim.valueChanged.connect(self._on_anim)
        self.setToolTip(path)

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
        if not self._selected:
            self.animate_to(0.85)
        if self._on_hover is not None:
            self._on_hover(self.path, self._global_pos())
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovering = False
        if not self._selected:
            self.animate_to(0.0)
        if self._on_leave is not None:
            self._on_leave(self.path)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._selected = True
            self.animate_to(1.0)
            # 单击左键 → 放大查看
            if self._on_click is not None:
                self._on_click(self.path)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._selected = True
            self.animate_to(1.0)
            if self._on_click is not None:
                self._on_click(self.path)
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


class LargePreviewDialog(QDialog):
    """点击缩略图后的大图预览：后台线程解码，不阻塞界面；支持前后切换预览图。

    解码期间用主题感知骨架块占位（替代“加载中…”文本），就绪后淡入实图。

    外观（v63）：无边框圆角卡片，底色随主题（surface→background 竖向渐变），
    顶部自绘标题区（文件名 + 序号 + 关闭），图区是带描边的浅色"画框"渐变，
    不再是一整片系统灰底。
    """

    # 后台线程解码完成 → 回主线程渲染（QPixmap/控件操作不可在子线程做）
    # 带上令牌：快速前后切换时丢弃过期结果，避免旧图覆盖新图
    _decoded = pyqtSignal(int, object)

    RADIUS = 14          # 卡片圆角
    HEAD_H = 56          # 顶部标题区高度（也是拖拽热区）

    def __init__(self, paths, start_index=0, parent=None):
        super().__init__(parent)
        self._paths = list(paths)
        self._index = max(0, min(start_index, len(self._paths) - 1)) if self._paths else 0
        self._decoding = False
        self._token = 0
        self._name_full = ""
        self._drag_offset = None
        # 无边框圆角卡片（去掉系统标题栏的灰底）；窗口整体仍可拖动
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(760, 580)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(10)

        # ---- 顶部：文件名 + 序号 + 关闭（整条可拖动） ----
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
        hair = QFrame()          # 标题与图区之间的细分隔线
        hair.setProperty("role", "hairline")
        hair.setFixedHeight(1)
        lay.addWidget(hair)

        # ---- 图区：带描边的渐变画框，图片居中留白（留白由布局边距给，避免 QSS 边框吃掉 margin） ----
        self._stage = QFrame()
        self._stage.setObjectName("PreviewStage")
        self._stage.setMinimumSize(640, 440)
        stage_lay = QVBoxLayout(self._stage)
        stage_lay.setContentsMargins(12, 12, 12, 12)
        self._image = QLabel()
        self._image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        stage_lay.addWidget(self._image)
        lay.addWidget(self._stage, 1)
        self._skel = SkeletonBlock(self._image, radius=10)

        # ---- 底部：上一张 / 下一张 + 右下角缩放手柄 ----
        bar = QHBoxLayout()
        bar.setSpacing(10)
        self._btn_prev = QPushButton("上一张")
        bind_icon(self._btn_prev, "arrow-left")
        self._btn_prev.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_prev.clicked.connect(self._go_prev)
        bar.addWidget(self._btn_prev)
        bar.addStretch(1)
        self._btn_next = QPushButton("下一张")
        bind_icon(self._btn_next, "arrow-right")
        self._btn_next.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_next.clicked.connect(self._go_next)
        bar.addWidget(self._btn_next)
        grip = QSizeGrip(self)
        grip.setFixedSize(14, 14)
        bar.addWidget(grip, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        lay.addLayout(bar)

        self._decoded.connect(self._on_decoded)
        self._set_index()
        self._decode_current()

    # ------------------------------------------------------------- 自绘卡片

    def paintEvent(self, event):
        """整窗自绘：圆角 + 主题渐变底 + 1px 描边（等效"美化后的窗口边框"）。"""
        pal = self.palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, self.RADIUS, self.RADIUS)
        grad = QLinearGradient(0, rect.top(), 0, rect.bottom())
        grad.setColorAt(0.0, pal.color(QPalette.ColorRole.Base))     # 顶部略亮
        grad.setColorAt(1.0, pal.color(QPalette.ColorRole.Window))   # 底部回归背景
        p.setPen(QPen(pal.color(QPalette.ColorRole.Mid), 1))
        p.setBrush(grad)
        p.drawPath(path)

    # ------------------------------------------------------------- 拖动 / 尺寸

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
        self._center_skeleton()
        self._elide_name()

    def showEvent(self, event):
        super().showEvent(event)
        self._center_skeleton()

    def _center_skeleton(self):
        """骨架块居中，约占图区 46%×36%（不铺满，避免误以为是真图）。"""
        r = self._image.rect()
        w = max(160, int(r.width() * 0.46))
        h = max(100, int(r.height() * 0.36))
        self._skel.setGeometry(r.x() + (r.width() - w) // 2,
                               r.y() + (r.height() - h) // 2, w, h)

    def _elide_name(self):
        """长文件名中间省略，避免撑宽窗口（悬停有完整名 tooltip）。"""
        if not self._name_full or self._lbl_name.width() <= 0:
            return
        fm = QFontMetrics(self._lbl_name.font())
        self._lbl_name.setText(fm.elidedText(
            self._name_full, Qt.TextElideMode.ElideMiddle, self._lbl_name.width()))

    def _set_index(self):
        n = len(self._paths)
        self._btn_prev.setEnabled(n > 1 and self._index > 0)
        self._btn_next.setEnabled(n > 1 and self._index < n - 1)
        self._lbl_index.setText(f"{self._index + 1} / {n}" if n else "")
        cur = self._paths[self._index] if self._paths else ""
        self._name_full = os.path.basename(cur) if cur else "预览"
        self._lbl_name.setToolTip(self._name_full)
        self.setWindowTitle(self._name_full)
        self._elide_name()

    def _decode_current(self):
        if not self._paths:
            return
        self._decoding = True
        self._token += 1
        self._image.clear()
        self._center_skeleton()
        self._skel.show()
        self._skel.raise_()
        t = threading.Thread(target=self._decode,
                             args=(self._paths[self._index], self._token), daemon=True)
        t.start()

    def _decode(self, path, token):
        """后台线程：只做解码，结果交给主线程渲染。"""
        qimg = load_preview_qimage(path)
        try:
            self._decoded.emit(token, qimg)
        except RuntimeError:
            pass   # 对话框已销毁

    def _on_decoded(self, token, qimg):
        if token != self._token:
            return   # 过期结果（用户已切到别的图）
        self._decoding = False
        if qimg is not None and not qimg.isNull():
            self._show(qimg)
        else:
            self._skel.hide()
            self._image.setText("无法预览")

    def _show(self, qimg):
        # 等比限制在图区内（画框留白由布局边距提供）
        pm = QPixmap.fromImage(qimg)
        avail = self._image.size()
        scaled = pm.scaled(avail.width(), avail.height(),
                           Qt.AspectRatioMode.KeepAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
        self._image.setPixmap(scaled)
        self._skel.hide()
        fade_in(self._image, FAST_MS)

    def _go_prev(self):
        if self._index > 0:
            self._index -= 1
            self._set_index()
            self._decode_current()

    def _go_next(self):
        if self._index < len(self._paths) - 1:
            self._index += 1
            self._set_index()
            self._decode_current()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Up):
            self._go_prev()
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Right, Qt.Key.Key_Down):
            self._go_next()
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