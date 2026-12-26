# -*- coding: utf-8 -*-
r"""回收站相关（从 44.py 移植，Windows 仅支持）。

本机（精简版系统）实测 Shell.Application 的 InvokeVerb('还原') 会静默
无效果（与 DWM 异常同源的环境问题），还原必须改用"直接操作回收站原始
文件"方案：回收站原始目录 \$Recycle.Bin\<SID>\ 下每对被删文件对应
\$R<随机名><扩展名>（数据文件）与 \$I<随机名><扩展名>（信息文件，
UTF-16LE 记录原始完整路径）。解析 \$I 拿到原始路径做精确匹配，再把
\$R 用 os.replace 原子移回原位置，不依赖任何 Shell 动词。

注：上面用 r 前缀是必须的——普通字符串里 "$Recycle.Bin" 的 \$ 是无效转义，
Python 3.12 每次编译都会抛 SyntaxWarning: invalid escape sequence '\$'。
"""
import ctypes
import logging
import os
import stat
import struct
import time

logger = logging.getLogger("dupfinder")


def _long_path(path):
    """用 GetLongPathNameW 展开路径中的 8.3 短名（如 ADMINI~1 → Administrator）。

    normcase 只统一大小写和斜杠方向，不会展开短名；回收站 $I 文件记录的是
    长名完整路径，而 QFileDialog/TEMP 等来源可能给出短名形式，直接比较会失配。
    注意：完整路径若已不存在（如文件已被移入回收站），GetLongPathNameW 会失败，
    此时只展开仍存在的目录部分，再拼回文件名。
    """
    if not path:
        return path
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetLongPathNameW(ctypes.c_wchar_p(path), buf, len(buf))
    if n and n < len(buf):
        return buf.value
    # 完整路径解析失败：退化为「展开目录 + 拼接文件名」
    d, b = os.path.split(path)
    if d and d != path:
        d2 = _long_path(d)
        if d2 and os.path.normcase(d2) != os.path.normcase(d):
            return os.path.join(d2, b)
    return path


def _parse_i_file(path):
    """解析 $I 信息文件，返回 (原文件大小, 原始完整路径)，失败返回 (None, None)。"""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None, None
    if len(data) < 28:
        return None, None
    try:
        fsize = struct.unpack_from("<Q", data, 8)[0]
        nchars = struct.unpack_from("<I", data, 24)[0]
        if 28 + nchars * 2 > len(data):
            return None, None
        orig = data[28:28 + nchars * 2].decode("utf-16-le", errors="replace").rstrip("\x00")
    except Exception:
        return None, None
    return fsize, orig


def _find_recycle_entry(original_path):
    """在原始路径所在盘的回收站中定位对应 ($R 数据文件, $I 信息文件)。

    os.path.normcase 在 Windows 上会把正斜杠转反斜杠并统一大小写，
    兼容早期版本缓存/历史中残留的混合分隔符路径。
    """
    drive = os.path.splitdrive(original_path)[0]
    base = (drive or "C:") + os.sep + "$Recycle.Bin"
    if not os.path.isdir(base):
        return None
    try:
        sids = os.listdir(base)
    except OSError:
        return None
    want = os.path.normcase(_long_path(original_path))
    for sid in sids:
        sid_dir = os.path.join(base, sid)
        if not os.path.isdir(sid_dir):
            continue
        try:
            entries = os.listdir(sid_dir)
        except OSError:
            continue
        for f in entries:
            if not f.startswith("$I"):
                continue
            ipath = os.path.join(sid_dir, f)
            fsize, orig = _parse_i_file(ipath)
            if orig and os.path.normcase(orig) == want:
                r_path = os.path.join(sid_dir, "$R" + f[2:])
                if os.path.exists(r_path):
                    return r_path, ipath
    return None


def restore_from_recycle_bin(original_path, file_info):
    """从回收站还原文件。

    优先直接移回 $R 数据文件（本机实测可靠），找不到时回退 Shell
    InvokeVerb（原 44.py 逻辑）。返回是否还原成功。
    """
    # 回收站写入 $I/$R 有轻微异步，先轮询等待出现
    found = None
    for _ in range(20):
        found = _find_recycle_entry(original_path)
        if found:
            break
        time.sleep(0.1)

    if found is not None:
        r_path, i_path = found
        try:
            if os.path.exists(original_path):
                # 原路径已存在同名文件，不覆盖
                logger.warning(f"还原目标已存在，跳过：{original_path}")
                return False
            os.replace(r_path, original_path)
            try:
                os.remove(i_path)  # 清理孤儿 $I，避免回收站残留空项
            except OSError:
                pass
            return True
        except OSError as e:
            logger.error(f"回收站原始恢复失败：{original_path} - {e}")
            return False

    return _invoke_verb_restore(original_path, file_info)


def _invoke_verb_restore(original_path, file_info):
    """回退方案：通过 Shell.Application 还原文件（按名称+大小匹配）。"""
    pythoncom = None
    try:
        from win32com.client import Dispatch
        import pythoncom as _pythoncom
        pythoncom = _pythoncom
        _pythoncom.CoInitialize()

        shell = Dispatch("Shell.Application")
        recycle_bin = shell.NameSpace(10)
        items = recycle_bin.Items()

        target_name = os.path.basename(original_path)
        target_size = file_info.get('size', 0)

        for item in items:
            if item.Name == target_name and item.Size == target_size:
                try:
                    item.InvokeVerb('还原')
                    time.sleep(0.5)
                    return True
                except Exception:
                    pass
        return False
    except Exception as e:
        logger.error(f"回收站恢复失败：{e}")
        return False
    finally:
        if pythoncom is not None:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


def move_to_recycle(paths):
    """删除文件到回收站（send2trash）。

    返回 (ok, moved, errors)：
      - moved   已成功移入回收站的文件列表（原样路径）；
      - errors  [(path, err)] 失败项，**失败时绝不移除原文件**，
                由调用方决定如何呈现（直接 os.remove 永久删除太危险）。
    路径必须规范化：QFileDialog 等返回的正斜杠/混合分隔符路径会让
    SHCreateItemFromParsingName 报 E_INVALIDARG(0x80070057)，必须先
    转成 Windows 规范反斜杠再调 Shell API。
    """
    try:
        import send2trash
    except ImportError as e:
        # 缺组件时给一条能看懂的错，而不是把 ImportError 抛到 UI 槽函数里静默失败
        raise RuntimeError("缺少 send2trash 组件，无法删除到回收站") from e
    moved, errors = [], []
    for p in paths:
        try:
            norm = os.path.normpath(p)
            send2trash.send2trash(norm)
            moved.append(p)
        except Exception as e:
            errors.append((p, e))
    return (not errors, moved, errors)


def permanent_delete(paths):
    """永久删除（不可恢复）：直接 os.remove，不经过回收站。

    返回 (ok, deleted, errors)：与 move_to_recycle 同构（deleted=成功项，
    errors=[(path, err)]），由调用方决定如何呈现；失败项保留原文件。
    """
    deleted, errors = [], []
    for p in paths:
        target = os.path.normpath(p)
        try:
            os.remove(target)
        except PermissionError as e:
            # 只读文件 os.remove 会直接 PermissionError（Windows 实测）。先清只读位再试一次，
            # 仍失败才记错误——不能因为一个只读属性就把整批永久删除判死。
            try:
                os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
                os.remove(target)
            except Exception:
                errors.append((p, e))
                continue
        except Exception as e:
            errors.append((p, e))
            continue
        deleted.append(p)
    return (not errors, deleted, errors)
