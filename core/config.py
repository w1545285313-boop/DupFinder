# -*- coding: utf-8 -*-
"""AppConfig 移植：config.json 读写 + 校验 + COLORS 明暗双主题色板。

与 44.py 的差异：缓存数据库路径加 _qt 后缀（与原版隔离，见 cache_db.py），
config.json 读旧写新（写前备份 .bak）。色板是唯一色源，UI 主题据此渲染 QSS。
"""
import os
import json
import shutil
import datetime
import logging

logger = logging.getLogger("dupfinder")

CONFIG_FILE = os.path.join(os.path.expanduser("~"), ".duplicate_finder", "config.json")

# 默认色板版本：调整 DEFAULT_CONFIG["COLORS"] 的任何颜色时 +1。
# 旧配置文件里存的是当时整套色板，load() 见到版本落后会整份换成新默认，
# 否则新配色对已经用过软件的人永远不生效（配置里没提供改色 UI，覆盖是安全的）。
# v3：统一到青系主色（原先 primary 是青、btn_primary_bg/title_color/选中底色是蓝，一屏两套品牌色）
# v4：按 WCAG 2.1 修对比度（主按钮白字 3.51→4.56、警告字 2.70→4.59、成功/定位按钮白字
#     4.12→5.13、次级文字 4.22→4.61；浅色系主色 #0097A7→#008292，深色系按钮 hover 收深）
COLORS_VERSION = 4

DEFAULT_CONFIG = {
    "COLORS_VERSION": COLORS_VERSION,
    "APP_TITLE": "重复文件查找工具",
    "DEFAULT_WINDOW_SIZE": "1400x850",
    "MIN_WINDOW_SIZE": [900, 700],
    "WINDOW_GEOMETRY": "",
    "DEFAULT_THREADS": 16,
    "MAX_THREADS": 32,
    "AUTO_TUNE_THREADS": True,   # 启动时按 CPU 核数自动回填 DEFAULT_THREADS（核数×2，上限 32）
    "EXTERNAL_DRIVE_THREADS": 4,
    "PAGE_SIZE": 20,
    "MD5_CHUNK_SIZE": 1048576,
    "MD5_BIG_FILE_THRESHOLD": 104857600,
    "MAX_THUMB_CACHE": 500,
    "THUMB_SIZE": [60, 40],
    "PREVIEW_SIZE": [400, 300],
    "VIDEO_EXTS": ['.mp4', '.mov', '.avi', '.flv', '.mkv', '.wmv', '.ts', '.mts', '.rm', '.rmvb', '.3gp', '.asf', '.vob'],
    "IMAGE_EXTS": ['.jpg', '.jpeg', '.png', '.bmp', '.gif', '.tiff', '.heic', '.heif', '.svg'],
    "SKIP_DIRS": ['System Volume Information', '$Recycle.Bin', '.git', '.svn', '__pycache__', 'node_modules', 'venv', 'env'],
    "SKIP_PATHS": ['C:\\Windows', 'C:\\Program Files', 'C:\\Program Files (x86)'],
    "ENABLE_GPU": True,
    "GPU_TYPE": "auto",
    "HWACCEL_METHOD": "auto",
    "DELETE_METHOD": "recycle",   # 全局删除方式：recycle 回收站（可撤销）/ permanent 永久删除
    # 删除前是否弹确认框。"不再提示"勾选后写进 config（而不是 sqlite），
    # 这样设置页「恢复默认设置」能把它一起复位，不会变成改不回来的单向门。
    # 回收站删除与永久删除**共用这一个开关**（用户明确选择的口径）：勾一次后两者都不再弹框。
    # 代价是永久删除（不可恢复）也会被免确认，属于用户知情选择，不要再单方面加回强制确认。
    "ASK_BEFORE_DELETE": True,
    # 鼠标操作（结果树文件行）：check=切换勾选，open=用默认程序打开，
    # explorer=在资源管理器中显示，select=仅选中，none=无操作。
    "MOUSE_ACTIONS": {
        "left_single": "check",
        "left_double": "open",
        "right_single": "explorer",
        "right_double": "explorer",
    },
    # 键盘快捷键（功能id → QKeySequence 字符串；空串=未绑定）。设置页「快捷键」区可自定义。
    # 范围 = 编辑/选择 + 结果操作。select_all=全选，invert=反选，strategy=选择策略，
    # delete=删除，undo=撤销，move=移动，export=导出，clear=清空结果，
    # check_selected=勾选选中文件，uncheck_selected=取消勾选，open=打开文件，
    # copy_path=复制路径，explorer=在资源管理器中显示，expand_all=展开全部，collapse_all=折叠全部。
    "SHORTCUTS": {
        "select_all": "Ctrl+A",
        "invert": "",
        "strategy": "",
        "delete": "Delete",
        "undo": "Ctrl+Z",
        "move": "",
        "export": "Ctrl+S",
        "clear": "",
        "check_selected": "",
        "uncheck_selected": "",
        "open": "",
        "copy_path": "",
        "explorer": "",
        "expand_all": "",
        "collapse_all": "",
    },
    "FROST_BACKDROP_ENABLED": False,     # 毛玻璃主题：False=透桌面(截屏模糊)，True=不透桌面(内置背景图)
    "FROST_BACKDROP_INDEX": 0,           # 毛玻璃主题：内置背景图序号 0-6
    "COLORS": {
        "light": {
            "primary": "#008292", "primary_hover": "#006E7C", "secondary": "#424242",
            "background": "#F4F5F7", "surface": "#FFFFFF", "surface_variant": "#F5F5F5",
            "error": "#D32F2F", "success": "#2E7D32", "warning": "#C84F00",
            "text_primary": "#212121", "text_secondary": "#6F6F6F", "divider": "#E0E0E0",
            "group_bg": "#E0F7FA", "group_header_bg": "#B2EBF2", "text_color": "#212121",
            "title_color": "#00707E", "row_even_bg": "#FAFAFA", "row_odd_bg": "#FFFFFF",
            "row_alt_bg": "#0A000000",
            "hover_bg": "#E0F7FA", "error_color": "#D32F2F", "btn_normal_bg": "#F0F0F0",
            "btn_primary_bg": "#008292", "btn_primary_hover": "#006E7C",
            "btn_danger_bg": "#D32F2F", "btn_located_bg": "#2E7D32",
            "btn_deleted_bg": "#9E9E9E", "btn_text_color": "#212121", "btn_primary_text": "#FFFFFF",
            "del_btn_bg": "#FFEBEE", "del_btn_highlight_bg": "#D32F2F", "max_file_bg": "#E8F5E9",
            "card_shadow": "#00000014", "accent": "#FF7043",
            # 浮层（菜单/下拉/提示）层级：比卡片更亮一档 + 略深描边，形成"浮在内容之上"的观感
            "elev_bg": "#FFFFFF", "elev_border": "#DADDE1"
        },
        "dark": {
            "primary": "#4DD0E1", "primary_hover": "#26C6DA", "secondary": "#B0BEC5",
            "background": "#121212", "surface": "#1E1E1E", "surface_variant": "#2D2D2D",
            "error": "#CF6679", "success": "#81C784", "warning": "#FFB74D",
            "text_primary": "#FFFFFF", "text_secondary": "#B0BEC5", "divider": "#424242",
            "group_bg": "#10394A", "group_header_bg": "#14485C", "text_color": "#FFFFFF",
            "title_color": "#4DD0E1", "row_even_bg": "#2D2D2D", "row_odd_bg": "#252525",
            "row_alt_bg": "#10FFFFFF",
            "hover_bg": "#17414F", "error_color": "#CF6679", "btn_normal_bg": "#2D2D2D",
            "btn_primary_bg": "#00838F", "btn_primary_hover": "#006E7C",
            "btn_danger_bg": "#D32F2F", "btn_located_bg": "#2E7D32",
            "btn_deleted_bg": "#616161", "btn_text_color": "#FFFFFF", "btn_primary_text": "#FFFFFF",
            "del_btn_bg": "#4E342E", "del_btn_highlight_bg": "#D32F2F", "max_file_bg": "#1B5E20",
            "card_shadow": "#00000000", "accent": "#FFB74D",
            "elev_bg": "#2A2A2A", "elev_border": "#3C3C3C"
        },
        # 毛玻璃·浅：由 light 派生，背景类色带 alpha（#AARRGGBB）。底层为模糊壁纸/内置背景图，
        # 内容区半透明叠加 → 全窗毛玻璃。文字/图标色保持不透明保证可读。alpha 实现时按截图微调。
        "frost_light": {
            "primary": "#008292", "primary_hover": "#006E7C", "secondary": "#424242",
            "background": "#A6F4F5F7", "surface": "#B8FFFFFF", "surface_variant": "#9EF5F5F5",
            "error": "#D32F2F", "success": "#2E7D32", "warning": "#C84F00",
            "text_primary": "#212121", "text_secondary": "#6F6F6F", "divider": "#6BE0E0E0",
            "group_bg": "#A8E0F7FA", "group_header_bg": "#B0B2EBF2", "text_color": "#212121",
            "title_color": "#00707E", "row_even_bg": "#A6FAFAFA", "row_odd_bg": "#B8FFFFFF",
            "row_alt_bg": "#0A000000",
            "hover_bg": "#A8E0F7FA", "error_color": "#D32F2F", "btn_normal_bg": "#B8F0F0F0",
            "btn_primary_bg": "#008292", "btn_primary_hover": "#006E7C",
            "btn_danger_bg": "#D32F2F", "btn_located_bg": "#2E7D32",
            "btn_deleted_bg": "#9E9E9E", "btn_text_color": "#212121", "btn_primary_text": "#FFFFFF",
            "del_btn_bg": "#B8FFEBEE", "del_btn_highlight_bg": "#D32F2F", "max_file_bg": "#B8E8F5E9",
            "card_shadow": "#00000014", "accent": "#FF7043",
            "elev_bg": "#FCFFFFFF", "elev_border": "#5CDADDE1"
        },
        # 毛玻璃·深：由 dark 派生，背景类色带 alpha。
        "frost_dark": {
            "primary": "#90CAF9", "primary_hover": "#64B5F6", "secondary": "#B0BEC5",
            "background": "#8C121212", "surface": "#A01E1E1E", "surface_variant": "#8C2D2D2D",
            "error": "#CF6679", "success": "#81C784", "warning": "#FFB74D",
            "text_primary": "#FFFFFF", "text_secondary": "#B0BEC5", "divider": "#5C424242",
            "group_bg": "#8C10394A", "group_header_bg": "#8C14485C", "text_color": "#FFFFFF",
            "title_color": "#4DD0E1", "row_even_bg": "#8C2D2D2D", "row_odd_bg": "#A0252525",
            "row_alt_bg": "#10FFFFFF",
            "hover_bg": "#8C17414F", "error_color": "#CF6679", "btn_normal_bg": "#8C2D2D2D",
            "btn_primary_bg": "#00838F", "btn_primary_hover": "#006E7C",
            "btn_danger_bg": "#D32F2F", "btn_located_bg": "#2E7D32",
            "btn_deleted_bg": "#616161", "btn_text_color": "#FFFFFF", "btn_primary_text": "#FFFFFF",
            "del_btn_bg": "#8C4E342E", "del_btn_highlight_bg": "#D32F2F", "max_file_bg": "#8C1B5E20",
            "card_shadow": "#00000000", "accent": "#FFB74D",
            "elev_bg": "#EE2A2A2A", "elev_border": "#703C3C3C"
        }
    },
    "FFMPEG_TIMEOUT": 5,
    "IMAGE_LOAD_TIMEOUT": 3,
    "FILE_ACCESS_TIMEOUT": 10,
    "UI_UPDATE_INTERVAL": 0.2,
    "ENABLE_AHASH_PRE_FILTER": True,
    "ENABLE_INCREMENTAL_SCAN": True,
    "THEME": "frost_light",
}

# 毛玻璃主题（无边框 + 半透明色板），与普通 light/dark 并列
FROST_THEMES = ("frost_light", "frost_dark")

_INT_RANGES = {
    'DEFAULT_THREADS': (1, 64), 'MAX_THREADS': (1, 64), 'EXTERNAL_DRIVE_THREADS': (1, 32),
    'PAGE_SIZE': (1, 1000), 'MD5_CHUNK_SIZE': (1024, 1024 * 1024 * 1024),
    'MD5_BIG_FILE_THRESHOLD': (1024, 1024 * 1024 * 1024 * 10),
    'MAX_THUMB_CACHE': (10, 10000), 'FFMPEG_TIMEOUT': (1, 300),
    'IMAGE_LOAD_TIMEOUT': (1, 60), 'FILE_ACCESS_TIMEOUT': (1, 60),
}


def _validate(config):
    """校验配置；返回非法键列表（不抛异常，调用方逐键回退而非全盘丢弃）。"""
    bad = []
    for key, (lo, hi) in _INT_RANGES.items():
        if key in config and not (isinstance(config[key], int) and lo <= config[key] <= hi):
            bad.append(key)
    for key in ['APP_TITLE', 'DEFAULT_WINDOW_SIZE', 'WINDOW_GEOMETRY']:
        if key in config and not isinstance(config[key], str):
            bad.append(key)
    for key in ['VIDEO_EXTS', 'IMAGE_EXTS', 'SKIP_DIRS', 'SKIP_PATHS', 'MIN_WINDOW_SIZE']:
        if key in config and not isinstance(config[key], list):
            bad.append(key)
    for key in ['ENABLE_GPU', 'ENABLE_AHASH_PRE_FILTER', 'ENABLE_INCREMENTAL_SCAN']:
        if key in config and not isinstance(config[key], bool):
            bad.append(key)
    if 'MOUSE_ACTIONS' in config:
        if not isinstance(config['MOUSE_ACTIONS'], dict):
            bad.append('MOUSE_ACTIONS')
        else:
            for gid, act in config['MOUSE_ACTIONS'].items():
                if not isinstance(act, str):
                    bad.append('MOUSE_ACTIONS')
                    break
    if 'COLORS' in config:
        if not isinstance(config['COLORS'], dict):
            bad.append('COLORS')
    return bad


def load():
    """读取配置：默认值 + 磁盘覆盖，逐键校验，非法项回退默认（不整体丢弃）。"""
    config = dict(DEFAULT_CONFIG)
    config['COLORS'] = {k: dict(v) for k, v in DEFAULT_CONFIG['COLORS'].items()}
    try:
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                disk = json.load(f)
            if isinstance(disk, dict):
                for k, v in disk.items():
                    if k == 'COLORS' and isinstance(v, dict):
                        # 色板版本落后 → 直接丢弃旧配色，用新默认整套覆盖。
                        # 版本号本身可能被手改成 "2.0"/"v2"/数组，int() 抛异常会把整个
                        # load 拖进外层 except、静默丢弃全部磁盘配置，这里单独兜住。
                        try:
                            disk_ver = int(disk.get('COLORS_VERSION') or 0)
                        except (TypeError, ValueError):
                            disk_ver = 0
                        if disk_ver < COLORS_VERSION:
                            continue
                        # 逐主题逐键合并：旧版 config 可能只存了部分色键，
                        # 必须保留默认色板的完整键集合
                        merged = {}
                        for theme_name, theme_colors in DEFAULT_CONFIG['COLORS'].items():
                            base = dict(DEFAULT_CONFIG['COLORS'][theme_name])
                            if theme_name in v and isinstance(v[theme_name], dict):
                                base.update(v[theme_name])
                            merged[theme_name] = base
                        config['COLORS'] = merged
                    elif k == 'COLORS_VERSION':
                        continue  # 版本号始终以代码里的当前值为准
                    elif k == 'SHORTCUTS' and isinstance(v, dict):
                        # 逐键合并：保证功能键集合完整（旧配置可能缺键），值非法时回退默认
                        merged = {}
                        for sid, default in DEFAULT_CONFIG['SHORTCUTS'].items():
                            if sid in v and isinstance(v[sid], str):
                                merged[sid] = v[sid]
                            else:
                                merged[sid] = default
                        config['SHORTCUTS'] = merged
                    elif k == 'MOUSE_ACTIONS' and isinstance(v, dict):
                        # 逐键合并：旧配置可能只存了部分手势，值非法时回退默认
                        merged = {}
                        for gid, default in DEFAULT_CONFIG['MOUSE_ACTIONS'].items():
                            if gid in v and isinstance(v[gid], str):
                                merged[gid] = v[gid]
                            else:
                                merged[gid] = default
                        config['MOUSE_ACTIONS'] = merged
                    elif k in config:
                        config[k] = v
                # 逐键回退非法项：单键非法只回退该键为默认，保留其余合法设置
                for key in _validate(config):
                    if key == 'COLORS':
                        config['COLORS'] = {k: dict(v) for k, v in DEFAULT_CONFIG['COLORS'].items()}
                    else:
                        config[key] = DEFAULT_CONFIG.get(key)
                    logger.warning("配置项 %s 非法，已回退默认", key)
    except Exception as e:
        # 以前这里是 except: pass —— 配置文件里任何一处解析问题都会让全部设置
        # 静默回退默认，用户完全无感。至少留一条日志便于排查。
        logger.error("读取配置失败，已回退全部默认值：%s", e)
    return config


def save(config):
    """写回配置：先备份旧文件再原子写入。失败写日志并返回 False。"""
    tmp = CONFIG_FILE + ".tmp"
    try:
        os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
        if os.path.exists(CONFIG_FILE):
            shutil.copy2(CONFIG_FILE, CONFIG_FILE + ".bak")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CONFIG_FILE)
        return True
    except Exception as e:
        logger.error("保存配置失败：%s", e)
        # 失败时清掉半截 tmp：留着会让下次排查误以为"已经写过一版"
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False


def update(**kwargs):
    cfg = load()
    cfg.update(kwargs)
    save(cfg)
    return cfg
