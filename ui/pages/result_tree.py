# -*- coding: utf-8 -*-
"""结果树：QTreeWidget 展示重复组（组头 → 文件行）+ 完整交互。

功能：
- 组勾选联动子文件、部分勾选态；
- 全选 / 反选 / 顶部功能区按钮（复制路径、资源管理器显示、打开文件等）；
- 选择策略：保留最大/最小/首个/大小阈值（core.selection）；
- 删除态（回收站/移动后置灰、工具提示）、恢复态、永久移除；
- 按文件名/大小/相似度排序（组内排序，保留勾选与图标）；
- 搜索筛选（文件名/路径，大小写不敏感）；
- 异步缩略图：ThumbManager 生成，缓存命中即时回调；
- 鼠标手势可由设置页自定义（左/右单击/双击 → 勾选/打开/资源管理器等）。
"""
import logging
import math
import os
import subprocess
import sys

from PyQt6.QtCore import (
    Qt, QSize, QRect, QRectF, QPoint, QModelIndex, QItemSelectionModel,
    pyqtSignal, QTimer, QVariantAnimation, QAbstractAnimation, QEasingCurve,
)
from PyQt6.QtGui import (
    QPixmap, QColor, QIcon, QPainter, QPalette, QBrush, QPainterPath,
)
from PyQt6.QtWidgets import (
    QTreeWidget, QTreeWidgetItem, QHeaderView, QApplication, QAbstractItemView,
)

from core.fileutils import format_file_size, IMAGE_EXTS, VIDEO_EXTS
from core.selection import select_files_to_delete
from ..icons import icon as _icon
from ..widgets.soft_card import paint_glow, paint_card, start_breathing

logger = logging.getLogger("dupfinder")


class ResultTree(QTreeWidget):
    COL_CHECK, COL_NAME, COL_SIZE, COL_PATH = range(4)
    # 右键菜单删除请求（单个/多个文件路径），由页面层弹窗选择方式并执行
    delete_requested = pyqtSignal(list)
    checksChanged = pyqtSignal()  # 勾选状态变化（用户交互触发，批量联动期间不重复发）
    # 鼠标手势"对比元数据"：携带触发文件所在组的全部路径（供页面层弹窗对比）
    compare_meta_requested = pyqtSignal(list)
    # 对齐右侧图区：每组最多展示 MAX_ROWS 个文件行，不足用空行填充，每组末尾留一行缝隙
    MAX_ROWS = 4
    ROW_H = 28             # 统一行高：每组(表头+4文件+1缝隙=6行)固定 28×6=168px
    _CARD_R = 8            # 卡片圆角半径
    _CARD_INSET = (2, 8)   # 卡片相对组整体的水平 / 底部内缩
    # 顶部内缩 8→2：卡片顶边不再穿过组标题行，标题在卡内有 4px 呼吸位；
    # 右侧预览块同步改为上边距 2、块高 158、块距 10，周期仍 168px，两栏顶底继续对齐。
    _CARD_TOP = 2
    SOFT_MS = 240          # 删除/移除时行文字色渐隐的时长（软过渡）


    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ResultTree")
        # 卡片柔光呼吸：把绘制柔光的 viewport 登记到共享时钟（隐藏时自动停表）
        start_breathing(self.viewport())
        self.setUniformRowHeights(True)   # 统一行高，保证每组=6行恒定周期，与右侧图片区等构对齐
        # 行级像素滚动：离散按行滚动会让 value 按 28px 粗档跳变，与右侧 QScrollArea
        # 的像素级滚动映射时产生错位；改为按像素连续滚动，滚动条 value 即顶部内容像素偏移。
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        # 不需要水平滚动条（长路径裁切即可）；关闭可避免其显隐改变垂直 viewport 高度、破坏与右侧预览区的高度对称
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # 隐藏左树垂直滚动条：QTreeView 的垂直滚条会从 y=0 覆盖到整个控件（含表头区域），
        # 视觉上"顶到表头"观感异常。滚动由滚轮 + 右侧预览区的可见滚动条联动驱动（value 同步，
        # 左树一直可滚），隐藏后左右两栏更协调。
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHeaderLabels(["", "文件名", "大小", "路径"])
        self.setColumnWidth(self.COL_CHECK, 24)   # 仅容纳展开箭头；选框已移至文件名列(COL_NAME)文字前
        self.setColumnWidth(self.COL_NAME, 280)
        self.setColumnWidth(self.COL_SIZE, 80)
        self.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        self.setSortingEnabled(False)
        # 完整路径 tooltip 悬停时按需补设（装载时不逐行写入，见 _on_item_entered）
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)   # itemEntered 依赖 viewport 收到 move 事件
        self.itemEntered.connect(self._on_item_entered)
        self.header().setSectionResizeMode(self.COL_CHECK, QHeaderView.ResizeMode.Fixed)
        self.header().setSectionResizeMode(self.COL_NAME, QHeaderView.ResizeMode.Stretch)
        self.header().setSectionResizeMode(self.COL_SIZE, QHeaderView.ResizeMode.Fixed)
        self.header().setSectionResizeMode(self.COL_PATH, QHeaderView.ResizeMode.Stretch)

        self._file_items = {}        # path -> QTreeWidgetItem
        self._file_sizes = {}        # path -> 字节数（装载时从 ScanResult 复用，避免反复 getsize）
        self._path_group = {}        # path -> 所在组的全部路径列表（选中时 O(1) 定位）
        self._checked_paths = set()  # 当前勾选且未被置灰的文件路径（统计走增量集合）
        self._deleted = set()        # 已删除/已移动的路径
        self._last_result = None
        self._filter_text = ""
        self._sort_key = "default"
        self._updating_checks = False
        self._row_fades = []         # 进行中的"行渐隐"动画：(动画, 受影响行)
        self._hover_item = None      # 自绘悬停行（原生 hover 背景已置透明）
        self._loaded_groups = []     # 显示顺序的 (key, paths)，供右侧预览区对齐
        # 鼠标手势：左/右单击与双击各自的动作（设置页可自定义）。
        # 可选值：check=切换勾选，open=默认程序打开，explorer=资源管理器显示，
        # select=仅选中，none=无操作。
        self._mouse_actions = {
            "left_single": "check",
            "left_double": "open",
            "right_single": "explorer",
            "right_double": "explorer",
        }
        # 左键单击/双击自行判定：Qt 只为左键生成双击事件，且原版在 press 时无法预知
        # 是否会有第二次点击。勾选动作立即执行（双击时回滚），其余动作走定时器判定。
        self._lc_last = None          # 最近一次左键勾选切换记录 (item, 原勾选态, pos)
        self._lc_anchor = None        # 非勾选动作的单击锚点 (pos, 时间戳ms)
        self._lc_timer = QTimer(self)
        self._lc_timer.setSingleShot(True)
        self._lc_timer.timeout.connect(self._lc_single_fire)
        # 右键单击/双击自行判定：Qt 不为右键生成双击事件，且若用 CustomContextMenu
        # 首次右键会立刻弹出模态菜单并吞掉后续点击，故改用 NoContextMenu → 右键 press
        # 到达本组件，配合定时器实现"单击动作 / 双击动作"。
        self._rc_anchor = None        # (viewport 坐标, press 时间戳ms)，供延时动作/双击判定
        self._rc_timer = QTimer(self)
        self._rc_timer.setSingleShot(True)
        self._rc_timer.timeout.connect(self._rc_single_fire)
        # 大批量结果分批插入：一次建几万行会让 UI 线程冻结数秒；
        # 组数超过阈值时改为每拍插一批（阈值以下仍同步建，行为与旧版一致）。
        self._pending_build = []      # [(gid, key, paths, sizes), ...]
        self._load_timer = QTimer(self)
        self._load_timer.setInterval(0)
        self._load_timer.timeout.connect(self._insert_next_chunk)
        self._loading_chunks = False
        # 卡片绘制用"每组 6 行"的等距假设做可见区裁剪；用户手动折叠任一组后行高不再齐整，
        # 置 False 退回全量遍历（正确性优先，代价只是恢复旧行为）
        self._geometry_uniform = True
        self.itemCollapsed.connect(lambda _it: setattr(self, "_geometry_uniform", False))

        self.itemChanged.connect(self._on_item_changed)
        # 双击改由本组件 mouseDoubleClickEvent 自行处理（回滚单击勾选后执行双击动作）
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)

    def set_mouse_actions(self, actions):
        """应用设置页自定义的鼠标手势配置（MOUSE_ACTIONS）。"""
        if not isinstance(actions, dict):
            return
        merged = {k: actions.get(k, v) for k, v in self._mouse_actions.items()}
        self._mouse_actions.update(merged)

    # ============================================================= 装载

    # 组数超过该值改为分批插入（每拍插入 _CHUNK_GROUPS 组），避免一次建几万行冻住 UI
    _CHUNK_THRESHOLD = 300
    _CHUNK_GROUPS = 120

    def load_result(self, scan_result):
        """装载 ScanResult；重建全部行。

        尺寸优先取 ScanResult.sizes（扫描阶段已 stat 过），缺失才回落到 getsize。
        """
        self._last_result = scan_result
        self._cancel_row_fades()      # 旧行即将销毁，先停掉针对它们的所有渐隐
        self._cancel_chunk_load()
        self._geometry_uniform = True  # 新结果默认全部展开，行高齐整
        self.setUpdatesEnabled(False)
        self._file_items.clear()
        self._file_sizes.clear()
        self._path_group.clear()
        self._checked_paths.clear()
        self._deleted.clear()
        self._loaded_groups.clear()
        self.clear()

        groups = scan_result.duplicates
        dup_groups = [(k, v) for k, v in groups.items() if len(v) > 1]
        dup_groups.sort(key=lambda kv: len(kv[1]), reverse=True)

        self._loaded_groups = [(k, list(v)) for k, v in dup_groups]

        size_map = getattr(scan_result, "sizes", None) or {}
        built = []   # [(gid, key, paths, sizes), ...]
        for gid, (key, paths) in enumerate(dup_groups):
            sizes = [size_map.get(p) or self._size_of(p) for p in paths]
            built.append((gid, key, paths, sizes))

        for gid, key, paths, sizes in built:
            self._path_group.update({p: paths for p in paths})
            self._file_sizes.update(zip(paths, sizes))

        if not dup_groups:
            info = QTreeWidgetItem(["未发现重复文件", "", "", ""])
            info.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.addTopLevelItem(info)
            self.expandAll()
            self.setUpdatesEnabled(True)
            self._update_sizes()
            return 0, 0

        total_files = sum(len(v) for _, v in dup_groups)
        if len(built) <= self._CHUNK_THRESHOLD:
            for gid, key, paths, sizes in built:
                self._add_group(gid, key, paths, sizes)
            self.expandAll()
            self.setUpdatesEnabled(True)
            self._update_sizes()
            if self._sort_key != "default":
                self.apply_sort(self._sort_key)
            return len(dup_groups), total_files

        # 大批量：先插一批让用户立刻看到内容，其余交给 0ms 定时器逐批补
        self._pending_build = built[self._CHUNK_GROUPS:]
        for gid, key, paths, sizes in built[:self._CHUNK_GROUPS]:
            self._add_group(gid, key, paths, sizes)
        self.setUpdatesEnabled(True)
        self._loading_chunks = True
        self._load_timer.start()
        return len(dup_groups), total_files

    def _add_group(self, gid, key, paths, sizes):
        """装配并插入一个重复组（组头 + 最多 MAX_ROWS 行文件 + 占位/缝隙行）。"""
        group_item = QTreeWidgetItem(
            ["", f"重复组 {gid + 1}（{len(paths)} 个）", format_file_size(sum(sizes)), ""])
        group_item.setData(0, Qt.ItemDataRole.UserRole, ("group", key))
        group_item.setData(self.COL_NAME, Qt.ItemDataRole.UserRole, ("group", key))
        group_item.setData(self.COL_SIZE, Qt.ItemDataRole.UserRole, sum(sizes))
        group_item.setFlags(group_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        group_item.setCheckState(self.COL_NAME, Qt.CheckState.Unchecked)
        group_item.setSizeHint(0, QSize(16, self.ROW_H))
        self.addTopLevelItem(group_item)

        # 行内缩略图/预览条已移除，改由右侧预览区统一展示（见 preview_panel）
        # 对齐右侧图区：最多展示 MAX_ROWS 个文件行，不足补空行，保证每组等高
        total = len(paths)
        for idx in range(self.MAX_ROWS):
            if idx < total:
                path, size = paths[idx], sizes[idx]
                child = QTreeWidgetItem(["", os.path.basename(path),
                                         format_file_size(size), path])
                child.setData(0, Qt.ItemDataRole.UserRole, ("file", path))
                child.setData(self.COL_NAME, Qt.ItemDataRole.UserRole,
                              os.path.basename(path).lower())
                child.setData(self.COL_SIZE, Qt.ItemDataRole.UserRole, size)
                child.setData(self.COL_PATH, Qt.ItemDataRole.UserRole, path.lower())
                child.setFlags(child.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                child.setCheckState(self.COL_NAME, Qt.CheckState.Unchecked)
                # 完整路径 tooltip 改为悬停时补设（见 _on_item_entered）：
                # 上千组时逐行 setToolTip 会拖慢装载，且 99% 的行用户根本没悬停过
                child.setSizeHint(0, QSize(16, self.ROW_H))
                group_item.addChild(child)
                self._file_items[path] = child
            else:
                # 空行占位：不足 MAX_ROWS 时保持每组等高，不参与任何操作
                self._add_pad_row(group_item)
        # 每组末尾一行缝隙
        self._add_pad_row(group_item)

        if total > self.MAX_ROWS:
            group_item.setText(self.COL_NAME, f"重复组 {gid + 1}（{total} 个，仅显示前 {self.MAX_ROWS} 个）")
        group_item.setExpanded(True)

    def _insert_next_chunk(self):
        """定时器回调：插入下一批组；全部插完后收尾（更新列宽/排序）。"""
        if not self._pending_build:
            self._finish_chunk_load()
            return
        batch = self._pending_build[:self._CHUNK_GROUPS]
        self._pending_build = self._pending_build[self._CHUNK_GROUPS:]
        self.setUpdatesEnabled(False)
        for gid, key, paths, sizes in batch:
            self._add_group(gid, key, paths, sizes)
        self.setUpdatesEnabled(True)
        if not self._pending_build:
            self._finish_chunk_load()

    def _finish_chunk_load(self):
        self._load_timer.stop()
        self._loading_chunks = False
        self._update_sizes()
        # 分批插入的行不经过已有的筛选/排序流程，收尾时必须补一遍，
        # 否则带筛选重新扫描时，后续批次的行会“漏网”显示出来。
        if self._filter_text:
            self.set_filter(self._filter_text)
        if self._sort_key != "default":
            self.apply_sort(self._sort_key)

    def _flush_pending_groups(self):
        """同步补完尚未插入的组（批量操作前调用，保证操作覆盖全部行）。"""
        if not self._pending_build:
            return
        pending, self._pending_build = self._pending_build, []
        self.setUpdatesEnabled(False)
        for gid, key, paths, sizes in pending:
            self._add_group(gid, key, paths, sizes)
        self.setUpdatesEnabled(True)
        self._finish_chunk_load()

    def _cancel_chunk_load(self):
        """放弃进行中的分批装载（重新装载/清空时调用）。"""
        self._pending_build = []
        self._loading_chunks = False
        self._load_timer.stop()

    def _size_of(self, path):
        try:
            return os.path.getsize(path)
        except OSError:
            return 0

    def _add_pad_row(self, parent):
        """追加一个空白占位/缝隙行（禁用、不可勾选、不参与任何操作）。"""
        pad = QTreeWidgetItem(["", "", "", ""])
        pad.setData(0, Qt.ItemDataRole.UserRole, ("pad", None))
        pad.setFlags(Qt.ItemFlag.ItemIsEnabled)
        pad.setSizeHint(0, QSize(16, self.ROW_H))
        pad.setDisabled(True)
        parent.addChild(pad)

    def last_result(self):
        return self._last_result

    def preview_groups(self):
        """返回按显示顺序排列的 [(key, [paths]), ...]，供右侧预览区对齐。"""
        return list(self._loaded_groups)

    def _group_of(self, path):
        """返回指定文件所在组的全部路径列表；未找到返回 None。"""
        # 装载时已建 path→组内路径 索引，选中路径时无需线性扫全部组
        return self._path_group.get(path)

    # ============================================================= 鼠标手势

    def _item_at_pos(self, pos):
        """返回 viewport 坐标处的文件行 item（非文件行返回 None）。"""
        item = self.itemAt(pos)
        if item is not None:
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data and data[0] == "file":
                return item
        return None

    def _apply_mouse_action(self, action, pos):
        """在 pos 处执行鼠标手势动作（仅作用于文件行）。"""
        item = self._item_at_pos(pos)
        if item is None:
            return
        path = item.data(0, Qt.ItemDataRole.UserRole)[1]
        if action == "check":
            item.setCheckState(
                self.COL_NAME,
                Qt.CheckState.Unchecked if item.checkState(self.COL_NAME) == Qt.CheckState.Checked
                else Qt.CheckState.Checked)
        elif action == "open":
            self._open_file(path)
        elif action == "explorer":
            self._open_in_explorer(path)
        elif action == "compare_meta":
            # 对比元数据：携带触发文件所在组的全部路径，交给页面层弹窗
            group = self._group_of(path)
            if group:
                self.compare_meta_requested.emit(list(group))
        # select/none：原生选中 / 无操作

    def _toggle_item_check(self, item):
        item.setCheckState(
            self.COL_NAME,
            Qt.CheckState.Unchecked if item.checkState(self.COL_NAME) == Qt.CheckState.Checked
            else Qt.CheckState.Checked)

    def _lc_single_fire(self):
        """左键单击延时到期：执行左键单击动作。"""
        anchor = self._lc_anchor
        self._lc_anchor = None
        if anchor is None:
            return
        self._apply_mouse_action(self._mouse_actions.get("left_single", "check"), anchor)

    def _lc_cancel(self):
        self._lc_timer.stop()
        self._lc_anchor = None
        self._lc_last = None

    def _rc_handle_press(self, event):
        """右键处理：首次按下记锚点待延时执行单击动作；窗口期内二次右键 = 双击动作。"""
        if event.button() != Qt.MouseButton.RightButton:
            return False
        pos = event.position().toPoint()
        now = int(event.timestamp())
        anchor = self._rc_anchor
        if anchor is not None:
            old_pos, old_ts = anchor
            if (now - old_ts) <= QApplication.doubleClickInterval() and \
                    (pos - old_pos).manhattanLength() <= QApplication.startDragDistance():
                # 二次右键且在窗口期/位移阈值内 → 右键双击动作
                self._rc_timer.stop()
                self._rc_anchor = None
                self._apply_mouse_action(self._mouse_actions.get("right_double", "explorer"), pos)
                event.accept()
                return True
        # 首次右键：记录锚点，待窗口期过后执行单击动作
        self._rc_anchor = (pos, now)
        self._rc_timer.start(QApplication.doubleClickInterval())
        event.accept()
        return True

    def mousePressEvent(self, event):
        if self._rc_handle_press(event):
            return
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            item = self.itemAt(pos)
            data = item.data(0, Qt.ItemDataRole.UserRole) if item else None
            if data and data[0] == "file":
                action = self._mouse_actions.get("left_single", "check")
                if action == "check":
                    # 勾选动作立即执行，并记录原态（双击时回滚，避免双击=勾选+打开双重副作用）
                    self._lc_last = (item, item.checkState(self.COL_NAME))
                    self._toggle_item_check(item)
                else:
                    self._lc_last = None
                    self._lc_anchor = pos
                    self._lc_timer.start(QApplication.doubleClickInterval())
            else:
                self._lc_last = None
        else:
            self._lc_cancel()
        super().mousePressEvent(event)
        # QTreeView 会给"当前项"行的分支区涂一块主题色方块（不受 QSS ::branch 控制），
        # 位置正好在选框左侧，看起来像"选中色残留"。选中态已由自绘色带表达，
        # 这里只清 current 标记、不动 selection，方块即消失。
        sm = self.selectionModel()
        if sm is not None and sm.currentIndex().isValid():
            sm.setCurrentIndex(QModelIndex(), QItemSelectionModel.SelectionFlag.NoUpdate)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            # 双击左键：回滚单击勾选（若刚切换了勾选），再执行左键双击动作
            if self._lc_last is not None:
                item, prev_state = self._lc_last
                item.setCheckState(self.COL_NAME, prev_state)
            self._lc_last = None
            self._lc_timer.stop()
            self._lc_anchor = None
            pos = event.position().toPoint()
            self._apply_mouse_action(self._mouse_actions.get("left_double", "open"), pos)
            event.accept()
            return
        self._rc_cancel()
        super().mouseDoubleClickEvent(event)

    def _rc_cancel(self):
        self._rc_timer.stop()
        self._rc_anchor = None

    def _rc_single_fire(self):
        """右键单击延时到期：执行右键单击动作（默认资源管理器显示）。"""
        anchor = self._rc_anchor
        self._rc_anchor = None
        if anchor is None:
            return
        self._apply_mouse_action(self._mouse_actions.get("right_single", "explorer"), anchor[0])

    def _path_at(self, pos):
        """返回 viewport 坐标处文件行的路径（非文件行返回 None）。"""
        item = self.itemAt(pos)
        if item is not None:
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data and data[0] == "file":
                return data[1]
        return None

    def clear_result(self):
        """清空当前结果（含缓存映射与删/移记录），支持"清空结果"快捷键。"""
        self._cancel_row_fades()
        self._cancel_chunk_load()
        self._file_items.clear()
        self._file_sizes.clear()
        self._path_group.clear()
        self._checked_paths.clear()
        self._deleted.clear()
        self._loaded_groups.clear()
        self._last_result = None
        self._filter_text = ""
        self.clear()

    def _on_item_entered(self, item, col):
        """悬停到路径列时惰性补完整路径 tooltip（避免装载时逐行 setToolTip）。"""
        if item is not self._hover_item:
            self._hover_item = item
            self.viewport().update()
        if col != self.COL_PATH or item is None:
            return
        if item.toolTip(self.COL_PATH):
            return   # 已设过
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if data and data[0] == "file":
            item.setToolTip(self.COL_PATH, data[1])

    def leaveEvent(self, event):
        # 离开树时清掉自绘悬停行，避免残留一条高亮
        if self._hover_item is not None:
            self._hover_item = None
            self.viewport().update()
        super().leaveEvent(event)

    def _on_item_changed(self, item, col):
        if self._updating_checks or col != self.COL_NAME:
            return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return
        if data[0] == "group":
            self._updating_checks = True
            try:
                st = item.checkState(self.COL_NAME)
                for i in range(item.childCount()):
                    child = item.child(i)
                    cd = child.data(0, Qt.ItemDataRole.UserRole)
                    if not (cd and cd[0] == "file"):
                        continue  # 预览条/占位/缝隙行不参与勾选联动
                    child.setCheckState(self.COL_NAME, st)
                    self._track_checked(cd[1], st, child)
            finally:
                self._updating_checks = False
        else:
            parent = item.parent()
            if parent is None:
                return
            self._track_checked(data[1], item.checkState(self.COL_NAME), item)
            self._updating_checks = True
            try:
                self._set_group_state(parent)
            finally:
                self._updating_checks = False
        self.checksChanged.emit()

    def _track_checked(self, path, state, item):
        """维护勾选路径集合（供 checked_stats O(勾选数) 统计，不再全树遍历）。"""
        if state == Qt.CheckState.Checked and not item.isDisabled():
            self._checked_paths.add(path)
        else:
            self._checked_paths.discard(path)

    def _rebuild_checked_set(self):
        """批量改动勾选态后重建集合（批量操作本来就要遍历，成本可接受）。"""
        self._checked_paths = {
            p for p, it in self._file_items.items()
            if not it.isDisabled() and it.checkState(self.COL_NAME) == Qt.CheckState.Checked
        }

    def _set_group_state(self, group):
        total = 0
        checked = 0
        for i in range(group.childCount()):
            child = group.child(i)
            cd = child.data(0, Qt.ItemDataRole.UserRole)
            if not (cd and cd[0] == "file"):
                continue  # 预览条/占位/缝隙行不参与勾选统计
            total += 1
            if child.checkState(self.COL_NAME) == Qt.CheckState.Checked:
                checked += 1
        if total == 0:
            return
        if checked == total:
            group.setCheckState(self.COL_NAME, Qt.CheckState.Checked)
        elif checked == 0:
            group.setCheckState(self.COL_NAME, Qt.CheckState.Unchecked)
        else:
            group.setCheckState(self.COL_NAME, Qt.CheckState.PartiallyChecked)

    def _refresh_group_states(self):
        self._updating_checks = True
        try:
            for g in self.group_items():
                self._set_group_state(g)
        finally:
            self._updating_checks = False

    def select_all_files(self):
        self._flush_pending_groups()
        self._updating_checks = True
        try:
            for item in self._iter_file_items():
                item.setCheckState(self.COL_NAME, Qt.CheckState.Checked)
        finally:
            self._updating_checks = False
        self._rebuild_checked_set()
        self._refresh_group_states()

    def invert_checks(self):
        self._flush_pending_groups()
        self._updating_checks = True
        try:
            for item in self._iter_file_items():
                cur = item.checkState(self.COL_NAME)
                item.setCheckState(self.COL_NAME, Qt.CheckState.Unchecked
                                   if cur == Qt.CheckState.Checked else Qt.CheckState.Checked)
        finally:
            self._updating_checks = False
        self._rebuild_checked_set()
        self._refresh_group_states()

    def _apply_check_state(self, checked_paths, unchecked_paths):
        """批量设置勾选态（策略结果落地）。"""
        self._flush_pending_groups()
        self._updating_checks = True
        try:
            for p in unchecked_paths:
                item = self._file_items.get(p)
                if item is not None and not item.isDisabled():
                    item.setCheckState(self.COL_NAME, Qt.CheckState.Unchecked)
            for p in checked_paths:
                item = self._file_items.get(p)
                if item is not None and not item.isDisabled():
                    item.setCheckState(self.COL_NAME, Qt.CheckState.Checked)
        finally:
            self._updating_checks = False
        self._rebuild_checked_set()
        self._refresh_group_states()

    def apply_keep_strategy(self, strategy, size_threshold=0):
        """按策略标记：保留项取消勾选、待删项勾选。返回 (to_delete, to_keep)。"""
        if self._last_result is None:
            return [], []
        to_del, to_keep = select_files_to_delete(
            self._last_result.duplicates, strategy, size_threshold)
        self._apply_check_state(to_del, to_keep)
        return to_del, to_keep

    # ============================================================= 状态查询

    def _iter_file_items(self):
        for item in self._iter_all():
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data and data[0] == "file" and not item.isDisabled():
                yield item

    def checked_file_paths(self):
        paths = []
        for item in self._iter_all():
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if (data and data[0] == "file" and not item.isDisabled()
                    and item.checkState(self.COL_NAME) == Qt.CheckState.Checked):
                paths.append(data[1])
        return paths

    def checked_stats(self):
        """返回 (文件数, 总字节, 涉及组数)。

        只遍历勾选集合（通常几十个），不再每次勾选都扫全树——
        上万行时逐行读 checkState 是勾选卡顿的主因。
        """
        count = 0
        size = 0
        groups = set()
        for p in self._checked_paths:
            item = self._file_items.get(p)
            if item is None or item.isDisabled():
                continue
            count += 1
            size += self._file_sizes.get(p) or int(
                item.data(self.COL_SIZE, Qt.ItemDataRole.UserRole) or 0)
            parent = item.parent()
            if parent is not None:
                groups.add(id(parent))
        return count, size, len(groups)

    def deleted_count(self):
        return len(self._deleted)

    def is_marked_deleted(self, path):
        """该路径是否已处于删除态（已进回收站/已移动，行已置灰）。"""
        return path in self._deleted

    def _iter_all(self):
        for i in range(self.topLevelItemCount()):
            top = self.topLevelItem(i)
            yield top
            for j in range(top.childCount()):
                yield top.child(j)

    def group_items(self):
        return [self.topLevelItem(i) for i in range(self.topLevelItemCount())]

    def group_count(self):
        """真实重复组数（不含空结果时的提示行，也不受分批装载进度影响）。"""
        return len(self._loaded_groups)

    def selected_file_paths(self):
        paths = []
        for item in self.selectedItems():
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data and data[0] == "file":
                paths.append(data[1])
        return paths

    # ============================================================= 删除/恢复/移除

    def mark_deleted(self, paths, tip="已删除到回收站（可用撤销恢复）", animate=True):
        """标记删除态：先做行渐隐软过渡，过渡结束再置灰并挂提示。

        animate=False 用于列表重建后的状态还原（不需要再演一遍）。
        """
        targets = []
        self._flush_pending_groups()
        self._updating_checks = True
        try:
            for p in paths:
                item = self._file_items.get(p)
                if item is None or item.isDisabled() or p in self._deleted:
                    continue   # 已删除/正在渐隐中的行不重复演一遍
                item.setCheckState(self.COL_NAME, Qt.CheckState.Unchecked)
                self._deleted.add(p)
                self._checked_paths.discard(p)
                targets.append((p, item))
        finally:
            self._updating_checks = False
        self._refresh_group_states()
        if not targets:
            return
        if not animate:
            self._apply_deleted_state(targets, tip)
            return
        self._fade_rows([it for _, it in targets],
                        lambda: self._apply_deleted_state(targets, tip))

    def _apply_deleted_state(self, targets, tip):
        """软过渡收尾：真正置灰 + 挂删除提示（期间被撤销的行跳过）。"""
        for p, item in targets:
            if p not in self._deleted or item.treeWidget() is not self:
                continue
            item.setToolTip(self.COL_NAME, tip)
            item.setDisabled(True)

    # ---- 行渐隐软过渡（删除/移除时避免"瞬间消失/变灰"的突兀） ----

    def fade_out_file_rows(self, paths, on_done=None):
        """永久移除前先把可见行渐隐，结束后由 on_done 真正删行（左右两侧同期同步）。"""
        items = [self._file_items[p] for p in paths if p in self._file_items]
        if not items:
            if on_done is not None:
                on_done()
            return
        self._fade_rows(items, on_done)

    def _fade_rows(self, items, on_done=None):
        """把行文字色渐变到禁用色；只动可见行（不可见的直接走 on_done 收尾）。"""
        vp = self.viewport().rect()
        visible = [it for it in items
                   if it.treeWidget() is self and self.visualItemRect(it).intersects(vp)]
        if not visible:
            if on_done is not None:
                on_done()
            return
        start = self.palette().color(QPalette.ColorGroup.Active, QPalette.ColorRole.Text)
        end = self.palette().color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text)
        anim = QVariantAnimation(self)
        anim.setDuration(self.SOFT_MS)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        def on_value(v):
            t = float(v)
            brush = QBrush(QColor(
                round(start.red() + (end.red() - start.red()) * t),
                round(start.green() + (end.green() - start.green()) * t),
                round(start.blue() + (end.blue() - start.blue()) * t)))
            for it in visible:
                if it.treeWidget() is not self:
                    continue
                for c in range(4):
                    it.setForeground(c, brush)

        def on_finished():
            self._row_fades = [(a, its) for a, its in self._row_fades if a is not anim]
            for it in visible:
                if it.treeWidget() is not self:
                    continue
                for c in range(4):
                    it.setForeground(c, QBrush())
            if on_done is not None:
                on_done()

        anim.valueChanged.connect(on_value)
        anim.finished.connect(on_finished)
        self._row_fades.append((anim, visible))
        anim.start(QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)

    def _cancel_row_fades(self):
        """打断进行中的行渐隐并还原文字色（撤销、重建列表时调用）。"""
        fades, self._row_fades = self._row_fades, []
        for anim, items in fades:
            try:
                anim.stop()
            except RuntimeError:
                pass
            for it in items:
                if it.treeWidget() is not self:
                    continue
                for c in range(4):
                    it.setForeground(c, QBrush())

    def mark_restored(self, paths):
        self._cancel_row_fades()
        self._flush_pending_groups()
        self._updating_checks = True
        try:
            for p in paths:
                item = self._file_items.get(p)
                if item is None:
                    continue
                item.setDisabled(False)
                item.setToolTip(self.COL_NAME, "")
                item.setToolTip(self.COL_PATH, p)
                item.setCheckState(self.COL_NAME, Qt.CheckState.Unchecked)
                self._checked_paths.discard(p)
                size = self._file_sizes.get(p) or self._size_of(p)
                self._file_sizes[p] = size
                item.setText(self.COL_SIZE, format_file_size(size))
                item.setData(self.COL_SIZE, Qt.ItemDataRole.UserRole, size)
                self._deleted.discard(p)
        finally:
            self._updating_checks = False
        self._refresh_group_states()

    def remove_file_items(self, paths):
        """文件被永久删除（无法撤销）时从树中移除。

        若某组删除后剩余文件数 ≤1，则该组不再构成重复，将其整组移除。
        返回被移除的组 keys，供上层同步删除右侧对应预览图。
        """
        removed_keys = []
        self._flush_pending_groups()
        for p in paths:
            item = self._file_items.pop(p, None)
            if item is None:
                continue
            self._deleted.discard(p)
            self._checked_paths.discard(p)
            self._file_sizes.pop(p, None)
            self._path_group.pop(p, None)
            parent = item.parent()
            if parent is not None:
                parent.removeChild(item)
                if self._count_files(parent) <= 1:
                    idx = self.indexOfTopLevelItem(parent)
                    if idx >= 0:
                        key = parent.data(self.COL_NAME, Qt.ItemDataRole.UserRole)[1]
                        self.takeTopLevelItem(idx)
                        removed_keys.append(key)
        if removed_keys:
            # 同步清理预览顺序表，保证与结果树显示顺序一致
            gone = set(removed_keys)
            self._loaded_groups = [(k, v) for k, v in self._loaded_groups if k not in gone]
            for _, left in self._loaded_groups:
                for p in left:
                    if p not in self._file_items:
                        self._path_group.pop(p, None)
        return removed_keys

    def _count_files(self, group):
        """统计组内文件子行数（排除占位/缝隙行）。"""
        n = 0
        for i in range(group.childCount()):
            d = group.child(i).data(0, Qt.ItemDataRole.UserRole)
            if d and d[0] == "file":
                n += 1
        return n

    # ============================================================= 筛选 / 排序

    def set_filter(self, text):
        self._filter_text = (text or "").strip().lower()
        for item in self._iter_all():
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if not data:
                continue
            if data[0] == "file":
                name = item.text(self.COL_NAME).lower()
                path = item.text(self.COL_PATH).lower()
                hidden = bool(self._filter_text) and (
                    self._filter_text not in name and self._filter_text not in path)
                item.setHidden(hidden)
            else:
                item.setHidden(False)
        if self._filter_text:
            for g in self.group_items():
                if g.isHidden():
                    continue
                # 只看真实文件行：占位/缝隙行永远不隐藏，按它们判断会让所有组都算“有内容”
                visible = False
                for i in range(g.childCount()):
                    c = g.child(i)
                    d = c.data(0, Qt.ItemDataRole.UserRole)
                    if d and d[0] == "file" and not c.isHidden():
                        visible = True
                        break
                g.setHidden(not visible)

    def apply_sort(self, key):
        """组内排序（保持勾选/缩略图/删除态）；default 恢复构建顺序。"""
        self._sort_key = key
        if key == "default":
            if self._last_result is not None:
                self._reload_preserving_state()
            return
        if key == "name":
            sort_key = lambda it: it.text(self.COL_NAME).lower()
            desc = False
        elif key == "size":
            sort_key = lambda it: it.data(self.COL_SIZE, Qt.ItemDataRole.UserRole) or 0
            desc = True
        else:  # sim：组内固定 100% 相似，默认降序（保留，无差异）
            sort_key = lambda it: 100
            desc = True
        for g in self.group_items():
            files = []
            pads = []
            for i in range(g.childCount()):
                c = g.child(i)
                d = c.data(0, Qt.ItemDataRole.UserRole)
                if d and d[0] == "file":
                    files.append(c)
                else:
                    pads.append(c)  # 占位/缝隙行始终排在末尾，保持每组等高
            files.sort(key=sort_key, reverse=desc)
            for c in files + pads:
                g.removeChild(c)
            for c in files + pads:
                g.addChild(c)

    def _reload_preserving_state(self):
        if self._last_result is None:
            return
        checks = {}
        deleted = set(self._deleted)
        for item in self._iter_file_items():
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data:
                checks[data[1]] = item.checkState(self.COL_NAME)
        self.load_result(self._last_result)
        # 大批量时 load_result 只同步插了首批，其余在 _pending_build 里；
        # 必须先补完再回填勾选/删除态，否则未建出来的行会丢掉这些状态。
        self._flush_pending_groups()
        self._updating_checks = True
        try:
            for path, st in checks.items():
                item = self._file_items.get(path)
                if item is not None and not item.isDisabled():
                    item.setCheckState(self.COL_NAME, st)
        finally:
            self._updating_checks = False
        self._rebuild_checked_set()
        if deleted:
            self.mark_deleted([p for p in deleted if p in self._file_items], animate=False)
        else:
            self._refresh_group_states()

    # ============================================================= 功能区动作（原右键菜单上移）

    def check_selected(self):
        """勾选选中文件（工具栏/快捷键）。"""
        for item in self.selectedItems():
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data and data[0] == "file" and not item.isDisabled():
                item.setCheckState(self.COL_NAME, Qt.CheckState.Checked)

    def uncheck_selected(self):
        """取消勾选选中文件（工具栏/快捷键）。"""
        for item in self.selectedItems():
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data and data[0] == "file" and not item.isDisabled():
                item.setCheckState(self.COL_NAME, Qt.CheckState.Unchecked)

    def copy_selected_paths(self):
        """复制选中文件路径到剪贴板（无选中时复制勾选文件）。"""
        paths = self.selected_file_paths()
        if not paths:
            paths = self.checked_file_paths()
        if paths:
            QApplication.clipboard().setText("\n".join(paths))

    def show_selected_in_explorer(self):
        """在资源管理器中显示选中的文件（无选中时用第一个勾选文件）。"""
        paths = self.selected_file_paths() or self.checked_file_paths()
        if paths:
            self._open_in_explorer(paths[0])

    def open_selected_files(self):
        """用系统默认程序打开选中的文件（无选中时打开勾选文件）。"""
        paths = self.selected_file_paths() or self.checked_file_paths()
        for p in paths:
            self._open_file(p)

    def _open_file(self, path):
        """用系统默认程序打开文件。"""
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)
            else:
                kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform.startswith("win") else {}
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path], **kwargs)
        except Exception:
            pass

    def _open_in_explorer(self, path):
        try:
            if sys.platform.startswith("win"):
                kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW}
            else:
                kwargs = {}
            # 用列表形式传给 explorer，避免字符串拼接引号/特殊字符解析问题，确保精确选中文件
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)], **kwargs)
        except Exception:
            pass

    # ============================================================= 杂项

    def _groups_for_paint(self):
        """当前视口内需要画卡片的组（避免每帧遍历全部顶层项）。

        未筛选且用户没手动折叠时，每组恒为 6 行（表头 + 4 文件 + 1 缝隙 = 168px），
        可以直接用滚动偏移算首尾组号；一旦筛选或手动折叠（行高不再齐整），
        退回全量遍历，正确性优先。
        """
        total = self.topLevelItemCount()
        if total == 0:
            return []
        if self._filter_text or not self._geometry_uniform:
            return [self.topLevelItem(i) for i in range(total)
                    if self.topLevelItem(i).childCount() > 0]
        period = self.ROW_H * 6
        if period <= 0:
            return []
        top = self.verticalScrollBar().value()
        first = max(0, top // period - 1)
        last = min(total - 1, (top + self.viewport().height()) // period + 1)
        out = []
        for i in range(first, last + 1):
            item = self.topLevelItem(i)
            if item is not None and item.childCount() > 0:
                out.append(item)
        return out

    def _group_block_rect(self, group):
        """返回组整体（组头 × 全部子行）在 viewport 坐标系下的矩形。"""
        first = self.indexFromItem(group)
        last_child = group.child(group.childCount() - 1)
        if last_child is None:
            return QRect()
        last = self.indexFromItem(last_child)
        r1 = self.visualRect(first)
        r2 = self.visualRect(last)
        if r1.isNull() or r2.isNull():
            return QRect()
        return r1.united(r2)

    def _card_rect(self, block, vw):
        """组整体矩形 → 卡片矩形：水平内缩 ih、顶部 _CARD_TOP、底部 iv。"""
        ih, iv = self._CARD_INSET
        return QRect(ih, block.top() + self._CARD_TOP, vw - 2 * ih,
                     block.height() - self._CARD_TOP - iv)

    def paintEvent(self, event):
        """预绘制每个重复组的圆角卡片背景，再做 Qt 原生渲染（内容在卡片之上）。

        在 super().paintEvent() 之前绘制卡片底与边框，把自绘与原生 item
        渲染管线彻底分离，规避 PyQt6 下 delegate 组合绘制导致的原生崩溃。
        颜色取自 palette，明暗主题切换自动跟随。
        """
        view = self.viewport()
        pal = self.palette()
        vw = view.width()
        p = QPainter(view)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        groups = self._groups_for_paint()
        for group in groups:
            block = self._group_block_rect(group)
            if block.isNull() or not block.intersects(event.rect()):
                continue
            # 卡片三件套（自外向内）：外溢柔光 → 实底 → 上下淡出的渐变边框。
            # 先画柔光再画底：描边沿路径居中铺开，实底会盖掉内半边，只留外半边溢出。
            # 绘制细节与右侧预览区共用 ui/widgets/soft_card.py，保证两栏观感一致。
            card = self._card_rect(block, vw)
            if card.height() <= 0 or card.width() <= 0:
                continue
            box = QRectF(card)
            paint_glow(p, box, self._CARD_R)
            paint_card(p, box, self._CARD_R)

        # 行色带：必须用 visualItemRect 取整行，并裁剪到卡片圆角内——
        # 旧实现用 visualRect(第0列) 只铺了 24px，且方角溢到卡片外，把柔光切出硬边。
        # 取应用级 Highlight：QSS 把本控件的 selection-background-color 置透明后，
        # 控件级 palette.Highlight 可能也是透明，色带会整体消失。
        accent = QColor(QApplication.instance().palette().color(
            QPalette.ColorRole.Highlight))
        sel = QColor(accent); sel.setAlphaF(0.18)
        part = QColor(accent); part.setAlphaF(0.08)
        hover_fill = QColor(accent); hover_fill.setAlphaF(0.07)
        cur_fill = QColor(accent); cur_fill.setAlphaF(0.10)
        clip_cache = {}

        def row_band(item, fill):
            if item is None:
                return
            # visualItemRect 的 x 从缩进后的列区开始（子行约 20px），直接用它画色带
            # 会在左侧留一条白边；这里换成"整行宽 × 该行高"，再交给卡片裁剪。
            r = self.visualItemRect(item)
            if r.isNull() or not r.intersects(event.rect()):
                return
            r = QRect(0, r.top(), self.viewport().width(), r.height())
            group = item.parent() or item
            card = clip_cache.get(id(group), "missing")
            if card == "missing":
                block = self._group_block_rect(group)
                card = QRect() if block.isNull() else self._card_rect(block, vw)
                clip_cache[id(group)] = card
            if card.isNull() or not card.intersects(r):
                return
            path = QPainterPath()
            path.addRoundedRect(QRectF(card), self._CARD_R, self._CARD_R)
            p.save()
            p.setClipPath(path)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill)
            p.drawRect(r)
            p.restore()

        # 普通选中（如点了组标题但没勾选）也给一条更淡的反馈
        for item in self.selectedItems():
            row_band(item, hover_fill)
        row_band(self._hover_item, hover_fill)       # 悬停（原生 hover 已透明）
        if self.hasFocus():                          # 当前行只在树有焦点时提示
            row_band(self.currentItem(), cur_fill)
        for group in groups:
            gst = group.checkState(self.COL_NAME)
            if gst != Qt.CheckState.Unchecked:
                row_band(group, part if gst == Qt.CheckState.PartiallyChecked else sel)
            for j in range(group.childCount()):
                child = group.child(j)
                cd = child.data(0, Qt.ItemDataRole.UserRole)
                if not (cd and cd[0] == "file"):
                    continue
                if child.checkState(self.COL_NAME) == Qt.CheckState.Checked:
                    row_band(child, sel)
        p.end()
        super().paintEvent(event)

    def _update_sizes(self):
        self.header().resizeSection(self.COL_PATH, 200)
