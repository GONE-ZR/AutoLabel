# -*- coding: utf-8 -*-
"""数据层：项目目录结构、meta.db(SQLite 参数化查询)、图片与标注读写。
目录结构：
data/projects/<pid>/project.json  元数据/分组/标签/快照索引
                     classes.json  类别表
                     meta.db       图片索引/分组归属/标签关联
                     images/       原图（内容哈希命名，不可变）
                     thumbs/       缩略图与显示缓存
                     annotations/  每图一个 <iid>.json（标注数组+版本）
                     snapshots/    快照元数据
                     exports/      导出产物
                     isolation/    回退时隔离的图片
"""
import contextlib
import functools
import hashlib
import logging
import os
import re
import sqlite3
import threading
import time

import fsops
import iojson
from utils import (DATA_ROOT, PROJECTS_ROOT, annotation_hash as calc_hash,
                   load_json, new_id, safe_join)

log = logging.getLogger("autolabel.storage")

_ann_lock = threading.RLock()     # 标注读-改-写串行化，防并发同版本双写覆盖
_cls_lock = threading.RLock()     # 类别读-改-写串行化，防连点/并发产生同名重复类别
_project_lock = threading.RLock() # project.json 读-改-写串行化，防并发丢字段
_schema_lock = threading.RLock()  # 首次建表/迁移串行化，防并发 DDL 竞态

# P1-2：标注备份保留多代，且放在 annotations/.bak/ 子目录——旧实现只有一代
# （xxx.json.bak 覆盖式），连续两次异常写入（如「确认清空」→再保存）后 .bak 也是
# 空的，上一版永久丢失；且与主文件同目录，误删 annotations/ 时一起没了。
ANN_BAK_KEEP = 3


class ProjectNotFound(ValueError):
    """项目不存在/非法 id。子类化 ValueError：既有 `except ValueError` 仍能兜住，
    同时让全局错误处理器把它统一映射为 404 而不是 500。"""

BUILTIN_GROUPS = [
    {"id": "default", "name": "未分组", "builtin": True},
    {"id": "train", "name": "train", "builtin": True},
    {"id": "val", "name": "val", "builtin": True},
    {"id": "test", "name": "test", "builtin": True},
]
DEFAULT_CLASSES = [
    {"id": 0, "name": "对象 0", "color": "#5b9bd5"},
    {"id": 1, "name": "对象 1", "color": "#ed7d31"},
    {"id": 2, "name": "对象 2", "color": "#70ad47"},
]
ALLOWED_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


def proot(pid: str) -> str:
    if pid and (not pid.isalnum() or len(pid) > 40):
        raise ProjectNotFound("非法项目 id")
    root = safe_join(PROJECTS_ROOT, pid)
    if not os.path.isdir(root):
        raise ProjectNotFound("项目不存在")
    return root


def _db(pid: str) -> sqlite3.Connection:
    conn = sqlite3.connect(safe_join(proot(pid), "meta.db"), timeout=15)
    conn.row_factory = sqlite3.Row
    # WAL 是数据库级持久设置，只需在首次建表时执行一次（_create_schema 内），
    # 不必每次连接都跑一遍——频繁执行会额外触发锁检查，拖慢逐张上传/写入。
    # 首次访问必须持锁做 double-check：16 个 waitress 线程同时打开新项目时，
    # 旧实现会让多个线程同时执行 ALTER TABLE/PRAGMA，偶发 duplicate column / busy。
    if pid not in _schema_ready:
        with _schema_lock:
            if pid not in _schema_ready:
                try:
                    _create_schema(conn)
                    _schema_ready.add(pid)
                except Exception:
                    conn.close()
                    raise
    return conn


_SCHEMA_SQL = (
    "CREATE TABLE IF NOT EXISTS images("
    " id TEXT PRIMARY KEY, filename TEXT, orig_name TEXT, hash TEXT UNIQUE,"
    " width INTEGER, height INTEGER, size INTEGER, group_id TEXT DEFAULT 'default',"
    " status TEXT DEFAULT 'none', archived INTEGER DEFAULT 0,"
    " version INTEGER DEFAULT 1, annotation_hash TEXT DEFAULT '',"
    " created_at REAL, updated_at REAL);"
    "CREATE INDEX IF NOT EXISTS idx_images_group ON images(group_id);"
    "CREATE INDEX IF NOT EXISTS idx_images_status ON images(status);"
    "CREATE TABLE IF NOT EXISTS image_tags("
    " image_id TEXT, tag_id TEXT, PRIMARY KEY(image_id, tag_id));"
    "CREATE TABLE IF NOT EXISTS image_uncertainty("
    " image_id TEXT PRIMARY KEY, score REAL NOT NULL, method TEXT NOT NULL,"
    " model_source TEXT, computed_at REAL NOT NULL);"
    "CREATE TABLE IF NOT EXISTS image_embeddings("
    " image_id TEXT PRIMARY KEY, vec BLOB NOT NULL, dim INTEGER NOT NULL,"
    " model TEXT NOT NULL, computed_at REAL NOT NULL);"
    "CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);"
    # 批次 = 一块用户自己指定的磁盘文件夹，页面里以文件夹卡片呈现
    "CREATE TABLE IF NOT EXISTS batches("
    " id TEXT PRIMARY KEY, name TEXT NOT NULL, folder TEXT NOT NULL,"
    " fmt TEXT, width INTEGER, start INTEGER,"
    " created_at REAL, updated_at REAL);")

_schema_ready = set()


def _create_schema(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL")  # 持久设置，仅在库首次打开时执行一次
    conn.executescript(_SCHEMA_SQL)
    _migrate(conn)
    conn.commit()


def _migrate(conn: sqlite3.Connection) -> None:
    """增量迁移：老库缺列时补上，不动任何已有数据。

    src_name 存「上传时的原始文件名」，编号功能只改 orig_name（显示/导出名），
    src_name 永不改写——所以重复编号是幂等的，也永远能追溯回原图名。"""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(images)")}
    if "src_name" not in cols:
        conn.execute("ALTER TABLE images ADD COLUMN src_name TEXT")
        conn.execute("UPDATE images SET src_name=orig_name"
                     " WHERE src_name IS NULL OR src_name=''")
    # 批次归属 + 真实磁盘路径（批次图不复制进项目目录，直接指向用户指定的文件夹）
    if "batch_id" not in cols:
        conn.execute("ALTER TABLE images ADD COLUMN batch_id TEXT")
    if "abs_path" not in cols:
        conn.execute("ALTER TABLE images ADD COLUMN abs_path TEXT")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS batches("
        " id TEXT PRIMARY KEY, name TEXT NOT NULL, folder TEXT NOT NULL,"
        " fmt TEXT, width INTEGER, start INTEGER,"
        " created_at REAL, updated_at REAL)")
    conn.commit()


def _init_db(pid: str) -> None:
    # _db 内部已完成建表/迁移并登记 _schema_ready；这里只负责建库连接。
    conn = _db(pid)
    conn.close()


def create_project(name: str) -> dict:
    pid = new_id()[:12]
    root = safe_join(PROJECTS_ROOT, pid)
    for sub in ("images", "thumbs", "annotations", "snapshots", "exports", "isolation"):
        fsops.makedirs(os.path.join(root, sub))
    now = time.time()
    project = {
        "id": pid, "name": name.strip()[:60] or "未命名项目",
        "created_at": now, "updated_at": now,
        "groups": [dict(g) for g in BUILTIN_GROUPS],
        "tags": [
            {"id": "blur", "name": "模糊", "color": "#a78bfa"},
            {"id": "small", "name": "小目标", "color": "#f59e0b"},
            {"id": "occluded", "name": "遮挡", "color": "#fb7185"},
            {"id": "night", "name": "夜景", "color": "#818cf8"},
            {"id": "review", "name": "待复审", "color": "#facc15"},
        ],
        "numbering": {"mode": "per_image", "counter": 0},
        "split": {"seed": "autolabel", "ratios": [0.7, 0.2, 0.1]},
        "snapshots": [], "export_history": [],
        "validate_cfg": {"min_area": 16, "block_export_on_errors": True},
    }
    iojson.write_json(os.path.join(root, "project.json"), project)
    iojson.write_json(os.path.join(root, "classes.json"), [dict(c) for c in DEFAULT_CLASSES])
    _init_db(pid)
    return project


def list_projects() -> list:
    out = []
    if not os.path.isdir(PROJECTS_ROOT):
        return out
    for pid in sorted(os.listdir(PROJECTS_ROOT)):
        try:
            root = safe_join(PROJECTS_ROOT, pid)
            pj = load_json(os.path.join(root, "project.json"))
            if not pj:
                continue
            conn = _db(pid)
            try:
                row = conn.execute("SELECT COUNT(*) c FROM images").fetchone()
                pj["image_count"] = row["c"]
            finally:
                conn.close()
            out.append(pj)
        except (ValueError, sqlite3.Error):
            continue
    out.sort(key=lambda p: p.get("updated_at", 0), reverse=True)
    return out


def get_project(pid: str) -> dict:
    return load_json(os.path.join(proot(pid), "project.json"))


def save_project(pid: str, project: dict) -> None:
    # 只保证写入原子，不能防「读-改-写」丢更新；调用方若要改项目元数据，
    # 应使用 edit_project() 或在外层持 _project_lock。
    with _project_lock:
        project["updated_at"] = time.time()
        p = os.path.join(proot(pid), "project.json")
        iojson.write_json(p + ".tmp", project)
        fsops.replace(p + ".tmp", p)


def project_locked(fn):
    """路由装饰器：整个处理期间持项目锁，避免读-改-写 project.json 丢字段。"""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _project_lock:
            return fn(*args, **kwargs)
    return wrapper


def edit_project(pid: str, mutator) -> dict:
    """在项目锁内执行「读 project.json → 修改 → 写回」，避免并发丢字段。

    mutator(project) 直接原地修改并返回任意值；返回值会作为 edit_project 的返回值
    （若返回 None 则返回修改后的 project）。"""
    with _project_lock:
        project = get_project(pid)
        if not isinstance(project, dict):
            raise ProjectNotFound("项目元数据缺失或损坏")
        out = mutator(project)
        project["updated_at"] = time.time()
        p = os.path.join(proot(pid), "project.json")
        iojson.write_json(p + ".tmp", project)
        fsops.replace(p + ".tmp", p)
        return project if out is None else out


def get_classes(pid: str) -> list:
    return load_json(os.path.join(proot(pid), "classes.json"), [])


def save_classes(pid: str, classes: list) -> None:
    with _cls_lock:   # 并发写同一 .tmp 会互相吞文件（实测 500），整段串行化
        p = os.path.join(proot(pid), "classes.json")
        iojson.write_json(p + ".tmp", classes)
        fsops.replace(p + ".tmp", p)


# ---------- 类别导入批次（可溯源的追加记录，支持一键撤销） ----------
# 单独成文件而非塞进 classes.json：类别表是数组结构，被导出/快照/前端广泛消费，
# 加字段会扩散到所有读取方。批次只用于审计与回滚，与业务数据解耦。

_CLASS_BATCH_LIMIT = 20   # 每个项目只留最近 20 批，够回溯且不会无限增长


def _class_batches_path(pid: str) -> str:
    return os.path.join(proot(pid), "class_batches.json")


def get_class_batches(pid: str) -> list:
    data = load_json(_class_batches_path(pid), [])
    return data if isinstance(data, list) else []


def push_class_batch(pid: str, batch: dict) -> None:
    """追加一条导入批次记录，只保留最近 _CLASS_BATCH_LIMIT 条。"""
    with _cls_lock:
        items = get_class_batches(pid)
        items.append(batch)
        items = items[-_CLASS_BATCH_LIMIT:]
        p = _class_batches_path(pid)
        iojson.write_json(p + ".tmp", items)
        fsops.replace(p + ".tmp", p)


def drop_class_batch(pid: str, batch_id: str) -> bool:
    """撤销成功后移除该批次记录，避免同一个批次被反复撤销。"""
    with _cls_lock:
        items = get_class_batches(pid)
        kept = [b for b in items if str(b.get("batch_id")) != str(batch_id)]
        if len(kept) == len(items):
            return False
        p = _class_batches_path(pid)
        iojson.write_json(p + ".tmp", kept)
        fsops.replace(p + ".tmp", p)
        return True


def class_batch_usage(pid: str, class_ids) -> set:
    """返回这批 class_id 中「已被标注引用」的集合。

    撤销导入前必须过这一关：批内某些类别可能已经被用户打上标注，
    直接删会把标注变成孤儿引用，所以只删那些真正没人用的。
    """
    want = {int(x) for x in class_ids}
    used = set()
    if not want:
        return used
    for iid in all_image_ids(pid):
        try:
            anns = get_annotations(pid, iid).get("annotations") or []
        except Exception:
            # 单张读失败不能中断统计，宁可保守（视为可能在用）由调用方跳过
            continue
        for a in anns:
            cid = a.get("class_id")
            if isinstance(cid, int) and cid in want:
                used.add(cid)
        if used == want:
            break
    return used


# ---------- 批次自定义顺序（用户手动排定编号顺序） ----------

def _batch_order_path(pid: str, bid: str) -> str:
    return os.path.join(proot(pid), "batches", bid + ".order.json")


def get_batch_order(pid: str, bid: str) -> list:
    """自定义编号顺序：图片 id 的有序列表。未设置过 = 空列表。"""
    return load_json(_batch_order_path(pid, bid), [])


def save_batch_order(pid: str, bid: str, ids: list) -> int:
    """保存自定义顺序；只接受属于该批次的 id，返回保留条数。"""
    valid = {r["id"] for r in _numbering_rows(pid, batch_id=bid)[0]}
    seq = [i for i in (str(x) for x in (ids or [])) if i in valid]
    p = _batch_order_path(pid, bid)
    fsops.makedirs(os.path.dirname(p))   # batches 目录可能还不存在（首次自定义排序）
    iojson.write_json(p + ".tmp", seq)
    fsops.replace(p + ".tmp", p)
    return len(seq)


def add_class(pid: str, name: str, color: str = "", palette=None) -> tuple:
    """原子添加类别：读-查重-写全程持 _cls_lock。

    修复 FD03：此前路由里「读列表 → 查重 → 追加 → 保存」四步之间无锁，
    连点/并发请求各自读到旧列表，同名类别被写入多份（实测连点 5 次出现 3 个）。
    返回 (类别, 是否新建)；已存在时返回已有类别且 created=False。"""
    name = " ".join(str(name or "").split())[:40]
    if not name:
        raise ValueError("类别名不能为空")
    with _cls_lock:
        classes = get_classes(pid)
        exist = next((c for c in classes if c["name"] == name), None)
        if exist:
            return exist, False
        nid = max([c["id"] for c in classes], default=-1) + 1
        if not color:
            color = palette[nid % len(palette)] if palette else "#5b9bd5"
        cls = {"id": nid, "name": name, "color": str(color)[:9]}
        classes.append(cls)
        save_classes(pid, classes)
        return cls, True


# ---------- 图片 ----------

_DIGITS = re.compile(r"(\d+)")


def natural_key(s) -> list:
    """自然排序键：连续数字按整数比较，保证 2 < 10（SQLite 的字典序做不到）。

    键的第一元 0/1 是类型标记，避免 int 与 str 在 Python 3 里无法比较。"""
    return [(0, int(p)) if p.isdigit() else (1, p)
            for p in _DIGITS.split((s or "").lower())]


def row_to_dict(r) -> dict:
    return {k: r[k] for k in r.keys()}


def insert_image(pid: str, meta: dict) -> None:
    insert_images(pid, [meta])


def insert_images(pid: str, metas: list) -> None:
    """批量写入图片索引（单事务）+ 逐图初始化空标注文件。

    单张调用走 insert_image；上传批处理走这里，避免逐张建连/提交（400 张可省数秒）。"""
    if not metas:
        return
    conn = _db(pid)
    try:
        conn.executemany(
            "INSERT INTO images(id,filename,orig_name,src_name,hash,width,height,size,"
            "group_id,status,archived,version,annotation_hash,created_at,updated_at,"
            "batch_id,abs_path)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(m["id"], m["filename"], m["orig_name"],
              m.get("src_name") or m["orig_name"], m["hash"], m["width"],
              m["height"], m["size"], m.get("group_id", "default"), "none", 0,
              1, "", m["created_at"], m["created_at"],
              m.get("batch_id"), m.get("abs_path")) for m in metas])
        conn.commit()
    finally:
        conn.close()
    ann_dir = safe_join(proot(pid), "annotations")
    for m in metas:
        iojson.write_json(os.path.join(ann_dir, m["id"] + ".json"),
                          {"version": 1, "annotations": []})


def image_by_hash(pid: str, h: str):
    conn = _db(pid)
    try:
        r = conn.execute("SELECT * FROM images WHERE hash=?", (h,)).fetchone()
        return row_to_dict(r) if r else None
    finally:
        conn.close()


def image_hashes(pid: str) -> set:
    """项目内全部图片内容哈希集合（上传去重用，一次查询替代逐张 image_by_hash）。"""
    conn = _db(pid)
    try:
        return {r["hash"] for r in conn.execute("SELECT hash FROM images")}
    finally:
        conn.close()


_FMT_TOKENS = re.compile(r"\{(n|name|ext|batch)(?::(\d{1,2}))?\}")
_FMT_ANY = re.compile(r"\{[^}]*\}")
_BAD_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def normalize_fmt(fmt: str) -> str:
    """校验并规整编号格式模板。占位符：{n} {name} {ext} {batch}，{n:4} 可单独指定位宽。"""
    f = str(fmt or "").strip()
    if not f:
        raise ValueError("编号格式不能为空")
    if len(f) > 60:
        raise ValueError("编号格式最长 60 个字符")
    bad = [m for m in _FMT_ANY.findall(f) if not _FMT_TOKENS.fullmatch(m)]
    if bad:
        raise ValueError("不支持的占位符 %s（可用 {n} {name} {ext} {batch}）" % " ".join(bad[:3]))
    if not _FMT_TOKENS.search(f) or not re.search(r"\{n(:\d+)?\}", f):
        raise ValueError("编号格式必须包含 {n}，例如 {n} 或 {batch}_{n}")
    return f


def _sanitize_name(name: str) -> str:
    n = _BAD_NAME.sub("", name or "").strip().rstrip(".")
    if not n:
        n = "image"
    stem, ext = os.path.splitext(n)
    if len(n) > 120:
        n = stem[:max(1, 120 - len(ext))] + ext
    return n


def _apply_fmt(fmt: str, n: int, w: int, stem: str, ext: str, batch_name: str = "") -> str:
    """按模板生成文件名：{n} 用位宽补零，{name} 原名主干，{ext} 扩展名，{batch} 批次名。"""
    def sub(m):
        key, wid = m.group(1), m.group(2)
        if key == "n":
            return str(n).zfill(int(wid) if wid else w)
        if key == "name":
            return stem
        if key == "ext":
            return ext
        return batch_name or ""
    out = _FMT_TOKENS.sub(sub, fmt)
    if "{ext" not in fmt:      # 模板没写扩展名时自动补上，避免产出一堆无后缀文件
        out += ext
    return _sanitize_name(out)


def _numbering_plan(rows: list, others: dict, prefix: str, width: int, start: int,
                    keep_original: bool, order: str = "name",
                    fmt: str = None, batch_name: str = "", custom_pos: dict = None) -> tuple:
    """算出「旧名 → 新名」的完整方案（不落库）。

    排序依据 order：custom = 用户自定义顺序（custom_pos，未列入的排最后按名续）、
    upload = 导入顺序、name = 原始文件名自然序（2 排在 10 前面，默认）。
    others 是范围外图片已占用的名字，用于避免改成与范围外重名。
    返回 ([(row, 新名)], 实际位宽)。"""
    if order == "custom" and custom_pos is not None:
        rows = sorted(rows, key=lambda r: (custom_pos.get(r["id"], 10**9),
                                           natural_key(r.get("src_name") or r.get("orig_name"))))
    elif order == "upload":
        rows = sorted(rows, key=lambda r: (r.get("created_at") or 0, r.get("id") or ""))
    else:
        rows = sorted(rows, key=lambda r: natural_key(r.get("src_name") or r.get("orig_name")))
    start = max(0, int(start if start is not None else 1))
    w = max(3, int(width or 0), len(str(start + len(rows) - 1)))
    used = {name.lower(): iid for name, iid in others.items()}
    plan = []
    for i, r in enumerate(rows):
        base = r.get("src_name") or r.get("orig_name") or "image"
        stem, ext = os.path.splitext(base)
        n = start + i
        if fmt:
            new = prefix + _apply_fmt(fmt, n, w, stem, ext, batch_name)
        else:
            new = (f"{prefix}{n:0{w}d}_{stem}{ext}" if keep_original
                   else f"{prefix}{n:0{w}d}{ext}")
        cand, k = new, 2
        while cand.lower() in used and used[cand.lower()] != r["id"]:
            cstem, cext = os.path.splitext(new)
            cand, k = f"{cstem}_{k}{cext}", k + 1
        used[cand.lower()] = r["id"]
        plan.append((r, cand))
    return plan, w


def _numbering_rows(pid: str, ids=None, batch_id: str = None) -> tuple:
    """取范围内 (rows, others)。batch_id 限定批次；ids 为空 = 该范围内全部。"""
    conn = _db(pid)
    try:
        if batch_id:
            all_rows = [row_to_dict(r) for r in conn.execute(
                "SELECT id, orig_name, src_name, created_at, abs_path, filename"
                " FROM images WHERE batch_id=?", (batch_id,))]
        else:
            # 项目级编号只处理「非批次图」：批次图必须在自己的批次里改，
            # 否则数据库名字变了、磁盘文件名没变，两边就对不上。
            all_rows = [row_to_dict(r) for r in conn.execute(
                "SELECT id, orig_name, src_name, created_at, abs_path, filename, batch_id"
                " FROM images WHERE batch_id IS NULL")]
    finally:
        conn.close()
    if not ids:
        return all_rows, {}
    want = set(ids)
    rows = [r for r in all_rows if r["id"] in want]
    others = {(r["orig_name"] or ""): r["id"] for r in all_rows if r["id"] not in want}
    return rows, others


def numbering_preview(pid: str, ids=None, prefix: str = "", width: int = 3,
                      start: int = 1, keep_original: bool = False, order: str = "name",
                      limit: int = 20, fmt: str = None, batch_id: str = None,
                      batch_name: str = "") -> dict:
    """只算不写：返回总数、实际位宽、前 limit 条改名对照、会被改动的张数。"""
    rows, others = _numbering_rows(pid, ids, batch_id)
    plan, w = _numbering_plan(rows, others, prefix, width, start, keep_original, order,
                              fmt, batch_name)
    changed = [{"id": r["id"], "old": r.get("orig_name") or "", "new": new,
                "src": r.get("src_name") or ""}
               for r, new in plan if new != (r.get("orig_name") or "")]
    return {"total": len(plan), "width": w, "changed": len(changed), "limit": limit,
            "samples": changed[:limit], "first": plan[0][1] if plan else "",
            "last": plan[-1][1] if plan else ""}


def renumber_images(pid: str, ids=None, prefix: str = "", width: int = 3,
                    start: int = 1, keep_original: bool = False, order: str = "name",
                    fmt: str = None, batch_id: str = None, batch_name: str = "") -> dict:
    """按指定顺序把图片改名（只改 orig_name）。

    幂等：基名永远取 src_name，重复执行不会叠成 `001_001_`。"""
    rows, others = _numbering_rows(pid, ids, batch_id)
    if not rows:
        return {"count": 0, "changed": 0, "examples": [], "names": {}}
    plan, w = _numbering_plan(rows, others, prefix, width, start, keep_original, order,
                              fmt, batch_name)
    conn = _db(pid)
    try:
        conn.executemany("UPDATE images SET orig_name=?, updated_at=? WHERE id=?",
                         [(new, time.time(), r["id"]) for r, new in plan])
        conn.commit()
    finally:
        conn.close()
    names = {r["id"]: new for r, new in plan}
    diffs = [[r.get("orig_name") or "", new] for r, new in plan
             if new != (r.get("orig_name") or "")]
    return {"count": len(plan), "changed": len(diffs), "width": w,
            "examples": diffs[:5], "names": names}


def renumber_batch(pid: str, bid: str, fmt: str = None, width=None, start=None,
                   order: str = "name") -> dict:
    """按批次规则把批次重排 1..N——**同时改磁盘文件名**，用户文件夹里看到的就是编号。

    两阶段改名：先全部挪到临时名，再落到最终名，避免 a→b 时 b 还被占用。
    删除单张 / 批量删除 / 导入之后都会调用，保证编号不断档。"""
    b = get_batch(pid, bid)
    fmt = normalize_fmt(fmt) if fmt else (b.get("fmt") or "{n}")
    w0 = width if width is not None else (b.get("width") or 3)
    st0 = start if isinstance(start, int) else (b.get("start") or 1)
    # 自愈（审计 🟡8）：两阶段改名之间断电/被杀会残留 .al_tmp_*，DB 仍指旧名 →
    # 批次图全部 missing。先把上一轮的残留搬回 DB 登记的名字，再做本轮规划。
    _recover_tmp_renames(pid, bid)
    rows, others = _numbering_rows(pid, batch_id=bid)
    if not rows:
        return {"count": 0, "changed": 0, "examples": [], "width": w0}
    plan, w = _numbering_plan(rows, others, "", w0, st0, True, order, fmt, b.get("name") or "",
                              custom_pos={iid: k for k, iid in enumerate(get_batch_order(pid, bid))}
                              if order == "custom" else None)

    # 每条：[row, new, folder, tmp, old_path, final_path]
    staged = []
    for r, new in plan:
        src = r.get("abs_path") or image_path(pid, r)
        if not os.path.exists(src):
            continue
        ext = os.path.splitext(src)[1]
        tmp = os.path.join(os.path.dirname(src), ".al_tmp_%s%s" % (r["id"][:10], ext))
        fsops.move(src, tmp)
        staged.append([r, new, os.path.dirname(src), tmp, src, ""])

    updates, examples = [], []
    try:
        for st in staged:
            r, new, folder, tmp, _old, _final = st
            final = os.path.join(folder, new)
            if os.path.exists(final):
                stem, ext = os.path.splitext(new)
                k = 2
                while os.path.exists(os.path.join(folder, "%s_%d%s" % (stem, k, ext))):
                    k += 1
                new = "%s_%d%s" % (stem, k, ext)
                final = os.path.join(folder, new)
            fsops.move(tmp, final)
            st[1], st[5] = new, final
            updates.append((new, os.path.basename(final), final, time.time(), r["id"]))
            if new != (r.get("orig_name") or ""):
                examples.append([r.get("orig_name") or "", new])

        conn = _db(pid)
        try:
            conn.executemany("UPDATE images SET orig_name=?, filename=?, abs_path=?,"
                             " updated_at=? WHERE id=?", updates)
            conn.commit()
        finally:
            conn.close()
    except Exception:
        # 文件已改名但 DB 没写成：按 staged 逆序把文件搬回原名，保持两侧一致。
        # （旧实现直接抛错，DB 仍是 001.png、磁盘已是 005.png，批次图全部 missing）
        log.exception("批次改名失败，正在回滚磁盘文件名 pid=%s bid=%s", pid, bid)
        for r, _new, _folder, tmp, old, final in reversed(staged):
            try:
                if os.path.exists(old):
                    continue
                if tmp and os.path.exists(tmp):
                    fsops.move(tmp, old)
                elif final and os.path.exists(final):
                    fsops.move(final, old)
            except OSError:
                log.exception("批次改名回滚失败 id=%s old=%s", r["id"], old)
        raise
    save_batch_rule(pid, bid, fmt=fmt, width=w0, start=st0)
    return {"count": len(updates), "changed": len(examples), "width": w,
            "examples": examples[:5]}


def _recover_tmp_renames(pid: str, bid: str) -> None:
    """批次重排是两阶段物理改名（src → .al_tmp_<id前10位> → 新名），两阶段之间
    崩溃会留下 .al_tmp_* 残留，DB 仍指旧名，批次图显示 missing。这里按 tmp 名里
    的 id 前缀找回登记行，把文件搬回 DB 记录的旧名；同名已存在就保留现状。"""
    import glob as _glob
    try:
        b = get_batch(pid, bid)
    except ValueError:
        return
    folder = b.get("folder") or ""
    if not folder or not os.path.isdir(folder):
        return
    rows = {r["id"][:10]: r for r in list_batch_images(pid, bid)}
    for tmp in _glob.glob(os.path.join(folder, ".al_tmp_*")):
        base = os.path.basename(tmp)
        prefix = base[len(".al_tmp_"):].split(".")[0]
        row = rows.get(prefix)
        if not row:
            continue
        back = row.get("abs_path") or os.path.join(folder, row.get("filename") or "")
        if not back or os.path.exists(back):
            continue   # 目标名已被占用（半完成状态）：保留磁盘现状，不动
        try:
            fsops.move(tmp, back)
        except OSError:
            continue


def list_batch_images(pid: str, bid: str) -> list:
    """批次内图片，按编号顺序（先按 orig_name 的自然序）。"""
    conn = _db(pid)
    try:
        rows = [row_to_dict(r) for r in conn.execute(
            "SELECT * FROM images WHERE batch_id=? ORDER BY created_at ASC, id ASC", (bid,))]
    finally:
        conn.close()
    rows.sort(key=lambda r: natural_key(r.get("orig_name")))
    return rows


def get_image(pid: str, iid: str) -> dict:
    if not iid or not iid.isalnum():
        raise ValueError("非法图片 id")
    conn = _db(pid)
    try:
        r = conn.execute("SELECT * FROM images WHERE id=?", (iid,)).fetchone()
        return row_to_dict(r) if r else None
    finally:
        conn.close()


def image_path(pid: str, img: dict) -> str:
    """图片的真实磁盘路径：批次图指向用户指定文件夹，普通图在项目 images/ 下。"""
    ap = (img or {}).get("abs_path")
    if ap:
        return ap
    return safe_join(proot(pid), "images", (img or {}).get("filename", ""))


# ---------- 批次（用户自定义磁盘文件夹） ----------

def _norm_folder(folder: str) -> str:
    """规整并校验批次目录：必须是绝对路径、不能含 .. 段。

    注意先判原始输入再 abspath —— abspath 会把相对路径补齐、把 .. 消掉，
    先转换再判断等于永不报错。"""
    raw = str(folder or "").strip()
    if not raw:
        raise ValueError("请填写批次文件夹路径")
    parts = raw.replace("\\", "/").split("/")
    if ".." in parts:
        raise ValueError("批次路径不能包含 ..（会跳到你没指定的目录）")
    if not os.path.isabs(os.path.expanduser(raw)):
        raise ValueError("批次路径必须是绝对路径，例如 D:////标注////第一批")
    return os.path.abspath(os.path.expanduser(raw))


def norm_folder(folder: str) -> str:
    """对外暴露的目录校验：批次目录与「项目图片文件夹」共用同一套规则。"""
    try:
        return _norm_folder(folder)
    except ValueError as e:
        raise ValueError(str(e).replace("批次", "文件夹"))


# ---------- 类别模板（跨项目复用） ----------

_PRESETS_PATH = os.path.join(DATA_ROOT, "class_presets.json")


def load_class_presets() -> list:
    return load_json(_PRESETS_PATH, [])


def save_class_presets(presets: list) -> None:
    iojson.write_json(_PRESETS_PATH + ".tmp", presets)
    fsops.replace(_PRESETS_PATH + ".tmp", _PRESETS_PATH)


def create_batch(pid: str, name: str, folder: str, fmt: str = None,
                 width: int = 3, start: int = 1) -> dict:
    batch = {
        "id": new_id()[:12],
        "name": (str(name or "").strip() or "未命名批次")[:60],
        "folder": _norm_folder(folder),
        "fmt": normalize_fmt(fmt) if fmt else "{n}",   # 默认纯编号：001.jpg，不带原名
        "width": int(width or 3),
        "start": int(start if start is not None else 1),
        "created_at": time.time(),
    }
    fsops.makedirs(batch["folder"])      # 目录不存在就建出来，用户可直接在资源管理器看到
    conn = _db(pid)
    try:
        conn.execute("INSERT INTO batches(id,name,folder,fmt,width,start,created_at,updated_at)"
                     " VALUES(?,?,?,?,?,?,?,?)",
                     (batch["id"], batch["name"], batch["folder"], batch["fmt"],
                      batch["width"], batch["start"], batch["created_at"], batch["created_at"]))
        conn.commit()
    finally:
        conn.close()
    batch["image_count"] = 0
    batch["renamed"] = 0
    batch["exists"] = os.path.isdir(batch["folder"])
    return batch


def get_batch(pid: str, bid: str) -> dict:
    conn = _db(pid)
    try:
        r = conn.execute("SELECT * FROM batches WHERE id=?", (bid,)).fetchone()
        if not r:
            raise ValueError("批次不存在")
        b = row_to_dict(r)
        cnt = conn.execute("SELECT COUNT(*) c FROM images WHERE batch_id=?", (bid,)).fetchone()["c"]
        ren = conn.execute("SELECT COUNT(*) c FROM images WHERE batch_id=?"
                           " AND src_name<>orig_name", (bid,)).fetchone()["c"]
    finally:
        conn.close()
    b["image_count"] = cnt
    b["renamed"] = ren
    b["exists"] = os.path.isdir(b["folder"])
    return b


def list_batches(pid: str) -> list:
    conn = _db(pid)
    try:
        rows = [row_to_dict(r) for r in conn.execute(
            "SELECT * FROM batches ORDER BY created_at")]
        counts = {r["batch_id"]: (r["c"], r["ren"]) for r in conn.execute(
            "SELECT batch_id, COUNT(*) c, SUM(CASE WHEN src_name<>orig_name THEN 1 ELSE 0 END) ren"
            " FROM images WHERE batch_id IS NOT NULL GROUP BY batch_id")}
    finally:
        conn.close()
    for b in rows:
        c, ren = counts.get(b["id"], (0, 0))
        b["image_count"] = c
        b["renamed"] = ren or 0
        b["exists"] = os.path.isdir(b["folder"])
    return rows


def save_batch_rule(pid: str, bid: str, fmt: str = None, width=None, start=None,
                    name: str = None) -> dict:
    b = get_batch(pid, bid)
    if fmt is not None:
        b["fmt"] = normalize_fmt(fmt)
    if width is not None:
        b["width"] = int(width)
    if start is not None:
        b["start"] = int(start)
    if name:
        b["name"] = str(name).strip()[:60] or b["name"]
    conn = _db(pid)
    try:
        conn.execute("UPDATE batches SET name=?, fmt=?, width=?, start=?, updated_at=?"
                     " WHERE id=?",
                     (b["name"], b["fmt"], b["width"], b["start"], time.time(), bid))
        conn.commit()
    finally:
        conn.close()
    return get_batch(pid, bid)


def delete_batch(pid: str, bid: str, delete_files: bool = False) -> dict:
    """删批次：默认只解除本地登记，不动用户文件夹里的文件。

    审计 🟠1：旧实现 delete_files 时对整个文件夹 fsops.rmtree——用户把混合目录
    （文档、子目录等非图片内容）注册为批次后，目录里的一切都会被连坐删除。
    现在只删「登记在册的图片文件」与本批次的 .order.json；目录仅在清空后才会被移除。"""
    b = get_batch(pid, bid)
    imgs = [row_to_dict(r) for r in _db_query(pid, "SELECT * FROM images WHERE batch_id=?", (bid,))]
    if delete_files:
        for img in imgs:
            delete_image(pid, img["id"], hard=True)
        with contextlib.suppress((OSError, ValueError)):
            order_file = safe_join(b["folder"], ".order.json")
            if os.path.exists(order_file):
                fsops.remove(order_file)
        with contextlib.suppress(OSError):
            os.rmdir(b["folder"])   # 只删空目录：还有残留文件时保持原样（抛 OSError 即忽略）
    else:
        # 只解除登记：图片文件保留，但标注必须进隔离区，不能直接物理删除。
        # 旧实现直接删 annotations/<iid>.json，用户重新导入同一个文件夹也找不回标注。
        for img in imgs:
            try:
                _write_isolation_meta(pid, img["id"], img)
            except Exception as e:
                raise ValueError("无法写入隔离元数据，已中止解除登记以保护标注：%s" % e)
        conn = _db(pid)
        try:
            for img in imgs:
                iid = img["id"]
                conn.execute("DELETE FROM images WHERE id=?", (iid,))
                conn.execute("DELETE FROM image_tags WHERE image_id=?", (iid,))
                conn.execute("DELETE FROM image_uncertainty WHERE image_id=?", (iid,))
                conn.execute("DELETE FROM image_embeddings WHERE image_id=?", (iid,))
                ann = safe_join(proot(pid), "annotations", iid + ".json")
                if os.path.exists(ann):
                    fsops.remove(ann)
            conn.commit()
        finally:
            conn.close()
    conn = _db(pid)
    try:
        conn.execute("DELETE FROM batches WHERE id=?", (bid,))
        conn.commit()
    finally:
        conn.close()
    return {"images": len(imgs), "folder": b["folder"], "files_deleted": bool(delete_files)}


def _db_query(pid: str, sql: str, args=()) -> list:
    conn = _db(pid)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def list_images(pid: str, flt: dict) -> dict:
    """服务端筛选：group/tag/status/class/archived/q + uncertainty/sort，
    返回列表与各分组计数。"""
    conn = _db(pid)
    try:
        where, args = [], []
        if flt.get("group"):
            where.append("images.group_id=?")
            args.append(flt["group"])
        if flt.get("status"):
            where.append("images.status=?")
            args.append(flt["status"])
        if flt.get("archived") is not None and flt.get("archived") != "":
            where.append("images.archived=?")
            args.append(1 if str(flt["archived"]) in ("1", "true") else 0)
        if flt.get("q"):
            where.append("images.orig_name LIKE ?")
            args.append("%" + flt["q"] + "%")
        if flt.get("tag"):
            where.append("images.id IN (SELECT image_id FROM image_tags WHERE tag_id=?)")
            args.append(flt["tag"])
        unc = str(flt.get("uncertainty") or "")
        if unc == "unevaluated":
            where.append("iu.score IS NULL")
        elif unc == "evaluated":
            where.append("iu.score IS NOT NULL")
        elif unc == "high":
            where.append("iu.score >= 0.7")
        sql = ("SELECT images.*, iu.score AS uncertainty, iu.computed_at AS uncertainty_at"
               " FROM images LEFT JOIN image_uncertainty iu ON iu.image_id = images.id")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sort = str(flt.get("sort") or "")
        desc = str(flt.get("order") or "desc").lower() != "asc"
        if sort == "uncertainty":
            # 未评估的图没有 score：无论升降序都排最后（前端标「未评估」）
            sql += (" ORDER BY (iu.score IS NULL) ASC, iu.score "
                    + ("DESC" if desc else "ASC") + ", images.created_at DESC")
        elif sort in ("name", "name_asc", "name_desc"):
            # 文件名排序用自然序（001 < 002 < 010），SQL 字典序会把 010 排到 002 前，
            # 这里先不排序，拿到 rows 后在 Python 端按 natural_key 重排（见下方）
            pass
        elif sort == "time_asc":
            sql += " ORDER BY images.created_at ASC"
        else:
            sql += " ORDER BY images.created_at ASC, images.id ASC"
        rows = [row_to_dict(r) for r in conn.execute(sql, args)]
        if sort in ("name", "name_asc", "name_desc"):
            rows.sort(key=lambda r: natural_key(r.get("orig_name") or r.get("filename") or ""),
                      reverse=(sort == "name_desc"))
        group_counts = {}
        for g, c in conn.execute("SELECT group_id, COUNT(*) c FROM images GROUP BY group_id"):
            group_counts[g] = c
        tag_map = {}
        ids = [r["id"] for r in rows]
        # 只为本次返回的图查标签：旧实现每次请求都扫全表 image_tags，
        # 图片上万后列表/切换筛选都会被这一条无谓查询拖慢。
        for i in range(0, len(ids), 900):        # 900 避开 SQLite 变量个数上限
            chunk = ids[i:i + 900]
            q = ("SELECT image_id, tag_id FROM image_tags WHERE image_id IN (%s)"
                 % ",".join("?" * len(chunk)))
            for r in conn.execute(q, chunk):
                tag_map.setdefault(r["image_id"], []).append(r["tag_id"])
        status_counts = {s: 0 for s in ("none", "yolo", "api", "manual", "reviewed")}
        for s, c in conn.execute("SELECT status, COUNT(*) c FROM images GROUP BY status"):
            status_counts[s] = c
        return {"images": rows, "total": len(rows), "group_counts": group_counts,
                "status_counts": status_counts, "tag_map": tag_map}
    finally:
        conn.close()


def save_uncertainty(pid: str, rows: list, method: str = "confidence_entropy",
                     model_source: str = "") -> int:
    """批量写入 / 覆盖不确定度评分（同一图片重扫覆盖旧值并刷新 computed_at）。"""
    if not rows:
        return 0
    conn = _db(pid)
    try:
        now = time.time()
        conn.executemany(
            "INSERT INTO image_uncertainty(image_id, score, method, model_source, computed_at)"
            " VALUES(?,?,?,?,?)"
            " ON CONFLICT(image_id) DO UPDATE SET score=excluded.score,"
            " method=excluded.method, model_source=excluded.model_source,"
            " computed_at=excluded.computed_at",
            [(r["image_id"], float(r["score"]), method, model_source, r.get("computed_at", now))
             for r in rows])
        conn.commit()
        return len(rows)
    finally:
        conn.close()


def uncertainty_map(pid: str) -> dict:
    """image_id -> {score, computed_at}，供列表/批量选择使用。"""
    conn = _db(pid)
    try:
        return {r["image_id"]: {"score": r["score"], "computed_at": r["computed_at"]}
                for r in conn.execute("SELECT image_id, score, computed_at FROM image_uncertainty")}
    finally:
        conn.close()


def uncertainty_of(pid: str, iid: str):
    """单图不确定度查询——替代「整表灌字典只为取一行」的 uncertainty_map。"""
    conn = _db(pid)
    try:
        r = conn.execute("SELECT score, computed_at FROM image_uncertainty WHERE image_id=?",
                         (iid,)).fetchone()
        return {"score": r["score"], "computed_at": r["computed_at"]} if r else None
    finally:
        conn.close()


def clear_uncertainty(pid: str) -> int:
    conn = _db(pid)
    try:
        n = conn.execute("DELETE FROM image_uncertainty").rowcount
        conn.commit()
        return n
    finally:
        conn.close()


def all_image_ids(pid: str) -> list:
    conn = _db(pid)
    try:
        return [r["id"] for r in conn.execute("SELECT id FROM images ORDER BY created_at")]
    finally:
        conn.close()


# ---------- CLIP 图像嵌入（相似检索 / 查重的数据底座） ----------

def save_embeddings(pid: str, rows: list, model: str = "ViT-B/32") -> int:
    """rows: [{image_id, vec(np.ndarray)}]，覆盖写。"""
    import embeddings as _emb
    if not rows:
        return 0
    conn = _db(pid)
    try:
        now = time.time()
        conn.executemany(
            "INSERT INTO image_embeddings(image_id, vec, dim, model, computed_at)"
            " VALUES(?,?,?,?,?)"
            " ON CONFLICT(image_id) DO UPDATE SET vec=excluded.vec, dim=excluded.dim,"
            " model=excluded.model, computed_at=excluded.computed_at",
            [(r["image_id"], _emb.vec_to_blob(r["vec"]), int(len(r["vec"])),
              model, now) for r in rows])
        conn.commit()
        return len(rows)
    finally:
        conn.close()


def embeddings_map(pid: str) -> dict:
    """image_id -> np.ndarray（已校验维度一致的才返回）。"""
    import embeddings as _emb
    conn = _db(pid)
    try:
        out = {}
        for r in conn.execute("SELECT image_id, vec, dim FROM image_embeddings"):
            v = _emb.blob_to_vec(r["vec"])
            if v.size == r["dim"] and r["dim"] > 0:
                out[r["image_id"]] = v
        return out
    finally:
        conn.close()


def embedding_stats(pid: str) -> dict:
    conn = _db(pid)
    try:
        total = conn.execute("SELECT COUNT(*) c FROM images").fetchone()["c"]
        done = conn.execute("SELECT COUNT(*) c FROM image_embeddings").fetchone()["c"]
        model = conn.execute("SELECT model FROM image_embeddings LIMIT 1").fetchone()
        return {"total": total, "embedded": done, "model": model["model"] if model else ""}
    finally:
        conn.close()


def delete_embeddings(pid: str, image_ids: list = None) -> int:
    """清空（不传 ids）或删除指定图片的向量。"""
    conn = _db(pid)
    try:
        if image_ids:
            n = 0
            for iid in image_ids:
                n += conn.execute("DELETE FROM image_embeddings WHERE image_id=?",
                                  (iid,)).rowcount
        else:
            n = conn.execute("DELETE FROM image_embeddings").rowcount
        conn.commit()
        return n
    finally:
        conn.close()


def update_image(pid: str, iid: str, **fields) -> None:
    if not fields:
        return
    cols, args = [], []
    for k, v in fields.items():
        if k not in ("group_id", "status", "archived", "version", "annotation_hash", "updated_at"):
            continue
        cols.append(f"{k}=?")
        args.append(v)
    if not cols:
        return
    args.extend([time.time(), iid])
    conn = _db(pid)
    try:
        conn.execute(f"UPDATE images SET {', '.join(cols)}, updated_at=? WHERE id=?", args)
        conn.commit()
    finally:
        conn.close()


def delete_image(pid: str, iid: str, hard: bool = False) -> dict:
    img = get_image(pid, iid)
    if not img:
        raise ValueError("图片不存在")
    # 软删除：删除前把元数据 + 标注快照写入隔离区，供「待恢复区」单独恢复。
    # 审计 🟠2：旧实现把隔离元数据写失败当成功（except: pass），随后标注文件被
    # 物理删除——磁盘满/杀软锁文件时用户会得到一个"看起来删成功了、实际标注
    # 永久丢失"的结果。现在写失败直接抛错中止删除，数据一个字节都还没动。
    if not hard:
        _write_isolation_meta(pid, iid, img)
    conn = _db(pid)
    try:
        conn.execute("DELETE FROM image_tags WHERE image_id=?", (iid,))
        conn.execute("DELETE FROM images WHERE id=?", (iid,))
        # 派生数据一并清理：不确定度 / 向量 残留会让统计出现「0 张图但有评分」的假数据
        conn.execute("DELETE FROM image_uncertainty WHERE image_id=?", (iid,))
        conn.execute("DELETE FROM image_embeddings WHERE image_id=?", (iid,))
        conn.commit()
        left = conn.execute("SELECT COUNT(*) c FROM images WHERE hash=?", (img["hash"],)).fetchone()["c"]
    finally:
        conn.close()
    removed_files = []
    root = proot(pid)
    # 批次图不在项目目录里：直接处理用户文件夹中的那一份（软删移到隔离区，硬删物理删除）
    ap = img.get("abs_path")
    if ap and os.path.exists(ap):
        if hard:
            fsops.remove(ap)
        else:
            iso_deleted = safe_join(root, "isolation", "deleted")
            fsops.makedirs(iso_deleted)
            base = os.path.basename(ap)
            target = os.path.join(iso_deleted, base)
            k = 2
            while os.path.exists(target):
                stem, ext = os.path.splitext(base)
                target = os.path.join(iso_deleted, f"{stem}_{k}{ext}")
                k += 1
            fsops.move(ap, target)
        removed_files.append(ap)
    if left == 0:
        for rel in (os.path.join("images", img["filename"]),
                    os.path.join("thumbs", img["hash"] + ".webp"),
                    os.path.join("thumbs", img["hash"] + ".d.jpg")):
            p = safe_join(root, rel)
            if os.path.exists(p):
                if hard:
                    # 彻底删除：物理移除，不可恢复
                    fsops.remove(p)
                else:
                    # 移入隔离区而非物理删除，保证可恢复
                    iso_deleted = safe_join(root, "isolation", "deleted")
                    fsops.makedirs(iso_deleted)
                    fsops.move(p, os.path.join(iso_deleted, os.path.basename(p)))
                removed_files.append(rel)
    ann = safe_join(root, "annotations", iid + ".json")
    if os.path.exists(ann):
        fsops.remove(ann)
    return {"removed_files": removed_files}


def _write_isolation_meta(pid: str, iid: str, img: dict) -> None:
    """删除图片前，把元数据 + 标注快照写入隔离区，供「待恢复区」单独恢复。

    写失败必须抛错（调用方 delete_image 在软删除路径上据此中止）：
    这份 meta 是恢复的唯一凭据，写不出来就删标注等于静默丢数据。"""
    iso_deleted = safe_join(proot(pid), "isolation", "deleted")
    fsops.makedirs(iso_deleted)
    meta = {
        "id": iid,
        "filename": img["filename"],
        "orig_name": img.get("orig_name", ""),
        "src_name": img.get("src_name", ""),
        "batch_id": img.get("batch_id"),
        "abs_path": img.get("abs_path", ""),
        "hash": img["hash"],
        "width": img.get("width"), "height": img.get("height"),
        "size": img.get("size"),
        "group_id": img.get("group_id", "default"),
        "status": img.get("status", "none"),
        "archived": img.get("archived", 0),
        "version": img.get("version", 1),
        "created_at": img.get("created_at"),
        "updated_at": img.get("updated_at"),
        "tags": image_tags_of(pid, iid),
        "annotations": get_annotations(pid, iid),
        "deleted_at": time.time(),
    }
    iojson.write_json(os.path.join(iso_deleted, iid + ".meta.json"), meta)


def isolation_list(pid: str) -> list:
    """列出待恢复区（隔离区）里可恢复的图片，按删除时间倒序。"""
    iso_deleted = safe_join(proot(pid), "isolation", "deleted")
    out = []
    if not os.path.isdir(iso_deleted):
        return out
    for fn in os.listdir(iso_deleted):
        if not fn.endswith(".meta.json"):
            continue
        try:
            meta = load_json(os.path.join(iso_deleted, fn), None)
        except Exception:
            continue
        if not isinstance(meta, dict) or not meta.get("id"):
            continue
        filename = meta.get("filename", "")
        abs_path = str(meta.get("abs_path") or "").strip()
        meta["recoverable"] = bool(
            filename and (os.path.exists(os.path.join(iso_deleted, filename))
                          or (abs_path and os.path.exists(abs_path))))
        meta["ann_count"] = len((meta.get("annotations") or {}).get("annotations", []))
        out.append(meta)
    out.sort(key=lambda m: m.get("deleted_at", 0), reverse=True)
    return out


def restore_image(pid: str, iid: str) -> dict:
    """从待恢复区恢复单张图片：重建索引 + 文件 + 标注 + 标签。

    必须同时支持两类图片：
      - 项目内图片：文件从 isolation/deleted 移回 images/<filename>；
      - 批次图：文件从 isolation/deleted 移回原来的 abs_path（用户文件夹）。
    恢复后要重算 annotation_hash，否则快照 diff/状态统计会把恢复的图片当成“改过”。
    """
    iso_deleted = safe_join(proot(pid), "isolation", "deleted")
    meta_p = safe_join(iso_deleted, iid + ".meta.json")
    if not os.path.exists(meta_p):
        raise ValueError("该图片不在待恢复区（可能已被清理或已恢复）")
    meta = load_json(meta_p, None)
    if not isinstance(meta, dict):
        raise ValueError("恢复元数据已损坏")
    filename = meta.get("filename")
    hash_ = meta.get("hash")
    if not filename or not hash_:
        raise ValueError("恢复元数据不完整")
    root = proot(pid)
    # 同内容图片已存在则拒绝（避免 hash 唯一约束冲突）
    conn = _db(pid)
    try:
        dup = conn.execute("SELECT id FROM images WHERE hash=?", (hash_,)).fetchone()
    finally:
        conn.close()
    if dup:
        raise ValueError("该图片已存在于项目中，无需恢复")

    abs_path = str(meta.get("abs_path") or "").strip()
    src_img = safe_join(iso_deleted, filename)
    target_img = abs_path or safe_join(root, "images", filename)
    if not os.path.exists(src_img):
        if os.path.exists(target_img):
            pass   # 文件已在目标位置（上次恢复中断）：继续重建索引
        else:
            raise ValueError("隔离区里的图片文件已不存在，无法恢复")
    else:
        fsops.makedirs(os.path.dirname(target_img))
        if os.path.exists(target_img):
            # 目标已有文件：不覆盖，直接使用现有文件（更安全）
            fsops.remove(src_img)
        else:
            fsops.move(src_img, target_img)

    for ext in ("webp", "d.jpg"):
        src_th = safe_join(iso_deleted, hash_ + "." + ext)
        if os.path.exists(src_th):
            fsops.makedirs(safe_join(root, "thumbs"))
            fsops.move(src_th, safe_join(root, "thumbs", hash_ + "." + ext))

    # 恢复标注：重算 hash，保证与标注内容一致
    ann = meta.get("annotations")
    ann_hash = ""
    if isinstance(ann, dict):
        anns = ann.get("annotations")
        if isinstance(anns, list):
            try:
                ann_hash = calc_hash(anns)
            except Exception:
                ann_hash = ""
        ann["annotation_hash"] = ann_hash
        iojson.write_json(safe_join(root, "annotations", iid + ".json"), ann)

    # 重建数据库索引
    conn = _db(pid)
    try:
        conn.execute(
            "INSERT INTO images(id, filename, orig_name, src_name, hash, width, height, size,"
            " group_id, status, archived, version, annotation_hash, created_at, updated_at,"
            " batch_id, abs_path)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (iid, filename, meta.get("orig_name", ""), meta.get("src_name") or "",
             hash_, meta.get("width"), meta.get("height"), meta.get("size"),
             meta.get("group_id", "default"), meta.get("status", "none"),
             meta.get("archived", 0), meta.get("version", 1), ann_hash,
             meta.get("created_at") or time.time(), time.time(),
             meta.get("batch_id"), abs_path or None))
        for t in (meta.get("tags") or []):
            conn.execute("INSERT OR IGNORE INTO image_tags(image_id, tag_id) VALUES(?,?)", (iid, t))
        conn.commit()
    finally:
        conn.close()
    fsops.remove(meta_p)
    return {"id": iid, "orig_name": meta.get("orig_name", "")}


def remove_image_record(pid: str, iid: str) -> None:
    """只删除数据库记录与标注，不改动磁盘图片文件。

    用于“批次图移到其他项目”：批次文件属于用户原始文件夹，不能因为解除登记就物理删除。
    """
    img = get_image(pid, iid)
    if not img:
        return
    conn = _db(pid)
    try:
        conn.execute("DELETE FROM image_tags WHERE image_id=?", (iid,))
        conn.execute("DELETE FROM images WHERE id=?", (iid,))
        conn.execute("DELETE FROM image_uncertainty WHERE image_id=?", (iid,))
        conn.execute("DELETE FROM image_embeddings WHERE image_id=?", (iid,))
        conn.commit()
    finally:
        conn.close()
    ann = safe_join(proot(pid), "annotations", iid + ".json")
    if os.path.exists(ann):
        fsops.remove(ann)


def batch_op(pid: str, ids: list, action: str, params: dict) -> int:
    conn = _db(pid)
    try:
        if action == "move_group":
            conn.executemany("UPDATE images SET group_id=?, updated_at=? WHERE id=? AND archived=0",
                             [(params["group_id"], time.time(), i) for i in ids])
        elif action in ("archive", "unarchive"):
            v = 1 if action == "archive" else 0
            conn.executemany("UPDATE images SET archived=?, updated_at=? WHERE id=?",
                             [(v, time.time(), i) for i in ids])
        elif action in ("add_tags", "remove_tags"):
            # tag_ids 过滤到本项目已有标签：外部传脏 id 之前会静默落库成孤儿行
            valid = {t["id"] for t in get_project(pid).get("tags", [])}
            tag_ids = [t for t in (params.get("tag_ids") or []) if t in valid]
            if not tag_ids:
                return 0
            before = conn.total_changes
            if action == "add_tags":
                conn.executemany("INSERT OR IGNORE INTO image_tags(image_id, tag_id) VALUES(?,?)",
                                 [(i, t) for i in ids for t in tag_ids])
            else:
                conn.executemany("DELETE FROM image_tags WHERE image_id=? AND tag_id=?",
                                 [(i, t) for i in ids for t in tag_ids])
            n = conn.total_changes - before
            conn.commit()
            return n
        elif action == "delete":
            raise ValueError("删除请走 delete_image 逐张处理（文件需移入隔离区）")
        else:
            raise ValueError("未知批量操作")
        conn.commit()
    finally:
        conn.close()
    return len(ids)


def image_tags_of(pid: str, iid: str) -> list:
    conn = _db(pid)
    try:
        return [r["tag_id"] for r in conn.execute(
            "SELECT tag_id FROM image_tags WHERE image_id=?", (iid,))]
    finally:
        conn.close()


def image_exists(pid: str, iid: str) -> bool:
    conn = _db(pid)
    try:
        row = conn.execute("SELECT 1 FROM images WHERE id=?", (iid,)).fetchone()
        return row is not None
    finally:
        conn.close()


def set_image_tags(pid: str, iid: str, tag_ids: list) -> list:
    """整体覆盖一张图的标签。tag_ids 过滤到本项目已有标签（外部传脏 id 不落库），
    返回实际生效的 tag_id 列表，便于前端直接同步内存状态。"""
    valid = {t["id"] for t in get_project(pid).get("tags", [])}
    keep = [t for t in (tag_ids or []) if t in valid]
    conn = _db(pid)
    try:
        conn.execute("DELETE FROM image_tags WHERE image_id=?", (iid,))
        conn.executemany("INSERT OR IGNORE INTO image_tags(image_id, tag_id) VALUES(?,?)",
                         [(iid, t) for t in keep])
        conn.commit()
    finally:
        conn.close()
    return keep


# ---------- 标注 ----------

def derive_status(annotations: list) -> str:
    if not annotations:
        return "none"
    if all(a.get("reviewed") for a in annotations):
        return "reviewed"
    sources = {a.get("source", "manual") for a in annotations}
    if "api" in sources:
        return "api"
    if "yolo" in sources:
        return "yolo"
    return "manual"


def get_annotations(pid: str, iid: str, strict: bool = False) -> dict:
    p = safe_join(proot(pid), "annotations", iid + ".json")
    if not os.path.exists(p):
        return {"version": 1, "annotations": []}
    data = load_json(p, None)
    if not isinstance(data, dict):
        # 文件存在但读不出合法 JSON = 已损坏。strict 场景（保存/快照）必须报错，
        # 绝不能当成空标注继续写，否则一次保存就把损坏前的标注永久覆盖掉
        if strict:
            raise ValueError("标注文件已损坏（%s.json），已中止写入以保护现有数据" % iid)
        return {"version": 1, "annotations": []}
    return data


def ensure_ann_ids(annotations: list) -> int:
    """给缺 id 的标注补一个**确定性且唯一**的 id，返回补了几个。

    为什么必须确定性：YOLO/VL 预标注写库时并不带 id（实测历史数据 id 全是 None），
    前端 setImage 只能每次现场补一个随机 UUID —— 于是同一张图每次打开的 id 都不同，
    撤销栈、多选、跨会话定位全部对不上，去重也无键可用。

    但仅用「类别 + 类型 + 几何」做指纹会让两个完全相同的标注拿到同一个 id，
    也会让「前 24 个点相同、后面不同」的长多边形撞 id。这里：
      - 几何指纹使用完整多边形（不再截断）；
      - 同一张图内维护 seen，撞 id 时追加确定性序号；
      - 已带 id 但重复的项也会被改成唯一 id，避免前端选择/删除一次命中两条。
    """
    fixed = 0
    seen = set()
    for a in annotations:
        if not isinstance(a, dict):
            continue
        aid = a.get("id")
        if aid and aid not in seen:
            seen.add(aid)
            continue
        d = a.get("data") or {}
        b = d.get("bbox") if isinstance(d.get("bbox"), dict) else {}
        if b and all(k in b for k in ("x", "y", "w", "h")):
            geo = "%.1f,%.1f,%.1f,%.1f" % (b["x"], b["y"], b["w"], b["h"])
        else:
            poly = d.get("polygon") or []
            pts = [p for p in poly if isinstance(p, (list, tuple)) and len(p) >= 2]
            geo = "poly%d:%s" % (len(pts), "|".join("%.1f,%.1f" % (p[0], p[1]) for p in pts))
        key = "%s|%s|%s" % (a.get("class_id"), a.get("type"), geo)
        base = hashlib.sha1(key.encode("utf-8", "replace")).hexdigest()[:32]
        cand, n = base, 1
        while cand in seen:
            n += 1
            cand = hashlib.sha1(("%s|%d" % (key, n)).encode("utf-8", "replace")).hexdigest()[:32]
        a["id"] = cand
        seen.add(cand)
        fixed += 1
    return fixed


def _rotate_ann_backup(pid: str, iid: str, p: str) -> None:
    """把现有标注文件滚存到 annotations/.bak/<iid>.<N>.json，保留 ANN_BAK_KEEP 代（P1-2）。

    .bak 目录名不以 .json 结尾，不会混进 annotation_files() 的扫描结果。
    备份失败只记日志不阻断保存：主路径丢一次备份的代价，远小于让整次保存失败。
    """
    try:
        if not os.path.exists(p) or os.path.getsize(p) == 0:
            return
        with open(p, "rb") as f:
            raw = f.read()
        bakdir = safe_join(proot(pid), "annotations", ".bak")
        fsops.makedirs(bakdir)
        # 滚动：<N-1>.json -> <N>.json，最旧一代直接被覆盖丢弃
        for i in range(ANN_BAK_KEEP - 1, 0, -1):
            src = safe_join(bakdir, "%s.%d.json" % (iid, i))
            dst = safe_join(bakdir, "%s.%d.json" % (iid, i + 1))
            if os.path.exists(src):
                fsops.replace(src, dst)
        # 走 iojson（tmp + replace 原子写），不用裸 open 写数据文件
        iojson.write_bytes(safe_join(bakdir, iid + ".1.json"), raw)
    except OSError as e:
        log.warning("标注备份滚存失败（保存继续，本次不留备份）：%s/%s：%s", pid[:8], iid[:8], e)


def save_annotations(pid: str, iid: str, annotations: list, expected_version: int) -> dict:
    with _ann_lock:
        if not get_image(pid, iid):
            raise ValueError("图片不存在")
        ensure_ann_ids(annotations)   # 落盘前统一补稳定 id，所有写入路径都覆盖
        cur = get_annotations(pid, iid, strict=True)
        if expected_version is not None and cur.get("version") != expected_version:
            return {"conflict": True, "server_version": cur.get("version")}
        # 标注的 class_id 已回到有效类别集合时，清掉历史遗留的失效标记，
        # 否则「删除类别 → 改回有效类别」后校验仍会永久报 deleted_class 错误并阻断导出。
        valid_ids = {c["id"] for c in get_classes(pid)}
        for a in annotations:
            if a.get("invalid_class") and a.get("class_id") in valid_ids:
                a.pop("invalid_class", None)
            # 协作字段预留：单机阶段先落默认值（owner=local、rev=0）。
            # 未来接多用户/多标注比对时，标注记录本身就已带归属与修订号，无需再迁移数据。
            if not a.get("owner"):
                a["owner"] = "local"
            if not isinstance(a.get("rev"), int):
                a["rev"] = 0
        status = derive_status(annotations)
        ahash = calc_hash(annotations)
        newv = cur.get("version", 1) + 1
        p = safe_join(proot(pid), "annotations", iid + ".json")
        old_raw = None
        if os.path.exists(p) and os.path.getsize(p) > 0:
            try:
                with open(p, "rb") as f:
                    old_raw = f.read()
            except OSError:
                old_raw = None
            _rotate_ann_backup(pid, iid, p)
        iojson.write_json(p + ".tmp", {"version": newv, "annotations": annotations,
                                       "annotation_hash": ahash, "updated_at": time.time()})
        fsops.replace(p + ".tmp", p)
        # P1-7：JSON 已落位而索引更新失败时，DB 的 status/version/annotation_hash 停在
        # 旧值——列表状态标记滞后（实际已标注仍显示未标注）、快照比对失真。先重试一次
        # （SQLite 偶发 busy），仍失败就把 JSON 回滚到上一版，保持两边一致，返回同步失败
        # 让前端当普通保存失败处理——用户重试即可，不会出现「看着保存成功其实没保存」。
        try:
            update_image(pid, iid, status=status, version=newv, annotation_hash=ahash)
        except Exception:
            log.exception("标注索引更新失败 %s/%s v%d，0.15s 后重试", pid[:8], iid[:8], newv)
            time.sleep(0.15)
            try:
                update_image(pid, iid, status=status, version=newv, annotation_hash=ahash)
            except Exception:
                log.exception("标注索引更新重试仍失败 %s/%s，回滚 JSON 到上一版", pid[:8], iid[:8])
                if old_raw is not None:
                    try:
                        iojson.write_bytes(p, old_raw)      # 原子写回旧内容
                    except Exception:
                        log.exception("回滚标注文件失败 %s/%s：JSON(v%d) 与索引已不一致，"
                                      "可用 annotations/.bak/%s.1.json 手工恢复",
                                      pid[:8], iid[:8], newv, iid)
                return {"conflict": False, "sync_failed": True,
                        "server_version": cur.get("version", 1),
                        "message": "索引同步失败，本次保存已回滚，请重试"}
        return {"version": newv, "annotation_hash": ahash, "conflict": False}


def renumber_global(pid: str) -> None:
    """全局连续编号：按图片创建时间→标注创建时间顺序重排 seq。"""
    conn = _db(pid)
    try:
        order = [r["id"] for r in conn.execute(
            "SELECT id FROM images ORDER BY created_at")]
    finally:
        conn.close()
    n = 0
    for iid in order:
        data = get_annotations(pid, iid)
        anns = sorted(data.get("annotations", []), key=lambda a: a.get("created_at", 0))
        changed = False
        for a in anns:
            n += 1
            if a.get("seq") != n:
                a["seq"] = n
                changed = True
        if changed:
            p = safe_join(proot(pid), "annotations", iid + ".json")
            iojson.write_json(p + ".tmp", data)
            fsops.replace(p + ".tmp", p)


def annotation_files(pid: str) -> list:
    d = safe_join(proot(pid), "annotations")
    return [f[:-5] for f in os.listdir(d) if f.endswith(".json")]
