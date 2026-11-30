# -*- coding: utf-8 -*-
"""后端单实例锁（P1-6）。

launcher 的 mutex（Local\\AutoLabelLauncher）只保护外壳：用户直接跑
`AutoLabel.exe --server`、或源码态 `python app.py`，仍能并存第二个后端写同一份数据。
WAL 能扛 SQLite 并发，但 storage._ann_lock 是**进程内**锁——两个进程同时对一个标注
文件「读-改-写」，后写的静默覆盖前者，且不会触发 409（各自读到的版本号都是自己刚读的值）。

所以后端启动时自己再抢一把锁，锁名按数据目录 hash 区分：同一数据目录只允许一个后端，
不同数据目录（多份数据互相隔离）互不影响。
"""
import contextlib
import hashlib
import logging
import os

log = logging.getLogger("autolabel.instancelock")

_handle = None      # 必须保持引用：句柄被 GC 回收 = 锁被释放
_fd = None


def _lock_name(data_root: str) -> str:
    key = hashlib.sha1(os.path.realpath(data_root).encode("utf-8", "replace")).hexdigest()[:16]
    return "Local\\AutoLabelServer-" + key


def _acquire_windows(data_root: str):
    """CreateMutexW + GetLastError：ERROR_ALREADY_EXISTS(183) 说明已有实例持有。"""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    handle = kernel32.CreateMutexW(None, False, _lock_name(data_root))
    if not handle:
        # 拿不到句柄属于异常环境（极少见）：不阻断启动，只留痕
        log.warning("创建单实例互斥量失败（err=%s），本次跳过后端单实例保护",
                    ctypes.get_last_error())
        return True, None
    if ctypes.get_last_error() == 183:      # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        return False, None
    return True, handle


def _acquire_posix(data_root: str):
    """非 Windows 兜底：对数据目录下的锁文件加非阻塞排他 flock（进程退出自动释放）。"""
    import fcntl

    path = os.path.join(data_root, ".server.lock")
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False, None
    return True, fd


def acquire(data_root: str) -> bool:
    """抢锁。成功返回 True 并持有句柄（进程存活期间一直持有）；已被占用返回 False。"""
    global _handle, _fd
    if _handle is not None or _fd is not None:
        return True                      # 同进程重复调用视为已持有
    with contextlib.suppress(OSError):
        os.makedirs(data_root, exist_ok=True)
    try:
        if os.name == "nt":
            ok, _handle = _acquire_windows(data_root)
        else:
            ok, _fd = _acquire_posix(data_root)
    except Exception as e:               # 锁机制本身不该让服务起不来
        log.warning("单实例锁获取异常（已放行启动）：%s", e)
        return True
    if not ok:
        log.error("数据目录 %s 已被另一个 AutoLabel 后端占用", data_root)
    return ok


def release() -> None:
    global _handle, _fd
    try:
        if _handle is not None and os.name == "nt":
            import ctypes
            ctypes.WinDLL("kernel32").CloseHandle(_handle)
        if _fd is not None:
            os.close(_fd)
    except Exception as e:
        log.debug("释放单实例锁失败（进程退出时会自动释放）：%s", e)
    finally:
        _handle = None
        _fd = None
