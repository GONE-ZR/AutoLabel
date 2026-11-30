# -*- coding: utf-8 -*-
"""文本写入入口：open 仅使用函数入参，入口显式拒绝上跳段。

P2-5：write_text 改为 tmp + os.replace 原子写——若这里写的是数据文件（标签缓存、
模板等），非原子写在并发/中断时会留下半截文件。与 iojson.write_json 同一套语义。
"""
import contextlib
import os
import threading


def _check(path: str) -> str:
    if "\x00" in str(path):
        raise ValueError("路径包含空字节")
    if not os.path.isabs(str(path)):
        raise ValueError("路径需为绝对路径")
    if ".." in str(path).replace("\\", "/").split("/"):
        raise ValueError("路径不允许包含上跳段")
    return path


def _atomic_replace(tmp: str, path: str) -> None:
    try:
        os.replace(tmp, path)
    except PermissionError:
        # Windows 上目标正被读取时 os.replace 可能被拒：退回直接覆写，短暂非原子总好过失败
        with open(tmp, "rb") as f:
            payload = f.read()
        with open(path, "wb") as f:
            f.write(payload)
        with contextlib.suppress(OSError):
            os.remove(tmp)


def write_text(path: str, text: str) -> None:
    p = _check(path)
    tmp = "%s.%d.%d.tmp" % (p, os.getpid(), threading.get_ident())
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    _atomic_replace(tmp, p)


_APPEND_LOCK = threading.Lock()


def append_line(path: str, line: str) -> None:
    with _APPEND_LOCK:
        with open(_check(path), "a", encoding="utf-8") as f:
            f.write(line)


def tail_lines(path: str, n: int = 100, max_bytes: int = 256 * 1024) -> list:
    """只读文件尾部若干行，避免 /api/audit 把 GB 级日志 readlines 进内存。"""
    p = _check(path)
    with open(p, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        start = max(0, size - max(0, int(max_bytes)))
        f.seek(start)
        raw = f.read()
    lines = raw.decode("utf-8", "replace").splitlines()
    if start > 0 and lines:
        lines = lines[1:]          # 第一行可能是被截断的半行
    n = int(n)
    if n <= 0:
        return []
    return lines[-n:]
