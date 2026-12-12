# -*- coding: utf-8 -*-
"""特征提取器（从 44.py 原样移植，去除 tkinter 依赖）。

FeatureExtractor 封装全部 _get_* 特征方法、_get_file_key 分发与相似度计算。
与原版差异：
- 依赖句柄改用 core.deps 模块级对象（deps.cv2 / deps.imagehash / deps.tf ...）；
- 常量改用 core.fileutils 模块级常量（IMAGE_EXTS / VIDEO_EXTS / MD5_CHUNK_SIZE ...）；
- lock / feature_cache 由构造参数注入（不绑定 UI 实例）；
- GLCM / SSIM 使用 44.py 中已重写的可用实现；
- Farneback 光流 / MFCC / CLIP 等返回 list 的方法保留原行为（不进 _get_file_key 分发）。
"""
import hashlib
import logging
import os
import platform
import subprocess
import threading
from collections import OrderedDict

from PIL import Image

from core import deps
from core.ffmpeg import find_tool, GPU_INFO, ENABLE_GPU, _extract_frame, _get_video_duration
from core.fileutils import (
    IMAGE_EXTS, VIDEO_EXTS, MD5_CHUNK_SIZE, FILE_ACCESS_TIMEOUT,
    get_file_size_safe, resize_video_frame,
)
from core.hashing import calculate_ahash

logger = logging.getLogger("dupfinder")


def _tool_available(name):
    """外部工具是否真的可用。

    注意 find_tool() 找不到时返回的是名字本身（不是 None），
    直接写 `find_tool(...) is None` 永远为假，会把"缺少依赖"误报成解码失败。
    """
    path = find_tool(name)
    if path != name:
        return os.path.exists(path)
    from shutil import which
    return which(name) is not None


# ---------------------------------------------------------------- Unicode 路径读图
def _imread(path, flags=None):
    """cv2.imread 的 Unicode 路径版。

    Windows 上 cv2.imread / cv2.VideoCapture 走的是 ANSI 文件 API，
    遇到中文路径直接返回 None（且不报错），表现为"中文目录里的图片一个都查不出来"。
    改成 np.fromfile 读字节 + imdecode 解码，绕开 ANSI 限制。
    """
    try:
        import numpy as _np
        if deps.cv2 is None:
            return None
        data = _np.fromfile(path, dtype=_np.uint8)
        if data.size == 0:
            return None
        imread_flag = deps.cv2.IMREAD_COLOR if flags is None else flags
        return deps.cv2.imdecode(data, imread_flag)
    except Exception as e:
        logger.warning(f"读图失败（Unicode 路径回退也失败）：{path} - {e}")
        return None


class FeatureExtractor:
    """文件特征提取与查重 key 计算（线程安全：key 计算互斥写缓存）。"""

    def __init__(self, feature_cache=None, feature_cache_max=1000, lock=None):
        self.feature_cache = feature_cache if feature_cache is not None else OrderedDict()
        self.feature_cache_max = feature_cache_max
        self.lock = lock if lock is not None else threading.Lock()

        # 文件大小缓存
        self.file_size_cache = {}

        # 深度学习模型惰性加载（用于特征提取）
        # 聚类线程池会并发调用本方法，模型加载必须串行，否则 TF/Keras 可能重复建图或崩溃
        self._model_lock = threading.Lock()
        self._mobilenet_model = None
        self._mobilenet_preprocess = None
        self._resnet50_model = None
        self._resnet50_preprocess = None
        self._vgg16_model = None
        self._vgg16_preprocess = None

        # CLIP 模型惰性加载（用于跨模态特征提取）
        self._clip_model = None
        self._clip_processor = None

    # ------------------------------------------------------------------ 通用

    def _get_cached_size(self, path):
        """获取文件大小（带缓存）"""
        if path in self.file_size_cache:
            return self.file_size_cache[path]
        size = get_file_size_safe(path)
        self.file_size_cache[path] = size
        return size

    def _get_md5(self, path):
        # 全文件流式哈希：分块读取直至 EOF，保证对大文件也精确判重
        md5 = hashlib.md5()
        with open(path, "rb", buffering=MD5_CHUNK_SIZE) as f:
            while True:
                chunk = f.read(MD5_CHUNK_SIZE)
                if not chunk:
                    break
                md5.update(chunk)
        return md5.hexdigest()

    # ---------------------------------------------------------------- 图片

    def _get_image_features(self, path, model_name='mobilenet', pil_image=None):
        """根据模型名称提取图片特征向量（pil_image 供视频抽帧复用，跳过磁盘解码）"""
        if not deps.HAS_TF or deps.tf is None:
            return None

        # 参数验证
        valid_models = ['mobilenet', 'resnet50', 'vgg16']
        if model_name not in valid_models:
            logger.warning(f"无效的模型名称: {model_name}，有效值为: {valid_models}")
            return None

        try:
            from tensorflow.keras.applications import MobileNetV2, ResNet50, VGG16
            from tensorflow.keras.applications.mobilenet_v2 import preprocess_input as mobilenet_preprocess
            from tensorflow.keras.applications.resnet50 import preprocess_input as resnet_preprocess
            from tensorflow.keras.applications.vgg16 import preprocess_input as vgg_preprocess
        except ImportError:
            logger.error("无法导入keras应用模块")
            return None

        # 惰性加载模型
        if model_name == 'mobilenet':
            if self._mobilenet_model is None:
                with self._model_lock:
                    if self._mobilenet_model is None:
                        try:
                            self._mobilenet_model = MobileNetV2(weights='imagenet', include_top=False, pooling='avg')
                            self._mobilenet_preprocess = mobilenet_preprocess
                            logger.info("MobileNetV2 加载成功")
                        except Exception as e:
                            logger.error(f"加载 MobileNetV2 失败: {e}")
                            return None
            model = self._mobilenet_model
            preprocess = self._mobilenet_preprocess
        elif model_name == 'resnet50':
            if self._resnet50_model is None:
                with self._model_lock:
                    if self._resnet50_model is None:
                        try:
                            self._resnet50_model = ResNet50(weights='imagenet', include_top=False, pooling='avg')
                            self._resnet50_preprocess = resnet_preprocess
                            logger.info("ResNet50 加载成功")
                        except Exception as e:
                            logger.error(f"加载 ResNet50 失败: {e}")
                            return None
            model = self._resnet50_model
            preprocess = self._resnet50_preprocess
        elif model_name == 'vgg16':
            if self._vgg16_model is None:
                with self._model_lock:
                    if self._vgg16_model is None:
                        try:
                            self._vgg16_model = VGG16(weights='imagenet', include_top=False, pooling='avg')
                            self._vgg16_preprocess = vgg_preprocess
                            logger.info("VGG16 加载成功")
                        except Exception as e:
                            logger.error(f"加载 VGG16 失败: {e}")
                            return None
            model = self._vgg16_model
            preprocess = self._vgg16_preprocess
        else:
            return None

        try:
            import numpy as np
            if pil_image is not None:
                img = pil_image.convert('RGB').resize((224, 224))
            else:
                with Image.open(path) as src:
                    img = src.convert('RGB').resize((224, 224))
            img_array = np.array(img)
            img_array = preprocess(img_array)
            img_array = np.expand_dims(img_array, axis=0)
            # Keras 模型推理不是线程安全的：聚类线程池并发调用时串行执行
            with self._model_lock:
                features = model.predict(img_array, verbose=0)
            return features.flatten().tolist()
        except Exception as e:
            logger.warning(f"特征提取失败 {path}: {e}")
            return None

    def _get_image_deep(self, path):
        return self._get_image_features(path, 'mobilenet')

    def _get_image_phash_vector(self, path):
        """提取图片 pHash 作为向量（二进制矩阵展平）。

        重复 3 次拼成 192 维，与视频三帧向量对齐，便于"图片+视频"混合聚类；
        余弦距离对整段重复不敏感，纯图片模式的分组结果保持不变。
        """
        if not deps.HAS_IMAGEHASH or deps.imagehash is None:
            return None
        try:
            import numpy as np
            with Image.open(path) as img:
                img = img.convert('RGB')
                phash = deps.imagehash.phash(img)
                arr = phash.hash.flatten().astype(float)
                return np.tile(arr, 3)
        except Exception as e:
            logger.warning(f"pHash 向量提取失败：{path} - {e}")
            return None

    def _get_image_hash(self, path):
        if deps.HAS_OPENCV and deps.cv2 is not None:
            try:
                img = _imread(path)
                if img is None:
                    return None
                img = deps.cv2.cvtColor(img, deps.cv2.COLOR_BGR2RGB)
                img = deps.cv2.resize(img, (256, 256))
                gray = deps.cv2.cvtColor(img, deps.cv2.COLOR_RGB2GRAY)
                avg = gray.mean()
                hash_str = ''.join(['1' if p > avg else '0' for p in gray.flatten()])
                return hashlib.md5(hash_str.encode()).hexdigest()[:16]
            except Exception as e:
                logger.warning(f"图片哈希失败：{path} - {e}")

        if not deps.HAS_IMAGEHASH or deps.imagehash is None:
            return None
        try:
            with Image.open(path) as img:
                img = img.convert('RGB')
                img.thumbnail((256, 256))
                return str(deps.imagehash.average_hash(img))
        except Exception as e:
            logger.warning(f"图片哈希失败：{path} - {e}")
            return None

    def _get_image_phash(self, path):
        if deps.HAS_OPENCV and deps.cv2 is not None:
            try:
                import numpy as np
                img = _imread(path)
                if img is None:
                    return None
                img = deps.cv2.cvtColor(img, deps.cv2.COLOR_BGR2RGB)
                img = deps.cv2.resize(img, (32, 32))
                gray = deps.cv2.cvtColor(img, deps.cv2.COLOR_RGB2GRAY)
                dct = deps.cv2.dct(np.float32(gray))
                dct_low = dct[:8, :8]
                avg = dct_low.mean()
                hash_str = ''.join(['1' if p > avg else '0' for p in dct_low.flatten()])
                return hashlib.md5(hash_str.encode()).hexdigest()[:16]
            except Exception as e:
                logger.warning(f"图片pHash失败：{path} - {e}")

        if not deps.HAS_IMAGEHASH or deps.imagehash is None:
            return None
        try:
            with Image.open(path) as img:
                img = img.convert('RGB')
                img.thumbnail((256, 256))
                return str(deps.imagehash.phash(img))
        except Exception as e:
            logger.warning(f"图片pHash失败：{path} - {e}")
            return None

    def _get_image_dhash(self, path):
        if deps.HAS_OPENCV and deps.cv2 is not None:
            try:
                img = _imread(path)
                if img is None:
                    return None
                img = deps.cv2.cvtColor(img, deps.cv2.COLOR_BGR2GRAY)
                img = deps.cv2.resize(img, (9, 8))
                diff = img[:, 1:] > img[:, :-1]
                hash_str = ''.join(['1' if p else '0' for p in diff.flatten()])
                return hashlib.md5(hash_str.encode()).hexdigest()[:16]
            except Exception as e:
                logger.warning(f"图片dHash失败：{path} - {e}")

        if not deps.HAS_IMAGEHASH or deps.imagehash is None:
            return None
        try:
            with Image.open(path) as img:
                img = img.convert('RGB')
                img.thumbnail((256, 256))
                return str(deps.imagehash.dhash(img))
        except Exception as e:
            logger.warning(f"图片dHash失败：{path} - {e}")
            return None

    def _get_image_hist(self, path):
        if not deps.HAS_OPENCV or deps.cv2 is None:
            return None
        try:
            img = _imread(path)
            if img is None:
                return None
            img = deps.cv2.resize(img, (256, 256))
            hist = deps.cv2.calcHist([img], [0, 1, 2], None, [8, 8, 8], [0, 256, 0, 256, 0, 256])
            hist = deps.cv2.normalize(hist, hist).flatten()
            return hashlib.md5(hist.tobytes()).hexdigest()
        except Exception as e:
            logger.warning(f"颜色直方图失败：{path} - {e}")
            return None

    def _get_image_ssim(self, path):
        """基于局部结构感知的多尺度灰度指纹（与 44.py 重写后一致）"""
        try:
            import numpy as np
            with Image.open(path) as img:
                img = img.convert('L')  # 灰度
            img = img.resize((128, 128))
            arr = np.asarray(img, dtype=np.float32)

            # 每 8×8 拼一个均值 → 16×16 结构指纹
            coarse = np.zeros((16, 16), dtype=np.float32)
            for r in range(16):
                for c in range(16):
                    patch = arr[r*8:(r+1)*8, c*8:(c+1)*8]
                    coarse[r, c] = patch.mean()
            # 归一化增强稳定性
            std = coarse.std()
            if std > 0:
                coarse = (coarse - coarse.mean()) / std
            return hashlib.md5(coarse.astype(np.float32).tobytes()).hexdigest()
        except Exception as e:
            logger.warning(f"SSIM特征失败：{path} - {e}")
            return None

    def _get_image_orb(self, path):
        if not deps.HAS_OPENCV or deps.cv2 is None:
            return None
        try:
            img = _imread(path, deps.cv2.IMREAD_GRAYSCALE)
            if img is None:
                return None
            img = deps.cv2.resize(img, (256, 256))
            orb = deps.cv2.ORB_create(nfeatures=500)
            kp, des = orb.detectAndCompute(img, None)
            if des is None:
                return None
            return hashlib.md5(des.tobytes()).hexdigest()
        except Exception as e:
            logger.warning(f"ORB特征失败：{path} - {e}")
            return None

    def _get_image_sift(self, path):
        if not deps.HAS_OPENCV or deps.cv2 is None:
            return None
        try:
            img = _imread(path, deps.cv2.IMREAD_GRAYSCALE)
            if img is None:
                return None
            img = deps.cv2.resize(img, (256, 256))
            sift = deps.cv2.SIFT_create(nfeatures=500)
            kp, des = sift.detectAndCompute(img, None)
            if des is None:
                return None
            return hashlib.md5(des.tobytes()).hexdigest()
        except Exception as e:
            logger.warning(f"SIFT特征失败：{path} - {e}")
            return None

    def _get_image_color_moments(self, path):
        """提取图像的颜色矩特征（RGB 一阶/二阶/三阶矩，归一化后返回 list）"""
        if not deps.HAS_OPENCV or deps.cv2 is None:
            return None
        try:
            import numpy as np
            img = _imread(path)
            if img is None:
                return None
            img = deps.cv2.resize(img, (256, 256))
            img = img.astype(float)

            moments = []
            for i in range(3):  # B, G, R 通道
                channel = img[:, :, i]
                mean = channel.mean()
                std = channel.std()
                skewness = ((channel - mean) ** 3).mean() / (std ** 3) if std > 0 else 0
                moments.extend([mean, std, skewness])

            moments = np.array(moments)
            if moments.std() > 0:
                moments = (moments - moments.mean()) / moments.std()

            return moments.tolist()
        except Exception as e:
            logger.warning(f"颜色矩特征失败：{path} - {e}")
            return None

    def _get_image_glcm(self, path):
        """提取图像的 GLCM（灰度共生矩阵）特征，哈希成字符串作为查重 key"""
        if not deps.HAS_OPENCV or deps.cv2 is None:
            return None
        try:
            import numpy as np
            img = _imread(path)
            if img is None:
                return None
            img = deps.cv2.resize(img, (128, 128))
            gray = deps.cv2.cvtColor(img, deps.cv2.COLOR_BGR2GRAY)
            levels = 8
            # 量化灰度级到 8 级（255/32=7.96 会四舍五入到 8，需钳制到 0~7）
            gray = np.clip(np.round(gray / 32).astype(np.int32), 0, levels - 1)
            H, W = gray.shape

            # 0°、45°、90°、135° 四个方向
            angles = [(0, 1), (-1, 1), (-1, 0), (-1, -1)]

            features = []
            for dx, dy in angles:
                gi = np.arange(H)[:, None] + dx
                gj = np.arange(W)[None, :] + dy
                valid = (gi >= 0) & (gi < H) & (gj >= 0) & (gj < W)
                si, sj = np.where(valid)
                ti, tj = si + dx, sj + dy

                glcm = np.zeros((levels * levels,), dtype=np.float64)
                np.add.at(glcm, gray[si, sj] * levels + gray[ti, tj], 1)
                glcm = glcm.reshape(levels, levels)
                total = glcm.sum()
                if total == 0:
                    continue
                glcm = glcm / total

                energy = float(np.sum(glcm ** 2))
                i_idx, j_idx = np.indices(glcm.shape)
                contrast = float(np.sum((i_idx - j_idx) ** 2 * glcm))

                p_i = glcm.sum(axis=1)
                p_j = glcm.sum(axis=0)
                idx = np.arange(levels)
                mean_i = float(np.dot(idx, p_i))
                mean_j = float(np.dot(idx, p_j))
                std_i = float(np.sqrt(np.sum((idx - mean_i) ** 2 * p_i)))
                std_j = float(np.sqrt(np.sum((idx - mean_j) ** 2 * p_j)))

                correlation = 0.0
                if std_i > 0 and std_j > 0:
                    correlation = float(np.sum((i_idx - mean_i) * (j_idx - mean_j) * glcm) / (std_i * std_j))

                entropy = float(-np.sum(glcm * np.log(glcm + 1e-10)))

                features.extend([energy, contrast, correlation, entropy])

            if not features:
                return None

            arr = np.asarray(features, dtype=np.float64)
            if arr.std() > 0:
                arr = (arr - arr.mean()) / arr.std()
            return hashlib.md5(arr.astype(np.float64).tobytes()).hexdigest()
        except Exception as e:
            logger.warning(f"GLCM特征失败：{path} - {e}")
            return None

    # ---------------------------------------------------------------- 视频

    def _get_total_frames(self, path):
        if not deps.HAS_OPENCV or deps.cv2 is None:
            return None
        try:
            cap = deps.cv2.VideoCapture(path)
            if not cap.isOpened():
                return None
            total = int(cap.get(deps.cv2.CAP_PROP_FRAME_COUNT))
            cap.release()
            return total if total > 0 else None
        except Exception as e:
            logger.warning(f"获取总帧数失败：{path} - {e}")
            return None

    def _get_four_tuple(self, path):
        try:
            import json
            kwargs = {}
            if platform.system() == "Windows":
                kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
            cmd = [
                find_tool("ffprobe"), "-v", "quiet", "-print_format", "json",
                "-show_streams", "-select_streams", "v:0", path
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10, **kwargs)
            if result.returncode != 0:
                return None
            data = json.loads(result.stdout)
            streams = data.get("streams", [])
            if not streams:
                return None
            s = streams[0]
            width = s.get("width", 0)
            height = s.get("height", 0)
            r_frame_rate = s.get("r_frame_rate", "0/0")
            if '/' in r_frame_rate:
                num, den = r_frame_rate.split('/')
                fps = float(num) / float(den) if float(den) != 0 else 0
            else:
                fps = float(r_frame_rate)
            codec = s.get("codec_name", "")
            return (width, height, round(fps, 2), codec)
        except Exception as e:
            logger.warning(f"获取视频四元组失败：{path} - {e}")
            return None

    def _get_key_sequence(self, path):
        if not deps.HAS_OPENCV or deps.cv2 is None or not deps.HAS_IMAGEHASH or deps.imagehash is None:
            return None
        try:
            cap = deps.cv2.VideoCapture(path)
            if not cap.isOpened():
                cap.release()
                return None
            total_frames = int(cap.get(deps.cv2.CAP_PROP_FRAME_COUNT))
            if total_frames <= 0:
                cap.release()
                return None
            positions = [int(total_frames * 0.1), int(total_frames * 0.5), int(total_frames * 0.9)]
            hashes = []
            for pos in positions:
                cap.set(deps.cv2.CAP_PROP_POS_FRAMES, pos)
                ret, frame = cap.read()
                if ret:
                    frame = resize_video_frame(frame, target_short_edge=480)
                    frame = deps.cv2.cvtColor(frame, deps.cv2.COLOR_BGR2RGB)
                    pil_img = Image.fromarray(frame)
                    pil_img.thumbnail((256, 256))
                    hashes.append(str(deps.imagehash.phash(pil_img)))
                else:
                    hashes.append("none")
            cap.release()
            return "-".join(hashes)
        except Exception as e:
            logger.warning(f"关键帧序列失败：{path} - {e}")
            return None

    def _get_video_fingerprint(self, path):
        if not deps.HAS_OPENCV or deps.cv2 is None or not deps.HAS_IMAGEHASH or deps.imagehash is None:
            return None
        try:
            cap = deps.cv2.VideoCapture(path)
            if not cap.isOpened():
                cap.release()
                return None
            total_frames = int(cap.get(deps.cv2.CAP_PROP_FRAME_COUNT))
            if total_frames <= 0:
                cap.release()
                return None
            mid = total_frames // 2
            cap.set(deps.cv2.CAP_PROP_POS_FRAMES, mid)
            ret, frame = cap.read()
            cap.release()
            if not ret:
                return None
            frame = resize_video_frame(frame, target_short_edge=480)
            frame = deps.cv2.cvtColor(frame, deps.cv2.COLOR_BGR2RGB)
            pil_img = Image.fromarray(frame)
            pil_img.thumbnail((256, 256))
            phash = str(deps.imagehash.phash(pil_img))
            duration = self._get_duration_safe(path)
            size = get_file_size_safe(path)
            return f"{phash}_{duration:.2f}_{size}"
        except Exception as e:
            logger.warning(f"视频指纹失败：{path} - {e}")
            return None

    def _get_keyframe_hash(self, path):
        if not deps.HAS_OPENCV or deps.cv2 is None or not deps.HAS_IMAGEHASH or deps.imagehash is None:
            return None
        try:
            cap = deps.cv2.VideoCapture(path)
            if not cap.isOpened():
                cap.release()
                return None
            ret, frame = cap.read()
            cap.release()
            if not ret:
                return None
            frame = resize_video_frame(frame, target_short_edge=480)
            frame = deps.cv2.cvtColor(frame, deps.cv2.COLOR_BGR2RGB)
            pil_img = Image.fromarray(frame)
            pil_img.thumbnail((256, 256))
            return str(deps.imagehash.phash(pil_img))
        except Exception as e:
            logger.warning(f"关键帧哈希失败：{path} - {e}")
            return None

    def _get_video_multi_frame(self, path):
        return self._get_key_sequence(path)

    def _get_video_fuzzy(self, path):
        if not deps.HAS_OPENCV or deps.cv2 is None or not deps.HAS_IMAGEHASH or deps.imagehash is None:
            return None
        try:
            cap = deps.cv2.VideoCapture(path)
            if not cap.isOpened():
                cap.release()
                return None
            total_frames = int(cap.get(deps.cv2.CAP_PROP_FRAME_COUNT))
            if total_frames <= 0:
                cap.release()
                return None
            mid = total_frames // 2
            cap.set(deps.cv2.CAP_PROP_POS_FRAMES, mid)
            ret, frame = cap.read()
            cap.release()
            if not ret:
                return None
            frame = resize_video_frame(frame, target_short_edge=480)
            frame = deps.cv2.cvtColor(frame, deps.cv2.COLOR_BGR2RGB)
            pil_img = Image.fromarray(frame)
            pil_img.thumbnail((256, 256))
            return str(deps.imagehash.dhash(pil_img))
        except Exception as e:
            logger.warning(f"视频模糊哈希失败：{path} - {e}")
            return None

    def _get_audio_fingerprint(self, path):
        try:
            duration = self._get_audio_duration(path)
            if duration is None:
                return None
            md5 = hashlib.md5()
            with open(path, "rb") as f:
                data = f.read(1024*1024)
                md5.update(data)
            return f"{duration:.2f}_{md5.hexdigest()}"
        except Exception as e:
            logger.warning(f"音频指纹失败：{path} - {e}")
            return None

    def _get_audio_duration(self, path):
        try:
            kwargs = {}
            if platform.system() == "Windows":
                kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
            cmd = [
                find_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", path
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=10, **kwargs)
            output = res.stdout.strip()
            if not output or output.upper() == "N/A":
                return None
            duration = float(output)
            return round(duration, 2) if duration > 0 else None
        except Exception as e:
            logger.warning(f"获取音频时长失败：{path} - {e}")
            return None

    def _get_duration_safe(self, path):
        try:
            kwargs = {}
            if platform.system() == "Windows":
                kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
            res = subprocess.run(
                [find_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                capture_output=True, text=True, timeout=FILE_ACCESS_TIMEOUT, **kwargs
            )
            if res.returncode != 0:
                return 0.0
            output = res.stdout.strip()
            if not output or output.upper() == "N/A":
                return 0.0
            return float(output)
        except subprocess.TimeoutExpired:
            logger.warning(f"获取视频时长超时：{path}")
            return 0.0
        except Exception as e:
            logger.warning(f"获取视频时长失败：{path} - {e}")
            return 0.0

    def _gpu_mid_frame(self, path):
        """GPU 硬解抽中间帧（PIL）。GPU 不可用或抽帧失败返回 None。"""
        import os
        try:
            duration = _get_video_duration(path)
            if not duration:
                return None
            tmp_path = _extract_frame(path, duration / 2, use_gpu=True)
            if not tmp_path:
                return None
            try:
                with Image.open(tmp_path) as img:
                    img.load()
                    img.thumbnail((256, 256))
                    return img.convert("RGB").copy()
            finally:
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass
        except Exception as e:
            logger.warning(f"GPU抽中间帧失败：{path} - {e}")
            return None

    def _get_video_phash(self, path):
        if not deps.HAS_IMAGEHASH or deps.imagehash is None:
            return None
        # 启用 GPU 且检测到硬解时，优先 ffmpeg 硬解抽中间帧（卸CPU压力）
        if ENABLE_GPU and GPU_INFO.get("available"):
            pil_img = self._gpu_mid_frame(path)
            if pil_img is not None:
                return str(deps.imagehash.phash(pil_img))
        # 回退 cv2 软解
        if not deps.HAS_OPENCV or deps.cv2 is None:
            return None
        try:
            cap = deps.cv2.VideoCapture(path)
            if not cap.isOpened():
                cap.release()
                return None
            total_frames = int(cap.get(deps.cv2.CAP_PROP_FRAME_COUNT))
            if total_frames <= 0:
                cap.release()
                return None
            frame_pos = total_frames // 2
            cap.set(deps.cv2.CAP_PROP_POS_FRAMES, frame_pos)
            ret, frame = cap.read()
            cap.release()
            if not ret:
                return None
            frame = resize_video_frame(frame, target_short_edge=480)
            frame = deps.cv2.cvtColor(frame, deps.cv2.COLOR_BGR2RGB)
            pil_img = Image.fromarray(frame)
            pil_img.thumbnail((256, 256))
            return str(deps.imagehash.phash(pil_img))
        except Exception as e:
            logger.warning(f"计算视频pHASH失败：{path} - {e}")
            return None

    def _sample_video_frames(self, path, fractions=(0.1, 0.5, 0.9), short_edge=480):
        """按比例抽帧，返回 PIL 图像列表（读不到的帧直接跳过）。"""
        if not deps.HAS_OPENCV or deps.cv2 is None:
            return []
        cap = None
        frames = []
        try:
            cap = deps.cv2.VideoCapture(path)
            if not cap.isOpened():
                return []
            total = int(cap.get(deps.cv2.CAP_PROP_FRAME_COUNT))
            if total <= 0:
                # 部分容器（个别 MKV/TS 流）拿不到总帧数：退回顺序读首帧
                ok, frame = cap.read()
                if not ok or frame is None:
                    return []
                frames.append(self._frame_to_pil(frame, short_edge))
                return frames
            for frac in fractions:
                pos = max(0, min(total - 1, int(total * frac)))
                cap.set(deps.cv2.CAP_PROP_POS_FRAMES, pos)
                ok, frame = cap.read()
                if not ok or frame is None:
                    continue
                frames.append(self._frame_to_pil(frame, short_edge))
        except Exception as e:
            logger.warning(f"视频抽帧失败：{path} - {e}")
        finally:
            if cap is not None:
                cap.release()
        return frames

    @staticmethod
    def _frame_to_pil(frame, short_edge=480):
        """BGR 帧 → 缩略 PIL 图（抽帧与单帧回退共用）。"""
        frame = resize_video_frame(frame, target_short_edge=short_edge)
        frame = deps.cv2.cvtColor(frame, deps.cv2.COLOR_BGR2RGB)
        pil = Image.fromarray(frame)
        pil.thumbnail((256, 256))
        return pil.convert("RGB").copy()

    def _get_video_phash_vector(self, path):
        """视频多帧 pHash 向量：10%/50%/90% 三帧 × 64bit = 192 维。

        单帧 pHash 容易被片头/黑场带偏；三帧拼起来再聚类，
        同片不同剪/转码的样本距离也稳定。
        """
        if not deps.HAS_IMAGEHASH or deps.imagehash is None:
            return None
        frames = self._sample_video_frames(path)
        if not frames:
            return None
        import numpy as np
        vecs = [deps.imagehash.phash(f).hash.flatten().astype(float) for f in frames]
        while len(vecs) < 3:          # 抽帧不足时复制最后一帧，保证维度一致
            vecs.append(vecs[-1].copy())
        return np.concatenate(vecs[:3])

    def _get_video_features(self, path, feature_type='mobilenet'):
        """视频深度特征：取中间帧，复用与图片相同的模型（单帧语义）。"""
        frames = self._sample_video_frames(path, (0.5,))
        if not frames:
            return None
        return self._get_image_features(path, feature_type, pil_image=frames[0])

    def _get_video_fixed_interval(self, path):
        if not deps.HAS_OPENCV or deps.cv2 is None or not deps.HAS_IMAGEHASH or deps.imagehash is None:
            return None
        try:
            cap = deps.cv2.VideoCapture(path)
            if not cap.isOpened():
                cap.release()
                return None
            total_frames = int(cap.get(deps.cv2.CAP_PROP_FRAME_COUNT))
            if total_frames <= 0:
                cap.release()
                return None
            interval = max(1, total_frames // 10)
            hashes = []
            for i in range(0, total_frames, interval):
                cap.set(deps.cv2.CAP_PROP_POS_FRAMES, i)
                ret, frame = cap.read()
                if ret:
                    frame = resize_video_frame(frame, target_short_edge=480)
                    frame = deps.cv2.cvtColor(frame, deps.cv2.COLOR_BGR2RGB)
                    pil_img = Image.fromarray(frame)
                    pil_img.thumbnail((256, 256))
                    hashes.append(str(deps.imagehash.phash(pil_img)))
                if len(hashes) >= 10:
                    break
            cap.release()
            return "-".join(hashes)
        except Exception as e:
            logger.warning(f"固定间隔帧哈希失败：{path} - {e}")
            return None

    def _get_video_triple_diff(self, path):
        if not deps.HAS_OPENCV or deps.cv2 is None or not deps.HAS_IMAGEHASH or deps.imagehash is None:
            return None
        try:
            cap = deps.cv2.VideoCapture(path)
            total_frames = int(cap.get(deps.cv2.CAP_PROP_FRAME_COUNT))
            if total_frames < 3:
                cap.release()
                return None
            mid = total_frames // 2
            frames = []
            for offset in [-1, 0, 1]:
                pos = max(0, min(total_frames-1, mid+offset))
                cap.set(deps.cv2.CAP_PROP_POS_FRAMES, pos)
                ret, frame = cap.read()
                if ret:
                    frame = resize_video_frame(frame, target_short_edge=480)
                    frame = deps.cv2.cvtColor(frame, deps.cv2.COLOR_BGR2GRAY)
                    frames.append(frame)
            cap.release()
            if len(frames) < 3:
                return None
            diff1 = deps.cv2.absdiff(frames[1], frames[0])
            diff2 = deps.cv2.absdiff(frames[2], frames[1])
            pil1 = Image.fromarray(diff1)
            pil2 = Image.fromarray(diff2)
            h1 = str(deps.imagehash.dhash(pil1))
            h2 = str(deps.imagehash.dhash(pil2))
            return f"{h1}-{h2}"
        except Exception as e:
            logger.warning(f"三帧差法哈希失败：{path} - {e}")
            return None

    def _get_video_audio_fp(self, path):
        if not deps.HAS_AUDIO_FP or deps.acoustid is None:
            return None
        try:
            duration, fp = deps.acoustid.fingerprint_file(path)
            return fp
        except Exception as e:
            logger.warning(f"音频指纹失败：{path} - {e}")
            return None

    def _get_video_signature(self, path):
        return self._get_video_fixed_interval(path)

    def _get_video_farneback_flow(self, path):
        """提取视频的 Farneback 光流运动特征（返回归一化 list，原样移植）"""
        if not deps.HAS_OPENCV or deps.cv2 is None:
            return None
        try:
            import numpy as np
            cap = deps.cv2.VideoCapture(path)
            if not cap.isOpened():
                cap.release()
                return None

            total_frames = int(cap.get(deps.cv2.CAP_PROP_FRAME_COUNT))
            if total_frames < 2:
                cap.release()
                return None

            frame_positions = [int(total_frames * 0.25), int(total_frames * 0.5), int(total_frames * 0.75)]
            flow_features = []

            for pos in frame_positions:
                cap.set(deps.cv2.CAP_PROP_POS_FRAMES, pos)
                ret, frame1 = cap.read()
                if not ret:
                    continue

                cap.set(deps.cv2.CAP_PROP_POS_FRAMES, pos + 1)
                ret, frame2 = cap.read()
                if not ret:
                    continue

                frame1 = resize_video_frame(frame1, target_short_edge=480)
                frame2 = resize_video_frame(frame2, target_short_edge=480)

                gray1 = deps.cv2.cvtColor(frame1, deps.cv2.COLOR_BGR2GRAY)
                gray2 = deps.cv2.cvtColor(frame2, deps.cv2.COLOR_BGR2GRAY)

                gray1 = deps.cv2.resize(gray1, (64, 64))
                gray2 = deps.cv2.resize(gray2, (64, 64))

                flow = deps.cv2.calcOpticalFlowFarneback(gray1, gray2, None, 0.5, 3, 15, 3, 5, 1.2, 0)

                magnitude, angle = deps.cv2.cartToPolar(flow[..., 0], flow[..., 1])
                mean_magnitude = magnitude.mean()
                std_magnitude = magnitude.std()
                mean_angle = angle.mean()
                std_angle = angle.std()

                hist_magnitude, _ = np.histogram(magnitude.flatten(), bins=4, range=(0, 10))
                hist_magnitude = hist_magnitude / hist_magnitude.sum() if hist_magnitude.sum() > 0 else hist_magnitude
                hist_angle, _ = np.histogram(angle.flatten(), bins=4, range=(0, 2*np.pi))
                hist_angle = hist_angle / hist_angle.sum() if hist_angle.sum() > 0 else hist_angle

                features = [mean_magnitude, std_magnitude, mean_angle, std_angle]
                features.extend(hist_magnitude.tolist())
                features.extend(hist_angle.tolist())
                flow_features.extend(features)

            cap.release()

            if not flow_features:
                return None

            flow_features = np.array(flow_features)
            if flow_features.std() > 0:
                flow_features = (flow_features - flow_features.mean()) / flow_features.std()

            return flow_features.tolist()
        except Exception as e:
            logger.warning(f"Farneback 光流特征失败：{path} - {e}")
            return None

    def _get_audio_mfcc(self, path):
        """提取音频的 MFCC 特征（返回归一化 list，原样移植）"""
        try:
            import numpy as np
            import tempfile
            import os

            with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as tmp_file:
                tmp_path = tmp_file.name

            try:
                kwargs = {}
                if platform.system() == "Windows":
                    kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW

                cmd = [
                    find_tool("ffmpeg"), "-y", "-i", path,
                    "-vn", "-acodec", "pcm_s16le",
                    "-ar", "16000", "-ac", "1",
                    tmp_path
                ]

                result = subprocess.run(cmd, capture_output=True, timeout=30, **kwargs)
                if result.returncode != 0:
                    return None

                import wave
                with wave.open(tmp_path, 'rb') as wav_file:
                    n_frames = wav_file.getnframes()
                    audio_data = np.frombuffer(wav_file.readframes(n_frames), dtype=np.int16)

                if len(audio_data) < 16000:  # 少于1秒
                    return None

                pre_emphasis = 0.97
                emphasized_signal = np.append(audio_data[0], audio_data[1:] - pre_emphasis * audio_data[:-1])

                frame_size = 512
                hop_size = 256
                frames = []
                for i in range(0, len(emphasized_signal) - frame_size, hop_size):
                    frame = emphasized_signal[i:i + frame_size]
                    frame = frame * np.hamming(frame_size)
                    frames.append(frame)

                if not frames:
                    return None

                frames = np.array(frames)

                mag_frames = np.abs(np.fft.rfft(frames, axis=1))
                pow_frames = ((1.0 / frame_size) * ((mag_frames) ** 2))

                n_mfcc = 13
                n_mels = 26
                n_fft = pow_frames.shape[1]

                mel_min = 0
                mel_max = 2595 * np.log10(1 + 8000 / 700)
                mel_points = np.linspace(mel_min, mel_max, n_mels + 2)
                freq_points = 700 * (10 ** (mel_points / 2595) - 1)

                bins = np.floor((n_fft) * freq_points / 8000).astype(int)

                fbank = np.zeros((n_mels, n_fft))
                for m in range(1, n_mels + 1):
                    f_m_minus = bins[m - 1]
                    f_m = bins[m]
                    f_m_plus = bins[m + 1]

                    for k in range(f_m_minus, f_m):
                        fbank[m - 1, k] = (k - bins[m - 1]) / (bins[m] - bins[m - 1])
                    for k in range(f_m, f_m_plus):
                        fbank[m - 1, k] = (bins[m + 1] - k) / (bins[m + 1] - bins[m])

                filter_banks = np.dot(pow_frames, fbank.T)
                filter_banks = np.where(filter_banks == 0, np.finfo(float).eps, filter_banks)
                filter_banks = np.log(filter_banks)

                from scipy.fftpack import dct
                mfcc = dct(filter_banks, type=2, axis=1, norm='ortho')[:, :n_mfcc]

                mfcc_mean = np.mean(mfcc, axis=0)
                mfcc_std = np.std(mfcc, axis=0)

                features = np.concatenate([mfcc_mean, mfcc_std])

                if features.std() > 0:
                    features = (features - features.mean()) / features.std()

                return features.tolist()

            finally:
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass

        except Exception as e:
            logger.warning(f"MFCC 音频特征失败：{path} - {e}")
            return None

    def _load_clip_model(self):
        """惰性加载 CLIP 模型"""
        if self._clip_model is None and deps.HAS_CLIP:
            try:
                logger.info("正在加载 CLIP 模型...")
                model_name = "openai/clip-vit-base-patch32"
                self._clip_model = deps.CLIPModel.from_pretrained(model_name)
                self._clip_processor = deps.CLIPProcessor.from_pretrained(model_name)
                self._clip_model.eval()
                logger.info("CLIP 模型加载成功")
            except Exception as e:
                logger.error(f"加载 CLIP 模型失败: {e}")
                self._clip_model = None
                self._clip_processor = None
        return self._clip_model, self._clip_processor

    def _get_clip_image_features(self, path):
        """提取图像的 CLIP 特征（返回归一化 list，原样移植）"""
        if not deps.HAS_CLIP:
            return None
        try:
            import numpy as np
            model, processor = self._load_clip_model()
            if model is None or processor is None:
                return None

            image = Image.open(path).convert('RGB')
            inputs = processor(images=image, return_tensors="pt")

            with deps.torch.no_grad():
                image_features = model.get_image_features(**inputs)

            features = image_features.cpu().numpy().flatten()

            norm = np.linalg.norm(features)
            if norm > 0:
                features = features / norm

            return features.tolist()
        except Exception as e:
            logger.warning(f"CLIP 图像特征失败：{path} - {e}")
            return None

    def _get_clip_video_features(self, path):
        """提取视频的 CLIP 特征（关键帧融合，返回归一化 list，原样移植）"""
        if not deps.HAS_CLIP or not deps.HAS_OPENCV or deps.cv2 is None:
            return None
        try:
            import numpy as np
            model, processor = self._load_clip_model()
            if model is None or processor is None:
                return None

            cap = deps.cv2.VideoCapture(path)
            if not cap.isOpened():
                cap.release()
                return None

            total_frames = int(cap.get(deps.cv2.CAP_PROP_FRAME_COUNT))
            if total_frames <= 0:
                cap.release()
                return None

            frame_positions = [0, total_frames // 2, total_frames - 1]
            all_features = []

            for pos in frame_positions:
                cap.set(deps.cv2.CAP_PROP_POS_FRAMES, pos)
                ret, frame = cap.read()
                if not ret:
                    continue

                frame = resize_video_frame(frame, target_short_edge=720)
                frame_rgb = deps.cv2.cvtColor(frame, deps.cv2.COLOR_BGR2RGB)
                image = Image.fromarray(frame_rgb)

                inputs = processor(images=image, return_tensors="pt")

                with deps.torch.no_grad():
                    image_features = model.get_image_features(**inputs)

                features = image_features.cpu().numpy().flatten()
                all_features.append(features)

            cap.release()

            if not all_features:
                return None

            fused_features = np.mean(all_features, axis=0)

            norm = np.linalg.norm(fused_features)
            if norm > 0:
                fused_features = fused_features / norm

            return fused_features.tolist()
        except Exception as e:
            logger.warning(f"CLIP 视频特征失败：{path} - {e}")
            return None

    def _get_av_fusion(self, path):
        """音视频融合特征 - 结合音频时长和视频中间帧pHASH"""
        try:
            audio_key = self._get_audio_duration(path)
            video_key = self._get_video_phash(path)
            if audio_key is not None and video_key is not None:
                return (audio_key, video_key)
            return None
        except Exception as e:
            logger.warning(f"音视频融合特征失败：{path} - {e}")
            return None

    # ------------------------------------------------------------ 查重 key

    def _get_file_key(self, path, mode):
        """按模式计算文件的查重 key（带 feature_cache 缓存与 LRU 淘汰）"""
        with self.lock:
            if path in self.feature_cache and mode in self.feature_cache[path]:
                return self.feature_cache[path][mode]
        try:
            if not os.path.exists(path) or os.path.isdir(path):
                return None

            ext = os.path.splitext(path)[1].lower()

            if mode == "image_size":
                key = get_file_size_safe(path)
            elif mode == "image_md5":
                key = self._get_md5(path)
            elif mode == "image_hash":
                key = self._get_image_hash(path)
            elif mode == "image_phash":
                key = self._get_image_phash(path)
            elif mode == "image_dhash":
                key = self._get_image_dhash(path)
            elif mode == "image_hist":
                key = self._get_image_hist(path)
            elif mode == "image_ssim":
                key = self._get_image_ssim(path)
            elif mode == "image_orb":
                key = self._get_image_orb(path)
            elif mode == "image_sift":
                key = self._get_image_sift(path)
            elif mode == "image_deep":
                key = self._get_image_deep(path)
            elif mode == "video_size":
                key = get_file_size_safe(path)
            elif mode == "video_md5":
                key = self._get_md5(path)
            elif mode == "only_time":
                key = round(self._get_duration_safe(path), 2)
            elif mode == "size+time":
                key = (get_file_size_safe(path), round(self._get_duration_safe(path), 2))
            elif mode == "total_frames":
                key = self._get_total_frames(path)
            elif mode == "four_tuple":
                key = self._get_four_tuple(path)
            elif mode == "key_sequence":
                key = self._get_key_sequence(path)
            elif mode == "video_fingerprint":
                key = self._get_video_fingerprint(path)
            elif mode == "keyframe":
                key = self._get_keyframe_hash(path)
            elif mode == "video_multi_frame":
                key = self._get_video_multi_frame(path)
            elif mode == "video_fuzzy":
                key = self._get_video_fuzzy(path)
            elif mode == "audio_fingerprint":
                key = self._get_audio_fingerprint(path)
            elif mode == "audio_time":
                key = self._get_audio_duration(path)
            elif mode == "av_fusion":
                key = self._get_av_fusion(path)
            elif mode == "video_phash":
                key = self._get_video_phash(path)
            elif mode == "video_fixed_interval":
                key = self._get_video_fixed_interval(path)
            elif mode == "video_triple_diff":
                key = self._get_video_triple_diff(path)
            elif mode == "video_audio_fp":
                key = self._get_video_audio_fp(path)
            elif mode == "video_signature":
                key = self._get_video_signature(path)
            else:
                key = get_file_size_safe(path)

            with self.lock:
                if key is not None:
                    if path not in self.feature_cache:
                        self.feature_cache[path] = {}
                    self.feature_cache[path][mode] = key
                    while len(self.feature_cache) > self.feature_cache_max:
                        self.feature_cache.popitem(last=False)
            return key
        except Exception as e:
            logger.error(f"计算文件key异常：{path} - {e}", exc_info=True)
            return None

    # ------------------------------------------------------- 失败原因诊断
    # 这些模式的 key 由视频分析分支产生，但不带 video_ 前缀
    _VIDEO_ONLY_MODES = {
        "only_time", "size+time", "total_frames", "four_tuple", "key_sequence",
        "keyframe", "video_multi_frame", "av_fusion", "video_triple_diff",
        "video_audio_fp", "video_signature",
    }

    @classmethod
    def _mode_kind(cls, mode):
        """查重模式 → 媒体类型（决定"格式不支持"该报图片还是视频）。"""
        if mode.startswith("image_"):
            return "image"
        if mode.startswith("video_") or mode in cls._VIDEO_ONLY_MODES:
            return "video"
        if mode in ("audio_time", "audio_fingerprint"):
            return "audio"
        return "other"

    @staticmethod
    def _can_decode_image(path):
        """能否解码：只做结构校验，不完整解码，失败路径才调用。"""
        try:
            with Image.open(path) as im:
                im.verify()
            return True
        except Exception:
            return False

    @staticmethod
    def _can_decode_video(path):
        """能否解码视频首帧。None 表示本机没有可用的视频解码栈。"""
        if not deps.HAS_OPENCV or deps.cv2 is None:
            return None
        cap = None
        try:
            cap = deps.cv2.VideoCapture(path)
            if not cap.isOpened():
                return False
            ok, _frame = cap.read()
            return bool(ok)
        except Exception:
            return False
        finally:
            if cap is not None:
                cap.release()

    def explain_failure(self, path, mode):
        """_get_file_key 返回空时给出可定位的具体原因（仅失败路径调用）。"""
        if not os.path.isfile(path):
            return "文件已不存在：扫描期间被移动、改名或删除"
        ext = os.path.splitext(path)[1].lower() or "（无扩展名）"
        kind = self._mode_kind(mode)

        if kind == "image":
            if ext not in IMAGE_EXTS:
                return f"格式不支持：{ext} 不是图片格式（当前为图片查重模式）"
            if ext == ".svg":
                return "格式受限：SVG 是矢量图，当前模式无法直接取位图特征"
            if mode == "image_deep" and not deps.HAS_TF:
                return "缺少依赖：深度特征需要 TensorFlow 扩展（未安装或未加载）"
            if not self._can_decode_image(path):
                return ("解码失败：图片已损坏，或缺少该格式的解码插件"
                        "（如 HEIC/AVIF 需要额外解码支持）")
            return "特征为空：图片可正常解码，但该模式没有提取到有效特征"

        if kind == "video":
            if ext not in VIDEO_EXTS:
                return f"格式不支持：{ext} 不是视频格式（当前为视频查重模式）"
            if not deps.HAS_OPENCV and not _tool_available("ffmpeg"):
                return "缺少依赖：视频分析需要 OpenCV 或 ffmpeg"
            if mode in ("only_time", "size+time", "four_tuple") and not _tool_available("ffprobe"):
                return "缺少依赖：该模式读取时长/宽高/帧率需要 ffprobe"
            ok = self._can_decode_video(path)
            if ok is False:
                return "解码失败：视频已损坏、加密，或编码格式不受支持"
            if ok is None:
                return "缺少依赖：本机没有可用的视频解码栈（OpenCV）"
            return "特征为空：视频可解码，但该模式未取到有效帧或参数（检查 ffprobe）"

        if kind == "audio":
            if mode == "audio_fingerprint" and not deps.HAS_AUDIO_FP:
                return "缺少依赖：音频指纹需要 acoustid 与 fpcalc"
            if not _tool_available("ffprobe"):
                return "缺少依赖：音频分析需要 ffprobe"
            return "解码失败：音频已损坏，或编码格式不受支持"

        return "未知原因：特征提取返回空值"

    # ------------------------------------------------------------- 相似度

    def _calculate_similarity(self, base_path, compare_path):
        """计算两个文件的相似度（0-100%）+ LRU 缓存"""
        key = (base_path, compare_path) if base_path <= compare_path else (compare_path, base_path)
        cache = getattr(self, '_similarity_cache', None)
        if cache is None:
            cache = self._similarity_cache = OrderedDict()
        hit = cache.get(key)
        if hit is not None:
            return hit
        val = self._calculate_similarity_uncached(base_path, compare_path)
        cache[key] = val
        while len(cache) > 3000:
            cache.popitem(last=False)
        return val

    def _calculate_similarity_uncached(self, base_path, compare_path):
        """计算两个文件的相似度（0-100%）"""
        try:
            base_ext = os.path.splitext(base_path)[1].lower()
            compare_ext = os.path.splitext(compare_path)[1].lower()

            # 确保文件类型相同
            if (base_ext in IMAGE_EXTS and compare_ext not in IMAGE_EXTS) or \
               (base_ext in VIDEO_EXTS and compare_ext not in VIDEO_EXTS):
                return 0

            # 首先比较文件大小
            base_size = get_file_size_safe(base_path)
            compare_size = get_file_size_safe(compare_path)
            if base_size != compare_size:
                return 0

            # 对于图片文件，使用AHash快速比较
            if base_ext in IMAGE_EXTS:
                base_ahash = calculate_ahash(base_path)
                compare_ahash = calculate_ahash(compare_path)
                if base_ahash and compare_ahash:
                    if base_ahash == compare_ahash:
                        return 100
                    else:
                        return 0

            # 对于视频文件，使用文件大小和时长作为快速判断
            if base_ext in VIDEO_EXTS:
                base_duration = self._get_duration_safe(base_path)
                compare_duration = self._get_duration_safe(compare_path)
                if base_duration is not None and compare_duration is not None:
                    if abs(base_duration - compare_duration) > 1:
                        return 0

            # 对于其他情况，使用MD5哈希值
            base_hash = self._get_md5(base_path)
            compare_hash = self._get_md5(compare_path)

            # MD5模式：相同则100%，不同则0%
            if base_hash == compare_hash:
                return 100
            else:
                return 0
        except Exception as e:
            logger.error(f"计算相似度异常：{base_path} vs {compare_path} - {e}", exc_info=True)
            return 0
