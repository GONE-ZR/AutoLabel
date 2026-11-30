# -*- coding: utf-8 -*-
"""版本快照：只存元数据绝不复制图片（图片按内容哈希不可变）。
回退语义：新增图 → isolation/；删除过的图 → 从 isolation/deleted/ 恢复；
标注/分组/标签整体覆盖。回退前自动备份（最多保留 5 个）。"""
import contextlib
import os
import shutil
import time

import fsops
import iojson
from utils import load_json, new_id, safe_join

import storage

MAX_SNAPSHOTS = 30
MAX_BACKUPS = 5
MAX_DIFF_IMAGES = 5000


def _snap_path(pid: str, sid: str) -> str:
    return safe_join(storage.proot(pid), "snapshots", sid + ".json")


def create_snapshot(pid: str, name: str, note: str = "", backup: bool = False) -> dict:
    project = storage.get_project(pid)
    if len(project.get("snapshots", [])) >= MAX_SNAPSHOTS and not backup:
        raise ValueError(f"快照数量已达上限 {MAX_SNAPSHOTS} 个，请先清理")
    classes = storage.get_classes(pid)
    conn = storage._db(pid)
    try:
        rows = [storage.row_to_dict(r) for r in conn.execute("SELECT * FROM images")]
        tag_map = {}
        for r in conn.execute("SELECT image_id, tag_id FROM image_tags"):
            tag_map.setdefault(r["image_id"], []).append(r["tag_id"])
    finally:
        conn.close()
    images = []
    for row in rows:
        # strict=True：标注文件损坏时立刻报错中止，而不是把空标注写进快照造成静默丢失
        data = storage.get_annotations(pid, row["id"], strict=True)
        images.append({
            "id": row["id"], "filename": row["filename"], "hash": row["hash"],
            "orig_name": row["orig_name"], "src_name": row.get("src_name") or "",
            "batch_id": row.get("batch_id"), "abs_path": row.get("abs_path") or "",
            "width": row["width"], "height": row["height"],
            "size": row["size"], "group_id": row["group_id"], "archived": row["archived"],
            "annotation_hash": row["annotation_hash"],
            "annotations": data.get("annotations", []),
            "tags": tag_map.get(row["id"], []),
        })
    sid = new_id()[:12]
    snap = {
        "id": sid,
        "name": ("回退前备份 " + time.strftime("%m-%d %H:%M")) if backup else (name or "快照 " + time.strftime("%m-%d %H:%M")),
        "note": note, "created_at": time.time(), "backup": backup,
        "project_name": project.get("name"),
        "classes": classes, "groups": project.get("groups", []), "tags": project.get("tags", []),
        "numbering": project.get("numbering", {}),
        "images": images,
    }
    p = _snap_path(pid, sid)
    iojson.write_json(p + ".tmp", snap)
    fsops.replace(p + ".tmp", p)
    entry = {"id": sid, "name": snap["name"], "note": note, "backup": backup,
             "created_at": snap["created_at"], "image_count": len(images),
             "size": os.path.getsize(p)}

    def _append(project):
        project.setdefault("snapshots", []).append(entry)
        # 备份快照最多 5 个，超出按时间清理
        backups = sorted([s for s in project["snapshots"] if s.get("backup")],
                         key=lambda s: s["created_at"])
        for old in backups[:-MAX_BACKUPS]:
            project["snapshots"].remove(old)
            fsops.remove(_snap_path(pid, old["id"]))

    storage.edit_project(pid, _append)
    return entry


def list_snapshots(pid: str) -> list:
    return sorted(storage.get_project(pid).get("snapshots", []),
                  key=lambda s: s["created_at"], reverse=True)


def get_snapshot(pid: str, sid: str) -> dict:
    if not sid or not sid.isalnum():
        raise ValueError("非法快照 id")
    snap = load_json(_snap_path(pid, sid))
    if not snap:
        raise ValueError("快照不存在")
    return snap


def delete_snapshot(pid: str, sid: str) -> None:
    def _drop(project):
        project["snapshots"] = [s for s in project.get("snapshots", []) if s["id"] != sid]

    storage.edit_project(pid, _drop)
    fsops.remove(_snap_path(pid, sid))


def rename_snapshot(pid: str, sid: str, name: str, note: str = None) -> dict:
    snap = get_snapshot(pid, sid)
    snap["name"] = name[:60] or snap["name"]
    if note is not None:
        snap["note"] = note[:200]
    p = _snap_path(pid, sid)
    iojson.write_json(p + ".tmp", snap)
    fsops.replace(p + ".tmp", p)

    def _rename(project):
        for s in project.get("snapshots", []):
            if s["id"] == sid:
                s["name"] = snap["name"]
                s["note"] = snap.get("note", "")

    storage.edit_project(pid, _rename)
    return snap


def classes_diff(pid: str, sid: str) -> dict:
    """快照类别与当前类别的差异（P0-2）。

    为什么必须做：快照里存了 classes 的完整副本。今天清理掉 N 个混入类别后，只要
    恢复「清理前创建的快照」，那 N 个类别原样回来，而标注里一条都没用到——用户会
    再次看到「类别又混进来了」。这条路径与「模型权重自动建类」是两条独立路径，只修
    后者，恢复旧快照仍会复现。"""
    snap = get_snapshot(pid, sid)
    snap_map = {c["id"]: c["name"] for c in (snap.get("classes") or [])}
    cur_map = {c["id"]: c["name"] for c in storage.get_classes(pid)}
    only_in_snapshot = [n for i, n in snap_map.items() if i not in cur_map]
    only_in_current = [n for i, n in cur_map.items() if i not in snap_map]
    renamed = [{"id": i, "current": cur_map[i], "snapshot": snap_map[i]}
               for i in snap_map if i in cur_map and snap_map[i] != cur_map[i]]
    return {
        "only_in_snapshot": only_in_snapshot,
        "only_in_current": only_in_current,
        "renamed": renamed,
        "count": len(only_in_snapshot),
    }


def restore_snapshot(pid: str, sid: str, task=None, restore_classes: bool = True) -> dict:
    """精确还原。调用前须已获得项目锁。流程：
    1) 校验快照 → 2) 自动备份当前状态 → 3) staging 写全部标注文件并校验
    → 4) SQLite 单事务重建索引 → 5) 幂等文件搬运（isolation 进出）→ 6) 覆盖 project/classes。"""
    root = storage.proot(pid)
    snap = get_snapshot(pid, sid)
    snap_imgs = {im["id"]: im for im in snap["images"]}
    create_snapshot(pid, "", backup=True)

    staging = safe_join(root, "snapshots", ".staging")
    fsops.rmtree(staging)
    fsops.makedirs(staging)
    if task and not task.total:
        task.total = len(snap_imgs) * 2 + 1
    # Phase A：staging 写全部标注文件（不改现有状态，失败即中止）
    for im in snap["images"]:
        # 版本号沿用在版本体系内递增（P2）：旧实现用 int(time.time())，与正常保存的
        # 「+1 递增」是两套体系，系统时间回拨会让乐观锁判断异常。
        p_old = os.path.join(root, "annotations", im["id"] + ".json")
        cur_v = 1
        try:
            cur_v = int((load_json(p_old, None) or {}).get("version") or 1)
        except (TypeError, ValueError):
            cur_v = 1
        payload = {"version": cur_v + 1, "annotations": im["annotations"],
                   "annotation_hash": im["annotation_hash"], "restored_at": time.time()}
        iojson.write_json(os.path.join(staging, im["id"] + ".json"), payload)
        if task:
            task.step()

    # Phase B：SQLite 单事务重建
    conn = storage._db(pid)
    try:
        with conn:
            conn.execute("DELETE FROM image_tags")
            conn.execute("DELETE FROM images")
            for im in snap["images"]:
                conn.execute(
                    "INSERT INTO images(id,filename,orig_name,src_name,hash,width,height,size,"
                    "group_id,status,archived,version,annotation_hash,created_at,updated_at,"
                    "batch_id,abs_path)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (im["id"], im["filename"], im["orig_name"],
                     im.get("src_name") or im["orig_name"], im["hash"], im["width"],
                     im["height"], im["size"], im["group_id"],
                     storage.derive_status(im["annotations"]), im.get("archived", 0),
                     int(time.time()), im["annotation_hash"], im.get("created_at", time.time()),
                     time.time(), im.get("batch_id"), im.get("abs_path") or None))
            tag_pairs = [(im["id"], t) for im in snap["images"] for t in im.get("tags", [])]
            conn.executemany("INSERT OR IGNORE INTO image_tags(image_id, tag_id) VALUES(?,?)",
                             tag_pairs)
            # 派生数据同步收缩：快照之外的图片，其不确定度/向量一并清除，避免统计失真
            if snap_imgs:
                ph = ",".join("?" * len(snap_imgs))
                ids = list(snap_imgs)
                conn.execute(f"DELETE FROM image_uncertainty WHERE image_id NOT IN ({ph})", ids)
                conn.execute(f"DELETE FROM image_embeddings WHERE image_id NOT IN ({ph})", ids)
            else:
                conn.execute("DELETE FROM image_uncertainty")
                conn.execute("DELETE FROM image_embeddings")
    finally:
        conn.close()

    # Phase C：幂等文件搬运
    iso = safe_join(root, "isolation")
    iso_deleted = os.path.join(iso, "deleted")
    fsops.makedirs(iso_deleted)
    errors = []
    for row_id in storage.annotation_files(pid):
        if row_id not in snap_imgs:
            src = safe_join(root, "annotations", row_id + ".json")
            if os.path.exists(src):
                fsops.move(src, os.path.join(iso, "ann_" + row_id + ".json"))
    for iid, im in snap_imgs.items():
        src = os.path.join(staging, iid + ".json")
        if os.path.exists(src):
            fsops.move(src, safe_join(root, "annotations", iid + ".json"))
        # 批次图必须回原 abs_path（用户文件夹），不能一律塞回项目 images/。
        abs_path = str(im.get("abs_path") or "").strip()
        img_path = abs_path or safe_join(root, "images", im["filename"])
        if abs_path:
            fsops.makedirs(os.path.dirname(img_path))
        if not os.path.exists(img_path):
            # 从 isolation/deleted 找回被删除过的图片文件
            recovered = False
            for sub in (iso_deleted, iso):
                try:
                    names = os.listdir(sub)
                except OSError:
                    continue
                if im["filename"] in names:
                    fsops.makedirs(os.path.dirname(img_path))
                    fsops.move(safe_join(sub, im["filename"]), img_path)
                    recovered = True
                    break
            if not recovered:
                errors.append(f"图片 {im['orig_name']} 的文件已从隔离区清理，无法完全恢复")
        if task:
            task.step()
    # 快照之外的多余图片文件移入 isolation（不物理删除）
    keep = {im["filename"] for im in snap["images"]}
    images_dir = safe_join(root, "images")
    for fn in os.listdir(images_dir):
        if fn not in keep:
            fsops.move(os.path.join(images_dir, fn), os.path.join(iso, fn))
    fsops.rmtree(staging)

    # Phase D：覆盖 project.json / classes.json（在项目锁内，避免覆盖并发修改）
    def _restore_project_meta(project):
        project["groups"] = snap.get("groups", project.get("groups"))
        project["tags"] = snap.get("tags", project.get("tags"))
        project["numbering"] = snap.get("numbering", project.get("numbering"))

    storage.edit_project(pid, _restore_project_meta)
    restored_classes = 0
    if restore_classes:
        snap_classes = snap.get("classes")
        if snap_classes is not None:
            cur_classes = storage.get_classes(pid)
            storage.save_classes(pid, snap_classes)
            # 只统计「快照里有、当前没有」的数量：回退会把这些类别一并还原
            cur_ids = {c["id"] for c in cur_classes}
            restored_classes = sum(1 for c in snap_classes if c.get("id") not in cur_ids)
    return {"restored": len(snap_imgs), "errors": errors,
            "classes_restored": restored_classes if restore_classes else None}


def _state_of(pid: str, snap_id: str) -> dict:
    if snap_id == "current":
        conn = storage._db(pid)
        try:
            rows = [storage.row_to_dict(r) for r in conn.execute("SELECT * FROM images")]
            tag_map = {}
            for r in conn.execute("SELECT image_id, tag_id FROM image_tags"):
                tag_map.setdefault(r["image_id"], []).append(r["tag_id"])
        finally:
            conn.close()
        return {r["id"]: {"hash": r["annotation_hash"], "group": r["group_id"],
                          "tags": sorted(tag_map.get(r["id"], [])),
                          "name": r["orig_name"], "archived": r["archived"]} for r in rows}
    snap = get_snapshot(pid, snap_id)
    return {im["id"]: {"hash": im["annotation_hash"], "group": im["group_id"],
                       "tags": sorted(im.get("tags", [])), "name": im["orig_name"],
                       "archived": im.get("archived", 0)} for im in snap["images"]}


def diff_snapshots(pid: str, a: str, b: str) -> dict:
    sa, sb = _state_of(pid, a), _state_of(pid, b)
    union = set(sa) | set(sb)
    truncated = len(union) > MAX_DIFF_IMAGES
    added = sorted(i for i in set(sb) - set(sa))
    removed = sorted(i for i in set(sa) - set(sb))
    changed, group_changed = [], []
    for i in set(sa) & set(sb):
        if sa[i]["hash"] != sb[i]["hash"]:
            changed.append(i)
        elif sa[i]["group"] != sb[i]["group"] or sa[i]["tags"] != sb[i]["tags"]:
            group_changed.append(i)
    detail = {
        "added": [{"id": i, "name": sb[i]["name"]} for i in added],
        "removed": [{"id": i, "name": sa[i]["name"]} for i in removed],
        "annotations_changed": [
            {"id": i, "name": sa[i]["name"], "hash_a": sa[i]["hash"], "hash_b": sb[i]["hash"]}
            for i in changed],
        "group_tag_changed": [{"id": i, "name": sa[i]["name"],
                               "group_a": sa[i]["group"], "group_b": sb[i]["group"],
                               "tags_a": sa[i]["tags"], "tags_b": sb[i]["tags"]}
                              for i in group_changed],
    }
    if truncated:
        detail = {k: [] for k in detail}
    return {"truncated": truncated,
            "stats": {"added": len(added), "removed": len(removed),
                      "annotations_changed": len(changed),
                      "group_tag_changed": len(group_changed), "total": len(union)},
            **detail,
            "hint": "对比图片超过 5000 张，已降级为仅统计" if truncated else ""}


def isolation_stats(pid: str) -> dict:
    iso = safe_join(storage.proot(pid), "isolation")
    count, size = 0, 0
    for dirpath, _dirs, files in os.walk(iso):
        for fn in files:
            count += 1
            with contextlib.suppress(OSError):
                size += os.path.getsize(os.path.join(dirpath, fn))
    return {"count": count, "size": size}


def clear_isolation(pid: str) -> dict:
    """清空回收站，并回报是否真的删干净。

    旧实现用 shutil.rmtree(ignore_errors=True)：文件被占用时静默失败，
    接口照样返回成功，用户以为已清空。现在先把整个目录改名挪开，
    再尽力删除；删不掉的残留计入 failed，让前端能提示「部分文件被占用」。
    """
    iso = safe_join(storage.proot(pid), "isolation")
    st = isolation_stats(pid)
    failed = 0
    if os.path.isdir(iso):
        purge = iso + ".purge-%d" % int(time.time() * 1000)
        try:
            os.replace(iso, purge)
        except OSError:
            purge = iso          # 改不了名就原地删，至少不中断后续重建
        try:
            shutil.rmtree(purge)
        except OSError:
            left = 0
            for _dp, _dn, fns in os.walk(purge):
                left += len(fns)
            failed = left
    fsops.makedirs(iso)
    fsops.makedirs(os.path.join(iso, "deleted"))
    st["failed"] = failed
    return st
