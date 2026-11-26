# -*- coding: utf-8 -*-
"""智能聚类核心（从 44.py SmartClusterWindow 移植，去除 tkinter 依赖）。

ClusterEngine 负责：
- 特征提取（phash 向量 / mobilenet / resnet50 / vgg16），带缓存；
- DBSCAN / Agglomerative 聚类；
- 基于 K-distance 图的参数推荐。
"""
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from core import deps
from core.fileutils import VIDEO_EXTS

logger = logging.getLogger("dupfinder")


class ClusterCancelled(Exception):
    """特征提取被取消（UI 停止按钮触发）。core 层抛出，UI 线程捕获。"""


class ClusterEngine:
    """聚类引擎（线程安全：特征缓存由内部锁保护）。"""

    def __init__(self, extractor, max_workers=8):
        self.extractor = extractor
        self.max_workers = max_workers
        self.cache = {}
        self._cache_lock = threading.Lock()

    def extract_feature(self, path, feature_type):
        cache_key = (path, feature_type)
        with self._cache_lock:
            if cache_key in self.cache:
                return self.cache[cache_key]
        is_video = os.path.splitext(path)[1].lower() in VIDEO_EXTS
        if is_video:
            # 视频：pHash 用三帧拼接向量；深度特征取中间帧复用图片模型
            if feature_type == 'phash':
                feat = self.extractor._get_video_phash_vector(path)
            else:
                feat = self.extractor._get_video_features(path, feature_type)
        elif feature_type == 'phash':
            feat = self.extractor._get_image_phash_vector(path)
        else:
            feat = self.extractor._get_image_features(path, feature_type)
        with self._cache_lock:
            self.cache[cache_key] = feat
        return feat

    def extract_features(self, image_paths, feature_type='phash', progress_cb=None,
                         cancel_event=None):
        """并行提取特征，返回 (features: list, valid_paths: list)。

        cancel_event（threading.Event）置位时立即取消剩余排队任务并抛 ClusterCancelled：
        否则 with ThreadPoolExecutor 退出时 shutdown(wait=True) 仍等全部已提交任务完成，
        取消会长时间卡死（排队数百任务时尤为明显）。
        """
        import numpy as np
        features = []
        valid_paths = []
        total = len(image_paths)

        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            future_to_path = {}
            for path in image_paths:
                future = executor.submit(self.extract_feature, path, feature_type)
                future_to_path[future] = path

            processed = 0
            try:
                for future in as_completed(future_to_path):
                    if cancel_event is not None and cancel_event.is_set():
                        for f in future_to_path:
                            f.cancel()
                        raise ClusterCancelled()
                    path = future_to_path[future]
                    try:
                        feat = future.result()
                        if feat is not None:
                            if isinstance(feat, np.ndarray):
                                feat = feat.tolist()
                            features.append(feat)
                            valid_paths.append(path)
                    except Exception as e:
                        logger.warning(f"特征提取失败 {path}: {e}")
                    processed += 1
                    if progress_cb is not None:
                        progress_cb(int(processed * 100 / total) if total else 100)
            except ClusterCancelled:
                # 取消后 with 退出时只等运行中的 ≤max_workers 个任务，不再等排队任务
                for f in future_to_path:
                    f.cancel()
                raise

        return features, valid_paths

    def run(self, image_paths, feature_type='phash', algorithm='DBSCAN',
            eps=0.5, min_samples=2, linkage='average', progress_cb=None,
            cancel_event=None):
        """执行聚类。

        Returns:
            (sorted_clusters, noise_count, total_valid, features)
            - sorted_clusters: [(label, [paths...]), ...] 按组大小降序
            - features: 原始特征数组（供参数推荐复用）
        """
        import numpy as np
        features, valid_paths = self.extract_features(
            image_paths, feature_type, progress_cb, cancel_event)

        if len(features) < 2:
            return None, 0, len(valid_paths), np.array(features) if features else None

        features_arr = np.array(features)
        X = features_arr.copy()
        X = deps.StandardScaler().fit_transform(X)

        if algorithm == 'DBSCAN':
            clustering = deps.DBSCAN(eps=eps, min_samples=min_samples, metric='cosine').fit(X)
            labels = clustering.labels_
        else:
            clustering = deps.AgglomerativeClustering(n_clusters=None, distance_threshold=eps,
                                                      metric='cosine', linkage=linkage).fit(X)
            labels = clustering.labels_

        clusters = {}
        noise_count = 0
        for idx, label in enumerate(labels):
            if label == -1:
                noise_count += 1
                continue
            if label not in clusters:
                clusters[label] = []
            clusters[label].append(valid_paths[idx])

        sorted_items = sorted(clusters.items(), key=lambda x: len(x[1]), reverse=True)
        return sorted_items, noise_count, len(valid_paths), features_arr

    def recommend_params(self, features):
        """基于 K-distance 图推荐 eps / min_samples。

        Returns:
            (eps_recommend, min_samples_recommend, avg_distance)
            或 None（特征不足）
        """
        import numpy as np
        if features is None or len(features) < 2:
            return None

        if len(features) > 1000:
            indices = np.random.choice(len(features), 1000, replace=False)
            features = features[indices]

        from sklearn.metrics.pairwise import cosine_distances
        from sklearn.neighbors import NearestNeighbors

        dists = cosine_distances(features)
        triu_indices = np.triu_indices_from(dists, k=1)
        pairwise_dists = dists[triu_indices]

        nbrs = NearestNeighbors(n_neighbors=min(5, len(features) - 1), metric='cosine').fit(features)
        distances, _ = nbrs.kneighbors(features)
        k_distances = np.sort(distances[:, -1])
        eps_recommend = np.percentile(k_distances, 90)
        eps_recommend = max(0.1, min(2.0, eps_recommend))

        min_samples_recommend = max(2, min(10, int(len(features) / 50)))

        return round(eps_recommend, 3), min_samples_recommend, float(np.mean(pairwise_dists))
