# -*- coding: utf-8 -*-
"""依赖探测（ensure_dependencies 移植）。

与原版的差异：
- 不弹 tkinter 对话框、不自动 pip install、不 sys.exit；
- 只做可导入性探测，返回缺失清单与 HAS_* 开关，由 UI 层决定置灰/提示。
"""
import logging
import sys

logger = logging.getLogger("dupfinder")

# 模块级共享句柄（与原版 globals 语义一致，供业务层 import）
imagehash = None
cv2 = None
win32com_client = None
pythoncom = None
skimage = None
tf = None
acoustid = None
pymediainfo = None
np = None
DBSCAN = None
AgglomerativeClustering = None
StandardScaler = None
torch = None
CLIPProcessor = None
CLIPModel = None

HAS_IMAGEHASH = False
HAS_OPENCV = False
HAS_WIN32COM = False
HAS_SKIMAGE = False
HAS_TF = False
HAS_AUDIO_FP = False
HAS_NUMPY = False
HAS_SKLEARN = False
HAS_CLIP = False
HAS_MEDIAINFO = False
HAS_SEND2TRASH = False

# 必要依赖（缺失即运行不正常，UI 启动时提示）
REQUIRED = ["PIL", "psutil"]

# 可选依赖的导入名 → 功能说明（UI 置灰提示用）
OPTIONAL_DESC = {
    "imagehash": "图片感知哈希（普通哈希/pHash/dHash）",
    "cv2": "OpenCV 视频帧/SIFT/ORB/直方图",
    "win32com.client": "回收站恢复",
    "skimage": "SSIM 结构相似性",
    "tensorflow": "深度学习特征（image_deep）",
    "acoustid": "音频指纹",
    "pymediainfo": "媒体详情",
    "sklearn.cluster": "智能聚类",
    "transformers": "CLIP 跨模态特征",
}


def _probe(import_name):
    try:
        __import__(import_name)
        return True
    except ImportError:
        return False


def detect(heavy=True):
    """探测依赖并设置 HAS_*。返回缺失的必要依赖清单（可空）。

    heavy=False 时跳过 TensorFlow / torch / transformers 三个慢导入块
    （实测约 8s + 7s + 3s，占冷启动大头）。这三个只影响“深度特征/CLIP”这类
    可选功能，可等窗口出来后再由 probe_heavy() 在后台补齐。
    """
    global imagehash, cv2, win32com_client, pythoncom, skimage, tf, acoustid, pymediainfo
    global np, DBSCAN, AgglomerativeClustering, StandardScaler, torch, CLIPProcessor, CLIPModel
    global HAS_IMAGEHASH, HAS_OPENCV, HAS_WIN32COM, HAS_SKIMAGE, HAS_TF, HAS_AUDIO_FP
    global HAS_NUMPY, HAS_SKLEARN, HAS_CLIP, HAS_MEDIAINFO, HAS_SEND2TRASH

    missing_required = [p for p in REQUIRED if not _probe(p)]

    if _probe("imagehash"):
        import imagehash as _ih
        imagehash = _ih; HAS_IMAGEHASH = True
    if _probe("cv2"):
        import cv2 as _cv
        cv2 = _cv; HAS_OPENCV = True
        # 关键：限制 OpenCV 内部线程，避免与上层 ThreadPoolExecutor 并发叠加导致
        # 并行度爆炸（worker × cv2内部线程）→ 占满 CPU / UI 饥饿 / 卡死。
        # 视频解码/图像哈希以并发 worker 提供并行度，单句柄内部单线程即可。
        try:
            _cv.setNumThreads(1)
        except Exception:
            pass
    try:
        from win32com.client import Dispatch
        import pythoncom as _pc
        win32com_client = Dispatch; pythoncom = _pc; HAS_WIN32COM = True
    except ImportError:
        pass
    try:
        from skimage.metrics import structural_similarity
        skimage = structural_similarity; HAS_SKIMAGE = True
    except ImportError:
        pass
    try:
        import acoustid as _ac
        acoustid = _ac; HAS_AUDIO_FP = True
    except ImportError:
        pass
    try:
        import numpy as _np
        np = _np; HAS_NUMPY = True
    except ImportError:
        pass
    try:
        from sklearn.cluster import DBSCAN as _d, AgglomerativeClustering as _a
        from sklearn.preprocessing import StandardScaler as _s
        DBSCAN = _d; AgglomerativeClustering = _a; StandardScaler = _s; HAS_SKLEARN = True
    except ImportError:
        pass
    try:
        import pymediainfo as _pm
        pymediainfo = _pm; HAS_MEDIAINFO = True
    except ImportError:
        pass
    try:
        import send2trash  # noqa: F401
        HAS_SEND2TRASH = True
    except ImportError:
        pass

    if heavy:
        probe_heavy()

    if missing_required:
        logger.warning("缺少必要依赖: %s", ", ".join(missing_required))
    return missing_required


def probe_heavy():
    """探测慢导入的重型依赖（TF / torch+transformers）。

    必须在后台线程调用（首次导入各需数秒）；完成后 HAS_TF / HAS_CLIP 才可信。
    """
    global tf, torch, CLIPProcessor, CLIPModel, HAS_TF, HAS_CLIP
    try:
        import tensorflow as _tf
        tf = _tf; HAS_TF = True
    except Exception:
        pass
    try:
        import torch as _torch
        from transformers import CLIPProcessor as _cp, CLIPModel as _cm
        torch = _torch; CLIPProcessor = _cp; CLIPModel = _cm; HAS_CLIP = True
    except Exception:
        pass
    return {"tf": HAS_TF, "clip": HAS_CLIP}


def missing_optionals():
    """返回缺失的可选依赖说明列表（UI 用于提示/置灰）。"""
    out = []
    for import_name, desc in OPTIONAL_DESC.items():
        if not _probe(import_name):
            out.append(f"{desc}（{import_name} 未安装）")
    return out
