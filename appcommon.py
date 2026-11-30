# -*- coding: utf-8 -*-
"""App 层共享件（由 app.py 拆出）：审计、设置读取、共享常量、隧道就绪启动。

只放「被多个 routes_* 蓝图模块 + app.py 共同使用」的东西；路由一律在各蓝图模块内。
"""
import contextlib
import logging
import os
import threading
import time

import auth
import fsops
import iotext
import tunnel
from utils import DATA_ROOT, WEIGHTS_ROOT, under_root


CLASS_PALETTE = ["#5b9bd5", "#ed7d31", "#70ad47", "#ffc000", "#7030a0", "#c00000",
                 "#00b0f0", "#92d050", "#e377c2", "#17becf"]


TINY_JPEG_B64 = (
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAoHBwgHBgoICAgLCgoLDhgQDg0NDh0VFhEYIx8lJCIfIiEmKzcvJik0KSEiMEExNDk7Pj4+"
    "JS5ESUM8SDc9Pjv/2wBDAQoLCw4NDhwQEBw7KCIoOzs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7"
    "Ozv/wAARCAAQABADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQID"
    "AAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlq"
    "c3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3"
    "+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEI"
    "FEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImK"
    "kpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD2"
    "aiiigD//2Q=="
)


ALLOWED = {".jpg", ".jpeg", ".png", ".webp"}


log = logging.getLogger("autolabel")

AUDIT_PATH = os.path.join(DATA_ROOT, "audit.log")
AUDIT_MAX_BYTES = 5 * 1024 * 1024
_AUDIT_LOCK = threading.Lock()


def _rotate_audit() -> None:
    """审计日志按 5MB 轮转，保留 .1/.2 两代；不轮转的话长期运行会无限增长。"""
    with contextlib.suppress(OSError):
        if not os.path.exists(AUDIT_PATH) or os.path.getsize(AUDIT_PATH) < AUDIT_MAX_BYTES:
            return
        for i in (2, 1):
            src = f"{AUDIT_PATH}.{i}"
            if os.path.exists(src):
                fsops.replace(src, f"{AUDIT_PATH}.{i + 1}")
        fsops.replace(AUDIT_PATH, AUDIT_PATH + ".1")


def audit(action: str, detail: str = "") -> None:
    # 审计 🟡13：detail 含用户可控文本（批次名/路径等），换行或制表符会伪造审计行、
    # 破坏 /api/audit 的逐行展示。压平为单行空格分隔。
    detail = " ".join(str(detail).split())
    # 批次导入等异步任务的 worker 线程没有 Flask 请求上下文：client_ip 取不到时记 "-"
    try:
        ip = auth.client_ip()
    except RuntimeError:
        ip = "-"
    with contextlib.suppress(OSError):
        fsops.makedirs(DATA_ROOT)
        with _AUDIT_LOCK:
            _rotate_audit()
            iotext.append_line(AUDIT_PATH,
                               f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{ip}\t{action}\t{detail}\n")


def current_settings() -> dict:
    s = auth.load_settings()
    s.setdefault("api", {"base_url": "", "model": "", "api_key": "", "prompt_templates": []})
    s.setdefault("weights_dir", WEIGHTS_ROOT)
    return s


def effective_weights_dir(s: dict = None) -> str:
    """weights_dir 设置值只在目录真实存在时生效，否则回落程序内置 weights/。

    为什么要兜底：settings.json 会随数据目录一起被复制/迁移（换机、换盘、打包安装），
    里面的绝对路径很容易悬空——悬空后所有 `weights_dir` 的消费方（模型列表、
    权重选择框初始目录）都会拿到一个不存在的目录，表现为「模型列表全空」。
    """
    wd = ((s if s is not None else current_settings()).get("weights_dir") or "").strip()
    if wd and os.path.isdir(wd):
        return wd
    return WEIGHTS_ROOT


def validate_weight_path(path: str) -> tuple:
    """模型权重的统一入口校验：只允许 weights_dir / 数据目录下的 .pt。

    不能只在 /api/weights/names 校验——真正的 YOLO()/torch.load 发生在 predict、
    开放词表、主动学习扫描里；漏一个入口就等于允许任意 .pt 被反序列化执行。
    """
    p = str(path or "").strip()
    if not p or not os.path.isfile(p) or not p.lower().endswith(".pt"):
        return False, f"权重文件无效：{p or '（空）'}（需为存在的 .pt 文件）"
    roots = [WEIGHTS_ROOT, effective_weights_dir(), DATA_ROOT]
    for root in roots:
        try:
            if under_root(p, root):
                return True, ""
        except (OSError, ValueError):
            continue
    return False, "仅允许读取 weights/ 或数据目录下的 .pt 文件"


def tunnel_start_if_ready():
    if os.environ.get("AUTOLABEL_NO_TUNNEL") == "1":
        return
    if auth.has_password():
        threading.Thread(target=tunnel.start, daemon=True).start()
