# -*- coding: utf-8 -*-
"""导出器：YOLO 检测 / YOLO-Seg / VOC XML / COCO JSON(纯 Python RLE) / LabelMe JSON，
一键打包 ZIP（images/labels 按分组、data.yaml、classes.txt、export_meta.json）。"""
import hashlib
import json
import math
import os
import re
import time
import zipfile

from utils import fmt_size

import storage


_BAD_FN = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def _safe_export_name(orig: str, fallback: str, exts: tuple) -> str:
    """导出文件名只取 basename：上传时 filename 可能带 ../../，不能原样进 ZIP。"""
    name = os.path.basename(str(orig or "").replace("\\", "/"))
    name = _BAD_FN.sub("_", name).strip(" .")
    if not name:
        name = fallback
    if not name.lower().endswith(exts):
        name += ".jpg"
    return name


def _clean_class_name(name: str) -> str:
    """data.yaml/classes.txt 的单行类别名：折叠空白，避免换行破坏行号/结构。"""
    return " ".join(str(name or "").split()) or "未命名类别"


# ---------- 纯 Python COCO RLE（列主序游程，无 pycocotools 依赖） ----------

def polygon_to_mask(pts: list, w: int, h: int):
    from PIL import Image, ImageDraw
    img = Image.new("L", (w, h), 0)
    ImageDraw.Draw(img).polygon([(float(p[0]), float(p[1])) for p in pts], fill=1)
    return img


def rle_encode_column_major(mask_img) -> dict:
    """COCO uncompressed RLE：counts 为列主序交替游程长度，首游程为 0 的个数。
    用 numpy 向量化，避免逐像素 Python 循环。"""
    import numpy as np
    w, h = mask_img.size
    arr = np.asarray(mask_img, dtype=np.uint8).flatten(order="F")
    change = np.flatnonzero(arr[1:] != arr[:-1]) + 1
    starts = np.concatenate(([0], change))
    lengths = np.diff(np.concatenate((starts, [arr.size])))
    counts = [int(v) for v in lengths]
    if int(arr[0]) == 1:
        counts = [0] + counts
    return {"counts": counts, "size": [h, w]}


def simplify_polygon(pts: list, tol: float = 0.5) -> list:
    """Douglas-Peucker 去退化点（无 cv2 时的兜底；YOLO 推理路径有 cv2 时已提前简化）。"""
    if len(pts) < 4:
        return pts

    def perp_dist(p, a, b):
        ax, ay = a
        bx, by = b
        px_, py_ = p
        dx, dy = bx - ax, by - ay
        if dx == dy == 0:
            return math.hypot(px_ - ax, py_ - ay)
        t = ((px_ - ax) * dx + (py_ - ay) * dy) / (dx * dx + dy * dy)
        t = max(0.0, min(1.0, t))
        return math.hypot(px_ - (ax + t * dx), py_ - (ay + t * dy))

    def dp(points):
        if len(points) < 3:
            return points
        a, b = points[0], points[-1]
        idx, dmax = -1, 0.0
        for i in range(1, len(points) - 1):
            d = perp_dist(points[i], a, b)
            if d > dmax:
                dmax, idx = d, i
        if dmax > tol:
            left = dp(points[:idx + 1])
            right = dp(points[idx:])
            return left[:-1] + right
        return [a, b]

    out = dp([(float(p[0]), float(p[1])) for p in pts])
    dedup = [out[0]]
    for p in out[1:]:
        if p != dedup[-1]:
            dedup.append(p)
    return [[round(p[0], 2), round(p[1], 2)] for p in dedup]


# ---------- 几何辅助 ----------

def ellipse_to_polygon(bbox: dict, n: int = 24) -> list:
    """把椭圆外接框离散为多边形点（用于 seg/coco/labelme）。"""
    cx = bbox["x"] + bbox["w"] / 2.0
    cy = bbox["y"] + bbox["h"] / 2.0
    rx = max(bbox["w"] / 2.0, 0.5)
    ry = max(bbox["h"] / 2.0, 0.5)
    pts = []
    for i in range(n):
        t = 2 * math.pi * i / n
        pts.append([round(cx + rx * math.cos(t), 2), round(cy + ry * math.sin(t), 2)])
    return pts


def ann_polygon(a: dict) -> list:
    """取标注的多边形点；ellipse 走外接框离散化；bbox 走矩形四角。"""
    t = a.get("type")
    data = a.get("data") or {}
    if t == "polygon":
        return [[float(p[0]), float(p[1])] for p in (data.get("polygon") or [])]
    if t == "ellipse":
        return ellipse_to_polygon(data.get("bbox") or {})
    if t == "bbox":
        b = data.get("bbox") or {}
        x, y, w, h = b["x"], b["y"], b["w"], b["h"]
        return [[float(x), float(y)], [float(x + w), float(y)],
                [float(x + w), float(y + h)], [float(x), float(y + h)]]
    if t == "mask":
        # 掩码是权威数据；非 COCO 格式需要矢量时取最大外轮廓（孔洞会丢失）
        m = data.get("mask") or {}
        try:
            import maskops
            return maskops.polygon_from_b64(m.get("rle"), int(m.get("h") or 0),
                                            int(m.get("w") or 0))
        except Exception:
            return []
    return []


def ann_bbox(a: dict):
    """取标注的外接框（bbox/ellipse 直接取；polygon 取包围盒）。"""
    t = a.get("type")
    data = a.get("data") or {}
    if t in ("bbox", "ellipse"):
        b = data.get("bbox")
        if not b:
            return None
        return [float(b["x"]), float(b["y"]), float(b["w"]), float(b["h"])]
    if t == "mask":
        b = data.get("bbox") or {}
        if b and b.get("w"):
            return [float(b["x"]), float(b["y"]), float(b["w"]), float(b["h"])]
        m = data.get("mask") or {}
        try:
            import maskops
            mask = maskops.mask_from_b64(m.get("rle"), int(m.get("h") or 0), int(m.get("w") or 0))
            return maskops.bbox_from_mask(mask)
        except Exception:
            return None
    if t == "polygon":
        pts = data.get("polygon") or []
        if not pts:
            return None
        return [float(v) for v in _poly_bbox([[float(p[0]), float(p[1])] for p in pts])]
    return None


# ---------- 各格式单图序列化 ----------

def to_yolo_det(annotations: list, w: int, h: int, id2idx: dict = None) -> str:
    """YOLO 检测。bbox 与 ellipse 都以外接框输出（ellipse 的类别语义保留）。"""
    lines = []
    for a in annotations:
        if a.get("type") not in ("bbox", "ellipse", "mask"):
            continue
        cid = a.get("class_id")
        if id2idx is not None:
            if cid not in id2idx:
                continue        # 类别已被删除：跳过，避免类别号错位
            cid = id2idx[cid]
        b = a["data"].get("bbox")
        if not b:
            bb = ann_bbox(a)
            if not bb:
                continue
            b = {"x": bb[0], "y": bb[1], "w": bb[2], "h": bb[3]}
        cx = (b["x"] + b["w"] / 2) / w
        cy = (b["y"] + b["h"] / 2) / h
        lines.append(f"{cid} {cx:.6f} {cy:.6f} {b['w'] / w:.6f} {b['h'] / h:.6f}")
    return "\n".join(lines) + ("\n" if lines else "")


def to_yolo_seg(annotations: list, w: int, h: int, id2idx: dict = None) -> str:
    """YOLO 分割。polygon 用原顶点；ellipse 离散为多边形；bbox 退化为矩形四角。"""
    lines = []
    for a in annotations:
        cid = a.get("class_id")
        if id2idx is not None:
            if cid not in id2idx:
                continue
            cid = id2idx[cid]
        pts = simplify_polygon(ann_polygon(a))
        if len(pts) < 3:
            continue
        coord = " ".join(f"{p[0] / w:.6f} {p[1] / h:.6f}" for p in pts)
        lines.append(f"{cid} {coord}")
    return "\n".join(lines) + ("\n" if lines else "")


def _attrs_flags(a: dict) -> dict:
    """标注属性 → LabelMe 的 flags（值统一成字符串，None 记为空串）。"""
    attrs = a.get("attrs") or {}
    if not isinstance(attrs, dict):
        return {}
    return {str(k): ("" if v is None else str(v)) for k, v in attrs.items() if str(k).strip()}


def to_labelme(image: dict, annotations: list, classes: list, group: str = "train") -> dict:
    id2name = {c["id"]: c["name"] for c in classes}
    shapes = []
    for a in annotations:
        label = id2name.get(a.get("class_id"))
        if label is None:
            continue        # 类别已删除：跳过，避免导出 unknown 标签
        t = a.get("type")
        if t == "bbox":
            b = a["data"]["bbox"]
            shapes.append({
                "label": label, "points": [[b["x"], b["y"]], [b["x"] + b["w"], b["y"] + b["h"]]],
                "group_id": None, "shape_type": "rectangle", "flags": _attrs_flags(a)})
        elif t == "ellipse":
            # LabelMe 没有 ellipse 类型；circle 又只接受圆心+边缘两点。
            # 椭圆按离散多边形输出才能保形，标成 circle 会丢语义
            shapes.append({
                "label": label,
                "points": [[float(p[0]), float(p[1])] for p in ellipse_to_polygon(a["data"]["bbox"])],
                "group_id": None, "shape_type": "polygon", "flags": _attrs_flags(a)})
        else:
            pts = ann_polygon(a)
            if len(pts) < 3:
                continue
            shapes.append({
                "label": label,
                "points": [[float(p[0]), float(p[1])] for p in pts],
                "group_id": None, "shape_type": "polygon", "flags": _attrs_flags(a)})
    return {
        "version": "5.2.1", "flags": {}, "shapes": shapes,
        # imagePath 必须指向实际导出目录 images/{train,val,test}/，
        # labelme JSON 位于 dataset/labelme/{g}/，故相对路径为 ../../images/{g}/
        "imagePath": "../../images/{}/{}".format(group, image["filename"]),
        "imageData": None,
        "imageHeight": image["height"], "imageWidth": image["width"],
    }


def to_voc_xml(image: dict, annotations: list, classes: list) -> str:
    from xml.sax.saxutils import escape
    id2name = {c["id"]: c["name"] for c in classes}
    objs = []
    for a in annotations:
        if a.get("type") not in ("bbox", "ellipse"):
            continue
        name = id2name.get(a.get("class_id"))
        if name is None:
            continue        # 类别已删除：跳过
        bb = ann_bbox(a)  # 容错取框：bbox/ellipse 直取，数据缺 bbox 时返回 None 而非 KeyError
        if not bb:
            continue
        x, y, w, h = bb
        objs.append(
            "    <object>\n"
            f"        <name>{escape(name)}</name>\n"
            "        <pose>Unspecified</pose><truncated>0</truncated><difficult>0</difficult>\n"
            "        <bndbox>\n"
            f"            <xmin>{round(x)}</xmin><ymin>{round(y)}</ymin>\n"
            f"            <xmax>{round(x + w)}</xmax><ymax>{round(y + h)}</ymax>\n"
            "        </bndbox>\n    </object>")
    return (
        '<annotation>\n'
        f"    <filename>{escape(image['filename'])}</filename>\n"
        "    <size>\n"
        f"        <width>{image['width']}</width><height>{image['height']}</height>\n"
        "        <depth>3</depth>\n    </size>\n"
        + "\n".join(objs) + "\n</annotation>\n")


# ---------- 导出主流程 ----------

def collect_images(pid: str, scope: dict) -> list:
    """scope: {mode: all|groups|tags|status, group_ids: [], tag_ids: [], status: manual|annotated, skip_empty: bool}"""
    rows = storage.list_images(pid, {}).get("images", [])
    if scope.get("mode") == "groups":
        gset = set(scope.get("group_ids", []))
        rows = [r for r in rows if r["group_id"] in gset]
    elif scope.get("mode") == "tags":
        tset = set(scope.get("tag_ids", []))
        conn = storage._db(pid)
        try:
            m = {}
            for r in conn.execute("SELECT image_id, tag_id FROM image_tags"):
                m.setdefault(r["image_id"], set()).add(r["tag_id"])
        finally:
            conn.close()
        rows = [r for r in rows if m.get(r["id"], set()) & tset]
    elif scope.get("mode") == "status":
        # MS-用户需求：只导出已标注的图片
        want = scope.get("status") or "manual"
        if want == "annotated":
            # 「有任意标注」：status 非 none（含 yolo/api 预标注）
            rows = [r for r in rows if r.get("status") and r["status"] != "none"]
        else:
            # 「已标注（人工/已复核）」：只导出人工确认过的
            rows = [r for r in rows if r.get("status") in ("manual", "reviewed")]
    # 通用：跳过未标注的空图（status 模式之外可选，避免导出空标注污染数据集）
    if scope.get("skip_empty"):
        rows = [r for r in rows if r.get("status") and r["status"] != "none"]
    return rows


def _poly_bbox(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return [min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)]


def _poly_area(pts):
    s = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2


def make_split_map(rows: list, split: dict = None) -> dict:
    """按比例把图片确定性地分到 train / val / test，返回 {image_id: group}。

    - split 为空 / mode=group：返回 {}，沿用图片已有的分组（历史行为）
    - mode=all：全部进 train
    - mode=ratio：按 val / test 比例切分

    用「sha1(seed + 图片id) 排序」而不是 random.shuffle：同一个 seed 每次导出都得到
    完全一样的划分，重跑导出不会让上一轮训到一半的数据集错位；换 seed 就换一种切法。
    """
    if not split:
        return {}
    mode = split.get("mode") or "group"
    if mode == "all":
        return {r["id"]: "train" for r in rows}
    if mode != "ratio":
        return {}

    def _ratio(key, default):
        try:
            v = float(split.get(key, default))
        except (TypeError, ValueError):
            return default
        return min(max(v, 0.0), 0.9)

    val, test = _ratio("val", 0.2), _ratio("test", 0.0)
    if val + test > 0.9:                      # 两者之和不能吃掉训练集
        scale = 0.9 / (val + test)
        val, test = val * scale, test * scale
    n = len(rows)
    seed = str(split.get("seed", 42))
    order = sorted(range(n), key=lambda i: hashlib.sha1(
        (seed + ":" + str(rows[i]["id"])).encode("utf-8")).hexdigest())
    n_test = int(round(n * test)) if test > 0 else 0
    n_val = int(round(n * val)) if val > 0 else 0
    # 小数据集兜底：要 val/test 就至少给 1 张，但不能把 train 挤成 0（YOLO 会直接报错）
    if test > 0 and n >= 3 and n_test == 0:
        n_test = 1
    if val > 0 and (n - n_test) >= 2 and n_val == 0:
        n_val = 1
    while n - n_val - n_test < 1 and (n_val > 0 or n_test > 0):
        if n_test >= n_val and n_test > 0:
            n_test -= 1
        else:
            n_val -= 1

    out = {}
    for rank, i in enumerate(order):
        g = "test" if rank < n_test else ("val" if rank < n_test + n_val else "train")
        out[rows[i]["id"]] = g
    return out


def build_zip(pid: str, out_path: str, formats: list, scope: dict,
              snapshot_id: str = "", progress=None, check_errors=None,
              split: dict = None) -> dict:
    """打包主函数。formats ⊆ {yolo, yolo_seg, voc, coco, labelme}。"""
    storage.proot(pid)      # 项目不存在直接抛错（取图走 storage.image_path，不再需要 root）
    classes = sorted(storage.get_classes(pid), key=lambda c: c["id"])
    rows = collect_images(pid, scope)
    if check_errors:
        check_errors()
    split_map = make_split_map(rows, split)     # 空 dict 表示沿用图片既有分组

    # 导出文件名：优先用原始文件名（数据集要能追溯回源图），重名时回退内部哈希名兜底。
    # 之前直接用内部哈希名，导出的数据集和原始照片对不上号，交接/审计都很麻烦。
    IMG_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".bmp")
    seen_names, export_names = {}, {}
    for img in rows:
        orig = _safe_export_name(img.get("orig_name"), img["filename"], IMG_EXTS)
        use = orig if orig.lower() not in seen_names else img["filename"]
        seen_names[use.lower()] = img["id"]
        export_names[img["id"]] = use

    meta = {
        "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "project": storage.get_project(pid).get("name"),
        "project_id": pid, "snapshot": snapshot_id,
        "formats": formats, "counts": {}, "class_stats": {},
        "groups": {}, "total_images": len(rows),
    }
    # 「编号」页会把 orig_name 改成 001_原名.jpg，上传原名留在 src_name。
    # 这里落一份「导出名 → 原始文件名」映射，交接/回溯原图不必再查库。
    renamed = {export_names[i["id"]]: i["src_name"] for i in rows
               if i.get("src_name") and i["src_name"] != i.get("orig_name")}
    if renamed:
        meta["name_map"] = renamed
    # 类别 id → 连续索引。标注里存的是 class_id（可能因删除类别而出现空洞），
    # 而 YOLO 的类别号与 classes.txt / data.yaml 的行号必须严格一致，
    # 因此统一按「按 id 排序后的位置」重映射，绝不能用名字排序。
    classes = sorted(classes, key=lambda c: c["id"])
    id2idx = {c["id"]: i for i, c in enumerate(classes)}
    names = [c["name"] for c in classes]
    meta["class_map"] = {str(c["id"]): {"index": id2idx[c["id"]], "name": c["name"]}
                          for c in classes}
    coco = {"images": [], "annotations": [], "categories": [
        {"id": id2idx[c["id"]], "name": c["name"], "supercategory": "none"} for c in classes]}
    ann_id = 1

    # 先写临时文件、成功后原子替换：中途失败不会留下半截 ZIP 被误下载
    tmp_out = out_path + ".tmp"
    with zipfile.ZipFile(tmp_out, "w", zipfile.ZIP_DEFLATED) as zf:
        for idx, img in enumerate(rows):
            data = storage.get_annotations(pid, img["id"])
            anns = data.get("annotations", [])
            g = split_map.get(img["id"]) or (
                img["group_id"] if img["group_id"] in ("train", "val", "test") else "train")
            meta["groups"][g] = meta["groups"].get(g, 0) + 1
            # 标签文件名 stem 必须与图片文件名 stem 完全一致，
            # 否则 YOLO 训练按 stem 配对时全部匹配不上（导出了也用不了）。
            stem = os.path.splitext(export_names[img["id"]])[0]
            w, h = img["width"], img["height"]
            img_path = storage.image_path(pid, img)
            zf.write(img_path, f"dataset/images/{g}/{export_names[img['id']]}")
            if "yolo" in formats:
                zf.writestr(f"dataset/labels/{g}/{stem}.txt", to_yolo_det(anns, w, h, id2idx))
            if "yolo_seg" in formats:
                # 只导分割时标签必须落在 labels/：ultralytics 是按 images/→labels/ 的约定找标签的，
                # 放 labels_seg/ 会直接「no labels found」，导出的分割数据集根本训不了。
                # 同时选了检测+分割才分开目录（labels/ 放框、labels_seg/ 放多边形），避免互相覆盖。
                seg_dir = "labels_seg" if "yolo" in formats else "labels"
                zf.writestr(f"dataset/{seg_dir}/{g}/{stem}.txt", to_yolo_seg(anns, w, h, id2idx))
            if "voc" in formats:
                img_x = dict(img); img_x["filename"] = export_names[img["id"]]
                zf.writestr(f"dataset/voc/{g}/{stem}.xml", to_voc_xml(img_x, anns, classes))
            if "labelme" in formats:
                img_x = dict(img); img_x["filename"] = export_names[img["id"]]
                zf.writestr(f"dataset/labelme/{g}/{stem}.json",
                            json.dumps(to_labelme(img_x, anns, classes, g), ensure_ascii=False))
            for a in anns:
                key = str(a.get("class_id"))
                meta["class_stats"][key] = meta["class_stats"].get(key, 0) + 1
            if "coco" in formats:
                # file_name 相对 dataset/images/：分组前缀必须带上，
                # 否则多分组导出时 COCO 无法定位图片在哪个子目录
                coco["images"].append({"id": idx + 1, "file_name": f"{g}/{export_names[img['id']]}",
                                       "width": w, "height": h})
                for a in anns:
                    cid = id2idx.get(a.get("class_id"))
                    if cid is None:
                        continue    # 类别已被删除的标注：导出时跳过，不污染数据集
                    entry = {"id": ann_id, "image_id": idx + 1, "category_id": cid,
                             "iscrowd": 0, "area": 0, "bbox": [], "segmentation": []}
                    bb = ann_bbox(a)
                    if bb:
                        entry["bbox"] = [round(v, 2) for v in bb]
                        entry["area"] = round(bb[2] * bb[3], 2)
                    if a.get("type") == "bbox":
                        pass    # 检测框：segmentation 留空是 COCO 标准做法
                    elif a.get("type") == "mask":
                        # 掩码保真：直接输出 COCO 原生 RLE（孔洞/碎片不丢）
                        md = a.get("data") or {}
                        m = md.get("mask") or {}
                        try:
                            import maskops
                            counts = maskops.unpack_counts(m.get("rle"))
                            if counts:
                                entry["segmentation"] = {"size": [int(m.get("h") or h),
                                                                  int(m.get("w") or w)],
                                                         "counts": counts}
                                entry["area"] = round(float(md.get("area") or 0), 2) or \
                                    round(sum(counts[1::2]) if counts else 0, 2)
                        except Exception:
                            entry["segmentation"] = []
                    else:
                        pts = ann_polygon(a)
                        if pts:
                            mask = polygon_to_mask(pts, w, h)
                            # COCO 的 RLE segmentation 必须是对象而非 [对象]；
                            # 包一层列表会让标准解析器直接解析失败
                            rle = rle_encode_column_major(mask)
                            entry["segmentation"] = rle
                            # area 用掩码真实像素数（counts 奇数位即 1 的游程），比多边形面积精确
                            entry["area"] = round(float(sum(rle["counts"][1::2])), 2)
                            if not entry["bbox"]:
                                entry["bbox"] = [round(v, 2) for v in _poly_bbox(pts)]
                    coco["annotations"].append(entry)
                    ann_id += 1
            if progress:
                progress(idx + 1, len(rows))

        # JSON 字符串是合法 YAML 双引号标量：类别名里的引号/换行/反斜杠都不会破坏结构。
        safe_names = [_clean_class_name(n) for n in names]
        quoted = ", ".join(json.dumps(n, ensure_ascii=False) for n in safe_names)
        groups = meta["groups"]
        # val / test 目录为空时不要写进 data.yaml：指向空目录会让 YOLO 训练直接报错，
        # 不如省掉这一行，并在 yaml 里留一句可读的说明
        yaml = "# AutoLabel 导出 data.yaml\npath: .\ntrain: images/train\n"
        if groups.get("val"):
            yaml += "val: images/val\n"
        else:
            yaml += "# val 为空：训练前请改用「导出 → 数据切分 → 按比例随机切分」，或手动把图片分组到 val\n"
        if groups.get("test"):
            yaml += "test: images/test\n"
        yaml += f"nc: {len(names)}\nnames: [{quoted}]\n"
        if split:
            meta["split"] = {"mode": split.get("mode", "group"),
                             "val": split.get("val"), "test": split.get("test"),
                             "seed": split.get("seed"), "counts": groups}
        # 哈希名 → 原始名的映射：拿到数据集的人能追溯每张图对应哪张源图
        meta["file_map"] = {img["id"]: {"orig": img.get("orig_name") or "",
                                        "exported": export_names[img["id"]],
                                        "group": split_map.get(img["id"]) or
                                                 (img["group_id"] if img["group_id"] in ("train", "val", "test") else "train")}
                            for img in rows}
        if "coco" in formats:
            zf.writestr("dataset/coco/annotations.json", json.dumps(coco, ensure_ascii=False))
        zf.writestr("dataset/data.yaml", yaml)
        zf.writestr("dataset/classes.txt", "\n".join(safe_names) + "\n")
        zf.writestr("dataset/export_meta.json", json.dumps(meta, ensure_ascii=False, indent=1))

    import fsops
    fsops.replace(tmp_out, out_path)   # 成功后原子替换，避免半截 ZIP 被下载
    meta["zip_size"] = fmt_size(os.path.getsize(out_path))
    return meta
