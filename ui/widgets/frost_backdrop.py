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

from PyQt6.QtCore import Qt, QTimer, QRect
from PyQt6.QtGui import QImage, QPainter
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


def _grab_screen_qimage():
    """BitBlt 抓主屏 → QImage(RGB32)。失败返回 None。

    句柄清理放在 finally：任何路径（含 bytes(buf) 抛 MemoryError 等异常）都释放
    DC/对象，避免长跑后 GDI 句柄耗尽。
    """
    hdc = None
    memdc = None
    hbm = None
    try:
        w = user32.GetSystemMetrics(0)
        h = user32.GetSystemMetrics(1)
        if w <= 0 or h <= 0:
            return None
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
        ok = gdi32.BitBlt(memdc, 0, 0, w, h, hdc, 0, 0, SRCCOPY)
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


def _blur_pil(pil_img):
    """高性能模糊：先缩 1/4 → GaussianBlur → 放大（毛玻璃透桌面用）。"""
    from PIL import Image, ImageFilter
    w, h = pil_img.size
    if w <= 0 or h <= 0:
        return pil_img
    small = pil_img.resize((max(1, w // 4), max(1, h // 4)), Image.LANCZOS)
    small = small.filter(ImageFilter.GaussianBlur(16))
    return small.resize((w, h), Image.LANCZOS)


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
        self._bg = None            # 当前模糊背景 QImage（全屏/1280x720）
        self._enabled = False      # False=透桌面，True=内置背景图
        self._index = 0
        self._capturing = False    # 正在隐藏窗口抓屏（防 showEvent 递归刷新）
        self._skip_show_refresh = False   # 延后抓屏期间跳过一次 showEvent 刷新
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(150)
        self._debounce.timeout.connect(self.refresh)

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
        """重建模糊背景并重绘（透桌面模式重抓屏；背景图模式取缓存图）。"""
        if self._capturing:
            return
        if self._enabled:
            pil = frost_backdrops.blurred_bg(self._index)
            img = _pil_blur_to_qimage(pil)
        else:
            img = None
            if use_cache or self._skip_show_refresh:
                img = self._cached_desktop()
            if img is None:
                img = self._grab_transparent()
                if img is not None:
                    pil = _screen_to_pil(img)
                    pil = _blur_pil(pil)
                    img = _pil_blur_to_qimage(pil)
        if img is None:
            return
        self._bg = img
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
        return _pil_blur_to_qimage(_blur_pil(_screen_to_pil(crop)))

    def _grab_transparent(self):
        """透桌面抓屏。关键：先临时隐藏窗口再抓屏，否则会把窗口自身当前渲染
        内容（残影根因：切换背景模式时旧渐变图仍在屏上）抓进背景，形成自捕获。
        hide 后 processEvents 让窗口从屏幕移除，抓屏即纯桌面；再按窗口屏幕坐标
        裁剪出窗口背后那一块（而非整屏），模糊后 1:1 铺回才是"窗口后面的桌面
        被模糊"的毛玻璃观感；show 恢复时 showEvent 触发的 refresh 被 _capturing
        标志跳过。"""
        w = self.window()
        was_visible = w.isVisible() and not w.isMinimized()
        if not was_visible:
            return _grab_screen_qimage()
        self._capturing = True
        try:
            w.hide()
            QApplication.processEvents()
            img = _grab_screen_qimage()
            if img is not None:
                # hide 后窗口 geometry 仍有效；按屏幕坐标裁剪窗口背后区域
                geo = w.frameGeometry()
                sx = max(0, geo.x())
                sy = max(0, geo.y())
                w2 = min(geo.width(), img.width() - sx)
                h2 = min(geo.height(), img.height() - sy)
                if w2 > 0 and h2 > 0:
                    img = img.copy(sx, sy, w2, h2)
            w.show()
            QApplication.processEvents()
        finally:
            self._capturing = False
        return img

    # ---------- 事件 ----------
    def moveEvent(self, e):
        super().moveEvent(e)
        if not self._enabled:
            self._debounce.start()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._debounce.start()

    def showEvent(self, e):
        super().showEvent(e)
        if self._skip_show_refresh:
            return
        self.refresh()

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
