# -*- coding: utf-8 -*-
import contextlib
import json
import os
import threading


def _check_path(path: str) -> None:
    """路径校验（P2-6）：按路径分段判断，不再用子串包含。

    旧实现 `if ".." in path` 会误拒合法文件名（如 a..b.jpg），也拦不住绝对路径注入。
    现在只拒绝「独立的上跳段」和空字节；调用方统一传入绝对路径，相对路径一律拒绝。"""
    s = str(path)
    if "\x00" in s:
        raise ValueError("bad path")
    if not os.path.isabs(s):
        raise ValueError("bad path (需绝对路径)")
    if ".." in s.replace("\\", "/").split("/"):
        raise ValueError("bad path")


def _atomic_replace(tmp: str, path: str) -> None:
    """os.replace 到位；Windows 上目标正被流式读取（send_file）时会被拒，
    此时退回直接覆写——短暂的非原子总好过整个写入失败。"""
    try:
        os.replace(tmp, path)
    except PermissionError:
        with open(tmp, "rb") as f:
            payload = f.read()
        with open(path, "wb") as f:
            f.write(payload)
        with contextlib.suppress(OSError):
            os.remove(tmp)


def write_json(path: str, obj) -> None:
    _check_path(path)
    # 审计 🔵17：非原子写在并发/中断时会留下半截文件（缩略图缓存写坏后 404 且
    # 不会自动重建）。改为 tmp + replace；调用方若自带 .tmp 后缀（storage 落标注
    # 的做法）也兼容——只是多一层换名，最终仍原子落到目标路径。
    tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False, indent=1))
    _atomic_replace(tmp, path)


def write_bytes(path: str, data: bytes) -> None:
    _check_path(path)
    tmp = "%s.%d.%d.tmp" % (path, os.getpid(), threading.get_ident())
    with open(tmp, "wb") as f:
        f.write(data)
    _atomic_replace(tmp, path)
