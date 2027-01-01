# -*- coding: utf-8 -*-
"""PyQt6 版入口：QApplication 初始化、依赖探测、主题应用、主窗口淡入。

关键顺序：先做“快”依赖探测（PIL/psutil/cv2/sklearn 等）→ 应用主题 → 显示窗口；
TF/torch/transformers 三个慢导入（合计约 18s）放到窗口显示之后的后台线程探测，
探测完成再放开“深度特征”等可选功能，避免把冷启动拖到几十秒。
"""
import os
import sys
import ctypes
import platform
import logging
import threading
import faulthandler

def _load_app_icon():
    """加载彩色软件图标（多尺寸 ICO + 高清 PNG），替代原先被统一染灰的单色 app.svg。"""
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
    assets = os.path.join(base, "assets")
    ic = QIcon()
    for name in ("app.ico", "app_icon.png"):
        p = os.path.join(assets, name)
        if os.path.exists(p):
            ic.addFile(p)
    if ic.availableSizes():
        return ic
    return icon("app")


# 线程池环境约束（TF/torch 与 Qt 事件循环共存时的保护）
os.environ.setdefault("OMP_NUM_THREADS", str(min(8, os.cpu_count() or 4)))
os.environ.setdefault("TF_NUM_INTRAOP_THREADS", "4")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PyQt6.QtWidgets import QApplication, QMessageBox
from PyQt6.QtGui import QIcon
from PyQt6.QtCore import Qt

from core import config, deps
from core.sysinfo import detect_optimal_threads
from ui.icons import icon, set_tint
from ui.theme.theme_manager import ThemeManager, current_theme
from ui.widgets.frost_backdrop import capture_startup_desktop
from ui.main_window import MainWindow


_CRASH_FILE = None
# 单实例互斥句柄：必须活到进程结束，否则互斥体被释放，第二个实例又能进
_MUTEX_HANDLE = None
_ERROR_ALREADY_EXISTS = 183


def _acquire_single_instance():
    """单实例锁：拿不到返回 False。

    两个实例同时跑会互相覆盖同一份 config.json 与扫描缓存库（后写覆盖前写），
    界面看起来像"设置自己变回去了"。Windows 用命名互斥体（进程退出由内核自动
    释放，不会像锁文件那样在崩溃后残留下一个假锁）；其它平台不拦。
    """
    global _MUTEX_HANDLE
    if platform.system() != "Windows":
        return True
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # Local\ 命名空间 = 当前登录会话内唯一，正是"同一用户开两个窗口"的判定范围
        handle = kernel32.CreateMutexW(None, False, "Local\\DupFinder_SingleInstance_v1")
        if not handle:
            return True   # 拿不到句柄（极端权限问题）时不要挡住启动
        if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        _MUTEX_HANDLE = handle
        return True
    except Exception:
        return True


def _install_crash_handlers(log_dir):
    """让原生崩溃与漏网异常留下可定位的痕迹。

    访问违例（0xC0000005）、user32 回调里的异常逃逸（0xC000041D）这类是 SEH
    异常，Python 的 try/except 完全接不住，进程直接消失、qt_app.log 里一行都不留。
    faulthandler 是唯一能在进程死前把各线程 Python 栈写下来的手段。
    """
    global _CRASH_FILE
    try:
        _CRASH_FILE = open(os.path.join(log_dir, "crash.log"), "a",
                           buffering=1, encoding="utf-8", errors="replace")
        faulthandler.enable(file=_CRASH_FILE, all_threads=True)
    except Exception:
        _CRASH_FILE = None

    log = logging.getLogger("dupfinder.crash")

    def _excepthook(exc_type, exc_value, exc_tb):
        log.error("未捕获异常", exc_info=(exc_type, exc_value, exc_tb))
        try:
            if _CRASH_FILE:
                faulthandler.dump_traceback(file=_CRASH_FILE, all_threads=True)
                _CRASH_FILE.write("=== 未捕获异常导出的完整栈（见上）===\n")
        except Exception:
            pass
        try:
            sys.__excepthook__(exc_type, exc_value, exc_tb)
        except Exception:
            pass

    def _thread_excepthook(args):
        name = getattr(args.thread, "name", "?")
        log.error("子线程 %s 未捕获异常", name,
                  exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook


def setup_logging():
    log_dir = os.path.join(os.path.expanduser("~"), ".duplicate_finder")
    os.makedirs(log_dir, exist_ok=True)
    handlers = [logging.FileHandler(os.path.join(log_dir, "qt_app.log"), encoding="utf-8")]
    # 打包成窗口程序（console=False）时 sys.stdout 是 None，硬挂 StreamHandler 会污染日志
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
    )
    _install_crash_handlers(log_dir)


def main():
    setup_logging()
    logger = logging.getLogger("dupfinder")

    app = QApplication(sys.argv)
    app.setApplicationName("重复文件查找工具")
    app.setQuitOnLastWindowClosed(True)

    if not _acquire_single_instance():
        QMessageBox.information(
            None, "程序已在运行",
            "重复文件查找工具已经打开，请切到已打开的窗口继续使用。\n\n"
            "（同时开两个实例会互相覆盖配置与扫描缓存）",
        )
        return 0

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

    # 图标着色（按当前主题的次要文字色）与应用彩色软件图标
    colors = cfg.get("COLORS", {}).get(theme, {})
    set_tint(colors.get("text_secondary", "#757575"))
    app_icon = _load_app_icon()
    app.setWindowIcon(app_icon)

    win = MainWindow(cfg, theme_manager, theme=theme)
    win.setWindowIcon(app_icon)
    win.set_theme(theme)
    # 窗口上屏前先存一张纯桌面快照：切主题进出毛玻璃时用它做背景，避免在
    # 换壳遮挡窗盖着的情况下抓屏，把旧画面抓进毛玻璃背景。
    capture_startup_desktop()
    win.show()

    # 窗口已可见：后台线程补齐重型依赖探测，完成后回主线程放开相关功能。
    # 注意：不能用 QTimer.singleShot 回主线程——它依赖"当前线程有 Qt 事件循环"，
    # 在 threading.Thread 里既不启动也不回调（实测静默失效），on_deps_ready 永远不会执行。
    # 这里改用 MainWindow 上的信号：跨线程 emit 由 Qt 自动排队到主线程。
    def _probe_heavy():
        try:
            deps.probe_heavy()
        finally:
            win.deps_ready.emit()

    threading.Thread(target=_probe_heavy, name="deps-heavy", daemon=True).start()

    rc = app.exec()
    # 兜底：窗口关闭时已清过；若走别的退出路径（不发 closeEvent）这里再清一次。
    # 此时 aboutToQuit 已经让 ScanPage.shutdown() 停掉扫描线程并等它退出，不会再有写入。
    try:
        from core.cache_db import clear_cache
        clear_cache(vacuum=True)
    except Exception as e:
        logger.warning("退出时清空缓存失败：%s", e)
    return rc


if __name__ == "__main__":
    sys.exit(main())
