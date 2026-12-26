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
    # exist_ok=True：扫描线程池首次并发调用时，原来的 exists() 判断会 TOCTOU，
    # 两个线程同时 makedirs 会抛 FileExistsError，而它在 get_cache_connection
    # 的 try 之外，会直接把扫描线程带走。
    os.makedirs(cache_dir, exist_ok=True)
    return os.path.join(cache_dir, "file_cache_qt.db")


# 解码器缓存版本：GPU 硬解切换式改动会改变视频 phash，版本变化时一次性清空旧缓存，
# 避免旧软解 hash 与新硬解 hash 混用导致漏判。
DECODER_CACHE_VERSION = "1"


def _create_file_cache_table(cursor):
    """当前表结构：一个路径可以按"查重模式"存多行（(file_path, feature_id) 唯一）。

    旧结构是 `file_path TEXT UNIQUE` 单槽 —— 一个路径只能放一种模式的 hash，
    用 phash 扫一遍会把 md5 那行原地覆盖，切回 md5 就全量重算。

    mtime_ns 是 v83 新增的纳秒时间戳：秒级 mtime 会把同一秒内的两次改写判成
    "文件没变"，从而复用旧 hash 造成误报重复。老行该列为 NULL，读取侧按旧口径
    （秒）灰度兼容，不做一次性失效。
    """
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS file_cache (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        file_path TEXT NOT NULL,
        file_size INTEGER,
        modification_time INTEGER,
        mtime_ns INTEGER,
        hash_value TEXT,
        feature_id TEXT NOT NULL,
        scan_time INTEGER,
        UNIQUE (file_path, feature_id)
    )
    ''')
    cursor.execute('''CREATE INDEX IF NOT EXISTS idx_file_path ON file_cache(file_path)''')
    cursor.execute(
        '''CREATE INDEX IF NOT EXISTS idx_path_fid ON file_cache(file_path, feature_id)''')


def _table_columns(cursor, table):
    """表的列名集合（不猜 DDL 文本，交给 SQLite 自己答）。"""
    return [r[1] for r in cursor.execute(f"PRAGMA table_info({table})")]


def _single_col_unique_indexes(cursor, table):
    """返回该表上"只有一列"的唯一索引列组合，如 [("file_path",)]。

    旧实现靠 `"file_path TEXT UNIQUE" in ddl` 子串匹配：DDL 里多一个空格或换行
    就漏检，然后新 UPSERT 打到旧的单列 UNIQUE 表上，每批抛
    `ON CONFLICT clause does not match any PRIMARY KEY or UNIQUE constraint`，
    缓存静默停写。PRAGMA 读的是真实索引结构，排版变化不影响判断。
    """
    out = []
    try:
        for row in cursor.execute(f"PRAGMA index_list({table})"):
            if not row[2]:          # unique 标志
                continue
            cols = tuple(r[2] for r in cursor.execute(f"PRAGMA index_info({row[1]})"))
            out.append(cols)
    except Exception as e:
        logger.warning(f"读取索引信息失败：{e}")
    return out


def _migrate_file_cache(cursor):
    """把旧结构迁到 (file_path, feature_id) 复合唯一，并补齐 mtime_ns 列。

    1) 单列 UNIQUE 旧表 → 复合唯一：四步（RENAME/CREATE/INSERT/DROP）包在**一个事务**
       里，中途任何一步失败整体回滚，不会留下"旧表已改名、新表还是空的"孤儿状态；
    2) 更早的旧表缺 feature_id 列 → 迁的时候不引用该列，用 'legacy' 兜底；
    3) 已在复合唯一结构上 → 只补列与索引，幂等。
    """
    cursor.execute('SELECT sql FROM sqlite_master WHERE type = ? AND name = ?',
                   ('table', 'file_cache'))
    row = cursor.fetchone()
    if not row:
        _create_file_cache_table(cursor)
        return

    cols = _table_columns(cursor, 'file_cache')
    legacy = ("file_path",) in _single_col_unique_indexes(cursor, 'file_cache')

    if not legacy:
        if 'mtime_ns' not in cols:
            cursor.execute('ALTER TABLE file_cache ADD COLUMN mtime_ns INTEGER')
            logger.info("缓存表补齐 mtime_ns 列（纳秒时间戳，旧行保持 NULL 走灰度兼容）")
        _create_file_cache_table(cursor)   # 补齐索引
        return

    logger.info("缓存表结构升级：file_path 单列唯一 → (file_path, feature_id) 复合唯一")
    has_fid = 'feature_id' in cols
    has_ns = 'mtime_ns' in cols
    if not has_fid:
        logger.warning("旧缓存表缺少 feature_id 列，迁移时按 'legacy' 归类")

    try:
        cursor.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError:
        # 外面已有事务在开，先落盘再开自己的
        cursor.connection.commit()
        cursor.execute("BEGIN IMMEDIATE")
    try:
        cursor.execute('ALTER TABLE file_cache RENAME TO file_cache_legacy')
        _create_file_cache_table(cursor)
        need = ('file_path', 'file_size', 'modification_time', 'hash_value', 'scan_time')
        missing = [c for c in need if c not in cols]
        if missing:
            raise RuntimeError(f"旧缓存表缺少必需列 {missing}，中止迁移")
        fid_expr = "COALESCE(feature_id, 'legacy')" if has_fid else "'legacy'"
        cursor.execute(f'''
        INSERT OR IGNORE INTO file_cache
            (file_path, file_size, modification_time, hash_value, feature_id, scan_time)
        SELECT file_path, file_size, modification_time, hash_value,
               {fid_expr}, scan_time
        FROM file_cache_legacy
        ''')
        if has_ns:
            # 老表若本来就带纳秒列，一并搬过去（不丢精度）
            cursor.execute('''
            UPDATE file_cache SET mtime_ns = (
                SELECT l.mtime_ns FROM file_cache_legacy l
                WHERE l.file_path = file_cache.file_path)
            WHERE mtime_ns IS NULL
            ''')
        cursor.execute('DROP TABLE file_cache_legacy')
        cursor.execute("COMMIT")
    except Exception:
        try:
            cursor.execute("ROLLBACK")
        except Exception:
            pass
        logger.error("缓存表迁移失败，已回滚，旧表保持原样（下次启动会重试）")
        raise


def init_cache_db():
    db_path = get_cache_db_path()
    conn = None
    try:
        conn = _tune_connection(sqlite3.connect(db_path))
        cursor = conn.cursor()
        # settings 先建：缓存表迁移要用它记版本标记
        cursor.execute('''
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
        ''')
        _migrate_file_cache(cursor)
        # 解码器版本失效：已存版本与当前常量**不一致**才清空缓存并更新版本标记。
        # 注意「没有标记」（旧库首次升级）不等于「版本换代」—— 那是新库或老库刚迁移完，
        # 行已经是当前结构，删掉纯属白扔用户缓存（20,890 行会全没了）。只补标记。
        cursor.execute('SELECT value FROM settings WHERE key = ?', ('DECODER_CACHE_VERSION',))
        row = cursor.fetchone()
        stored = row[0] if row else None
        if stored is None:
            cursor.execute(
                'INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)',
                ('DECODER_CACHE_VERSION', DECODER_CACHE_VERSION),
            )
            logger.info("缓存库首次初始化/结构升级完成，已记录解码器缓存版本")
        elif stored != DECODER_CACHE_VERSION:
            cursor.execute('DELETE FROM file_cache')
            cursor.execute(
                'INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)',
                ('DECODER_CACHE_VERSION', DECODER_CACHE_VERSION),
            )
            logger.info("解码器缓存版本升级，已清空视频特征缓存")
        conn.commit()
        logger.info(f"缓存数据库初始化成功: {db_path}")
    except Exception as e:
        # 迁移失败已在 _migrate_file_cache 内回滚；这里只记录，不静默继续写坏数据
        logger.error(f"初始化缓存数据库失败: {e}", exc_info=True)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _tune_connection(conn):
    """统一连接参数。全仓原来零 PRAGMA，等于默认 rollback journal + FULL 同步：
    每次 commit 都要 fsync，多线程写缓存时还会互相撞 "database is locked"。
    WAL + NORMAL 是 SQLite 官方推荐的多读单写组合，掉电最坏丢最后一个事务（缓存可重建），
    对"缓存库"这种可丢失数据是正确取舍。busy_timeout 让撞锁的线程排队而不是立刻报错。
    """
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA temp_store=MEMORY")
    except Exception as e:
        logger.warning(f"设置 SQLite PRAGMA 失败（不影响功能，只是变慢）: {e}")
    return conn


def get_cache_connection():
    db_path = get_cache_db_path()
    try:
        conn = _tune_connection(sqlite3.connect(db_path))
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


def clear_cache(vacuum=False):
    """清空查重缓存（file_cache 表）。

    只清 file_cache，不动 settings 表 —— 上次文件夹/模式/页面/折叠状态也存在这个库。
    vacuum=True 时 VACUUM + WAL checkpoint 把文件空间还回去：只 DELETE 的话
    .db 文件大小不会变（页留在 freelist），看着像没删。
    """
    conn = get_cache_connection()
    if not conn:
        return False
    ok = False
    try:
        cursor = conn.cursor()
        cursor.execute('DELETE FROM file_cache')
        conn.commit()
        if vacuum:
            try:
                conn.execute('VACUUM')
                conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            except Exception as e:
                logger.warning(f"清空缓存后 VACUUM 失败（数据已删）: {e}")
        ok = True
        logger.info("缓存已清空")
    except Exception as e:
        logger.error(f"清空缓存失败: {e}")
    finally:
        try:
            conn.close()
        except Exception:
            pass
    return ok


def get_cache_entries(paths, feature_prefix=None, chunk=900):
    """按路径批量取缓存行：返回 {path: (size, mtime_sec, hash_value, mtime_ns)}。

    相比 get_all_cache_entries() 整表读入：
    - 成本从 O(缓存总行数) 降到 O(本次扫描文件数)（十万级缓存时前者是主要耗时）；
    - 分块用 IN，绕开 SQLite 999 参数上限；
    - feature_prefix 在 SQL 里就过滤（`mode_%`），同一路径多种模式的行不会互相顶掉。

    mtime_ns 为 None 表示这行是 v82 及更早写入的秒级记录，调用方按旧口径比较。
    """
    if not paths:
        return {}
    conn = get_cache_connection()
    if not conn:
        return {}
    out = {}
    try:
        cursor = conn.cursor()
        keys = [os.path.normpath(p) for p in paths]
        sql_cols = ('SELECT file_path, file_size, modification_time, hash_value, mtime_ns '
                    'FROM file_cache WHERE file_path IN ({})')
        if feature_prefix:
            # ESCAPE：模式前缀里若带 `_`，LIKE 会把它当"任意单字符"通配，
            # 可能跨模式串味（如 image_ 命中 imageX）。显式转义后按字面匹配。
            sql_cols += " AND feature_id LIKE ? ESCAPE '\\'"
        for i in range(0, len(keys), chunk):
            part = keys[i:i + chunk]
            sql = sql_cols.format(','.join('?' * len(part)))
            args = list(part)
            if feature_prefix:
                args.append(_escape_like(feature_prefix) + '%')
            cursor.execute(sql, args)
            for r in cursor.fetchall():
                out[os.path.normpath(r[0])] = (r[1], r[2], r[3], r[4])
    except Exception as e:
        logger.error(f"批量读取缓存失败：{e}")
    finally:
        conn.close()
    return out


def _escape_like(text):
    """把 LIKE 通配符转义成字面量（配合 ESCAPE '\\'）。"""
    return (text.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_'))


def delete_cache_rows(paths, feature_prefix=None, chunk=900):
    """按路径批量删缓存行（组内指纹校验发现假重复时，把被污染的旧 hash 清掉）。

    返回实际删除行数；失败返回 0 并记日志（不阻塞扫描）。
    """
    if not paths:
        return 0
    conn = get_cache_connection()
    if not conn:
        return 0
    removed = 0
    try:
        cursor = conn.cursor()
        keys = [os.path.normpath(p) for p in paths]
        sql = 'DELETE FROM file_cache WHERE file_path IN ({})'
        if feature_prefix:
            sql += " AND feature_id LIKE ? ESCAPE '\\'"
        for i in range(0, len(keys), chunk):
            part = keys[i:i + chunk]
            stmt = sql.format(','.join('?' * len(part)))
            args = list(part)
            if feature_prefix:
                args.append(_escape_like(feature_prefix) + '%')
            cursor.execute(stmt, args)
            removed += cursor.rowcount or 0
        conn.commit()
    except Exception as e:
        logger.error(f"批量删除缓存失败：{e}")
    finally:
        conn.close()
    return removed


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
