# -*- coding: utf-8 -*-
"""哈希函数（从 44.py 原样移植）。"""
import os
import logging

from core.fileutils import IMAGE_EXTS, VIDEO_EXTS
from core import deps

logger = logging.getLogger("dupfinder")


def calculate_ahash(path):
    """计算文件的平均哈希值（AHash）"""
    from PIL import Image
    try:
        ext = os.path.splitext(path)[1].lower()

        # 处理图片文件
        if ext in IMAGE_EXTS:
            try:
                with Image.open(path) as img:
                    img.verify()
            except Exception as e:
                logger.debug(f"图片验证失败：{path} - {e}")
                return None

            try:
                with Image.open(path) as img:
                    img = img.resize((8, 8), Image.Resampling.LANCZOS if hasattr(Image, 'Resampling') else Image.LANCZOS)
                    img = img.convert('L')
                    pixels = list(img.getdata())
                    avg = sum(pixels) / len(pixels)
                    return ''.join(['1' if p > avg else '0' for p in pixels])
            except Exception as e:
                logger.debug(f"计算图片AHash失败：{path} - {e}")
                return None

        # 处理视频文件
        elif ext in VIDEO_EXTS and deps.HAS_OPENCV and deps.cv2 is not None:
            try:
                cap = deps.cv2.VideoCapture(path)
                ret, frame = cap.read()
                cap.release()
                if ret:
                    frame = deps.cv2.resize(frame, (8, 8))
                    gray = deps.cv2.cvtColor(frame, deps.cv2.COLOR_BGR2GRAY)
                    avg = gray.mean()
                    return ''.join(['1' if pixel > avg else '0' for row in gray for pixel in row])
            except Exception as e:
                logger.debug(f"计算视频AHash失败：{path} - {e}")
                return None

        return None
    except Exception as e:
        logger.debug(f"计算AHash失败：{path} - {e}")
        return None
