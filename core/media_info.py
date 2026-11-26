# -*- coding: utf-8 -*-
"""
媒体元数据解析与对比引擎，移植自 MediaCompare_Final_V17.py 的 MediaInfoAnalyzer
"""

import os
import threading
from datetime import datetime
import logging

try:
    from pymediainfo import MediaInfo
except ImportError:
    MediaInfo = None

logger = logging.getLogger("dupfinder")

# MediaInfo.dll 原生库非线程安全：多个后台线程并发 parse_file 会访问冲突（0xC0000005）崩溃。
# 用模块级锁把所有 dll 调用串行化（覆盖 property_panel / media_compare / media_detail_dialog）。
_MEDIA_PARSE_LOCK = threading.Lock()

# 补充翻译：pymediainfo 实际暴露的是 snake_case 字段名（如 bit_rate_mode），
# 原字典里混入的一批 CamelCase 键（VideoFormat 等）永远命中不了。这里按真实字段补齐，
# 与 _build_translation_dict() 分开放，避免继续把两套命名混在同一个大字典里。
_EXTRA_TRANSLATIONS = {
    # ---- 常规 ----
    "bitrate": "比特率",
    "codec_id_url": "编码ID链接",
    "codecs_image": "图片编码",
    "codecs_video": "视频编码",
    "codecid_compatible": "兼容编码ID",
    "count": "轨道数量",
    "count_of_stream_of_this_kind": "同类轨道数量",
    "count_of_image_streams": "图片流数量",
    "count_of_video_streams": "视频流数量",
    "count_of_audio_streams": "音频流数量",
    "datasize": "数据大小",
    "encoder": "编码器",
    "file_creation_date__local": "文件创建日期（本地）",
    "file_last_modification_date": "文件最后修改日期",
    "file_last_modification_date__local": "文件最后修改日期（本地）",
    "folder_name": "所在文件夹",
    "headersize": "文件头大小",
    "footersize": "文件尾大小",
    "hw": "硬件解码器",
    "image_format_list": "图片格式列表",
    "image_format_withhint_list": "图片格式提示列表",
    "isstreamable": "支持流式播放",
    "maxrate": "最大码率",
    "overall_bit_rate_mode": "总码率模式",
    "te_is_reencode": "是否重编码",
    "commercial_name": "商业名称",
    "comapplequicktimeartwork": "Apple 封面图",
    "format_extensions_usually_used": "常用扩展名",
    "proportion_of_this_stream": "本流占比",
    "stream_identifier": "流标识",
    "video_format_withhint_list": "视频格式提示列表",
    # ---- 视频 ----
    "bit_rate_mode": "码率模式",
    "bits__pixel_frame": "每像素位数",
    "bits_pixel_frame": "每像素位数",
    "color_primaries": "色彩原色",
    "color_range": "色彩范围",
    "colour_description_present": "含色彩描述",
    "colour_description_present_source": "色彩描述来源",
    "colour_primaries_source": "色彩原色来源",
    "colour_range_source": "色彩范围来源",
    "matrix_coefficients": "矩阵系数",
    "matrix_coefficients_source": "矩阵系数来源",
    "transfer_characteristics": "传输特性",
    "transfer_characteristics_source": "传输特性来源",
    "stored_width": "存储宽度",
    "stored_height": "存储高度",
    "sampled_width": "采样宽度",
    "sampled_height": "采样高度",
    "buffer_size": "缓冲大小",
    "codec_configuration_box": "编码配置盒",
    "rotation": "旋转角度",
    "streamorder": "流顺序",
    "track_id": "轨道ID",
    "framerate_num": "帧率分子",
    "framerate_den": "帧率分母",
    "frame_rate_mode": "帧率模式",
    "maximum_bit_rate": "最大比特率",
    "format_settings__cabac": "CABAC 编码",
    "format_settings__reference_frames": "参考帧",
    # ---- 音频 ----
    "alternate_group": "备用组",
    "channel_layout": "声道布局",
    "channel_positions": "声道位置",
    "channel_s": "声道数",
    "format_additionalfeatures": "格式附加特性",
    "format_settings__sbr": "SBR 扩展",
    "samples_count": "采样数",
    "samples_per_frame": "每帧采样数",
    "source_delay": "源延迟",
    "source_delay_source": "源延迟来源",
    "source_duration": "源时长",
    "source_frame_count": "源帧数",
    "source_stream_size": "源流大小",
    "source_streamsize_proportion": "源流占比",
    "mdhd_duration": "MDHD 时长",
    "default": "默认轨道",
    # ---- 图片 ----
    "compression": "压缩方式",
    "format_settings_packing": "打包方式",
    # ---- 字幕 ----
    "text_codecs": "字幕编码",
    "text_format_list": "字幕格式列表",
    "text_format_withhint_list": "字幕格式提示列表",
    "count_of_events": "事件数量",
    "count_of_lines": "行数",
    "end_time": "结束时间",
    "maximum_count_of_lines_per_event": "每个事件最大行数",
    "minimum_duration_per_event": "每个事件最短时长",
    "forced": "强制字幕",
    "hearing_impaired": "听障辅助字幕",
}


class MediaInfoAnalyzer:
    """媒体信息分析器"""

    def __init__(self):
        self.translation_dict = self._build_translation_dict()
        self.translation_dict.update(_EXTRA_TRANSLATIONS)
        self.value_translation = self._build_value_translation()
    
    def _build_translation_dict(self):
        """构建属性名翻译字典"""
        return {
            # 基础信息
            "complete_name": "完整文件名",
            "file_name": "文件名",
            "file_extension": "文件扩展名",
            "file_size": "文件大小",
            "duration": "时长",
            "overall_bit_rate": "总比特率",
            "bit_rate": "比特率",
            "width": "宽度",
            "height": "高度",
            "pixel_aspect_ratio": "像素宽高比",
            "display_aspect_ratio": "显示宽高比",
            "frame_rate": "帧率",
            "frame_count": "帧数",
            "resolution": "分辨率",
            "color_space": "色彩空间",
            "chroma_subsampling": "色度采样",
            "bit_depth": "位深",
            "scan_type": "扫描类型",
            "stream_size": "流大小",
            "codec": "编码",
            "format": "格式",
            "format_info": "格式信息",
            "format_profile": "格式配置",
            "format_version": "格式版本",
            "format_settings": "格式设置",
            "format_settings_cabac": "CABAC编码",
            "format_settings_gop": "GOP设置",
            "format_settings_reference_frames": "参考帧",
            "format_url": "格式网址",
            "internet_media_type": "互联网媒体类型",
            "codec_id": "编码ID",
            "codec_id_info": "编码ID信息",
            "codec_id_hint": "编码ID提示",
            "codec_id_description": "编码ID描述",
            "time_base": "时间基准",
            "start_time": "开始时间",
            "encoded_date": "编码日期",
            "tagged_date": "标记日期",
            "writing_application": "编码应用",
            "writing_library": "编码库",
            "cover": "封面",
            "comment": "注释",
            "title": "标题",
            "album": "专辑",
            "track": "曲目",
            "artist": "艺术家",
            "performer": "表演者",
            "composer": "作曲者",
            "genre": "流派",
            "recorded_date": "录制日期",
            "encoded_by": "编码者",
            "actor": "演员",
            "director": "导演",
            "chapter": "章节",
            "language": "语言",
            "channel_layout": "声道布局",
            "sampling_rate": "采样率",
            "sampling_count": "采样数",
            "samples_per_frame": "每帧采样数",
            "compression_mode": "压缩模式",
            "delay": "延迟",
            "video_delay": "视频延迟",
            "audio_delay": "音频延迟",
            "replay_gain_gain": "回放增益",
            "replay_gain_peak": "回放峰值",
            "track_name": "轨道名称",
            "track_type": "轨道类型",
            "track_position": "轨道位置",
            "id": "ID",
            "count": "数量",
            "stream_order": "流顺序",
            "format_commercial": "商业格式",
            "codec_original": "原始编码",
            "interleave_duration": "交错时长",
            "interleave_preload_duration": "交错预载时长",
            "buffer_size": "缓冲区大小",
            "maximum_bit_rate": "最大比特率",
            "minimum_bit_rate": "最小比特率",
            "nominal_bit_rate": "标称比特率",
            "frame_rate_mode": "帧率模式",
            "frame_rate_minimum": "最小帧率",
            "frame_rate_maximum": "最大帧率",
            "frame_rate_original": "原始帧率",
            "scan_order": "扫描顺序",
            "bits_pixel_frame": "每像素帧位数",
            "colorimetry": "色度学",
            "matrix_coefficients": "矩阵系数",
            "transfer_characteristics": "传输特性",
            "default": "默认",
            "forced": "强制",
            "hearing_impaired": "听障辅助",
            "visual_impaired": "视障辅助",
            "original": "原始",
            "commentary": "评论",
            "dubbed": "配音",
            "lyrics": "歌词",
            "karaoke": "卡拉OK",
            "timed_text": "定时文本",
            "descriptions": "描述",
            "metadata": "元数据",
            "count_of_audio_streams": "音频流数量",
            "count_of_video_streams": "视频流数量",
            "count_of_text_streams": "字幕流数量",
            "count_of_menu_streams": "菜单流数量",
            "is_streamable": "可流化",
            "other_format": "其他格式",
            "other_bit_rate": "其他比特率",
            "other_duration": "其他时长",
            "other_file_size": "其他文件大小",
            "other_frame_rate": "其他帧率",
            "other_overall_bit_rate": "其他总比特率",
            "other_stream_size": "其他流大小",
            "other_kind_of_stream": "其他流类型",
            "other_id": "其他ID",
            "other_track_id": "其他轨道ID",
            "other_width": "其他宽度",
            "other_height": "其他高度",
            "other_language": "其他语言",
            "other_frame_rate_mode": "其他帧率模式",
            "other_maximum_frame_rate": "其他最大帧率",
            "other_minimum_frame_rate": "其他最小帧率",
            "other_rotation": "其他旋转",
            "other_scan_type": "其他扫描类型",
            "other_source_duration": "其他源时长",
            "other_bit_depth": "其他位深",
            "other_chroma_subsampling": "其他色度采样",
            "other_display_aspect_ratio": "其他显示宽高比",
            "other_delay": "其他延迟",
            "other_original": "其他原始",
            "other_forced": "其他强制",
            "other_default": "其他默认",
            "other_format_settings_cabac": "其他CABAC编码设置",
            "other_format_settings_reference_frames": "其他参考帧设置",
            "file_creation_date": "文件创建日期",
            "file_creation_date_local": "本地文件创建日期",
            "file_last_modification_date": "文件最后修改日期",
            "file_last_modification_date_local": "本地文件最后修改日期",
            "maximum_frame_rate": "最大帧率",
            "mdhd_duration": "MDHD时长",
            "minimum_frame_rate": "最小帧率",
            "proportion_of_this_stream": "此流比例",
            "rotation": "旋转",
            "sampled_height": "采样高度",
            "sampled_width": "采样宽度",
            "stream_identifier": "流标识符",
            "to_data": "数据对象",
            "kind_of_stream": "流类型",
            "source_duration": "源时长",
            "source_frame_count": "源帧数",
            "source_stream_size": "源流大小",
            "stream_streamsize_proportion": "流大小比例",
            "streamorder": "流顺序",
            "tagging": "标记",
            "track_id": "轨道ID",
            "delay_origin": "延迟来源",
            "encoded_library_name": "编码库名称",
            "encoded_library_version": "编码库版本",
            "framerate_den": "帧率分母",
            "framerate_num": "帧率分子",
            "framerate_original_den": "原始帧率分母",
            "framerate_original_num": "原始帧率分子",
            "original_frame_rate": "原始帧率",
            "unique_id": "唯一ID",
            "stream_size": "流大小",
            # 音频相关
            "audio_channels_total": "音频声道总数",
            "audio_codecs": "音频编码",
            "audio_format_list": "音频格式列表",
            "audio_format_withhint_list": "音频格式提示列表",
            "audio_language_list": "音频语言列表",
            "audio_language": "音频语言",
            "codecs_audio": "音频编码",
            "codecs_video": "视频编码",
            "codecid_compatible": "兼容编码ID",
            "codecid": "编码ID",
            "commercial_name": "商业名称",
            "commercial": "商业",
            "codec_compatible": "兼容编码",
            "codec_configuration_box": "编码配置框",
            "file_name_extension": "文件扩展名",
            "footersize": "页脚大小",
            "format_extensions_usually_used": "常用格式扩展名",
            "other_frame_rate": "其他帧率",
            "other_height": "其他高度",
            "other_language": "其他语言",
            "other_maximum_frame_rate": "其他最大帧率",
            "other_minimum_frame_rate": "其他最小帧率",
            "other_rotation": "其他旋转",
            "other_scan_type": "其他扫描类型",
            "other_source_duration": "其他源时长",
            "other_stream_size": "其他流大小",
            "other_track_id": "其他轨道ID",
            "other_width": "其他宽度",
            "proportion_of_this_stream": "此流比例",
            "sampled_height": "采样高度",
            "sampled_width": "采样宽度",
            "stream_identifier": "流标识符",
            "to_data": "数据对象",
            # 视频相关
            "video_format_list": "视频格式列表",
            "video_format_withhint_list": "视频格式提示列表",
            "video_language_list": "视频语言列表",
            "bits_pixel_frame": "每像素帧位数",
            "count_of_stream_of_this_kind": "此流的数量",
            "track": "轨道",
            "track_id": "轨道ID",
            "datasize": "数据大小",
            # 驼峰格式
            "CompleteName": "完整文件名",
            "FileName": "文件名",
            "FileExtension": "文件扩展名",
            "FileSize": "文件大小",
            "Duration": "时长",
            "OverallBitRate": "总比特率",
            "BitRate": "比特率",
            "Width": "宽度",
            "Height": "高度",
            "PixelAspectRatio": "像素宽高比",
            "DisplayAspectRatio": "显示宽高比",
            "FrameRate": "帧率",
            "FrameCount": "帧数",
            "Resolution": "分辨率",
            "ColorSpace": "色彩空间",
            "ChromaSubsampling": "色度采样",
            "BitDepth": "位深",
            "ScanType": "扫描类型",
            "StreamSize": "流大小",
            "Codec": "编码",
            "Format": "格式",
            "FormatInfo": "格式信息",
            "FormatProfile": "格式配置",
            "FormatVersion": "格式版本",
            "FormatSettings": "格式设置",
            "FormatSettingsCABAC": "CABAC编码",
            "FormatSettingsGOP": "GOP设置",
            "FormatSettingsReferenceFrames": "参考帧",
            "FormatUrl": "格式网址",
            "InternetMediaType": "互联网媒体类型",
            "CodecID": "编码ID",
            "CodecIDInfo": "编码ID信息",
            "CodecIDHint": "编码ID提示",
            "CodecIDDescription": "编码ID描述",
            "TimeBase": "时间基准",
            "StartTime": "开始时间",
            "EncodedDate": "编码日期",
            "TaggedDate": "标记日期",
            "WritingApplication": "编码应用",
            "WritingLibrary": "编码库",
            "Cover": "封面",
            "Comment": "注释",
            "Title": "标题",
            "Album": "专辑",
            "Artist": "艺术家",
            "Performer": "表演者",
            "Composer": "作曲者",
            "Genre": "流派",
            "RecordedDate": "录制日期",
            "EncodedBy": "编码者",
            "Actor": "演员",
            "Director": "导演",
            "Chapter": "章节",
            "Language": "语言",
            "ChannelLayout": "声道布局",
            "SamplingRate": "采样率",
            "SamplingCount": "采样数",
            "SamplesPerFrame": "每帧采样数",
            "CompressionMode": "压缩模式",
            "Delay": "延迟",
            "VideoDelay": "视频延迟",
            "AudioDelay": "音频延迟",
            "ReplayGainGain": "回放增益",
            "ReplayGainPeak": "回放峰值",
            "TrackName": "轨道名称",
            "TrackType": "轨道类型",
            "TrackPosition": "轨道位置",
            "IsStreamable": "可流化",
            "CountOfAudioStreams": "音频流数量",
            "CountOfVideoStreams": "视频流数量",
            "CountOfTextStreams": "字幕流数量",
            "CountOfMenuStreams": "菜单流数量",
            "KindOfStream": "流类型",
            "StreamIdentifier": "流标识符",
            "SampledHeight": "采样高度",
            "SampledWidth": "采样宽度",
            "ProportionOfThisStream": "此流比例",
            "CodecConfigurationBox": "编码配置框",
            "CommercialName": "商业名称",
            "Commercial": "商业",
            "CodecCompatible": "兼容编码",
            "OriginalFrameRate": "原始帧率",
            "AudioChannelsTotal": "音频声道总数",
            "AudioCodecs": "音频编码",
            "AudioFormatList": "音频格式列表",
            "AudioFormatWithhintList": "音频格式提示列表",
            "AudioLanguageList": "音频语言列表",
            "AudioLanguage": "音频语言",
            "CodecsAudio": "音频编码",
            "CodecsVideo": "视频编码",
            "CodecidCompatible": "兼容编码ID",
            "Codecid": "编码ID",
            "FileNameExtension": "文件扩展名",
            "Footersize": "页脚大小",
            "FormatExtensionsUsuallyUsed": "常用格式扩展名",
            "OtherFrameRate": "其他帧率",
            "OtherHeight": "其他高度",
            "OtherLanguage": "其他语言",
            "OtherMaximumFrameRate": "其他最大帧率",
            "OtherMinimumFrameRate": "其他最小帧率",
            "OtherRotation": "其他旋转",
            "OtherScanType": "其他扫描类型",
            "OtherSourceDuration": "其他源时长",
            "OtherStreamSize": "其他流大小",
            "OtherTrackId": "其他轨道ID",
            "OtherWidth": "其他宽度",
            # 视频相关驼峰格式
            "VideoFormatList": "视频格式列表",
            "VideoFormatWithhintList": "视频格式提示列表",
            "VideoLanguageList": "视频语言列表",
            "BitsPixelFrame": "每像素帧位数",
            "CountOfStreamOfThisKind": "此流的数量",
            "Track": "轨道",
            "TrackId": "轨道ID",
            "Datasize": "数据大小",
            # 新增的驼峰格式翻译
            "SourceDuration": "源时长",
            "SourceFrameCount": "源帧数",
            "SourceStreamSize": "源流大小",
            "StreamStreamSizeProportion": "流大小比例",
            "StreamOrder": "流顺序",
            "Tagging": "标记",
            "TrackId": "轨道ID",
            "DelayOrigin": "延迟来源",
            "EncodedLibraryName": "编码库名称",
            "EncodedLibraryVersion": "编码库版本",
            "FrameRateDen": "帧率分母",
            "FrameRateNum": "帧率分子",
            "FrameRateOriginalDen": "原始帧率分母",
            "FrameRateOriginalNum": "原始帧率分子",
            "UniqueId": "唯一ID",
            "StreamSize": "流大小",
            # 新增属性翻译
            "video_format": "视频格式",
            "audio_format": "音频格式",
            "audio_codec": "音频编码",
            "video_codec": "视频编码",
            "file_type": "文件类型",
            "file_format": "文件格式",
            "file_media_type": "文件媒体类型",
            "file_codec": "文件编码",
            "file_identifier": "文件标识符",
            "file_created_date": "文件创建日期",
            "file_modified_date": "文件修改日期",
            "file_accessed_date": "文件访问日期",
            "file_attributes": "文件属性",
            "file_checksum": "文件校验和",
            "file_compression": "文件压缩",
            "file_encrypted": "文件加密",
            "file_protected": "文件保护",
            "video_resolution": "视频分辨率",
            "video_quality": "视频质量",
            "video_bit_depth": "视频位深",
            "video_color_range": "视频色彩范围",
            "video_color_primaries": "视频色彩 primaries",
            "video_transfer_function": "视频传输函数",
            "video_matrix_coefficients": "视频矩阵系数",
            "video_scan_type": "视频扫描类型",
            "video_scan_order": "视频扫描顺序",
            "video_frame_rate": "视频帧率",
            "video_frame_count": "视频帧数",
            "video_duration": "视频时长",
            "video_bit_rate": "视频比特率",
            "video_max_bit_rate": "视频最大比特率",
            "video_min_bit_rate": "视频最小比特率",
            "video_stream_size": "视频流大小",
            "video_codec_id": "视频编码ID",
            "video_codec_info": "视频编码信息",
            "video_codec_settings": "视频编码设置",
            "audio_channels": "音频声道",
            "audio_sample_rate": "音频采样率",
            "audio_bit_depth": "音频位深",
            "audio_duration": "音频时长",
            "audio_bit_rate": "音频比特率",
            "audio_max_bit_rate": "音频最大比特率",
            "audio_min_bit_rate": "音频最小比特率",
            "audio_stream_size": "音频流大小",
            "audio_codec_id": "音频编码ID",
            "audio_codec_info": "音频编码信息",
            "audio_codec_settings": "音频编码设置",
            "text_format": "字幕格式",
            "text_codec": "字幕编码",
            "text_language": "字幕语言",
            "text_stream_size": "字幕流大小",
            "menu_format": "菜单格式",
            "menu_codec": "菜单编码",
            "menu_stream_size": "菜单流大小",
            "image_format": "图像格式",
            "image_codec": "图像编码",
            "image_width": "图像宽度",
            "image_height": "图像高度",
            "image_color_space": "图像色彩空间",
            "image_bit_depth": "图像位深",
            "image_compression": "图像压缩",
            "image_resolution": "图像分辨率",
            "image_stream_size": "图像流大小",
            # 驼峰格式新增
            "VideoFormat": "视频格式",
            "AudioFormat": "音频格式",
            "AudioCodec": "音频编码",
            "VideoCodec": "视频编码",
            "FileType": "文件类型",
            "FileFormat": "文件格式",
            "FileMediaType": "文件媒体类型",
            "FileCodec": "文件编码",
            "FileIdentifier": "文件标识符",
            "FileCreatedDate": "文件创建日期",
            "FileModifiedDate": "文件修改日期",
            "FileAccessedDate": "文件访问日期",
            "FileAttributes": "文件属性",
            "FileChecksum": "文件校验和",
            "FileCompression": "文件压缩",
            "FileEncrypted": "文件加密",
            "FileProtected": "文件保护",
            "VideoResolution": "视频分辨率",
            "VideoQuality": "视频质量",
            "VideoBitDepth": "视频位深",
            "VideoColorRange": "视频色彩范围",
            "VideoColorPrimaries": "视频色彩 primaries",
            "VideoTransferFunction": "视频传输函数",
            "VideoMatrixCoefficients": "视频矩阵系数",
            "VideoScanType": "视频扫描类型",
            "VideoScanOrder": "视频扫描顺序",
            "VideoFrameRate": "视频帧率",
            "VideoFrameCount": "视频帧数",
            "VideoDuration": "视频时长",
            "VideoBitRate": "视频比特率",
            "VideoMaxBitRate": "视频最大比特率",
            "VideoMinBitRate": "视频最小比特率",
            "VideoStreamSize": "视频流大小",
            "VideoCodecID": "视频编码ID",
            "VideoCodecInfo": "视频编码信息",
            "VideoCodecSettings": "视频编码设置",
            "AudioChannels": "音频声道",
            "AudioSampleRate": "音频采样率",
            "AudioBitDepth": "音频位深",
            "AudioDuration": "音频时长",
            "AudioBitRate": "音频比特率",
            "AudioMaxBitRate": "音频最大比特率",
            "AudioMinBitRate": "音频最小比特率",
            "AudioStreamSize": "音频流大小",
            "AudioCodecID": "音频编码ID",
            "AudioCodecInfo": "音频编码信息",
            "AudioCodecSettings": "音频编码设置",
            "TextFormat": "字幕格式",
            "TextCodec": "字幕编码",
            "TextLanguage": "字幕语言",
            "TextStreamSize": "字幕流大小",
            "MenuFormat": "菜单格式",
            "MenuCodec": "菜单编码",
            "MenuStreamSize": "菜单流大小",
            "ImageFormat": "图像格式",
            "ImageCodec": "图像编码",
            "ImageWidth": "图像宽度",
            "ImageHeight": "图像高度",
            "ImageColorSpace": "图像色彩空间",
            "ImageBitDepth": "图像位深",
            "ImageCompression": "图像压缩",
            "ImageResolution": "图像分辨率",
            "ImageStreamSize": "图像流大小",
        }
    
    def _build_value_translation(self):
        """构建值翻译字典"""
        return {
            "Yes": "是",
            "No": "否",
            "Progressive": "逐行",
            "Interlaced": "隔行",
            "Variable": "可变",
            "Constant": "恒定",
            "VFR": "可变帧率",
            "CFR": "恒定帧率",
            "VBR": "可变码率",
            "CBR": "恒定码率",
            "ABR": "平均码率",
            "Lossy": "有损",
            "Lossless": "无损",
            "English": "英语",
            "Japanese": "日语",
            "Chinese": "中文",
            "Korean": "韩语",
            "French": "法语",
            "German": "德语",
            "Spanish": "西班牙语",
            "Italian": "意大利语",
            "Russian": "俄语",
            "en": "英语",
            "ja": "日语",
            "zh": "中文",
            "ko": "韩语",
            "fr": "法语",
            "de": "德语",
            "es": "西班牙语",
            "it": "意大利语",
            "ru": "俄语",
            "Video": "视频",
            "Audio": "音频",
            "Text": "字幕",
            "General": "常规",
            "Chapters": "章节",
            "Image": "图像",
            "Menu": "菜单",
            "Baseline": "基线",
            "Main": "主规格",
            "High": "高规格",
            "Ultra": "超规格",
            "LC": "低复杂度",
            "HE": "高效率",
            "Stereo": "立体声",
            "Mono": "单声道",
            "5.1": "5.1声道",
            "7.1": "7.1声道",
            "YUV": "YUV色彩",
            "RGB": "RGB色彩",
            "4:2:0": "4:2:0",
            "4:2:2": "4:2:2",
            "4:4:4": "4:4:4",
            "8 bits": "8位",
            "10 bits": "10位",
            "12 bits": "12位",
            "16 bits": "16位",
            "Top": "顶场优先",
            "Bottom": "底场优先",
            "BT.601": "BT.601",
            "BT.709": "BT.709",
            "BT.2020": "BT.2020",
            "sRGB": "sRGB",
            "x264": "x264",
            "x265": "x265",
            "Lavc": "Lavc",
            "Lavf": "Lavf",
            "Matroska": "Matroska",
            "MPEG-4": "MPEG-4",
            "AVC": "AVC",
            "HEVC": "HEVC",
            "AAC": "AAC",
            "MP3": "MP3",
            "FLAC": "FLAC",
            "Vorbis": "Vorbis",
            "Opus": "Opus",
            "TrueHD": "TrueHD",
            "DTS": "DTS",
            "AC-3": "AC-3",
            # 新增值翻译
            "DTS-HD Master Audio": "DTS-HD Master Audio",
            "DTS-HD High Resolution Audio": "DTS-HD High Resolution Audio",
            "DTS Express": "DTS Express",
            "DTS-HD": "DTS-HD",
            "Dolby Digital Plus": "Dolby Digital Plus",
            "Dolby Atmos": "Dolby Atmos",
            "PCM": "PCM",
            "WAV": "WAV",
            "AIFF": "AIFF",
            "ALAC": "ALAC",
            "Vorbis": "Vorbis",
            "Opus": "Opus",
            "Speex": "Speex",
            "AAC LC": "AAC LC",
            "AAC HE": "AAC HE",
            "AAC HEv2": "AAC HEv2",
            "MP3": "MP3",
            "MP2": "MP2",
            "WMA": "WMA",
            "WMA Pro": "WMA Pro",
            "FLAC": "FLAC",
            "APE": "APE",
            "OGG": "OGG",
            "WebM": "WebM",
            "VP8": "VP8",
            "VP9": "VP9",
            "AV1": "AV1",
            "HEVC": "HEVC",
            "H.265": "H.265",
            "AVC": "AVC",
            "H.264": "H.264",
            "MPEG-2": "MPEG-2",
            "MPEG-1": "MPEG-1",
            "DivX": "DivX",
            "XviD": "XviD",
            "WMV": "WMV",
            "VC-1": "VC-1",
            "QuickTime": "QuickTime",
            "MOV": "MOV",
            "MP4": "MP4",
            "MKV": "MKV",
            "AVI": "AVI",
            "FLV": "FLV",
            "WebM": "WebM",
            "MP3": "MP3",
            "WAV": "WAV",
            "OGG": "OGG",
            "FLAC": "FLAC",
            "APE": "APE",
            "AAC": "AAC",
            "M4A": "M4A",
            "WMA": "WMA",
            "AIFF": "AIFF",
            "PNG": "PNG",
            "JPEG": "JPEG",
            "JPG": "JPG",
            "GIF": "GIF",
            "BMP": "BMP",
            "TIFF": "TIFF",
            "WebP": "WebP",
            "SVG": "SVG",
            "Yes": "是",
            "No": "否",
            "True": "是",
            "False": "否",
            "On": "开启",
            "Off": "关闭",
            "Enabled": "已启用",
            "Disabled": "已禁用",
            "Unknown": "未知",
            "Not applicable": "不适用",
            "N/A": "不适用",
            "None": "无",
            "Default": "默认",
            "Original": "原始",
            "Custom": "自定义",
            "Standard": "标准",
            "High Quality": "高质量",
            "Low Quality": "低质量",
            "Maximum": "最大",
            "Minimum": "最小",
            "Average": "平均",
            "Constant": "恒定",
            "Variable": "可变",
            "CBR": "恒定比特率",
            "VBR": "可变比特率",
            "ABR": "平均比特率",
            "Stereo": "立体声",
            "Mono": "单声道",
            "5.1": "5.1声道",
            "7.1": "7.1声道",
            "5.1.2": "5.1.2声道",
            "7.1.2": "7.1.2声道",
            "7.1.4": "7.1.4声道",
            "Atmos": "Atmos",
            "DTS:X": "DTS:X",
            "Progressive": "逐行",
            "Interlaced": "隔行",
            "Top Field First": "顶场优先",
            "Bottom Field First": "底场优先",
            "YUV 4:2:0": "YUV 4:2:0",
            "YUV 4:2:2": "YUV 4:2:2",
            "YUV 4:4:4": "YUV 4:4:4",
            "RGB": "RGB",
            "sRGB": "sRGB",
            "BT.601": "BT.601",
            "BT.709": "BT.709",
            "BT.2020": "BT.2020",
            "SMPTE 240M": "SMPTE 240M",
            "sRGB IEC61966-2.1": "sRGB IEC61966-2.1",
            "Rec. 601": "Rec. 601",
            "Rec. 709": "Rec. 709",
            "Rec. 2020": "Rec. 2020",
            "ITU-R BT.601": "ITU-R BT.601",
            "ITU-R BT.709": "ITU-R BT.709",
            "ITU-R BT.2020": "ITU-R BT.2020",
            "Linear": "线性",
            "Gamma 2.2": "Gamma 2.2",
            "Gamma 2.4": "Gamma 2.4",
            "Gamma 2.6": "Gamma 2.6",
            "PQ": "PQ",
            "HLG": "HLG",
            "SDR": "SDR",
            "HDR": "HDR",
            "HDR10": "HDR10",
            "HDR10+": "HDR10+",
            "Dolby Vision": "Dolby Vision",
            "Hybrid Log-Gamma": "Hybrid Log-Gamma",
            "Perceptual Quantizer": "Perceptual Quantizer",
            "Chinese": "中文",
            "English": "英语",
            "Japanese": "日语",
            "Korean": "韩语",
            "French": "法语",
            "German": "德语",
            "Spanish": "西班牙语",
            "Italian": "意大利语",
            "Russian": "俄语",
            "Portuguese": "葡萄牙语",
            "Dutch": "荷兰语",
            "Swedish": "瑞典语",
            "Norwegian": "挪威语",
            "Danish": "丹麦语",
            "Finnish": "芬兰语",
            "Polish": "波兰语",
            "Czech": "捷克语",
            "Hungarian": "匈牙利语",
            "Turkish": "土耳其语",
            "Arabic": "阿拉伯语",
            "Hebrew": "希伯来语",
            "Hindi": "印地语",
            "Thai": "泰语",
            "Vietnamese": "越南语",
            "Indonesian": "印尼语",
            "Malay": "马来语",
            "Filipino": "菲律宾语",
            "en": "英语",
            "zh": "中文",
            "ja": "日语",
            "ko": "韩语",
            "fr": "法语",
            "de": "德语",
            "es": "西班牙语",
            "it": "意大利语",
            "ru": "俄语",
            "pt": "葡萄牙语",
            "nl": "荷兰语",
            "sv": "瑞典语",
            "no": "挪威语",
            "da": "丹麦语",
            "fi": "芬兰语",
            "pl": "波兰语",
            "cs": "捷克语",
            "hu": "匈牙利语",
            "tr": "土耳其语",
            "ar": "阿拉伯语",
            "he": "希伯来语",
            "hi": "印地语",
            "th": "泰语",
            "vi": "越南语",
            "id": "印尼语",
            "ms": "马来语",
            "fil": "菲律宾语",
        }
    
    def parse_file(self, file_path):
        """分析文件并返回结构化数据"""
        if MediaInfo is None:
            return None
        
        try:
            # 原生 dll 调用全程持锁，避免多线程并发访问冲突
            with _MEDIA_PARSE_LOCK:
                media_info = MediaInfo.parse(file_path)
                return self._parse_media_info(media_info, os.path.basename(file_path))
        except Exception as e:
            print(f"分析文件失败: {e}")
            return None
    
    def _parse_media_info(self, media_info, filename):
        """解析 MediaInfo 对象"""
        result = {
            "filename": filename,
            "analysis_time": datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            "tracks": {}
        }
        
        for track in media_info.tracks:
            track_type = track.track_type
            # 标准化轨道类型名称
            if track_type == "Text":
                # 尝试更具体地识别字幕类型
                if hasattr(track, 'format') and str(track.format).lower() in ['srt', 'ass', 'ssa', 'sub', 'idx']:
                    track_type = "Subtitle"
                elif hasattr(track, 'kind_of_stream') and str(track.kind_of_stream).lower() == 'caption':
                    track_type = "Caption"
            elif track_type == "Menu":
                track_type = "Menu"
            elif track_type == "Image":
                track_type = "Image"
            elif track_type == "Data":
                track_type = "Data"
            
            if track_type not in result["tracks"]:
                result["tracks"][track_type] = {}
            
            for prop_name in dir(track):
                if prop_name.startswith('_'):
                    continue
                try:
                    value = getattr(track, prop_name)
                    if self._should_include(prop_name, value):
                        display_name = self.format_key(prop_name)
                        display_value = self.format_value(value, prop_name)
                        result["tracks"][track_type][display_name] = display_value
                except:
                    pass
        
        # 添加媒体类型检测
        self._detect_media_types(result)
        
        return result
    
    def _detect_media_types(self, result):
        """检测并添加媒体类型信息"""
        # 检测3D视频
        if "Video" in result["tracks"]:
            video_props = result["tracks"]["Video"]
            if any("3D" in str(value) for value in video_props.values()):
                if "3D Video" not in result["tracks"]:
                    result["tracks"]["3D Video"] = {}
                result["tracks"]["3D Video"]["3D 视频"] = "是"
        
        # 检测全景/VR视频
        if "Video" in result["tracks"]:
            video_props = result["tracks"]["Video"]
            if any(term in str(value).lower() for term in ['panorama', '360', 'vr', 'virtual reality'] for value in video_props.values()):
                if "Panorama" not in result["tracks"]:
                    result["tracks"]["Panorama"] = {}
                result["tracks"]["Panorama"]["全景视频"] = "是"
        
        # 检测HDR视频
        if "Video" in result["tracks"]:
            video_props = result["tracks"]["Video"]
            if any(term in str(value).lower() for term in ['hdr', 'high dynamic range', 'hdr10', 'dolby vision'] for value in video_props.values()):
                if "Video" in result["tracks"]:
                    result["tracks"]["Video"]["HDR"] = "是"
    
    def _should_include(self, prop_name, value):
        """判断是否应该包含该属性"""
        # 过滤空值
        if not value or value == "" or value is None:
            return False
        
        # 过滤内部方法和属性
        if prop_name in ['_data', '_media_info', 'to_data', 'track_type']:
            return False
        
        # 过滤过长的内部数据结构
        value_str = str(value)
        if len(value_str) > 500:
            return False
        
        # 过滤无意义的默认值
        if isinstance(value, (int, float)) and value == 0:
            return False
        
        # 过滤特定的无意义信息
        if "bound method" in value_str:
            return False
        
        # 过滤冗余信息
        if prop_name.startswith('other_') and "other" not in self.translation_dict:
            return False
        
        return True
    
    def format_key(self, key):
        """格式化属性名"""
        if key in self.translation_dict:
            return self.translation_dict[key]
        # MediaInfo 的部分字段用双下划线（如 format_settings__cabac），
        # 归一成单下划线后再查一次，避免显示成 "format settings  cabac"。
        normalized = key.replace("__", "_")
        if normalized != key and normalized in self.translation_dict:
            return self.translation_dict[normalized]
        
        # 处理混合格式，如 FormatSettingsCABAC
        if key.startswith('FormatSettings'):
            key = key.replace('FormatSettings', 'Format Settings ')
        
        # 处理其他驼峰格式
        formatted = ''
        for i, char in enumerate(key):
            if i > 0 and char.isupper() and key[i-1].islower():
                formatted += ' '
            formatted += char
        
        # 替换下划线
        formatted = formatted.replace("_", " ")
        
        return formatted
    
    def format_value(self, value, prop_name):
        """格式化值"""
        if "http://" in str(value) or "https://" in str(value):
            return value
        
        value_str = str(value)
        quantifiers = [
            "MB", "GB", "KB", "TB", "fps", "kbps", "Mbps", "Gbps",
            "Hz", "kHz", "MHz", "GHz", "ms", "s", "sec", "min", "hour",
            "bit", "bits", "Byte", "Bytes", "B", "pixel", "pixels", "px",
            "%", "CH", "ch", "CHS", "chs", "CH2", "ch2", "CH6", "ch6",
            "CH8", "ch8", "fps", "FPS", "Kbps", "Mbps", "Gbps"
        ]
        for q in quantifiers:
            if q in value_str:
                return value
        
        if value_str in self.value_translation:
            return self.value_translation[value_str]
        
        if value_str.startswith('[') and value_str.endswith(']'):
            try:
                import ast
                list_values = ast.literal_eval(value_str)
                translated = []
                for item in list_values:
                    item_str = str(item)
                    if item_str in self.value_translation:
                        translated.append(self.value_translation[item_str])
                    else:
                        translated.append(item_str)
                return str(translated)
            except:
                pass
        
        return value
    
    def compare_files(self, data1, data2):
        """对比两个文件的信息"""
        if not data1 or not data2:
            return None
        
        comparison = {
            "file1": data1,
            "file2": data2,
            "differences": []
        }
        
        # 对比每类轨道
        for track_type in set(list(data1["tracks"].keys()) + list(data2["tracks"].keys())):
            track1 = data1["tracks"].get(track_type, {})
            track2 = data2["tracks"].get(track_type, {})
            
            for key in set(list(track1.keys()) + list(track2.keys())):
                value1 = track1.get(key, "")
                value2 = track2.get(key, "")
                if value1 != value2:
                    comparison["differences"].append({
                        "track_type": track_type,
                        "property": key,
                        "value1": value1,
                        "value2": value2
                    })
        
        return comparison
    
    def get_file_type(self, data):
        """识别文件类型"""
        if not data or "tracks" not in data:
            return "Unknown"
        
        tracks = data["tracks"]
        has_video = "Video" in tracks
        has_audio = "Audio" in tracks
        has_image = "Image" in tracks
        
        if has_video:
            return "Video"
        elif has_image:
            return "Image"
        elif has_audio:
            return "Audio"
        else:
            return "Unknown"
    
    def calculate_similarity(self, data1, data2):
        """计算两个文件之间的属性相似度"""
        if not data1 or not data2:
            return 0.0
        
        # 首先检查文件类型
        type1 = self.get_file_type(data1)
        type2 = self.get_file_type(data2)
        
        # 如果文件类型不同，相似度较低
        if type1 != type2:
            return 0.3  # 不同类型文件的基础相似度
        
        # 根据文件类型选择关键属性
        if type1 == "Video":
            return self._calculate_video_similarity(data1, data2)
        elif type1 == "Audio":
            return self._calculate_audio_similarity(data1, data2)
        elif type1 == "Image":
            return self._calculate_image_similarity(data1, data2)
        else:
            return 0.0
    
    def _calculate_video_similarity(self, data1, data2):
        """计算视频文件的相似度"""
        video1 = data1["tracks"].get("Video", {})
        video2 = data2["tracks"].get("Video", {})
        
        # 关键属性
        key_properties = [
            ("宽度", 0.2),      # 权重
            ("高度", 0.2),
            ("帧率", 0.15),
            ("编码", 0.15),
            ("格式", 0.1),
            ("比特率", 0.1),
            ("位深", 0.05),
            ("色彩空间", 0.05)
        ]
        
        return self._calculate_property_similarity(video1, video2, key_properties)
    
    def _calculate_audio_similarity(self, data1, data2):
        """计算音频文件的相似度"""
        audio1 = data1["tracks"].get("Audio", {})
        audio2 = data2["tracks"].get("Audio", {})
        
        # 关键属性
        key_properties = [
            ("采样率", 0.3),
            ("声道布局", 0.2),
            ("编码", 0.2),
            ("比特率", 0.15),
            ("位深", 0.15)
        ]
        
        return self._calculate_property_similarity(audio1, audio2, key_properties)
    
    def _calculate_image_similarity(self, data1, data2):
        """计算图像文件的相似度"""
        image1 = data1["tracks"].get("Image", {})
        image2 = data2["tracks"].get("Image", {})
        
        # 关键属性
        key_properties = [
            ("宽度", 0.3),
            ("高度", 0.3),
            ("格式", 0.2),
            ("位深", 0.2)
        ]
        
        return self._calculate_property_similarity(image1, image2, key_properties)
    
    def _calculate_property_similarity(self, props1, props2, key_properties):
        """计算属性相似度"""
        total_weight = sum(weight for _, weight in key_properties)
        weighted_similarity = 0.0
        
        for prop_name, weight in key_properties:
            value1 = props1.get(prop_name, "")
            value2 = props2.get(prop_name, "")
            
            if value1 == value2 and value1 != "":
                # 属性值完全相同
                weighted_similarity += weight
            elif prop_name in ["宽度", "高度", "帧率", "采样率", "比特率"]:
                # 数值型属性，计算相对差异
                try:
                    val1 = float(str(value1).replace("fps", "").replace("Hz", "").replace("Kbps", "").replace("Mbps", "").strip())
                    val2 = float(str(value2).replace("fps", "").replace("Hz", "").replace("Kbps", "").replace("Mbps", "").strip())
                    if val1 > 0 and val2 > 0:
                        # 计算相对差异，差异越小相似度越高
                        diff = abs(val1 - val2) / max(val1, val2)
                        similarity = max(0, 1 - diff) * weight
                        weighted_similarity += similarity
                except:
                    pass
        
        return weighted_similarity / total_weight if total_weight > 0 else 0.0
