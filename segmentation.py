# -*- coding: utf-8 -*-
"""交互式分割服务（SAM2 → mobile_sam → FastSAM 三级降级）。

设计要点：
- 只做「点/框 → 掩码 → 多边形」，几何转换复用 inference.polygon_from_mask_cv；
- 模型进程内单例，首次调用才加载（首次 5–10 秒，之后复用）；
- 结果按「图片内容哈希 + 后端 + 点集 + 框」缓存到 DATA_ROOT/cache/sam/，默认 5 分钟；
- 无 GPU 自动 CPU，加载失败返回结构化错误（code/message/hint），不抛到前端 500。
"""
import contextlib
import hashlib
import json
import logging
import os
import threading
import time

import iojson
from inference import polygon_from_mask_cv
from utils import CACHE_ROOT, WEIGHTS_ROOT, load_json

log = logging.getLogger("autolabel.sam")

SAM_CACHE_DIR = os.path.join(CACHE_ROOT, "sam")
CACHE_TTL = 300.0
MAX_POLYGON_POINTS = 200

_lock = threading.Lock()
_loaded = {}          # backend_name -> 模型/预测器
_loaded_meta = {}     # backend_name -> {"at": ts, "load_ms": ms}


class SamError(RuntimeError):
    def __init__(self, code: str, message: str, hint: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


def _weight(name: str) -> str:
    return os.path.join(WEIGHTS_ROOT, name)


BACKEND_SPECS = [
    {
        "name": "sam2",
        "label": "SAM2（质量最好）",
        "weight": "sam2_hiera_tiny.pt",
        "install_hint": "pip install sam2 或运行 python download_weights.py sam2_hiera_tiny.pt",
    },
    {
        "name": "mobile_sam",
        "label": "MobileSAM（CPU 可跑）",
        "weight": "mobile_sam.pt",
        "install_hint": "pip install git+https://github.com/ChaoningZhang/MobileSAM.git "
                        "并下载 mobile_sam.pt 放入 weights/",
    },
    {
        "name": "fastsam",
        "label": "FastSAM（ultralytics 自带）",
        "weight": "FastSAM-s.pt",
        "install_hint": "python download_weights.py FastSAM-s.pt",
    },
]


def _importable(mod: str) -> bool:
    import importlib.util
    try:
        return importlib.util.find_spec(mod) is not None
    except (ImportError, ValueError):
        return False


def _pick_backend():
    """按优先级挑选可用后端：包已安装 + 权重存在。"""
    for spec in BACKEND_SPECS:
        w = _weight(spec["weight"])
        if not os.path.isfile(w):
            continue
        if spec["name"] == "sam2" and not _importable("sam2"):
            continue
        if spec["name"] == "mobile_sam" and not _importable("mobile_sam"):
            continue
        if spec["name"] == "fastsam" and not _importable("ultralytics"):
            continue
        return {**spec, "weights": w}
    return None


def device_info() -> dict:
    """当前推理设备（CUDA 时带显卡名与显存）。"""
    try:
        import torch
    except ImportError:
        return {"device": "cpu", "name": "CPU", "vram_total_mb": 0, "vram_free_mb": 0}
    if not torch.cuda.is_available():
        return {"device": "cpu", "name": "CPU", "vram_total_mb": 0, "vram_free_mb": 0}
    try:
        free, total = torch.cuda.mem_get_info()
        return {"device": "cuda", "name": torch.cuda.get_device_name(0),
                "vram_total_mb": int(total / 1048576),
                "vram_free_mb": int(free / 1048576),
                "capability": ".".join(str(x) for x in torch.cuda.get_device_capability(0))}
    except Exception:
        return {"device": "cuda", "name": "CUDA", "vram_total_mb": 0, "vram_free_mb": 0}


def status() -> dict:
    """给前端的就绪状态（不触发模型加载）。"""
    backend = _pick_backend()
    missing = []
    for spec in BACKEND_SPECS:
        w = _weight(spec["weight"])
        if os.path.isfile(w) and (spec["name"] == "fastsam" or _importable(spec["name"])):
            continue
        missing.append({**spec, "has_weights": os.path.isfile(w),
                        "has_package": _importable(spec["name"])
                        if spec["name"] != "fastsam" else _importable("ultralytics")})
    meta = _loaded_meta.get(backend["name"]) if backend else None
    dinfo = device_info()
    return {
        "available": backend is not None,
        "backend": backend["name"] if backend else "",
        "label": backend["label"] if backend else "",
        "weights": backend["weights"] if backend else "",
        "device": dinfo["device"],
        "device_name": dinfo["name"],
        "vram_total_mb": dinfo["vram_total_mb"],
        "vram_free_mb": dinfo["vram_free_mb"],
        "loaded": bool(backend and backend["name"] in _loaded),
        "load_ms": (meta or {}).get("load_ms"),
        "missing": missing,
        "hint": "" if backend else "未找到可用的分割后端。运行 python download_weights.py 下载权重",
    }


def preload() -> dict:
    """启动时异步预加载（设置项开关用）。"""
    backend = _pick_backend()
    if not backend:
        raise SamError("SAM_NOT_READY", "未找到可用的分割后端",
                       "python download_weights.py sam2_hiera_tiny.pt")
    _ensure_loaded(backend)
    return status()


def _ensure_loaded(backend: dict):
    name = backend["name"]
    with _lock:
        if name in _loaded:
            return _loaded[name]
        t0 = time.time()
        if name == "sam2":
            from sam2.build_sam import build_sam2
            from sam2.sam2_image_predictor import SAM2ImagePredictor
            import torch
            device = "cuda" if torch.cuda.is_available() else "cpu"
            model = build_sam2("configs/sam2/sam2_hiera_t.yaml", backend["weights"], device=device)
            obj = SAM2ImagePredictor(model)
        elif name == "mobile_sam":
            from mobile_sam import SamPredictor, sam_model_registry
            model = sam_model_registry["vit_t"](checkpoint=backend["weights"])
            model.eval()
            obj = SamPredictor(model)
        else:
            from ultralytics import FastSAM
            obj = FastSAM(backend["weights"])
        _loaded[name] = obj
        _loaded_meta[name] = {"at": time.time(), "load_ms": int((time.time() - t0) * 1000)}
        log.info("分割模型 %s 加载完成（%d ms）", name, _loaded_meta[name]["load_ms"])
        return obj


def _segments_intersect(a, b, c, d) -> bool:
    def cross(o, p, q):
        return (p[0] - o[0]) * (q[1] - o[1]) - (p[1] - o[1]) * (q[0] - o[0])
    d1, d2 = cross(c, d, a), cross(c, d, b)
    d3, d4 = cross(a, b, c), cross(a, b, d)
    if ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and \
       ((d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0)):
        return True
    return False


def _is_simple(pts: list) -> bool:
    """多边形是否无自相交（含相邻边共享端点的情况已跳过）。"""
    n = len(pts)
    if n < 4:
        return True
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            c, d = pts[j], pts[(j + 1) % n]
            if _segments_intersect(a, b, c, d):
                return False
    return True


def _sanitize_polygon(pts: list, width: int, height: int) -> list:
    """保证多边形可用于标注：顶点在图像内、点数 ≤200、无自相交。

    掩码轮廓本身是简单多边形；approxPolyDP 的强简化偶尔会切出自交，
    这里逐步减小简化精度重试，仍不行则退化为凸包（一定不自交）。
    """
    import cv2
    import numpy as np
    clean = []
    for p in pts:
        x = min(max(0, int(round(float(p[0])))), max(0, int(width) - 1))
        y = min(max(0, int(round(float(p[1])))), max(0, int(height) - 1))
        if not clean or clean[-1] != [x, y]:
            clean.append([x, y])
    if len(clean) > 2 and clean[0] == clean[-1]:
        clean.pop()
    if len(clean) < 3:
        return []
    arr = np.array(clean, dtype=np.int32).reshape((-1, 1, 2))
    peri = max(1.0, cv2.arcLength(arr, True))
    for eps in (0.001, 0.002, 0.004, 0.008):
        approx = cv2.approxPolyDP(arr, eps * peri, True)
        cand = [[int(p[0][0]), int(p[0][1])] for p in approx]
        if len(cand) >= 3 and len(cand) <= MAX_POLYGON_POINTS and _is_simple(cand):
            return cand
    # 退路：凸包（绝不子交，形状略保守）
    hull = cv2.convexHull(arr)
    cand = [[int(p[0][0]), int(p[0][1])] for p in hull]
    if len(cand) > MAX_POLYGON_POINTS:
        cand = _cap_points(cand)
    return cand if len(cand) >= 3 else []


def _cap_points(pts: list) -> list:
    """多边形点数上限 200：超出时逐步加大 approxPolyDP 精度。"""
    if len(pts) <= MAX_POLYGON_POINTS:
        return pts
    try:
        import cv2
        import numpy as np
        arr = np.array(pts, dtype=np.int32).reshape((-1, 1, 2))
        peri = cv2.arcLength(arr, True)
        eps = 0.002
        while eps < 0.2:
            approx = cv2.approxPolyDP(arr, eps * peri, True)
            if len(approx) <= MAX_POLYGON_POINTS:
                return [[int(p[0][0]), int(p[0][1])] for p in approx]
            eps *= 1.6
    except Exception as e:  # noqa: BLE001
        log.warning("多边形限点简化失败：%s", e)
    step = max(1, len(pts) // MAX_POLYGON_POINTS + 1)
    return pts[::step][:MAX_POLYGON_POINTS]


def _cache_key(h: str, backend: str, points: list, labels: list, box) -> str:
    payload = json.dumps({
        "v": 2, "h": h, "b": backend,
        "p": [[round(float(p[0]), 1), round(float(p[1]), 1)] for p in points],
        "l": [int(x) for x in labels],
        "box": [round(float(v), 1) for v in box] if box else None,
    }, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _cache_get(key: str):
    p = os.path.join(SAM_CACHE_DIR, key + ".json")
    if not os.path.isfile(p):
        return None
    if time.time() - os.path.getmtime(p) > CACHE_TTL:
        return None
    return load_json(p)


def _cache_put(key: str, data: dict) -> None:
    try:
        os.makedirs(SAM_CACHE_DIR, exist_ok=True)
        iojson.write_json(os.path.join(SAM_CACHE_DIR, key + ".json"), data)
    except OSError as e:
        log.warning("分割缓存写入失败：%s", e)


def _run_sam2(obj, image_path: str, points: list, labels: list, box):
    import numpy as np
    from PIL import Image
    img = np.array(Image.open(image_path).convert("RGB"))
    prev = getattr(obj, "_autolabel_last", None)
    if not prev or prev[0] != image_path:
        obj.set_image(img)
        obj._autolabel_last = (image_path,)
    kwargs = {"multimask_output": True}
    if points:
        kwargs["point_coords"] = np.array(points, dtype=np.float32)
        kwargs["point_labels"] = np.array(labels, dtype=np.int32)
    if box:
        kwargs["box"] = np.array(box, dtype=np.float32)
    masks, scores, _ = obj.predict(**kwargs)
    if masks is None or len(masks) == 0:
        return None, 0.0
    i = int(np.argmax(scores))
    return masks[i], float(scores[i])


def _run_mobile_sam(obj, image_path: str, points: list, labels: list, box):
    import numpy as np
    from PIL import Image
    img = np.array(Image.open(image_path).convert("RGB"))
    prev = getattr(obj, "_autolabel_last", None)
    if not prev or prev[0] != image_path:
        obj.set_image(img)
        obj._autolabel_last = (image_path,)
    kwargs = {"multimask_output": True}
    if points:
        kwargs["point_coords"] = np.array(points, dtype=np.float32)
        kwargs["point_labels"] = np.array(labels, dtype=np.int32)
    if box:
        kwargs["box"] = np.array(box, dtype=np.float32)
    masks, scores, _ = obj.predict(**kwargs)
    if masks is None or len(masks) == 0:
        return None, 0.0
    i = int(np.argmax(scores))
    return masks[i], float(scores[i])


def _run_fastsam(obj, image_path: str, points: list, labels: list, box):
    """FastSAM 用 everything 模式出全部掩码，再按点/框挑最合适的一块。

    不直接用 points= 参数：ultralytics 版本间该参数行为有差异，
    这里自己挑掩码，结果稳定且能同时支持正/负样本。
    """
    import numpy as np
    dev = "cuda" if device_info()["device"] == "cuda" else "cpu"
    res = obj.predict(image_path, device=dev, retina_masks=True, imgsz=1024,
                      conf=0.25, iou=0.9, verbose=False)[0]
    masks = getattr(res, "masks", None)
    if masks is None or len(masks.data) == 0:
        return None, 0.0
    data = masks.data.cpu().numpy()
    boxes = None
    if getattr(res, "boxes", None) is not None and len(res.boxes):
        boxes = res.boxes.xyxy.cpu().numpy()
        confs = res.boxes.conf.cpu().numpy()
    else:
        confs = None
    h, w = data.shape[-2], data.shape[-1]
    best, best_score = None, -1.0
    if not points and box:
        # 框选模式：挑与框重叠度（bbox IoU）最高的一块掩码
        bx1, by1, bx2, by2 = box
        barea = max(1.0, float((bx2 - bx1) * (by2 - by1)))
        for i, m in enumerate(data):
            ys, xs = np.nonzero(m > 0.5)
            if len(xs) == 0:
                continue
            mb = [float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max())]
            iw = max(0.0, min(bx2, mb[2]) - max(bx1, mb[0]))
            ih = max(0.0, min(by2, mb[3]) - max(by1, mb[1]))
            inter = iw * ih
            marea = max(1.0, (mb[2] - mb[0]) * (mb[3] - mb[1]))
            iou = inter / (barea + marea - inter + 1e-6)
            if iou > best_score:
                best, best_score = m, iou
        if best is None:
            return None, 0.0
        conf = float(np.max(confs)) if confs is not None and len(confs) else 0.9
        return best, min(1.0, max(0.5, conf))
    for i, m in enumerate(data):
        inside = 0
        outside = 0
        for (px, py), lab in zip(points, labels):
            x = min(w - 1, max(0, int(round(px))))
            y = min(h - 1, max(0, int(round(py))))
            hit = m[y, x] > 0.5
            if lab == 1 and hit:
                inside += 1
            elif lab == 0 and hit:
                outside += 1
        if inside == 0:
            continue
        if outside:
            continue
        score = float(inside) - float(outside)
        if box:
            bx1, by1, bx2, by2 = box
            area = float(max(0, bx2 - bx1) * max(0, by2 - by1))
            if boxes is not None and i < len(boxes):
                pb = boxes[i]
                ix1, iy1 = max(bx1, pb[0]), max(by1, pb[1])
                ix2, iy2 = min(bx2, pb[2]), min(by2, pb[3])
                inter = float(max(0, ix2 - ix1) * max(0, iy2 - iy1))
                score += inter / (area + 1e-6)
        if confs is not None and i < len(confs):
            score += 0.001 * float(confs[i])
        if score > best_score:
            best, best_score = m, score
    if best is None:
        return None, 0.0
    conf = float(np.max(confs)) if confs is not None and len(confs) else 0.9
    return best, min(1.0, max(0.5, conf))


def predict(image_path: str, image_hash: str, points: list, labels: list,
            box=None) -> dict:
    """点/框提示分割，返回 {polygon, score, backend, cached, elapsed_ms}。"""
    if not points and not box:
        raise SamError("SAM_BAD_INPUT", "至少需要一个点或一个框", "在目标中心点一下即可")
    points = [[float(p[0]), float(p[1])] for p in (points or [])]
    labels = [int(x) for x in (labels or [1] * len(points))]
    if points and len(labels) != len(points):
        raise SamError("SAM_BAD_INPUT", "points 与 labels 数量不一致", "")
    if not points:
        labels = []
    backend = _pick_backend()
    if not backend:
        raise SamError("SAM_NOT_READY", "未找到可用的分割后端",
                       "运行 python download_weights.py sam2_hiera_tiny.pt "
                       "或 FastSAM-s.pt 后重启服务")

    key = _cache_key(image_hash or image_path, backend["name"], points, labels, box)
    cached = _cache_get(key)
    if cached and cached.get("polygon"):
        return {**cached, "cached": True, "elapsed_ms": 0}

    t0 = time.time()
    obj = _ensure_loaded(backend)
    try:
        if backend["name"] == "sam2":
            mask, score = _run_sam2(obj, image_path, points, labels, box)
        elif backend["name"] == "mobile_sam":
            mask, score = _run_mobile_sam(obj, image_path, points, labels, box)
        else:
            mask, score = _run_fastsam(obj, image_path, points, labels, box)
    except SamError:
        raise
    except Exception as e:  # noqa: BLE001
        log.exception("分割推理失败")
        raise SamError("SAM_FAILED", f"分割推理失败：{e}",
                       "可尝试减少点数或改用框选；若持续失败请查看 logs/") from e

    if mask is None:
        raise SamError("SAM_EMPTY", "该位置没有分割出目标",
                       "换一个更靠近目标内部的位置再点一次")
    polygon = polygon_from_mask_cv(mask)
    if len(polygon) < 3:
        raise SamError("SAM_EMPTY", "掩码过小，无法生成多边形", "请放大图片后重试")
    try:
        from PIL import Image
        with Image.open(image_path) as im:
            width, height = im.size
        polygon = _sanitize_polygon(polygon, width, height)
    except OSError:
        polygon = _cap_points(polygon)
    if len(polygon) < 3:
        raise SamError("SAM_EMPTY", "掩码无法转成有效多边形", "换一个位置或改用框选重试")
    out = {"polygon": polygon, "score": round(float(score), 4),
           "backend": backend["name"], "points": len(points), "box": bool(box)}
    _cache_put(key, out)
    return {**out, "cached": False, "elapsed_ms": int((time.time() - t0) * 1000)}


def clear_cache() -> int:
    n = 0
    if os.path.isdir(SAM_CACHE_DIR):
        for fn in os.listdir(SAM_CACHE_DIR):
            if fn.endswith(".json"):
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(SAM_CACHE_DIR, fn))
                    n += 1
    return n
