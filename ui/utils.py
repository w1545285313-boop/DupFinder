# -*- coding: utf-8 -*-
"""图片工具：PIL ↔ QImage 转换 + 缩略图/预览图同步加载（供线程与 GUI 复用）。"""
import logging
import os

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage

from core.fileutils import THUMB_SIZE, PREVIEW_SIZE, IMAGE_EXTS, VIDEO_EXTS

logger = logging.getLogger("dupfinder")


def pil_to_qimage(img):
    """PIL Image（RGB）→ QImage（深拷贝，线程安全）。"""
    img = img.convert("RGB")
    data = img.tobytes("raw", "RGB")
    return QImage(data, img.width, img.height, img.width * 3,
                  QImage.Format.Format_RGB888).copy()


def _load_image(path, max_size):
    """加载图片缩略/预览图：优先 PIL，失败回退 Qt 解码（exe 内 Qt imageformats 已随包分发）。"""
    from PIL import Image
    try:
        with Image.open(path) as img:
            # JPEG 等格式用 draft() 降采样解码，避免整幅大图全解码，速度提升数倍
            try:
                img.draft("RGB", (max_size[0], max_size[1]))
            except Exception:
                pass
            img = img.convert("RGB")
            img.thumbnail((max_size[0], max_size[1]))
            return pil_to_qimage(img)
    except Exception as e:
        # PIL 格式插件缺失时（如精简打包漏收 JpegImagePlugin），回退 Qt 原生解码
        try:
            qimg = QImage(path)
            if qimg.isNull():
                logger.warning(f"[缩略图] PIL与Qt均解码失败：{path}（PIL: {type(e).__name__}: {e}）")
                return None
            return qimg.scaled(max_size[0], max_size[1],
                               Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation).copy()
        except Exception as e2:
            logger.warning(f"[缩略图] Qt解码失败：{path}（{type(e2).__name__}: {e2}）")
            return None


def load_thumb_qimage(path):
    """小尺寸缩略图：图片直读、视频取首帧（带时长角标）。失败返回 None。"""
    try:
        ext = os.path.splitext(path)[1].lower()
        if ext in IMAGE_EXTS:
            return _load_image(path, THUMB_SIZE)
        if ext in VIDEO_EXTS:
            from core.ffmpeg import get_video_thumbnail
            img = get_video_thumbnail(path)
            if img is None:
                return None
            img.thumbnail((THUMB_SIZE[0], THUMB_SIZE[1]))
            return pil_to_qimage(img)
    except Exception:
        return None
    return None


def load_preview_qimage(path):
    """较大预览图：图片直读、视频取中间帧。失败返回 None。"""
    try:
        ext = os.path.splitext(path)[1].lower()
        if ext in IMAGE_EXTS:
            return _load_image(path, PREVIEW_SIZE)
        if ext in VIDEO_EXTS:
            from core.ffmpeg import get_video_preview_frame
            img = get_video_preview_frame(path)
            if img is None:
                return None
            img.thumbnail((PREVIEW_SIZE[0], PREVIEW_SIZE[1]))
            return pil_to_qimage(img)
    except Exception:
        return None
    return None
