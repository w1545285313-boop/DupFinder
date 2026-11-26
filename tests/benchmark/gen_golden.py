# -*- coding: utf-8 -*-
"""阶段0：用 44.py 计算各模式 key 生成黄金输出 golden.json

技巧：44.py 顶层执行 ensure_dependencies() 且 import tkinterdnd2，无法直接 import，
通过 spec.loader 加载；对拍用的 key 提取方法都不依赖 tkinter，用裸实例调用。
"""
import importlib.util, os, json, threading
from collections import OrderedDict

HERE = os.path.dirname(os.path.abspath(__file__))
SRC44 = os.path.abspath(os.path.join(HERE, "..", "..", "..", "44.py"))

spec = importlib.util.spec_from_file_location("src44", SRC44)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

cls = m.DuplicateFinderUltimate
obj = object.__new__(cls)
obj.lock = threading.Lock()
obj.feature_cache = OrderedDict()
obj.feature_cache_max = 2000

# 基准模式（至少 8 个，覆盖图片/视频/音频/文件哈希）
MODES = [
    "image_md5", "image_hash", "image_phash", "image_ssim",
    "video_md5", "video_phash", "only_time", "audio_time",
    "image_hist", "image_dhash", "image_size",
]

samples_dir = os.path.join(HERE, "samples")
files = sorted(os.path.join(samples_dir, f) for f in os.listdir(samples_dir))
files = [f for f in files if os.path.isfile(f)]

golden = {}
for mode in MODES:
    golden[mode] = {}
    for p in files:
        golden[mode][os.path.basename(p)] = obj._get_file_key(p, mode)

out = os.path.join(HERE, "golden.json")
with open(out, "w", encoding="utf-8") as f:
    json.dump(golden, f, ensure_ascii=False, indent=1)
print("golden.json 已生成:", out)
for mode in MODES:
    print(f"  {mode}: {sum(1 for v in golden[mode].values() if v is not None)}/{len(files)} 非空")
