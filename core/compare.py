# -*- coding: utf-8 -*-
"""文件夹对比核心（从 44.py CompareDialog 移植）。

按相对路径 + 大小判断两个文件夹的同名/差异/独有文件。
"""
import logging
import os
import threading

from core.fileutils import SKIP_DIRS

logger = logging.getLogger("dupfinder")


def get_file_list(folder, stop_event=None):
    """返回 [(相对路径, 大小), ...]（跳过隐藏目录与不可读文件）。"""
    result = []
    for root, dirs, files in os.walk(folder):
        if stop_event is not None and stop_event.is_set():
            break
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith('.')]
        for f in files:
            if stop_event is not None and stop_event.is_set():
                return result
            full = os.path.join(root, f)
            try:
                if not os.access(full, os.R_OK):
                    continue
                size = os.path.getsize(full)
                rel = os.path.relpath(full, folder)
                result.append((rel, size))
            except Exception as e:
                logger.warning(f"读取文件失败：{full} - {e}")
    return result


def compare_folders(folder1, folder2, progress_cb=None, stop_event=None):
    """对比两个文件夹，返回 (only_in1, only_in2, common_diff, common_same)。

    - only_in1 / only_in2: [(rel, 完整路径)]
    - common_diff: [(rel, path1, path2)]  同名但大小不同
    - common_same: [(rel, path1, path2)]  同名且大小相同
    - progress_cb: 可选进度回调 progress_cb(0~100)，供后台线程桥接 UI
    - stop_event: 可选 threading.Event，置位后尽早返回（退出清理用，结果不保证完整）
    """
    files1 = get_file_list(folder1, stop_event=stop_event)
    if progress_cb:
        progress_cb(35)
    files2 = get_file_list(folder2, stop_event=stop_event)
    if progress_cb:
        progress_cb(80)

    dict1 = {rel: (os.path.join(folder1, rel), size) for rel, size in files1}
    dict2 = {rel: (os.path.join(folder2, rel), size) for rel, size in files2}

    only_in1 = []
    only_in2 = []
    common_diff = []
    common_same = []

    for rel in dict1:
        if rel in dict2:
            if dict1[rel][1] == dict2[rel][1]:
                common_same.append((rel, dict1[rel][0], dict2[rel][0]))
            else:
                common_diff.append((rel, dict1[rel][0], dict2[rel][0]))
        else:
            only_in1.append((rel, dict1[rel][0]))

    for rel in dict2:
        if rel not in dict1:
            only_in2.append((rel, dict2[rel][0]))

    if progress_cb:
        progress_cb(100)
    return only_in1, only_in2, common_diff, common_same
