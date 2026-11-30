# -*- coding: utf-8 -*-
"""本地规则校验（免费，两种预标注模式共用）：
空标注 / 坐标越界 / 宽高为 0 / 顶点不足 / 自相交 / 非法 class id / 类别已删 /
面积过小 / 完全重复。可被导出前硬校验复用。"""


def _seg_intersect(p1, p2, p3, p4) -> bool:
    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    d1, d2 = cross(p3, p4, p1), cross(p3, p4, p2)
    d3, d4 = cross(p1, p2, p3), cross(p1, p2, p4)
    if ((d1 > 0 > d2) or (d1 < 0 < d2)) and ((d3 > 0 > d4) or (d3 < 0 < d4)):
        return True
    return False


def polygon_self_intersects(pts: list) -> bool:
    """非相邻边相交检测（相邻边共享顶点视为合法接触）。"""
    n = len(pts)
    if n < 4:
        return False
    for i in range(n):
        a1, a2 = pts[i], pts[(i + 1) % n]
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            b1, b2 = pts[j], pts[(j + 1) % n]
            if _seg_intersect(a1, a2, b1, b2):
                return True
    return False


def validate_annotations(annotations: list, classes: list, width: int, height: int,
                         cfg: dict = None) -> list:
    """返回该图的 issue 列表：{annotation_id, severity(error/warn), type, message}。"""
    cfg = cfg or {}
    min_area = float(cfg.get("min_area", 16))
    valid_ids = {c["id"] for c in classes}
    issues = []
    if not annotations:
        return []
    seen = set()
    for a in annotations:
        aid = a.get("id", "?")
        cid = a.get("class_id")
        if not isinstance(cid, int) or cid < 0:
            issues.append({"annotation_id": aid, "severity": "error", "type": "invalid_class",
                           "message": "class id 非法"})
        elif cid not in valid_ids:
            issues.append({"annotation_id": aid, "severity": "error", "type": "deleted_class",
                           "message": "类别已被删除，标注失效"})
        t = a.get("type")
        data = a.get("data") or {}
        if t == "bbox" or t == "rect":
            b = data.get("bbox") or {}
            x, y = float(b.get("x", 0)), float(b.get("y", 0))
            w, h = float(b.get("w", 0)), float(b.get("h", 0))
            if w <= 0 or h <= 0:
                issues.append({"annotation_id": aid, "severity": "error", "type": "zero_size",
                               "message": "矩形宽或高为 0"})
            if x < 0 or y < 0 or x + w > width + 0.5 or y + h > height + 0.5:
                issues.append({"annotation_id": aid, "severity": "error", "type": "out_of_bounds",
                               "message": f"矩形越界（图像 {width}×{height}）"})
            if w * h < min_area:
                issues.append({"annotation_id": aid, "severity": "warn", "type": "too_small",
                               "message": f"面积过小（{w * h:.0f}px² < {min_area:.0f}）"})
            key = ("bbox", cid, round(x, 1), round(y, 1), round(w, 1), round(h, 1))
        elif t == "polygon":
            pts = data.get("polygon") or []
            if len(pts) < 3:
                issues.append({"annotation_id": aid, "severity": "error", "type": "few_vertices",
                               "message": f"多边形顶点不足（{len(pts)}<3）"})
            else:
                if any(p[0] < 0 or p[1] < 0 or p[0] > width + 0.5 or p[1] > height + 0.5 for p in pts):
                    issues.append({"annotation_id": aid, "severity": "error", "type": "out_of_bounds",
                                   "message": f"多边形存在越界顶点（图像 {width}×{height}）"})
                if polygon_self_intersects([(float(p[0]), float(p[1])) for p in pts]):
                    # 只算警告：YOLO 系训练是把多边形栅格化成掩码（fillPoly），自相交不会失败，
                    # 只是形状可能不理想。真实数据集里很常见（实测 120 张公开数据有 96 处），
                    # 定成 error 会把本来能训练的数据集直接卡住不能导出。
                    issues.append({"annotation_id": aid, "severity": "warn", "type": "self_intersect",
                                   "message": "多边形自相交（可栅格化，不影响训练，但形状可能不准）"})
            key = ("poly", cid, tuple(sorted((round(float(p[0]), 1), round(float(p[1]), 1))
                                             for p in pts)))
        elif t == "ellipse":
            # 椭圆与其外接矩形同构：data.bbox 即外接框
            b = data.get("bbox") or {}
            x, y = float(b.get("x", 0)), float(b.get("y", 0))
            w, h = float(b.get("w", 0)), float(b.get("h", 0))
            if w <= 0 or h <= 0:
                issues.append({"annotation_id": aid, "severity": "error", "type": "zero_size",
                               "message": "椭圆宽或高为 0"})
            if x < 0 or y < 0 or x + w > width + 0.5 or y + h > height + 0.5:
                issues.append({"annotation_id": aid, "severity": "error", "type": "out_of_bounds",
                               "message": f"椭圆越界（图像 {width}×{height}）"})
            if w * h < min_area:
                issues.append({"annotation_id": aid, "severity": "warn", "type": "too_small",
                               "message": f"面积过小（{w * h:.0f}px² < {min_area:.0f}）"})
            key = ("ellipse", cid, round(x, 1), round(y, 1), round(w, 1), round(h, 1))
        elif t == "mask":
            md = data.get("mask") or {}
            b = data.get("bbox") or {}
            area = float(data.get("area") or 0)
            mw, mh = int(md.get("w") or 0), int(md.get("h") or 0)
            if not md.get("rle") or mw <= 0 or mh <= 0:
                issues.append({"annotation_id": aid, "severity": "error", "type": "bad_mask",
                               "message": "掩码数据缺失或尺寸非法"})
            else:
                # 掩码按图像尺寸存，天然不越界；主要防「图换过 / 尺寸对不上」的陈旧数据
                if abs(mw - width) > 0.5 or abs(mh - height) > 0.5:
                    issues.append({"annotation_id": aid, "severity": "error", "type": "mask_size",
                                   "message": f"掩码尺寸 {mw}×{mh} 与图像 {width}×{height} 不一致"})
                if area <= 0:
                    issues.append({"annotation_id": aid, "severity": "warn", "type": "empty_mask",
                                   "message": "掩码为空（没有任何像素）"})
                elif area < min_area:
                    issues.append({"annotation_id": aid, "severity": "warn", "type": "too_small",
                                   "message": f"面积过小（{area:.0f}px² < {min_area:.0f}）"})
            key = ("mask", cid, round(float(b.get("x", 0)), 1), round(float(b.get("y", 0)), 1),
                   round(float(b.get("w", 0)), 1), round(float(b.get("h", 0)), 1), area)
        else:
            issues.append({"annotation_id": aid, "severity": "error", "type": "bad_type",
                           "message": f"未知标注类型 {t}"})
            key = None
        if key is not None:
            if key in seen:
                issues.append({"annotation_id": aid, "severity": "warn", "type": "duplicate",
                               "message": "存在完全相同的重复标注"})
            seen.add(key)
    return issues


def validate_image_empty(image: dict, annotations: list) -> list:
    if not annotations:
        return [{"annotation_id": None, "severity": "warn", "type": "empty",
                 "message": "图片尚无任何标注"}]
    return []


# ---------- 重复标注去重（同一目标被标/被检出多次） ----------
# 判据：同类 且（IoU ≥ 0.45 或 小框 ≥90% 落在大框内且面积比 ≥2）。
# 阈值比模型自带 NMS（默认 0.7）严：实测同一只虫在 conf 0.25 下会被打出
# 0.95/0.92/0.79/0.50/0.34… 一串框，小的全在大框内部，0.7 的 NMS 一个都压不掉。
# 只靠 IoU 也不够：小框整体落在大框里时 IoU 接近 0（并集被大框主导），必须补包含度。
DEDUPE_IOU = 0.45
DEDUPE_CONTAIN = 0.90
DEDUPE_AREA_RATIO = 2.0


def ann_bbox(a: dict):
    """取标注外接框；mask / polygon 统一折成 bbox 参与重叠判断。"""
    d = (a or {}).get("data") or {}
    b = d.get("bbox")
    if isinstance(b, dict) and all(k in b for k in ("x", "y", "w", "h")):
        try:
            return {k: float(b[k]) for k in ("x", "y", "w", "h")}
        except (TypeError, ValueError):
            return None
    poly = d.get("polygon")
    if isinstance(poly, list) and poly:
        xs, ys = [], []
        for p in poly:
            if isinstance(p, (list, tuple)) and len(p) >= 2:
                try:
                    xs.append(float(p[0])); ys.append(float(p[1]))
                except (TypeError, ValueError):
                    continue
        if xs and ys:
            return {"x": min(xs), "y": min(ys),
                    "w": max(xs) - min(xs), "h": max(ys) - min(ys)}
    return None


def overlap(a, b):
    """返回 (IoU, 小框被覆盖比例, 面积比)。"""
    if not a or not b:
        return 0.0, 0.0, 1.0
    ax2, ay2 = a["x"] + a["w"], a["y"] + a["h"]
    bx2, by2 = b["x"] + b["w"], b["y"] + b["h"]
    iw = max(0.0, min(ax2, bx2) - max(a["x"], b["x"]))
    ih = max(0.0, min(ay2, by2) - max(a["y"], b["y"]))
    inter = iw * ih
    aa = max(1e-6, a["w"] * a["h"])
    ab = max(1e-6, b["w"] * b["h"])
    ratio = max(aa, ab) / min(aa, ab)
    if inter <= 0:
        return 0.0, 0.0, ratio
    union = aa + ab - inter
    return (inter / union if union > 0 else 0.0, inter / min(aa, ab), ratio)


def _ann_conf(a):
    c = (a or {}).get("confidence")
    return float(c) if isinstance(c, (int, float)) else 1.0


def _dedupe_rank(a):
    """保留优先级：人工 > 模型；同来源先留外接框更大的，再比置信度。

    面积优先的原因：模型常给出「一个大框包住目标 + 若干小框标局部」，小框置信度
    往往更高。若按 conf 排序，小框先占位，随后会用「被包含」判据把大框反删掉，
    等于把目标整体丢了。人工标注始终压过模型，避免一次预标注顶掉用户手标的框。
    """
    box = ann_bbox(a)
    area = round(box["w"] * box["h"]) if box else -1
    return (0 if str((a or {}).get("source")) == "manual" else 1, -area, -_ann_conf(a))


def dedupe_annotations(annotations: list, iou_thr: float = None) -> tuple:
    """按「类别 + 几何重叠」去重，返回 (保留列表, 丢弃条数)。

    用于合并写入（预标注落库）和用户主动触发的「合并重复框」。
    不同类别即便完全嵌套也一律保留（门里嵌窗是正常标注）。
    """
    thr = DEDUPE_IOU if iou_thr is None else float(iou_thr)
    kept, dropped = [], 0
    for a in sorted([x for x in (annotations or []) if isinstance(x, dict)], key=_dedupe_rank):
        box = ann_bbox(a)
        if box is None:
            kept.append(a)
            continue
        dup = False
        for k in kept:
            if str(k.get("class_id")) != str(a.get("class_id")):
                continue
            iou, contain, ratio = overlap(box, ann_bbox(k))
            if iou >= thr or (contain >= DEDUPE_CONTAIN and ratio >= DEDUPE_AREA_RATIO):
                dup = True
                break
        if dup:
            dropped += 1
        else:
            kept.append(a)
    return kept, dropped
