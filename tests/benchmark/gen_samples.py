# -*- coding: utf-8 -*-
"""阶段0：生成基准样本集
- 2 组重复图片（同一像素内容、不同文件名）+ 1 个干扰图
- 2 组重复视频（同一帧内容）+ 1 个干扰视频
- 1 组重复音频（同一波形）+ 1 个干扰音频
产物：samples/ 目录，供 44.py 与 core 对拍。
"""
import os, wave, struct, math
from PIL import Image
import numpy as np
import cv2

HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLE = os.path.join(HERE, "samples")
os.makedirs(SAMPLE, exist_ok=True)


def make_image(path, color, size=(64, 48)):
    """纯色图 + 中间一个渐变方块，保证结构指纹有区分度"""
    arr = np.zeros((size[1], size[0], 3), dtype=np.uint8)
    arr[:] = color
    cx0, cy0 = size[0] // 4, size[1] // 4
    for y in range(cy0, cy0 + size[1] // 2):
        for x in range(cx0, cx0 + size[0] // 2):
            arr[y, x] = [color[0] ^ (x % 255), color[1] ^ (y % 255), (x * y) % 255]
    Image.fromarray(arr).save(path)


def make_video(path, color, n=30, fps=10, size=(64, 48)):
    writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"MJPG"), fps, size)
    for i in range(n):
        frame = np.full((size[1], size[0], 3), color, dtype=np.uint8)
        cv2.rectangle(frame, (8, 8), (size[0] - 8, size[1] - 8), (255 ^ color[0], 0, 0), 2)
        writer.write(frame)
    writer.release()


def make_audio(path, freq, dur=1.0, rate=8000):
    n = int(rate * dur)
    with wave.open(path, "w") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        data = b"".join(
            struct.pack("<h", int(12000 * math.sin(2 * math.pi * freq * t / rate)))
            for t in range(n)
        )
        w.writeframes(data)


# ---- 图片 ----
make_image(os.path.join(SAMPLE, "img_dup_a1.png"), (200, 30, 30))
make_image(os.path.join(SAMPLE, "img_dup_a2.png"), (200, 30, 30))   # 同 a1 → 应判重
make_image(os.path.join(SAMPLE, "img_dup_b1.jpg"), (30, 200, 30))
make_image(os.path.join(SAMPLE, "img_dup_b2.png"), (30, 200, 30))   # 同 b1 → 应判重（跨格式）
make_image(os.path.join(SAMPLE, "img_noise.png"), (90, 90, 200))    # 干扰

# ---- 视频 ----
make_video(os.path.join(SAMPLE, "vid_dup_a1.avi"), (200, 30, 30))
make_video(os.path.join(SAMPLE, "vid_dup_a2.avi"), (200, 30, 30))   # 同 a1 → 应判重
make_video(os.path.join(SAMPLE, "vid_noise.avi"), (90, 90, 200))    # 干扰

# ---- 音频 ----
make_audio(os.path.join(SAMPLE, "aud_dup_a1.wav"), 440)
make_audio(os.path.join(SAMPLE, "aud_dup_a2.wav"), 440)             # 同 a1 → 应判重
make_audio(os.path.join(SAMPLE, "aud_noise.wav"), 880)              # 干扰

print("samples 生成完毕:", sorted(os.listdir(SAMPLE)))
