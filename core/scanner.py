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
from core.cache_db import (init_cache_db, get_cache_entries, get_cache_connection,
                           delete_cache_rows)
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
# 只对"字节精确"模式做大小预过滤（同字节必然同大小）。
# 相似类模式（phash/dhash/hist/orb/sift/deep）判的是内容相似 —— 压缩过、缩放过的
# 相似图大小通常不同，按"大小相同"筛会把它们静默丢掉，永远进不了判重阶段。
SIZE_FILTER_MODES = ("image_md5", "video_md5")

# AHash 内容预过滤的启用范围：**默认空 = 不做**。
# 实测（2026-12-24，2500 张图/8 线程）：该阶段占图片模式 67%（冷）~95%（暖）墙钟，
# 却对精确字节比对模式零区分度，对相似类模式则是错误口径（会静默漏判真重复）。
# 想恢复只在"口径确实等价"的模式上开，填进这个元组即可。
AHASH_PREFILTER_MODES = ()

# 判重口径为"字节完全相同"的模式：只有这些模式可以做组内头尾指纹校验
# （相似类模式组内成员字节本就不同，"不一致"不等于判错）。
EXACT_CONTENT_MODES = ("image_md5", "video_md5")

# 组内指纹校验最多读多少个文件（防止异常情况把结果阶段拖成几分钟）
VERIFY_MAX_FILES = 20000


def _head_tail_fp(path, n=4096):
    """文件头尾各 n 字节的指纹；读失败返回 ('err', path) 让它单独成桶。"""
    try:
        with open(path, "rb") as f:
            head = f.read(n)
            size = os.fstat(f.fileno()).st_size
            try:
                f.seek(-n, os.SEEK_END)
                tail = f.read(n)
            except OSError:
                tail = b""
        return (size, hash(head), hash(tail))
    except Exception:
        return ("err", path)

def _under_any(path, prefixes):
    """path 是否位于 prefixes 里某个目录之下（按目录边界匹配，不误伤同前缀目录）。

    C:\\Windows  → 跳过 C:\\Windows、C:\\Windows\\System32
    C:\\Windows  → 不跳过 C:\\Windows.old、C:\\Windows10备份
    """
    p = os.path.normcase(os.path.normpath(path))
    for raw in prefixes:
        base = os.path.normcase(os.path.normpath(raw)).rstrip("\\")
        if p == base or p.startswith(base + "\\"):
            return True
    return False


DEFAULT_AHASH_THREADS = 8
BATCH_SIZE = 200


class ScanCallbacks:
    """扫描进度回调集合（全部可选，UI 层按需接线）。"""

    def __init__(self, on_file=None, on_status=None, on_folder=None, on_progress=None,
                 on_stats=None):
        self.on_file = on_file          # on_file(folder_short, file_short)
        self.on_status = on_status      # on_status(text)
        self.on_folder = on_folder      # on_folder(folder_short)
        self.on_progress = on_progress  # on_progress(processed, total)
        # on_stats(groups, extra_files, reclaim_bytes)：扫描过程中实时累计的重复情况。
        # 大目录扫描动辄几十秒到几分钟，原来这段时间 UI 只有一根转圈条，用户不知道
        # 到底有没有进展；这里边扫边报"已发现 N 组重复、可释放 X"，把等待变成可感知。
        self.on_stats = on_stats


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
        self.cached_files = 0            # 本轮命中增量缓存、直接归类的文件数
        self.collected_files = 0         # 目录遍历实际收集到的文件数（预过滤之前）
        self.symlink_skipped = 0         # 被跳过的软链接数（不跟随，见 _scan_dir_iterative）
        self.hardlink_dupes = 0          # 同一物理文件（同 st_dev+st_ino）的第二/第三次出现
        # 实时重复统计（只增不减的累计器，锁内更新；供 on_stats 边扫边报）
        self._stat_groups = 0            # 已成形（≥2 个成员）的重复组数
        self._stat_extra = 0             # 可直接删掉的冗余文件数（每组除首个之外）
        self._stat_reclaim = 0           # 这些冗余文件的字节数合计
        self._last_stats_emit = 0.0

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

    def _apply_cache_hits(self, all_files, cache, mode):
        """把命中增量缓存的文件提前归类，返回仍需真正计算的文件列表。

        命中条件与 `_process_single_file` 内完全一致（size + 时间戳 + `mode_` 前缀），
        这里只是把判断点从"线程池里每个文件"前移到"进线程池之前"：
        - 二次扫描不再先把整轮预过滤白跑一遍；
        - 命中项照样计入 processed_files 与实时重复统计，进度与结果口径不变。
        前缀校验绝不能省：size+mtime 相同不代表查重模式相同，换模式复用旧 hash
        会造成静默错误结果。
        """
        if not cache or not all_files:
            return all_files
        rest = []
        hits = 0
        for item in all_files:
            if isinstance(item, tuple):
                path = item[0]
                size = item[1] if len(item) > 1 else None
                mtime = item[2] if len(item) > 2 else None
                mtime_ns = item[3] if len(item) > 3 else None
            else:
                path, size, mtime, mtime_ns = item, None, None, None
            cached = cache.get(path)
            hit = False
            if cached:
                try:
                    if size is None or mtime is None:
                        st = os.stat(path)
                        size, mtime, mtime_ns = st.st_size, int(st.st_mtime), int(st.st_mtime_ns)
                    # cache 已按 feature_id 前缀在 SQL 侧过滤（feature_prefix），
                    # 这里只比 size + 时间戳
                    hit = self._cache_row_matches(cached, size, mtime, mtime_ns)
                except Exception:
                    hit = False
            if hit:
                with self.extractor.lock:
                    grp = self.duplicates.setdefault(cached[2], [])
                    grp.append(path)
                    self._account_dup(len(grp), size)
                hits += 1
            else:
                rest.append(item)
        if hits:
            with self.extractor.lock:
                self.processed_files += hits
            logger.info(f"缓存命中 {hits} 个文件，直接归类，跳过重复计算")
        return rest

    @staticmethod
    def _cache_row_matches(cached, size, mtime, mtime_ns) -> bool:
        """缓存行是否可复用：size 必须相等，时间戳按行的精度比较。

        行里存了纳秒（v83 起）就用纳秒比，能区分"同一秒内的两次改写"；
        老行（v82 及更早）纳秒列为 NULL，退回秒级比较 —— 这样升级不会让
        2 万多行旧缓存一次性作废，只是老行在他第一次被重算之前仍按旧口径。
        """
        if cached[0] != size:
            return False
        cached_ns = cached[3] if len(cached) > 3 else None
        if cached_ns is not None and mtime_ns is not None:
            return int(cached_ns) == int(mtime_ns)
        return cached[1] == mtime

    def _account_dup(self, group_len_after_append, size):
        """累加实时重复统计。**必须在 extractor 锁内调用**（与 duplicates 同步）。

        group_len_after_append: 该组 append 之后的成员数（2 表示刚成形一组）。
        size: 当前文件字节数，未知传 None/0。
        """
        if group_len_after_append == 2:
            self._stat_groups += 1
        if group_len_after_append > 1:
            self._stat_extra += 1
            if size:
                self._stat_reclaim += size

    def _emit_stats(self, force=False):
        """节流上报实时统计：UI 每条 0.4s 一次足够，避免信号淹没事件循环。"""
        if not force:
            now = time.time()
            if now - self._last_stats_emit < 0.4:
                return
            self._last_stats_emit = now
        self._emit("on_stats", self._stat_groups, self._stat_extra, self._stat_reclaim)

    # ------------------------------------------------------- 精确模式的组内校验

    def _verify_exact_groups(self, size_by_path):
        """对"精确内容"模式做组内指纹校验，剔掉缓存错误命中造成的假重复。

        为什么只做精确模式：md5 / 全文件 hash 这类模式的判重口径是"字节完全相同"，
        所以组内成员的头尾 4KB 必然一致；不一致就证明那条 hash 是脏的。
        而 phash / hist / orb / ssim 等相似类模式组内成员字节本来就不同，不能说"不一致=错"。

        脏 hash 的来源：老缓存行只有秒级 mtime，同秒改写 / 跨盘复制保留 mtime 会让
        "size+时间戳相等"成立而内容已变。这里不改写命中判据（那会让 2 万行缓存一次性
        作废），只在出结果前把已混进组的假重复剔掉，并把这些路径的缓存行删掉，
        下次扫描自然重算 —— 错误自愈。

        成本：只与"重复组内的文件数"成正比（实测头尾各 4KB 约 0.65ms/个）。
        """
        mode = self.settings.mode
        if mode not in EXACT_CONTENT_MODES:
            return 0
        if not _cfg.get("VERIFY_EXACT_GROUPS", True):
            return 0
        with self.extractor.lock:
            snapshot = {k: list(v) for k, v in self.duplicates.items()}
        if not any(len(v) > 1 for v in snapshot.values()):
            return 0

        rebuilt = {}
        stale_paths = []
        split_groups = 0
        verified = 0
        for key, paths in snapshot.items():
            if len(paths) < 2:
                rebuilt.setdefault(key, []).extend(paths)
                continue
            buckets = {}
            for p in paths:
                if verified >= VERIFY_MAX_FILES:
                    # 极端情况（重复文件上万个）不硬读：该文件单独成桶，保守不合并
                    buckets.setdefault(("skip", p), []).append(p)
                    continue
                fp = _head_tail_fp(p)
                verified += 1
                buckets.setdefault(fp, []).append(p)
            if len(buckets) == 1:
                rebuilt.setdefault(key, []).extend(paths)
                continue
            # 组内内容不一致：这一组所有缓存行都不可信，全部作废让下次重算
            split_groups += 1
            stale_paths.extend(paths)
            ordered = sorted(buckets.items(), key=lambda kv: -len(kv[1]))
            for idx, (_fp, members) in enumerate(ordered):
                out_key = key if idx == 0 else f"{key}#{idx}"
                rebuilt.setdefault(out_key, []).extend(members)

        if not split_groups:
            return 0

        with self.extractor.lock:
            self.duplicates = rebuilt
            # 实时统计是按"追加顺序"累加的，拆分后必须按新组重算，否则 UI 上
            # "已发现 N 组 / 可释放 X"会继续报假重复的数字。
            self._stat_groups = 0
            self._stat_extra = 0
            self._stat_reclaim = 0
            for _k, members in rebuilt.items():
                if len(members) < 2:
                    continue
                self._stat_groups += 1
                for p in members[1:]:
                    self._stat_extra += 1
                    self._stat_reclaim += size_by_path.get(p) or 0

        removed = delete_cache_rows(stale_paths, feature_prefix=f"{mode}_")
        logger.warning(
            "组内指纹校验：%d 组被判定为缓存错误命中，已拆分并作废 %d 条缓存行"
            "（后台重算，下次扫描自愈）", split_groups, removed)
        self._emit_stats(force=True)
        return split_groups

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
                        if _under_any(full_path, SKIP_PATHS):
                            continue
                        stack.append(entry.path)
                    elif entry.is_symlink():
                        # 不跟随软链：软链自身 stat 得到的是链接长度（几十字节），
                        # 拿它当文件大小会让重复判定与"可释放空间"全错；跟随又有
                        # 目录环风险。跳过并计数，用户想扫链接目标就直接指向目标目录。
                        self.symlink_skipped += 1
                        continue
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
                            file_mtime_ns = int(st.st_mtime_ns)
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
                        # 同时带出 (st_dev, st_ino)：硬链接/同一物理文件只有一份数据，
                        # 若两条路径都进候选，会被判成"重复"，可释放空间也跟着翻倍虚高。
                        # st_mtime_ns 一并带出：秒级 mtime 会把"同一秒内的改写"判成没变，
                        # 从而复用旧 hash 造成误报（v83）。
                        yield entry.path, file_size, file_mtime, file_mtime_ns, st.st_dev, st.st_ino
            except PermissionError:
                logger.warning(f"无权限访问目录：{current_path}")
            except OSError as e:
                logger.warning(f"访问目录失败：{current_path} - {e}")

    def _collect_files(self):
        """收集符合当前模式的候选文件列表。"""
        s = self.settings
        all_files = []
        file_count = 0
        # (st_dev, st_ino) → 首次出现的路径。硬链接（以及同一目录被重复添加、
        # 大小写/短名等指向同一物理文件的情况）只有一份数据，两条都进候选会被
        # 判成"重复"，可释放空间也翻倍虚高；删除其中一条实际并不释放字节。
        seen_inodes = {}

        self._emit("on_status", f"扫描文件中...")

        for folder in s.folders:
            try:
                # 规范化根路径：QFileDialog 返回正斜杠，os.scandir 拼接后产生
                # 混合分隔符路径（如 C:/新建文件夹\01-T先生1-2），会破坏后续
                # Shell 回收站 API（SHCreateItemFromParsingName 报 E_INVALIDARG）。
                # 统一转成 Windows 规范反斜杠，保证所有下游路径形态一致。
                root = os.path.normpath(folder)
                for path, file_size, file_mtime, file_mtime_ns, st_dev, st_ino in self._scan_dir_iterative(root):
                    if self.stop_event.is_set():
                        return all_files
                    try:
                        # 不再逐个 os.access(path, R_OK)：Windows 上它对 ACL 判断不准，
                        # 且每文件多一次 syscall；真正读取失败会在处理阶段抛 PermissionError
                        ext = os.path.splitext(path)[1].lower()
                        if (s.mode in VIDEO_MODES and ext in VIDEO_EXTS) or \
                                (s.mode in IMAGE_MODES and ext in IMAGE_EXTS):
                            # 同一物理文件只保留第一次出现（st_ino 不可用时不去重）
                            if st_ino:
                                key = (st_dev, st_ino)
                                if key in seen_inodes:
                                    self.hardlink_dupes += 1
                                    continue
                                seen_inodes[key] = path
                            all_files.append((path, file_size, file_mtime, file_mtime_ns))
                            file_count += 1
                        else:
                            self.filtered_files += 1  # 类型不匹配（非目标扩展名）

                        # 每收集100个文件更新一次状态
                        if file_count % 100 == 0:
                            self._emit("on_status", f"扫描文件中... {file_count} 个文件")
                    except Exception as e:
                        logger.warning(f"筛选文件失败：{path} - {e}")
                        continue
            except Exception as e:
                logger.error(f"遍历文件夹失败：{folder} - {e}", exc_info=True)
                continue

        self._emit("on_status", f"收集完成 {len(all_files)} 个文件")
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
        self._emit("on_status", f"大小预筛选中 0/{total}")
        for size, files in size_map.items():
            if len(files) > 1:
                filtered.extend(files)
            processed += len(files)
            now = time.time()
            if now - last_emit >= UI_UPDATE_INTERVAL:
                last_emit = now
                self._emit("on_status", f"大小预筛选中 {processed}/{total}")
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
                        except Exception as e:
                            ahash = None
                            logger.debug("AHash 预过滤失败 %s：%s", item[0], e)
                        if ahash:
                            ahash_map.setdefault(ahash, []).append(item)
                        else:
                            # 拿不到指纹（SVG / HEIC 缺解码器 / 图片损坏）时**不能静默丢弃**：
                            # 丢掉意味着这对真重复永远不会进入候选，用户还看不到任何提示。
                            # 记进不可读清单，至少能在"不可读文件"里看到它没被查。
                            self._mark_unreadable(
                                item[0], "无法完成内容预过滤（格式不支持或解码失败）")
                        # AHash 预过滤耗时长且原无反馈，加节流进度避免用户误以为卡死而停止
                        processed += 1
                        now = time.time()
                        if now - last_emit >= UI_UPDATE_INTERVAL:
                            last_emit = now
                            self._emit("on_status",
                                       f"内容预过滤中 {processed}/{total_candidates}")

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
        mtime_ns = None
        if isinstance(item, tuple):
            path = item[0]
            size = item[1] if len(item) > 1 else None
            mtime = item[2] if len(item) > 2 else None
            mtime_ns = item[3] if len(item) > 3 else None
        if self.stop_event.is_set():
            return
        # 暂停在批次内也生效：原来只在 BATCH_SIZE(200) 的批次边界检查，
        # 点"暂停"后还有最多 200 个文件的解码在跑（视频模式可达几十秒）。
        while self.pause_event.is_set() and not self.stop_event.is_set():
            time.sleep(0.05)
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
                        size, mtime, mtime_ns = st.st_size, int(st.st_mtime), int(st.st_mtime_ns)
                    cached = cache[path]
                    # 缓存行格式：(file_size, modification_time, hash_value, mtime_ns)。
                    # 跨模式防误用由 get_cache_entries(feature_prefix=...) 在 SQL 侧完成：
                    # 只取 feature_id 为本模式前缀的行，换模式不会复用别的模式的 hash。
                    if self._cache_row_matches(cached, size, mtime, mtime_ns):
                        hash_value = cached[2]
                        with self.extractor.lock:
                            grp = self.duplicates.setdefault(hash_value, [])
                            grp.append(path)
                            self._account_dup(len(grp), size)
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
                grp = self.duplicates.setdefault(key, [])
                grp.append(path)
                self._account_dup(len(grp), size)

            # 更新增量扫描缓存（攒批写入，见 _flush_cache_buffer）
            if s.use_incremental:
                try:
                    if size is None:
                        st = os.stat(path)
                        size, mtime, mtime_ns = st.st_size, int(st.st_mtime), int(st.st_mtime_ns)
                    entry = (path, size, mtime, mtime_ns, key, f"{mode}_{key}")
                    # 只在锁内追加并判断是否需要落盘，真正的 sqlite 连接/commit 放到锁外做：
                    # 原来在持锁期间 open 连接 + commit（含 fsync），会让所有扫描线程排队等磁盘。
                    full = False
                    with self._cache_buffer_lock:
                        self._cache_buffer.append(entry)
                        full = len(self._cache_buffer) >= self._cache_buffer_flush_at
                    if full:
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
        """把缓冲的增量缓存记录一次性写入（单连接单事务）。

        自行取锁：调用方**不要**持 _cache_buffer_lock，否则 threading.Lock 非重入会死锁。
        取锁只做"换缓冲"，sqlite 连接与 commit 在锁外完成，避免多线程互相等磁盘。

        原实现每文件 set_cache_entry 各开一个 sqlite 连接，千文件级下连接开销 +
        多线程写锁竞争（database is locked）是"处理阶段耗时过长"的主因。
        """
        with self._cache_buffer_lock:
            buf, self._cache_buffer = self._cache_buffer, []
        if not buf:
            return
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
                '(file_path, file_size, modification_time, mtime_ns, hash_value, '
                ' feature_id, scan_time) '
                'VALUES (?, ?, ?, ?, ?, ?, ?) '
                'ON CONFLICT(file_path, feature_id) DO UPDATE SET '
                'file_size=excluded.file_size, modification_time=excluded.modification_time, '
                'mtime_ns=excluded.mtime_ns, '
                'hash_value=excluded.hash_value, feature_id=excluded.feature_id, '
                'scan_time=excluded.scan_time',
                [(p, sz, mt, mns, key, fid, scan_time) for p, sz, mt, mns, key, fid in buf])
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
        self.collected_files = len(all_files)
        if self.stop_event.is_set():
            return ScanResult(mode=mode, stopped=True)

        # 大小预过滤
        if mode in SIZE_FILTER_MODES and len(all_files) > 100:
            all_files = self._size_prefilter(all_files)

        # AHash 内容预过滤：默认**不做**（AHASH_PREFILTER_MODES 为空）。
        # 2026-12-24 实测归因：它吃掉图片模式 67%~95% 的墙钟时间，但对"精确字节比对"
        # 模式零区分度（同字节必然同大小，大小预过滤已经筛过）；对图像相似类模式又是
        # **错的判重口径**（hist/phash/dHash/ORB/SIFT/深度特征都不按"AHash 完全相等"
        # 判重），会把本该判重的文件（例如同一张图的 90° 旋转）静默丢在判重之前。
        # 需要保留这个开关，等做出"与原模式口径一致的粗筛"再放进白名单。
        if (s.use_ahash and mode in AHASH_PREFILTER_MODES
                and len(all_files) > 100):
            all_files = self._ahash_prefilter(all_files)

        if s.is_external_scan:
            # 元组元素 (path, size, mtime)，按 size 从大到小排序（大文件优先，省内存）
            all_files.sort(key=lambda x: x[1], reverse=True)

        # 增量扫描缓存：只按本次候选路径批量查（不再整表读入内存）
        cache = {}
        if s.use_incremental:
            init_cache_db()
            cache = get_cache_entries([it[0] for it in all_files],
                                      feature_prefix=f"{mode}_")
            logger.info(f"已加载缓存：{len(cache)} 个文件命中候选集")

        # 尺寸索引：收集阶段已带出 size，release_size 与 UI 装载都复用它，
        # 不再对每个重复文件逐个 os.path.getsize。
        # 必须在"缓存命中前移"之前基于**完整候选列表**建，命中缓存的文件同样要进索引。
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

        # 缓存命中前移：命中的文件在这里直接归类进分组并计入进度，不再进线程池。
        # 原来是"每个文件都进线程池、走到处理函数里才判缓存"，二次扫描（昨天扫过的
        # 文件夹今天再扫）要先把整轮预过滤白跑一遍才拿到那点活。
        all_files = self._apply_cache_hits(all_files, cache, mode)
        self.cached_files = self.processed_files

        self.start_time = time.time()
        logger.info(f"准备处理文件，待计算 {len(all_files)} 个（缓存命中 {self.cached_files} 个），"
                    f"候选总数 {self.total_files}")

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
                        # 与进度同一节流：边扫边把"已发现多少组/可释放多少"报到界面
                        self._emit_stats()
        finally:
            # wait=False + cancel_futures=True：立即取消尚未启动的任务，停止即时生效
            executor.shutdown(wait=False, cancel_futures=True)

        # 兜底：把缓冲里剩余的增量缓存记录写入
        self._flush_cache_buffer()

        # 精确内容模式：出结果前做一次组内头尾指纹校验，剔掉缓存错误命中的假重复
        if not self.stop_event.is_set():
            try:
                self._verify_exact_groups(size_by_path)
            except Exception as e:
                logger.error(f"组内指纹校验失败（结果按原样给出）：{e}", exc_info=True)

        # 最终进度兜底（保证 100% 可达）
        self._emit("on_progress", self.processed_files, self.total_files)
        self._emit_stats(force=True)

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
                collected_files=self.collected_files,
                cached_files=self.cached_files,
            )
        return result
