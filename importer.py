# -*- coding: utf-8 -*-
"""外部标注导入：YOLO / YOLO-Seg / LabelMe / COCO / VOC。

设计约束：
- 预扫描只读，不写任何标注；
- 坐标统一转原图像素；外部记录尺寸与图片实际尺寸不一致时按比例换算并记警告；
- 人工标注（source='human' 或 confirmed=1）默认跳过，replace 模式需显式二次确认；
- 导入标注 source='import'、confirmed=0，类别未映射则跳过并计数；
- 单文件解析失败只跳过该文件，整批继续；每个图片写入走 storage.save_annotations（原子替换）。
"""
import contextlib
import difflib
import json
import os
import time
import uuid
import xml.etree.ElementTree as ET

import storage

FORMATS = ("yolo", "yolo_seg", "labelme", "coco", "voc")
MAX_POLY = 200


class ImportError_(ValueError):
    pass


def _read_text(path: str) -> str:
    for enc in ("utf-8-sig", "gbk", "utf-8"):
        try:
            with open(path, "r", encoding=enc) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def _iter_files(source: str, exts: tuple) -> list:
    if os.path.isfile(source):
        return [source] if source.lower().endswith(exts) else []
    out = []
    for dirpath, _dirs, files in os.walk(source):
        for fn in files:
            if fn.lower().endswith(exts):
                out.append(os.path.join(dirpath, fn))
    return sorted(out)


def _image_index(pid: str) -> tuple:
    """返回 ({orig_name_lower: image}, {stem_lower: image})。

    同时登记 src_name（上传原名）：项目做过编号后 orig_name 变成 001_原名.jpg，
    而外部标签文件仍按原名命名，只认 orig_name 会全部匹配不上。"""
    by_name, by_stem = {}, {}
    for iid in storage.all_image_ids(pid):
        img = storage.get_image(pid, iid)
        if not img:
            continue
        for raw in (img.get("src_name"), img.get("orig_name")):
            # src_name 可能是带目录的相对路径（选文件夹上传），查找端只按文件名，
            # 这里必须同样归一化到 basename，否则带路径的名字永远匹配不上。
            name = os.path.basename((raw or "").replace("\\", "/")).lower()
            if not name:
                continue
            by_name.setdefault(name, img)
            by_stem.setdefault(os.path.splitext(name)[0], img)
    return by_name, by_stem


def _lookup(name: str, by_name: dict, by_stem: dict):
    if not name:
        return None
    base = os.path.basename(name.replace("\\", "/")).lower()
    stem = os.path.splitext(base)[0]
    return by_name.get(base) or by_stem.get(stem)


def _project_classes(pid: str) -> tuple:
    classes = storage.get_classes(pid)
    name2id = {str(c.get("name", "")).strip(): c["id"] for c in classes}
    id2name = {c["id"]: str(c.get("name", "")) for c in classes}
    return classes, name2id, id2name


def _resolve_class(value, name2id: dict, id2name: dict):
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text in name2id:
        return name2id[text]
    low = {k.lower(): v for k, v in name2id.items()}
    if text.lower() in low:
        return low[text.lower()]
    if text.isdigit() and int(text) in id2name:
        return int(text)
    return None


def _suggest(name: str, names: list) -> str:
    if not name:
        return ""
    low = {n.lower(): n for n in names}
    if name.lower() in low:
        return low[name.lower()]
    for n in names:
        if name.lower() in n.lower() or n.lower() in name.lower():
            return n
    hit = difflib.get_close_matches(name, names, n=1, cutoff=0.45)
    return hit[0] if hit else ""


def _scale_points(points, sx, sy):
    return [[p[0] * sx, p[1] * sy] for p in points]


def _clamp_bbox(x, y, w, h, W, H):
    x = max(0.0, min(float(x), W))
    y = max(0.0, min(float(y), H))
    w = max(0.1, min(float(w), W - x))
    h = max(0.1, min(float(h), H - y))
    return round(x, 1), round(y, 1), round(w, 1), round(h, 1)


def _clamp_polygon(points, W, H) -> list:
    out = []
    for p in points:
        x = max(0.0, min(float(p[0]), W))
        y = max(0.0, min(float(p[1]), H))
        pt = [round(x, 1), round(y, 1)]
        if not out or out[-1] != pt:
            out.append(pt)
    if len(out) > 2 and out[0] == out[-1]:
        out.pop()
    if len(out) > MAX_POLY:
        # 拟合失败（含 cv2 缺失）时退回等距取点，保证导入不因简化失败而中断
        with contextlib.suppress(Exception):
            import cv2
            import numpy as np
            arr = np.array(out, dtype=np.int32).reshape((-1, 1, 2))
            peri = max(1.0, cv2.arcLength(arr, True))
            for eps in (0.002, 0.004, 0.008, 0.016):
                approx = cv2.approxPolyDP(arr, eps * peri, True)
                pts = [[float(p[0][0]), float(p[0][1])] for p in approx]
                if 3 <= len(pts) <= MAX_POLY:
                    return pts
        step = len(out) // MAX_POLY + 1
        out = out[::step][:MAX_POLY]
    return out


# ---------------- 各格式解析 ----------------
def _parse_yolo(path, by_name, by_stem, seg=False):
    """返回 {file, image, objects, warnings} 或 None（未匹配）。"""
    img = _lookup(os.path.basename(path), by_name, by_stem)
    objects, warnings = [], []
    if not img:
        return None
    W, H = float(img["width"]), float(img["height"])
    for ln, line in enumerate(_read_text(path).splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        try:
            cls = parts[0]
            nums = [float(x) for x in parts[1:]]
        except ValueError:
            warnings.append(f"第 {ln} 行不是数字，已跳过")
            continue
        if seg:
            if len(nums) < 6 or len(nums) % 2:
                warnings.append(f"第 {ln} 行多边形点数不足，已跳过")
                continue
            pts = [[nums[i] * W, nums[i + 1] * H] for i in range(0, len(nums), 2)]
            objects.append({"external_class": cls, "type": "polygon",
                            "data": {"polygon": _clamp_polygon(pts, W, H)}})
        else:
            if len(nums) < 4:
                warnings.append(f"第 {ln} 行字段不足，已跳过")
                continue
            cx, cy, bw, bh = nums[:4]
            x = (cx - bw / 2) * W
            y = (cy - bh / 2) * H
            box = _clamp_bbox(x, y, bw * W, bh * H, W, H)
            objects.append({"external_class": cls, "type": "bbox",
                            "data": {"bbox": {"x": box[0], "y": box[1], "w": box[2], "h": box[3]}}})
    return {"file": path, "image": img, "objects": objects, "warnings": warnings}


def _parse_labelme(path, by_name, by_stem):
    try:
        obj = json.loads(_read_text(path))
    except (ValueError, OSError) as e:
        return {"file": path, "image": None, "objects": [], "warnings": [f"JSON 解析失败：{e}"]}
    key = obj.get("imagePath") or os.path.basename(path)
    img = _lookup(key, by_name, by_stem)
    if not img:
        return None
    W, H = float(img["width"]), float(img["height"])
    sw = float(obj.get("imageWidth") or W) or W
    sh = float(obj.get("imageHeight") or H) or H
    sx, sy = W / sw, H / sh
    warnings = []
    if abs(sx - 1) > 1e-3 or abs(sy - 1) > 1e-3:
        warnings.append(f"标注尺寸 {sw:g}x{sh:g} 与图片 {W:g}x{H:g} 不一致，已按比例换算")
    objects = []
    for shape in obj.get("shapes") or []:
        label = str(shape.get("label", "")).strip()
        pts = shape.get("points") or []
        st = shape.get("shape_type") or "polygon"
        if not label or len(pts) < 2:
            continue
        # LabelMe 的 flags 是「键→值」自由属性，正好对应标注属性字段
        flags = shape.get("flags") or {}
        attrs = ({str(k): str(v) for k, v in flags.items() if str(k).strip()}
                 if isinstance(flags, dict) else {})
        pts = _scale_points(pts, sx, sy)
        if st in ("rectangle", "ellipse", "circle") and len(pts) >= 2:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            box = _clamp_bbox(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys), W, H)
            objects.append({"external_class": label,
                            "type": "ellipse" if st in ("ellipse", "circle") else "bbox",
                            "data": {"bbox": {"x": box[0], "y": box[1], "w": box[2], "h": box[3]}},
                            "attrs": attrs})
        elif st == "polygon" and len(pts) >= 3:
            poly = _clamp_polygon(pts, W, H)
            if len(poly) >= 3:
                objects.append({"external_class": label, "type": "polygon",
                                "data": {"polygon": poly}, "attrs": attrs})
    return {"file": path, "image": img, "objects": objects, "warnings": warnings}


def _parse_coco(path, by_name, by_stem):
    try:
        obj = json.loads(_read_text(path))
    except (ValueError, OSError) as e:
        return [{"file": path, "image": None, "objects": [], "warnings": [f"COCO 解析失败：{e}"]}]
    cats = {c.get("id"): str(c.get("name", "")) for c in obj.get("categories") or []}
    images = {}
    out = []
    for im in obj.get("images") or []:
        img = _lookup(im.get("file_name") or "", by_name, by_stem)
        if img:
            images[im.get("id")] = (img, im)
    grouped = {}
    for ann in obj.get("annotations") or []:
        pair = images.get(ann.get("image_id"))
        if not pair:
            continue
        img, meta = pair
        grouped.setdefault(ann.get("image_id"), []).append(ann)
    for iid, (img, meta) in images.items():
        W, H = float(img["width"]), float(img["height"])
        sw = float(meta.get("width") or W) or W
        sh = float(meta.get("height") or H) or H
        sx, sy = W / sw, H / sh
        warnings = []
        if abs(sx - 1) > 1e-3 or abs(sy - 1) > 1e-3:
            warnings.append(f"COCO 尺寸 {sw:g}x{sh:g} 与图片 {W:g}x{H:g} 不一致，已按比例换算")
        objects = []
        for ann in grouped.get(iid, []):
            label = cats.get(ann.get("category_id"), "")
            if not label:
                continue
            seg = ann.get("segmentation")
            if isinstance(seg, dict):
                # 像素级分割（COCO RLE）：直接落成掩码类型，孔洞与碎片不丢
                import maskops
                size = seg.get("size") or [sh, sw]
                try:
                    mask = maskops.rle_decode(seg.get("counts"), int(size[0]), int(size[1]))
                except Exception as e:
                    mask = None
                    warnings.append(f"RLE 解码失败，已跳过该实例：{e}")
                if mask is not None and mask.any():
                    mask = maskops.resize_mask(mask, int(round(W)), int(round(H)))
                    bb = maskops.bbox_from_mask(mask)
                    area = maskops.mask_area(mask)
                    if bb:
                        box = _clamp_bbox(bb[0], bb[1], bb[2], bb[3], W, H)
                        objects.append({
                            "external_class": label, "type": "mask",
                            "data": {
                                "mask": {"w": int(round(W)), "h": int(round(H)),
                                         "rle": maskops.pack_counts(maskops.rle_encode(mask))},
                                "bbox": {"x": box[0], "y": box[1], "w": box[2], "h": box[3]},
                                "area": area,
                            },
                        })
                        continue
                    warnings.append("RLE 轮廓为空，已跳过该实例")
            if isinstance(seg, list) and seg and isinstance(seg[0], list) and len(seg[0]) >= 6:
                pts = [[seg[0][i] * sx, seg[0][i + 1] * sy] for i in range(0, len(seg[0]) - 1, 2)]
                poly = _clamp_polygon(pts, W, H)
                if len(poly) >= 3:
                    if len(seg) > 1:
                        warnings.append(f"{label}：分割含 {len(seg) - 1} 个内环（孔洞），"
                                        "多边形模型只保留外轮廓，孔洞已填平")
                    objects.append({"external_class": label, "type": "polygon",
                                    "data": {"polygon": poly}})
                    continue
            bbox = ann.get("bbox")
            if isinstance(bbox, list) and len(bbox) == 4:
                x, y, w, h = [float(v) for v in bbox]
                box = _clamp_bbox(x * sx, y * sy, w * sx, h * sy, W, H)
                objects.append({"external_class": label, "type": "bbox",
                                "data": {"bbox": {"x": box[0], "y": box[1], "w": box[2], "h": box[3]}}})
        out.append({"file": f"{path}#{iid}", "image": img, "objects": objects, "warnings": warnings})
    return out


def _parse_voc(path, by_name, by_stem):
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as e:
        return {"file": path, "image": None, "objects": [], "warnings": [f"XML 解析失败：{e}"]}
    filename = root.findtext("filename") or os.path.basename(path)
    img = _lookup(filename, by_name, by_stem)
    if not img:
        return None
    W, H = float(img["width"]), float(img["height"])
    sw = float(root.findtext("size/width") or W) or W
    sh = float(root.findtext("size/height") or H) or H
    sx, sy = W / sw, H / sh
    warnings = []
    if abs(sx - 1) > 1e-3 or abs(sy - 1) > 1e-3:
        warnings.append(f"VOC 尺寸 {sw:g}x{sh:g} 与图片 {W:g}x{H:g} 不一致，已按比例换算")
    objects = []
    for ob in root.findall("object"):
        label = (ob.findtext("name") or "").strip()
        box = ob.find("bndbox")
        if not label or box is None:
            continue
        try:
            x1 = float(box.findtext("xmin")); y1 = float(box.findtext("ymin"))
            x2 = float(box.findtext("xmax")); y2 = float(box.findtext("ymax"))
        except (TypeError, ValueError):
            continue
        b = _clamp_bbox(x1 * sx, y1 * sy, (x2 - x1) * sx, (y2 - y1) * sy, W, H)
        objects.append({"external_class": label, "type": "bbox",
                        "data": {"bbox": {"x": b[0], "y": b[1], "w": b[2], "h": b[3]}}})
    return {"file": path, "image": img, "objects": objects, "warnings": warnings}


def _parse_all(pid, fmt, source):
    if fmt not in FORMATS:
        raise ImportError_("不支持的格式：%s" % fmt)
    if not source or not os.path.exists(source):
        raise ImportError_("路径不存在：%s" % source)
    by_name, by_stem = _image_index(pid)
    exts = {
        "yolo": (".txt",), "yolo_seg": (".txt",),
        "labelme": (".json",), "coco": (".json",), "voc": (".xml",),
    }[fmt]
    files = _iter_files(source, exts)
    if fmt == "coco" and os.path.isdir(source):
        # 目录里可能有多个 json，只保留含 images/annotations 的
        files = [f for f in files if _looks_like_coco(f)]
    parsed = []
    for f in files:
        try:
            if fmt in ("yolo", "yolo_seg"):
                r = _parse_yolo(f, by_name, by_stem, seg=(fmt == "yolo_seg"))
                if r:
                    parsed.append(r)
            elif fmt == "labelme":
                r = _parse_labelme(f, by_name, by_stem)
                if r:
                    parsed.append(r)
            elif fmt == "coco":
                parsed.extend(_parse_coco(f, by_name, by_stem))
            else:
                r = _parse_voc(f, by_name, by_stem)
                if r:
                    parsed.append(r)
        except Exception as e:  # 单文件失败只跳过
            parsed.append({"file": f, "image": None, "objects": [],
                           "warnings": [f"解析异常：{e}"]})
    return parsed, len(files)


def _looks_like_coco(path):
    try:
        obj = json.loads(_read_text(path))
        return isinstance(obj, dict) and "images" in obj and "annotations" in obj
    except Exception:
        return False


def preview(pid, fmt, source, class_map=None) -> dict:
    class_map = class_map or {}
    classes, name2id, id2name = _project_classes(pid)
    names = list(name2id.keys())
    parsed, total_files = _parse_all(pid, fmt, source)
    matched = [p for p in parsed if p.get("image")]
    unmatched = total_files - len(matched)
    detected = set()
    for p in matched:
        for o in p["objects"]:
            detected.add(str(o["external_class"]))
    suggestion = {c: _suggest(c, names) for c in sorted(detected)}
    mapped_ids = {}
    for ext, val in (class_map or {}).items():
        cid = _resolve_class(val, name2id, id2name)
        if cid is not None:
            mapped_ids[str(ext)] = cid
    conflicts, preview_rows = [], []
    images_matched = set()
    would_add_total = would_skip_total = 0
    for p in matched:
        img = p["image"]
        images_matched.add(img["id"])
        existing = storage.get_annotations(pid, img["id"]).get("annotations", [])
        human = [a for a in existing if a.get("source") == "human" or a.get("confirmed")]
        if human:
            conflicts.append({"image": img.get("orig_name"), "reason": "已有 confirmed/人工标注"})
        add = skip = 0
        for o in p["objects"]:
            if str(o["external_class"]) not in mapped_ids:
                skip += 1
            else:
                add += 1
        would_add_total += add
        would_skip_total += skip
        if len(preview_rows) < 50:
            preview_rows.append({"image": img.get("orig_name"), "would_add": add,
                                 "would_skip": skip, "warnings": p.get("warnings") or []})
    all_ids = set(storage.all_image_ids(pid))
    images_missing = len(all_ids - images_matched)
    return {
        "total_files": total_files,
        "matched": len(matched),
        "unmatched": unmatched,
        "images_matched": len(images_matched),
        "images_missing": images_missing,
        "detected_classes": sorted(detected),
        "class_map_suggestion": suggestion,
        "class_map_resolved": {k: id2name[v] for k, v in mapped_ids.items()},
        "conflicts": conflicts[:100],
        "preview": preview_rows,
        "would_add": would_add_total,
        "would_skip": would_skip_total,
        "classes": [{"id": c["id"], "name": c.get("name", "")} for c in classes],
    }


def _to_annotations(objects, mapped_ids, W, H):
    out, skipped = [], 0
    now = time.time()
    for o in objects:
        ext = str(o["external_class"])
        cid = mapped_ids.get(ext)
        if cid is None:
            skipped += 1
            continue
        ann = {
            "id": uuid.uuid4().hex,
            "class_id": cid, "type": o["type"], "data": o["data"],
            "source": "import", "confidence": None, "reviewed": False,
            "confirmed": 0, "locked": False, "created_at": now + len(out) * 0.001,
        }
        if o.get("attrs"):
            ann["attrs"] = dict(o["attrs"])
        out.append(ann)
    return out, skipped


def execute(pid, fmt, source, class_map, mode, task=None, confirm_replace=False) -> dict:
    if mode not in ("merge", "replace", "skip_existing"):
        raise ImportError_("mode 需为 merge / replace / skip_existing")
    if mode == "replace" and not confirm_replace:
        raise ImportError_("replace 模式需要二次确认（confirm_replace=true）")
    classes, name2id, id2name = _project_classes(pid)
    mapped_ids = {}
    for ext, val in (class_map or {}).items():
        cid = _resolve_class(val, name2id, id2name)
        if cid is not None:
            mapped_ids[str(ext)] = cid
    parsed, _total = _parse_all(pid, fmt, source)
    matched = [p for p in parsed if p.get("image")]
    if task is not None:
        task.total = len(matched)
    stats = {"images": 0, "added": 0, "skipped": 0, "failed": 0,
             "conflicts": 0, "warnings": [], "cancelled": False}
    for p in matched:
        if task is not None and task.should_stop():
            stats["cancelled"] = True
            break
        img = p["image"]
        try:
            d = storage.get_annotations(pid, img["id"])
            old = d.get("annotations", [])
            human = [a for a in old if a.get("source") == "human" or a.get("confirmed")]
            if mode == "skip_existing" and human:
                stats["conflicts"] += 1
                stats["skipped"] += len(p["objects"])
                continue
            new, skipped = _to_annotations(p["objects"], mapped_ids,
                                           float(img["width"]), float(img["height"]))
            if mode == "replace":
                # 保留锁定标注，其余替换；人工标注已被二次确认允许覆盖
                keep = [a for a in old if a.get("locked")]
                merged = keep + new
            else:
                merged = old + new
            if new:
                r = storage.save_annotations(pid, img["id"], merged, d.get("version"))
                if r.get("conflict"):
                    # 版本冲突＝本次导入实际没落盘，必须如实计入 failed，不能统计为已添加
                    stats["failed"] += 1
                    stats["warnings"].append("%s: 标注版本冲突（图片被其他窗口修改）" % img.get("orig_name"))
                else:
                    stats["images"] += 1
                    stats["added"] += len(new)
            stats["skipped"] += skipped
            if p.get("warnings"):
                stats["warnings"].extend("%s: %s" % (img.get("orig_name"), w)
                                         for w in p["warnings"][:3])
        except Exception as e:  # 单图失败继续
            stats["failed"] += 1
            stats["warnings"].append("%s: %s" % (img.get("orig_name"), e))
        if task is not None:
            task.step()
    return stats
