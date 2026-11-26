# -*- coding: utf-8 -*-
"""系统硬件探测：启动时自动匹配最优线程数。

公式：max(4, min(round(逻辑核数 × 2), 32))。
- 逻辑核 ×2：查重以 IO / 轻量计算为主，超线程翻倍可提升吞吐；
- 下限 4：过小在低核机器上吞吐不足；
- 上限 32：过大时线程调度开销超过收益。
"""
import os


def detect_optimal_threads():
    """返回推荐线程数：逻辑核数×2，下限 4，上限 32。"""
    cores = os.cpu_count() or 4
    return max(4, min(round(cores * 2), 32))
