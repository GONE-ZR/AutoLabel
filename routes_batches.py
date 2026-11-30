# -*- coding: utf-8 -*-
"""批次路由：用户自定义磁盘文件夹 + 文件夹批量导入 + 删除后自动重排编号。

一个「批次」= 用户指定的一个真实文件夹（图片原样存在那里，AutoLabel 只登记不复制），
页面里以文件夹卡片呈现，点开就能看图、删图、编号。
"""
import io
import logging
import os
import time

from flask import Blueprint, jsonify, request

import fsops
import iojson
import storage
import tasks
from utils import (MAX_IMAGE_PIXELS, NAME_RESERVE_LOCK, api_error,
                   content_hash_from_bytes, new_id, safe_join)

from appcommon import ALLOWED, audit

log = logging.getLogger("autolabel")

bp = Blueprint("batches", __name__)

MAX_IMPORT = 2000


def _proj(pid):
    storage.proot(pid)


# ---------- 批次本身 ----------

@bp.route("/api/projects/<pid>/batches")
def api_batches_list(pid):
    try:
        _proj(pid)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    return jsonify({"batches": storage.list_batches(pid)})


@bp.route("/api/projects/<pid>/batches", methods=["POST"])
def api_batches_create(pid):
    try:
        _proj(pid)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    data = request.get_json(silent=True) or {}
    # 幂等（审计 🔵19）：同名批次直接 409，连点两次不再静默建出两个同名文件夹登记
    name_probe = str(data.get("name") or "").strip()[:60]
    if name_probe and any(b.get("name") == name_probe for b in storage.list_batches(pid)):
        return api_error("duplicate", f"已存在同名批次「{name_probe}」", 409,
                         "可在批次列表中直接使用它")
    try:
        b = storage.create_batch(pid, data.get("name"), data.get("folder"),
                                 fmt=data.get("fmt"), width=data.get("width") or 3,
                                 start=data.get("start") if isinstance(data.get("start"), int) else 1)
    except ValueError as e:
        return api_error("bad_batch", str(e), 400)
    except OSError as e:
        return api_error("bad_folder", "无法创建目录：%s" % e, 400)
    audit("batch_create", "%s %s -> %s" % (pid, b["name"], b["folder"]))
    return jsonify({"ok": True, "batch": b})


@bp.route("/api/projects/<pid>/batches/<bid>")
def api_batch_detail(pid, bid):
    try:
        b = storage.get_batch(pid, bid)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    return jsonify({"batch": b, "images": _batch_images_out(pid, b)})


@bp.route("/api/projects/<pid>/batches/<bid>", methods=["PATCH"])
def api_batch_patch(pid, bid):
    data = request.get_json(silent=True) or {}
    try:
        b = storage.save_batch_rule(pid, bid, fmt=data.get("fmt"),
                                   width=data.get("width"), start=data.get("start"),
                                   name=data.get("name"))
    except ValueError as e:
        return api_error("bad_batch", str(e), 400)
    audit("batch_patch", "%s %s" % (pid, bid))
    return jsonify({"ok": True, "batch": b})


@bp.route("/api/projects/<pid>/batches/<bid>", methods=["DELETE"])
def api_batch_delete(pid, bid):
    if request.args.get("confirm") != "1":
        return api_error("need_confirm", "删除批次需二次确认（confirm=1）", 400,
                         "默认只解除登记，不动你文件夹里的图片")
    delete_files = request.args.get("files") == "delete"
    try:
        r = storage.delete_batch(pid, bid, delete_files=delete_files)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    audit("batch_delete", "%s %s files=%s" % (pid, bid, delete_files))
    return jsonify({"ok": True, **r})


# ---------- 图片 ----------

def _batch_images_out(pid: str, b: dict) -> list:
    out = []
    for img in storage.list_batch_images(pid, b["id"]):
        out.append({
            "id": img["id"], "name": img["orig_name"], "src_name": img.get("src_name") or "",
            "width": img["width"], "height": img["height"],
            "missing": not os.path.exists(img.get("abs_path") or ""),
            "abs_path": img.get("abs_path") or "",
            "thumb": "/api/projects/%s/images/%s/thumb" % (pid, img["id"]),
            "file": "/api/projects/%s/images/%s/file" % (pid, img["id"]),
        })
    return out


@bp.route("/api/projects/<pid>/batches/<bid>/images")
def api_batch_images(pid, bid):
    try:
        b = storage.get_batch(pid, bid)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    return jsonify({"batch": b, "images": _batch_images_out(pid, b)})


@bp.route("/api/projects/<pid>/batches/<bid>/images/<iid>", methods=["DELETE"])
def api_batch_image_delete(pid, bid, iid):
    """删单张：先从磁盘/登记里删掉，再按批次规则把剩下的整体重排 1..N。"""
    if request.args.get("confirm") != "1":
        return api_error("need_confirm", "删除图片需二次确认（confirm=1）", 400)
    hard = request.args.get("hard", "1") != "0"
    try:
        img = storage.get_image(pid, iid)
        if not img or img.get("batch_id") != bid:
            return api_error("not_found", "该图片不属于这个批次", 404)
        storage.delete_image(pid, iid, hard=hard)
        rn = storage.renumber_batch(pid, bid)
    except ValueError as e:
        return api_error("bad_id", str(e), 400)
    audit("batch_image_delete", "%s %s %s" % (pid, bid, iid))
    return jsonify({"ok": True, "renumbered": rn["count"], "changed": rn["changed"]})


@bp.route("/api/projects/<pid>/batches/<bid>/images/delete", methods=["POST"])
def api_batch_images_delete(pid, bid):
    """批量删：一次删完统一重排（避免删一张重排一次）。"""
    data = request.get_json(silent=True) or {}
    ids = data.get("ids") or []
    if not isinstance(ids, list) or not ids:
        return api_error("bad_ids", "ids 需为非空数组", 400)
    if data.get("confirm") is not True:
        return api_error("need_confirm", "批量删除需二次确认（confirm=true）", 400)
    hard = data.get("hard", True) is not False
    n = 0
    for iid in ids:
        img = storage.get_image(pid, iid)
        if not img or img.get("batch_id") != bid:
            continue
        storage.delete_image(pid, iid, hard=hard)
        n += 1
    rn = storage.renumber_batch(pid, bid)
    audit("batch_images_delete", "%s %s n=%s" % (pid, bid, n))
    return jsonify({"ok": True, "deleted": n, "renumbered": rn["count"],
                    "changed": rn["changed"]})


@bp.route("/api/projects/<pid>/batches/<bid>/renumber", methods=["POST"])
def api_batch_renumber(pid, bid):
    data = request.get_json(silent=True) or {}
    try:
        r = storage.renumber_batch(pid, bid, fmt=data.get("fmt"),
                                  width=data.get("width"), start=data.get("start"),
                                  order=data.get("order") or "name")
    except ValueError as e:
        return api_error("bad_rule", str(e), 400)
    audit("batch_renumber", "%s %s n=%s" % (pid, bid, r["count"]))
    return jsonify({"ok": True, **r})


@bp.route("/api/projects/<pid>/batches/<bid>/order", methods=["POST"])
def api_batch_order(pid, bid):
    """保存批次自定义编号顺序（body: {ids: [图片id...]}，自定义排序用）。"""
    try:
        storage.get_batch(pid, bid)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    data = request.get_json(silent=True) or {}
    ids = data.get("ids")
    if not isinstance(ids, list):
        return api_error("bad_ids", "ids 需为图片 id 数组", 400)
    n = storage.save_batch_order(pid, bid, ids)
    audit("batch_order", "%s %s n=%s" % (pid, bid, n))
    return jsonify({"ok": True, "saved": n})


# ---------- 文件夹导入 ----------

def _collect(src: str, recursive: bool) -> list:
    files = []
    if recursive:
        for dirpath, dirnames, filenames in os.walk(src):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for fn in filenames:
                if fn.startswith("."):
                    continue
                if os.path.splitext(fn)[1].lower() in ALLOWED:
                    files.append(os.path.join(dirpath, fn))
    else:
        for fn in os.listdir(src):
            p = os.path.join(src, fn)
            if fn.startswith(".") or not os.path.isfile(p):
                continue
            if os.path.splitext(fn)[1].lower() in ALLOWED:
                files.append(p)
    files.sort(key=lambda p: storage.natural_key(os.path.basename(p)))
    return files


def _unique_target(folder: str, name: str) -> str:
    target = os.path.join(folder, name)
    if not os.path.exists(target):
        return target
    stem, ext = os.path.splitext(name)
    k = 2
    while os.path.exists(os.path.join(folder, "%s_%d%s" % (stem, k, ext))):
        k += 1
    return os.path.join(folder, "%s_%d%s" % (stem, k, ext))


@bp.route("/api/projects/<pid>/batches/<bid>/import", methods=["POST"])
def api_batch_import(pid, bid):
    """从某个文件夹批量导入到这个批次：文件落到批次目录，登记后才可在页面里操作。

    审计 🟡5：旧实现同步逐张读盘+解码，2000 张在隧道 100 秒下必超时（客户端断开
    而服务端继续跑，用户看不到结果易重复提交）。改为异步任务：立即返回 task_id，
    前端用 trackTask 轮询进度与结果（与导入标注/导出同一套机制）。"""
    try:
        b = storage.get_batch(pid, bid)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    data = request.get_json(silent=True) or {}
    src = str(data.get("src_dir") or "").strip()
    if not src:
        return api_error("bad_src", "请提供要导入的文件夹路径", 400)
    src = os.path.abspath(os.path.expanduser(src))
    if not os.path.isdir(src):
        return api_error("bad_src", "源文件夹不存在：%s" % src, 400)
    mode = "move" if data.get("mode") == "move" else "copy"
    recursive = bool(data.get("recursive"))
    files = _collect(src, recursive)
    if not files:
        return api_error("no_files", "这个文件夹里没有 jpg / png / webp 图片", 400)
    if len(files) > MAX_IMPORT:
        return api_error("too_many", "一次最多导入 %d 张（实际 %d），请分批"
                         % (MAX_IMPORT, len(files)), 400)
    if not tasks.acquire_project_lock(pid, "import"):
        return api_error("project_busy", "该项目已有任务进行中", 423, "请等待完成后再试")

    renumber = data.get("renumber", True) is not False

    def run(t):
        from PIL import Image, ImageOps
        root = storage.proot(pid)
        folder = b["folder"]
        fsops.makedirs(folder)
        existing = storage.image_hashes(pid)
        metas, dup, failed = [], 0, []
        for path in files:
            if t.should_stop():
                break
            t.step()
            try:
                with open(path, "rb") as fh:
                    raw = fh.read()
                if len(raw) > 20 * 1024 * 1024:
                    failed.append({"name": os.path.basename(path), "error": "单图超过 20MB"})
                    continue
                pil = Image.open(io.BytesIO(raw))
                if pil.width * pil.height > MAX_IMAGE_PIXELS:
                    failed.append({"name": os.path.basename(path),
                                   "error": f"图片像素过大（{pil.width}×{pil.height}，上限 {MAX_IMAGE_PIXELS}）"})
                    continue
                fmt = (pil.format or "JPEG").upper()
                if fmt not in ("JPEG", "JPG", "PNG", "WEBP"):
                    failed.append({"name": os.path.basename(path), "error": "不支持的格式 %s" % fmt})
                    continue
                orient = 1
                try:
                    orient = int((pil.getexif() or {}).get(274, 1))
                except (TypeError, ValueError):
                    orient = 1
                same_file = os.path.abspath(path) == os.path.abspath(os.path.join(folder, os.path.basename(path)))
                # 查名 + 复制/移动/重写必须串行，否则并发上传会覆盖同名目标。
                with NAME_RESERVE_LOCK:
                    target = _unique_target(folder, os.path.basename(path))
                    if orient not in (1, 0):
                        # 有 EXIF 旋转：按校正后的方向重写一份，保证标注坐标与显示一致
                        im = ImageOps.exif_transpose(pil)
                        if fmt == "PNG":
                            im.save(target, "PNG")
                        elif fmt == "WEBP":
                            im.save(target, "WEBP", quality=90)
                        else:
                            im.convert("RGB").save(target, "JPEG", quality=92)
                        if not same_file and mode == "move":
                            fsops.remove(path)          # 移动模式：源文件已重写进目标，删掉原件
                        pil = Image.open(target)
                    elif not same_file:
                        if mode == "move":
                            fsops.move(path, target)
                        else:
                            fsops.copy(path, target)
                with open(target, "rb") as fh:
                    data_bytes = fh.read()
                h = content_hash_from_bytes(data_bytes)
                if h in existing:
                    # 内容重复：不登记，把刚复制/移动过来的那份清掉（移动模式要还原回去）
                    dup += 1
                    if not same_file and os.path.exists(target):
                        if mode == "move" and os.path.exists(path) is False:
                            fsops.move(target, path)
                        elif mode == "copy":
                            fsops.remove(target)
                    continue
                existing.add(h)
                th = pil.copy()
                th.thumbnail((320, 320))
                tbuf = io.BytesIO()
                th.convert("RGB").save(tbuf, "WEBP", quality=80)
                iojson.write_bytes(safe_join(root, "thumbs", h + ".webp"), tbuf.getvalue())
                metas.append({
                    "id": new_id(), "filename": os.path.basename(target),
                    "orig_name": os.path.basename(target), "src_name": os.path.basename(target),
                    "hash": h, "width": pil.width, "height": pil.height,
                    "size": len(data_bytes), "batch_id": bid,
                    "abs_path": target, "created_at": time.time(),
                })
            except Exception as e:      # 单张失败不影响整批
                log.exception("批次导入失败 %s", path)
                failed.append({"name": os.path.basename(path), "error": str(e)[:120]})
                t.add_error("%s：%s" % (os.path.basename(path), str(e)[:80]))

        if metas and not t.should_stop():
            storage.insert_images(pid, metas)
            rn = storage.renumber_batch(pid, bid) if renumber else None
        else:
            rn = None
        audit("batch_import", "%s %s +%s dup=%s src=%s" % (pid, bid, len(metas), dup, src))
        return {"imported": len(metas), "duplicates": dup,
                "failed": failed[:20], "total": len(files),
                "renumbered": (rn or {}).get("count", 0),
                "examples": (rn or {}).get("examples", [])[:5]}

    tid = tasks.manager.submit("batch_import", run, pid=pid, total=len(files),
                               label="导入批次（%s）" % b["name"])
    return jsonify({"ok": True, "task_id": tid, "total": len(files),
                    "batch": storage.get_batch(pid, bid)})
