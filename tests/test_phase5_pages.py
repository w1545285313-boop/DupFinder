# -*- coding: utf-8 -*-
"""阶段5 无头冒烟：辅助功能页面（聚类/对比/历史/设置/媒体详情）。

覆盖：
- MainWindow 五页注册与导航；
- ClusterPage 三标签 + phash 小样本聚类跑通（线程 + 进度 + 参数推荐 + 结果树）；
- ComparePage 后台对比四分组结果；
- HistoryPage 读写 / 选中 / scan_requested 信号；
- SettingsPage 载入 / 收集 / 持久化（config.CONFIG_FILE 临时重定向，不污染真实配置）；
- MediaDetailDialog 对样本图片解析出轨道表。

非破坏性：不执行真实删除；历史文件测试前后原样恢复。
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
from PyQt6.QtWidgets import QApplication, QMessageBox

from core import config, deps
from core.media_features import FeatureExtractor
from core.history import save_scan_history, load_scan_history
from core.fileutils import get_history_file
from core.compare import compare_folders
from core.media_info import MediaInfoAnalyzer
from ui.theme.theme_manager import ThemeManager
from ui.main_window import MainWindow
from ui.dialogs.media_detail_dialog import MediaDetailDialog

SAMPLES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "benchmark", "samples")

failures = []


def check(name, cond, extra=""):
    if cond:
        print(f"  ✓ {name}")
    else:
        failures.append(name)
        print(f"  ✗ {name} {extra}")


def wait_for(app, pred, timeout=60.0):
    """轮询等待条件满足（worker 信号为 QueuedConnection，需跑事件循环）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        app.processEvents()
        if pred():
            return True
        time.sleep(0.01)
    return False


def _patch_message_boxes():
    """无头测试：模态弹窗会阻塞事件循环，统一替换为直接返回。"""
    QMessageBox.warning = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    QMessageBox.information = staticmethod(lambda *a, **k: None)
    QMessageBox.question = staticmethod(
        lambda *a, **k: QMessageBox.StandardButton.Yes)


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    deps.detect()                 # 探测可选依赖（imagehash/sklearn/pymediainfo 等）
    _patch_message_boxes()

    # ---- 临时重定向配置文件（测试不污染真实 ~/.duplicate_finder/config.json）----
    tmp_dir = tempfile.mkdtemp(prefix="dupfinder_p5_")
    tmp_cfg_file = os.path.join(tmp_dir, "config.json")
    config.CONFIG_FILE = tmp_cfg_file
    cfg = config.load()
    cfg["DEFAULT_THREADS"] = 4
    config.save(cfg)
    cfg = config.load()

    tm = ThemeManager(app, cfg["COLORS"])
    tm.apply("dark", animate=False)

    extractor = FeatureExtractor(OrderedDict(), feature_cache_max=1000, lock=threading.Lock())

    # ================= MainWindow 注册与导航 =================
    print("\n[MainWindow 注册/导航]")
    win = MainWindow(cfg, tm, extractor)
    win.show()
    check("五页全部注册", set(win._pages) == {"scan", "cluster", "result", "history", "settings"})
    check("堆栈含五页", win._stack.count() == 5)
    win.set_current_page("cluster")
    check("导航切到 cluster", win._stack.currentWidget() is win._pages["cluster"])
    win.set_current_page("history")
    check("导航切到 history", win._stack.currentWidget() is win._pages["history"])

    # ================= ClusterPage =================
    print("\n[ClusterPage 智能聚类]")
    cluster_page = win._pages["cluster"]
    check("聚类页含三标签", cluster_page.tabs.count() == 3,
          f"count={cluster_page.tabs.count()}")
    # 准备聚类样本目录（拷贝基准图片）
    cluster_dir = os.path.join(tmp_dir, "cluster_src")
    os.makedirs(cluster_dir)
    for f in os.listdir(SAMPLES):
        if f.startswith("img_"):
            shutil.copy2(os.path.join(SAMPLES, f), os.path.join(cluster_dir, f))
    cluster_page.folder_edit.setText(cluster_dir)
    cluster_page.feature_combo.setCurrentIndex(
        cluster_page.feature_combo.findData("phash"))
    cluster_page.alg_combo.setCurrentIndex(
        cluster_page.alg_combo.findData("DBSCAN"))
    cluster_page.eps_spin.setValue(0.5)
    cluster_page.min_samples_spin.setValue(2)
    cluster_page._start_cluster()
    ok = wait_for(app, lambda: cluster_page.btn_start.isEnabled())
    check("聚类线程完成", ok, cluster_page.status_label.text())
    check("聚类产生分组", bool(cluster_page._clusters),
          f"clusters={cluster_page._clusters}")
    check("结果树有组行", cluster_page.tree.topLevelItemCount() > 0,
          f"top={cluster_page.tree.topLevelItemCount()}")
    check("导出按钮可用", cluster_page.btn_export.isEnabled())
    check("状态含组数", "组" in cluster_page.status_label.text()
          and "噪声" in cluster_page.status_label.text(),
          cluster_page.status_label.text())

    # ================= ComparePage =================
    print("\n[ComparePage 文件夹对比]")
    d1 = os.path.join(tmp_dir, "f1"); os.makedirs(d1)
    d2 = os.path.join(tmp_dir, "f2"); os.makedirs(d2)
    for name, size in (("a.txt", 10), ("same.txt", 20), ("only1.txt", 8)):
        with open(os.path.join(d1, name), "wb") as f:
            f.write(b"x" * size)
    for name, size in (("b.txt", 10), ("same.txt", 25), ("only2.txt", 9)):
        with open(os.path.join(d2, name), "wb") as f:
            f.write(b"y" * size)

    only1, only2, diff, same = compare_folders(d1, d2)
    check("core: 仅在左侧 2 个", len(only1) == 2, f"{len(only1)}")
    check("core: 仅在右侧 2 个", len(only2) == 2, f"{len(only2)}")
    check("core: 同名不同大小 1 个", len(diff) == 1, f"{len(diff)}")
    check("core: 完全相同 0 个", len(same) == 0, f"{len(same)}")

    cp = win._pages["cluster"].tabs.widget(1)   # ComparePage 标签
    cp.folder1_edit.setText(d1)
    cp.folder2_edit.setText(d2)
    cp._start_compare()
    ok = wait_for(app, lambda: cp.btn_compare.isEnabled())
    check("对比线程完成", ok and cp._result is not None, cp.status_label.text())
    check("对比结果树四组", cp.tree.topLevelItemCount() == 4,
          f"top={cp.tree.topLevelItemCount()}")
    check("导出按钮可用", cp.btn_export.isEnabled())

    # ================= HistoryPage =================
    print("\n[HistoryPage 历史记录]")
    history_file = get_history_file()
    bak = None
    if os.path.exists(history_file):
        with open(history_file, "rb") as f:
            bak = f.read()
    try:
        record = {
            "time": "2026-10-06 12:00:00", "folders": [cluster_dir],
            "folder_count": 1, "file_count": 7, "dup_groups": 2,
            "release_size": 12345, "mode": "image_md5", "thread_count": 4,
        }
        save_scan_history(record)
        loaded = load_scan_history()
        check("历史写入并可读", len(loaded) >= 1, f"len={len(loaded)}")

        hp = win._pages["history"]
        hp.refresh()
        check("列表有条目", hp.list_widget.count() >= 1, f"count={hp.list_widget.count()}")
        # 列表按时间旧→新排列，选中我们刚写入的新记录（最后一行）
        last = hp.list_widget.count() - 1
        hp.list_widget.setCurrentRow(last)
        rec = hp.list_widget.item(last).data(Qt.ItemDataRole.UserRole)
        check("选中新记录", rec.get("folders") == [cluster_dir], f"{rec.get('folders')}")
        check("详情面板有内容", bool(hp.detail.toPlainText().strip()))
        got_folders = []
        hp.scan_requested.connect(lambda folders: got_folders.append(folders))
        hp._rescan_selected()
        check("scan_requested 信号带文件夹", got_folders == [[cluster_dir]],
              f"got={got_folders}")
        hp.scan_requested.disconnect()
    finally:
        if bak is None:
            if os.path.exists(history_file):
                os.remove(history_file)
        else:
            with open(history_file, "wb") as f:
                f.write(bak)

    # ================= SettingsPage =================
    print("\n[SettingsPage 设置]")
    sp = win._pages["settings"]
    sp.ensure_ready()   # 分组是分批建的，测试要同步拿控件
    check("主题组合框载入", sp.theme_combo.currentData() == cfg["THEME"],
          f"{sp.theme_combo.currentData()} vs {cfg['THEME']}")
    check("线程数载入", sp.threads_spin.value() == 4, f"{sp.threads_spin.value()}")
    sp.threads_spin.setValue(6)
    sp.ahash_check.setChecked(False)
    updates = sp._collect_updates()
    check("收集更新含改动", updates["DEFAULT_THREADS"] == 6 and not updates["ENABLE_AHASH_PRE_FILTER"])
    sp._cfg.update(updates)
    config.save(sp._cfg)
    reloaded = config.load()
    check("持久化生效", reloaded["DEFAULT_THREADS"] == 6 and reloaded["THEME"] == cfg["THEME"],
          f"threads={reloaded['DEFAULT_THREADS']} theme={reloaded['THEME']}")

    theme_log = []
    sp.theme_changed.connect(theme_log.append)
    sp._on_theme_changed(sp.theme_combo.findData("light"))
    check("主题变更信号发出", theme_log == ["light"], f"log={theme_log}")

    # ================= MediaDetailDialog =================
    print("\n[MediaDetailDialog 媒体详情]")
    analyzer = MediaInfoAnalyzer()
    img_path = os.path.join(SAMPLES, "img_dup_a1.png")
    dlg = MediaDetailDialog(img_path, analyzer=analyzer)
    dlg.show()
    check("解析出轨道表格", dlg.table.rowCount() > 0, f"rows={dlg.table.rowCount()}")
    data = analyzer.parse_file(img_path)
    check("类型识别为图片", analyzer.get_file_type(data) == "Image")
    dlg.close()

    # ================= 清理 =================
    win._pages["scan"].thumb_manager.shutdown()
    win.close()
    try:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    except Exception:
        pass

    print("\n" + "=" * 40)
    if failures:
        print(f"失败 {len(failures)} 项：{failures}")
        return 1
    print("阶段5 冒烟全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
