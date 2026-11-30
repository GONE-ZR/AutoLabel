# -*- coding: utf-8 -*-
"""AI 路由：预标注 / 类别分布 / 主动学习 / 图像嵌入 / 开放词表 / SAM / 权重下载（由 app.py 拆出，路由行为不变）。"""
import logging
import os
import threading
import time

from flask import Blueprint, jsonify, request

import analytics
import auth
import embeddings
import fsops
import inference
import iojson
import qc
import segmentation
import storage
from validation import dedupe_annotations
import tasks
import utils
from utils import (DATA_ROOT, WEIGHTS_ROOT, api_error, load_json)

from appcommon import (audit, current_settings, validate_weight_path)

log = logging.getLogger("autolabel")


bp = Blueprint("ai", __name__)


# ---------- 预标注（异步任务） ----------

@bp.route("/api/projects/<pid>/predict", methods=["POST"])
def api_predict(pid):
    data = request.get_json(silent=True) or {}
    mode = data.get("mode")
    ids = data.get("image_ids", [])
    if mode not in ("yolo", "api", "open_vocab"):
        return api_error("bad_mode", "mode 需为 yolo / api / open_vocab", 400)
    if not ids:
        ids = storage.all_image_ids(pid)
    if not ids:
        return api_error("no_images", "项目中没有图片", 400)
    if not tasks.acquire_project_lock(pid, "predict"):
        return api_error("project_busy", "该项目已有预测/回退任务进行中", 423, "请等待完成后再试")

    params = data.get("params", {})
    classes = sorted(storage.get_classes(pid), key=lambda c: c["id"])

    def run(t):
        errors_keep = []
        if mode == "yolo":
            wp = params.get("weights_path", "")
            ok_wp, why_wp = validate_weight_path(wp)
            if not ok_wp:
                raise RuntimeError(why_wp)
            conf = float(params.get("conf", 0.25))
            iou = float(params.get("iou", 0.7))
            mapping = {str(k): int(v) for k, v in (params.get("class_mapping") or {}).items()}
            # polygon（默认，可编辑、孔洞被填平）/ mask（像素级 RLE，保留孔洞与多块碎片）
            output_shape = str(params.get("output_shape") or "polygon").lower()
            if output_shape not in ("polygon", "mask"):
                output_shape = "polygon"
            names = inference.yolo_names(wp)
            auto_map = {str(i): None for i in range(len(names))}
            # 未显式映射的类别尝试按名称匹配
            name2id = {c["name"]: c["id"] for c in classes}
            for i, n in enumerate(names):
                if str(i) not in mapping and n in name2id:
                    auto_map[str(i)] = name2id[n]
            final_map = {k: (mapping.get(k) if mapping.get(k) is not None else auto_map.get(k))
                         for k in auto_map}
            if not any(v is not None for v in final_map.values()):
                # 一个类别都没映射上：必然 0 检出，直接报错说清楚，而不是让用户面对
                # "跑完了却什么都没有"的静默空结果
                model_names = ", ".join(names[:6]) + ("…" if len(names) > 6 else "")
                proj_names = ", ".join(c["name"] for c in classes[:6]) + ("…" if len(classes) > 6 else "")
                raise RuntimeError(
                    f"模型类别与项目类别完全对不上，一条都不会被采用。"
                    f"模型类别：{model_names}；项目类别：{proj_names}。"
                    f"请改用匹配的权重，或在「模型接入 → 本地 YOLO → 类别映射」里至少映射一行。")
            for iid in ids:
                if t.should_stop():
                    break
                img = storage.get_image(pid, iid)
                if not img:
                    t.step()
                    continue
                p = storage.image_path(pid, img)
                try:
                    anns = inference.yolo_predict(p, wp, conf, iou, final_map,
                                                  output_shape=output_shape)
                    _merge_predict_result(pid, iid, anns, params.get("replace_model", True))
                    if not anns:
                        t.add_error(f"{img['orig_name']}: 本次预测 0 条检出"
                                    f"（conf={conf} 下无结果，或检出的类别未被映射），已保留原图标注")
                except Exception as e:  # 单图失败只跳过该图
                    t.add_error(f"{img['orig_name']}: {e}")
                    errors_keep.append(iid)
                t.step()
        elif mode == "open_vocab":
            wp = params.get("weights_path") or os.path.join(WEIGHTS_ROOT, "yolov8s-worldv2.pt")
            ok_wp, why_wp = validate_weight_path(wp)
            if not ok_wp:
                raise RuntimeError(f"开放词表权重无效：{why_wp}。"
                                   "请先下载 yolov8s-worldv2.pt（python download_weights.py yolov8s-worldv2.pt）")
            conf = float(params.get("conf", 0.25))
            iou = float(params.get("iou", 0.7))
            prompt_rows = params.get("prompts") or []
            texts = [str((x or {}).get("text", "")).strip() for x in prompt_rows]
            texts = [x for x in texts if x]
            if not texts:
                raise ValueError("提示词为空：请在「开放词表」里至少添加一行文字提示")
            name2id = {c["name"]: c["id"] for c in classes}
            valid_ids = {c["id"] for c in classes}
            text_map = {}
            map_mode = str(params.get("map_mode") or "mapped")
            for row in prompt_rows:
                text = str((row or {}).get("text", "")).strip()
                if not text:
                    continue
                cid = (row or {}).get("class_id")
                if cid is None and map_mode in ("direct", "prompt"):
                    cid = name2id.get(text)
                if cid is None and map_mode == "prompt":
                    # 自由描述模式：把提示词里出现的类别名做模糊匹配
                    low = text.lower()
                    for cname, ccid in name2id.items():
                        cl = str(cname).lower()
                        if cl and (cl in low or low in cl):
                            cid = ccid
                            break
                if cid is not None and int(cid) in valid_ids:
                    text_map[text] = int(cid)
            if not text_map:
                raise ValueError("没有任何提示词映射到有效类别：请为每行提示词选择项目类别")
            for iid in ids:
                if t.should_stop():
                    break
                img = storage.get_image(pid, iid)
                if not img:
                    t.step()
                    continue
                p = storage.image_path(pid, img)
                try:
                    anns = inference.open_vocab_predict(
                        p, img["width"], img["height"], texts, conf, iou, wp, text_map)
                    _merge_predict_result(pid, iid, anns, params.get("replace_model", True))
                except Exception as e:
                    t.add_error(f"{img['orig_name']}: {e}")
                    errors_keep.append(iid)
                t.step()
        else:
            s = current_settings()
            # 默认把检测框精修成掩码多边形（VL 出框 → SAM2 出边界），
            # 分割后端不可用时自动降级为纯 bbox，不影响预标注结果。
            refine = bool(params.get("refine_mask", True))
            # VL API 属网络 IO，并发可显著缩短批量耗时（实测 19 张 129s → 33s，F1 基本持平）。
            # 但 SAM 精修必须串行：SAM2 的 predictor 只缓存一张图的图像编码，
            # 多线程并发会互相覆盖 set_image，既拖慢速度也可能产出错位掩码。
            # 因此采用「并发识别 → 串行精修 + 落盘」两阶段。
            try:
                n_workers = int(params.get("api_concurrency", 4))
            except (TypeError, ValueError):
                n_workers = 4
            n_workers = max(1, min(n_workers, 8))
            # 多轮采样投票（可选）：应对 VL 单次输出高方差，rounds>1 时耗时按倍数增加。
            # vote_mode: majority(平衡) / union(少漏标) / strict(少误标)
            try:
                sample_rounds = int(params.get("sample_rounds", 1))
            except (TypeError, ValueError):
                sample_rounds = 1
            sample_rounds = max(1, min(sample_rounds, 5))
            vote_mode = str(params.get("vote_mode") or "majority")
            names = [c["name"] for c in classes]

            def _vl_one(iid):
                if t.should_stop():
                    return None
                img = storage.get_image(pid, iid)
                if not img:
                    t.step()
                    return None
                p = storage.image_path(pid, img)
                try:
                    anns = inference.api_predict_voted(
                        p, img["width"], img["height"], s["api"], names, t,
                        rounds=sample_rounds, vote=vote_mode)
                    return (iid, img, p, anns)
                except Exception as e:
                    t.add_error(f"{img['orig_name']}: {e}")
                    errors_keep.append(iid)
                    t.step()
                    return None

            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=n_workers) as ex:
                vl_results = list(ex.map(_vl_one, ids))

            # 阶段二：串行精修（共享 SAM 图像缓存）与落盘，保证顺序与一致性
            for item in vl_results:
                if t.should_stop():
                    break
                if not item:
                    continue
                iid, img, p, anns = item
                if refine and anns:
                    anns = [_refine_box_to_polygon(p, img.get("hash", ""), a) for a in anns]
                _merge_predict_result(pid, iid, anns, params.get("replace_model", True))
        return {"processed": len(ids) - len(errors_keep), "failed": len(errors_keep),
                "cancelled": bool(t.cancelled)}

    label = {"yolo": "本地YOLO", "open_vocab": "开放词表", "api": "VL API"}[mode]
    tid = tasks.manager.submit("predict", run, pid=pid, total=len(ids),
                               label="预标注 " + label)
    audit("predict_start", f"{pid} {mode} n={len(ids)}")
    return jsonify({"task_id": tid})


def _refine_box_to_polygon(image_path: str, image_hash: str, ann: dict) -> dict:
    """把检测框细化为掩码多边形：VL API 负责「是什么 / 在哪」，SAM2 负责「精确边界」。

    为什么需要这一步：VL 视觉 API 只输出检测框，而本项目要产出实例分割数据集
    （YOLO-Seg 需要多边形/掩码）。用检测框作为 SAM2 的 box 提示，可在原图坐标系
    内得到贴合目标轮廓的多边形，补齐「API 模式出不了掩码」的能力缺口。
    SAM2 对同一张图只做一次图像编码，同图多个框的后续分割几乎零成本。

    任一环节失败（后端未装 / 掩码为空 / 多边形退化）都原样返回 bbox，
    保证预标注不因分割不可用而中断或丢结果。
    """
    b = (ann.get("data") or {}).get("bbox") or {}
    if not b:
        return ann
    box = [b.get("x", 0), b.get("y", 0),
           b.get("x", 0) + b.get("w", 0), b.get("y", 0) + b.get("h", 0)]
    try:
        r = segmentation.predict(image_path, image_hash or "", [], [], box)
        poly = r.get("polygon") or []
    except Exception as e:  # noqa: BLE001 —— 分割失败只降级，不阻断整批预标注
        log.debug("SAM 精修失败（保留 bbox）：%s", e)
        return ann
    if len(poly) < 3:
        return ann
    out = dict(ann)
    out["type"] = "polygon"
    out["data"] = {"polygon": poly, "bbox": b}
    return out


def _merge_predict_result(pid, iid, new_anns, replace_model):
    # 本次预测 0 条检出时绝不能走 replace 清空：历史上这会把已有掩码全部抹掉
    # （典型场景：模型类别与项目类别没映射上 → 全部被丢弃 → 旧掩码被删 + 0 条写入）
    if not new_anns and replace_model:
        return {"skipped_empty": True}
    d = storage.get_annotations(pid, iid)
    old = d.get("annotations", [])
    if replace_model:
        old = [a for a in old if a.get("source") not in ("yolo", "api", "yolo_world", "yoloe")]
    # 合并后整体去重：既压掉模型自己给的重叠框，也压掉「预标注盖在人工框上」的重复。
    # 以前这里是裸的 old + new_anns，用户手标 1 个再跑一次预标注，画布上就会
    # 出现「一个目标上摞着大小不一的多个框」，而且越跑越多。
    merged, dropped = dedupe_annotations(old + list(new_anns))
    r = storage.save_annotations(pid, iid, merged, d.get("version"))
    if r.get("conflict"):
        # 预测期间被其他窗口改动：如实抛出，让任务记录错误，而不是假成功
        raise RuntimeError("标注版本冲突（图片被其他窗口修改），本次预测未写入")
    return {"dropped_duplicates": dropped}


# ---------- 类别分布看板 ----------

@bp.route("/api/projects/<pid>/stats/classes")
def api_stats_classes(pid):
    """类别分布：每类标注数 / 含该类图片数 / 占比 / 状态 + 长尾与失衡指标。"""
    try:
        return jsonify(analytics.compute_class_stats(pid))
    except ValueError as e:
        return api_error("not_found", str(e), 404)


# ---------- 主动学习：不确定度排序 ----------

@bp.route("/api/projects/<pid>/active-learning")
def api_active_learning_status(pid):
    """评估概况：已评估数量、高不确定数量、均值、使用过的模型来源。"""
    try:
        umap = storage.uncertainty_map(pid)
        total = len(storage.all_image_ids(pid))
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    scores = [v["score"] for v in umap.values()]
    conn = storage._db(pid)
    try:
        sources = [r["model_source"] for r in conn.execute(
            "SELECT DISTINCT model_source FROM image_uncertainty WHERE model_source IS NOT NULL")]
        latest = conn.execute(
            "SELECT MAX(computed_at) t FROM image_uncertainty").fetchone()["t"]
    finally:
        conn.close()
    return jsonify({
        "total_images": total,
        "evaluated": len(scores),
        "unevaluated": max(0, total - len(scores)),
        "high_uncertainty": sum(1 for s in scores if s >= 0.7),
        "avg_score": round(sum(scores) / len(scores), 4) if scores else None,
        "model_sources": sources,
        "latest_at": latest,
    })


@bp.route("/api/projects/<pid>/active-learning/clear", methods=["POST"])
def api_active_learning_clear(pid):
    try:
        n = storage.clear_uncertainty(pid)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    audit("active_learning_clear", f"{pid} n={n}")
    return jsonify({"ok": True, "cleared": n})


@bp.route("/api/projects/<pid>/active-learning/scan", methods=["POST"])
def api_active_learning_scan(pid):
    """扫描图片计算不确定度：uncertainty = 1 - 平均置信度（无检测 = 1.0）。"""
    data = request.get_json(silent=True) or {}
    model_source = str(data.get("model_source") or "local")
    limit = int(data.get("limit") or 500)
    limit = max(1, min(limit, 20000))
    if model_source not in ("local", "external"):
        return api_error("bad_model_source", "model_source 需为 local 或 external", 400)

    params = data.get("params") or {}
    weights_path = str(data.get("weights_path") or params.get("weights_path") or "")
    model_id = str(data.get("model_id") or params.get("model_id") or "")
    conf = float(data.get("conf") or params.get("conf") or 0.05)
    batch_size = int(data.get("batch_size") or 8)
    batch_size = max(1, min(batch_size, 32))

    if model_source == "local":
        ok_wp, why_wp = validate_weight_path(weights_path)
        if not ok_wp:
            return api_error("need_model", why_wp, 400,
                             f"权重目录：{WEIGHTS_ROOT}；缺失可运行 python download_weights.py")
        model_label = "local:" + os.path.basename(weights_path)
    else:
        s = current_settings().get("api") or {}
        if not (s.get("base_url") and s.get("model") and (s.get("api_key") or auth.resolve_api_key())):
            return api_error("need_model", "API 模式未配置完整：请先在「VL API」里填写 base_url、model、api_key",
                             400)
        weights_path = ""
        model_label = "external:" + (model_id or s.get("model") or "api")

    ids = data.get("image_ids") or []
    if not ids:
        ids = storage.all_image_ids(pid)[:limit]
    else:
        ids = list(ids)[:limit]
    if not ids:
        return api_error("no_images", "项目中没有图片", 400)
    if not tasks.acquire_project_lock(pid, "active_learning"):
        return api_error("project_busy", "该项目已有预测/回退任务进行中", 423, "请等待完成后再试")

    classes = sorted(storage.get_classes(pid), key=lambda c: c["id"])
    settings_snapshot = current_settings()

    def run(t):
        rows, failed, skipped = [], 0, 0
        t0 = time.time()
        try:
            if model_source == "local":
                # 本地模型：先把有效图攒成列表，再批推理（8 张/批，单图失败只丢该图）
                items = []
                for iid in ids:
                    if t.should_stop():
                        break
                    img = storage.get_image(pid, iid)
                    if not img:
                        skipped += 1
                        t.step()
                        continue
                    items.append((iid, img, storage.image_path(pid, img)))
                if items:
                    def _tick(_i, _t=t):
                        _t.step()
                    results = inference.yolo_uncertainty_batch(
                        [p for _, _, p in items], weights_path, conf=conf,
                        batch_size=batch_size, on_item=_tick)
                    for (iid, img, _p), r in zip(items, results):
                        if r.get("error"):
                            failed += 1
                            t.add_error(f"{img['orig_name']}: {r['error']}")
                            continue
                        rows.append({"image_id": iid, "score": r["score"]})
            else:
                for iid in ids:
                    if t.should_stop():
                        break
                    img = storage.get_image(pid, iid)
                    if not img:
                        skipped += 1
                        t.step()
                        continue
                    p = storage.image_path(pid, img)
                    try:
                        anns = inference.api_predict(p, img["width"], img["height"],
                                                     settings_snapshot.get("api") or {},
                                                     [c["name"] for c in classes])
                        score = inference.uncertainty_from_confidences(
                            [a.get("confidence") for a in anns if a.get("confidence") is not None])
                        rows.append({"image_id": iid, "score": score})
                    except Exception as e:  # 单图失败只跳过该图，整批继续
                        failed += 1
                        t.add_error(f"{img['orig_name']}: {e}")
                    t.step()
        finally:
            storage.save_uncertainty(pid, rows, model_source=model_label)
        elapsed = round(time.time() - t0, 2)
        return {"evaluated": len(rows), "failed": failed, "skipped": skipped,
                "elapsed_seconds": elapsed,
                "avg_seconds_per_image": round(elapsed / len(rows), 3) if rows else None,
                "model_source": model_label,
                "top_hint": "已评估 %d 张，建议优先标注不确定度前 50 张" % len(rows)}

    tid = tasks.manager.submit("active_learning", run, pid=pid, total=len(ids),
                              label="主动学习扫描（%s）" % ("本地" if model_source == "local" else "API"))
    audit("active_learning_scan", f"{pid} {model_label} n={len(ids)}")
    return jsonify({"task_id": tid, "total": len(ids), "model_source": model_label})


# ---------- CLIP 图像嵌入（相似检索 / 近重复检测） ----------

@bp.route("/api/projects/<pid>/embeddings/status")
def api_embeddings_status(pid):
    storage.get_project(pid)
    st = embeddings.available()
    stats = storage.embedding_stats(pid)
    return jsonify({**st, **stats,
                    "dup_threshold": embeddings.DUP_THRESHOLD})


@bp.route("/api/projects/<pid>/embeddings/build", methods=["POST"])
def api_embeddings_build(pid):
    storage.get_project(pid)
    st = embeddings.available()
    if not st["ok"]:
        return jsonify({"error": st["reason"]}), 400
    ids = [i for i in storage.all_image_ids(pid)
           if storage.get_image(pid, i)]
    if not ids:
        return jsonify({"error": "项目里还没有图片"}), 400

    def run(t):
        t0 = time.time()
        paths, valid = [], []
        for iid in ids:
            if t.should_stop():
                break
            img = storage.get_image(pid, iid)
            if img:
                paths.append(storage.image_path(pid, img))
                valid.append(iid)
            t.total = len(valid)
            t.step()
        done = 0
        saved_rows = []
        batch = 32
        # 分批编码并落库，中断/失败时已完成部分保留
        for s in range(0, len(paths), batch):
            if t.should_stop():
                break
            chunk_paths = paths[s:s + batch]
            res = embeddings.image_embeddings(chunk_paths, batch_size=batch)
            for iid, r in zip(valid[s:s + batch], res):
                if isinstance(r, dict) and r.get("error"):
                    t.add_error(f"{iid}: {r['error']}")
                    continue
                saved_rows.append({"image_id": iid, "vec": r})
                done += 1
            if saved_rows:
                storage.save_embeddings(pid, saved_rows)
                saved_rows = []
            t.step(len(chunk_paths))
        elapsed = round(time.time() - t0, 2)
        return {"embedded": done, "elapsed_seconds": elapsed,
                "dim": 512, "model": "ViT-B/32"}

    tid = tasks.manager.submit("embeddings", run, pid=pid, total=len(ids),
                               label="图像嵌入构建（CLIP ViT-B/32）")
    audit("embeddings_build", f"{pid} n={len(ids)}")
    return jsonify({"task_id": tid, "total": len(ids)})


@bp.route("/api/projects/<pid>/embeddings/search", methods=["POST"])
def api_embeddings_search(pid):
    storage.get_project(pid)
    data = request.get_json(silent=True) or {}
    iid = str(data.get("image_id") or "")
    k = max(1, min(int(data.get("top_k") or 12), 48))
    img = storage.get_image(pid, iid)
    if not img:
        return jsonify({"error": "图片不存在"}), 404
    vecs = storage.embeddings_map(pid)
    q = vecs.get(iid)
    if q is None:
        return jsonify({"error": "该图片还没有嵌入向量，请先构建图像嵌入"}), 400
    hits = embeddings.top_k(vecs, q, k=k, exclude=iid)
    # 补充缩略图与文件名，前端直接渲染
    out = []
    for h in hits:
        im = storage.get_image(pid, h["image_id"])
        if not im:
            continue
        h.update({"orig_name": im["orig_name"], "thumb_url":
                  f"/api/projects/{pid}/images/{h['image_id']}/thumb"})
        out.append(h)
    return jsonify({"query": iid, "hits": out})


@bp.route("/api/projects/<pid>/embeddings/duplicates")
def api_embeddings_duplicates(pid):
    storage.get_project(pid)
    try:
        th = float(request.args.get("threshold") or embeddings.DUP_THRESHOLD)
    except ValueError:
        th = embeddings.DUP_THRESHOLD
    th = max(0.80, min(th, 0.9999))
    vecs = storage.embeddings_map(pid)
    if len(vecs) < 2:
        return jsonify({"pairs": [], "groups": [], "embedded": len(vecs), "threshold": th})
    pairs = embeddings.duplicate_pairs(vecs, threshold=th)
    groups = embeddings.duplicate_groups(pairs)
    out = []
    for p in pairs[:200]:
        for key in ("a", "b"):
            im = storage.get_image(pid, p[key])
            if im:
                p[f"{key}_name"] = im["orig_name"]
                p[f"{key}_thumb"] = f"/api/projects/{pid}/images/{p[key]}/thumb"
        out.append(p)
    return jsonify({"pairs": out, "groups": groups,
                    "embedded": len(vecs), "threshold": th})


# ---------- 开放词表（YOLO-World） ----------

@bp.route("/api/models/open-vocab")
def api_open_vocab_status():
    """开放词表可用性与当前映射配置（models.json 存在 DATA_ROOT 内）。"""
    st = inference.open_vocab_available()
    cfg = load_json(utils.MODELS_CONFIG, {}) or {}
    weights = os.path.join(WEIGHTS_ROOT, "yolov8s-worldv2.pt")
    yoloe_candidates = []
    if os.path.isdir(WEIGHTS_ROOT):
        yoloe_candidates = sorted(
            os.path.join(WEIGHTS_ROOT, f) for f in os.listdir(WEIGHTS_ROOT)
            if f.lower().startswith("yoloe") and f.lower().endswith(".pt"))
    clip_weights = os.path.join(WEIGHTS_ROOT, "ViT-B-32.pt")
    dinfo = segmentation.device_info()
    return jsonify({
        **st,
        "weights": weights,
        "has_weights": os.path.isfile(weights),
        "yoloe_weights": yoloe_candidates,
        "has_yoloe": bool(yoloe_candidates),
        "backend": "yoloe" if yoloe_candidates else "world",
        "clip_weights": clip_weights,
        "has_clip": os.path.isfile(clip_weights),
        "device": dinfo["device"],
        "device_name": dinfo["name"],
        "vram_total_mb": dinfo["vram_total_mb"],
        "vram_free_mb": dinfo["vram_free_mb"],
        "prompts": cfg.get("open_vocab_prompts") or [],
        "mode": cfg.get("open_vocab_mode") or "mapped",
        "config_path": utils.MODELS_CONFIG,
        "hint": "" if (os.path.isfile(weights) or yoloe_candidates) else
                "缺少开放词表权重：运行 python download_weights.py yolov8s-worldv2.pt "
                "或 download_weights.py yoloe-11s-seg.pt",
    })


@bp.route("/api/models/open-vocab", methods=["PUT"])
def api_open_vocab_save():
    """保存提示词 → 项目类别映射（跨项目共用，存 DATA_ROOT/models.json）。"""
    data = request.get_json(silent=True) or {}
    cfg = load_json(utils.MODELS_CONFIG, {}) or {}
    prompts = data.get("prompts")
    if prompts is not None:
        if not isinstance(prompts, list):
            return api_error("bad_payload", "prompts 必须为数组", 400)
        clean = []
        for p in prompts[:50]:
            text = str((p or {}).get("text", "")).strip()[:120]
            if not text:
                continue
            clean.append({"text": text, "class_id": (p or {}).get("class_id")})
        if not clean:
            return api_error("empty_prompts", "提示词不能为空", 400,
                             "示例：cracked tile → 破损")
        cfg["open_vocab_prompts"] = clean
    mode = data.get("mode")
    if mode in ("direct", "mapped", "prompt"):
        cfg["open_vocab_mode"] = mode
    try:
        fsops.makedirs(DATA_ROOT)
        iojson.write_json(utils.MODELS_CONFIG, cfg)
    except (OSError, ValueError) as e:
        return api_error("save_failed", f"保存映射配置失败：{e}", 500)
    audit("open_vocab_save", f"prompts={len(cfg.get('open_vocab_prompts') or [])}")
    return jsonify({"ok": True, "config_path": utils.MODELS_CONFIG,
                    "prompts": cfg.get("open_vocab_prompts") or [],
                    "mode": cfg.get("open_vocab_mode", "mapped")})


# ---------- SAM 交互式分割 ----------

@bp.route("/api/sam/status")
def api_sam_status():
    st = segmentation.status()
    st["cache_dir"] = segmentation.SAM_CACHE_DIR
    return jsonify(st)


@bp.route("/api/sam/preload", methods=["POST"])
def api_sam_preload():
    """启动后异步预加载分割模型（设置项开关触发）。"""
    t = threading.Thread(target=_sam_preload_bg, daemon=True)
    t.start()
    return jsonify({"ok": True, "hint": "正在后台加载分割模型，首次约 5-10 秒"})


def _sam_preload_bg():
    try:
        segmentation.preload()
        log.info("分割模型预加载完成")
    except Exception as e:  # noqa: BLE001
        log.warning("分割模型预加载失败：%s", e)


@bp.route("/api/sam/cache", methods=["DELETE"])
def api_sam_cache_clear():
    n = segmentation.clear_cache()
    return jsonify({"ok": True, "cleared": n})


@bp.route("/api/projects/<pid>/sam/predict", methods=["POST"])
def api_sam_predict(pid):
    """点/框提示分割 → 多边形（坐标一律原图像素）。"""
    data = request.get_json(silent=True) or {}
    iid = str(data.get("image_id") or "")
    try:
        img = storage.get_image(pid, iid) if iid else None
    except ValueError:
        img = None
    if not img:
        return api_error("not_found", "图片不存在", 404)
    points = data.get("points") or []
    labels = data.get("labels") or []
    box = data.get("box")
    if not isinstance(points, list) or any(
            not isinstance(p, (list, tuple)) or len(p) != 2 for p in points):
        return api_error("bad_points", "points 需为 [[x,y], ...]", 400)
    if len(points) > 500:
        return api_error("too_many_points", "points 最多 500 个", 400)
    if not isinstance(labels, list) or any(
            isinstance(x, bool) or not isinstance(x, int) or x not in (0, 1) for x in labels):
        return api_error("bad_labels", "labels 需为 0/1 整数数组", 400)
    if labels and len(labels) != len(points):
        return api_error("bad_labels", "labels 数量需与 points 一致", 400)
    if box is not None and (not isinstance(box, list) or len(box) != 4 or any(
            isinstance(v, bool) or not isinstance(v, (int, float)) for v in box)):
        return api_error("bad_box", "box 需为 [x1,y1,x2,y2]", 400)
    if not points and box is None:
        return api_error("no_prompt", "至少提供一个点或一个框", 400)
    try:
        points = [[min(max(0.0, float(p[0])), img["width"]),
                   min(max(0.0, float(p[1])), img["height"])] for p in points]
        if box is not None:
            x1, y1, x2, y2 = [float(v) for v in box]
            x1, x2 = min(x1, x2), max(x1, x2)     # 拖框方向反了也按正向处理
            y1, y2 = min(y1, y2), max(y1, y2)
            box = [min(max(0.0, x1), img["width"]), min(max(0.0, y1), img["height"]),
                   min(max(0.0, x2), img["width"]), min(max(0.0, y2), img["height"])]
    except (TypeError, ValueError):
        return api_error("bad_points", "坐标必须是数字", 400)
    p = storage.image_path(pid, img)
    try:
        r = segmentation.predict(p, img.get("hash", ""), points, labels, box)
    except segmentation.SamError as e:
        status = 503 if e.code in ("SAM_NOT_READY", "SAM_EMPTY") else 400
        return api_error(e.code, e.message, status, e.hint)
    return jsonify({**r, "image_id": iid})


# ---------- 权重下载（后台任务） ----------

@bp.route("/api/weights/download", methods=["POST"])
def api_weights_download():
    """下载缺失权重（走 download_weights.py 的多源镜像逻辑，不阻塞请求）。"""
    import download_weights as dw
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip()
    if name not in dw.DEFAULT + dw.EXTRA:
        return api_error("bad_name", "不在允许下载的权重清单内", 400,
                         "允许：" + ", ".join(dw.DEFAULT + dw.EXTRA))
    dest = os.path.join(WEIGHTS_ROOT, name)
    if os.path.isfile(dest) and os.path.getsize(dest) > dw.MIN_SIZE:
        exp = dw.SHA256.get(name)
        if not exp or dw.sha256_of(dest) == exp:
            return jsonify({"ok": True, "already": True, "name": name})

    def run(t):
        t.total = 1
        ok = dw.download(name)
        t.step()
        if not ok:
            if not dw.SHA256.get(name):
                raise RuntimeError(
                    f"{name} 没有内置 SHA256，服务端拒绝下载；"
                    "请在可信网络手动下载、核对摘要后放入 weights/ 目录")
            raise RuntimeError(f"{name} 下载失败，可手动下载后放入 weights/ 目录")
        return {"name": name, "ok": True}

    tid = tasks.manager.submit("download", run, total=1, label=f"下载权重 {name}")
    return jsonify({"task_id": tid, "name": name})


# ---------- 模型交叉质检（单人「第二双眼睛」） ----------

@bp.route("/api/projects/<pid>/qc")
def api_qc(pid):
    """交叉质检：比对模型预标注 vs 人工最终标注，识别漏标/误标/错类别/边界漂移。

    纯只读，同步返回（图片多时前端可显示 loading；如需大规模可后续异步化）。
    可选参数 image_ids 限定范围。
    """
    try:
        storage.get_project(pid)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    image_ids = None
    body = request.get_json(silent=True) or {}
    if body.get("image_ids"):
        image_ids = [str(i) for i in body["image_ids"]][:5000]
    try:
        result = qc.qc_project(pid, storage, image_ids)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    audit("qc_run", f"{pid} ref={result['reference_images']} "
                     f"err={result['error_count']} warn={result['warn_count']}")
    return jsonify(result)


@bp.route("/api/projects/<pid>/qc/<iid>")
def api_qc_image(pid, iid):
    """单张图交叉质检（画布侧即时复核）。"""
    try:
        img = storage.get_image(pid, iid)
    except ValueError as e:
        return api_error("not_found", str(e), 404)
    if not img:
        return api_error("not_found", "图片不存在", 404)
    classes = storage.get_classes(pid)
    d = storage.get_annotations(pid, iid)
    r = qc.qc_image(d.get("annotations", []), classes, img["width"], img["height"],
                    image_id=iid, image_name=img.get("orig_name", ""))
    return jsonify(r)
