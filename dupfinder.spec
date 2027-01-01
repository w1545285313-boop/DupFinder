# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（精简模式）。

- onedir 模式：启动快、防病毒误报低，便于随包分发 ffmpeg/ffprobe；
- 精简：排除 torch/tensorflow/transformers（深度特征聚类、CLIP 跨模态），
  体积约 300-400MB；这两大模式运行期 deps 探测返回 False 自动灰显降级，后续以扩展植入；
- 数据文件：assets/icons（SVG 图标）、ui/theme/qss（主题模板）；
- 外部程序：ffmpeg/ffprobe 与 pymediainfo 的 MediaInfo.dll 一并收进包内。

用法（在 pyqt_app 目录下）：
    pyinstaller dupfinder.spec --noconfirm --clean
"""
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH)  # spec 所在目录 = pyqt_app


def _find_on_path(name):
    for d in os.environ.get("PATH", "").split(os.pathsep):
        cand = os.path.join(d, name)
        if os.path.exists(cand):
            return cand
    return None


# ---- 随包分发的二进制 ----
binaries = []

# ffmpeg / ffprobe（视频缩略图、音频时长、指纹提取）
for tool in ("ffmpeg.exe", "ffprobe.exe"):
    path = _find_on_path(tool)
    if path:
        binaries.append((path, "."))
    else:
        print(f"[警告] 未找到 {tool}，视频相关功能打包后不可用")

# pymediainfo 依赖的 MediaInfo.dll
try:
    import pymediainfo
    mi_dll = os.path.join(os.path.dirname(pymediainfo.__file__), "MediaInfo.dll")
    if os.path.exists(mi_dll):
        binaries.append((mi_dll, "."))
except Exception as e:
    print(f"[警告] 定位 MediaInfo.dll 失败：{e}")

# ---- 分析 ----
a = Analysis(
    ["main.py"],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=[
        (str(ROOT / "assets" / "icons"), "assets/icons"),
        (str(ROOT / "assets" / "app.ico"), "assets"),
        (str(ROOT / "assets" / "app_icon.png"), "assets"),
        (str(ROOT / "ui" / "theme" / "qss"), "ui/theme/qss"),
    ],
    hiddenimports=[
        # 全部经 core.deps 动态探测的库，显式列出防漏收
        "PIL", "psutil", "imagehash", "cv2", "skimage", "sklearn", "numpy",
        "pymediainfo", "acoustid", "win32com", "pythoncom", "send2trash",
        "PyQt6.QtSvg",
        # PIL 是延迟 import，PyInstaller 默认只收包本体、不收格式插件；
        # 缺插件时 Image.open 静默失败 → 预览图/缩略图全丢。显式收全子模块。
    ] + collect_submodules("PIL"),
    excludes=[
        # 与项目功能无关的大依赖（项目代码不 import）
        "matplotlib", "numba", "IPython",
        # pandas 是 scikit-learn 的可选依赖，项目零调用，白白多打 16 MB / 1300 个文件
        "pandas",
        # 深度学习 / CLIP（体积最大的两个模式：深度特征聚类、跨模态匹配）。
        # 已从打包排除，运行期 deps 探测返回 False 自动降级灰显，后续以扩展方式植入。
        "torch", "torchvision", "torchaudio", "tensorflow", "keras",
        "transformers", "tokenizers", "safetensors", "tensorflow_estimator",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    exclude_binaries=True,
    name="DupFinder",
    debug=False,
    strip=False,
    upx=False,
    console=False,                     # GUI 程序，不弹控制台
    icon=str(ROOT / "assets" / "app.ico"),
)

coll = COLLECT(exe, a.binaries, a.datas, name="DupFinder")
