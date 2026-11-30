# -*- coding: utf-8 -*-
"""通用工具：受控路径拼接、规范化哈希、统一错误响应、外发 URL 安全校验。
本文件不做任何文件写入（写入统一走 fileio.py，路径构造与 open 调用分离）。"""
import contextlib
import hashlib
import ipaddress
import json
import logging
import os
import re
import threading
import uuid
from urllib.parse import urlparse

from flask import jsonify

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# 服务监听端口（默认值唯一来源，app.py 与 tunnel.py 共用，避免两端默认值不一致导致公网隧道回源到错误端口）
DEFAULT_PORT = 5180

# 单图解码像素上限（防解压炸弹）：20MB 压缩图也能解出几亿像素，多张并发会打满内存。
# 8000 万像素约等于 8192×9766，足够覆盖手机/相机原图；超过则拒绝或降采样。
MAX_IMAGE_PIXELS = 80_000_000

# 用户文件夹写文件的「查名-写入」必须串行：两个并发上传同时判断“不存在”后会互相覆盖。
# 只保护路径分配 + 落盘这一小段，不包住整批导入。
NAME_RESERVE_LOCK = threading.Lock()
_DEFAULT_DATA_ROOT = os.path.join(BASE_DIR, "data")
# 数据位置指针固定存放在默认 data/ 下（含自身位置的配置不能跟着位置走）
_LOCATION_POINTER = os.path.join(_DEFAULT_DATA_ROOT, "data-location.json")


ENV_DATA_VAR = "AUTOLABEL_DATA"


def _valid_data_root(root: str) -> bool:
    """数据根目录合法性：绝对路径、无上跳段、不是已存在的文件。"""
    if not root:
        return False
    if not os.path.isabs(root):
        return False
    if ".." in root:
        return False
    if os.path.isfile(root):
        return False
    return True


def _resolve_data_root() -> tuple:
    """启动时解析数据根目录，三级优先级（返回 (路径, 来源代号)）：
    1. 环境变量 AUTOLABEL_DATA —— 便携 / 临时覆盖，最高优先级
    2. data/data-location.json 指针文件 —— 界面里切换的位置
    3. 默认 BASE_DIR/data
    必须在模块导入期完成（其他模块 from utils import DATA_ROOT 取的是解析结果）。"""
    env_root = (os.environ.get(ENV_DATA_VAR) or "").strip().strip('"')
    if env_root:
        if _valid_data_root(env_root):
            return env_root, "env"
        # 环境变量写错时不能让服务起不来：忽略并留痕，界面/日志都会说明
        import logging
        logging.getLogger("autolabel.utils").warning(
            "环境变量 %s 无效（需绝对路径、不含 ..、不能是文件）：%s —— 已忽略",
            ENV_DATA_VAR, env_root)
    with contextlib.suppress((OSError, ValueError)):
        with open(_LOCATION_POINTER, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        root = str(cfg.get("data_root", ""))
        if _valid_data_root(root):
            return root, "pointer"
    return _DEFAULT_DATA_ROOT, "default"


DATA_ROOT, DATA_ROOT_SOURCE = _resolve_data_root()
PROJECTS_ROOT = os.path.join(DATA_ROOT, "projects")
WEIGHTS_ROOT = os.path.join(BASE_DIR, "weights")
SETTINGS_PATH = os.path.join(DATA_ROOT, "settings.json")
LOCATION_POINTER = _LOCATION_POINTER
DEFAULT_DATA_ROOT = _DEFAULT_DATA_ROOT
CACHE_ROOT = os.path.join(DATA_ROOT, "cache")
LOGS_ROOT = os.path.join(DATA_ROOT, "logs")
MODELS_CONFIG = os.path.join(DATA_ROOT, "models.json")

SOURCE_LABELS = {"env": "环境变量", "pointer": "指针文件", "default": "默认位置"}


def data_source_label(source: str = None) -> str:
    return SOURCE_LABELS.get(source or DATA_ROOT_SOURCE, "默认位置")


def _dir_stats(path: str) -> dict:
    """统计某个候选数据目录里的项目数量与总占用（不递归太深，只算 projects 下两层）。"""
    projects = os.path.join(path, "projects")
    count, size = 0, 0
    if not os.path.isdir(projects):
        return {"projects": 0, "size": 0}
    try:
        entries = os.listdir(projects)
    except OSError:
        return {"projects": 0, "size": 0}
    for name in entries:
        p = os.path.join(projects, name)
        if not os.path.isdir(p):
            continue
        count += 1
        for dirpath, _dirs, files in os.walk(p):
            for fn in files:
                try:
                    size += os.path.getsize(os.path.join(dirpath, fn))
                except OSError:
                    continue
    return {"projects": count, "size": size}


def data_candidates() -> list:
    """列出全部候选数据位置及其内容（P1-1）。

    背景：数据根目录有三个来源（环境变量 / 指针文件 / 默认位置），切换位置后旧目录仍然
    在磁盘上。用户从不同入口（exe / 源码 / 脚本）访问时看到的数据不同，会以为「数据丢了」
    或「改完没生效」。这里把三处一次性列出来，供启动自检和「数据位置检查」界面使用。
    """
    cands = []
    seen = set()
    env_root = (os.environ.get(ENV_DATA_VAR) or "").strip().strip('"')
    if env_root:
        cands.append((env_root, "env"))
    with contextlib.suppress((OSError, ValueError)):
        with open(_LOCATION_POINTER, "r", encoding="utf-8") as f:
            import json as _json
            ptr = str((_json.load(f) or {}).get("data_root", ""))
        if ptr:
            cands.append((ptr, "pointer"))
    cands.append((_DEFAULT_DATA_ROOT, "default"))
    out = []
    for path, source in cands:
        try:
            real = os.path.realpath(path)
        except OSError:
            real = path
        if real in seen:
            continue
        seen.add(real)
        st = _dir_stats(real)
        out.append({
            "path": real,
            "source": source,
            "source_label": SOURCE_LABELS.get(source, source),
            "active": real == os.path.realpath(DATA_ROOT),
            "exists": os.path.isdir(real),
            "projects": st["projects"],
            "size": st["size"],
        })
    return out


def log_data_candidates(logger) -> None:
    """启动自检：当前数据目录之外若还存在「有内容」的候选目录，明确告警（P1-1）。

    只告警不阻断：用户可能就是故意留着旧目录做备份。
    """
    try:
        cands = data_candidates()
    except Exception as e:
        logger.warning("数据位置自检失败（不影响运行）：%s", e)
        return
    others = [c for c in cands if not c["active"] and c["projects"] > 0]
    if not others:
        return
    for c in others:
        logger.warning(
            "检测到另一份数据：%s（%d 个项目，%.1f MB，来源：%s）；当前使用的是 %s",
            c["path"], c["projects"], c["size"] / 1048576.0, c["source_label"], DATA_ROOT)
    logger.warning("若这些项目「本该在界面里看到」，说明当前数据目录不是你以为的那个；"
                   "两个目录里的同名项目不会互相同步。")


def new_id() -> str:
    return uuid.uuid4().hex


# Windows 文件名非法字符 + 控制字符（项目名会作为导出 zip 的文件名前缀，必须同源净化）
_INVALID_NAME_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def sanitize_project_name(name, maxlen: int = 60) -> str:
    """净化项目名/导出文件名：替换 Windows 非法字符、折叠连续点、去首尾空格与点。

    创建、重命名、导出三处必须共用，避免「创建时能通过、导出时因非法字符崩掉」的不一致。
    """
    if not name:
        return ""
    s = _INVALID_NAME_CHARS.sub("_", str(name))
    s = re.sub(r"\.{2,}", ".", s)          # 折叠连续点，避免 ".." 触发路径上跳守卫
    s = s.strip(" .")
    return s[:maxlen].strip() or "未命名项目"


def ensure_dirs() -> None:
    for d in (DATA_ROOT, PROJECTS_ROOT, CACHE_ROOT, LOGS_ROOT):
        os.makedirs(d, exist_ok=True)
    # weights 是「程序内置 + 用户后下载」的混合体，落在程序目录。安装到只读位置
    # （如 C:\Program Files）时创建会 PermissionError——绝不能因此让服务起不来
    # （FOUND_BUGS BUG-04 建议落地）：权重不可用只影响推理，不影响标注主功能。
    try:
        os.makedirs(WEIGHTS_ROOT, exist_ok=True)
    except OSError as e:
        logging.getLogger("autolabel.utils").warning(
            "weights 目录创建失败（只影响模型下载/推理，不影响标注）：%s", e)


def _reject_upward(p) -> None:
    # 显式拒绝上跳段，防止拼接出允许目录之外的路径
    if ".." in str(p).replace("\\", "/"):
        raise ValueError("路径不允许包含上跳段")


def safe_join(base: str, *parts) -> str:
    """受控路径拼接：输入仅允许为 base 内的相对文件名，任何上跳或绝对路径成分直接拒绝。"""
    _reject_upward(base)
    for p in parts:
        _reject_upward(p)
    base_real = os.path.realpath(base)
    names = []
    for p in parts:
        if not p:
            continue
        # 只接受纯相对文件名（禁止盘符与空字节）
        for comp in str(p).replace("\\", "/").split("/"):
            if comp in ("", ".", ".."):
                continue
            if ":" in comp or "\x00" in comp:
                raise ValueError("非法路径")
            names.append(comp)
    target = os.path.normpath(os.path.join(base_real, *names)) if names else base_real
    if target != base_real and os.path.commonpath([base_real, target]) != base_real:
        raise ValueError("路径超出允许目录")
    return target


def under_root(path: str, root: str) -> bool:
    """校验 path（realpath 解析后）仍位于 root 目录内，用于文件访问前的最终把关。"""
    _reject_upward(path)
    root_real = os.path.realpath(root)
    real = os.path.realpath(str(path))
    if real != root_real and os.path.commonpath([root_real, real]) != root_real:
        return False
    if os.path.islink(str(path)):
        return False
    return True


def canonical_annotations(annotations: list) -> str:
    """标注内容规范化（排序 + 坐标取整），用于 annotation_hash。
    四类图形都必须有真正的坐标参与：bbox/ellipse 用外接框，polygon 用顶点，
    mask 用外接框 + RLE 内容；缺了任何一类都会导致「改了但哈希不变」。"""
    def norm(a):
        data = a.get("data") or {}
        out = {"class_id": a.get("class_id"), "type": a.get("type")}
        t = a.get("type")
        if t in ("bbox", "ellipse"):
            b = data.get("bbox") or {}
            out["c"] = [round(float(b.get("x", 0)), 2), round(float(b.get("y", 0)), 2),
                        round(float(b.get("w", 0)), 2), round(float(b.get("h", 0)), 2)]
        elif t == "mask":
            b = data.get("bbox") or {}
            m = data.get("mask") or {}
            out["c"] = [round(float(b.get("x", 0)), 2), round(float(b.get("y", 0)), 2),
                        round(float(b.get("w", 0)), 2), round(float(b.get("h", 0)), 2)]
            out["rle"] = hashlib.sha256(str(m.get("rle", "")).encode()).hexdigest()[:16]
        else:
            out["c"] = [[round(float(p[0]), 2), round(float(p[1]), 2)]
                        for p in (data.get("polygon") or [])]
        return out
    payload = sorted((json.dumps(norm(a), ensure_ascii=False) for a in annotations), key=str)
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def annotation_hash(annotations: list) -> str:
    return hashlib.sha256(canonical_annotations(annotations).encode("utf-8")).hexdigest()[:16]


def content_hash(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def content_hash_from_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def api_error(code: str, message: str, status: int = 400, hint: str = "", extra: dict = None):
    """统一错误响应。extra 用于把结构化上下文（如快照类别差异明细）一并下发，
    前端不需要再额外发一次请求就能拼出确认文案。"""
    payload = {"code": code, "message": message, "hint": hint}
    if extra:
        payload.update(extra)
    resp = jsonify(payload)
    resp.status_code = status
    return resp


def load_json(path: str, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


_PRIVATE_HOST_RE = re.compile(
    r"^(localhost|127\.|0\.|10\.|192\.168\.|169\.254\.|172\.(1[6-9]|2\d|3[01])\.|\[?::1\]?$)", re.I)


def validate_outbound_url(url: str) -> tuple:
    """外发请求安全校验：仅 http/https，拒绝环回/私有/保留地址。"""
    try:
        p = urlparse(url)
    except ValueError:
        return False, "URL 格式无法解析"
    if p.scheme not in ("http", "https"):
        return False, "仅允许 http 或 https 地址"
    host = p.hostname or ""
    if not host:
        return False, "URL 缺少主机名"
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_reserved or ip.is_link_local or ip.is_unspecified:
            return False, "安全策略禁止访问内网/本机/保留地址"
    except ValueError:
        if _PRIVATE_HOST_RE.match(host):
            return False, "安全策略禁止访问内网/本机/保留地址"
    return True, ""


def list_drives() -> list:
    """可用盘符（Windows）；其它平台回退到根目录。给页面内文件夹选择器用。"""
    if os.name != "nt":
        return ["/"]
    out = []
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        root = letter + ":\\"
        try:
            if os.path.exists(root):
                out.append(root)
        except OSError:
            continue
    return out


def fmt_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f}{unit}" if unit != "B" else f"{int(n)}B"
        n /= 1024
    return f"{n:.1f}GB"
