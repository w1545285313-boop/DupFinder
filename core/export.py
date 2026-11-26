# -*- coding: utf-8 -*-
"""导出重复结果：JSON / CSV / 纯文本（纯逻辑，零 Qt 依赖）。"""
import csv
import io
import json
import os

from core.fileutils import format_file_size


def _group_rows(duplicates):
    """展开为 [(组号, key, [路径...]), ...]，只保留多文件组。"""
    rows = []
    for i, (key, paths) in enumerate(duplicates.items(), 1):
        if isinstance(paths, (list, tuple)) and len(paths) > 1:
            rows.append((i, key, list(paths)))
    return rows


def build_text(duplicates, fmt="txt"):
    """按格式生成导出文本：fmt ∈ json / csv / txt。"""
    rows = _group_rows(duplicates)

    if fmt == "json":
        return json.dumps(
            [{"group": g, "key": str(k), "files": files} for g, k, files in rows],
            ensure_ascii=False, indent=2,
        )

    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["组号", "文件路径", "大小(字节)"])
        for g, _, files in rows:
            for p in files:
                w.writerow([g, p, os.path.getsize(p) if os.path.exists(p) else 0])
        return buf.getvalue()

    # 默认纯文本
    lines = [f"共 {len(rows)} 个重复组"]
    for g, _, files in rows:
        lines.append(f"\n【重复组 {g}】{len(files)} 个文件")
        for p in files:
            size = os.path.getsize(p) if os.path.exists(p) else 0
            lines.append(f"  - {p}（{format_file_size(size)}）")
    return "\n".join(lines)


def export_result(duplicates, filepath, fmt=None):
    """写入文件；fmt 缺省时按扩展名推断。返回是否成功。"""
    try:
        if fmt is None:
            ext = os.path.splitext(filepath)[1].lower().lstrip(".")
            fmt = ext if ext in ("json", "csv", "txt") else "txt"
        text = build_text(duplicates, fmt)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(text)
        return True
    except Exception:
        return False
