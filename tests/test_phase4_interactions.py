# -*- coding: utf-8 -*-
"""阶段4 无头冒烟：结果树交互 / 选择策略 / 筛选排序 / 导出 / 缩略图。

非破坏性：不执行真实的删除/移动（避免改动样本文件）。
"""
import os
import sys
import time
import tempfile
import threading
from collections import OrderedDict

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6.QtCore import Qt, QEventLoop, QTimer
from PyQt6.QtWidgets import QApplication

from core import config
from core.media_features import FeatureExtractor
from core.selection import select_files_to_delete
from core.export import export_result
from ui.theme.theme_manager import ThemeManager
from ui.pages.scan_page import ScanPage

SAMPLES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "benchmark", "samples")

failures = []


def check(name, cond, extra=""):
    if cond:
        print(f"  ✓ {name}")
    else:
        failures.append(name)
        print(f"  ✗ {name} {extra}")


def _is_file_item(item):
    data = item.data(0, Qt.ItemDataRole.UserRole)
    return bool(data and data[0] == "file")


def main():
    app = QApplication.instance() or QApplication(sys.argv)
    cfg = config.load()
    ThemeManager(app, cfg["COLORS"]).apply("dark", animate=False)

    extractor = FeatureExtractor(OrderedDict(), feature_cache_max=1000, lock=threading.Lock())
    page = ScanPage(extractor, cfg)
    page.resize(1400, 850)
    page.show()

    # ---- 纯逻辑单测 ----
    groups = {
        "g1": [f"{SAMPLES}/img_dup_a1.png", f"{SAMPLES}/img_dup_a2.png"],
        "g2": [f"{SAMPLES}/img_dup_b1.jpg", f"{SAMPLES}/img_dup_b2.png"],
    }
    to_del, to_keep = select_files_to_delete(groups, "smallest")
    check("selection: 每组保留 1 个", len(to_keep) == 2 and len(to_del) == 2,
          f"keep={len(to_keep)} del={len(to_del)}")
    kept_a = min(groups["g1"], key=lambda p: os.path.getsize(p))
    check("selection: smallest 保留最小", kept_a in to_keep)
    to_del, to_keep = select_files_to_delete(groups, "size", 100000)
    check("selection: size 全低于阈值时不删(保留≥1)", len(to_del) == 0 and len(to_keep) == 0,
          f"del={len(to_del)}")

    # ---- 扫描 image_md5 ----
    page.folder_list.addItem(SAMPLES)
    page.mode_combo.setCurrentIndex(page.mode_combo.findData("image_md5"))
    page.thread_spin.setValue(4)
    page._start_scan()

    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    timer.start(60000)
    page._thread.signals.finished.connect(loop.quit)
    loop.exec()
    timer.stop()
    result = page.result_tree.last_result()
    check("扫描完成（未超时）", result is not None)
    if result is None:
        check("扫描状态", False, page.result_status.text())
        page.thumb_manager.shutdown()
        return 1

    tree = page.result_tree
    file_count = sum(1 for item in tree._iter_all() if _is_file_item(item))
    check("结果树有文件行", file_count > 0, f"rows={file_count}")
    groups_count = len(tree.group_items())
    check("结果树有重复组", groups_count > 0, f"groups={groups_count}")

    # ---- 勾选 / 反选 / 统计 ----
    tree.select_all_files()
    checked = tree.checked_file_paths()
    check("全选 = 全部文件行", len(checked) == file_count, f"{len(checked)}/{file_count}")
    cnt, size, grps = tree.checked_stats()
    check("checked_stats 正确", cnt == file_count and size > 0 and grps > 0,
          f"cnt={cnt} size={size} grps={grps}")

    tree.invert_checks()
    check("反选后 0 勾选", len(tree.checked_file_paths()) == 0)

    tree.select_all_files()
    to_del, to_keep = tree.apply_keep_strategy("smallest", 0)
    check("策略标记: 待删 = 文件数 - 组数", len(to_del) == file_count - grps, f"{len(to_del)}")
    kept_checked = [p for p in to_keep if p in tree.checked_file_paths()]
    check("保留项未勾选", len(kept_checked) == 0)

    # ---- 筛选 ----
    tree.set_filter("dup_a1")
    visible = [item for item in tree._iter_all()
               if _is_file_item(item) and not item.isHidden()]
    check("筛选 dup_a1 仅 1 行", len(visible) == 1, f"{len(visible)}")
    tree.set_filter("")
    all_visible = sum(1 for item in tree._iter_all() if not item.isHidden())
    check("清空筛选恢复", all_visible > file_count, f"{all_visible}")

    # ---- 排序 ----
    tree.apply_sort("size")
    g = tree.group_items()[0]
    # 组内可能有补位空行：只取真实文件行，空行没有大小数据
    sizes = [g.child(i).data(tree.COL_SIZE, Qt.ItemDataRole.UserRole)
             for i in range(g.childCount()) if _is_file_item(g.child(i))]
    sizes = [s for s in sizes if isinstance(s, (int, float))]
    check("排序(大小)降序", len(sizes) >= 2 and sizes == sorted(sizes, reverse=True), f"{sizes}")
    tree.apply_sort("default")
    check("排序恢复默认(组数不变)", len(tree.group_items()) == groups_count
          and tree._sort_key == "default")

    # ---- 导出 ----
    tmp = tempfile.mkdtemp(prefix="dupfinder_test_")
    for fmt, ext in (("json", "json"), ("csv", "csv"), ("txt", "txt")):
        p = os.path.join(tmp, f"out.{ext}")
        ok = export_result(page.result_tree.last_result().duplicates, p, fmt)
        check(f"导出 {fmt}", ok and os.path.getsize(p) > 0)

    # ---- 缩略图异步 ----
    img_path = os.path.join(SAMPLES, "img_dup_a1.png")
    got = []

    def cb(path, pm):
        got.append(pm)

    page.thumb_manager.request(img_path, cb)
    deadline = time.time() + 5
    while not got and time.time() < deadline:
        app.processEvents()
        time.sleep(0.01)
    check("缩略图异步生成", bool(got) and got[0] is not None)

    # ---- 删除态（树内操作，不碰磁盘） ----
    dummy = tree.checked_file_paths()[:1]
    if dummy:
        before = tree.checked_stats()[0]
        tree.mark_deleted(dummy, tip="测试", animate=False)   # 关动画，状态立即生效
        after = tree.checked_stats()[0]
        check("mark_deleted: 置灰且不计入勾选",
              tree.deleted_count() == 1 and tree._file_items[dummy[0]].isDisabled()
              and after == before - 1)
        tree.mark_restored(dummy)
        check("mark_restored: 恢复",
              tree.deleted_count() == 0 and not tree._file_items[dummy[0]].isDisabled())
        tree.remove_file_items(dummy)
        check("remove_file_items: 移除行", dummy[0] not in tree._file_items)

    page.thumb_manager.shutdown()
    page._preview_popup.hide_preview()
    # 显式销毁，避免解释器退出时 Qt 对象析构顺序不确定导致的偶发原生崩溃
    page._preview_popup.deleteLater()
    page.close()
    page.deleteLater()
    app.processEvents()

    print("\n" + "=" * 40)
    if failures:
        print(f"失败 {len(failures)} 项：{failures}")
        return 1
    print("阶段4 冒烟全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
