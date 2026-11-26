# -*- coding: utf-8 -*-
"""sqlite3 增量缓存库（从 44.py 移植）。

差异：数据库文件加 _qt 后缀，与 tkinter 原版隔离，避免双版本互相污染。
"""
import os
import sqlite3
import time
import logging

logger = logging.getLogger("dupfinder")


def get_cache_db_path():
    cache_dir = os.path.join(os.path.expanduser("~"), ".duplicate_finder")
    if not os.path.exists(cache_dir):
        os.makedirs(cache_dir)
    return os.path.join(cache_dir, "file_cache_qt.db")


# 解码器缓存版本：GPU 硬解切换式改动会改变视频 phash，版本变化时一次性清空旧缓存，
# 避免旧软解 hash 与新硬解 hash 混用导致漏判。
DECODER_CACHE_VERSION = "1"


def init_cache_db():
    db_path = get_cache_db_path()
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute('''
        CREATE TABLE IF NOT EXISTS file_cache (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_path TEXT UNIQUE,
            file_size INTEGER,
            modification_time INTEGER,
            hash_value TEXT,
            feature_id TEXT,
            scan_time INTEGER
        )
        ''')
        cursor.execute('''CREATE INDEX IF NOT EXISTS idx_file_path ON file_cache(file_path)''')
        cursor.execute('''
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
        ''')
        # 解码器版本失效：已存版本与当前常量不一致则清空缓存并更新版本标记
        cursor.execute('SELECT value FROM settings WHERE key = ?', ('DECODER_CACHE_VERSION',))
        row = cursor.fetchone()
        stored = row[0] if row else None
        if stored != DECODER_CACHE_VERSION:
            cursor.execute('DELETE FROM file_cache')
            cursor.execute(
                'INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)',
                ('DECODER_CACHE_VERSION', DECODER_CACHE_VERSION),
            )
            logger.info("解码器缓存版本升级，已清空视频特征缓存")
        conn.commit()
        conn.close()
        logger.info(f"缓存数据库初始化成功: {db_path}")
    except Exception as e:
        logger.error(f"初始化缓存数据库失败: {e}")


def get_cache_connection():
    db_path = get_cache_db_path()
    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn
    except Exception as e:
        logger.error(f"连接缓存数据库失败: {e}")
        return None


# ---------------------------------------------------------------- settings 表
# 持久化 UI 运行状态（上次页面/选中文件夹/模式等 key-value），供启动时恢复。
# 值统一以 JSON 字符串存储，结构可扩展。

def set_setting(key: str, value):
    """写入一条运行设置（任意 JSON 可序列化对象）。"""
    import json
    conn = get_cache_connection()
    if not conn:
        return False
    try:
        cursor = conn.cursor()
        cursor.execute(
            'INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)',
            (key, json.dumps(value, ensure_ascii=False)),
        )
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        logger.error(f"写入设置失败: {key} - {e}")
        conn.close()
        return False


def get_setting(key: str, default=None):
    """读取一条运行设置；不存在或解析失败返回 default。"""
    import json
    conn = get_cache_connection()
    if not conn:
        return default
    try:
        cursor = conn.cursor()
        cursor.execute('SELECT value FROM settings WHERE key = ?', (key,))
        row = cursor.fetchone()
        conn.close()
        if row is None:
            return default
        return json.loads(row['value'])
    except Exception as e:
        logger.error(f"读取设置失败: {key} - {e}")
        conn.close()
        return default


def get_cache_entry(file_path):
    conn = get_cache_connection()
    if not conn:
        return None
    try:
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM file_cache WHERE file_path = ?', (file_path,))
        row = cursor.fetchone()
        conn.close()
        return dict(row) if row else None
    except Exception as e:
        logger.error(f"读取缓存失败: {file_path} - {e}")
        conn.close()
        return None


def set_cache_entry(file_path, file_size, modification_time, hash_value, feature_id):
    conn = get_cache_connection()
    if not conn:
        return False
    try:
        cursor = conn.cursor()
        scan_time = int(time.time())
        cursor.execute('''
        UPDATE file_cache
        SET file_size = ?, modification_time = ?, hash_value = ?, feature_id = ?, scan_time = ?
        WHERE file_path = ?
        ''', (file_size, modification_time, hash_value, feature_id, scan_time, file_path))
        if cursor.rowcount == 0:
            cursor.execute('''
            INSERT INTO file_cache (file_path, file_size, modification_time, hash_value, feature_id, scan_time)
            VALUES (?, ?, ?, ?, ?, ?)
            ''', (file_path, file_size, modification_time, hash_value, feature_id, scan_time))
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        logger.error(f"写入缓存失败: {file_path} - {e}")
        conn.close()
        return False


def delete_cache_entry(file_path):
    conn = get_cache_connection()
    if not conn:
        return False
    try:
        cursor = conn.cursor()
        cursor.execute('DELETE FROM file_cache WHERE file_path = ?', (file_path,))
        conn.commit()
        conn.close()
        return True
    except Exception as e:
        logger.error(f"删除缓存失败: {file_path} - {e}")
        conn.close()
        return False


def clear_cache():
    conn = get_cache_connection()
    if not conn:
        return False
    try:
        cursor = conn.cursor()
        cursor.execute('DELETE FROM file_cache')
        conn.commit()
        conn.close()
        logger.info("缓存已清空")
        return True
    except Exception as e:
        logger.error(f"清空缓存失败: {e}")
        conn.close()
        return False


def get_all_cache_entries():
    conn = get_cache_connection()
    if not conn:
        return {}
    try:
        cursor = conn.cursor()
        # 只取用得到的列，且返回 tuple 而不是 dict：十万级文件时每行 Row→dict
        # 的转换与重复键会多占 100MB 量级内存、多花数百毫秒。
        cursor.execute(
            'SELECT file_path, file_size, modification_time, hash_value, feature_id '
            'FROM file_cache')
        rows = cursor.fetchall()
        conn.close()
        # 键统一 normpath 规范化：旧版本可能写入混合分隔符路径（C:/xxx\yyy），
        # 与扫描器规范化的纯反斜杠路径失配会导致增量缓存全部失效、全量重算。
        # 规范化后再作为查询键，老缓存即可被新扫描直接命中。
        return {os.path.normpath(r[0]): (r[1], r[2], r[3], r[4]) for r in rows}
    except Exception as e:
        logger.error(f"获取全部缓存失败: {e}")
        conn.close()
        return {}
