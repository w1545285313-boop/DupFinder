# -*- coding: utf-8 -*-
"""冻结数据类：跨线程传递的"安全信封"。"""
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any


@dataclass(frozen=True)
class ScanSettings:
    """一次扫描的完整参数（不可变）"""
    mode: str
    folders: tuple = ()
    thread_count: int = 8
    # 内容 AHash 预过滤：默认关闭。实测占图片模式 67%~95% 墙钟，对精确比对模式
    # 零区分度、对相似类模式是错误口径（会静默漏判），白名单见 scanner.AHASH_PREFILTER_MODES
    use_ahash: bool = False
    use_incremental: bool = True
    is_external_scan: bool = False
    exclude_hidden: bool = False
    exclude_dirs: tuple = ()
    exclude_extensions: tuple = ()
    exclude_min_size: int = 0
    exclude_max_size: int = 0


@dataclass(frozen=True)
class FileEntry:
    """结果区单文件行数据"""
    path: str
    size: int = 0
    deleted: bool = False
    located: bool = False
    similarity: int = 100


@dataclass(frozen=True)
class GroupEntry:
    """一个重复组"""
    group_id: int
    files: List[str]
    title: str = ""
    expanded: bool = False

    def __post_init__(self):
        if not self.title:
            object.__setattr__(self, "title", f"重复组 {self.group_id + 1}（{len(self.files)} 个）")


@dataclass
class ScanResult:
    """扫描结果（worker → UI）"""
    duplicates: Dict[Any, List[str]] = field(default_factory=dict)
    unreadable_files: List[str] = field(default_factory=list)
    # path → 原因（权限/占用/损坏/缺依赖等），供"不可读文件"详情面板展示
    unreadable_details: Dict[str, str] = field(default_factory=dict)
    total_files: int = 0
    processed_files: int = 0
    filtered_files: int = 0   # 被规则排除/跳过的文件数（扩展名/隐藏/大小/类型不匹配）
    elapsed: float = 0.0
    release_size: int = 0
    mode: str = ""
    stopped: bool = False
    # 目录遍历实际收集到的文件数（大小预过滤之前）与命中增量缓存的文件数。
    # 用途：total_files 是"参与比对的候选数"，会被预过滤压小；界面同时给出
    # "收集 N → 候选 M"用户才不会以为文件丢了。
    collected_files: int = 0
    cached_files: int = 0
    # path → 字节数：收集阶段已 stat 过，UI 装载结果时直接复用，避免逐文件再 getsize
    sizes: Dict[str, int] = field(default_factory=dict)
