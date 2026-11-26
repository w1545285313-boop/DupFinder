# -*- coding: utf-8 -*-
"""毛玻璃内置背景：7 张不同主色的对角渐变，PIL 生成 + 预模糊缓存。

core 层零 Qt 依赖（约定）：只返回 PIL Image，由 UI 层转 QImage 绘制。
模糊策略：缩 1/4 → GaussianBlur → 放大回 1280x720（近似真实毛玻璃，且与
纯软件毛玻璃方案中"抓屏模糊"的观感一致）。模糊图缓存，重复调用零成本。
"""
import os

try:
    from PIL import Image, ImageFilter
except Exception:  # 打包极简环境无 PIL 时兜底（实际精简打包包含 PIL）
    Image = None

# 7 张背景：(名称, 左上主色, 右下辅色) —— 柔和低饱和，适合毛玻璃内容叠加
BACKDROPS = [
    ("晨雾蓝", "#4A90D9", "#B8D4F0"),
    ("樱花粉", "#F2A6C0", "#FFE0EA"),
    ("青黛绿", "#3E9B8F", "#C8E8DE"),
    ("暖阳橙", "#F2994A", "#FFD9A0"),
    ("暮紫", "#7A6BC9", "#D9C8F2"),
    ("深海蓝", "#2C5F8A", "#7FA8CC"),
    ("石墨灰", "#4A4A52", "#9A9AA4"),
]

_BASE_W, _BASE_H = 1280, 720
_GEN_W, _GEN_H = 160, 90   # 生成渐变用的低分辨率网格（纯线性渐变放大后无差别）
_FUZZY_SCALE = 0.25       # 模糊前缩至 1/4
_BLUR_RADIUS = 16         # 缩放后小图上的模糊半径（约等价原图 64）

_cache_base = {}
_cache_blur = {}


def _hex_rgb(hex_str):
    """#RRGGBB → (r, g, b)。"""
    h = hex_str.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _make_base(index):
    """生成 1280x720 对角渐变（左上→右下插值）。

    性能：纯线性渐变若逐像素在 1280x720 上插值需约 1s/张（7 张即 7s，
    全压在设置页构建上）。改为在 160x90 网格上插值后双线性放大——
    两色线性渐变放大后与全分辨率逐像素结果视觉一致，耗时降到毫秒级。
    """
    img = _cache_base.get(index)
    if img is not None:
        return img
    if Image is None:
        return None
    name, c0, c1 = BACKDROPS[index]
    c0 = _hex_rgb(c0)
    c1 = _hex_rgb(c1)
    gw, gh = _GEN_W, _GEN_H
    img = Image.new("RGB", (gw, gh))
    px = img.load()
    for y in range(gh):
        ty = y / (gh - 1)
        for x in range(gw):
            t = (x / (gw - 1) + ty) / 2.0
            px[x, y] = (
                round(c0[0] + (c1[0] - c0[0]) * t),
                round(c0[1] + (c1[1] - c0[1]) * t),
                round(c0[2] + (c1[2] - c0[2]) * t),
            )
    img = img.resize((_BASE_W, _BASE_H), Image.Resampling.BILINEAR)
    _cache_base[index] = img
    return img


def blurred_bg(index):
    """返回该背景的预模糊 PIL Image（1280x720），带缓存。"""
    img = _cache_blur.get(index)
    if img is not None:
        return img
    base = _make_base(index)
    if base is None:
        return None
    sw, sh = max(1, int(_BASE_W * _FUZZY_SCALE)), max(1, int(_BASE_H * _FUZZY_SCALE))
    small = base.convert("RGB").resize((sw, sh))
    blurred = small.filter(ImageFilter.GaussianBlur(_BLUR_RADIUS))
    img = blurred.resize((_BASE_W, _BASE_H), Image.Resampling.BILINEAR)
    _cache_blur[index] = img
    return img


def preview(index, width=96, height=64):
    """未模糊小图（设置页缩略预览）。"""
    base = _make_base(index)
    if base is None:
        return None
    return base.convert("RGB").resize((width, height), Image.Resampling.BILINEAR)


def name(index):
    """背景名称。"""
    return BACKDROPS[index][0]


def count():
    return len(BACKDROPS)


def base_size():
    return _BASE_W, _BASE_H
