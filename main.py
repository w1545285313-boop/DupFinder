# -*- coding: utf-8 -*-
"""PyQt6 版入口：QApplication 初始化、依赖探测、主题应用、主窗口淡入。

关键顺序：先做“快”依赖探测（PIL/psutil/cv2/sklearn 等）→ 应用主题 → 显示窗口；
TF/torch/transformers 三个慢导入（合计约 18s）放到窗口显示之后的后台线程探测，
探测完成再放开“深度特征”等可选功能，避免把冷启动拖到几十秒。
"""
import os
import sys
import logging
import threading

# 线程池环境约束（TF/torch 与 Qt 事件循环共存时的保护）
os.environ.setdefault("OMP_NUM_THREADS", str(min(8, os.cpu_count() or 4)))
os.environ.setdefault("TF_NUM_INTRAOP_THREADS", "4")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PyQt6.QtWidgets import QApplication, QMessageBox
from PyQt6.QtCore import Qt, QTimer

from core import config, deps
from core.sysinfo import detect_optimal_threads
from ui.icons import icon, set_tint
from ui.theme.theme_manager import ThemeManager, current_theme
from ui.widgets.frost_backdrop import capture_startup_desktop
from ui.main_window import MainWindow


def setup_logging():
    log_dir = os.path.join(os.path.expanduser("~"), ".duplicate_finder")
    os.makedirs(log_dir, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(os.path.join(log_dir, "qt_app.log"), encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )


def main():
    setup_logging()
    logger = logging.getLogger("dupfinder")

    app = QApplication(sys.argv)
    app.setApplicationName("重复文件查找工具")
    app.setQuitOnLastWindowClosed(True)

    # 依赖探测：先只探快的那批，重型依赖交给窗口显示后的后台线程
    missing = deps.detect(heavy=False)
    if missing:
        QMessageBox.warning(
            None, "缺少必要依赖",
            f"以下依赖缺失，部分功能将不可用：\n{', '.join(missing)}",
        )

    # 配置与主题
    cfg = config.load()
    # 自动匹配硬件线程：开关开启且当前线程数与最优值不一致时回填并写回
    tuned = detect_optimal_threads()
    if cfg.get("AUTO_TUNE_THREADS", True) and cfg.get("DEFAULT_THREADS") != tuned:
        cfg["DEFAULT_THREADS"] = tuned
        config.save(cfg)
        logger.info(f"自动匹配硬件线程：DEFAULT_THREADS={tuned}")
    theme = current_theme(cfg)
    theme_manager = ThemeManager(app, cfg.get("COLORS", {}))
    theme_manager.apply(theme, animate=False)

    # 图标着色（按当前主题的次要文字色）与应用窗口图标
    colors = cfg.get("COLORS", {}).get(theme, {})
    set_tint(colors.get("text_secondary", "#757575"))
    app.setWindowIcon(icon("app"))

    win = MainWindow(cfg, theme_manager, theme=theme)
    win.set_theme(theme)
    # 窗口上屏前先存一张纯桌面快照：切主题进出毛玻璃时用它做背景，避免在
    # 换壳遮挡窗盖着的情况下抓屏，把旧画面抓进毛玻璃背景。
    capture_startup_desktop()
    win.show()

    # 窗口已可见：后台线程补齐重型依赖探测，完成后回主线程放开相关功能
    def _probe_heavy():
        try:
            deps.probe_heavy()
        finally:
            QTimer.singleShot(0, win.on_deps_ready)

    threading.Thread(target=_probe_heavy, name="deps-heavy", daemon=True).start()

    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
