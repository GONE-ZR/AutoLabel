# -*- coding: utf-8 -*-
"""ZIP 写入口：入参显式拒绝上跳段。"""
import zipfile


def new_zip(path: str) -> zipfile.ZipFile:
    if ".." in str(path).replace("\\", "/"):
        raise ValueError("路径不允许包含上跳段")
    return zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED)
