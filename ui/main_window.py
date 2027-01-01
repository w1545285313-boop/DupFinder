# -*- coding: utf-8 -*-
"""主窗口：侧边栏工具分类导航 + QStackedWidget + 顶栏状态 + 启动淡入。

阶段6增强：
- 页面切换：淡入 + 上移滑入动画；
- 响应式侧边栏：窗口变窄时收成纯图标条；
- 窗口几何持久化：关闭时写入 config.WINDOW_GEOMETRY，启动恢复；
- 切页时调用各页 page_activated()（历史页自动刷新等）。

毛玻璃主题（dist_v22）：
- 新增 frost_light/frost_dark 主题（无边框 + WA_TranslucentBackground）；
- FrostBackdrop 铺全窗模糊背景（透桌面/内置背景图两模式，纯软件方案）；
- 自绘标题栏（TitleBar 拖拽/双击最大化 + 窗口控制按钮）；
- nativeEvent 处理 WM_NCHITTEST 实现无边框边缘缩放。
"""
import ctypes
import ctypes.wintypes as wt
import logging
from collections.abc import MutableMapping

from PyQt6.QtCore import (
    Qt, QPropertyAnimation, QEasingCurve, QPoint, QEvent, QEventLoop, QTimer,
    QParallelAnimationGroup, QAbstractAnimation, QRect, pyqtSignal,
)
from PyQt6.QtGui import QPainter
from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QListWidgetItem, QStackedWidget, QLabel, QPushButton, QFrame, QSizePolicy,
    QGraphicsOpacityEffect, QApplication,
)

from core import config
from core.cache_db import get_setting, set_setting, init_cache_db
from .pages.scan_page import ScanPage
from .pages.cluster_page import ClusterPage
from .pages.meta_page import MetaPage
from .pages.history_page import HistoryPage
from .pages.settings_page import SettingsPage
from .icons import icon, retint_tree, set_tint as icons_set_tint
from .motion import BASE_MS, SLOW_MS, EASE_STANDARD
from .widgets.titlebar import TitleBar
from .widgets.frost_backdrop import FrostBackdrop
from .widgets.nav_list import NavListWidget
from .widgets.press_feedback import install as install_press_feedback

logger = logging.getLogger("dupfinder")

user32 = ctypes.windll.user32
user32.ScreenToClient.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
user32.ScreenToClient.restype = wt.BOOL

# 工具分类（侧边栏 5 类）
NAV_ITEMS = [
    ("扫描与查重", "scan"),
    ("智能工具", "cluster"),
    ("元数据", "result"),
    ("历史记录", "history"),
    ("管理设置", "settings"),
]

# 宽度低于该值时侧边栏收为图标条
_SIDEBAR_NARROW_WIDTH = 1080
_SIDEBAR_WIDE = 190
_SIDEBAR_NARROW = 56

# 四主题循环顺序与按钮文案（纯文本，图标由 QSS/控件统一着色；emoji 在深浅主题下
# 字重与色彩不受控，会把"专业工具"的观感拉成聊天软件）
THEME_LABELS = {
    "dark": "深色",
    "light": "浅色",
    "frost_light": "毛玻璃 · 浅",
    "frost_dark": "毛玻璃 · 深",
}
_THEME_CYCLE = ["dark", "light", "frost_light", "frost_dark"]

# ---- 无边框边缘缩放（WM_NCHITTEST）----
WM_NCHITTEST = 0x0084
HTCLIENT, HTLEFT, HTRIGHT, HTTOP, HTBOTTOM = 1, 10, 11, 12, 15
HTTOPLEFT, HTTOPRIGHT, HTBOTTOMLEFT, HTBOTTOMRIGHT = 13, 14, 16, 17
_RESIZE_EDGE = 8


class _LazyPages(MutableMapping):
    """页面注册表：键集合是全部页面（含未构造的），取值时才真正构造。

    这样"有哪些页"与"哪些页已实例化"解耦：遍历键不会触发构造，
    直接 `pages["settings"]` 才建页面，冷启动只需付扫描页的代价。
    """

    def __init__(self, owner, factories):
        self._owner = owner
        self._factories = factories
        self._pages = {}

    def __getitem__(self, key):
        page = self._pages.get(key)
        if page is None:
            if key not in self._factories:
                raise KeyError(key)
            page = self._owner._create_page(key)
        return page

    def __setitem__(self, key, value):
        self._pages[key] = value

    def __delitem__(self, key):
        del self._pages[key]

    def __iter__(self):
        return iter(self._factories)

    def __len__(self):
        return len(self._factories)

    def __contains__(self, key):
        return key in self._factories

    def created(self) -> dict:
        """已实例化的页面（不触发构造），供保存会话等遍历用。"""
        return dict(self._pages)


class MainWindow(QMainWindow):
    # 重型依赖后台探测完成信号：工作线程 emit，Qt 自动排队到主线程执行
    # （替代原来在工作线程里调 QTimer.singleShot 的写法，那种写法不会回调）
    deps_ready = pyqtSignal()

    def __init__(self, app_cfg: dict, theme_manager, extractor=None, theme="frost_light"):
        super().__init__()
        self._cfg = app_cfg
        self._tm = theme_manager
        self._theme = theme
        self._pages = {}
        self._backdrop = None
        self._shell_holds = []   # 换壳遮挡窗（毛玻璃抓屏时需一并隐藏）
        self._soft_max = False   # 无边框窗口的"软件最大化"（不碰 OS 窗口状态）
        self._normal_geo_hint = None   # 持续记录的还原态几何（见 _track_normal_geo）
        self.deps_ready.connect(self.on_deps_ready)
        if extractor is None:
            from core.media_features import FeatureExtractor
            import threading
            from collections import OrderedDict
            extractor = FeatureExtractor(
                feature_cache=OrderedDict(),
                feature_cache_max=int(app_cfg.get("MAX_THUMB_CACHE", 500)) * 2,
                lock=threading.Lock(),
            )
        self._extractor = extractor

        self.setWindowTitle(app_cfg.get("APP_TITLE", "重复文件查找工具"))
        size = app_cfg.get("DEFAULT_WINDOW_SIZE", "1400x850")
        try:
            w, h = (int(x) for x in str(size).split("x"))
        except Exception:
            w, h = 1400, 850
        min_size = app_cfg.get("MIN_WINDOW_SIZE", [900, 700])
        self.resize(w, h)
        self.setMinimumSize(min_size[0], min_size[1])
        self._restore_geometry(app_cfg)

        # 无边框 + 透明背景（毛玻璃）在显示前就绪
        self._apply_frost_frame(self._theme in config.FROST_THEMES)

        self._sidebar_narrow = False
        # 自适应收窄：内容就位（如扫描完成）→ 侧栏自动收成图标条给内容让位；
        # 只有点击图标才临时展开，之后再操作其他区域自动收回。
        self._sidebar_auto = False
        self._sidebar_user_expanded = False
        self._sidebar_anim = None
        self._build_ui()
        self._sync_backdrop()
        self._fade_in()

    # ---------- UI 构建 ----------
    def _build_ui(self):
        root = QWidget(objectName="AppRoot")
        self.setCentralWidget(root)
        main_lay = QVBoxLayout(root)
        main_lay.setContentsMargins(0, 0, 0, 0)
        main_lay.setSpacing(0)

        self.topbar = self._build_topbar()
        main_lay.addWidget(self.topbar)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self._build_sidebar())

        self._stack = QStackedWidget(objectName="ContentStack")
        self._register_pages()
        self._restore_session()
        body.addWidget(self._stack, 1)
        main_lay.addLayout(body, 1)

        # 全局按压反馈（唯一一份，挂在 QApplication 上）
        install_press_feedback(QApplication.instance())

    def _build_topbar(self) -> QWidget:
        bar = TitleBar()
        bar.theme_btn.clicked.connect(self._toggle_theme)
        # 无边框（毛玻璃）才显示窗口控制按钮
        bar.controls.setVisible(self._theme in config.FROST_THEMES)
        return bar

    def _build_sidebar(self) -> QWidget:
        side = QWidget(objectName="SideBar")
        self._sidebar = side
        side.setFixedWidth(_SIDEBAR_WIDE)
        lay = QVBoxLayout(side)
        lay.setContentsMargins(10, 12, 10, 12)
        lay.setSpacing(4)

        self.nav_list = NavListWidget(objectName="SidebarList")
        for label, key in NAV_ITEMS:
            item = QListWidgetItem(icon(key), label)
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.nav_list.addItem(item)
        self.nav_list.currentRowChanged.connect(self._switch_page)
        # 图标条状态下点图标 → 临时展开，让用户确认页名；随后操作其他区域自动收回
        self.nav_list.itemClicked.connect(self._on_nav_item_clicked)
        lay.addWidget(self.nav_list, 1)

        ver = QLabel("v2.3 · PyQt6")
        ver.setProperty("role", "caption")
        ver.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._sidebar_ver = ver
        lay.addWidget(ver)
        return side

    def _register_pages(self):
        # 启动只建默认页（扫描页）；其余页面首次导航时再构造，缩短冷启动。
        # 信号在页面创建时统一接线（_wire_page），不依赖创建顺序。
        self._factories = {
            "scan": lambda: ScanPage(extractor=self._extractor, app_cfg=self._cfg),
            "cluster": lambda: ClusterPage(extractor=self._extractor, app_cfg=self._cfg),
            "result": lambda: MetaPage(),
            "history": lambda: HistoryPage(),
            "settings": lambda: SettingsPage(app_cfg=self._cfg, theme_manager=self._tm),
        }
        self._pages = _LazyPages(self, self._factories)
        # 每个页面先在栈里占一个轻量占位，保证"栈内页数"从一开始就是 5；
        # 真正访问时用实体页面原地替换占位（栈顺序不变，切页索引不受影响）。
        self._placeholders = {}
        for key in self._factories:
            holder = QWidget()
            self._placeholders[key] = holder
            self._stack.addWidget(holder)
        QApplication.instance().installEventFilter(self)
        self._pages["scan"]

    def _create_page(self, key: str):
        """构造并注册一个页面（仅在首次访问时调用），原地替换占位控件。"""
        page = self._factories[key]()
        self._pages._pages[key] = page
        holder = self._placeholders.pop(key, None)
        if holder is not None:
            idx = self._stack.indexOf(holder)
            was_current = self._stack.currentWidget() is holder
            self._stack.insertWidget(idx, page)
            self._stack.removeWidget(holder)
            holder.deleteLater()
            if was_current:
                # 占位被替换时 QStackedWidget 会切到别的占位，这里把当前页还原
                self._stack.setCurrentWidget(page)
        else:
            self._stack.addWidget(page)
        if self._stack.currentWidget() is None:
            self._stack.setCurrentWidget(page)
        self._wire_page(key, page)
        return page

    def _page(self, key: str):
        """取页面；未创建则按需构造、入栈并接线。"""
        if key not in self._factories:
            return None
        return self._pages[key]

    def _wire_page(self, key: str, page: QWidget):
        """页面级信号接线（创建时执行一次）。"""
        if key == "scan":
            # 扫描完成/清空结果 → 侧栏让位或复位
            page.content_changed.connect(self._on_content_changed)
        elif key == "history":
            # 历史记录 → 回填扫描页并跳转
            page.scan_requested.connect(self._rescan_from_history)
        elif key == "settings":
            page.theme_changed.connect(self.set_theme)                              # 主题变更 → 顶栏按钮
            page.frost_backdrop_changed.connect(self._on_frost_backdrop_changed)    # 毛玻璃背景
            page.shortcuts_changed.connect(self._on_shortcuts_changed)              # 快捷键即时重绑
            page.mouse_actions_changed.connect(self._on_mouse_actions_changed)      # 鼠标手势

    def on_deps_ready(self):
        """重型依赖（TF/CLIP）后台探测完成：刷新各页的功能可用性。

        启动时为快速出窗曾跳过这三个慢导入，此处把它们的结果应用到界面
        （目前只有聚类页的“深度特征”受其影响）。
        """
        page = self._pages.created().get("cluster")
        refresh = getattr(page, "refresh_dep_gating", None)
        if callable(refresh):
            refresh()

    def _rescan_from_history(self, folders):
        """历史记录"重新扫描"：回填扫描页文件夹列表并切到扫描页。"""
        scan_page = self._pages["scan"]
        scan_page.folder_list.clear()
        for folder in folders:
            scan_page.folder_list.addItem(folder)
        self.set_current_page("scan")

    def _switch_page(self, row: int):
        if 0 <= row < len(NAV_ITEMS):
            page = self._page(NAV_ITEMS[row][1])
            if page is not None:
                self._switch_to(page)

    def set_current_page(self, key: str):
        page = self._page(key)
        if page is None:
            return
        for i, (_, k) in enumerate(NAV_ITEMS):
            if k == key:
                self.nav_list.setCurrentRow(i)          # 触发 _switch_page（动画）
                if self._stack.currentWidget() is not page:
                    self._switch_to(page)               # 行未变化时兜底
                return

    def _restore_session(self):
        """启动恢复：上次选中文件夹/模式/线程数 + 上次所在页面（来自 settings 表）。"""
        try:
            init_cache_db()
            state = get_setting("scan_state", None)
            if isinstance(state, dict):
                scan = self._pages["scan"]
                for f in (state.get("folders") or []):
                    if isinstance(f, str) and scan.folder_list.findItems(f, Qt.MatchFlag.MatchExactly) == []:
                        scan.folder_list.addItem(f)
                mode = state.get("mode")
                if mode:
                    idx = scan.mode_combo.findData(mode)
                    if idx >= 0:
                        scan.mode_combo.setCurrentIndex(idx)
                threads = state.get("thread_count")
                if threads:
                    scan.thread_spin.setValue(int(threads))
            last = get_setting("last_page", "scan")
            if last in self._factories:
                self.set_current_page(last)
        except Exception as e:
            logger.warning("恢复会话失败：%s", e)

    def _save_session(self):
        """退出前保存：扫描页文件夹/模式/线程数 + 当前页面。"""
        try:
            scan = self._pages["scan"]
            folders = [scan.folder_list.item(i).text() for i in range(scan.folder_list.count())]
            set_setting("scan_state", {
                "folders": folders,
                "mode": scan.mode_combo.currentData(),
                "thread_count": scan.thread_spin.value(),
            })
            last = "scan"
            current = self._stack.currentWidget()
            # 只遍历已实例化的页面：直接 items() 会把尚未访问的页全部构造出来
            for key, page in self._pages.created().items():
                if current is page:
                    last = key
                    break
            set_setting("last_page", last)
        except Exception as e:
            logger.warning("保存会话失败：%s", e)

    def _switch_to(self, page: QWidget):
        """切页：设置当前页 → 播放淡入上移动画 → 调用页面激活钩子。"""
        self._stack.setCurrentWidget(page)
        self._play_page_anim(page)
        if hasattr(page, "page_activated"):
            try:
                page.page_activated()
            except Exception as e:
                logger.warning("页面激活钩子异常：%s", e)

    def _play_page_anim(self, page: QWidget):
        """新页淡入 + 自下而上轻滑（200ms）。

        连点导航时上一组动画可能还在跑：旧的 QGraphicsOpacityEffect 依然挂在
        旧页上，两条 QPropertyAnimation 继续逐帧 paint，新的一层 effect 又压上去。
        先把旧的收干净，再起新的，保证任何时刻最多一组动画在跑。
        """
        old_page = getattr(self, "_anim_page", None)
        for attr in ("_page_anim", "_page_pos_anim"):
            old = getattr(self, attr, None)
            if old is not None:
                try:
                    old.stop()
                except RuntimeError:
                    pass   # C++ 对象已随旧页销毁
        if old_page is not None and old_page is not page:
            try:
                old_page.setGraphicsEffect(None)
                old_page.move(0, 0)
            except RuntimeError:
                pass

        effect = QGraphicsOpacityEffect(page)
        page.setGraphicsEffect(effect)
        anim = QPropertyAnimation(effect, b"opacity", page)
        anim.setDuration(BASE_MS)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.finished.connect(lambda: page.setGraphicsEffect(None))

        pos_anim = QPropertyAnimation(page, b"pos", page)
        pos_anim.setDuration(BASE_MS)
        pos_anim.setStartValue(QPoint(0, 12))
        pos_anim.setEndValue(QPoint(0, 0))
        pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        pos_anim.finished.connect(lambda: page.move(0, 0))

        self._page_anim = anim
        self._page_pos_anim = pos_anim
        self._anim_page = page
        anim.start()
        pos_anim.start()

    # ---------- 响应式侧边栏 ----------

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._track_normal_geo()
        self._apply_sidebar_mode(animate=False)
        if self._backdrop is not None:
            root = self.centralWidget()
            if root is not None:
                self._backdrop.setGeometry(root.rect())

    def moveEvent(self, event):
        super().moveEvent(event)
        self._track_normal_geo()

    def _track_normal_geo(self):
        """窗口在非放大状态下每次移动/缩放都记一份还原态几何。

        只靠 toggle_maximized 记一次不够：Win+↑、任务栏右键最大化、最小化后从
        任务栏还原（Qt 本机实测会留下"状态=Normal、几何=整屏"的脱同步态）都不经过
        那个入口，hint 一旦为空或过期，还原就只能靠损坏的 normalGeometry。
        """
        if self.is_zoomed():
            return
        g = self.geometry()
        if g.width() > 0 and g.height() > 0 and self._plausible_normal(g):
            self._normal_geo_hint = QRect(g)

    # ---------- 侧栏自适应收窄 ----------

    def _on_content_changed(self, has_content: bool):
        """内容就位（扫描完成）→ 侧栏收成图标条给内容让位；清空结果 → 侧栏复位。"""
        self._sidebar_auto = bool(has_content)
        self._sidebar_user_expanded = False
        self._apply_sidebar_mode()

    def _on_nav_item_clicked(self, item):
        """图标条状态下点图标 → 临时展开；窗口本身太窄时不展开，避免挤压内容。"""
        if not self._sidebar_narrow or not self._sidebar_auto:
            return
        if self.width() < _SIDEBAR_NARROW_WIDTH:
            return
        self._sidebar_user_expanded = True
        self._apply_sidebar_mode()

    def _wants_sidebar_narrow(self) -> bool:
        if self.width() < _SIDEBAR_NARROW_WIDTH:
            return True
        return self._sidebar_auto and not self._sidebar_user_expanded

    def _apply_sidebar_mode(self, animate: bool = True, force: bool = False):
        narrow = self._wants_sidebar_narrow()
        if narrow == self._sidebar_narrow and not force:
            return
        self._sidebar_narrow = narrow
        self._set_nav_compact(narrow)
        self._sidebar_ver.setVisible(not narrow)
        self._animate_sidebar_width(_SIDEBAR_NARROW if narrow else _SIDEBAR_WIDE, animate)

    def _set_nav_compact(self, compact: bool):
        """图标条：文字置空、图标居中、用 tooltip 兜住页名；选中底色一并清掉。"""
        self.nav_list.set_compact(compact)
        for i in range(self.nav_list.count()):
            item = self.nav_list.item(i)
            if compact:
                item.setText("")
                item.setToolTip(NAV_ITEMS[i][0])
            else:
                item.setText(NAV_ITEMS[i][0])
                item.setToolTip("")

    def _animate_sidebar_width(self, target: int, animate: bool):
        self._stop_sidebar_anim()
        if not animate:
            self._sidebar.setFixedWidth(target)
            return
        group = QParallelAnimationGroup(self)
        for prop in (b"minimumWidth", b"maximumWidth"):
            anim = QPropertyAnimation(self._sidebar, prop, self)
            anim.setDuration(SLOW_MS)
            anim.setStartValue(self._sidebar.width())
            anim.setEndValue(target)
            anim.setEasingCurve(EASE_STANDARD)
            group.addAnimation(anim)
        # 动画结束钉死宽度，避免后续布局再次拉扯
        group.finished.connect(lambda: self._sidebar.setFixedWidth(target))
        self._sidebar_anim = group
        group.start()

    def _stop_sidebar_anim(self):
        if self._sidebar_anim is not None:
            self._sidebar_anim.stop()
            self._sidebar_anim.deleteLater()
            self._sidebar_anim = None

    def eventFilter(self, obj, event):
        """临时展开的侧栏：操作侧栏以外任何区域就自动收回图标条。"""
        if (event.type() == QEvent.Type.MouseButtonPress
                and self._sidebar_auto and self._sidebar_user_expanded
                and isinstance(obj, QWidget) and not self._is_in_sidebar(obj)):
            self._sidebar_user_expanded = False
            self._apply_sidebar_mode()
        return super().eventFilter(obj, event)

    def _is_in_sidebar(self, widget) -> bool:
        w = widget
        while w is not None:
            if w is self._sidebar:
                return True
            w = w.parentWidget()
        return False

    # ---------- 窗口几何持久化 ----------

    def _restore_geometry(self, app_cfg: dict):
        self._normal_geo_hint = None
        g = app_cfg.get("WINDOW_GEOMETRY", "")
        if not g:
            return
        try:
            x, y, w, h = (int(v) for v in str(g).split(","))
            screen = QApplication.primaryScreen().availableGeometry()
            # 粗校验：尺寸不超过工作区、左上角落在工作区内；满屏/近满屏尺寸直接丢弃
            # （旧版本在最大化状态下关窗会把整屏尺寸写进配置，按它开窗就再也还原不回来）
            if (0 < w <= screen.width() and 0 < h <= screen.height()
                    and not (w >= screen.width() - 2 and h >= screen.height() - 2)
                    and screen.x() <= x <= screen.right()
                    and screen.y() <= y <= screen.bottom()):
                self.setGeometry(x, y, w, h)
        except Exception:
            pass

    def _save_geometry(self):
        # 最大化时 geometry() 是整屏尺寸，存下去会让下次启动"一开就是全屏"，
        # 而且那份整屏矩形还会被当成合法还原态 → 之后最大化就再也还原不了。
        # 一律存我们自己记的还原态（normalGeometry 不可靠，见 _known_normal_geo）。
        geo = self.geometry()
        if self.is_zoomed() or not self._plausible_normal(geo):
            geo = self._known_normal_geo() or self._fallback_normal_geo() or geo
        try:
            config.update(
                WINDOW_GEOMETRY=f"{geo.x()},{geo.y()},{geo.width()},{geo.height()}")
        except Exception as e:
            logger.warning("保存窗口几何失败：%s", e)

    # ---------- 最大化/还原 ----------

    def _available_geometry(self) -> QRect:
        try:
            scr = self.screen() or QApplication.primaryScreen()
            if scr is not None:
                return scr.availableGeometry()
        except Exception:
            pass
        return QRect(0, 0, 1280, 800)

    def _plausible_normal(self, rect) -> bool:
        """这份几何像不像"还原态"：矩形有效，且没有占满整个工作区。

        实测损坏的 normalGeometry 长这样：0,31,1904,1011 / 0,-8,1920,1027，
        宽高都贴着工作区（1920×1050），只比整屏少一点点。这类矩形一旦被当成
        还原目标，还原就等于没还原。用 92% 当阈值：贴边吸附的正常窗口通常只
        在某一维度接近满（高或宽），两个维度同时 ≥92% 才算"满屏"。
        """
        if rect is None or not rect.isValid():
            return False
        if rect.width() <= 0 or rect.height() <= 0:
            return False
        avail = self._available_geometry()
        return (rect.width() < avail.width() * 0.92
                or rect.height() < avail.height() * 0.92)

    def is_zoomed(self) -> bool:
        """是否处于"放大"状态：OS 最大化 / 全屏 / 无边框窗口的软件最大化。"""
        return (bool(getattr(self, "_soft_max", False))
                or self.isMaximized() or self.isFullScreen())

    def _known_normal_geo(self):
        """还原态几何：优先自己记录的那份，其次 Qt 的 normalGeometry（若合理）。"""
        hint = getattr(self, "_normal_geo_hint", None)
        if self._plausible_normal(hint):
            return QRect(hint)
        nm = self.normalGeometry()
        if self._plausible_normal(nm):
            return QRect(nm)
        return None

    def toggle_maximized(self):
        """最大化/还原统一入口。

        无边框（毛玻璃）窗口一律走"软件最大化"：把窗口几何设成工作区，不碰 OS
        窗口状态。原因（实跑复现，非推测）：换 flags 重建 HWND 之后，Windows 不再
        认得这个窗口的还原矩形，showNormal() 之后几百毫秒内窗口会被重新最大化、
        紧随其后的 setGeometry 也被忽略 —— 用户报的"最大化后还原不了"就是这条
        链路。软件最大化下还原只是一次 setGeometry，全程可复现。
        """
        if self.is_zoomed():
            target = self._known_normal_geo() or self._fallback_normal_geo()
            self._soft_max = False
            if self.isMaximized():
                self.showNormal()
                if self.isMaximized():      # 系统吞掉 showNormal 时强制清状态
                    self.setWindowState(Qt.WindowState.WindowNoState)
            if target is not None:
                self.setGeometry(target)
            self.topbar.controls.refresh_max_state()
            return
        self._normal_geo_hint = self.geometry()
        if self._theme in config.FROST_THEMES:
            self._soft_max = True
            self.setGeometry(self._available_geometry())
        else:
            self.showMaximized()
        self.topbar.controls.refresh_max_state()

    def unzoom_for_drag(self, global_pos):
        """放大状态下拖标题栏：先还原，并让光标落在还原后标题栏的同一比例位置。"""
        if not self.is_zoomed():
            return
        g = self.geometry()
        ratio = 0.5
        if g.width() > 0:
            ratio = min(1.0, max(0.0, (global_pos.x() - g.x()) / g.width()))
        target = self._known_normal_geo() or self._fallback_normal_geo()
        self._soft_max = False
        if self.isMaximized():
            self.showNormal()
        if target is not None:
            self.setGeometry(target)
            self.move(int(global_pos.x() - ratio * target.width()),
                      int(global_pos.y() - 16))
        try:
            self.topbar.controls.refresh_max_state()
        except Exception as e:
            logger.warning("拖拽还原后刷新最大化按钮失败：%s", e)

    def _fallback_normal_geo(self):
        """连记录都没有时（例如外部最大化后平台把 normalGeometry 冲掉）：回到上次
        持久化的窗口尺寸，再不行给工作区 80% 的居中尺寸，总比卡死在整屏好。"""
        try:
            g = str(self._cfg.get("WINDOW_GEOMETRY", "") or "")
            x, y, w, h = (int(v) for v in g.split(","))
            cand = QRect(x, y, w, h)
            if self._plausible_normal(cand):
                return cand
        except Exception:
            pass
        avail = self._available_geometry()
        w = int(avail.width() * 0.8)
        h = int(avail.height() * 0.8)
        return QRect(avail.x() + (avail.width() - w) // 2,
                     avail.y() + (avail.height() - h) // 2, w, h)

    def closeEvent(self, event):
        self._save_geometry()
        self._save_session()
        # 先停扫描线程并等它退出（run() 收尾还会 flush 缓存），再清缓存 ——
        # 顺序反了会出现"刚删完，后台线程又写回去"。
        try:
            scan_page = self._pages.created().get("scan")
            if scan_page is not None and hasattr(scan_page, "shutdown"):
                scan_page.shutdown()
        except Exception as e:
            logger.warning("关窗前停止扫描线程失败：%s", e)
        # 关软件即清空查重缓存（只清 file_cache，settings 保留：上次页面/文件夹还在）。
        # 同步执行：窗口关闭返回前已删完，立刻重开也是空缓存；DELETE + VACUUM 是
        # 毫秒到百毫秒级，远快于程序启动。
        try:
            from core.cache_db import clear_cache
            clear_cache(vacuum=True)
        except Exception as e:
            logger.warning("关窗清空缓存失败：%s", e)
        # 先清掉主题淡化覆盖层及其动画，避免关窗瞬间动画仍在跑
        self._clear_theme_overlay()
        # 换壳遮挡窗是独立顶层窗，不关掉会拖住 quitOnLastWindowClosed
        for hold in list(self._shell_holds):
            try:
                hold.close()
            except RuntimeError:
                pass
        self._shell_holds.clear()
        super().closeEvent(event)

    # ---------- 主题 ----------
    def _sync_icon_tint(self):
        """按当前主题给图标着色并重建侧边栏图标。"""
        colors = self._tm.colors.get(self._theme, {})
        icons_set_tint(colors.get("text_secondary", "#757575"))
        for i in range(self.nav_list.count()):
            item = self.nav_list.item(i)
            key = item.data(Qt.ItemDataRole.UserRole)
            item.setIcon(icon(key))
        # 分组标题等自绘图标也跟着主题重取（图标工厂的着色色是全局的）
        for w in self.findChildren(QWidget):
            fn = getattr(w, "retint", None)
            if callable(fn):
                try:
                    fn()
                except Exception as e:
                    logger.warning("控件图标重着色失败(%s)：%s", type(w).__name__, e)
        # 按钮/菜单里的图标是按旧着色色烘焙进位图的，光清工厂缓存不会变：
        # 统一按 bind_icon 记下的名字重取一遍（否则切主题后页面图标还留旧色）。
        retint_tree(self)

    def _toggle_theme(self):
        idx = _THEME_CYCLE.index(self._theme) if self._theme in _THEME_CYCLE else 0
        nxt = _THEME_CYCLE[(idx + 1) % len(_THEME_CYCLE)]
        self.set_theme(nxt)

    def set_theme(self, theme: str):
        if theme not in THEME_LABELS:
            theme = "frost_light"
        changed = theme != self._theme
        is_frost = theme in config.FROST_THEMES
        # 原生标题栏 ↔ 无边框的重建要走 hide→setWindowFlags→show，HWND 被销毁重建，
        # 期间屏幕上会空一小段。重建时用独立置顶窗铺住旧画面；只换色时仍用窗口内快照。
        rebuild = self._frame_needs_rebuild(is_frost)
        snapshot = None
        shell_shot = None
        if changed and self.isVisible() and not self.isMinimized():
            self._clear_theme_overlay()
            if rebuild:
                shell_shot = self._grab_screen_frame()
            else:
                try:
                    snapshot = self.grab()
                except Exception:
                    snapshot = None
        hold = self._apply_frost_frame(is_frost, shell_shot)
        self._theme = theme
        self._tm.apply(theme, animate=False)
        self.topbar.theme_btn.setText(THEME_LABELS[theme])
        self.topbar.controls.setVisible(is_frost)
        self._sync_icon_tint()
        self._sync_backdrop()
        # 遮挡窗放到最后再淡出：上面还有换 QSS、铺毛玻璃背景等重活，旧画面
        # 必须一直盖着，否则空窗出现在新窗口还没画完的时候。
        if hold is not None:
            QTimer.singleShot(60, lambda h=hold: self._release_shell_hold(h))
        if snapshot is not None:
            self._fade_theme_snapshot(snapshot)
        # 落盘：标题栏那枚胶囊是用户最常切主题的入口，原来只改内存不写 THEME，
        # 重启就弹回旧主题（设置页改了才持久化）。这里统一成"切了就存"。
        if changed:
            try:
                self._cfg = config.load()   # 先取磁盘最新，避免覆盖设置页刚存的项
                self._cfg["THEME"] = theme
                if not config.save(self._cfg):
                    logger.warning("主题已切换但写入配置失败，重启后会回到旧主题")
            except Exception as e:
                logger.warning(f"保存主题失败：{e}")

    # ---------- 主题切换：快照交叉淡化 ----------
    def _clear_theme_overlay(self):
        ov = getattr(self, "_theme_overlay", None)
        anim = getattr(self, "_theme_overlay_anim", None)
        self._theme_overlay = None
        self._theme_overlay_anim = None
        # 必须先停动画再删覆盖层：QPropertyAnimation 的目标是覆盖层的子对象，
        # 运行中（尤其嵌套 processEvents 里）删除会踩到已释放的 effect。
        if anim is not None:
            try:
                anim.stop()
            except RuntimeError:
                pass
        if ov is not None:
            try:
                ov.hide()          # 立即移出画面，避免下一次 grab 把旧快照拍进去
                ov.deleteLater()
            except RuntimeError:
                pass

    def _fade_theme_snapshot(self, pixmap):
        """旧主题画面盖在新界面上淡出 190ms：只有一次全量重刷，其余是图片透明度动画。"""
        overlay = QLabel(self)
        overlay.setPixmap(pixmap)
        overlay.setGeometry(self.rect())
        overlay.setScaledContents(True)
        overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        effect = QGraphicsOpacityEffect(overlay)
        effect.setOpacity(1.0)
        overlay.setGraphicsEffect(effect)
        overlay.show()
        overlay.raise_()
        self._theme_overlay = overlay

        anim = QPropertyAnimation(effect, b"opacity", overlay)
        anim.setDuration(BASE_MS)
        anim.setStartValue(1.0)
        anim.setEndValue(0.0)
        anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._theme_overlay_anim = anim

        def _done():
            if getattr(self, "_theme_overlay_anim", None) is anim:
                self._theme_overlay_anim = None
            if getattr(self, "_theme_overlay", None) is overlay:
                self._theme_overlay = None
            overlay.deleteLater()

        anim.finished.connect(_done)
        anim.start()

    # ---------- 毛玻璃：无边框帧 + 背景层 ----------
    def _frame_needs_rebuild(self, frost: bool) -> bool:
        """当前窗口壳与目标主题是否不一致（不一致才需要重建 flags）。"""
        cur = self.windowFlags()
        want = cur | Qt.WindowType.FramelessWindowHint if frost else (
            cur & ~Qt.WindowType.FramelessWindowHint)
        return not (want == cur
                    and self.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground) == frost)

    def _grab_screen_frame(self):
        """抓窗口在屏幕上的实际像素（含原生标题栏），供换壳遮挡窗使用。"""
        frame = self.frameGeometry()
        try:
            scr = self.screen()
            if scr is not None:
                pix = scr.grabWindow(0, frame.x(), frame.y(), frame.width(), frame.height())
                if pix is not None and not pix.isNull():
                    return pix
        except Exception as e:
            logger.warning("抓取窗口画面失败：%s", e)
        try:
            return self.grab()
        except Exception:
            return None

    def _apply_frost_frame(self, frost: bool, hold_shot=None):
        """进出毛玻璃：重建窗口 flags（无边框 + 透明背景）。仅差异时重建。

        重建过程中 HWND 会被销毁再创建，屏幕上有可见空窗；hold_shot 是重建前
        抓下的窗口画面，用独立置顶窗铺住这一段。返回遮挡窗，由调用方在新窗口
        真正画完之后再释放（淡出），避免"旧画面已走、新画面未到"的空档。
        """
        if not self._frame_needs_rebuild(frost):
            return None
        cur = self.windowFlags()
        want = cur | Qt.WindowType.FramelessWindowHint if frost else (
            cur & ~Qt.WindowType.FramelessWindowHint)
        was_visible = self.isVisible()
        was_min = self.isMinimized()
        # 换壳会销毁重建 HWND：OS 最大化态和 normalGeometry 一起丢/被冲坏。
        # 所以先记下"放大中"、落好还原矩形、退回普通态，重建之后再按需恢复。
        zoomed = self.is_zoomed()
        if zoomed:
            target = (self._known_normal_geo() or self._fallback_normal_geo()
                      or QRect(self.geometry()))
            self._soft_max = False
            if self.isMaximized():
                self.showNormal()
                if self.isMaximized():
                    self.setWindowState(Qt.WindowState.WindowNoState)
            if target is not None:
                self.setGeometry(target)
        geo = self.geometry()
        hold = None
        if was_visible and hold_shot is not None:
            hold = _ShellHoldWindow(hold_shot, self.frameGeometry())
            self._shell_holds.append(hold)
            hold.show()
            # 只跑绘制事件：让遮挡窗先真正上屏，且不派发用户输入（避免换壳中途被再次触发）
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
        if was_visible and not was_min:
            self.hide()
        try:
            self.setWindowFlags(want)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, frost)
            if was_visible and not was_min:
                self.setGeometry(geo)   # 换壳不换位置，避免尺寸/位置跳变
        finally:
            if was_visible:
                if was_min:
                    # 保留放大观感：还原出来还是整屏（无边框只能软件最大化）
                    if zoomed and frost:
                        self._soft_max = True
                        self.setGeometry(self._available_geometry())
                    self.showMinimized()
                elif zoomed and frost:
                    self._soft_max = True
                    self.setGeometry(self._available_geometry())
                    self.show()
                elif zoomed:
                    self.showMaximized()
                else:
                    self.show()
                self.topbar.controls.refresh_max_state()
        return hold

    def _release_shell_hold(self, hold):
        """新窗口已上屏后释放遮挡窗（淡出自毁），并从抓屏排除名单里摘掉。"""
        def _done(h=hold):
            try:
                self._shell_holds.remove(h)
            except ValueError:
                pass
            try:
                h.deleteLater()
            except RuntimeError:
                pass

        try:
            hold.fade_out(140, _done)
        except RuntimeError:
            _done()

    def _sync_backdrop(self):
        """按当前主题同步 FrostBackdrop：毛玻璃创建/更新，普通主题隐藏。"""
        if self._theme not in config.FROST_THEMES:
            if self._backdrop is not None:
                self._backdrop.hide()
            return
        if self._backdrop is None:
            root = self.centralWidget()
            if root is None:
                return
            self._backdrop = FrostBackdrop(root)
            self._backdrop.lower()
            self._backdrop.setGeometry(root.rect())
        enabled = bool(self._cfg.get("FROST_BACKDROP_ENABLED", False))
        index = int(self._cfg.get("FROST_BACKDROP_INDEX", 0))
        # 纯主题切换不应重新抓屏+模糊（hide 窗口→抓屏→模糊→show 是卡顿主因）：
        # 背景源配置（enabled/index）未变时只复用已缓存的背景图并重绘，主题色由
        # 上层 QSS 重新着色即可。仅在首次创建或背景源配置变更时才真正重建背景。
        applied = getattr(self, "_backdrop_cfg", None)
        if applied != (enabled, index):
            # 换壳遮挡窗此刻还盖在窗口上：直接抓屏会把遮挡的旧画面抓进背景
            # （自捕获），因此延后到遮挡窗淡出后再抓。已有缓存图时直接沿用。
            defer = 260 if self._shell_holds else 0
            self._backdrop.set_backdrop(enabled, index, defer_ms=defer)
            self._backdrop_cfg = (enabled, index)
        self._backdrop.show()
        self._backdrop.lower()   # 始终保持在所有内容之下
        if applied == (enabled, index):
            self._backdrop.update()

    def _on_shortcuts_changed(self, shortcuts: dict):
        """设置页快捷键变更：同步启动快照并让扫码页即时重绑。"""
        try:
            if isinstance(shortcuts, dict):
                self._cfg["SHORTCUTS"] = shortcuts
                self._pages["scan"].refresh_shortcuts(shortcuts)
        except Exception as e:
            logger.warning("应用快捷键变更失败：%s", e)

    def _on_mouse_actions_changed(self, actions: dict):
        """设置页鼠标操作变更：同步启动快照并让扫码页结果树即时重绑手势。"""
        try:
            if isinstance(actions, dict):
                self._cfg["MOUSE_ACTIONS"] = actions
                self._pages["scan"].result_tree.set_mouse_actions(actions)
        except Exception as e:
            logger.warning("应用鼠标操作变更失败：%s", e)

    def _on_frost_backdrop_changed(self, enabled: bool, index: int):
        """设置页变更：保存配置并重画背景层。

        先重新加载磁盘最新配置再更新：self._cfg 是启动时快照，设置页保存过其他项
        （SKIP_DIRS/THEME 等）后 self._cfg 已过期，直接 save 会把刚保存的设置覆盖回
        旧值（cfg 引用分叉）。
        """
        try:
            self._cfg = config.load()
            self._cfg["FROST_BACKDROP_ENABLED"] = bool(enabled)
            self._cfg["FROST_BACKDROP_INDEX"] = int(index)
            config.save(self._cfg)
        except Exception as e:
            logger.warning("保存毛玻璃背景配置失败：%s", e)
        if self._backdrop is not None and self._theme in config.FROST_THEMES:
            self._backdrop.set_backdrop(bool(enabled), int(index))
            self._backdrop_cfg = (bool(enabled), int(index))

    # ---------- 窗口状态（最大化/还原图形同步） ----------
    def changeEvent(self, event):
        """窗口状态变化时刷新标题栏按钮图形。

        ShowMaximized/ShowNormal 之外的路径（Win+↑、拖到屏幕边缘贴边、任务栏右键
        最大化）不会经过 WindowControls._on_max，按钮图形会停在旧状态。
        """
        if event.type() == QEvent.Type.WindowStateChange:
            # 构造早期（标题栏还没建）也会收到状态变化，getattr 兜住，
            # 但不能裸 except 把真实异常一起吞掉——按钮图形不同步是可见故障，
            # 至少要留一行日志。
            controls = getattr(getattr(self, "topbar", None), "controls", None)
            if controls is not None:
                try:
                    controls.refresh_max_state()
                except Exception as e:
                    logger.warning("窗口状态变化后刷新最大化按钮失败：%s", e)
        super().changeEvent(event)

    # ---------- 无边框边缘缩放（WM_NCHITTEST） ----------
    def nativeEvent(self, eventType, message):
        # 毛玻璃为无边框透明窗口。本机精简版系统 DWM 异常，super().nativeEvent()
        # 的默认 C++ 处理会 0xC0000409 崩溃（probe_frost_diag4 实证崩溃点就在 super
        # 调用）。故拦截 windows 原生消息，一律不调 super()：仅 WM_NCHITTEST（边缘
        # 缩放）返回 True+命中值；其余返回 (False, 0)，等效于"未重写 nativeEvent"
        # （Qt 仍走正常原生消息管线，但不经过会崩的 DWM 默认处理）。
        # PyQt6 传进来的 eventType 是 QByteArray，不是 bytes：原先 `isinstance(eventType, bytes)`
        # 恒为 False，条件靠 or 右半边侥幸成立（布尔优先级 A and B or C）。这里统一用 bytes()
        # 归一化，两种类型都能正确判断。
        try:
            is_win_msg = bytes(eventType).startswith(b"windows_generic_MSG")
        except (TypeError, ValueError):
            is_win_msg = False
        if is_win_msg:
            try:
                msg = wt.MSG.from_address(int(message))
                if msg.message == WM_NCHITTEST and self._theme in config.FROST_THEMES \
                        and not self.is_zoomed():
                    # WM_NCHITTEST 的 lParam 不是指针，是**打包进整数**的屏幕坐标：
                    # 低 16 位 = x，高 16 位 = y（各按有符号 16 位解释，多屏可能为负）。
                    # 原实现 ctypes.cast(msg.lParam, POINTER(c_short)).contents 是把坐标值
                    # 当地址去解引用 —— 第一次鼠标碰到窗口边缘就是 0xC0000005 访问违例，
                    # 直接闪退（SEH 异常，Python 的 try/except 根本接不住）。
                    lparam = int(msg.lParam)
                    x = ctypes.c_short(lparam & 0xFFFF).value
                    y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                    # WM 坐标是物理像素，Qt 的全局坐标是逻辑像素；高 DPI 下必须换算
                    dpr = self.devicePixelRatioF() or 1.0
                    local = self.mapFromGlobal(QPoint(round(x / dpr), round(y / dpr)))
                    if local.x() >= 0 and local.y() >= 0:
                        hit = self._hit_test(local.x(), local.y())
                        # 只有真正命中 8px 边缘带才接管（交给系统做无边框缩放）；
                        # 内容区一律不接管，避免干扰 Qt 自己的子控件命中逻辑
                        if hit != HTCLIENT:
                            return True, hit
            except Exception:
                pass
        return False, 0

    def _hit_test(self, x: int, y: int):
        """边缘命中检测（窗口逻辑尺寸；本机 DPI=100% 时与物理坐标一致）。"""
        w, h = self.width(), self.height()
        left = x <= _RESIZE_EDGE
        right = x >= w - _RESIZE_EDGE
        top = y <= _RESIZE_EDGE
        btm = y >= h - _RESIZE_EDGE
        if top and left:
            return HTTOPLEFT
        if top and right:
            return HTTOPRIGHT
        if btm and left:
            return HTBOTTOMLEFT
        if btm and right:
            return HTBOTTOMRIGHT
        if left:
            return HTLEFT
        if right:
            return HTRIGHT
        if top:
            return HTTOP
        if btm:
            return HTBOTTOM
        return HTCLIENT

    # ---------- 启动动画 ----------
    def _fade_in(self):
        # 毛玻璃（透明窗口）下透明度动画会干扰亚克力背景合成，直接跳过
        if self._theme in config.FROST_THEMES:
            return
        effect = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(effect)
        anim = QPropertyAnimation(effect, b"opacity", self)
        anim.setDuration(BASE_MS)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.finished.connect(lambda: self.setGraphicsEffect(None))
        anim.start()


class _ShellHoldWindow(QWidget):
    """换壳遮挡窗：铺住窗口重建前的画面，新窗口上屏后淡出自毁。

    独立顶层窗（不进主窗口的子控件树），主窗口 hide() 时不受影响；置顶且
    不抢焦点、不吃鼠标，用户这一两百毫秒里看到的仍是旧画面。
    """

    def __init__(self, pixmap, rect):
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self._pix = pixmap
        self._anim = None
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setGeometry(rect)

    def paintEvent(self, event):
        if self._pix is not None and not self._pix.isNull():
            painter = QPainter(self)
            painter.drawPixmap(self.rect(), self._pix)

    def fade_out(self, ms: int = 140, on_done=None):
        self._anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._anim.setDuration(ms)
        self._anim.setStartValue(1.0)
        self._anim.setEndValue(0.0)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.finished.connect(self.close)
        if on_done is not None:
            self._anim.finished.connect(on_done)
        self._anim.start()
