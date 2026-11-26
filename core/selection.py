# -*- coding: utf-8 -*-
"""选择策略：给定重复组 dict，计算"保留/删除"清单（纯逻辑，零 Qt 依赖）。

策略对照旧版 44.py 全量补齐：除 largest/smallest/first/size 外，新增
newest（保留最新）/ oldest（保留最旧）/ regular（保留有规律文件名）/
nth（保留排序后第 N 个，N 由 size_threshold 传入，默认 2=次要）。
"""
import os
import re

STRATEGIES = ("largest", "smallest", "first", "size",
              "newest", "oldest", "regular", "nth")


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0


def _has_regular_name(path):
    """文件名（去扩展名）含 >=2 位数字，视为"有规律文件名"。"""
    name = os.path.splitext(os.path.basename(path))[0]
    return bool(re.search(r'\d{2,}', name))


def _choose_keep(paths, strategy, size_threshold=0):
    """从单个（多文件）组内挑选保留路径。paths 恒 >=2。"""
    if strategy == "largest":
        return max(paths, key=lambda p: (_size(p), p))
    if strategy == "smallest":
        return min(paths, key=lambda p: (_size(p), p))
    if strategy == "first":
        return paths[0]
    if strategy == "newest":
        return max(paths, key=lambda p: (_mtime(p), p))
    if strategy == "oldest":
        return min(paths, key=lambda p: (_mtime(p), p))
    if strategy == "regular":
        sorted_paths = sorted(paths)
        regular = [p for p in sorted_paths if _has_regular_name(p)]
        # 有且仅有一个"有规律"文件时保留它，否则回退保留排序第一
        return regular[0] if len(regular) == 1 else sorted_paths[0]
    # nth：保留排序后第 N 个（1 基），N 由 size_threshold 传入，默认 2=次要
    sorted_paths = sorted(paths)
    n = max(1, int(size_threshold) or 2)
    return sorted_paths[min(n, len(sorted_paths)) - 1]


def select_files_to_delete(groups, strategy="largest", size_threshold=0):
    """在每个多文件组中按策略确定保留文件，其余作为待删除。

    strategy:
      largest  - 保留组内最大的文件；
      smallest - 保留组内最小的文件；
      first    - 保留扫描到的第一个文件（列表顺序）；
      size     - 保留大小 > 阈值 的文件，其余删除（组内至少保留一个）；
      newest   - 保留修改时间最新的文件；
      oldest   - 保留修改时间最旧的文件；
      regular  - 保留文件名含 2+ 位数字的唯一"有规律"文件，否则保留排序第一；
      nth      - 保留排序后第 N 个文件（size_threshold 传 N，默认 2=次要）。

    返回 (to_delete, to_keep) 两组路径列表。
    """
    if strategy not in STRATEGIES:
        strategy = "largest"
    to_delete, to_keep = [], []
    for paths in groups.values():
        if not isinstance(paths, (list, tuple)) or len(paths) < 2:
            continue

        if strategy == "size":
            threshold = max(0, int(size_threshold))
            kept = [p for p in paths if _size(p) > threshold]
            if kept and len(kept) < len(paths):
                keep_set = set(kept)
                to_keep.extend(kept)
                to_delete.extend(p for p in paths if p not in keep_set)
            continue

        keep_path = _choose_keep(paths, strategy, size_threshold)
        to_keep.append(keep_path)
        to_delete.extend(p for p in paths if p != keep_path)
    return to_delete, to_keep


def total_size(paths):
    return sum(_size(p) for p in paths)
