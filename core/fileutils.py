# -*- coding: utf-8 -*-
"""文件工具函数（从 44.py 原样移植，去除 tkinter 依赖）。"""
import os
import platform
import subprocess
import logging

from core import config

logger = logging.getLogger("dupfinder")

_cfg = config.load()
APP_TITLE = _cfg['APP_TITLE']
DEFAULT_WINDOW_SIZE = _cfg['DEFAULT_WINDOW_SIZE']
MIN_WINDOW_SIZE = _cfg['MIN_WINDOW_SIZE']
DEFAULT_THREADS = _cfg['DEFAULT_THREADS']
MAX_THREADS = _cfg['MAX_THREADS']
EXTERNAL_DRIVE_THREADS = _cfg['EXTERNAL_DRIVE_THREADS']
PAGE_SIZE = _cfg['PAGE_SIZE']
MD5_CHUNK_SIZE = _cfg['MD5_CHUNK_SIZE']
MD5_BIG_FILE_THRESHOLD = _cfg['MD5_BIG_FILE_THRESHOLD']
MAX_THUMB_CACHE = _cfg['MAX_THUMB_CACHE']
THUMB_SIZE = _cfg['THUMB_SIZE']
PREVIEW_SIZE = _cfg['PREVIEW_SIZE']
VIDEO_EXTS = list(_cfg['VIDEO_EXTS'])
IMAGE_EXTS = list(_cfg['IMAGE_EXTS'])
SKIP_DIRS = list(_cfg['SKIP_DIRS'])
SKIP_PATHS = list(_cfg['SKIP_PATHS'])
FFMPEG_TIMEOUT = _cfg['FFMPEG_TIMEOUT']
IMAGE_LOAD_TIMEOUT = _cfg['IMAGE_LOAD_TIMEOUT']
FILE_ACCESS_TIMEOUT = _cfg['FILE_ACCESS_TIMEOUT']
UI_UPDATE_INTERVAL = _cfg['UI_UPDATE_INTERVAL']


def format_file_size(size):
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if size < 1024.0:
            return f"{size:.1f}{unit}"
        size /= 1024.0
    return f"{size:.1f}PB"


def get_file_size_safe(path):
    try:
        return os.stat(path).st_size
    except (PermissionError, FileNotFoundError, OSError) as e:
        logger.warning(f"获取文件大小失败：{path} - {e}")
        return 0
    except Exception as e:
        logger.error(f"获取文件大小异常：{path} - {e}", exc_info=True)
        return 0


def is_external_drive(path):
    try:
        import psutil
        drive = os.path.splitdrive(path)[0].lower()
        for part in psutil.disk_partitions():
            if part.device.lower() == drive + '\\':
                return part.opts.find('removable') != -1
        return False
    except Exception as e:
        logger.warning(f"判断外接驱动器失败：{path} - {e}")
        return False


def check_ffmpeg_exists():
    from core.ffmpeg import find_tool
    try:
        kwargs = {}
        if platform.system() == "Windows":
            kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
        subprocess.run([find_tool("ffmpeg"), "-version"], capture_output=True, **kwargs)
        subprocess.run([find_tool("ffprobe"), "-version"], capture_output=True, **kwargs)
        return True
    except FileNotFoundError:
        logger.warning("未检测到FFmpeg，视频缩略图功能不可用")
        return False
    except Exception as e:
        logger.error(f"检查FFmpeg失败：{e}", exc_info=True)
        return False


def shorten_path(path, max_length=60):
    if len(path) <= max_length:
        return path
    half = max_length // 2 - 2
    return f"{path[:half]}...{path[-half:]}"


def calculate_folder_size(folder_path):
    total_size = 0
    file_count = 0
    folder_count = 0
    try:
        for dirpath, dirnames, filenames in os.walk(folder_path):
            folder_count += len(dirnames)
            for f in filenames:
                file_path = os.path.join(dirpath, f)
                try:
                    total_size += get_file_size_safe(file_path)
                    file_count += 1
                except Exception:
                    continue
    except Exception as e:
        logger.error(f"计算文件夹大小失败：{folder_path} - {e}", exc_info=True)
    return total_size, file_count, folder_count


def get_recycle_bin_path():
    try:
        if platform.system() == "Windows":
            return os.path.join(os.environ.get('USERPROFILE'), 'Recycle Bin')
        elif platform.system() == "Darwin":
            return os.path.expanduser("~/.Trash")
        else:
            return os.path.expanduser("~/.local/share/Trash/files")
    except Exception as e:
        logger.error(f"获取回收站路径失败：{e}", exc_info=True)
        return os.path.join(os.path.expanduser("~"), "Recycle Bin")


def resize_video_frame(frame, target_short_edge=480):
    """对视频帧进行降分辨率处理（原样移植）"""
    try:
        from core import deps
        cv2 = deps.cv2
        if frame is None or frame.size == 0:
            return frame
        height, width = frame.shape[:2]
        if height <= target_short_edge and width <= target_short_edge:
            return frame
        if height < width:
            scale = target_short_edge / height
            new_height = target_short_edge
            new_width = int(width * scale)
        else:
            scale = target_short_edge / width
            new_width = target_short_edge
            new_height = int(height * scale)
        new_width = max(1, new_width)
        new_height = max(1, new_height)
        return cv2.resize(frame, (new_width, new_height), interpolation=cv2.INTER_AREA)
    except Exception as e:
        logger.warning(f"视频帧降采样失败: {e}")
        return frame


def get_history_file():
    history_dir = os.path.join(os.path.expanduser("~"), ".duplicate_finder")
    if not os.path.exists(history_dir):
        os.makedirs(history_dir)
    return os.path.join(history_dir, "scan_history.json")
