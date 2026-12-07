# -*- coding: utf-8 -*-
"""扫描核心（从 44.py _scan_worker / _process_single_file 移植，去除 tkinter 依赖）。

ScanWorker 通过 callbacks 报告进度，UI 层（QThread）负责把回调桥接到信号。
停止/暂停用 threading.Event，扫描中即时生效。
"""
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from core import config
from core.cache_db import init_cache_db, get_all_cache_entries, get_cache_connection
from core.fileutils import (
    IMAGE_EXTS, VIDEO_EXTS, SKIP_DIRS, SKIP_PATHS,
    EXTERNAL_DRIVE_THREADS, UI_UPDATE_INTERVAL,
    get_file_size_safe, shorten_path,
)
from core.hashing import calculate_ahash
from core.models import ScanResult

logger = logging.getLogger("dupfinder")

_cfg = config.load()

VIDEO_MODES = ("only_time", "size+time", "total_frames", "four_tuple",
               "key_sequence", "video_fingerprint", "keyframe",
               "video_multi_frame", "video_fuzzy", "audio_fingerprint",
               "audio_time", "av_fusion", "video_phash", "video_size",
               "video_md5", "video_fixed_interval", "video_triple_diff",
               "video_audio_fp", "video_signature")
IMAGE_MODES = ("image_hash", "image_phash", "image_size", "image_md5",
               "image_dhash", "image_hist", "image_ssim", "image_orb",
               "image_sift", "image_deep")
SIZE_FILTER_MODES = ("image_hash", "image_phash", "image_md5", "image_dhash",
                     "image_hist", "image_orb", "image_sift", "image_deep",
                     "video_md5")

DEFAULT_AHASH_THREADS = 8
BATCH_SIZE = 200


def _under_any(path, prefixes):
    """path 是否位于 prefixes 里某个目录之下（按目录边界匹配，不误伤同前缀目录）。

    C:\\Windows          → 跳过 C:\\Windows、C:\\Windows\\System32
    C:\\Windows          → 不跳过 C:\\Windows.old、C:\\Windows10备份
    """
    p = os.path.normcase(os.path.normpath(path))
    for raw in prefixes:
        base = os.path.normcase(os.path.normpath(raw)).rstrip("\\")
        if p == base or p.startswith(base + "\\"):
            return True
    return False


class ScanCallbacks:
    """扫描进度回调集合（全部可选，UI 层按需接线）。"""

    def __init__(self, on_file=None, on_status=None, on_folder=None, on_progress=None):
        self.on_file = on_file          # on_file(folder_short, file_short)
        self.on_status = on_status      # on_status(text)
        self.on_folder = on_folder      # on_folder(folder_short)
        self.on_progress = on_progress  # on_progress(processed, total)


class ScanWorker:
    """一次扫描的执行单元（线程外调用 run()）。"""

    def __init__(self, extractor, settings, callbacks=None):
        self.extractor = extractor
        self.settings = settings
        self.callbacks = callbacks if callbacks is not None else ScanCallbacks()

        self.stop_event = threading.Event()
        self.pause_event = threading.Event()

        self.duplicates = {}
        self.unreadable_files = []
        self.unreadable_details = {}     # path → 失败原因
        self.total_files = 0
        self.processed_files = 0
        self.start_time = 0.0
        self._last_file_ui_update = 0.0
        self._last_progress_emit = 0.0
        # 增量缓存写缓冲：攒批后单事务写入，避免每文件开连接导致的 "database is locked" 与巨大开销
        self._cache_buffer = []          # [(path, size, mtime, key, feature_id), ...]
        self._cache_buffer_lock = threading.Lock()
        self._cache_buffer_flush_at = 500

    # ------------------------------------------------------------- 控制

    def stop(self):
        self.stop_event.set()

    def pause(self):
        self.pause_event.set()

    def resume(self):
        self.pause_event.clear()

    @property
    def is_paused(self):
        return self.pause_event.is_set()

    # ------------------------------------------------------------- 扫描

    def _emit(self, name, *args):
        cb = getattr(self.callbacks, name, None)
        if cb is not None:
            try:
                cb(*args)
            except Exception:
                logger.exception(f"扫描回调 {name} 异常")

    def _scan_dir_iterative(self, root_path):
        """迭代式目录遍历（避免递归深度限制），带停止检查与排除规则。"""
        s = self.settings
        stack = [root_path]
        while stack:
            if self.stop_event.is_set():
                return
            current_path = stack.pop()
            try:
                for entry in os.scandir(current_path):
                    if self.stop_event.is_set():
                        return
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name in SKIP_DIRS or entry.name.startswith('.') or entry.name in s.exclude_dirs:
                            continue
                        full_path = entry.path
                        # 前缀匹配必须带上路径分隔符，否则 C:\Windows.old、C:\Windows10备份
                        # 这类目录也会被当成 C:\Windows 一起跳过（找不回的"扫不到"）
                        if _under_any(full_path, SKIP_PATHS):
                            continue
                        stack.append(entry.path)
                    elif entry.is_file():
                        file_name = entry.name
                        if s.exclude_hidden and file_name.startswith('.'):
                            self.filtered_files += 1  # 隐藏文件被排除
                            continue
                        ext = os.path.splitext(file_name)[1].lower()
                        if ext in s.exclude_extensions:
                            self.filtered_files += 1  # 排除扩展名
                            continue
                        try:
                            st = entry.stat(follow_symlinks=False)
                            file_size = st.st_size
                            file_mtime = int(st.st_mtime)
                        except Exception:
                            file_size = None
                        if file_size is None:
                            # stat 失败时跳过该文件，避免后续未绑定变量 NameError
                            self.filtered_files += 1  # 无法 stat（损坏/权限）计入过滤
                            continue
                        if s.exclude_min_size > 0 and file_size < s.exclude_min_size:
                            self.filtered_files += 1  # 小于最小大小被过滤
                            continue
                        if s.exclude_max_size > 0 and file_size > s.exclude_max_size:
                            self.filtered_files += 1  # 大于最大大小被过滤
                            continue
                        # 一次 stat 带出 size+mtime，后续预过滤/缓存命中/缓存写入不再重复 os.stat
                        yield entry.path, file_size, file_mtime
            except PermissionError:
                logger.warning(f"无权限访问目录：{current_path}")
            except OSError as e:
                logger.warning(f"访问目录失败：{current_path} - {e}")

    def _collect_files(self):
        """收集符合当前模式的候选文件列表。"""
        s = self.settings
        all_files = []
        file_count = 0

        self._emit("on_status", f"🧵 扫描文件中...")

        for folder in s.folders:
            try:
                # 规范化根路径：QFileDialog 返回正斜杠，os.scandir 拼接后产生
                # 混合分隔符路径（如 C:/新建文件夹\01-T先生1-2），会破坏后续
                # Shell 回收站 API（SHCreateItemFromParsingName 报 E_INVALIDARG）。
                # 统一转成 Windows 规范反斜杠，保证所有下游路径形态一致。
                root = os.path.normpath(folder)
                for path, file_size, file_mtime in self._scan_dir_iterative(root):
                    if self.stop_event.is_set():
                        return all_files
                    try:
                        # 不再逐个 os.access(path, R_OK)：Windows 上它对 ACL 判断不准，
                        # 且每文件多一次 syscall；真正读取失败会在处理阶段抛 PermissionError
                        ext = os.path.splitext(path)[1].lower()
                        if s.mode in VIDEO_MODES and ext in VIDEO_EXTS:
                            all_files.append((path, file_size, file_mtime))
                            file_count += 1
                        elif s.mode in IMAGE_MODES and ext in IMAGE_EXTS:
                            all_files.append((path, file_size, file_mtime))
                            file_count += 1
                        else:
                            self.filtered_files += 1  # 类型不匹配（非目标扩展名）

                        # 每收集100个文件更新一次状态
                        if file_count % 100 == 0:
                            self._emit("on_status", f"🧵 扫描文件中... {file_count}个文件")
                    except Exception as e:
                        logger.warning(f"筛选文件失败：{path} - {e}")
                        continue
            except Exception as e:
                logger.error(f"遍历文件夹失败：{folder} - {e}", exc_info=True)
                continue

        self._emit("on_status", f"🧵 收集完成 {len(all_files)}个文件")
        return all_files

    def _size_prefilter(self, all_files):
        """按文件大小预过滤：只保留存在同尺寸文件的候选。

        all_files 元素为收集阶段的 (path, size, mtime) 元组，直接用其中 size，
        不再重复 os.path.getsize。
        """
        size_map = {}
        for item in all_files:
            try:
                size = item[1]
                size_map.setdefault(size, []).append(item)
            except Exception:
                pass

        filtered = []
        total = len(all_files)
        processed = 0
        last_emit = 0.0
        self._emit("on_status", f"📊 大小预筛选中 0/{total}")
        for size, files in size_map.items():
            if len(files) > 1:
                filtered.extend(files)
            processed += len(files)
            now = time.time()
            if now - last_emit >= UI_UPDATE_INTERVAL:
                last_emit = now
                self._emit("on_status", f"📊 大小预筛选中 {processed}/{total}")
        skipped = len(all_files) - len(filtered)
        if skipped > 0:
            logger.info(f"预过滤：跳过 {skipped} 个唯一大小文件")
        return filtered

    def _ahash_prefilter(self, all_files):
        """AHash 内容预过滤（按大小分组，组内批量多线程计算）。

        all_files 元素为 (path, size, mtime) 元组，size 直接取自元组。
        """
        size_map = {}
        for item in all_files:
            try:
                size = item[1]
                size_map.setdefault(size, []).append(item)
            except Exception:
                pass

        ahash_filtered_files = []
        total_skipped = 0

        total_candidates = sum(len(f) for f in size_map.values() if len(f) > 1)
        processed = 0
        last_emit = 0.0
        with ThreadPoolExecutor(max_workers=DEFAULT_AHASH_THREADS) as executor:
            for size, files in size_map.items():
                if len(files) <= 1:
                    continue

                ahash_map = {}
                # 分块提交：单个尺寸组可能有几万个同尺寸文件，一次性提交会产生同样
                # 数量的 future（内存 + 无法及时停止）；按 BATCH_SIZE 分批提交消费。
                for start in range(0, len(files), BATCH_SIZE):
                    if self.stop_event.is_set():
                        return all_files
                    chunk = files[start:start + BATCH_SIZE]
                    futures = [executor.submit(calculate_ahash, item[0]) for item in chunk]
                    for future, item in zip(futures, chunk):
                        if self.stop_event.is_set():
                            return all_files
                        try:
                            ahash = future.result()
                            if ahash:
                                ahash_map.setdefault(ahash, []).append(item)
                        except Exception:
                            pass
                        # AHash 预过滤耗时长且原无反馈，加节流进度避免用户误以为卡死而停止
                        processed += 1
                        now = time.time()
                        if now - last_emit >= UI_UPDATE_INTERVAL:
                            last_emit = now
                            self._emit("on_status",
                                       f"🔎 内容预过滤中 {processed}/{total_candidates}")

                # 只保留有多个文件的 AHash 组
                for ahash, ahash_files in ahash_map.items():
                    if len(ahash_files) > 1:
                        ahash_filtered_files.extend(ahash_files)
                    else:
                        total_skipped += 1

        if total_skipped > 0:
            logger.info(f"AHash预过滤：跳过 {total_skipped} 个内容唯一文件")
        return ahash_filtered_files if ahash_filtered_files else all_files

    def _process_single_file(self, item, cache, mode):
        """单文件：缓存命中直接归类，否则算 key 归类并写增量缓存。

        item 为收集阶段的 (path, size, mtime) 元组时，size/mtime 直接用元组内的值，
        缓存命中检查与缓存写入不再重复 os.stat（每文件省 2 次 stat）；
        传入纯字符串（其他调用方）时仍回退 os.stat 兜底。
        """
        s = self.settings
        path = item
        size = None
        mtime = None
        if isinstance(item, tuple):
            path, size, mtime = item[0], item[1], item[2]
        if self.stop_event.is_set():
            return
        try:
            # 不再 os.path.exists：scandir 阶段已 stat 过并带出 size/mtime，
            # 这里再查一次等于每文件多一次 syscall；文件消失由下方 FileNotFoundError 兜住。

            # 目录名/短名只在真正要发 UI 更新时才算（原实现每文件都算一次字符串）
            if time.time() - self._last_file_ui_update >= UI_UPDATE_INTERVAL:
                self._last_file_ui_update = time.time()
                folder_name = os.path.dirname(path)
                folder_short = shorten_path(folder_name, 60) if len(folder_name) > 60 else folder_name
                self._emit("on_file", folder_short, shorten_path(path, 80))
                self._emit("on_folder", folder_short)

            # 检查增量扫描缓存
            if cache and path in cache:
                try:
                    if size is None:
                        st = os.stat(path)
                        size, mtime = st.st_size, int(st.st_mtime)
                    cached = cache[path]
                    # 缓存行格式：(file_size, modification_time, hash_value, feature_id)
                    # 跨模式防误用：size+mtime 不足以区分查重模式，同一文件夹换模式
                    # 二次扫描会直接复用上次模式的 hash 分组 → 静默错误结果。
                    # feature_id 写入格式为 f"{mode}_{key}"，命中必须校验前缀。
                    if (cached[0] == size
                            and cached[1] == mtime
                            and str(cached[3] or '').startswith(f"{mode}_")):
                        hash_value = cached[2]
                        with self.extractor.lock:
                            self.duplicates.setdefault(hash_value, []).append(path)
                        return
                except Exception:
                    pass

            if self.stop_event.is_set():
                return

            key = self.extractor._get_file_key(path, mode)
            if key is None:
                # 失败原因尽量具体：格式不支持 / 缺少依赖 / 解码失败 / 文件已消失
                reason = "无法提取特征（格式不支持、文件损坏或缺少依赖）"
                explain = getattr(self.extractor, "explain_failure", None)
                if callable(explain):
                    try:
                        reason = explain(path, mode) or reason
                    except Exception:
                        pass
                self._mark_unreadable(path, reason)
                return

            with self.extractor.lock:
                self.duplicates.setdefault(key, []).append(path)

            # 更新增量扫描缓存（攒批写入，见 _flush_cache_buffer）
            if s.use_incremental:
                try:
                    if size is None:
                        st = os.stat(path)
                        size, mtime = st.st_size, int(st.st_mtime)
                    entry = (path, size, mtime, key, f"{mode}_{key}")
                    with self._cache_buffer_lock:
                        self._cache_buffer.append(entry)
                        if len(self._cache_buffer) >= self._cache_buffer_flush_at:
                            self._flush_cache_buffer()
                except Exception:
                    pass
        except PermissionError:
            logger.warning(f"处理文件失败：{path} - 权限不足")
            self._mark_unreadable(path, "权限不足，无法读取")
        except FileNotFoundError:
            logger.warning(f"处理文件失败：{path} - 文件不存在")
            self._mark_unreadable(path, "文件不存在或已被移动 / 删除")
        except OSError as e:
            logger.warning(f"处理文件失败：{path} - {e}")
            self._mark_unreadable(path, f"系统读取错误：{e.strerror or e}")
        except Exception as e:
            logger.error(f"处理文件异常：{path} - {e}", exc_info=True)
            self._mark_unreadable(path, f"解析异常：{type(e).__name__}")

    def _mark_unreadable(self, path, reason):
        """记录不可读文件及原因（去重；同一路径保留首次原因）。"""
        with self.extractor.lock:
            if path not in self.unreadable_files:
                self.unreadable_files.append(path)
            self.unreadable_details.setdefault(path, reason)

    def _flush_cache_buffer(self):
        """把缓冲的增量缓存记录一次性写入（单连接单事务）。调用方须已持有 _cache_buffer_lock。

        原实现每文件 set_cache_entry 各开一个 sqlite 连接，千文件级下连接开销 +
        多线程写锁竞争（database is locked）是"处理阶段耗时过长"的主因。
        """
        if not self._cache_buffer:
            return
        buf = self._cache_buffer
        self._cache_buffer = []
        conn = get_cache_connection()
        if conn is None:
            # 写失败不阻塞扫描，丢弃这批
            return
        try:
            cursor = conn.cursor()
            scan_time = int(time.time())
            # 单条 UPSERT：原来先 UPDATE 再按 rowcount 判断是否 INSERT，新文件要走两次
            # SQL 往返；改为 ON CONFLICT 一次完成（Python 3.10 自带 SQLite ≥3.37）。
            cursor.executemany(
                'INSERT INTO file_cache '
                '(file_path, file_size, modification_time, hash_value, feature_id, scan_time) '
                'VALUES (?, ?, ?, ?, ?, ?) '
                'ON CONFLICT(file_path) DO UPDATE SET '
                'file_size=excluded.file_size, modification_time=excluded.modification_time, '
                'hash_value=excluded.hash_value, feature_id=excluded.feature_id, '
                'scan_time=excluded.scan_time',
                [(p, sz, mt, key, fid, scan_time) for p, sz, mt, key, fid in buf])
            conn.commit()
        except Exception as e:
            logger.error(f"批量写入缓存失败({len(buf)}条)：{e}")
        finally:
            conn.close()

    def run(self):
        """执行完整扫描，返回 ScanResult。"""
        s = self.settings
        mode = s.mode
        self.filtered_files = 0  # 收集阶段按规则排除的文件数（扩展名/隐藏/大小/类型/权限）
        logger.info(f"_scan_worker 开始执行，模式: {mode}")

        all_files = self._collect_files()
        if self.stop_event.is_set():
            return ScanResult(mode=mode, stopped=True)

        # 大小预过滤
        if mode in SIZE_FILTER_MODES and len(all_files) > 100:
            all_files = self._size_prefilter(all_files)

        # AHash 内容预过滤
        if s.use_ahash and mode in SIZE_FILTER_MODES and len(all_files) > 100:
            all_files = self._ahash_prefilter(all_files)

        if s.is_external_scan:
            # 元组元素 (path, size, mtime)，按 size 从大到小排序（大文件优先，省内存）
            all_files.sort(key=lambda x: x[1], reverse=True)

        # 增量扫描缓存
        cache = {}
        if s.use_incremental:
            init_cache_db()
            cache = get_all_cache_entries()
            logger.info(f"已加载缓存：{len(cache)} 个文件")

        # 尺寸索引：收集阶段已带出 size，release_size 与 UI 装载都复用它，
        # 不再对每个重复文件逐个 os.path.getsize。
        size_by_path = {}
        for item in all_files:
            if isinstance(item, tuple):
                size_by_path[item[0]] = item[1]

        with self.extractor.lock:
            self.total_files = len(all_files)
            self.processed_files = 0
            self.duplicates = {}
            self.unreadable_files = []
            self.unreadable_details = {}
        self.start_time = time.time()
        logger.info(f"准备处理文件，总数: {self.total_files}")

        worker_count = s.thread_count
        if s.is_external_scan and worker_count > EXTERNAL_DRIVE_THREADS:
            worker_count = EXTERNAL_DRIVE_THREADS
        # 重 CPU 视频模式硬性封顶：并行度 ≤ 逻辑核数（不超订）。
        # 默认线程公式是"核数×2"（为 IO 轻的图片哈希优化），但视频 phash/固定间隔
        # 等是 CPU+GIL 重的解码/哈希任务，×2 会造成严重超订 → 占满 CPU / UI 饥饿 / 闪退，
        # 且此时调低线程数也常因 OpenCV/scipy 内部线程叠加而压不下来。
        if mode in VIDEO_MODES:
            cores = os.cpu_count() or worker_count
            worker_count = max(1, min(worker_count, cores))

        logger.info(f"开始处理文件：总数={self.total_files}，线程数={worker_count}")
        executor = ThreadPoolExecutor(max_workers=worker_count)
        try:
            # 分块提交：边提交边检查停止/暂停，避免一次性提交全部 future
            for i in range(0, len(all_files), BATCH_SIZE):
                if self.stop_event.is_set():
                    break
                while self.pause_event.is_set():
                    if self.stop_event.is_set():
                        break
                    time.sleep(0.1)
                if self.stop_event.is_set():
                    break
                chunk = all_files[i:i + BATCH_SIZE]
                future_map = {executor.submit(self._process_single_file, item, cache, mode): item for item in chunk}
                for future in as_completed(future_map):
                    if self.stop_event.is_set():
                        break
                    try:
                        future.result()
                    except Exception as e:
                        logger.error(f"处理文件future失败：{e}", exc_info=True)

                    with self.extractor.lock:
                        self.processed_files += 1
                    # 节流进度信号：避免 10k 文件每秒数万次 UI 回调淹没事件循环
                    now = time.time()
                    if now - self._last_progress_emit >= UI_UPDATE_INTERVAL:
                        self._last_progress_emit = now
                        self._emit("on_progress", self.processed_files, self.total_files)
        finally:
            # wait=False + cancel_futures=True：立即取消尚未启动的任务，停止即时生效
            executor.shutdown(wait=False, cancel_futures=True)

        # 兜底：把缓冲里剩余的增量缓存记录写入
        with self._cache_buffer_lock:
            self._flush_cache_buffer()

        # 最终进度兜底（保证 100% 可达）
        self._emit("on_progress", self.processed_files, self.total_files)

        elapsed = time.time() - self.start_time
        stopped = self.stop_event.is_set()
        logger.info(f"扫描完成：停止={stopped}，耗时={elapsed:.2f}s")

        # 计算可释放空间（每组除保留项外其余文件大小之和）
        release_size = 0
        with self.extractor.lock:
            for key, paths in self.duplicates.items():
                if len(paths) > 1:
                    for p in paths[1:]:
                        release_size += size_by_path.get(p) or get_file_size_safe(p)
            result = ScanResult(
                duplicates=dict(self.duplicates),
                unreadable_files=list(self.unreadable_files),
                unreadable_details=dict(self.unreadable_details),
                total_files=self.total_files,
                processed_files=self.processed_files,
                filtered_files=self.filtered_files,
                elapsed=elapsed,
                release_size=release_size,
                mode=mode,
                stopped=stopped,
                sizes=size_by_path,
            )
        return result
