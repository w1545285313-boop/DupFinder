# -*- coding: utf-8 -*-
"""阶段7 无头冒烟：图标美化（SVG 图标集 + 主题着色 + 侧边栏联动）。

覆盖：
- 全部 icons._ICON_NAMES 名称 + result/app 都有可用的 SVG（含别名解析）；
- icon() 返回有效 QIcon，且着色色变化时返回新缓存实例；
- 着色像素校验：主题色真正渲染进位图；
- 主窗口 set_theme/_toggle_theme 同步图标着色不崩溃。
"""
import os
import sys
import shutil
import tempfile
import threading
from collections import OrderedDict

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6.QtWidgets import QApplication

from core import config
from core.media_features import FeatureExtractor
from ui import icons
from ui.theme.theme_manager import ThemeManager
from ui.main_window import MainWindow

failures = []


def check(name, cond, extra=""):
    if cond:
        print(f"  ✓ {name}")
    else:
        failures.append(name)
        print(f"  ✗ {name} {extra}")


def _svg_names():
    """所有应存在 SVG 的图标名：全量名称清单 + result + app。"""
    names = set(icons._ICON_NAMES)
    names.update(("result", "app"))
    return names


def main():
    app = QApplication.instance() or QApplication(sys.argv)

    # ================= SVG 文件齐全 =================
    print("\n[SVG 图标集]")
    missing = [n for n in sorted(_svg_names()) if icons._resolve_svg(n) is None]
    check(f"全部 {len(_svg_names())} 个图标有 SVG（含别名）", not missing,
          f"缺: {missing}")
    check("别名解析 delete→trash",
          icons._resolve_svg("delete") == icons._resolve_svg("trash"))

    # ================= icon() 有效性 =================
    print("\n[图标渲染]")
    samples = ["scan", "cluster", "result", "history", "settings", "app",
               "video", "file", "plus"]
    bad = [n for n in samples if icons.icon(n).isNull()]
    check("样本图标非空", not bad, f"空: {bad}")
    check("emoji 回退仍可用", not icons.icon("__无此名__", "AB").isNull())

    # ================= 主题着色 =================
    print("\n[主题着色]")
    icons.set_tint("#FF0000")
    ic_red = icons.icon("scan")
    icons.set_tint("#00FF00")
    ic_green = icons.icon("scan")
    check("着色色变化后返回新缓存实例", ic_red is not ic_green)
    check("工厂着色色已更新", icons._factory.tint == "#00ff00" or
          icons._factory.tint == "#00FF00")

    # 像素级校验：红色扫描图标确实有红像素
    icons.set_tint("#FF0000")
    pm = icons.icon("scan").pixmap(64, 64)
    img = pm.toImage()
    has_red = False
    for x in range(0, 64, 2):
        for y in range(0, 64, 2):
            c = img.pixelColor(x, y)
            if c.red() > 200 and c.green() < 60 and c.blue() < 60:
                has_red = True
                break
        if has_red:
            break
    check("位图中存在主题色像素", has_red)

    # ================= 主窗口联动 =================
    print("\n[主窗口图标联动]")
    tmp_dir = tempfile.mkdtemp(prefix="dupfinder_p7_")
    config.CONFIG_FILE = os.path.join(tmp_dir, "config.json")
    cfg = config.load()
    tm = ThemeManager(app, cfg["COLORS"])
    tm.apply("dark", animate=False)
    extractor = FeatureExtractor(OrderedDict(), feature_cache_max=500,
                                 lock=threading.Lock())

    win = MainWindow(cfg, tm, extractor)
    win.show()
    app.processEvents()

    win.set_theme("light")
    app.processEvents()
    check("set_theme(light) 图标着色同步",
          icons._factory.tint == cfg["COLORS"]["light"]["text_secondary"],
          f"tint={icons._factory.tint}")
    nav0 = win.nav_list.item(0)
    check("侧边栏图标已重建", not nav0.icon().isNull())

    # 主题循环是 light → frost_light → dark → frost_dark，
    # 推进到深色再验证图标着色跟随
    for _ in range(4):
        if win._theme == "dark":
            break
        win._toggle_theme()
        app.processEvents()
    check("_toggle_theme 后着色为深色",
          icons._factory.tint == cfg["COLORS"]["dark"]["text_secondary"],
          f"theme={win._theme} tint={icons._factory.tint}")

    win.close()
    win._pages["scan"].thumb_manager.shutdown()
    # close() 只是隐藏；局部变量表里的 win/tm/app 若在函数返回时按非父子顺序析构，
    # 会偶发在 QApplication 销毁后才释放子控件，触发 0xC0000005。
    win.deleteLater()
    app.processEvents()
    del win
    app.processEvents()
    try:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    except Exception:
        pass

    print("\n" + "=" * 40)
    if failures:
        print(f"失败 {len(failures)} 项：{failures}")
        return 1
    print("阶段7 冒烟全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
