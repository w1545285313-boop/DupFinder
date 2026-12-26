# -*- coding: utf-8 -*-
"""扫描历史读写（从 44.py 原样移植）。"""
import json
import os
import logging

from core.fileutils import get_history_file, format_file_size

logger = logging.getLogger("dupfinder")


def load_scan_history():
    history_file = get_history_file()
    try:
        if os.path.exists(history_file):
            file_size = os.path.getsize(history_file)
            if file_size > 10 * 1024 * 1024:  # 10MB
                logger.warning(f"扫描历史文件过大 ({format_file_size(file_size)})，将重置")
                return []

            with open(history_file, 'r', encoding='utf-8') as f:
                history = json.load(f)

            if not isinstance(history, list):
                logger.warning("扫描历史文件格式错误，将重置")
                return []

            cleaned_history = []
            for record in history:
                if isinstance(record, dict):
                    valid_folders = [f for f in record.get("folders", []) if os.path.exists(f)]
                    if valid_folders:
                        record["folders"] = valid_folders
                        cleaned_history.append(record)
            history = cleaned_history[-5:]
            return history
    except json.JSONDecodeError as e:
        logger.error(f"扫描历史文件格式错误：{e}", exc_info=True)
        return []
    except Exception as e:
        logger.error(f"加载扫描历史失败：{e}", exc_info=True)
    return []


def save_scan_history(record):
    try:
        # 直接写入新记录，不读取旧记录，避免大文件读取
        record = dict(record)
        record.pop('duplicates', None)
        record.pop('file_states', None)

        # 限制记录大小
        max_record_size = 1024 * 1024  # 1MB
        temp_json = json.dumps(record, ensure_ascii=False, indent=2)
        if len(temp_json) > max_record_size:
            logger.warning("扫描记录过大，将只保留基本信息")
            record = {
                "time": record.get('time'),
                "folders": record.get('folders', [])[:3],  # 只保留前3个文件夹
                "folder_count": record.get('folder_count', 0),
                "file_count": record.get('file_count', 0),
                "dup_groups": record.get('dup_groups', 0),
                "release_size": record.get('release_size', 0),
                "mode": record.get('mode'),
                "thread_count": record.get('thread_count', 0)
            }

        # 读取现有历史并限制数量
        history = []
        history_file = get_history_file()
        if os.path.exists(history_file):
            try:
                file_size = os.path.getsize(history_file)
                if file_size < 5 * 1024 * 1024:  # 小于5MB才读取
                    with open(history_file, 'r', encoding='utf-8') as f:
                        history = json.load(f)
                        if not isinstance(history, list):
                            history = []
            except Exception:
                history = []

        # 添加新记录并限制数量
        history.append(record)
        if len(history) > 5:
            history = history[-5:]

        # 控制文件大小，确保不超过10MB
        temp_json = json.dumps(history, ensure_ascii=False, indent=2)
        if len(temp_json) > 10 * 1024 * 1024:  # 10MB
            logger.warning("扫描历史文件过大，将只保留最近3条记录")
            history = history[-3:]

        # 原子写：先写同目录临时文件再 os.replace 顶替。
        # 原来是 open('w') 直接截断再 json.dump——写到一半断电/崩溃就留下半个 JSON，
        # 下次启动整份历史读不出来（except 里只记日志，用户看到的是历史全空）。
        tmp_file = history_file + ".tmp"
        with open(tmp_file, 'w', encoding='utf-8') as f:
            json.dump(history, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_file, history_file)
        logger.info(f"保存扫描历史成功：{record.get('time')}")
    except Exception as e:
        logger.error(f"保存扫描历史失败：{e}", exc_info=True)
