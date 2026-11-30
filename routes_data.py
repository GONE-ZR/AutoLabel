# -*- coding: utf-8 -*-
"""数据路由：导入 / 校验 / 快照 / 导出 / 数据存储位置（由 app.py 拆出，路由行为不变）。"""
import logging
import os
import time

from flask import Blueprint, jsonify, request, send_file

import auth
import datalocation
import exporters
import fsops
import importer
import iojson
import snapshots
import storage
import tasks
import utils
import validation
from utils import (DATA_ROOT, api_error, safe_join, under_root)

from appcommon import (audit)

log = logging.getLogger("autolabel")


bp = Blueprint("data", __name__)


# ---------- 导入外部标注 ----------

@bp.route("/api/import/browse", methods=["POST"])
def api_import_browse():
    """选择外部标注所在文件夹（系统对话框）。仅允许本机触发。"""
    if not auth.is_loopback_request():
        return api_error("local_only", "系统文件夹选择框仅允许在本机操作", 403)
    data = request.get_json(silent=True) or {}
    path = datalocation.browse_folder(str(data.get("initial") or ""),
                                     title="选择标注文件夹（YOLO/labels、LabelMe、COCO、VOC）")
    return jsonify({"ok": bool(path), "path": path,
                    "hint": "" if path else "未选择文件夹，可直接手动填写绝对路径"})


@bp.route("/api/projects/<pid>/import/preview", methods=["POST"])
def api_import_preview(pid):
    """只读预扫描：统计能匹配多少图片、类别映射建议、冲突与将新增数量。"""
    data = request.get_json(silent=True) or {}
    fmt = str(data.get("format") or "")
    source = str(data.get("source_path") or "").strip().strip('"')
    class_map = data.get("class_map") or {}
    try:
        storage.proot(pid)
        return jsonify(importer.preview(pid, fmt, source, class_map))
    except importer.ImportError_ as e:
        return api_error("bad_import", str(e), 400)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    except OSError as e:
        return api_error("io_error", f"读取标注失败：{e}", 400)


@bp.route("/api/projects/<pid>/import/execute", methods=["POST"])
def api_import_execute(pid):
    """执行导入（异步任务；replace 模式必须显式 confirm_replace）。"""
    data = request.get_json(silent=True) or {}
    fmt = str(data.get("format") or "")
    source = str(data.get("source_path") or "").strip().strip('"')
    class_map = data.get("class_map") or {}
    mode = str(data.get("mode") or "merge")
    if mode not in ("merge", "replace", "skip_existing"):
        return api_error("bad_mode", "mode 需为 merge / replace / skip_existing", 400)
    if mode == "replace" and not data.get("confirm_replace"):
        return api_error("need_replace_confirm", "replace 会覆盖人工标注，需要二次确认", 400,
                         "前端需让用户输入确认文字后再提交 confirm_replace=true")
    try:
        storage.proot(pid)
        pv = importer.preview(pid, fmt, source, class_map)
    except importer.ImportError_ as e:
        return api_error("bad_import", str(e), 400)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    if not pv.get("matched"):
        return api_error("no_match", "没有匹配到任何图片，未执行导入", 400,
                         "请检查标注文件名是否与图片名一致，或先做类别映射")
    if not tasks.acquire_project_lock(pid, "import"):
        return api_error("project_busy", "该项目已有任务进行中", 423, "请等待完成后再试")

    def run(t):
        return importer.execute(pid, fmt, source, class_map, mode, task=t,
                                confirm_replace=bool(data.get("confirm_replace")))

    tid = tasks.manager.submit("import", run, pid=pid, total=pv["matched"],
                              label="导入标注（%s）" % fmt)
    audit("import_start", f"{pid} {fmt} mode={mode} n={pv['matched']}")
    return jsonify({"task_id": tid, "total": pv["matched"],
                    "would_add": pv["would_add"], "would_skip": pv["would_skip"]})


# ---------- 校验 ----------

@bp.route("/api/projects/<pid>/validate", methods=["POST"])
def api_validate(pid):
    p = storage.get_project(pid)
    cfg = p.get("validate_cfg", {})
    classes = storage.get_classes(pid)
    ids = (request.get_json(silent=True) or {}).get("image_ids") or storage.all_image_ids(pid)
    issues = []
    errors = warnings = 0
    empty = 0
    for iid in ids[:5000]:
        img = storage.get_image(pid, iid)
        if not img:
            continue
        d = storage.get_annotations(pid, iid)
        anns = d.get("annotations", [])
        for iss in validation.validate_annotations(anns, classes, img["width"], img["height"], cfg):
            iss["image_id"] = iid
            iss["image_name"] = img["orig_name"]
            issues.append(iss)
            if iss["severity"] == "error":
                errors += 1
            else:
                warnings += 1
        if not anns:
            empty += 1
    return jsonify({"issues": issues[:500], "errors": errors, "warnings": warnings,
                    "empty_images": empty, "truncated": len(issues) > 500})


# ---------- 快照 ----------

@bp.route("/api/projects/<pid>/snapshots")
def api_snapshots(pid):
    return jsonify({"snapshots": snapshots.list_snapshots(pid)})


@bp.route("/api/projects/<pid>/snapshots", methods=["POST"])
def api_snapshot_create(pid):
    data = request.get_json(silent=True) or {}
    ids = storage.all_image_ids(pid)
    if not tasks.acquire_project_lock(pid, "snapshot"):
        return api_error("project_busy", "该项目已有任务进行中", 423)

    def run(t):
        entry = snapshots.create_snapshot(pid, data.get("name", ""),
                                          data.get("note", ""))
        t.step()
        return entry

    tid = tasks.manager.submit("snapshot", run, pid=pid, total=1, label="创建快照")
    audit("snapshot_create", f"{pid} {data.get('name', '')}")
    return jsonify({"task_id": tid, "image_count": len(ids)})


@bp.route("/api/projects/<pid>/snapshots/<sid>", methods=["PATCH"])
def api_snapshot_rename(pid, sid):
    data = request.get_json(silent=True) or {}
    try:
        snapshots.rename_snapshot(pid, sid, str(data.get("name", "")),
                                  data.get("note"))
    except ValueError as e:
        return api_error("bad_snapshot", str(e), 400)
    return jsonify({"ok": True})


@bp.route("/api/projects/<pid>/snapshots/<sid>", methods=["DELETE"])
def api_snapshot_delete(pid, sid):
    if request.args.get("confirm") != "1":
        return api_error("need_confirm", "删除快照需二次确认（confirm=1）", 400)
    try:
        snapshots.delete_snapshot(pid, sid)
    except ValueError as e:
        return api_error("bad_snapshot", str(e), 400)
    audit("snapshot_delete", f"{pid} {sid}")
    return jsonify({"ok": True})


@bp.route("/api/projects/<pid>/snapshots/<sid>/restore", methods=["POST"])
def api_snapshot_restore(pid, sid):
    # 先校验快照存在再拿锁：无效 sid 若先拿锁再抛错会永久泄漏项目锁
    try:
        snap = snapshots.get_snapshot(pid, sid)
    except ValueError as e:
        return api_error("bad_snapshot", str(e), 400)
    data = request.get_json(silent=True) or {}
    # P0-2：快照可能携带「当前已不存在」的类别。未确认类别差异时拒绝执行，
    # 把差异明细一次性下发，前端弹确认（可选拒绝还原类别）。
    try:
        diff = snapshots.classes_diff(pid, sid)
    except ValueError as e:
        return api_error("bad_snapshot", str(e), 400)
    restore_classes = bool(data.get("restore_classes", True))
    if restore_classes and diff["count"] > 0 and not data.get("confirm_classes"):
        return api_error(
            "classes_diff",
            f"该快照包含 {diff['count']} 个当前不存在的类别，回退会一并还原",
            409,
            "前端需让用户选择「一起还原类别 / 只还原标注」后重发",
            extra={"classes_diff": diff})
    if not tasks.acquire_project_lock(pid, "restore"):
        return api_error("project_busy", "该项目已有预测/回退任务进行中", 423)
    total = len(snap["images"]) * 2 + 1

    def run(t):
        r = snapshots.restore_snapshot(pid, sid, t, restore_classes=restore_classes)
        for e in r.get("errors", []):
            t.add_error(e)
        t.step()
        return r

    tid = tasks.manager.submit("restore", run, pid=pid, total=total, label="回退快照")
    audit("snapshot_restore", f"{pid} {sid} classes={restore_classes}")
    return jsonify({"task_id": tid})


@bp.route("/api/projects/<pid>/snapshots/diff")
def api_snapshot_diff(pid):
    a = request.args.get("a", "current")
    b = request.args.get("b", "")
    if not b:
        return api_error("bad_args", "缺少参数 b", 400)
    try:
        return jsonify(snapshots.diff_snapshots(pid, a, b))
    except ValueError as e:
        return api_error("bad_snapshot", str(e), 400)


@bp.route("/api/projects/<pid>/snapshots/isolation")
def api_isolation(pid):
    return jsonify(snapshots.isolation_stats(pid))


@bp.route("/api/projects/<pid>/snapshots/isolation/clear", methods=["POST"])
def api_isolation_clear(pid):
    if (request.get_json(silent=True) or {}).get("confirm") is not True:
        return api_error("need_confirm", "清理隔离区需二次确认（数据不可恢复）", 400)
    st = snapshots.clear_isolation(pid)
    audit("isolation_clear", f"{pid} freed={st['count']} files")
    return jsonify({"ok": True, **st})


# ---------- 待恢复区（回收站） ----------

@bp.route("/api/projects/<pid>/isolation")
def api_isolation_list(pid):
    """列出待恢复区里可恢复的图片。"""
    return jsonify({"items": storage.isolation_list(pid)})


@bp.route("/api/projects/<pid>/isolation/<iid>/restore", methods=["POST"])
def api_isolation_restore(pid, iid):
    """从待恢复区恢复单张图片。"""
    try:
        r = storage.restore_image(pid, iid)
    except ValueError as e:
        return api_error("restore_failed", str(e), 400)
    audit("isolation_restore", f"{pid} {iid}")
    return jsonify({"ok": True, **r})


# ---------- 导出（异步任务） ----------

@bp.route("/api/projects/<pid>/export", methods=["POST"])
def api_export(pid):
    data = request.get_json(silent=True) or {}
    formats = [f for f in data.get("formats", ["yolo"]) if
               f in ("yolo", "yolo_seg", "voc", "coco", "labelme")]
    if not formats:
        return api_error("bad_formats", "至少选择一种导出格式", 400)
    scope = data.get("scope", {"mode": "all"})
    if not isinstance(scope, dict) or not isinstance(scope.get("mode", "all"), str):
        # 畸形 scope 此前会一路传进 collect_images 抛 500，这里提前拦成 400
        return api_error("bad_scope", "scope 参数格式错误（应为 {mode: ...} 对象）", 400)
    p = storage.get_project(pid)
    rows = exporters.collect_images(pid, scope)
    if not rows:
        return api_error("no_images", "导出范围为空", 400)

    # 保存位置校验放在加锁之前：校验失败不能占住项目锁（否则 NameError/校验失败会导致锁永久残留，
    # 用户看到「已有任务进行中」却无任务在跑——FD-A2 根因）
    dest_dir = str(data.get("dest_dir") or "").strip()
    unpack = bool(data.get("unpack")) and bool(dest_dir)
    if dest_dir:
        if ".." in dest_dir.replace("\\", "/"):
            return api_error("bad_dest", "保存位置不允许包含上跳段", 400)
        try:
            fsops.makedirs(dest_dir)
            probe = os.path.join(dest_dir, ".al_write_test")
            iojson.write_bytes(probe, b"ok")
            fsops.remove(probe)
        except OSError as e:
            return api_error("bad_dest", f"保存位置不可写：{e}", 400)

    if not tasks.acquire_project_lock(pid, "export"):
        return api_error("project_busy", "该项目已有任务进行中", 423)
    block = p.get("validate_cfg", {}).get("block_export_on_errors", True)

    def check_errors():
        if not block:
            return
        classes = storage.get_classes(pid)
        bad = 0
        for img in rows:
            d = storage.get_annotations(pid, img["id"])
            anns = d.get("annotations", [])
            if any(i["severity"] == "error" for i in
                   validation.validate_annotations(anns, classes, img["width"], img["height"],
                                                   p.get("validate_cfg", {}))):
                bad += 1
        if bad:
            raise RuntimeError(f"存在校验错误的图片 {bad} 张，已按设置禁止导出。"
                               "请先在「校验」面板处理，或在设置中关闭该硬开关")

    # 秒级时间戳在同一秒内两次导出会生成同名 zip 互相覆盖，追加毫秒段保证唯一
    stamp = time.strftime("%Y%m%d_%H%M%S") + f"_{int(time.time() * 1000) % 1000:03d}"
    safe_name = utils.sanitize_project_name(p['name']) or "export"
    fname = f"{safe_name}_{stamp}.zip"
    out = safe_join(storage.proot(pid), "exports", fname)

    def deliver(out_path: str) -> dict:
        """把导出产物交付到自定义文件夹（复制 zip 或解包），返回结果字段。"""
        if not dest_dir:
            return {}
        base = os.path.splitext(fname)[0]
        if unpack:
            target = os.path.join(dest_dir, base)
            k = 2
            while os.path.exists(target):
                target = os.path.join(dest_dir, "%s_%d" % (base, k)); k += 1
            import zipfile
            with zipfile.ZipFile(out_path) as zf:
                # P2-4：zip 成员路径逐个校验，防 Zip Slip。当前 zip 是我们自己生成的，
                # 但「交付到任意文件夹」这条链路一旦复用到外部 zip（如将来的导入功能）
                # 就会变成任意路径写入，这里按最坏情况设防。
                base_real = os.path.realpath(target)
                for m in zf.namelist():
                    member_real = os.path.realpath(os.path.join(target, m))
                    if os.path.commonpath([base_real, member_real]) != base_real:
                        raise RuntimeError(f"zip 内含非法路径成员：{m}")
                zf.extractall(target)
            return {"dest": target, "unpacked": True}
        target = os.path.join(dest_dir, fname)
        k = 2
        while os.path.exists(target):
            stem, ext = os.path.splitext(fname)
            target = os.path.join(dest_dir, "%s_%d%s" % (stem, k, ext)); k += 1
        fsops.copy(out_path, target)
        return {"dest": target, "unpacked": False}

    def run(t):
        def progress(cur, total):
            t.current = min(cur, total)
            t.progress = int(t.current / total * 100) if total else 100
        meta = exporters.build_zip(pid, out, formats, scope,
                                   progress=progress, check_errors=check_errors,
                                   split=data.get("split"))
        delivered = deliver(out)
        entry = {"file": fname, "time": time.time(), "formats": formats,
                 "counts": meta["groups"], "delivered": False}
        if delivered.get("dest"):
            entry["delivered"] = True
            entry["dest"] = delivered["dest"]
        def _append_export(project):
            project.setdefault("export_history", []).append(entry)

        storage.edit_project(pid, _append_export)
        return {"file": fname, "download_url": f"/api/projects/{pid}/exports/{fname}",
                "meta": meta, **({"delivered": delivered} if delivered else {})}

    tid = tasks.manager.submit("export", run, pid=pid, total=len(rows), label="导出数据集")
    audit("export_start", f"{pid} {formats} n={len(rows)}")
    return jsonify({"task_id": tid, "total": len(rows)})


@bp.route("/api/projects/<pid>/exports")
def api_exports(pid):
    return jsonify({"exports": storage.get_project(pid).get("export_history", [])})


@bp.route("/api/projects/<pid>/exports/deliver", methods=["POST"])
@storage.project_locked
def api_export_deliver(pid):
    fname = str((request.get_json(silent=True) or {}).get("file", ""))
    p = storage.get_project(pid)
    for e in p.get("export_history", []):
        if e["file"] == fname:
            e["delivered"] = True
    storage.save_project(pid, p)
    audit("export_deliver", f"{pid} {fname}")
    return jsonify({"ok": True})


@bp.route("/api/projects/<pid>/exports/<path:fname>")
def api_export_download(pid, fname):
    try:
        p = safe_join(storage.proot(pid), "exports", fname)
        if not under_root(p, safe_join(storage.proot(pid), "exports")):
            return api_error("bad_path", "路径校验失败", 400)
    except ValueError:
        return api_error("bad_path", "路径校验失败", 400)
    if not os.path.exists(p):
        return api_error("not_found", "导出文件不存在", 404)
    audit("export_download", f"{pid} {fname}")
    return send_file(p, as_attachment=True, download_name=os.path.basename(fname))


# ---------- 只读数据集 API（打通训练流水线） ----------

@bp.route("/api/projects/<pid>/dataset")
def api_dataset(pid):
    """只读数据集导出（JSON）：训练脚本可直接拉取已标注数据，无需手动下载 ZIP。

    返回结构：
      { project, classes, groups, images: [{id, name, width, height, group,
        annotations: [{class_id, class_name, type, bbox_norm, polygon_norm, ...}]}] }

    - bbox_norm / polygon_norm 为 YOLO 归一化坐标（cx,cy,w,h / 顶点 /w,/h），
      可直接用于训练；原始像素坐标保留在 bbox_px / polygon_px。
    - 可选参数 group 过滤分组、limit 限制数量（训练脚本做小规模试跑用）。
    - 纯只读，不落盘、不生成 ZIP。
    """
    try:
        p = storage.get_project(pid)
    except ValueError as e:
        return api_error("not_found", str(e), 404)

    classes = sorted(storage.get_classes(pid), key=lambda c: c["id"])
    id2name = {c["id"]: c["name"] for c in classes}
    id2idx = {c["id"]: i for i, c in enumerate(classes)}

    rows = exporters.collect_images(pid, {"mode": "all"})
    group_filter = request.args.get("group", "")
    if group_filter:
        rows = [r for r in rows if r["group_id"] == group_filter]
    try:
        limit = int(request.args.get("limit", 0))
    except ValueError:
        limit = 0
    if limit > 0:
        rows = rows[:limit]

    images_out = []
    for img in rows:
        d = storage.get_annotations(pid, img["id"])
        anns = d.get("annotations", [])
        w, h = img["width"], img["height"]
        anns_out = []
        for a in anns:
            cid = a.get("class_id")
            if cid not in id2idx:
                continue  # 类别已删除的标注跳过
            entry = {
                "class_id": id2idx[cid],
                "class_name": id2name.get(cid, ""),
                "type": a.get("type"),
                "source": a.get("source", "manual"),
                "reviewed": bool(a.get("reviewed")),
            }
            bb = exporters.ann_bbox(a)
            if bb:
                x, y, bw, bh = bb
                entry["bbox_px"] = [round(x, 2), round(y, 2), round(bw, 2), round(bh, 2)]
                entry["bbox_norm"] = [round((x + bw / 2) / w, 6), round((y + bh / 2) / h, 6),
                                      round(bw / w, 6), round(bh / h, 6)]
            pts = exporters.ann_polygon(a)
            if len(pts) >= 3:
                entry["polygon_px"] = [[round(float(px), 2), round(float(py), 2)] for px, py in pts]
                entry["polygon_norm"] = [[round(float(px) / w, 6), round(float(py) / h, 6)]
                                         for px, py in pts]
            anns_out.append(entry)
        images_out.append({
            "id": img["id"], "name": img.get("orig_name") or img["filename"],
            "width": w, "height": h,
            "group": img["group_id"] if img["group_id"] in ("train", "val", "test") else "train",
            "annotations": anns_out,
        })

    audit("dataset_api", f"{pid} n={len(images_out)}")
    return jsonify({
        "project": {"id": pid, "name": p.get("name", "")},
        "classes": [{"id": id2idx[c["id"]], "name": c["name"]} for c in classes],
        "groups": [g["name"] for g in p.get("groups", []) if g["id"] in ("train", "val", "test")],
        "images": images_out,
        "total": len(images_out),
    })


# ---------- 任务 / 设置 / 权重 / 隧道 ----------


# ---------- 数据存储位置 ----------

@bp.route("/api/data-location/candidates")
def api_data_location_candidates():
    """列出全部候选数据位置及内容（P1-1）。

    磁盘上可能存在多份同名数据（切换过位置、或从不同入口启动过），本接口供
    「数据位置检查」界面一次性展示：哪一份在用、哪一份躺着多少项目。"""
    return jsonify({"candidates": utils.data_candidates(),
                    "active": os.path.realpath(utils.DATA_ROOT)})


def _pointer_root() -> str:
    """读取指针文件中的自定义数据根（无效/缺失返回空串）。"""
    import json as _j
    try:
        from utils import LOCATION_POINTER
        with open(LOCATION_POINTER, "r", encoding="utf-8") as f:
            return str(_j.load(f).get("data_root", ""))
    except (OSError, ValueError):
        return ""


@bp.route("/api/data-location")
def api_data_location():
    """当前数据根目录：绝对路径 + 来源（环境变量/指针文件/默认）+ 占用与剩余。"""
    return jsonify(datalocation.info())


@bp.route("/api/data-location/check", methods=["POST"])
def api_data_location_check():
    """切换位置前的实时校验（不落盘，只探测）。

    审计 🔵14：探测要 makedirs + 写/删探针文件，是写副作用——GET 在 SameSite=Lax
    下顶层导航也会带 Cookie，跨站页面可诱导已登录浏览器在任意路径建目录。改 POST
    后跨站顶层导航无法再触发（CSRF 校验也一并生效）。"""
    p = str((request.get_json(silent=True) or {}).get("path", ""))
    return jsonify(datalocation.validate(p))


@bp.route("/api/data-location/browse", methods=["POST"])
def api_data_location_browse():
    """桌面端：调用系统文件夹选择框。阻塞等待用户选择（最长 180 秒）。仅允许本机触发。"""
    if not auth.is_loopback_request():
        return api_error("local_only", "系统文件夹选择框仅允许在本机操作", 403)
    data = request.get_json(silent=True) or {}
    path = datalocation.browse_folder(str(data.get("initial") or ""))
    if not path:
        return jsonify({"ok": False, "path": "",
                        "hint": "未选择文件夹（或当前环境不支持系统对话框），可手动输入绝对路径"})
    return jsonify({"ok": True, "path": path})


@bp.route("/api/data-location/open", methods=["POST"])
def api_data_location_open():
    """在资源管理器打开指定目录（默认当前数据根目录）。仅允许本机触发，且拒绝 UNC 网络路径。"""
    if not auth.is_loopback_request():
        return api_error("local_only", "打开资源管理器仅允许在本机操作", 403)
    data = request.get_json(silent=True) or {}
    path = str(data.get("path") or DATA_ROOT)
    if path.startswith("\\\\") or path.startswith("//"):
        return api_error("bad_path", "不支持打开网络路径（UNC）", 400)
    if not os.path.isdir(path):
        return api_error("not_found", "目录不存在", 404)
    ok = datalocation.open_folder(path)
    return jsonify({"ok": ok, "path": path,
                    "hint": "" if ok else "当前环境无法打开资源管理器"})


@bp.route("/api/data-location", methods=["POST"])
def api_data_location_set():
    """切换数据位置：mode=pointer（只改指针）/ copy（复制）/ move（复制校验后删源）。

    兼容旧调用：只传 migrate=true/false 时等价于 copy/pointer。
    """
    data = request.get_json(silent=True) or {}
    new_root = str(data.get("path", "")).strip().strip('"')
    legacy_migrate = data.get("migrate")
    mode = str(data.get("mode") or "").strip().lower()
    if not mode:
        mode = "copy" if legacy_migrate is not False else "pointer"
    if mode not in ("pointer", "copy", "move"):
        return api_error("bad_mode", "mode 需为 pointer / copy / move", 400)
    if utils.DATA_ROOT_SOURCE == "env":
        return api_error(
            "env_override",
            f"当前数据位置由环境变量 {utils.ENV_DATA_VAR} 指定，界面修改不会生效",
            409, f"取消方式：关闭程序后执行 setx {utils.ENV_DATA_VAR} \"\" 并重开终端，"
                 "或删除该环境变量后再启动")
    if not new_root:
        return api_error("bad_path", "路径不能为空", 400)
    if ".." in new_root:
        return api_error("bad_path", "路径不允许包含上跳段", 400)
    if not os.path.isabs(new_root):
        return api_error("bad_path", "请输入绝对路径（如 D:\\MyData\\AutoLabel）", 400)
    if os.path.isfile(new_root):
        return api_error("bad_path", "该路径是一个文件，不是文件夹", 400)
    norm = os.path.normpath(new_root)

    # 指回默认位置视为恢复默认：删除指针即可（数据仍在默认目录）
    if (os.path.realpath(norm) == os.path.realpath(utils.DEFAULT_DATA_ROOT)
            and os.path.exists(utils.LOCATION_POINTER)):
        fsops.remove(utils.LOCATION_POINTER)
        audit("data_location_set", "to=default")
        return jsonify({"ok": True, "path": utils.DEFAULT_DATA_ROOT, "mode": "pointer",
                        "restored_default": True,
                        "hint": "已恢复默认位置。重启服务后生效，自定义目录中的数据需手动迁回"})

    check = datalocation.validate(norm)
    if not check["ok"]:
        return api_error("bad_path", "；".join(check["reasons"]) or "路径校验未通过", 400)

    if mode == "pointer":
        try:
            datalocation.write_pointer(norm)
        except OSError as e:
            return api_error("pointer_failed", f"写入位置配置失败：{e}", 500)
        audit("data_location_set", f"to={norm} mode=pointer existing_projects={check['projects']}")
        return jsonify({"ok": True, "path": norm, "mode": mode,
                        "existing_projects": check["projects"],
                        "hint": "已保存。请关闭 start.bat 窗口并重新运行，新位置即生效"
                                + (f"；该目录已有 {check['projects']} 个项目，将直接使用"
                                   if check["projects"] else "")})

    # copy / move：异步任务（可能几个 GB，避免 100 秒隧道超时与界面假死）
    confirm_move = bool(data.get("confirm_move"))
    if mode == "move" and not confirm_move:
        return api_error("need_confirm", "移动模式需要二次确认", 400,
                         "确认「目标位置校验通过后会删除原位置的数据」后再提交")
    if not tasks.acquire_project_lock(f"dataloc:{norm}", "migrate"):
        return api_error("busy", "已有数据迁移任务在进行", 423)

    src = DATA_ROOT
    lock_key = f"dataloc:{norm}"

    def run(t):
        try:
            return datalocation.migrate(src, norm, mode, task=t, confirm_move=confirm_move)
        finally:
            tasks.release_project_lock(lock_key)

    try:
        tid = tasks.manager.submit(
            "migrate", run, pid=lock_key, total=0,
            label=f"迁移数据（{'移动' if mode == 'move' else '复制'}）")
    except Exception:
        tasks.release_project_lock(lock_key)
        raise
    audit("data_location_migrate", f"{src} -> {norm} mode={mode}")
    return jsonify({"ok": True, "mode": mode, "task_id": tid, "path": norm,
                    "hint": "迁移在后台进行，可轮询任务进度；完成后需重启服务生效"})


@bp.route("/api/dev/slow", methods=["POST"])
def api_dev_slow():
    """仅 AUTOLABEL_DEBUG=1 时存在：验证异步任务在超过隧道 100 秒超时后仍能完成。"""
    import time as _time
    if os.environ.get("AUTOLABEL_DEBUG") != "1":
        return api_error("not_found", "接口不存在", 404)
    secs = min(max(float((request.get_json(silent=True) or {}).get("seconds", 5)), 1), 150)
    steps = max(1, int(secs))

    def run(t):
        for i in range(steps):
            _time.sleep(secs / steps)
            t.step()
        return {"slept": secs}

    tid = tasks.manager.submit("dev_slow", run, total=steps, label="长任务模拟")
    return jsonify({"task_id": tid})
