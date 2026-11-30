# -*- coding: utf-8 -*-
"""预标注：模式 A 本地离线 YOLO（ultralytics，全程不联网）；
模式 B VL 视觉 API（OpenAI 兼容接口，仅支持检测框——纯文本视觉模型无法输出像素级掩码）。"""
import contextlib
import base64
import gc
import io
import json
import logging
import os
import re
import threading
import time

import numpy as np

import auth
import maskops

log = logging.getLogger("autolabel.inference")

# 并发保护（配合 tasks 的有限线程池）：
# - _model_lock：防止多 worker 首次加载同一权重时「双重加载」竞态
# - _infer_lock：ultralytics 模型对象的 predict/set_classes 非完全线程安全，串行保护共享模型
_model_lock = threading.Lock()
_infer_lock = threading.Lock()

_yolo_model = None
_yolo_path = None
_clip_patched = False


def inference_device():
    """ultralytics 的 device 参数：有 CUDA 用 0（第一块 GPU），否则 cpu。"""
    try:
        import torch
        return 0 if torch.cuda.is_available() else "cpu"
    except ImportError:
        return "cpu"


def _patch_clip_download_root() -> None:
    """让 ultralytics 的 CLIP 文本编码器从 weights/ 读取（而不是 ~/.cache/clip）。

    YOLO-World 第一次 set_classes 时，ultralytics 会调用 clip.load("ViT-B/32")，
    默认下载到用户缓存目录且不支持断点续传。这里只改默认 download_root，
    权重位置与其它模型统一（WEIGHTS_ROOT），也便于断网使用。
    """
    global _clip_patched
    if _clip_patched:
        return
    try:
        import clip
        from utils import WEIGHTS_ROOT
    except ImportError:
        return
    if getattr(clip.load, "_autolabel_patched", False):
        _clip_patched = True
        return
    orig = clip.load

    def _load(name, device=None, jit=False, download_root=None):
        return orig(name, device=device, jit=jit,
                    download_root=download_root or WEIGHTS_ROOT)

    _load._autolabel_patched = True
    clip.load = _load
    _clip_patched = True


def polygon_from_mask_cv(mask) -> list:
    """位图掩码 → 可编辑多边形顶点：OpenCV 提轮廓 + approxPolyDP 简化。"""
    import cv2
    import numpy as np
    m = (np.asarray(mask) > 0).astype(np.uint8)
    contours, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return []
    cnt = max(contours, key=cv2.contourArea)
    for eps in (0.002, 0.005, 0.01, 0.02):
        approx = cv2.approxPolyDP(cnt, eps * cv2.arcLength(cnt, True), True)
        pts = [[int(p[0][0]), int(p[0][1])] for p in approx]
        if len(pts) >= 3:
            return pts
    pts = [[int(p[0][0]), int(p[0][1])] for p in cnt]
    return pts if len(pts) >= 3 else []


def polygon_from_letterboxed_mask(mask_np, orig_shape) -> list:
    """在模型输出空间提轮廓，再把多边形顶点映射回原图坐标（主路径，最快）。

    为什么不放大掩码再提轮廓：把 672×1024 掩码 resize 到 4577×2968（1300 万像素）
    再 findContours，单个实例要 30ms、60 个实例要 1.3 秒；改为小图提轮廓后线性
    映射坐标，单个实例 0.35ms、全 60 个仅 31ms（**快 43 倍**），坐标偏差 <5px。
    """
    import numpy as np
    oh, ow = int(orig_shape[0]), int(orig_shape[1])
    mh, mw = int(mask_np.shape[0]), int(mask_np.shape[1])
    if min(oh, ow, mh, mw) <= 0:
        return []
    r = min(mw / ow, mh / oh)
    nw, nh = max(1, int(round(ow * r))), max(1, int(round(oh * r)))
    pw, ph = (mw - nw) // 2, (mh - nh) // 2
    crop = np.asarray(mask_np)[ph:ph + nh, pw:pw + nw]
    if crop.size == 0:
        return []
    pts = polygon_from_mask_cv(crop)
    if len(pts) < 3:
        return []
    return [[round(x / r, 1), round(y / r, 1)] for x, y in pts]


def mask_from_letterboxed(mask_np, orig_shape):
    """letterbox 空间掩码 → 原图尺寸二值掩码（最近邻，与多边形版本同一套反算）。

    与 polygon_from_letterboxed_mask 的根本区别：不做轮廓提取，因此**保留孔洞与
    互不相连的碎片**。斗拱、门窗格心、栏杆这类镂空构件，取外轮廓会把镂空填实、
    把多块实例压成一块，稠密匹配与语义引导匹配都受不了这个偏差。
    代价：必须整图还原，大图（4500×3000）单实例约 10~20 ms。
    """
    import numpy as np
    oh, ow = int(orig_shape[0]), int(orig_shape[1])
    mh, mw = int(mask_np.shape[0]), int(mask_np.shape[1])
    if min(oh, ow, mh, mw) <= 0:
        return None
    r = min(mw / ow, mh / oh)
    nw, nh = max(1, int(round(ow * r))), max(1, int(round(oh * r)))
    pw, ph = (mw - nw) // 2, (mh - nh) // 2
    crop = np.asarray(mask_np)[ph:ph + nh, pw:pw + nw]
    if crop.size == 0:
        return None
    return maskops.resize_mask((crop > 0).astype(np.uint8), ow, oh)


def rle_counts_bbox(sub, y0: int, x0: int, H: int, W: int) -> list:
    """只在外接矩形内统计游程，再补零拼成整图列主序游程（COCO RLE）。

    为什么不直接 maskops.rle_encode 整图：4577×2968 是 1300 万像素，60 个实例各做
    一次 diff/flatnonzero 要 3~5 秒；本函数成本与实例面积成正比，实测同一张图
    60 个实例合计 < 0.2 秒。正确性由 scripts/probe_mask_output.py 与整图编码逐样本比对。
    调用方应校验 sum(counts) == H*W，不符就退回整图编码。
    """
    import numpy as np
    sub = (np.asarray(sub) > 0).astype(np.uint8)
    h, w = sub.shape
    H, W = int(H), int(W)
    runs = []                       # [[value, count], ...]，相邻同值即时合并

    def push(val, cnt):
        if cnt <= 0:
            return
        if runs and runs[-1][0] == val:
            runs[-1][1] += cnt
        else:
            runs.append([val, cnt])

    if x0 > 0:                      # bbox 左侧：整列全零
        push(0, H * x0)
    tail = W - (x0 + w)
    gap_bottom = H - y0 - h
    for c in range(w):
        push(0, y0)                 # 列首零（bbox 上方）
        col = sub[:, c]
        if not col.any():
            push(0, h)
        elif col.all():
            push(1, h)
        else:
            bounds = np.concatenate(([0], np.flatnonzero(np.diff(col)) + 1, [h]))
            val = int(col[0])
            for ln in np.diff(bounds):
                push(val, int(ln))
                val ^= 1
        push(0, gap_bottom)         # 列尾零（bbox 下方）
    if tail > 0:                    # bbox 右侧：整列全零
        push(0, H * tail)
    if runs and runs[0][0] == 1:    # COCO 约定：游程从 0 开始
        runs.insert(0, [0, 0])
    return [int(cnt) for _, cnt in runs]


def _fill_mask_ann(ann: dict, mask_np, orig_shape) -> bool:
    """把一个实例的 letterbox 掩码落成 type="mask" 标注；失败返回 False（调用方降级）。

    成功时 data 结构与前端画笔产出的完全一致：{mask:{w,h,rle}, bbox, area}，
    这样画布渲染、批量转多边形、COCO 原生 RLE 导出都无需特判。
    """
    full = mask_from_letterboxed(mask_np, orig_shape)
    if full is None:
        return False
    bb = maskops.bbox_from_mask(full)
    area = maskops.mask_area(full)
    if not bb or area <= 0:
        return False
    H, W = int(full.shape[0]), int(full.shape[1])
    x0, y0 = int(bb[0]), int(bb[1])
    w, h = int(bb[2]), int(bb[3])
    counts = rle_counts_bbox(full[y0:y0 + h, x0:x0 + w], y0, x0, H, W)
    if sum(counts) != H * W:        # 自检失败：退回整图编码（慢但一定正确）
        log.warning("掩码游程自检不符（%s != %s），退回整图编码", sum(counts), H * W)
        counts = maskops.rle_encode(full)
    ann["type"] = "mask"
    ann["data"] = {
        "mask": {"w": W, "h": H, "rle": maskops.pack_counts(counts)},
        "bbox": {"x": float(x0), "y": float(y0), "w": float(w), "h": float(h)},
        "area": int(area),
    }
    return True


def mask_to_orig_array(mask_np, orig_shape, mask_shape):
    """把模型输出空间（letterbox 后）的实例掩码还原成「原图尺寸」的二值数组。

    为什么必须做：ultralytics 的 res.masks.data 停在网络输出分辨率（如 672×1024），
    直接提轮廓得到的是「小图坐标」，贴到原图上会全部挤在左上角（大图尤其明显）。
    res.masks.xy 虽是原图坐标，但会把多碎片强行串成一条带长跳线的多边形，故不采用。

    还原按 ultralytics 的 letterbox 规则反算：等比缩放 r 后居中填充 pad，
    所以先裁掉 padding 再放大。用最近邻插值，避免二值掩码被插值出灰边而撑大轮廓。
    """
    import cv2
    import numpy as np
    oh, ow = int(orig_shape[0]), int(orig_shape[1])
    mh, mw = int(mask_shape[0]), int(mask_shape[1])
    if min(oh, ow, mh, mw) <= 0:
        return None
    r = min(mw / ow, mh / oh)
    nw, nh = max(1, int(round(ow * r))), max(1, int(round(oh * r)))
    pw, ph = (mw - nw) // 2, (mh - nh) // 2
    cropped = np.asarray(mask_np)[ph:ph + nh, pw:pw + nw]
    if cropped.size == 0:
        return None
    return cv2.resize((cropped > 0).astype(np.uint8), (ow, oh),
                      interpolation=cv2.INTER_NEAREST)


def load_yolo(weights_path: str):
    global _yolo_model, _yolo_path
    if _yolo_model is not None and _yolo_path == weights_path:
        return _yolo_model
    with _model_lock:
        # double-checked：锁内再查一次，避免并发首载时重复加载
        if _yolo_model is not None and _yolo_path == weights_path:
            return _yolo_model
        try:
            from ultralytics import YOLO
        except ImportError as e:
            raise RuntimeError("未安装 ultralytics（本地 YOLO 不可用）。请运行 install-yolo.bat "
                               "或执行 pip install ultralytics 后重试") from e
        _yolo_model = YOLO(weights_path)
        _yolo_path = weights_path
        return _yolo_model


def yolo_names(weights_path: str) -> list:
    try:
        m = load_yolo(weights_path)
        names = m.names
        if isinstance(names, dict):
            return [names[k] for k in sorted(names)]
        return list(names)
    except Exception as e:
        raise RuntimeError(f"读取权重类别失败：{e}")


def _best_imgsz(model):
    """从权重读取训练时的分辨率：训练用多大，推理由多大精度最佳。

    实测古建筑 seg 权重（训练 imgsz=1024）：用 1024 推理比默认 640
    多检出 16%（61.5 vs 53.0 个）、平均置信度高 7%（0.580 vs 0.543），
    且耗时反而更低（102ms vs 147ms）——模型已针对该分辨率优化。
    """
    try:
        v = (getattr(model, "overrides", None) or {}).get("imgsz")
        if isinstance(v, (list, tuple)):
            v = v[0] if v else None
        v = int(v) if v else 0
        return v if 256 <= v <= 2048 else None
    except (TypeError, ValueError):
        return None


def yolo_predict(image_path: str, weights_path: str, conf: float, iou: float,
                 class_mapping: dict, output_shape: str = "polygon") -> list:
    """本地推理，返回标注对象列表。

    output_shape:
      - "polygon"（默认）：分割模型出掩码后取**最大外轮廓**转可编辑多边形。孔洞会被
        填平、互不相连的碎片只留最大一块；优点是顶点可拖、存储小、对 YOLO-Seg 导出友好。
      - "mask"：直接把掩码编码成像素级 RLE，**完整保留孔洞与多块碎片**。古建筑构件
        （斗拱、门窗格心、栏杆）以及稠密匹配 / 语义引导匹配这类像素级下游必须用这个。
        掩码路径失败时自动降级为多边形，不会中断整批预标注。
    """
    model = load_yolo(weights_path)
    kw = {}
    _sz = _best_imgsz(model)
    if _sz:
        kw["imgsz"] = _sz       # 用训练分辨率推理，避免小构件（斗拱/雀替）漏检
    with _infer_lock:
        res = model.predict(image_path, conf=conf, iou=iou, device=inference_device(),
                            verbose=False, **kw)[0]
    out = []
    now = time.time()
    boxes = getattr(res, "boxes", None)
    has_masks = getattr(res, "masks", None) is not None
    for i, b in enumerate(boxes or []):
        cls_idx = int(b.cls.item())
        cid = class_mapping.get(str(cls_idx), class_mapping.get(cls_idx))
        if cid is None:
            continue
        x1, y1, x2, y2 = [float(v) for v in b.xyxy[0].tolist()]
        ann = {
            "class_id": int(cid), "type": "bbox",
            "data": {"bbox": {"x": round(x1, 1), "y": round(y1, 1),
                              "w": round(x2 - x1, 1), "h": round(y2 - y1, 1)}},
            "source": "yolo", "confidence": round(float(b.conf.item()), 3),
            "reviewed": False, "created_at": now + i * 0.001,
        }
        if has_masks and i < len(res.masks):
            try:
                md = res.masks[i].data[0].cpu().numpy()
                done = output_shape == "mask" and _fill_mask_ann(ann, md, res.orig_shape)
                if not done:
                    pts = polygon_from_letterboxed_mask(md, res.orig_shape)
                    if len(pts) >= 3:
                        ann["type"] = "polygon"
                        ann["data"] = {"polygon": pts, "bbox": ann["data"]["bbox"]}
            except Exception as e:  # 掩码转换失败时退回矩形框
                log.warning("掩码转换失败，退回矩形框: %s", e)
        out.append(ann)
    return out


# ---------- 开放词表（YOLO-World） ----------

_world_model = None
_world_path = None
_world_classes = None
_yoloe_model = None
_yoloe_path = None
_yoloe_classes = None


def open_vocab_available() -> dict:
    """返回开放词表能力状态，供界面置灰/tooltip 使用。"""
    try:
        from ultralytics import YOLOWorld  # noqa: F401
        import_error = ""
    except ImportError as e:
        import_error = f"当前 ultralytics 未提供 YOLOWorld：{e}"
    yoloe_ok = True
    try:
        from ultralytics import YOLOE  # noqa: F401
    except ImportError as e:
        yoloe_ok = False
        if not import_error:
            import_error = f"当前 ultralytics 未提供 YOLOE：{e}"
    return {"import_ok": not import_error, "import_error": import_error,
            "loaded": _world_model is not None, "weights_path": _world_path,
            "yoloe_ok": yoloe_ok, "yoloe_loaded": _yoloe_model is not None,
            "yoloe_path": _yoloe_path}


def load_yolo_world(weights_path: str):
    """进程内单例：同一权重文件只加载一次。"""
    global _world_model, _world_path, _world_classes
    if _world_model is not None and _world_path == weights_path:
        return _world_model
    with _model_lock:
        if _world_model is not None and _world_path == weights_path:
            return _world_model
        _patch_clip_download_root()
        try:
            from ultralytics import YOLOWorld
        except ImportError as e:
            raise RuntimeError("当前 ultralytics 版本不支持开放词表（YOLOWorld）。"
                               "请升级：pip install -U ultralytics") from e
        _world_model = YOLOWorld(weights_path)
        _world_path = weights_path
        _world_classes = None
        return _world_model


def _align_world_clip_device(model) -> None:
    """修复 YOLO-World 在 CUDA 下切换提示词时的 device mismatch。

    ultralytics 的 set_classes→get_text_pe 中，tokenize 在 CPU 产出 token，
    但 predict(device=cuda) 会把主模型与缓存的 clip_model 一起移到 GPU；
    第二次 set_classes 时 clip_model 已在 CUDA 而 token 仍在 CPU，embedding 报
    device mismatch。修复方式：切类别前把模型整体移回 CPU 完成 set_classes，
    之后 predict 会自行把模型（连同新 txt_feats）移回推理 device。
    """
    try:
        import torch
    except ImportError:
        return
    wm = getattr(model, "model", None)
    if wm is None:
        return
    dev = next(wm.parameters()).device
    if dev != torch.device("cpu"):
        with contextlib.suppress(Exception):
            model.to("cpu")


def load_yoloe(weights_path: str):
    """YOLOE 单例（开放词表 + 自带实例分割掩码）。"""
    global _yoloe_model, _yoloe_path
    if _yoloe_model is not None and _yoloe_path == weights_path:
        return _yoloe_model
    with _model_lock:
        if _yoloe_model is not None and _yoloe_path == weights_path:
            return _yoloe_model
        try:
            from ultralytics import YOLOE
        except ImportError as e:
            raise RuntimeError("当前 ultralytics 版本不含 YOLOE，请升级到 8.3.x 以上后重试") from e
        _yoloe_model = YOLOE(weights_path)
        _yoloe_path = weights_path
        return _yoloe_model


def release_models() -> None:
    """卸载缓存的模型并释放显存。

    模型对象常驻是为了避免每次推理重新加载；但切换权重目录/换项目后旧模型
    仍然占着显存，小显存机器上会出现新模型 OOM。设置变更时主动释放。
    """
    global _yolo_model, _yolo_path, _world_model, _world_path
    global _yoloe_model, _yoloe_path, _yoloe_classes
    with _model_lock:
        _yolo_model = _world_model = _yoloe_model = None
        _yolo_path = _world_path = _yoloe_path = None
        _yoloe_classes = None
    gc.collect()
    with contextlib.suppress(Exception):
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


def _yoloe_predict(image_path: str, width: int, height: int, texts: list,
                   conf: float, iou: float, weights_path: str, mapping: dict) -> list:
    """YOLOE 文本提示：一次调用同时返回框与掩码，掩码转成可编辑多边形。"""
    model = load_yoloe(weights_path)
    global _yoloe_classes
    with _infer_lock:
        if _yoloe_classes != tuple(texts):
            try:
                model.set_classes(list(texts), model.get_text_pe(list(texts)))
            except TypeError:      # 兼容签名差异
                model.set_classes(list(texts))
            _yoloe_classes = tuple(texts)
        res = model.predict(image_path, conf=max(0.01, float(conf)),
                            iou=max(0.1, float(iou)), device=inference_device(),
                            verbose=False)[0]
    out = []
    now = time.time()
    masks = getattr(res, "masks", None)
    # masks.data 是 torch 张量：不能写 `tensor or []`（多元素张量的布尔值有歧义，直接 RuntimeError）
    masks_data = []
    if masks is not None and getattr(masks, "data", None) is not None:
        masks_data = list(masks.data)

    def _instance_polygons(m_bool):
        """实例掩码 → 多边形列表。

        masks.xy 把多碎片掩码（屋檐被树遮挡碎成多块）强行串成单多边形，
        产生横跨画面的长跳线；这里按外轮廓拆成每碎片一条多边形，
        小于实例面积 2% 的碎片丢弃（噪点）。
        """
        import cv2
        m = (np.asarray(m_bool) > 0.5).astype(np.uint8)
        if m.size == 0 or not m.any():
            return []
        inst_area = int(m.sum())
        min_area = max(64, int(inst_area * 0.02))
        cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        polys = []
        for c in cnts:
            if cv2.contourArea(c) < min_area:
                continue
            eps = 0.002 * cv2.arcLength(c, True)
            c = cv2.approxPolyDP(c, eps, True)
            if len(c) < 3:
                continue
            polys.append(c.reshape(-1, 2).tolist())
        return polys

    for i, b in enumerate(getattr(res, "boxes", None) or []):
        idx = int(b.cls.item())
        if idx < 0 or idx >= len(texts):
            continue
        text = texts[idx]
        cid = mapping.get(text, mapping.get(str(idx)))
        if cid is None:
            continue
        x1, y1, x2, y2 = [float(v) for v in b.xyxy[0].tolist()]
        ann = {
            "class_id": int(cid), "type": "bbox",
            "data": {"bbox": {"x": round(max(0, x1), 1), "y": round(max(0, y1), 1),
                              "w": round(min(width, x2) - max(0, x1), 1),
                              "h": round(min(height, y2) - max(0, y1), 1)}},
            "source": "yoloe", "confidence": round(float(b.conf.item()), 3),
            "reviewed": False, "created_at": now + i * 0.001,
            "label_text": text,
        }
        if i < len(masks_data):
            md = masks_data[i].cpu().numpy()
            up = mask_to_orig_array(md, res.orig_shape, md.shape)
            comps = _instance_polygons(up) if up is not None else []
            if comps:
                # 主碎片沿用该实例；其余碎片以同类别/同置信度追加为独立标注
                for ci, comp in enumerate(comps):
                    piece = dict(ann)
                    piece["type"] = "polygon"
                    piece["data"] = {"polygon": [[round(float(px), 1), round(float(py), 1)]
                                                 for px, py in comp]}
                    piece["created_at"] = now + len(out) * 0.001
                    if ci > 0:
                        piece["label_text"] = (ann.get("label_text") or "") + f"（碎片{ci + 1}）"
                    out.append(piece)
                continue
        out.append(ann)
    return out


def open_vocab_predict(image_path: str, width: int, height: int, prompts: list,
                       conf: float, iou: float, weights_path: str,
                       mapping: dict = None) -> list:
    """开放词表检测：用文字提示直接找目标。

    prompts: ["cracked tile", ...]（纯文本列表）
    mapping: {"cracked tile": 2, ...} → 命中提示词落到项目类别 id；
             未提供映射时直接使用提示词顺序作为 class_id。
    返回结构与 yolo_predict 完全一致，复用下游 _merge_predict_result。
    权重文件名含 yoloe 时自动走 YOLOE 后端（输出多边形掩码），否则走 YOLO-World。
    """
    if os.path.basename(weights_path or "").lower().startswith("yoloe"):
        texts0 = [str(t).strip() for t in (prompts or []) if str(t).strip()]
        if not texts0:
            raise RuntimeError("提示词为空：请至少填写一个英文/中文提示词（如 cracked tile）")
        mapping = mapping or {}
        return _yoloe_predict(image_path, width, height, texts0, conf, iou, weights_path, mapping)
    global _world_classes
    texts = [str(t).strip() for t in (prompts or []) if str(t).strip()]
    if not texts:
        raise RuntimeError("提示词为空：请至少填写一个英文/中文提示词（如 cracked tile）")
    model = load_yolo_world(weights_path)
    with _infer_lock:
        if _world_classes != tuple(texts):
            _align_world_clip_device(model)
            model.set_classes(texts)   # 换提示词只改类别表，不重载模型
            _world_classes = tuple(texts)
        res = model.predict(image_path, conf=max(0.01, float(conf)),
                            iou=max(0.1, float(iou)), device=inference_device(),
                            verbose=False)[0]
    out = []
    now = time.time()
    mapping = mapping or {}
    for i, b in enumerate(getattr(res, "boxes", None) or []):
        idx = int(b.cls.item())
        if idx < 0 or idx >= len(texts):
            continue
        text = texts[idx]
        cid = mapping.get(text, mapping.get(str(idx)))
        if cid is None:
            cid = mapping.get(str(idx))
        if cid is None:
            # 没有显式映射：direct 模式（prompt 名 = 类别名）由调用方给 mapping，这里退化为忽略
            continue
        x1, y1, x2, y2 = [float(v) for v in b.xyxy[0].tolist()]
        out.append({
            "class_id": int(cid), "type": "bbox",
            "data": {"bbox": {"x": round(max(0, x1), 1), "y": round(max(0, y1), 1),
                              "w": round(min(width, x2) - max(0, x1), 1),
                              "h": round(min(height, y2) - max(0, y1), 1)}},
            "source": "yolo_world", "confidence": round(float(b.conf.item()), 3),
            "reviewed": False, "created_at": now + i * 0.001,
            "label_text": text,
        })
    return out


# ---------- 主动学习：单图不确定度 ----------

def uncertainty_from_confidences(confs: list) -> float:
    """uncertainty = 1 - 平均置信度；没有任何检测结果 → 1.0（模型完全没把握）。"""
    if not confs:
        return 1.0
    mean = sum(float(c) for c in confs) / len(confs)
    return round(min(1.0, max(0.0, 1.0 - mean)), 4)


def yolo_uncertainty(image_path: str, weights_path: str, conf: float = 0.05,
                     iou: float = 0.7) -> dict:
    """单图跑一次检测，返回 {score, detections, mean_conf}。

    用较低阈值（默认 0.05）观察模型真实置信度分布；阈值太高会让大量图
    「没有结果」而全部变成 1.0，排序就失去区分度。
    """
    model = load_yolo(weights_path)
    kw = {}
    _sz = _best_imgsz(model)
    if _sz:
        kw["imgsz"] = _sz
    with _infer_lock:
        res = model.predict(image_path, conf=max(0.01, float(conf)),
                            iou=max(0.1, float(iou)), device=inference_device(),
                            verbose=False, **kw)[0]
    confs = []
    for b in getattr(res, "boxes", None) or []:
        confs.append(float(b.conf.item()))
    return {"score": uncertainty_from_confidences(confs),
            "detections": len(confs),
            "mean_conf": round(sum(confs) / len(confs), 4) if confs else 0.0}


def _safe_imread(path: str):
    """解码单张图；失败返回 None（不抛异常，便于批处理里单独记账）。"""
    try:
        import cv2
        arr = cv2.imread(str(path))
        return arr if arr is not None and getattr(arr, "size", 0) else None
    except Exception:
        return None


def yolo_uncertainty_batch(image_paths: list, weights_path: str, conf: float = 0.05,
                           iou: float = 0.7, batch_size: int = 8,
                           on_item=None) -> list:
    """批推理版不确定度：线程池并行解码 + numpy 批量前向，返回与入参同序的列表。

    为什么不是直接把路径列表丢给 predict：ultralytics 对路径列表仍逐张解码，
    实测 48 张只快 1.4×；改成「先并行解码成 ndarray 再成批前向」后可到约 3×。
    单张解码/推理失败只记 {path, error}，不打断整批；整批失败时自动逐张降级。
    on_item(index) 每处理完一张回调一次（任务进度用）。
    """
    from concurrent.futures import ThreadPoolExecutor

    model = load_yolo(weights_path)
    paths = [str(p) for p in (image_paths or [])]
    bs = max(1, int(batch_size or 1))
    device = inference_device()
    results = [None] * len(paths)
    done = [0]

    def _mark(i, payload):
        results[i] = payload
        done[0] += 1
        if on_item:
            on_item(done[0] - 1)

    # 解码块大于推理批：一次 predict 调用内部按 bs 分批，摊掉单次调用约 40ms 的固定开销；
    # 块大小同时约束内存（32 张 × 约 1.8MB）。
    block = max(bs, min(bs * 4, 32))
    pool = ThreadPoolExecutor(max_workers=min(8, bs))
    try:
        for start in range(0, len(paths), block):
            chunk = list(range(start, min(start + block, len(paths))))
            decoded = list(pool.map(_safe_imread, [paths[i] for i in chunk]))
            valid = []
            for i, arr in zip(chunk, decoded):
                if arr is None:
                    _mark(i, {"path": paths[i], "error": "图片解码失败"})
                else:
                    valid.append((i, arr))
            if not valid:
                continue
            batch = None
            try:
                with _infer_lock:
                    batch = model.predict([a for _, a in valid], conf=max(0.01, float(conf)),
                                          iou=max(0.1, float(iou)), device=device,
                                          verbose=False, batch=bs)
            except Exception:
                batch = None  # 批失败 → 逐张降级，保证不丢结果
            if batch is None or len(batch) != len(valid):
                for i, _arr in valid:
                    try:
                        _mark(i, {"path": paths[i],
                                  **yolo_uncertainty(paths[i], weights_path, conf=conf, iou=iou)})
                    except Exception as e:
                        _mark(i, {"path": paths[i], "error": str(e)})
                continue
            for (i, _arr), res in zip(valid, batch):
                confs = [float(b.conf.item()) for b in (getattr(res, "boxes", None) or [])]
                _mark(i, {"path": paths[i],
                          "score": uncertainty_from_confidences(confs),
                          "detections": len(confs),
                          "mean_conf": round(sum(confs) / len(confs), 4) if confs else 0.0})
    finally:
        pool.shutdown(wait=True)
    return [r if r is not None else {"path": paths[i], "error": "未处理"}
            for i, r in enumerate(results)]


# ---------- VL 视觉 API 模式 ----------

DEFAULT_PROMPT = (
    "你是目标检测助手。请检测图中所有目标并严格输出 JSON，不要输出任何其他文字。\n"
    "格式：{\"detections\": [{\"class\": \"类别名\", \"bbox\": [x1, y1, x2, y2], \"confidence\": 0.0~1.0}]}\n"
    "bbox 用你看到的这张图片的像素坐标（左上角为原点，x2>x1，y2>y1）。"
    "可用类别：{classes}。没有目标时输出 {\"detections\": []}。")


def _extract_json(text: str) -> dict:
    """从模型回复中提取第一个 JSON 对象，容忍 markdown 代码块包裹。"""
    text = re.sub(r"```(json)?", "", text)
    start = text.find("{")
    if start < 0:
        raise ValueError("模型未返回 JSON")
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                obj = json.loads(text[start:i + 1])
                if not isinstance(obj, dict):
                    raise ValueError("JSON 结构不符")
                return obj
    raise ValueError("JSON 不完整")


def estimate_tokens(width: int, height: int, prompt_len: int) -> int:
    return int(prompt_len / 4 + width * height / 750) + 128


def api_predict(image_path: str, width: int, height: int, settings: dict,
                class_names: list, task=None) -> list:
    """单图 VL API 识别。注意：API 模式仅支持检测框，不支持像素级掩码。"""
    import requests as rq
    from PIL import Image
    base = (settings.get("base_url") or "").strip().rstrip("/")
    model = settings.get("model") or ""
    key = settings.get("api_key") or auth.resolve_api_key() or ""
    if not (base and model and key):
        raise RuntimeError("API 模式未配置完整：请在设置中填写 base_url、model 与 api_key")
    if not base.endswith("/chat/completions"):
        base = base + "/chat/completions"
    from utils import validate_outbound_url
    ok, why = validate_outbound_url(base)
    if not ok:
        raise RuntimeError(f"接口地址被拒绝：{why}")

    templates = settings.get("prompt_templates") or []
    tpl_text = templates[0].get("text") if templates else DEFAULT_PROMPT
    prompt = tpl_text.replace("{classes}", ", ".join(class_names))
    if "{classes}" not in tpl_text:
        prompt = prompt + "\n可用类别：" + ", ".join(class_names)

    img = Image.open(image_path)
    img.thumbnail((1280, 1280))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=85)
    b64 = base64.b64encode(buf.getvalue()).decode()
    est = estimate_tokens(img.width, img.height, len(prompt))

    payload = {
        "model": model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            ],
        }],
        # temperature=0：实测同一 prompt 重复调用时，0.1 的 F1 在 72.7%~85.5% 之间摆动
        # （跨度 12.8 个点），归零后稳定在 ~80%，避免用户"这次好用下次不好用"。
        "temperature": 0,
        # 显式上限：reasoning 模型（如 deepseek-flash / R1 系）会把一部分 token 用于
        # 内部推理链，若依赖服务端默认值可能因推理过长导致 content 被截断为空。
        # 4096 给「推理 + JSON 检测结果」都留足空间，同时避免异常超长输出。
        "max_tokens": 4096,
    }
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    try:
        resp = rq.post(base, json=payload, headers=headers, timeout=60)
    except rq.Timeout:
        raise RuntimeError("接口请求超时（60 秒），请稍后重试或更换模型")
    except rq.ConnectionError as e:
        raise RuntimeError(f"无法连接接口：{e}")
    if resp.status_code == 401:
        raise RuntimeError("API Key 无效或已过期（401），请检查设置")
    if resp.status_code == 402:
        raise RuntimeError("接口额度不足（402），请充值或更换 Key")
    if resp.status_code == 429:
        raise RuntimeError("请求过于频繁（429），请降低批量或稍后重试")
    if resp.status_code != 200:
        raise RuntimeError(f"接口返回异常状态码 {resp.status_code}：{resp.text[:200]}")
    try:
        data = resp.json()
        text = data["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError):
        raise RuntimeError("接口返回结构异常，非 OpenAI 兼容格式")

    if task is not None:
        usage = data.get("usage") or {}
        task.step(0, tokens=int(usage.get("total_tokens", est)))

    obj = _extract_json(text)
    dets = obj.get("detections", [])
    if not isinstance(dets, list):
        raise ValueError("detections 不是数组")
    name2id = {n: i for i, n in enumerate(class_names)}
    now = time.time()
    out, skipped = [], 0
    for i, d in enumerate(dets):
        name = str(d.get("class", "")).strip()
        cid = name2id.get(name)
        if cid is None:
            skipped += 1
            continue
        bb = d.get("bbox")
        if not (isinstance(bb, (list, tuple)) and len(bb) == 4):
            skipped += 1
            continue
        x1, y1, x2, y2 = [float(v) for v in bb]
        # 前端缩放图坐标按比例还原到原图
        sx, sy = width / img.width, height / img.height
        out.append({
            "class_id": cid, "type": "bbox",
            "data": {"bbox": {"x": round(x1 * sx, 1), "y": round(y1 * sy, 1),
                              "w": round((x2 - x1) * sx, 1), "h": round((y2 - y1) * sy, 1)}},
            "source": "api", "confidence": round(min(max(float(d.get("confidence", 0.5)), 0), 1), 3),
            "reviewed": False, "created_at": now + i * 0.001,
        })
    if skipped:
        (task.errors if task else []).append(f"有 {skipped} 个检测结果类别不在项目类别表中，已忽略")
    return out


def _bbox_iou(a: dict, b: dict) -> float:
    ax1, ay1 = a["x"], a["y"]
    ax2, ay2 = ax1 + a["w"], ay1 + a["h"]
    bx1, by1 = b["x"], b["y"]
    bx2, by2 = bx1 + b["w"], by1 + b["h"]
    iw = max(0.0, min(ax2, bx2) - max(ax1, bx1))
    ih = max(0.0, min(ay2, by2) - max(ay1, by1))
    inter = iw * ih
    ua = max(0.0, a["w"]) * max(0.0, a["h"]) + max(0.0, b["w"]) * max(0.0, b["h"]) - inter
    return inter / ua if ua > 0 else 0.0


def _vote_annotations(runs: list, need: int) -> list:
    """多轮采样的聚类投票：同类且 IoU>=0.5 视为同一处缺陷，出现轮数 >= need 才保留。

    need=1 等价并集（召回最高）、need=轮数一半+1 为过半（平衡）、need=全部轮数 为严格（精度最高）。
    保留框取各轮平均位置，减少单次抖动。
    """
    flat = []
    for run_idx, run in enumerate(runs):
        for ann in run:
            flat.append((run_idx, ann))
    used = [False] * len(flat)
    out = []
    for i, (ri, a) in enumerate(flat):
        if used[i]:
            continue
        used[i] = True
        group = [(ri, a)]
        for j in range(i + 1, len(flat)):
            if used[j]:
                continue
            rj, b = flat[j]
            if b.get("class_id") != a.get("class_id"):
                continue
            if _bbox_iou(a["data"]["bbox"], b["data"]["bbox"]) >= 0.5:
                group.append((rj, b))
                used[j] = True
        if len({g[0] for g in group}) >= need:
            n = len(group)
            bb = {k: round(sum(g[1]["data"]["bbox"][k] for g in group) / n, 1)
                  for k in ("x", "y", "w", "h")}
            base = dict(group[0][1])
            base["data"] = {"bbox": bb}
            # 置信度取组内均值，反映多轮一致程度
            base["confidence"] = round(sum(g[1].get("confidence", 0.5) for g in group) / n, 3)
            out.append(base)
    return out


def api_predict_voted(image_path: str, width: int, height: int, settings: dict,
                      class_names: list, task=None, rounds: int = 1,
                      vote: str = "majority") -> list:
    """多轮采样投票版预标注（应对 VL 模型单次输出的高方差）。

    实测（19 张真实缺陷图）：单次 F1 在 72.7%~85.5% 间摆动，跨度 12.8 个点；
    多轮投票可按需重塑召回/精度权衡——
      并集(union)  召回 91.9% / 精度 67.1%
      过半(majority) 召回 79.0% / 精度 83.1%
      严格(strict)  召回 61.3% / 精度 90.5%
    rounds<=1 时直接走单次调用，不产生额外开销。
    """
    rounds = max(1, min(int(rounds or 1), 5))
    if rounds == 1:
        return api_predict(image_path, width, height, settings, class_names, task)
    runs = []
    for _ in range(rounds):
        runs.append(api_predict(image_path, width, height, settings, class_names, task))
    if vote == "union":
        need = 1
    elif vote == "strict":
        need = rounds
    else:  # majority
        need = rounds // 2 + 1
    return _vote_annotations(runs, need)
