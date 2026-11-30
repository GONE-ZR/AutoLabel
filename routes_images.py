# -*- coding: utf-8 -*-
"""图片路由：上传 / 列表 / 文件 / 标注保存 / 批量 / 划分 / 分组标签（由 app.py 拆出，路由行为不变）。"""
import contextlib
import io
import logging
import os
import re
import sqlite3
import time

from flask import Blueprint, jsonify, request, send_file

import fsops
import iojson
import splitting
import storage
import validation
import tasks
from utils import (MAX_IMAGE_PIXELS, NAME_RESERVE_LOCK, api_error,
                   content_hash_from_bytes, new_id, safe_join, under_root)

from appcommon import (ALLOWED, audit)

log = logging.getLogger("autolabel")


bp = Blueprint("images", __name__)


# ---------- 图片 ----------

# Windows 文件名非法字符（写进用户自建文件夹时必须清洗，否则 open() 直接失败）
_BAD_FN = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def _safe_stem(name: str, fallback: str = "image") -> str:
    s = _BAD_FN.sub("_", str(name or "")).strip().strip(".")
    return s[:80] or fallback


def _unique_path(folder: str, stem: str, ext: str) -> str:
    """同名不覆盖：存在就加 _2、_3…（用户文件夹里可能已有同名文件）"""
    target = os.path.join(folder, stem + ext)
    if not os.path.exists(target):
        return target
    k = 2
    while os.path.exists(os.path.join(folder, "%s_%d%s" % (stem, k, ext))):
        k += 1
    return os.path.join(folder, "%s_%d%s" % (stem, k, ext))




@bp.route("/api/projects/<pid>/images", methods=["POST"])
def api_images_upload(pid):
    try:
        storage.proot(pid)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    files = request.files.getlist("files")
    if not files:
        return api_error("no_files", "未收到任何文件", 400)
    if len(files) > 50:
        return api_error("too_many", "单批最多 50 张", 400,
                         "请分批上传（建议每批 ≤4 张以避开隧道 100MB 限制）")
    # 可选：上传时归入指定分组（档案）；非法分组回落默认
    group_id = (request.form.get("group_id") or "").strip()
    if group_id:
        proj = storage.get_project(pid)
        if not any(g["id"] == group_id for g in proj.get("groups", [])):
            group_id = ""
    # 归档目录：批次文件夹优先，其次项目设置的「图片文件夹」；都没有则沿用项目内 images/（哈希名）
    dest = ""
    batch_id = (request.form.get("batch_id") or "").strip()
    if batch_id:
        try:
            dest = storage.get_batch(pid, batch_id)["folder"]
        except ValueError as e:
            return api_error("not_found", str(e), 404)
    else:
        dest = (storage.get_project(pid).get("image_folder") or "").strip()
    if dest:
        try:
            fsops.makedirs(dest)
        except OSError as e:
            return api_error("bad_folder", "无法写入图片文件夹：%s" % e, 400)
    from PIL import Image, ImageOps
    root = storage.proot(pid)
    results = []
    new_metas = []
    existing = storage.image_hashes(pid)   # 一次查询全量哈希，替代逐张 image_by_hash
    # 上传后自动编号（在「编号」页开关）：整项目重排成 1..N，保证编号从小到大、
    # 与列表顺序一致；旧图编号可能平移，原名始终留在 src_name 里可追溯。
    nb = storage.get_project(pid).get("numbering") or {}
    auto_seq = bool(nb.get("auto_seq"))
    for f in files:
        raw_name = "".join(ch for ch in (f.filename or "image") if ch >= " " and ch != "\x7f")
        # 浏览器通常只发 basename，但 curl/脚本可以带 ../../；orig_name 会进入导出 ZIP，
        # 必须在入口就剥掉目录段，不能等导出时再相信历史数据。
        raw_name = os.path.basename(raw_name.replace("\\", "/")) or "image"
        stem, raw_ext = os.path.splitext(raw_name)
        # 截断超长名时保留扩展名，否则会被误判为不支持的格式
        orig = (stem[:80 - len(raw_ext)] + raw_ext) if raw_ext else stem[:80]
        orig = orig or "image"
        ext = raw_ext.lower()
        written = []   # 本张已落盘的文件：任何一步失败都在 except 里回收，不留孤儿
        data = b""
        try:
            raw = f.read()
            if len(raw) > 20 * 1024 * 1024:
                results.append({"ok": False, "orig_name": orig,
                                "error": "单图超过 20MB 上限"})
                continue
            if ext not in ALLOWED:
                results.append({"ok": False, "orig_name": orig,
                                "error": f"不支持的格式 {ext}（仅 jpg/jpeg/png/webp）"})
                continue
            img = Image.open(io.BytesIO(raw))
            if img.width * img.height > MAX_IMAGE_PIXELS:
                results.append({"ok": False, "orig_name": orig,
                                "error": f"图片像素过大（{img.width}×{img.height}，上限 {MAX_IMAGE_PIXELS}）"})
                continue
            fmt = (img.format or "JPEG").upper()
            img = ImageOps.exif_transpose(img)  # EXIF 方向校正，标注与显示统一基于校正图
            buf = io.BytesIO()
            if fmt in ("JPEG", "JPG", ""):
                img.convert("RGB").save(buf, "JPEG", quality=92)
                ext = ".jpg"
            elif fmt == "PNG":
                img.save(buf, "PNG")
                ext = ".png"
            elif fmt == "WEBP":
                img.save(buf, "WEBP", quality=90)
            else:
                results.append({"ok": False, "orig_name": orig, "error": f"不支持的格式 {fmt}"})
                continue
            data = buf.getvalue()
            h = content_hash_from_bytes(data)
            if h in existing:
                dup = storage.image_by_hash(pid, h)   # 仅重复时才单查一次
                results.append({"ok": True, "duplicate": True, "orig_name": orig,
                                "image": dup})
                continue
            existing.add(h)
            abs_path = ""
            written = []   # 本张已落盘的文件：INSERT 失败时回收，不留孤儿（审计 🟡8）
            if dest:
                # 用户指定了文件夹：图片原样落地、保留原文件名（仅做非法字符清洗与重名避让）。
                # 查名 + 落盘必须原子化，否则两个并发上传会选中同一个名字、后写覆盖先写。
                with NAME_RESERVE_LOCK:
                    fname = os.path.basename(
                        _unique_path(dest, _safe_stem(os.path.splitext(orig)[0]), ext))
                    target = os.path.join(dest, fname)
                    try:
                        iojson.write_bytes(target, data)
                    except Exception:
                        fsops.remove(target)
                        raise
                written.append(target)
                abs_path = target
            else:
                fname = h + ext
                written.append(os.path.join(root, "images", fname))
                iojson.write_bytes(written[-1], data)
            # 缩略图
            th = img.copy()
            th.thumbnail((320, 320))
            tbuf = io.BytesIO()
            th.convert("RGB").save(tbuf, "WEBP", quality=80)
            thumb_path = os.path.join(root, "thumbs", h + ".webp")
            iojson.write_bytes(thumb_path, tbuf.getvalue())
            written.append(thumb_path)
            meta = {"id": new_id(), "filename": fname, "orig_name": orig,
                    "src_name": orig,   # 上传原名，编号只改 orig_name
                    "hash": h,
                    "width": img.width, "height": img.height, "size": len(data),
                    "created_at": time.time()}
            if abs_path:
                meta["abs_path"] = abs_path
            if batch_id:
                meta["batch_id"] = batch_id
            if group_id:
                meta["group_id"] = group_id
            new_metas.append(meta)
            results.append({"ok": True, "orig_name": orig, "image": meta})
        except Exception as e:
            log.exception("上传处理失败 %s", orig)
            # 并发窗口另一请求可能已登记同内容图（UNIQUE 撞库）：按"重复"处理而不是 500
            try:
                h2 = content_hash_from_bytes(data) if len(data) else ""
                dup = storage.image_by_hash(pid, h2) if h2 else None
            except Exception:
                dup = None
            if dup is not None:
                results.append({"ok": True, "duplicate": True, "orig_name": orig,
                                "image": dup})
                continue
            # 回收本张已落盘的文件，避免"失败却留孤儿"（审计 🟡8）
            for p in written:
                with contextlib.suppress(OSError):
                    if os.path.exists(p):
                        fsops.remove(p)
            # 不透出异常原文（可能带磁盘路径），细节在服务端日志里（审计 🔵15）
            results.append({"ok": False, "orig_name": orig,
                            "error": f"处理失败：{type(e).__name__}，详情见服务端日志"})
    if new_metas:
        try:
            storage.insert_images(pid, new_metas)   # 单事务批量落库
        except sqlite3.IntegrityError:
            # 审计 🟡8：并发窗口另一请求已登记同内容图（hash UNIQUE），整批 INSERT 失败。
            # 旧实现直接 500 且已落盘文件成孤儿。改为逐张回退：撞库的按"重复"返回。
            # （sqlite3 必须在模块顶部 import：except 子句的异常类在异常发生那一刻求值，
            #   旧写法函数内 `import sqlite3 as _sq` 绑的是 _sq，sqlite3 名字不存在 → NameError
            #   顶掉真异常，回退逻辑从未生效过。审计 P0-1。）
            fallback = []
            for m in new_metas:
                try:
                    storage.insert_images(pid, [m])
                    fallback.append(m)
                except sqlite3.IntegrityError:
                    dup = storage.image_by_hash(pid, m["hash"])
                    results.append({"ok": True, "duplicate": True,
                                    "orig_name": m["orig_name"], "image": dup})
                    for res in results:   # 从待登记清单里移除该张的成功占位
                        if res.get("ok") and not res.get("duplicate") and \
                           res.get("image") and res["image"]["id"] == m["id"]:
                            results.remove(res)
                            break
            new_metas[:] = fallback
        if auto_seq:
            rn = storage.renumber_images(
                pid, None,
                prefix=str(nb.get("prefix") or ""),
                width=int(nb.get("width") or 0),
                start=nb.get("start") if isinstance(nb.get("start"), int) else 1,
                keep_original=bool(nb.get("keep_original", True)),
                order=nb.get("order") or "name",
                fmt=nb.get("fmt") or "{n}")
            for m in new_metas:   # 回填新名，前端提示与列表直接看到编号
                m["orig_name"] = rn["names"].get(m["id"], m["orig_name"])
            for res in results:
                img = res.get("image")
                if img and img.get("id") in rn["names"]:
                    res["orig_name"] = rn["names"][img["id"]]
    ok_n = sum(1 for r in results if r["ok"] and not r.get("duplicate"))
    if ok_n:
        audit("images_upload", f"{pid} +{ok_n}")
    return jsonify({"results": results})


def _numbering_args(src, pid):
    """解析「编号」页参数（预览 / 执行共用）。

    src 可以是 request.args 或 JSON dict。返回 (cfg, error_response)，
    cfg = {params, ids, batch_id, batch_name}。"""
    scope = str(src.get("scope") or "all")
    if scope not in ("all", "filtered", "selected"):
        return None, api_error("bad_scope", "scope 需为 all / filtered / selected", 400)

    fmt = None
    raw_fmt = src.get("fmt")
    if raw_fmt:
        try:
            fmt = storage.normalize_fmt(str(raw_fmt))
        except ValueError as e:
            return None, api_error("bad_fmt", str(e), 400)

    try:
        width = int(src.get("width") or 0)
        raw_start = src.get("start")
        start_v = 1 if raw_start in (None, "") else int(raw_start)
    except (TypeError, ValueError):
        return None, api_error("bad_param", "位宽 / 起始序号必须是整数", 400)
    if not 0 <= width <= 6:
        return None, api_error("bad_width", "位宽需在 0~6 之间（0 = 自动）", 400)
    if not 0 <= start_v <= 999999:
        return None, api_error("bad_start", "起始序号需在 0~999999 之间", 400)
    order = str(src.get("order") or "name")
    if order not in ("name", "upload"):
        return None, api_error("bad_order", "排序依据需为 name（文件名）或 upload（导入顺序）", 400)

    batch_id = str(src.get("batch") or "").strip() or None
    batch_name = ""
    if batch_id:
        try:
            batch_name = storage.get_batch(pid, batch_id)["name"]
        except ValueError as e:
            return None, api_error("not_found", str(e), 404)

    ids = None
    if scope == "selected":
        raw = src.get("ids") or []
        if isinstance(raw, str):
            raw = [x for x in re.split(r"[,\s]+", raw) if x]
        if not isinstance(raw, list) or not raw:
            return None, api_error("bad_ids", "按勾选编号时必须提供 ids", 400)
        if len(raw) > 5000:
            return None, api_error("too_many", "单次最多 5000 张", 400)
        ids = [str(x) for x in raw]
    elif scope == "filtered":
        flt = {k: src.get(k, "") for k in
               ("group", "tag", "status", "archived", "q", "uncertainty")}
        ids = [i["id"] for i in storage.list_images(pid, flt)["images"]]
        if not ids:
            return None, api_error("no_images", "当前筛选结果为空，没有可编号的图片", 400)
        if len(ids) > 5000:
            return None, api_error("too_many", "筛选结果超过 5000 张，请先缩小范围", 400)

    params = {"prefix": "", "width": width, "start": start_v,
              "keep_original": True, "order": order, "fmt": fmt}
    return {"params": params, "ids": ids, "batch_id": batch_id,
            "batch_name": batch_name}, None


@bp.route("/api/projects/<pid>/numbering/preview")
def api_numbering_preview(pid):
    """编号预览：只算不写，返回前 N 条「原名 → 新名」，供界面确认后再执行。"""
    try:
        storage.proot(pid)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    cfg, err = _numbering_args(request.args, pid)
    if err is not None:
        return err
    r = storage.numbering_preview(pid, cfg["ids"], **cfg["params"],
                                  batch_id=cfg["batch_id"], batch_name=cfg["batch_name"])
    r["scope"] = str(request.args.get("scope") or "all")
    r["batch"] = cfg["batch_id"]
    return jsonify(r)


@bp.route("/api/projects/<pid>/numbering/apply", methods=["POST"])
def api_numbering_apply(pid):
    """执行编号。带 batch 时走「批次物理改名」（用户文件夹里的文件名真的变），
    否则只改数据库里的显示/导出名。"""
    try:
        storage.proot(pid)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    data = request.get_json(silent=True) or {}
    cfg, err = _numbering_args(data, pid)
    if err is not None:
        return err
    if cfg["batch_id"] and not cfg["ids"]:
        r = storage.renumber_batch(pid, cfg["batch_id"],
                                   fmt=cfg["params"]["fmt"],
                                   width=cfg["params"]["width"] or None,
                                   start=cfg["params"]["start"],
                                   order=cfg["params"]["order"])
        audit("batch_renumber", "%s %s n=%s" % (pid, cfg["batch_id"], r["count"]))
        return jsonify({"ok": True, "count": r["count"], "changed": r["changed"],
                        "width": r["width"], "examples": r["examples"], "physical": True})
    r = storage.renumber_images(pid, cfg["ids"], **cfg["params"],
                               batch_id=cfg["batch_id"], batch_name=cfg["batch_name"])
    audit("images_numbering", "%s n=%s scope=%s order=%s"
          % (pid, r["count"], data.get("scope") or "all", cfg["params"]["order"]))
    out = {"ok": True, "count": r["count"], "changed": r["changed"],
           "width": r["width"], "examples": r["examples"]}
    if len(r["names"]) <= 200:   # 大批量不回全量映射，避免响应体膨胀
        out["names"] = r["names"]
    return jsonify(out)


@bp.route("/api/projects/<pid>/images")
def api_images_list(pid):
    flt = {k: request.args.get(k, "") for k in
           ("group", "tag", "status", "archived", "q", "uncertainty", "sort", "order")}
    try:
        data = storage.list_images(pid, flt)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    images = data["images"]
    if request.args.get("class_id"):
        want = int(request.args.get("class_id"))
        keep = []
        for img in images:
            anns = storage.get_annotations(pid, img["id"]).get("annotations", [])
            if any(a.get("class_id") == want for a in anns):
                keep.append(img)
        images = keep
        data["total"] = len(keep)
    for img in images:
        img["tags"] = data["tag_map"].get(img["id"], [])
    return jsonify(data)


@bp.route("/api/projects/<pid>/images/<iid>")
def api_image_detail(pid, iid):
    try:
        img = storage.get_image(pid, iid)
    except ValueError as e:
        return api_error("bad_id", str(e), 400)
    if not img:
        return api_error("not_found", "图片不存在", 404)
    d = storage.get_annotations(pid, iid)
    unc = storage.uncertainty_of(pid, iid)
    img["uncertainty"] = unc["score"] if unc else None
    img["uncertainty_at"] = unc["computed_at"] if unc else None
    return jsonify({"image": img, "annotations": d.get("annotations", []),
                    "version": d.get("version", 1), "tags": storage.image_tags_of(pid, iid)})


@bp.route("/api/projects/<pid>/images/<iid>/annotations", methods=["GET"])
def api_annotations_get(pid, iid):
    """只读标注端点：供脚本/排障直取，不必解析图片详情接口。
    写入仍走 PUT（带版本号 + CSRF），此处不引入任何写路径。"""
    try:
        img = storage.get_image(pid, iid)
    except ValueError as e:
        return api_error("bad_id", str(e), 400)
    if not img:
        return api_error("not_found", "图片不存在", 404)
    d = storage.get_annotations(pid, iid)
    return jsonify({"version": d.get("version", 1),
                    "annotations": d.get("annotations", [])})


@bp.route("/api/projects/<pid>/images/<iid>/file")
def api_image_file(pid, iid):
    try:
        img = storage.get_image(pid, iid)
    except ValueError as e:
        return api_error("bad_id", str(e), 400)
    if not img:
        return api_error("not_found", "图片不存在", 404)
    root = storage.proot(pid)
    p = storage.image_path(pid, img)
    if img.get("abs_path"):
        # 批次图在用户自己的文件夹里：不做项目目录的越权校验，只确认文件还在
        if not os.path.exists(p):
            return api_error("missing_file", "批次文件夹里的这张图不在了（可能被移动或删除）", 404)
    elif not under_root(p, os.path.join(root, "images")):
        return api_error("bad_path", "路径校验失败", 400)
    if request.args.get("variant") == "display" and img["width"] * img["height"] > 20_000_000:
        # 超过 2000 万像素：服务端降采样生成显示缓存（存储与导出仍用原图坐标）。
        # 对超过硬上限的历史图片不再解码，直接给原图，避免一个请求打满内存。
        if img["width"] * img["height"] > MAX_IMAGE_PIXELS:
            return send_file(p, conditional=True, max_age=3600)
        cache = safe_join(root, "thumbs", img["hash"] + ".d.jpg")
        if not os.path.exists(cache):
            from PIL import Image
            im = Image.open(p)
            im.thumbnail((4096, 4096))
            b = io.BytesIO()
            im.convert("RGB").save(b, "JPEG", quality=88)
            iojson.write_bytes(cache, b.getvalue())
        p = cache
    if not os.path.exists(p):
        return api_error("missing_file", "图片文件缺失（可能已被隔离区清理）", 404)
    return send_file(p, conditional=True, max_age=3600)


@bp.route("/api/projects/<pid>/images/<iid>/thumb")
def api_image_thumb(pid, iid):
    try:
        img = storage.get_image(pid, iid)
    except ValueError as e:
        return api_error("bad_id", str(e), 400)
    if not img:
        return api_error("not_found", "图片不存在", 404)
    p = safe_join(storage.proot(pid), "thumbs", img["hash"] + ".webp")
    if not os.path.exists(p):
        return api_error("missing_file", "缩略图缺失", 404)
    return send_file(p, mimetype="image/webp", conditional=True, max_age=86400)


@bp.route("/api/projects/<pid>/images/<iid>", methods=["DELETE"])
def api_image_delete(pid, iid):
    if request.args.get("confirm") != "1":
        return api_error("need_confirm", "删除图片需二次确认（confirm=1）", 400)
    hard = request.args.get("hard") == "1"
    try:
        r = storage.delete_image(pid, iid, hard=hard)
    except ValueError as e:
        return api_error("bad_id", str(e), 400)
    audit("image_delete", f"{pid} {iid} hard={hard} files={len(r['removed_files'])}")
    return jsonify({"ok": True, **r})


@bp.route("/api/projects/<pid>/images/<iid>/annotations", methods=["PUT"])
def api_annotations_save(pid, iid):
    data = request.get_json(silent=True) or {}
    anns = data.get("annotations")
    ver = data.get("version")
    if not isinstance(anns, list):
        return api_error("bad_payload", "annotations 必须为数组", 400)
    # 空保存守卫：把非空标注覆盖成空是高危动作（撤销过头、画布异常都会走到这），
    # 未显式 confirm_clear 一律拒绝——误操作在这里被挡死，真想清空走前端确认框。
    if not anns and not data.get("confirm_clear"):
        try:
            cur = storage.get_annotations(pid, iid, strict=True)
        except ValueError:
            cur = {}
        if cur.get("annotations"):
            audit("ann_clear_blocked", f"{pid} {iid[:8]} n={len(cur['annotations'])}")
            return api_error("clear_confirm_needed",
                             f"这次保存会清空这张图的 {len(cur['annotations'])} 个标注", 409,
                             "前端需弹确认框，用户确认后携带 confirm_clear=true 重发")
    try:
        r = storage.save_annotations(pid, iid, anns, ver)
    except ValueError as e:
        return api_error("bad_id", str(e), 400)
    if r.get("conflict"):
        audit("ann_save_conflict", f"{pid} {iid[:8]} n={len(anns)} 客户端v{ver} 服务器v{r['server_version']}")
        return api_error("version_conflict",
                         "该图片已在其他窗口被修改，请刷新后重试", 409,
                         f"服务器版本 v{r['server_version']}")
    if r.get("sync_failed"):
        # P1-7：JSON 与索引不同步时已回滚到上一版，明确告知用户本次保存未生效
        audit("ann_save_sync_failed", f"{pid} {iid[:8]} n={len(anns)}")
        return api_error("index_sync_failed",
                         "保存未生效：标注索引同步失败，内容已回滚到上一版", 500,
                         "请重试；若反复出现请查看 logs/error.log")
    audit("ann_save", f"{pid} {iid[:8]} n={len(anns)} -> v{r.get('version')}")
    return jsonify(r)


@bp.route("/api/projects/<pid>/images/<iid>/annotations/dedupe", methods=["POST"])
def api_annotations_dedupe(pid, iid):
    """合并当前图片里「同一目标被标了多次」的重复框。

    只处理同类且几何重叠的条目，不同类别的嵌套（门里嵌窗）一律保留。
    默认只算不写（dry_run），带 apply=true 才落盘——先让用户看见会删几条。
    """
    data = request.get_json(silent=True) or {}
    try:
        cur = storage.get_annotations(pid, iid, strict=True)
    except ValueError as e:
        return api_error("bad_id", str(e), 400)
    anns = cur.get("annotations") or []
    if len(anns) < 2:
        return jsonify({"before": len(anns), "after": len(anns), "dropped": 0,
                        "applied": False, "version": cur.get("version")})
    kept, dropped = validation.dedupe_annotations(anns)
    if not data.get("apply"):
        return jsonify({"before": len(anns), "after": len(kept), "dropped": dropped,
                        "applied": False, "version": cur.get("version")})
    if not dropped:
        return jsonify({"before": len(anns), "after": len(anns), "dropped": 0,
                        "applied": False, "version": cur.get("version")})
    # 用图片的 version 做乐观锁，避免覆盖别的窗口刚做的改动
    r = storage.save_annotations(pid, iid, kept, cur.get("version"))
    if r.get("conflict"):
        return api_error("version_conflict", "该图片刚被其他窗口修改，请刷新后重试", 409)
    audit("ann_dedupe", f"{pid} {iid[:8]} {len(anns)}->{len(kept)}")
    return jsonify({"before": len(anns), "after": len(kept), "dropped": dropped,
                    "applied": True, "version": r.get("version"),
                    "annotations": kept})


@bp.route("/api/projects/<pid>/images/<iid>/tags", methods=["PUT"])
def api_image_tags(pid, iid):
    data = request.get_json(silent=True) or {}
    # 原实现是盲写：图片不存在也插 image_tags 孤儿行，tag_id 不校验归属。
    # 现在图片必须真实存在（404），tag_ids 过滤到本项目合法标签后再写。
    try:
        storage.proot(pid)
    except ValueError:
        return api_error("not_found", "项目不存在", 404)
    if not storage.image_exists(pid, iid):
        return api_error("not_found", "图片不存在", 404)
    tags = storage.set_image_tags(pid, iid, data.get("tags", []))
    audit("image_tags", f"{pid} {iid[:8]} n={len(tags)}")
    return jsonify({"ok": True, "tags": tags})


# ---------- 分组 / 标签 ----------

@bp.route("/api/projects/<pid>/groups")
def api_groups(pid):
    return jsonify({"groups": storage.get_project(pid).get("groups", [])})


@bp.route("/api/projects/<pid>/groups", methods=["POST"])
@storage.project_locked
def api_groups_add(pid):
    name = str((request.get_json(silent=True) or {}).get("name", "")).strip()
    if not name:
        return api_error("bad_name", "分组名不能为空", 400)
    p = storage.get_project(pid)
    if any(g["name"] == name for g in p["groups"]):
        return api_error("dup", "分组已存在", 400)
    gid = new_id()[:8]
    p["groups"].append({"id": gid, "name": name[:30], "builtin": False})
    storage.save_project(pid, p)
    return jsonify({"group": p["groups"][-1]})


@bp.route("/api/projects/<pid>/groups/<gid>", methods=["DELETE"])
@storage.project_locked
def api_groups_delete(pid, gid):
    p = storage.get_project(pid)
    g = next((g for g in p["groups"] if g["id"] == gid), None)
    if not g:
        return api_error("not_found", "分组不存在", 404)
    if g.get("builtin"):
        return api_error("builtin", "内置分组不可删除", 400)
    # 组内图片移入 default 分组而非删除
    conn = storage._db(pid)
    try:
        cur = conn.execute("UPDATE images SET group_id='default', updated_at=? WHERE group_id=?",
                           (time.time(), gid))
        n = cur.rowcount
        conn.commit()
    finally:
        conn.close()
    p["groups"] = [x for x in p["groups"] if x["id"] != gid]
    storage.save_project(pid, p)
    audit("group_delete", f"{pid} {gid}")
    return jsonify({"ok": True, "moved_to_default": n})


@bp.route("/api/projects/<pid>/groups/<gid>", methods=["PATCH"])
@storage.project_locked
def api_groups_rename(pid, gid):
    # 分组改名：只改标签不动图片（图片跟 group_id 走，导出 train/val/test 也按 id 判定）。
    # 允许与其他分组同名（前端会弹确认提醒）：用户场景「train 改名 val」必然与已有 val 同名，
    # 按重名拦截会把这条正路堵死；分组靠 id 区分，同名只是显示层重复。
    name = str((request.get_json(silent=True) or {}).get("name", "")).strip()
    if not name:
        return api_error("bad_name", "分组名不能为空", 400)
    p = storage.get_project(pid)
    g = next((x for x in p["groups"] if x["id"] == gid), None)
    if not g:
        return api_error("not_found", "分组不存在", 404)
    old = g["name"]
    g["name"] = name[:30]
    storage.save_project(pid, p)
    audit("group_rename", f"{pid} {gid} {old}->{g['name']}")
    return jsonify({"ok": True, "group": g})


@bp.route("/api/projects/<pid>/tags")
def api_tags(pid):
    return jsonify({"tags": storage.get_project(pid).get("tags", [])})


@bp.route("/api/projects/<pid>/tags", methods=["POST"])
@storage.project_locked
def api_tags_add(pid):
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    if not name:
        return api_error("bad_name", "标签名不能为空", 400)
    p = storage.get_project(pid)
    if any(t["name"] == name for t in p["tags"]):
        return api_error("dup", "标签已存在", 400)
    tid = new_id()[:8]
    p["tags"].append({"id": tid, "name": name[:20], "color": str(data.get("color", "#94a3b8"))[:9]})
    storage.save_project(pid, p)
    return jsonify({"tag": p["tags"][-1]})


@bp.route("/api/projects/<pid>/tags/<tid>", methods=["DELETE"])
@storage.project_locked
def api_tags_delete(pid, tid):
    p = storage.get_project(pid)
    conn = storage._db(pid)
    try:
        cur = conn.execute("DELETE FROM image_tags WHERE tag_id=?", (tid,))
        n = cur.rowcount
        conn.commit()
    finally:
        conn.close()
    p["tags"] = [t for t in p["tags"] if t["id"] != tid]
    storage.save_project(pid, p)
    audit("tag_delete", f"{pid} {tid} affected={n}")
    return jsonify({"ok": True, "affected_images": n})


@bp.route("/api/projects/<pid>/images/move-project", methods=["POST"])
def api_images_move_project(pid):
    """把图片整批移动到另一个项目：复制文件→目标项目登记→源项目删除（含源文件）。

    修复「图片导到了别的项目，想挪回来」没有出口的问题（MS-用户需求）。
    审计 🟡5：5000 张全图重编码同步执行在隧道 100 秒下必超时——改为异步任务，
    立即返回 task_id，前端轮询进度；源/目标两个项目都上项目锁防并发。"""
    data = request.get_json(silent=True) or {}
    ids = data.get("ids") or []
    target = str(data.get("target_pid") or "").strip()
    if not isinstance(ids, list) or not ids or len(ids) > 5000:
        return api_error("bad_ids", "ids 需为非空数组（≤5000）", 400)
    if not target or target == pid:
        return api_error("bad_target", "目标项目不能为空或当前项目", 400)
    try:
        storage.get_project(target)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    if not tasks.acquire_project_lock(target, "move"):
        return api_error("project_busy", "目标项目有任务进行中，稍后再试", 409)
    if not tasks.acquire_project_lock(pid, "move"):
        tasks.release_project_lock(target)
        return api_error("project_busy", "当前项目有任务进行中，稍后再试", 409)

    def run(t):
        from PIL import Image, ImageOps
        moved, dup, failed = 0, 0, []
        try:
            root = storage.proot(target)
            tdir = os.path.join(root, "images")
            fsops.makedirs(tdir)
            existing = storage.image_hashes(target)
            src_classes = {c["id"]: c["name"] for c in storage.get_classes(pid)}
            dst_by_name = {}
            for c in storage.get_classes(target):
                dst_by_name.setdefault(c["name"], c["id"])
            src_groups = {g["id"]: g["name"] for g in storage.get_project(pid).get("groups", [])}
            dst_groups = {}
            for g in storage.get_project(target).get("groups", []):
                dst_groups.setdefault(g["name"], g["id"])
            src_tags = {t["id"]: t["name"] for t in storage.get_project(pid).get("tags", [])}
            dst_tags = {}
            for tg in storage.get_project(target).get("tags", []):
                dst_tags.setdefault(tg["name"], tg["id"])

            for iid in ids:
                if t.should_stop():
                    break
                t.step()
                img = storage.get_image(pid, iid)
                if not img:
                    failed.append({"name": iid, "error": "图片不存在"})
                    continue
                src = img.get("abs_path") or storage.image_path(pid, img)
                if not src or not os.path.exists(src):
                    failed.append({"name": img.get("orig_name") or iid, "error": "源文件缺失，无法移动"})
                    continue
                with open(src, "rb") as fh:
                    raw = fh.read()
                try:
                    imgp = ImageOps.exif_transpose(Image.open(io.BytesIO(raw)))
                    buf = io.BytesIO()
                    f = (imgp.format or "JPEG").upper()
                    if f == "PNG":
                        imgp.save(buf, "PNG"); ext = ".png"
                    elif f == "WEBP":
                        imgp.save(buf, "WEBP", quality=90); ext = ".webp"
                    else:
                        imgp.convert("RGB").save(buf, "JPEG", quality=92); ext = ".jpg"
                except Exception as e:
                    failed.append({"name": img.get("orig_name") or iid, "error": f"读取失败：{type(e).__name__}"})
                    t.add_error("%s：读取失败" % (img.get("orig_name") or iid))
                    continue
                d = buf.getvalue()
                h = content_hash_from_bytes(d)
                if h in existing:
                    # 目标已有同内容图：绝不删源图。源图标注可能是用户唯一的一份，
                    # 旧实现这里直接 hard delete，等于图片和标注一起消失。
                    dup += 1
                    failed.append({"name": img.get("orig_name") or iid,
                                   "error": "目标项目已有同内容图片，源图与标注已保留，请手动处理"})
                    continue
                # 先做类别映射校验：目标缺少同名类别时不要移动（否则标注只能丢失或错类）。
                src_anns = storage.get_annotations(pid, iid).get("annotations") or []
                copied = []
                map_error = ""
                for a in src_anns:
                    cname = src_classes.get(a.get("class_id"))
                    if cname is None:
                        map_error = f"源标注类别 {a.get('class_id')} 不存在"
                        break
                    new_cid = dst_by_name.get(cname)
                    if new_cid is None:
                        map_error = f"目标项目缺少类别「{cname}」"
                        break
                    b = dict(a)
                    b["class_id"] = new_cid
                    copied.append(b)
                if map_error:
                    failed.append({"name": img.get("orig_name") or iid, "error": map_error})
                    t.add_error("%s：%s" % (img.get("orig_name") or iid, map_error))
                    continue

                new_iid = new_id()
                fname = h + ext
                target_created = False
                try:
                    iojson.write_bytes(os.path.join(tdir, fname), d)
                    target_created = True
                    th = imgp.copy()
                    th.thumbnail((320, 320))
                    tbuf = io.BytesIO()
                    th.convert("RGB").save(tbuf, "WEBP", quality=80)
                    iojson.write_bytes(os.path.join(root, "thumbs", h + ".webp"), tbuf.getvalue())
                    gname = src_groups.get(img.get("group_id") or "")
                    gid = dst_groups.get(gname, "default") if gname else "default"
                    storage.insert_images(target, [{
                        "id": new_iid, "filename": fname,
                        "orig_name": img.get("orig_name") or fname,
                        "src_name": img.get("src_name") or img.get("orig_name") or fname,
                        "hash": h, "width": imgp.width, "height": imgp.height,
                        "size": len(d), "group_id": gid,
                        "created_at": time.time(),
                    }])
                    if copied:
                        storage.save_annotations(target, new_iid, copied, 1)
                    src_tids = storage.image_tags_of(pid, iid)
                    dst_tids = [dst_tags[src_tags[t]] for t in src_tids
                                if t in src_tags and src_tags[t] in dst_tags]
                    if dst_tids:
                        storage.set_image_tags(target, new_iid, dst_tids)
                    # 源图：批次图只解除登记、保留用户原始文件；项目内图才物理删除。
                    if img.get("abs_path"):
                        storage.remove_image_record(pid, iid)
                    else:
                        storage.delete_image(pid, iid, hard=True)
                    existing.add(h)
                    moved += 1
                except Exception as e:
                    # 目标登记失败：把刚写进目标的那份清掉，源图保留。
                    if target_created:
                        try:
                            storage.delete_image(target, new_iid, hard=True)
                        except Exception:
                            log.exception("清理移动失败的目标准备文件失败 target=%s iid=%s", target, new_iid)
                    failed.append({"name": img.get("orig_name") or iid,
                                   "error": f"移动失败：{type(e).__name__}"})
                    t.add_error("%s：移动失败 %s" % (img.get("orig_name") or iid, e))
            audit("images_move_project", "%s -> %s moved=%s dup=%s failed=%s"
                  % (pid, target, moved, dup, len(failed)))
            return {"moved": moved, "duplicates": dup, "failed": failed[:20]}
        finally:
            tasks.release_project_lock(pid)   # 源项目锁由任务体释放；目标锁由 manager 按 t.pid 释放

    tid = tasks.manager.submit("move_project", run, pid=target, total=len(ids),
                               label="移动图片到另一项目")
    return jsonify({"ok": True, "task_id": tid, "total": len(ids)})


@bp.route("/api/projects/<pid>/images/batch", methods=["POST"])
def api_images_batch(pid):
    data = request.get_json(silent=True) or {}
    ids = data.get("ids", [])
    action = data.get("action", "")
    if not isinstance(ids, list) or not ids or len(ids) > 5000:
        return api_error("bad_ids", "ids 需为非空数组（≤5000）", 400)
    if action == "delete":
        if data.get("confirm") is not True:
            return api_error("need_confirm", "批量删除需二次确认", 400)
        hard = data.get("hard") is True
        # 批量删除异步化：逐张删除含文件移动 + 元数据写入，5000 张同步执行在隧道下必超时
        if not tasks.acquire_project_lock(pid, "batch_delete"):
            return api_error("project_busy", "该项目有任务进行中，无法删除", 423,
                             "请等待任务完成或取消后再试")

        def run(t):
            n = 0
            for iid in ids:
                if t.should_stop():
                    break
                with contextlib.suppress(ValueError):
                    storage.delete_image(pid, iid, hard=hard)
                    n += 1
                t.step()
            return {"count": n, "hard": hard, "cancelled": bool(t.cancelled)}

        tid = tasks.manager.submit("batch_delete", run, pid=pid, total=len(ids),
                                   label="批量删除图片")
        audit("images_batch_delete", f"{pid} n={len(ids)} hard={hard} async")
        return jsonify({"task_id": tid, "total": len(ids)})
    if action == "move_group":
        gid = data.get("group_id", "")
        if not gid:
            return api_error("bad_group", "缺少 group_id", 400)
        # 校验目标分组真实存在，防止图片被移入「无界面入口」的孤儿 group_id
        project = storage.get_project(pid)
        if not any(g["id"] == gid for g in project.get("groups", [])):
            return api_error("bad_group", "目标分组不存在", 400)
        # 归档图片锁定手动移动分组（系统动作如导出不受影响）
        conn = storage._db(pid)
        try:
            cur = conn.execute(
                f"UPDATE images SET group_id=? WHERE id IN ({','.join('?' * len(ids))}) "
                "AND archived=0", [gid] + ids)
            conn.commit()
            moved = cur.rowcount
        finally:
            conn.close()
        audit("images_move", f"{pid} →{gid} n={moved}")
        return jsonify({"ok": True, "count": moved,
                        "skipped_archived": len(ids) - moved})
    try:
        n = storage.batch_op(pid, ids, action, data.get("params", {}))
    except ValueError as e:
        return api_error("bad_action", str(e), 400)
    audit("images_batch", f"{pid} {action} n={n}")
    return jsonify({"ok": True, "count": n})


@bp.route("/api/projects/<pid>/split", methods=["POST"])
def api_split(pid):
    data = request.get_json(silent=True) or {}
    p = storage.get_project(pid)
    if data.get("confirm_all") is not True and data.get("mode") == "all":
        return api_error("need_confirm", "全量重划分会覆盖手工分组，需 confirm_all=true", 400)
    try:
        r = splitting.auto_split(pid, data.get("mode", "ungrouped"),
                                 str(data.get("seed", p["split"]["seed"])),
                                 data.get("ratios", p["split"]["ratios"]))
    except ValueError as e:
        return api_error("split_failed", str(e), 400)
    audit("auto_split", f"{pid} {data.get('mode')} {r['counts']}")
    return jsonify({**r, "hint": "若存在同场景连拍，建议检查 train/val 是否数据泄漏"})
