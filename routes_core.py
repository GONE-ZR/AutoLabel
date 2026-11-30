# -*- coding: utf-8 -*-
"""核心路由：认证 / 项目 / 类别（由 app.py 拆出，路由行为不变）。"""
import logging
import os
import re
import time

from flask import Blueprint, Response, jsonify, request

import analytics
import auth
import fsops
import snapshots
import storage
import tasks
import utils
from utils import (api_error, new_id)

from appcommon import (CLASS_PALETTE, audit, tunnel_start_if_ready)

log = logging.getLogger("autolabel")

# 一次新增达到该数量即视为「批量导入」，必须显式确认（见 api_classes_import）
BULK_IMPORT_CONFIRM = 5


bp = Blueprint("core", __name__)


# ---------- 认证 ----------

@bp.route("/api/me")
def api_me():
    local = auth.is_loopback_request()
    alive = auth.session_alive()
    if local and not alive:
        auth.start_session()   # 本机免密：保证会话与 CSRF 就绪，前端不再弹登录
        alive = True
    if local:
        return jsonify({"auth": True, "needs_setup": False, "is_local": True,
                        "csrf": auth.csrf_token()})
    return jsonify({"auth": alive, "needs_setup": not auth.has_password(),
                    "is_local": False, "csrf": auth.csrf_token() if alive else ""})


@bp.route("/api/setup", methods=["POST"])
def api_setup():
    if auth.has_password():
        return api_error("already_setup", "密码已设置，如需修改请编辑 data/settings.json", 400)
    if not auth.is_loopback_request():
        return api_error("local_only", "首次设置密码仅允许在本机 127.0.0.1 进行", 403)
    data = request.get_json(silent=True) or {}
    try:
        auth.set_password(str(data.get("password", "")))
    except ValueError as e:
        return api_error("weak_password", str(e), 400)
    auth.start_session()
    audit("setup_password")
    tunnel_start_if_ready()
    return jsonify({"ok": True, "csrf": auth.csrf_token()})


@bp.route("/api/login", methods=["POST"])
def api_login():
    data = request.get_json(silent=True) or {}
    pwd = str(data.get("password", ""))
    ip = auth.client_ip()
    if not auth.has_password():
        return api_error("needs_setup", "请先在本机完成首次密码设置", 400)
    ok, msg = auth.check_login_allowed(ip)
    if not ok:
        if "锁定" not in msg:
            auth.register_fail(ip)  # 窗口期内的持续尝试同样计入连续失败，累计 10 次即锁定
        return api_error("rate_limited", msg, 429)
    if not auth.verify_login(pwd):
        st = auth.register_fail(ip)
        hint = f"连续失败 {st['consecutive']} 次后锁定 5 分钟" if st.get("consecutive", 0) >= 7 else ""
        return api_error("login_failed", "账号或密码错误", 401, hint)
    auth.register_success(ip)
    auth.start_session()
    audit("login")
    tunnel_start_if_ready()
    return jsonify({"ok": True, "csrf": auth.csrf_token()})


@bp.route("/api/logout", methods=["POST"])
def api_logout():
    auth.logout()
    return jsonify({"ok": True})


# ---------- 项目 ----------

@bp.route("/api/projects")
def api_projects():
    return jsonify({"projects": storage.list_projects()})


@bp.route("/api/projects", methods=["POST"])
def api_projects_create():
    data = request.get_json(silent=True) or {}
    name = utils.sanitize_project_name(str(data.get("name", "")))
    if not name:
        return api_error("bad_name", "项目名不能为空", 400)
    # 幂等（审计 🔵19）：同名项目直接 409，连点两次不再静默建出两个同名列
    if any(p.get("name") == name for p in storage.list_projects()):
        return api_error("duplicate", f"已存在同名项目「{name}」", 409, "可直接在项目下拉中选择它")
    p = storage.create_project(name)
    audit("project_create", f"{p['id']} {name}")
    return jsonify({"project": p})


@bp.route("/api/projects/<pid>")
def api_project(pid):
    try:
        p = storage.get_project(pid)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    data = storage.list_images(pid, {})
    p["classes"] = storage.get_classes(pid)
    p["image_total"] = data["total"]
    p["group_counts"] = data["group_counts"]
    p["status_counts"] = data["status_counts"]
    return jsonify({"project": p})


@bp.route("/api/projects/<pid>", methods=["PATCH"])
@storage.project_locked
def api_project_rename(pid):
    data = request.get_json(silent=True) or {}
    p = storage.get_project(pid)
    renamed = False
    if "name" in data:
        name = utils.sanitize_project_name(str(data.get("name", "")))
        if not name:
            return api_error("bad_name", "项目名不能为空", 400)
        p["name"] = name
        renamed = True
    if "numbering" in data and isinstance(data["numbering"], dict):
        nb = data["numbering"]
        p.setdefault("numbering", {"mode": "per_image", "counter": 0})
        mode = nb.get("mode")
        if mode is not None:
            if mode not in ("per_image", "global"):
                return api_error("bad_mode", "编号策略需为 per_image 或 global", 400)
            p["numbering"]["mode"] = mode
        # 「编号」页的规则：只覆盖请求里出现的字段，未传的保持原值
        if "auto_seq" in nb:
            p["numbering"]["auto_seq"] = bool(nb["auto_seq"])
        if "keep_original" in nb:
            p["numbering"]["keep_original"] = bool(nb["keep_original"])
        if "fmt" in nb:
            try:
                p["numbering"]["fmt"] = storage.normalize_fmt(nb["fmt"])
            except ValueError as e:
                return api_error("bad_fmt", str(e), 400)
        if "prefix" in nb:
            p["numbering"]["prefix"] = re.sub(r'[\\/:*?"<>|\s]', "",
                                              str(nb.get("prefix") or ""))[:20]
        if "width" in nb:
            try:
                w = int(nb["width"])
            except (TypeError, ValueError):
                return api_error("bad_width", "位宽必须是整数", 400)
            if not 0 <= w <= 6:
                return api_error("bad_width", "位宽需在 0~6 之间（0 = 自动）", 400)
            p["numbering"]["width"] = w
        if "start" in nb:
            try:
                st = int(nb["start"])
            except (TypeError, ValueError):
                return api_error("bad_start", "起始序号必须是整数", 400)
            if not 0 <= st <= 999999:
                return api_error("bad_start", "起始序号需在 0~999999 之间", 400)
            p["numbering"]["start"] = st
        if "order" in nb:
            if nb["order"] not in ("name", "upload"):
                return api_error("bad_order", "排序依据需为 name 或 upload", 400)
            p["numbering"]["order"] = nb["order"]
        renamed = True
    if "validate_cfg" in data and isinstance(data["validate_cfg"], dict):
        vc = data["validate_cfg"]
        p.setdefault("validate_cfg", {"min_area": 16, "block_export_on_errors": True})
        if "min_area" in vc:
            try:
                ma = float(vc["min_area"])
            except (TypeError, ValueError):
                return api_error("bad_min_area", "最小面积必须是数字", 400)
            if ma < 0:
                return api_error("bad_min_area", "最小面积不能为负", 400)
            p["validate_cfg"]["min_area"] = ma
        if "block_export_on_errors" in vc:
            p["validate_cfg"]["block_export_on_errors"] = bool(vc["block_export_on_errors"])
        renamed = True
    if "image_folder" in data:
        # 项目级「图片存放文件夹」：设置后新导入的图片原样落到该目录（不复制、不改名），
        # 传空字符串 = 恢复默认（存回项目自己的 images/ 目录）
        raw = str(data.get("image_folder") or "").strip()
        if not raw:
            p.pop("image_folder", None)
        else:
            try:
                folder = storage.norm_folder(raw)
            except ValueError as e:
                return api_error("bad_folder", str(e), 400)
            try:
                fsops.makedirs(folder)
            except OSError as e:
                return api_error("bad_folder", "无法创建该文件夹：%s" % e, 400)
            if not os.access(folder, os.W_OK):
                return api_error("bad_folder", "该文件夹不可写：%s" % folder, 400)
            p["image_folder"] = folder
        renamed = True
    storage.save_project(pid, p)
    if "numbering" in data and p["numbering"].get("mode") == "global":
        storage.renumber_global(pid)  # 全局连续编号：按创建时间顺序重排 seq
    audit("project_rename" if renamed else "project_patch", pid)
    return jsonify({"ok": True})


@bp.route("/api/projects/<pid>", methods=["DELETE"])
def api_project_delete(pid):
    if request.args.get("confirm") != "1":
        return api_error("need_confirm", "删除项目需二次确认（confirm=1）", 400,
                         "删除后数据不可恢复")
    try:
        root = storage.proot(pid)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    # 与后台任务互斥：预测/导入/导出/回退进行中直接删目录，任务会崩且留下半删除状态
    if not tasks.acquire_project_lock(pid, "delete"):
        return api_error("project_busy", "该项目有任务进行中，无法删除", 423,
                         "请等待任务完成或取消后再删")
    trash = ""
    try:
        name = storage.get_project(pid).get("name")
        # 先原子改名再删：删到一半失败时，项目已从列表移除，但数据完整躺在
        # <id>.deleting-* 目录里，可手工改名恢复；不会出现“接口报错、项目已被删一半”。
        trash = root + ".deleting-" + time.strftime("%Y%m%d%H%M%S") + "-" + str(int(time.time() * 1000) % 1000)
        try:
            os.replace(root, trash)
        except OSError as e:
            return api_error("delete_failed",
                             f"删除失败：项目仍被占用（{e.__class__.__name__}），未删除任何文件", 500,
                             "请关闭占用该目录的窗口/程序后重试")
        fsops.rmtree(trash)
        if os.path.exists(trash):
            return api_error("delete_partial",
                             "项目已从列表移除，但部分文件仍被占用未能删除", 500,
                             f"未删净的目录：{trash}；关闭占用程序后可手工删除")
        storage._schema_ready.discard(pid)
    finally:
        tasks.release_project_lock(pid)
    audit("project_delete", f"{pid} {name}")
    return jsonify({"ok": True})


# ---------- 类别 ----------

@bp.route("/api/projects/<pid>/classes")
def api_classes(pid):
    return jsonify({"classes": storage.get_classes(pid)})


@bp.route("/api/projects/<pid>/classes", methods=["POST"])
def api_classes_add(pid):
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    if not name:
        return api_error("bad_name", "类别名不能为空", 400)
    # 原子添加（storage.add_class 内持锁查重）：连点/并发不再产生同名重复（FD03）
    cls, created = storage.add_class(pid, name, str(data.get("color") or ""), CLASS_PALETTE)
    if created:
        audit("class_add", f"{pid} {cls['name']}")
    return jsonify({"class": cls, "created": created})


def _remap_save_with_retry(pid: str, iid: str, apply) -> None:
    """带冲突重试的 class_id 重映射落盘（审计 🟠11）。

    旧实现直接 save_annotations(..., d["version"]) 且不看返回值：另一窗口恰在
    读-写间隙保存过同一图时，乐观锁拒绝生效，重映射被静默挤掉、接口仍返回 ok。
    这里冲突时以服务端最新标注为基线重放映射，最多 3 次。"""
    for _ in range(3):
        d = storage.get_annotations(pid, iid)
        anns = d.get("annotations", [])
        if not apply(anns):
            return
        r = storage.save_annotations(pid, iid, anns, d.get("version"))
        if not r.get("conflict"):
            return
    raise RuntimeError(f"图片 {iid} 的标注版本冲突重试 3 次仍未成功，请稍后重试类别操作")


@bp.route("/api/projects/<pid>/classes/reorder", methods=["PUT"])
def api_classes_reorder(pid):
    data = request.get_json(silent=True) or {}
    order = data.get("ids", [])
    classes = storage.get_classes(pid)
    by_id = {c["id"]: c for c in classes}
    if sorted(order) != sorted(by_id):
        return api_error("bad_order", "排序列表与现有类别不一致", 400)
    # P1-5：旧实现同步遍历全项目逐图重映射（每张 = 读 JSON + 写 JSON + 乐观锁），
    # 几千张图要 5~60 秒：走隧道时被 100 秒上限掐断（前端看到 504，服务端还在写）。
    # 挪进 tasks 后台队列，前端拿 task_id 轮询（与导出/预测同一套链路）。
    if not tasks.acquire_project_lock(pid, "class_remap"):
        return api_error("project_busy", "该项目已有类别重映射任务进行中", 423, "请等待完成后再试")
    tid = tasks.manager.submit("class_remap", lambda t: _do_class_reorder(pid, order, t),
                       pid=pid, label="类别重排")
    return jsonify({"task_id": tid})


def _do_class_reorder(pid: str, order: list, task) -> dict:
    classes = storage.get_classes(pid)
    by_id = {c["id"]: c for c in classes}
    if sorted(order) != sorted(by_id):
        raise ValueError("排序列表与现有类别不一致")
    remap = {old: new for new, old in enumerate(order)}
    new_classes = [{"id": remap[c["id"]], "name": c["name"], "color": c["color"]}
                   for c in sorted(classes, key=lambda c: remap[c["id"]])]

    def apply(anns):
        changed = False
        for a in anns:
            if a.get("class_id") in remap and remap[a["class_id"]] != a["class_id"]:
                a["class_id"] = remap[a["class_id"]]
                changed = True
        return changed

    # 类别重排不是可取消任务：中途停下会让「新 class_id + 旧类别表」错位。
    # 整段持标注/类别写锁，并在操作前自动快照；任何异常都回滚到快照。
    with storage._ann_lock, storage._cls_lock:
        backup = snapshots.create_snapshot(pid, "类别重排前自动备份", backup=True)
        try:
            ids = storage.all_image_ids(pid)
            task.total = len(ids)
            for iid in ids:
                _remap_save_with_retry(pid, iid, apply)
                task.step()
            storage.save_classes(pid, new_classes)
        except Exception:
            log.exception("类别重排失败，正在回滚到操作前快照 %s", backup.get("id"))
            try:
                snapshots.restore_snapshot(pid, backup["id"], restore_classes=True)
            except Exception:
                log.exception("类别重排回滚失败，请用快照 %s 手工回退", backup.get("id"))
            raise
    audit("class_reorder", pid)
    return {"classes": new_classes, "remapped_images": len(ids),
            "remap": {str(k): v for k, v in remap.items()}}


@bp.route("/api/projects/<pid>/classes/<int:cid>", methods=["PATCH"])
def api_class_update(pid, cid):
    data = request.get_json(silent=True) or {}
    classes = storage.get_classes(pid)
    for c in classes:
        if c["id"] == cid:
            if "name" in data:
                c["name"] = " ".join(str(data["name"]).split())[:40] or c["name"]
            if "color" in data:
                c["color"] = str(data["color"])[:9]
            storage.save_classes(pid, classes)
            audit("class_update", f"{pid} {cid}")
            return jsonify({"class": c})
    return api_error("not_found", "类别不存在", 404)


@bp.route("/api/projects/<pid>/classes/<int:cid>/usage")
def api_class_usage(pid, cid):
    # P3：旧实现逐图逐标注累加（O(全部标注数)，大项目一次几秒）。
    # 类别分布看板（analytics）本来就是全类计数且带 2 秒 TTL 缓存，直接复用。
    stats = analytics.compute_class_stats(pid)
    row = next((c for c in stats["classes"] if c["class_id"] == cid), None)
    return jsonify({"count": row["annotations"] if row else 0})


@bp.route("/api/projects/<pid>/classes/<int:cid>", methods=["DELETE"])
def api_class_delete(pid, cid):
    if request.args.get("confirm") != "1":
        return api_error("need_confirm", "删除已被使用的类别需二次确认（confirm=1）", 400)
    classes = storage.get_classes(pid)
    if not any(c["id"] == cid for c in classes):
        return api_error("not_found", "类别不存在", 404)
    # P1-5：与重排同理，全项目逐图重映射挪进后台任务（消除大项目超时/中途 504）
    if not tasks.acquire_project_lock(pid, "class_remap"):
        return api_error("project_busy", "该项目已有类别重映射任务进行中", 423, "请等待完成后再试")
    tid = tasks.manager.submit("class_remap", lambda t: _do_class_delete(pid, cid, t),
                       pid=pid, label="类别删除")
    return jsonify({"task_id": tid})


def _do_class_delete(pid: str, cid: int, task) -> dict:
    classes = storage.get_classes(pid)
    if not any(c["id"] == cid for c in classes):
        raise ValueError("类别不存在")
    # 删除后把剩余类别压缩成连续 0..N-1（删除中间一个，后面的自动前移补位）。
    remaining = [c for c in classes if c["id"] != cid]
    remap = {c["id"]: i for i, c in enumerate(remaining)}
    target_classes = [{"id": remap[c["id"]], "name": c["name"], "color": c["color"]}
                      for c in remaining]
    affected = 0

    def apply(anns):
        nonlocal affected
        changed = False
        for a in anns:
            aid = a.get("class_id")
            if aid == cid:
                # 标记失效进入校验面板，不静默删除。
                # class_id 必须同时改成 -1：若保留被删的旧 id，压缩后可能撞上补位的新类别，
                # 「回到有效集合就清失效标记」的逻辑会把它们静默变成别的类的标注。
                a["invalid_class"] = True
                a["class_id"] = -1
                affected += 1
                changed = True
            elif aid in remap and remap[aid] != aid:
                a["class_id"] = remap[aid]   # 其余标注跟随补位，指向不漂移
                changed = True
        return changed

    # 与重排同理：不可取消、全程持锁、操作前快照、异常回滚。
    # 类别表最后写：失败时旧类别表 + 已回滚的标注保持一致。
    with storage._ann_lock, storage._cls_lock:
        backup = snapshots.create_snapshot(pid, "类别删除前自动备份", backup=True)
        try:
            ids = storage.all_image_ids(pid)
            task.total = len(ids)
            for iid in ids:
                _remap_save_with_retry(pid, iid, apply)
                task.step()
            storage.save_classes(pid, target_classes)
        except Exception:
            log.exception("类别删除失败，正在回滚到操作前快照 %s", backup.get("id"))
            try:
                snapshots.restore_snapshot(pid, backup["id"], restore_classes=True)
            except Exception:
                log.exception("类别删除回滚失败，请用快照 %s 手工回退", backup.get("id"))
            raise
    audit("class_delete", f"{pid} {cid} affected={affected} compact={len(remaining)}")
    return {"affected_annotations": affected,
            "remap": {str(k): v for k, v in remap.items()},
            "deleted_cid": cid}


@bp.route("/api/projects/<pid>/classes/import", methods=["POST"])
def api_classes_import(pid):
    """追加类别。

    安全约束（2026-11-10 加）：
    1. `dry_run: true` → 只返回预览，不落盘。前端必须先用它把「具体哪几个类名」
       摆给用户看，而不是只说「将追加 14 个」。
    2. 一次新增 ≥ BULK_IMPORT_CONFIRM 个时，必须带 `confirm: true` 才执行，
       否则返回 428 + 预览。这样任何调用路径（未来的新 UI、脚本、误触的按钮）
       都无法把另一个项目的整套标签静默灌进来。
    3. 每次成功写入都记一条批次（含来源与类名清单），供 /classes/undo-import 回滚。
    """
    data = request.get_json(silent=True) or {}
    text = str(data.get("text", ""))
    names = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not names:
        return api_error("empty", "导入内容为空", 400)
    if len(set(names)) != len(names):
        return api_error("dup", "导入内容存在重复类名", 400)

    source = str(data.get("source") or "").strip()[:80]
    classes = storage.get_classes(pid)
    existing = {c["name"] for c in classes}
    will_add, skipped = [], []
    for n in names:
        short = n[:40]
        if short in existing:
            skipped.append(short)
        else:
            will_add.append(short)
            existing.add(short)      # 同一批里的重复也按「已存在」跳过

    preview = {
        "source": source,
        "current": len(classes),
        "will_add": will_add,
        "skipped": skipped,
        "result_count": len(classes) + len(will_add),
    }
    if data.get("dry_run"):
        return jsonify({"dry_run": True, **preview})

    if len(will_add) >= BULK_IMPORT_CONFIRM and not data.get("confirm"):
        return (jsonify({
            "error": "confirm_required",
            "message": "本次将新增 %d 个类别，需要显式确认" % len(will_add),
            **preview,
        }), 428)

    palette = CLASS_PALETTE
    added = []
    for n in will_add:
        nid = max([c["id"] for c in classes], default=-1) + 1
        classes.append({"id": nid, "name": n, "color": palette[nid % len(palette)]})
        added.append({"id": nid, "name": n})
    storage.save_classes(pid, classes)

    batch_id = ""
    if added:
        batch_id = new_id()[:12]
        storage.push_class_batch(pid, {
            "batch_id": batch_id,
            "ts": time.time(),
            "source": source or "未记录来源",
            "added": added,
            "count": len(added),
        })
    audit("class_import", f"{pid} +{len(added)}")
    return jsonify({"classes": classes, "added": len(added),
                    "batch_id": batch_id, "skipped": skipped, "source": source})


@bp.route("/api/projects/<pid>/classes/batches")
def api_classes_batches(pid):
    """最近的类别导入批次，用于在 UI 上展示「上次导入」并撤销。"""
    items = storage.get_class_batches(pid)
    return jsonify({"batches": list(reversed(items))})


@bp.route("/api/projects/<pid>/classes/undo-import", methods=["POST"])
def api_classes_undo_import(pid):
    """撤销一次批量导入：删掉该批次新增、且当前没有任何标注引用的类别。"""
    data = request.get_json(silent=True) or {}
    batch_id = str(data.get("batch_id") or "").strip()
    batches = storage.get_class_batches(pid)
    if not batches:
        return api_error("no_batch", "没有可撤销的导入记录", 404)

    idx = len(batches) - 1
    if batch_id:
        idx = next((i for i, b in enumerate(batches)
                    if str(b.get("batch_id")) == batch_id), -1)
        if idx < 0:
            return api_error("no_batch", "找不到该导入记录（可能已被撤销）", 404)
    batch = batches[idx]

    ids = [x.get("id") for x in (batch.get("added") or []) if isinstance(x, dict)]
    ids = [i for i in ids if isinstance(i, int)]
    if not ids:
        return api_error("empty_batch", "该批次没有可撤销的类别", 400)

    used = storage.class_batch_usage(pid, ids)
    removable = [i for i in ids if i not in used]
    kept_back = [i for i in ids if i in used]

    if removable:
        drop = set(removable)
        classes = [c for c in storage.get_classes(pid) if c.get("id") not in drop]
        # 不做 id 压缩：其它标注仍按原 class_id 引用，压紧会让它们指向别的类
        storage.save_classes(pid, classes)
    storage.drop_class_batch(pid, batch.get("batch_id"))
    audit("class_import_undo", f"{pid} -{len(removable)} keep={len(kept_back)}")

    names = [x.get("name") for x in (batch.get("added") or [])
             if isinstance(x, dict) and x.get("id") in set(removable)]
    return jsonify({
        "removed": len(removable),
        "removed_names": names,
        "kept": len(kept_back),
        "classes": storage.get_classes(pid),
        "source": batch.get("source", ""),
    })


@bp.route("/api/projects/<pid>/classes/export")
def api_classes_export(pid):
    names = "\n".join(c["name"] for c in sorted(storage.get_classes(pid), key=lambda c: c["id"]))
    return Response(names + "\n", mimetype="text/plain")


# ---------- 类别模板（跨项目复用） ----------

@bp.route("/api/class-presets")
def api_presets_list():
    return jsonify({"presets": storage.load_class_presets()})


@bp.route("/api/class-presets", methods=["POST"])
def api_presets_save(pid=None):
    """把某个项目的类别存成命名模板（body: {pid, name}），供其他项目加载。"""
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip()[:40]
    src = str(data.get("pid") or "").strip()
    if not name:
        return api_error("bad_name", "模板名不能为空", 400)
    classes = [c for c in storage.get_classes(src) if str(c.get("name", "")).strip()]
    if not classes:
        return api_error("empty", "这个项目还没有类别，没东西可存", 400)
    presets = [p for p in storage.load_class_presets() if p.get("name") != name]
    presets.append({"name": name,
                    "classes": [{"name": c["name"], "color": c.get("color") or "#5b9bd5"}
                                for c in sorted(classes, key=lambda c: c["id"])],
                    "created_at": time.time()})
    storage.save_class_presets(presets)
    audit("class_preset_save", f"{src} {name} ({len(classes)})")
    return jsonify({"ok": True, "presets": presets})


@bp.route("/api/class-presets/<name>", methods=["DELETE"])
def api_presets_delete(name):
    presets = storage.load_class_presets()
    left = [p for p in presets if p.get("name") != name]
    if len(left) == len(presets):
        return api_error("not_found", "模板不存在", 404)
    storage.save_class_presets(left)
    audit("class_preset_delete", name)
    return jsonify({"ok": True})
