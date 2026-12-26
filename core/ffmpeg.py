# -*- coding: utf-8 -*-
"""FFmpeg/GPU 相关（从 44.py 原样移植）。

- detect_gpu()：探测可用 GPU 与硬件加速方式；
- get_hwaccel_args()：构造 ffmpeg 硬件加速参数；
- extract_video_thumbnail() / extract_video_frame()：抽取视频帧为 PIL Image。
"""
import logging
import os
import platform
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw, ImageFont

from core import config
from core.fileutils import THUMB_SIZE, FFMPEG_TIMEOUT

logger = logging.getLogger("dupfinder")

_cfg = config.load()
ENABLE_GPU = _cfg.get('ENABLE_GPU', True)
HWACCEL_METHOD = _cfg.get('HWACCEL_METHOD', 'auto')


def find_tool(name: str) -> str:
    """查找外部可执行文件：打包分发时优先 exe 同目录/_internal/_MEIPASS，否则回退 PATH。

    PyInstaller 打包后 ffmpeg/ffprobe 由 spec 的 --add-binary 复制进包内，
    用户机器无需另装 ffmpeg。
    """
    exe_name = name + (".exe" if platform.system() == "Windows" else "")
    if getattr(sys, "frozen", False):
        # onedir 布局：依赖在 <exe目录>/_internal/，外部程序随 --add-binary 也放这里
        base = os.path.dirname(sys.executable)
        for cand in (os.path.join(base, exe_name),
                     os.path.join(base, "_internal", exe_name)):
            if os.path.exists(cand):
                return cand
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            cand = os.path.join(meipass, exe_name)
            if os.path.exists(cand):
                return cand
    return name


def detect_gpu():
    gpu_info = {"available": False, "type": None, "name": None, "vram": 0, "hwaccel": None}

    try:
        if platform.system() == "Windows":
            try:
                result = subprocess.run(
                    ["wmic", "path", "win32_VideoController", "get", "name"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
                    creationflags=subprocess.CREATE_NO_WINDOW
                )
                if result.returncode == 0:
                    lines = [l.strip() for l in result.stdout.strip().split('\n') if l.strip() and l.strip().lower() != 'name']
                    for line in lines:
                        line_lower = line.lower()
                        if 'nvidia' in line_lower:
                            gpu_info["available"] = True
                            gpu_info["type"] = "nvidia"
                            gpu_info["name"] = line
                            gpu_info["hwaccel"] = "cuda"
                            break
                        elif 'intel' in line_lower and ('uhd' in line_lower or 'iris' in line_lower or 'hd graphics' in line_lower):
                            gpu_info["available"] = True
                            gpu_info["type"] = "intel"
                            gpu_info["name"] = line
                            gpu_info["hwaccel"] = "qsv"
                            break
                        elif 'amd' in line_lower or 'radeon' in line_lower:
                            gpu_info["available"] = True
                            gpu_info["type"] = "amd"
                            gpu_info["name"] = line
                            gpu_info["hwaccel"] = "amf"
                            break
            except Exception:
                pass

            try:
                result = subprocess.run(
                    ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
                    creationflags=subprocess.CREATE_NO_WINDOW
                )
                if result.returncode == 0 and result.stdout.strip():
                    parts = result.stdout.strip().split(',')
                    if len(parts) >= 2:
                        gpu_info["name"] = parts[0].strip()
                        vram_str = parts[1].strip().split()[0]
                        try:
                            gpu_info["vram"] = int(float(vram_str))
                        except Exception:
                            pass
                        gpu_info["available"] = True
                        gpu_info["type"] = "nvidia"
                        gpu_info["hwaccel"] = "cuda"
            except Exception:
                pass
    except Exception as e:
        logger.warning(f"GPU检测失败：{e}", exc_info=True)

    if gpu_info["available"]:
        logger.info(f"检测到GPU: {gpu_info['name']}（加速: {gpu_info['hwaccel']}）")
    else:
        logger.info("未检测到支持的GPU，使用CPU模式")
    return gpu_info


# GPU 探测要起一次 wmic 子进程（冷启动 100ms 级）。原来在模块导入期就执行，
# 于是"打开设置页/点开图片属性"这类根本不用 GPU 的路径也会付这笔时间。
# 改成惰性：第一次需要时才探测，结果缓存。
_GPU_INFO = None


def get_gpu_info():
    """惰性探测 GPU（结果缓存，多次调用只探测一次）。"""
    global _GPU_INFO
    if _GPU_INFO is None:
        _GPU_INFO = detect_gpu()
    return _GPU_INFO


def get_hwaccel_args(use_gpu=True):
    if not ENABLE_GPU or not use_gpu:
        return []
    gpu = get_gpu_info()
    if not gpu["available"]:
        return []

    hwaccel = HWACCEL_METHOD if HWACCEL_METHOD != "auto" else gpu.get("hwaccel")

    if hwaccel == "cuda":
        return ["-hwaccel", "cuda"]
    elif hwaccel == "qsv":
        return ["-hwaccel", "qsv"]
    elif hwaccel == "amf":
        return ["-hwaccel", "d3d11va"]

    return []


def _win_kwargs():
    kwargs = {}
    if platform.system() == "Windows":
        kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
    return kwargs


def _get_video_duration(path):
    try:
        kwargs = _win_kwargs()
        duration_cmd = [
            find_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", path
        ]
        res = subprocess.run(duration_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=FFMPEG_TIMEOUT, **kwargs)
        return float(res.stdout.strip()) if res.stdout.strip() else 0
    except Exception:
        return 0


def _fmt_bitrate(bits):
    """比特率 → 人类可读字符串；无效返回 None。"""
    if not bits or bits <= 0:
        return None
    if bits >= 1000000:
        return f"{bits / 1000000:.1f} Mbps"
    return f"{bits / 1000:.0f} kbps"


def get_video_info(path):
    """ffprobe 探测视频流/容器详细属性，返回有值的字段 dict（供属性详情面板展示）。"""
    import json as _json
    info = {}
    try:
        kwargs = _win_kwargs()
        cmd = [
            find_tool("ffprobe"), "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height,codec_name,avg_frame_rate,bit_rate:format=format_name,duration,bit_rate",
            "-of", "json", path,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=FFMPEG_TIMEOUT, **kwargs)
        if res.returncode != 0:
            return info
        data = _json.loads(res.stdout or "{}")
        streams = data.get("streams") or []
        fmt = data.get("format") or {}
        if streams:
            s = streams[0]
            if s.get("width") and s.get("height"):
                info["分辨率"] = f"{s['width']} × {s['height']} 像素"
            if s.get("codec_name"):
                info["视频编码"] = s["codec_name"]
            if s.get("avg_frame_rate") and s["avg_frame_rate"] not in ("0/0", ""):
                try:
                    num, _, den = s["avg_frame_rate"].partition("/")
                    if den:
                        fps = round(int(num) / int(den), 2)
                        if fps > 0:
                            info["帧率"] = f"{fps:g} fps"
                except Exception:
                    pass
            if s.get("bit_rate"):
                br = _fmt_bitrate(int(s["bit_rate"]))
                if br:
                    info["视频比特率"] = br
        if fmt.get("format_name"):
            info["容器格式"] = str(fmt["format_name"]).split(",")[0].upper()
    except Exception as e:
        logger.warning(f"视频属性探测失败：{path} {e}")
    return info


def _extract_frame(path, seek_time, use_gpu=True):
    """ffmpeg 抽取一帧到临时 jpg，返回临时文件路径（调用方负责清理）。"""
    kwargs = _win_kwargs()
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
            tmp_path = tmp.name
        hwaccel_args = get_hwaccel_args(use_gpu)
        ffmpeg_cmd = [find_tool("ffmpeg")] + hwaccel_args + ["-ss", str(seek_time), "-i", path,
                                                  "-vframes", "1", "-q:v", "2", "-f", "image2", "-y", tmp_path]
        # 超时取配置项 FFMPEG_TIMEOUT（设置页可调）：慢盘/4K 源用 3~5 秒硬编码
        # 会稳定抽帧失败，表现为「视频缩略图全空，但文件本身没问题」。
        subprocess.run(ffmpeg_cmd, capture_output=True, timeout=FFMPEG_TIMEOUT, **kwargs)
        if os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 0:
            return tmp_path
    except Exception as e:
        logger.warning(f"抽取视频帧失败：{path} {e}")
    if tmp_path and os.path.exists(tmp_path):
        try:
            os.unlink(tmp_path)
        except Exception:
            pass
    return None


def _draw_duration_badge(img, duration):
    """在缩略图右下角绘制时长角标。"""
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", 8)
    except Exception:
        font = ImageFont.load_default()

    minutes = int(duration // 60)
    seconds = int(duration % 60)
    time_text = f"{minutes:02d}:{seconds:02d}"

    text_bbox = draw.textbbox((0, 0), time_text, font=font)
    text_w = text_bbox[2] - text_bbox[0] + 2
    text_h = text_bbox[3] - text_bbox[1] + 2
    x = img.width - text_w - 2
    y = img.height - text_h - 2

    draw.rectangle([x, y, x + text_w, y + text_h], fill=(0, 0, 0, 180))
    draw.text((x + 1, y), time_text, fill="white", font=font)


def get_video_thumbnail(path, use_gpu=True):
    """生成带时长角标的视频缩略图（PIL RGB Image），失败返回 None。"""
    duration = _get_video_duration(path)
    seek_time = max(1, duration / 3)
    tmp_path = _extract_frame(path, seek_time, use_gpu)
    if not tmp_path:
        return None
    try:
        with Image.open(tmp_path) as img:
            img.thumbnail(THUMB_SIZE)
            img = img.convert("RGB")
            _draw_duration_badge(img, duration)
            return img.copy()
    except Exception as e:
        logger.warning(f"视频缩略图生成失败：{path} {e}")
        return None
    finally:
        try:
            os.unlink(tmp_path)
        except PermissionError:
            logger.warning(f"临时文件被占用，无法删除：{tmp_path}")
        except OSError as e:
            logger.warning(f"删除临时文件失败：{tmp_path} - {e}")


def get_video_preview_frame(path, use_gpu=True):
    """获取视频预览帧（PIL RGB Image），失败返回 None。"""
    duration = _get_video_duration(path)
    seek_time = max(1, duration / 3)
    tmp_path = _extract_frame(path, seek_time, use_gpu)
    if not tmp_path:
        return None
    try:
        with Image.open(tmp_path) as img:
            return img.convert('RGB').copy()
    except Exception as e:
        logger.warning(f'获取视频预览帧失败：{path} {e}')
        return None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception as e:
                logger.warning(f'删除临时预览文件失败：{tmp_path} - {e}')


def make_default_thumb(path):
    """生成默认占位缩略图（灰色底 + 扩展名）。"""
    try:
        img = Image.new("RGB", THUMB_SIZE, "#cccccc")
        draw = ImageDraw.Draw(img)
        try:
            font = ImageFont.truetype("arial.ttf", 10)
        except Exception:
            font = ImageFont.load_default()
        ext = os.path.splitext(path)[1].upper()
        draw.text((5, 10), ext if ext else "FILE", fill="black", font=font)
        return img
    except Exception as e:
        logger.warning(f"生成默认缩略图失败：{path} - {e}")
        return Image.new("RGB", THUMB_SIZE, "#cccccc")
