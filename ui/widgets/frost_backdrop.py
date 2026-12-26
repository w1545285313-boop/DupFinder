# -*- coding: utf-8 -*-
"""毛玻璃背景层（FrostBackdrop）：铺在 AppRoot 最底层的全窗背景。

纯软件毛玻璃方案（本机无系统亚克力，见项目记忆）：
- 透桌面模式：GDI BitBlt 抓取屏幕 → PIL 高斯模糊 → 铺满窗口；
- 内置背景图模式：core.frost_backdrops 预模糊图 → 铺满窗口；
- 内容层由 QSS 半透明色叠上，透过窗口看到模糊背景 → 毛玻璃观感。

刷新：窗口 move/resize 时防抖刷新（透桌面模式重抓屏，背景图模式仅重绘）；
WA_TransparentForMouseEvents 不拦截交互。
"""
import ctypes
import ctypes.wintypes as wt
import logging

from PyQt6.QtCore import Qt, QTimer, QRect, QEvent
from PyQt6.QtGui import QImage, QPainter, QPixmap
from PyQt6.QtWidgets import QApplication, QWidget

from core import frost_backdrops

logger = logging.getLogger("dupfinder")

SRCCOPY = 0x00CC0020
gdi32 = ctypes.windll.gdi32
user32 = ctypes.windll.user32


class _BMIH(ctypes.Structure):
    _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
                ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
                ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
                ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
                ("biClrImportant", ctypes.c_uint32)]


def _grab_screen_qimage(region=None):
    """BitBlt 抓主屏 → QImage(RGB32)。失败返回 None。

    region=(x, y, w, h) 时只抓这块矩形：DIB 按区域分配，省掉整屏那一趟
    8MB 分配 + 两次 8MB 拷贝（实测整屏 36.5ms → 窗口区域 22ms）。

    句柄清理放在 finally：任何路径（含 bytes(buf) 抛 MemoryError 等异常）都释放
    DC/对象，避免长跑后 GDI 句柄耗尽。
    """
    hdc = None
    memdc = None
    hbm = None
    try:
        sw = user32.GetSystemMetrics(0)
        sh = user32.GetSystemMetrics(1)
        if sw <= 0 or sh <= 0:
            return None
        if region is None:
            x, y, w, h = 0, 0, sw, sh
        else:
            x, y, w, h = (int(v) for v in region)
            x = max(0, min(x, sw - 1))
            y = max(0, min(y, sh - 1))
            w = max(1, min(w, sw - x))
            h = max(1, min(h, sh - y))
        hdc = user32.GetDC(0)
        if not hdc:
            return None
        memdc = gdi32.CreateCompatibleDC(hdc)
        bi = _BMIH()
        bi.biSize = ctypes.sizeof(_BMIH)
        bi.biWidth = w
        bi.biHeight = -h          # 自顶向下
        bi.biPlanes = 1
        bi.biBitCount = 32
        bi.biCompression = 0
        bits = ctypes.c_void_p()
        hbm = gdi32.CreateDIBSection(hdc, ctypes.byref(bi), 0, ctypes.byref(bits), 0, 0)
        if not hbm or not bits.value:
            return None
        gdi32.SelectObject(memdc, hbm)
        ok = gdi32.BitBlt(memdc, 0, 0, w, h, hdc, x, y, SRCCOPY)
        if not ok:
            return None
        total = w * h * 4
        buf = (ctypes.c_ubyte * total).from_address(bits.value)
        data = bytes(buf)
        return QImage(data, w, h, w * 4, QImage.Format.Format_RGB32).copy()
    except Exception as e:
        logger.warning("抓屏失败：%s", e)
        return None
    finally:
        if hbm:
            gdi32.DeleteObject(hbm)
        if memdc:
            gdi32.DeleteDC(memdc)
        if hdc:
            user32.ReleaseDC(0, hdc)


def _pil_blur_to_qimage(pil_img):
    """PIL 模糊结果 → QImage(RGB888)。"""
    if pil_img is None:
        return None
    w, h = pil_img.size
    data = pil_img.tobytes("raw", "RGB")
    return QImage(data, w, h, w * 3, QImage.Format.Format_RGB888).copy()


BLUR_DIV = 4          # 模糊在 1/4 分辨率上做
BLUR_RADIUS = 16      # 在 1/4 图上取 16，等效原图约 64px（与 v84 之前的观感一致）


def _qimage_blur_small(qimg: QImage, div: int = BLUR_DIV):
    """QImage → 缩 div 倍 → PIL 高斯模糊 → QImage（**小图，不放大**）。

    比老的"全尺寸转 PIL → PIL 缩 → 模糊 → 放大回原尺寸 → 转 QImage"
    省两次全尺寸像素搬运和一次上采样：1920x1080 实测 165ms → 30ms 出头。
    上采样交给 paintEvent 的 SmoothPixmapTransform。
    """
    from PIL import ImageFilter
    if qimg is None or qimg.isNull():
        return None
    w, h = qimg.width(), qimg.height()
    if w <= 0 or h <= 0:
        return None
    tw, th = max(1, w // div), max(1, h // div)
    small = qimg.scaled(tw, th, Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.SmoothTransformation)
    pil = _screen_to_pil(small)
    pil = pil.filter(ImageFilter.GaussianBlur(BLUR_RADIUS))
    return _pil_blur_to_qimage(pil)


def _blur_pil(pil_img, div: int = BLUR_DIV):
    """缩 div 倍 → 高斯模糊 → 返回小图（不再放大回原尺寸）。"""
    from PIL import Image, ImageFilter
    w, h = pil_img.size
    if w <= 0 or h <= 0:
        return pil_img
    small = pil_img.resize((max(1, w // div), max(1, h // div)), Image.BILINEAR)
    return small.filter(ImageFilter.GaussianBlur(BLUR_RADIUS))


# 启动时（主窗口还没上屏）抓的整屏桌面图。主题从普通壳切到毛玻璃时，屏幕上
# 正盖着换壳遮挡窗，此时现场抓屏会把遮挡的旧画面抓进背景（自捕获）；用这张
# 启动快照裁剪窗口区域作背景，既不闪屏也不会抓错。之后窗口移动/缩放仍走实时抓屏。
_startup_desktop = None


def capture_startup_desktop():
    """在主窗口 show() 之前调用：缓存一张纯桌面整屏图。"""
    global _startup_desktop
    try:
        _startup_desktop = _grab_screen_qimage()
    except Exception as e:
        logger.warning("启动桌面快照失败：%s", e)
        _startup_desktop = None


class FrostBackdrop(QWidget):
    """全窗毛玻璃背景层（AppRoot 最底层）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("FrostBackdrop")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._bg = None            # 当前背景 QImage（透桌面模式是 1/4 小图）
        self._bg_exact = False     # True=透桌面的窗口区域图，绘制时拉伸铺满
        self._bg_ver = 0           # 背景版本号：变了才重新生成放大缓存
        self._bg_pm = None         # 放大后的 QPixmap 缓存（避免每帧上采样）
        self._bg_pm_key = None
        self._enabled = False      # False=透桌面，True=内置背景图
        self._index = 0
        self._capturing = False    # 正在隐藏窗口抓屏（防 showEvent 递归刷新）
        self._skip_show_refresh = False   # 延后抓屏期间跳过一次 showEvent 刷新
        # 拖动/缩放途中：40ms 一次，只做"启动快照裁切 + 小图模糊"的廉价重建，
        # 保证窗口跟手。老逻辑是 150ms 一次真抓屏，每次 165ms、掉 10 帧。
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(40)
        self._debounce.timeout.connect(lambda: self.refresh(use_cache=True))
        # 停手之后：补一次真抓屏，把背景修正成窗口背后真正的桌面。
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(800)
        # 停手也只走快照路径：真抓屏要 hide→show，窗口会在屏幕上闪一下，
        # 那比 100ms 卡顿更刺眼。快照在启动时和每次最小化时更新（见 eventFilter）。
        self._settle.timeout.connect(lambda: self.refresh(use_cache=True))

    # ---------- 对外接口 ----------
    def set_backdrop(self, enabled: bool, index: int = 0, defer_ms: int = 0):
        """设置背景源：enabled=True 用内置背景图(index)，否则透桌面。

        defer_ms > 0 表示此刻窗口区域被主题换壳遮挡窗盖着，实时抓屏会抓错；
        改为用启动桌面快照，并延后到 defer_ms 后再补一次。
        """
        self._enabled = bool(enabled)
        self._index = int(index)
        if defer_ms > 0:
            self._skip_show_refresh = True
            QTimer.singleShot(defer_ms, self._deferred_refresh)
            return
        self._skip_show_refresh = False
        self.refresh()

    def _deferred_refresh(self):
        self._skip_show_refresh = False
        self.refresh(use_cache=True)

    def refresh(self, use_cache: bool = False):
        """重建模糊背景并重绘（透桌面模式重抓屏；背景图模式取缓存图）。

        透桌面模式下 _bg 存的是 1/4 小图，由 paintEvent 平滑放大铺满，
        重建时不做全尺寸上采样。
        """
        if self._capturing:
            return
        if self._enabled:
            pil = frost_backdrops.blurred_bg(self._index)
            img = _pil_blur_to_qimage(pil)
            exact = False
        else:
            img = None
            exact = True
            if use_cache:
                # 拖动/缩放途中：只允许廉价路径。没有启动快照就**保持旧背景**，
                # 绝不回落到真抓屏（那条路含 hide/show，实测 100ms，一卡就是 6 帧）。
                # 拖动中背景错位几十像素，糊了之后肉眼基本看不出来。
                img = self._cached_desktop()
                if img is None:
                    return
            elif self._skip_show_refresh:
                img = self._cached_desktop()
                if img is None:
                    img = self._grab_transparent()
                    if img is not None:
                        img = _qimage_blur_small(img)
            else:
                img = self._grab_transparent()
                if img is not None:
                    img = _qimage_blur_small(img)
        if img is None:
            return
        self._bg = img
        self._bg_exact = exact
        self._bg_ver += 1
        self.update()

    def _cached_desktop(self):
        """用启动桌面快照裁出窗口背后那块（已模糊），不隐藏窗口、不闪屏。"""
        if _startup_desktop is None or _startup_desktop.isNull():
            return None
        src = _startup_desktop
        geo = self.window().frameGeometry()
        x = max(0, min(geo.x(), src.width() - 1))
        y = max(0, min(geo.y(), src.height() - 1))
        w = min(geo.width(), src.width() - x)
        h = min(geo.height(), src.height() - y)
        if w <= 0 or h <= 0:
            return None
        crop = src.copy(x, y, w, h)
        # 先缩到 1/4 再转 PIL：同一张图，只需搬 1/16 的像素
        return _qimage_blur_small(crop)

    def _grab_transparent(self):
        """透桌面抓屏。关键：先临时隐藏窗口再抓屏，否则会把窗口自身当前渲染
        内容（残影根因：切换背景模式时旧渐变图仍在屏上）抓进背景，形成自捕获。
        hide 后 processEvents 让窗口从屏幕移除，抓屏即纯桌面；再按窗口屏幕坐标
        裁剪出窗口背后那一块（而非整屏），模糊后 1:1 铺回才是"窗口后面的桌面
        被模糊"的毛玻璃观感；show 恢复时 showEvent 触发的 refresh 被 _capturing
        标志跳过。"""
        w = self.window()
        # 放大态（OS 最大化/全屏，以及无边框窗口的"软件最大化"）禁用
        # hide→抓屏→show 这一套：Windows 会在 hide 时丢掉还原尺寸
        # （QWidget.normalGeometry 被冲成最大化后的尺寸），再 show 回来就是
        # 1920x1050，showNormal() 也回不到原来的 1400x850 —— 用户报的"最大化后
        # 还原不了"就是这个。改用启动时桌面快照裁切；没有快照就沿用旧背景。
        # 软件最大化没有进 OS 状态，isMaximized() 为假，必须一并看 _soft_max。
        if (w.isMaximized() or w.isFullScreen()
                or getattr(w, "_soft_max", False)):
            return self._cached_desktop()
        was_visible = w.isVisible() and not w.isMinimized()
        if not was_visible:
            # 窗口此刻不在屏上，直接抓它那块矩形就是背后的桌面
            geo = w.frameGeometry()
            return _grab_screen_qimage(
                (geo.x(), geo.y(), geo.width(), geo.height()))
        self._capturing = True
        try:
            # 先取几何再 hide：hide 之后 frameGeometry 虽然还有效，但提前取更稳
            geo = w.frameGeometry()
            w.hide()
            QApplication.processEvents()
            # 只抓窗口那一块，不再抓整屏再裁
            img = _grab_screen_qimage(
                (geo.x(), geo.y(), geo.width(), geo.height()))
            w.show()
            QApplication.processEvents()
        finally:
            self._capturing = False
        return img

    # ---------- 事件 ----------
    def moveEvent(self, e):
        super().moveEvent(e)
        if not self._enabled:
            # 纯位移不重建：模糊底图上挪动窗口，肉眼几乎看不出背景"没跟着动"，
            # 重建反而要 25ms/次。等停手后由 _settle 补一次真抓屏。
            self._settle.start()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._debounce.start()
        self._settle.start()

    def showEvent(self, e):
        super().showEvent(e)
        win = self.window()
        if win is not None and not getattr(self, "_win_hooked", False):
            win.installEventFilter(self)
            self._win_hooked = True
        if self._skip_show_refresh:
            return
        # 首次显示走快照：启动时（主窗口上屏之前）已经抓好的那张桌面图，
        # 正好就是窗口现在盖住的那块，快且不会因为 hide→show 闪一下。
        self.refresh(use_cache=True)

    def eventFilter(self, obj, ev):
        """盯主窗口的最小化：那一刻窗口不在屏上，可以安全地重抓桌面快照。

        这是"背景永远不闪、又能跟着真实桌面自愈"的唯一时机——用户切走再回来、
        壁纸换了、别的窗口关了，只要中间有过一次最小化，背景就会更新到最新。
        """
        if ev.type() == QEvent.Type.WindowStateChange:
            try:
                minimized = self.window().isMinimized()
            except RuntimeError:
                minimized = False
            if minimized:
                # 120ms 让最小化动画走完，否则会把还在收缩的窗口抓进快照
                QTimer.singleShot(120, self._recapture_startup_desktop)
        return super().eventFilter(obj, ev)

    def _recapture_startup_desktop(self):
        global _startup_desktop
        try:
            if not self.window().isMinimized():
                return
        except RuntimeError:
            return
        img = _grab_screen_qimage()
        if img is not None and not img.isNull():
            _startup_desktop = img

    def paintEvent(self, e):
        p = QPainter(self)
        if self._bg is not None and not self._bg.isNull():
            # 覆盖裁剪：保持宽高比铺满窗口（背景源通常远大于窗口）
            src = self._bg
            sw, sh = src.width(), src.height()
            tw, th = self.width(), self.height()
            if sw <= 0 or sh <= 0 or tw <= 0 or th <= 0:
                p.end()
                super().paintEvent(e)
                return
            if sw == tw and sh == th:
                # 透桌面：背景 = 窗口背后那块屏幕区域，1:1 精确对位
                p.drawImage(0, 0, src)
            elif self._bg_exact:
                # 透桌面小图（1/4）：按窗口矩形平滑放大铺满。
                # 放大结果按 (版本号, 尺寸) 缓存：拖动时背景不变就不重算上采样，
                # 只有真的重建了背景或窗口尺寸变了才付那一次 ~15ms。
                key = (self._bg_ver, tw, th)
                if self._bg_pm_key != key or self._bg_pm is None:
                    self._bg_pm = QPixmap.fromImage(
                        src.scaled(tw, th, Qt.AspectRatioMode.IgnoreAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation))
                    self._bg_pm_key = key
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                p.drawPixmap(0, 0, self._bg_pm)
            else:
                # 内置背景图（1280x720 等）：覆盖裁剪铺满
                scale = max(tw / sw, th / sh)
                dw = int(sw * scale + 0.5)
                dh = int(sh * scale + 0.5)
                dx = (tw - dw) // 2
                dy = (th - dh) // 2
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                p.drawImage(QRect(dx, dy, dw, dh), src)
        p.end()
        super().paintEvent(e)


def _screen_to_pil(qimg: QImage):
    """QImage(RGB32) → PIL RGB（供模糊用）。

    frombytes 拷贝数据而非零拷贝共享：img 是函数局部 QImage，返回即析构释放 buffer；
    frombuffer 共享悬空指针会在高内存压力下偶发花屏/崩溃（use-after-free）。
    """
    from PIL import Image
    img = qimg.convertToFormat(QImage.Format.Format_ARGB32)
    ptr = img.bits()
    ptr.setsize(img.sizeInBytes())
    return Image.frombytes("RGBA", (img.width(), img.height()), bytes(ptr), "raw", "BGRA", 0, 1)
