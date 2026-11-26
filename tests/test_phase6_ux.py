# -*- coding: utf-8 -*-
"""阶段6 无头冒烟：动画观感 + 自适应窗口。

覆盖：
- MainWindow 页面切换动画（透明度效果应用后清除）；
- 响应式侧边栏：窄窗口收为图标条 / 宽窗口恢复文字；
- Toast 通知展示与动画启动；
- 窗口几何持久化：保存 config.WINDOW_GEOMETRY + 启动恢复。
"""
import os
import sys
import time
import shutil
import tempfile
import threading
from collections import OrderedDict

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from core import config
from core.media_features import FeatureExtractor
from ui.theme.theme_manager import ThemeManager
from ui.main_window import MainWindow
from ui.widgets.toast import Toast

failures = []


def check(name, cond, extra=""):
    if cond:
        print(f"  ✓ {name}")
    else:
        failures.append(name)
        print(f"  ✗ {name} {extra}")


def main():
    app = QApplication.instance() or QApplication(sys.argv)

    tmp_dir = tempfile.mkdtemp(prefix="dupfinder_p6_")
    config.CONFIG_FILE = os.path.join(tmp_dir, "config.json")
    cfg = config.load()
    cfg["MIN_WINDOW_SIZE"] = [400, 300]   # 便于离屏 800x600 下测试几何
    config.save(cfg)
    cfg = config.load()

    tm = ThemeManager(app, cfg["COLORS"])
    tm.apply("dark", animate=False)
    extractor = FeatureExtractor(OrderedDict(), feature_cache_max=500, lock=threading.Lock())

    win = MainWindow(cfg, tm, extractor)
    win.show()
    app.processEvents()

    # ================= 页面切换动画 =================
    print("\n[页面切换动画]")
    win.set_current_page("cluster")
    app.processEvents()
    page = win._pages["cluster"]
    check("切换后当前页正确", win._stack.currentWidget() is page)
    check("切换动画效果已应用", page.graphicsEffect() is not None)
    # 等动画播完（240ms 内），效果应被清除
    deadline = time.time() + 1.0
    while time.time() < deadline and page.graphicsEffect() is not None:
        app.processEvents()
        time.sleep(0.01)
    check("动画结束效果清除", page.graphicsEffect() is None)
    check("切页后位置复位", page.pos().x() == 0 and page.pos().y() == 0,
          f"pos={page.pos()}")

    # 历史页激活钩子（page_activated 触发刷新不报错）
    win.set_current_page("history")
    app.processEvents()
    check("历史页激活无异常", win._stack.currentWidget() is win._pages["history"])

    # ================= 响应式侧边栏 =================
    print("\n[响应式侧边栏]")
    win.resize(1400, 850)
    app.processEvents()
    check("宽窗口侧边栏 190", win._sidebar.width() == 190, f"w={win._sidebar.width()}")
    check("宽窗口显示文字", "扫描与查重" in win.nav_list.item(0).text())
    check("版本号可见", win._sidebar_ver.isVisible())

    win.resize(900, 700)
    app.processEvents()
    check("窄窗口侧边栏 56", win._sidebar.width() == 56, f"w={win._sidebar.width()}")
    check("窄窗口隐藏文字", win.nav_list.item(0).text() == "")
    check("窄窗口有 tooltip", win.nav_list.item(0).toolTip() == "扫描与查重")
    check("窄窗口版本号隐藏", not win._sidebar_ver.isVisible())

    win.resize(1400, 850)
    app.processEvents()
    check("恢复宽窗口文字", "扫描与查重" in win.nav_list.item(0).text()
          and win._sidebar.width() == 190)

    # ================= Toast =================
    print("\n[Toast 通知]")
    Toast.popup(win, "测试通知：操作成功", "success")
    app.processEvents()
    toasts = win.findChildren(Toast)
    visible = [t for t in toasts if t.isVisible()]
    check("Toast 已创建并显示", len(visible) >= 1, f"n={len(visible)}")
    if visible:
        check("Toast 带透明度动画", visible[0].graphicsEffect() is not None)
        visible[0].close()   # 手动关闭，触发堆叠清理
        app.processEvents()
        remaining = [t for t in win.findChildren(Toast) if t.isVisible()]
        check("Toast 关闭后清理", len(remaining) == 0, f"n={len(remaining)}")

    # ================= 窗口几何持久化 =================
    print("\n[窗口几何持久化]")
    win.setGeometry(10, 10, 700, 500)
    app.processEvents()
    win._save_geometry()
    cfg2 = config.load()
    check("几何写入 config", cfg2.get("WINDOW_GEOMETRY") == "10,10,700,500",
          f"g={cfg2.get('WINDOW_GEOMETRY')}")

    win.close()
    win2 = MainWindow(cfg2, tm, extractor)
    win2.show()
    app.processEvents()
    g = win2.geometry()
    check("几何启动恢复", (g.x(), g.y(), g.width(), g.height()) == (10, 10, 700, 500),
          f"g=({g.x()},{g.y()},{g.width()},{g.height()})")
    win2.close()
    # win2 构造时也会预建扫描页 → 缩略图线程；不回收会在解释器退出时原生崩溃
    win2._pages["scan"].thumb_manager.shutdown()

    # ================= 清理 =================
    win._pages["scan"].thumb_manager.shutdown()
    win.deleteLater()
    win2.deleteLater()
    app.processEvents()
    try:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    except Exception:
        pass

    print("\n" + "=" * 40)
    if failures:
        print(f"失败 {len(failures)} 项：{failures}")
        return 1
    print("阶段6 冒烟全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
