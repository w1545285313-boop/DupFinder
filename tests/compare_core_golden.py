# -*- coding: utf-8 -*-
"""阶段2对拍：pyqt_app.core 计算出的各模式 key 与 44.py 黄金输出（golden.json）逐模式比对。

用途：
1. 验证 core 可在无 Qt 环境导入（本脚本不依赖 PyQt6）；
2. 验证 FeatureExtractor 的 key 与 44.py 完全一致（>=8 个模式）；
3. 验证 feature_cache 命中（二次取 key 走缓存且值不变）。
"""
import importlib.util
import json
import os
import shutil
import sys
import threading
from collections import OrderedDict

# 让 core 可被导入（无 Qt 环境）
HERE = os.path.dirname(os.path.abspath(__file__))
PYQT_APP = os.path.abspath(os.path.join(HERE, ".."))
if PYQT_APP not in sys.path:
    sys.path.insert(0, PYQT_APP)

from core import deps, media_features  # noqa: E402

# 8 个必备一致模式（其余模式仅提示）
REQUIRED_MODES = [
    "image_md5", "image_hash", "image_phash", "image_ssim",
    "video_md5", "video_phash", "only_time", "audio_time",
]
ALL_MODES = REQUIRED_MODES + ["image_hist", "image_dhash", "image_size"]


def main():
    missing = deps.detect()
    print(f"缺失必要依赖: {missing or '无'}")
    print(f"opencv={deps.HAS_OPENCV} imagehash={deps.HAS_IMAGEHASH} numpy={deps.HAS_NUMPY}")

    golden_path = os.path.join(HERE, "benchmark", "golden.json")
    samples_dir = os.path.join(HERE, "benchmark", "samples")
    files = sorted(f for f in os.listdir(samples_dir) if os.path.isfile(os.path.join(samples_dir, f)))

    extractor = media_features.FeatureExtractor(
        feature_cache=OrderedDict(), feature_cache_max=2000, lock=threading.Lock()
    )

    if "--update" in sys.argv:
        # 按当前环境的解码器/依赖版本重建基线；旧文件留一份 .bak 便于回退
        golden = {}
        for mode in ALL_MODES:
            golden[mode] = {}
            for name in files:
                golden[mode][name] = extractor._get_file_key(
                    os.path.join(samples_dir, name), mode)
        if os.path.exists(golden_path):
            shutil.copy2(golden_path, golden_path + ".bak")
        with open(golden_path, "w", encoding="utf-8") as f:
            json.dump(golden, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print(f"已按当前环境重写基线：{golden_path}")
        if os.path.exists(golden_path + ".bak"):
            print(f"旧基线备份：{golden_path}.bak")
        return

    with open(golden_path, "r", encoding="utf-8") as f:
        golden = json.load(f)

    results = {}
    ok_required = 0
    for mode in ALL_MODES:
        matched = 0
        total = 0
        diffs = []
        for name in files:
            expected = golden[mode].get(name)
            got = extractor._get_file_key(os.path.join(samples_dir, name), mode)
            total += 1
            if got == expected:
                matched += 1
            else:
                diffs.append(f"    {name}: 期望={expected!r} 实际={got!r}")
        results[mode] = (matched, total)
        if mode in REQUIRED_MODES:
            ok_required += 1 if matched == total else 0
        status = "OK" if matched == total else "DIFF"
        print(f"  [{status}] {mode}: {matched}/{total}")
        for d in diffs[:3]:
            print(d)
        if len(diffs) > 3:
            print(f"    ... 共 {len(diffs)} 处差异")

    # 缓存命中验证：再取一次应走缓存且值不变
    cache_ok = True
    probe_mode, probe_file = "image_md5", files[0]
    p = os.path.join(samples_dir, probe_file)
    v1 = extractor._get_file_key(p, probe_mode)
    cached = p in extractor.feature_cache and probe_mode in extractor.feature_cache[p]
    v2 = extractor._get_file_key(p, probe_mode)
    cache_ok = cached and v1 == v2
    print(f"缓存命中验证({probe_mode}): {'OK' if cache_ok else 'FAIL'} 缓存条目数={len(extractor.feature_cache)}")

    # 相似度计算冒烟
    sim = extractor._calculate_similarity(
        os.path.join(samples_dir, "img_dup_a1.png"),
        os.path.join(samples_dir, "img_dup_a2.png"),
    )
    print(f"相似度冒烟(重复图对): {sim}%")

    passed = ok_required == len(REQUIRED_MODES) and cache_ok
    print(f"\n结果: {'通过' if passed else '未通过'}（{ok_required}/{len(REQUIRED_MODES)} 个必备模式一致）")
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
