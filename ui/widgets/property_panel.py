# -*- coding: utf-8 -*-
"""文件属性详情面板：在左面板底部展示选中文件的详细属性（选中即显示）。

策略：
- 通用字段：修改时间 / 创建时间（路径、大小、时长等结果页已展示的信息不重复）；
- 图片：格式 / 分辨率 / 色彩模式 / EXIF（拍摄时间、相机厂商、型号）仅有值字段；
- 视频：容器格式 / 分辨率 / 帧率 / 编码 / 比特率（ffprobe，仅有值字段）；
- 无值字段一律不显示，避免大面积空白；全部无值时面板自动隐藏。
"""
import datetime
import logging
import os
import threading

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel,
                             QScrollArea, QVBoxLayout, QWidget)

from core import media_info as _media_info_mod
from core.media_info import MediaInfoAnalyzer
from core.ffmpeg import get_video_info
from core.fileutils import IMAGE_EXTS, VIDEO_EXTS

from ..icons import icon
from .scroll_fade import ScrollFade

logger = logging.getLogger("dupfinder")

# MediaInfo 引擎单例：构造含几百条翻译字典，成本可观，故模块级只建一次。
# 仅当 pymediainfo（MediaInfo.dll）可用时才创建；不可用时 _MEDIA_ANALYZER 为 None，
# 视频分支将自动回退 ffprobe 兜底。media_info.parse_file 在模块内部已对属性名/值
# 调用 format_key/format_value 生成中文展示文本，这里直接消费其 tracks 结构即可。
if getattr(_media_info_mod, "MediaInfo", None) is not None:
    _MEDIA_ANALYZER = MediaInfoAnalyzer()
else:
    _MEDIA_ANALYZER = None

# 结果页已展示、属性面板无需重复的字段（路径/文件名/大小/时长）
_REDUNDANT_KEYS = {"完整文件名", "文件名", "文件扩展名", "文件大小", "时长"}
# “格式”在不同轨道含义不同：General 为容器格式，其余为各轨道格式，按轨道改写键名
_FORMAT_KEY = {"General": "容器格式", "Video": "视频格式",
               "Audio": "音频格式", "Text": "字幕格式", "Image": "图像格式"}


def collect_file_properties(path):
    """同步收集文件详细属性（应在后台线程调用），返回 (名称, 值) 列表（仅有值字段）。"""
    rows = []

    def fmt_ts(ts):
        try:
            return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return ""

    try:
        st = os.stat(path)
        mtime = fmt_ts(st.st_mtime)
        ctime = fmt_ts(st.st_ctime)
        if mtime:
            rows.append(("修改时间", mtime))
        if ctime:
            rows.append(("创建时间", ctime))
    except Exception as e:
        logger.warning(f"读取文件属性失败：{path} - {e}")
        return rows

    ext = os.path.splitext(path)[1].lower()
    if ext in IMAGE_EXTS:
        rows.extend(_collect_image_props(path))
    elif ext in VIDEO_EXTS:
        # 优先 MediaInfo.dll（更专业，字段更全），异常/不可用则回退 ffprobe
        media_rows = _collect_video_props_mediainfo(path)
        if media_rows is not None:
            rows.extend(media_rows)
        else:
            try:
                rows.extend(get_video_info(path).items())
            except Exception as e:
                logger.warning(f"视频属性收集失败：{path} - {e}")
    return rows


def _collect_video_props_mediainfo(path):
    """优先用 MediaInfoAnalyzer 提取视频属性；返回 [(键, 值)]，失败/不可用返回 None。

    media_info.parse_file 内部已对属性名/值执行 format_key/format_value 生成中文
    展示文本，这里直接消费其 tracks 结构，无需再格式化。返回 None 表示应回退 ffprobe。
    """
    if _MEDIA_ANALYZER is None:
        return None  # pymediainfo 不可用 → 交由调用方走 ffprobe 兜底
    try:
        data = _MEDIA_ANALYZER.parse_file(path)
    except Exception as e:
        logger.warning("MediaInfo 解析视频失败：%s - %s", path, e)
        return None
    if not data:
        return None  # 解析失败/返回空 → 兜底 ffprobe
    rows = []
    width = height = None  # Video 轨道的宽高，用于合成“分辨率”
    for track_type, props in (data.get("tracks") or {}).items():
        is_video = track_type == "Video"
        for key, value in props.items():
            if key in _REDUNDANT_KEYS:
                continue  # 路径/文件名/大小/时长等结果页已展示，不重复
            if is_video and key == "宽度":
                width = str(value)
                continue
            if is_video and key == "高度":
                height = str(value)
                continue
            if key == "格式":
                # 容器格式以“容器格式”名去重；其余轨道用带类型的格式键
                key = _FORMAT_KEY.get(track_type, f"{track_type}格式")
            if _is_raw_key(key):
                continue  # 未翻译的原始 MediaInfo 键（仍含英文字母），无展示价值
            rows.append((key, str(value)))
        if is_video and width and height:
            # 与 ffprobe 风格一致：宽度 × 高度 → 分辨率
            rows.append(("分辨率", f"{width} × {height} 像素"))
    return rows or None


def _is_raw_key(key):
    """是否为未翻译的原始键：翻译后的展示键应为中文，仍含英文字母的多为内部原语。"""
    return any(c.isascii() and c.isalpha() for c in key)


def _collect_image_props(path):
    """图片详细属性（PIL + EXIF），仅返回有值字段。"""
    rows = []
    try:
        from PIL import Image
        from PIL.ExifTags import TAGS

        with Image.open(path) as img:
            fmt = (img.format or "").upper()
            if fmt:
                rows.append(("图片格式", fmt))
            w, h = img.size
            rows.append(("分辨率", f"{w} × {h} 像素"))
            if img.mode:
                rows.append(("色彩模式", img.mode))
            # EXIF 有值字段：拍摄时间（优先 DateTimeOriginal）/ 相机厂商 / 型号
            try:
                exif = img.getexif()
                if exif:
                    tag_map = {TAGS.get(k, k): v for k, v in exif.items()}
                    dt = tag_map.get("DateTimeOriginal") or tag_map.get("DateTime")
                    if dt:
                        rows.append(("拍摄时间", str(dt)))
                    make = tag_map.get("Make")
                    if make:
                        rows.append(("相机厂商", str(make).strip()))
                    model = tag_map.get("Model")
                    if model:
                        rows.append(("相机型号", str(model).strip()))
            except Exception:
                pass
    except Exception as e:
        logger.warning(f"图片属性收集失败：{path} - {e}")
    return rows


class PropertyPanel(QFrame):
    """文件属性详情面板：选中文件行时异步填充，过期结果自动丢弃。

    重新设计：底部条空间过窄容纳不下视频/图片的完整属性，故改为——
    - 顶部一行：显示当前文件完整路径（便于识别），超出自动省略并把完整路径放 tooltip；
    - 下方：属性放在 QScrollArea 内，行过多时可滚动查看，保证每一行都能完整读到；
    - 两列：名称列 + 值列（值可选中复制），值列自动拉伸，行距清晰不至于挤成一条。
    """

    # 后台线程完成 → 主线程填充（跨线程信号自动排队）
    _apply = pyqtSignal(str, list)

    _MIN_HEIGHT = 148

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("PropertyPanel")
        self.setVisible(False)
        self._token = 0
        self._rows = []      # [(key_label, value_label)]，便于整体清空
        self._holder = None  # 滚动区内的内容容器
        self._holder_lay = None
        self._ph_stretch = False   # 占位态是否已插入顶部弹簧（文案垂直居中）
        self._file_path = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 6, 10, 8)
        outer.setSpacing(5)

        head = QHBoxLayout()
        head.setSpacing(6)
        self._icon = QLabel()
        self._icon.setPixmap(icon("file-info").pixmap(14, 14))
        head.addWidget(self._icon)
        self._title = QLabel("文件属性")
        self._title.setProperty("role", "caption")
        head.addWidget(self._title)
        head.addStretch(1)
        self._path_lbl = QLabel("")
        self._path_lbl.setProperty("role", "caption")
        # 路径单行省略显示（完整路径见 tooltip）：面板被拉高后不再让长路径换行挤走属性行
        self._path_lbl.setWordWrap(False)
        head.addWidget(self._path_lbl, 1)
        outer.addLayout(head)

        # 属性行放在滚动区：属性多时滚动完整查看，不再被压缩到看不见
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._holder = QWidget()
        holder_lay = QVBoxLayout(self._holder)
        holder_lay.setContentsMargins(0, 0, 0, 0)
        holder_lay.setSpacing(0)
        self._holder_lay = holder_lay
        self._grid = QGridLayout()
        self._grid.setContentsMargins(0, 0, 4, 0)
        self._grid.setHorizontalSpacing(14)
        self._grid.setVerticalSpacing(3)
        self._grid.setColumnStretch(1, 1)
        holder_lay.addLayout(self._grid)
        # 面板被拉伸到更高时，属性行保持顶部紧凑排列（末尾弹簧吃掉多余高度）
        holder_lay.addStretch(1)
        self._scroll.setWidget(self._holder)
        outer.addWidget(self._scroll, 1)
        # 属性行超出可视高度时，上下边缘渐隐
        self._scroll_fade = ScrollFade(self._scroll)

        # 保证面板至少有足够高度容纳多行，防止被上方拉伸挤掉
        self.setMinimumHeight(self._MIN_HEIGHT)

        self._apply.connect(self.show_props)

    # ---------------------------------------------------------- 状态

    def retint(self):
        """主题切换后重取标题图标（位图里烘焙的是旧主题色）。"""
        self._icon.setPixmap(icon("file-info").pixmap(14, 14))

    def _wipe_rows(self):
        self._clear_ph_stretch()
        for key, val in self._rows:
            if key is not None:
                key.deleteLater()
            if val is not None:
                val.deleteLater()
        self._rows.clear()

    def _clear_ph_stretch(self):
        """撤掉占位态的顶部弹簧，让属性行回到顶部紧凑排列。"""
        if self._ph_stretch and self._holder_lay is not None:
            item = self._holder_lay.takeAt(0)
            del item
            self._ph_stretch = False

    def clear(self):
        """清空全部行并隐藏面板（同时使进行中的后台提取结果失效）。"""
        self._token += 1
        self._wipe_rows()
        self.setVisible(False)

    def set_placeholder(self, text):
        """显示提示文本（无选中时的引导文案，居中弱化显示）。"""
        self._token += 1
        self._wipe_rows()
        self._file_path = None
        self._path_lbl.setVisible(False)
        if text:
            lbl = QLabel(text)
            lbl.setProperty("role", "placeholder")
            lbl.setWordWrap(True)
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._grid.addWidget(lbl, 0, 0, 1, 2)
            self._rows.append((None, lbl))
        self.setVisible(bool(text))
        # 占位态：面板被拉高时把提示文案垂直居中，避免"文字贴顶、下面一大片空"
        if text:
            self._holder_lay.insertStretch(0, 1)
            self._ph_stretch = True

    def show_props(self, path, rows):
        """填充属性行（主线程，由信号触发）。"""
        self._token += 1
        self._wipe_rows()
        self.set_visible_helper(path, rows)

    def set_visible_helper(self, path, rows):
        """统一填充并显示面板；rows 为空则隐藏。"""
        if path:
            self._file_path = str(path)
            self._path_lbl.setToolTip(self._file_path)
            self._path_lbl.setVisible(True)
            self._elide_path()
        else:
            self._file_path = None
            self._path_lbl.setVisible(False)
        if not rows:
            self.setVisible(False)
            return
        for r, (name, value) in enumerate(rows):
            k = QLabel(str(name))
            k.setProperty("role", "caption")
            k.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse)
            v = QLabel(str(value))
            v.setWordWrap(True)
            v.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse)
            self._grid.addWidget(k, r, 0)
            self._grid.addWidget(v, r, 1)
            self._rows.append((k, v))
        self.setVisible(True)

    def _elide_path(self):
        """按当前可用宽度把路径压成单行省略文本（完整路径在 tooltip 里）。"""
        if not self._file_path:
            return
        avail = self.width() - 40 - self._title.sizeHint().width()
        avail = max(80, avail)
        self._path_lbl.setText(
            self._path_lbl.fontMetrics().elidedText(
                self._file_path, Qt.TextElideMode.ElideMiddle, avail))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide_path()

    def update_async(self, path):
        """异步提取并展示选中文件属性；快速连续选中时自动丢弃过期结果。"""
        self._token += 1  # 使上一个进行中的提取失效
        token = self._token
        t = threading.Thread(target=self._worker, args=(path, token), daemon=True)
        t.start()

    def _worker(self, path, token):
        try:
            rows = collect_file_properties(path)
        except Exception as e:
            logger.warning(f"属性提取线程异常：{path} - {e}")
            return
        if token != self._token:
            return  # 已有更新的选择，丢弃过期结果
        self._apply.emit(path, rows)
