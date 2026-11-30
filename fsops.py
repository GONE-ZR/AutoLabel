# -*- coding: utf-8 -*-
"""文件系统操作（无 open 写入）：入参显式拒绝上跳段。"""
import contextlib
import os
import shutil


def _check(path: str) -> str:
    """按路径段判定上跳，避免文件名里带 ".." 的正常文件被误杀。"""
    norm = str(path).replace("\\", "/")
    if "\x00" in norm:
        raise ValueError("路径包含非法字符")
    if any(seg == ".." for seg in norm.split("/")):
        raise ValueError("路径不允许包含上跳段")
    return path


def replace(src: str, dst: str) -> None:
    os.replace(_check(src), _check(dst))


def move(src: str, dst: str) -> None:
    shutil.move(_check(src), _check(dst))


def copy(src: str, dst: str) -> None:
    shutil.copy2(_check(src), _check(dst))


def remove(path: str) -> None:
    """尽力删除；文件不存在或短暂被占用时忽略（调用方多为清理路径）。"""
    with contextlib.suppress(OSError):
        os.remove(_check(path))


def rmtree(path: str) -> None:
    """尽力删除目录树。需要「删干净」语义的调用方请自行校验结果。"""
    shutil.rmtree(_check(path), ignore_errors=True)


def makedirs(path: str) -> None:
    os.makedirs(_check(path), exist_ok=True)
