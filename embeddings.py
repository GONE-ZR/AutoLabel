# -*- coding: utf-8 -*-
"""CLIP 图像嵌入：相似图检索 / 近重复检测的数据底座。

设计要点：
- 权重复用 weights/ViT-B-32.pt（开放词表已依赖 clip 包，零新增模型下载）；
- 向量 L2 归一化后以 float32 BLOB 存 SQLite（512 维 ≈ 2KB/图，1 万张约 20MB）；
- 检索把全库向量读进内存做一次矩阵乘（1 万张 < 10ms），不引向量数据库；
- 编码走批量前向，RTX 5070 上约 10-20ms/张。
"""
import logging
import os
import threading

import numpy as np

import inference
import utils

log = logging.getLogger("al.embeddings")

_clip_model = None
_clip_preprocess = None
_clip_device = None
_clip_lock = threading.Lock()

# 近重复判定阈值：ViT-B/32 余弦相似度 ≥ 0.97 基本只有同一画面的轻微变体才会到
DUP_THRESHOLD = 0.97


def weights_file() -> str:
    return os.path.join(utils.WEIGHTS_ROOT, "ViT-B-32.pt")


def available() -> dict:
    """前端构建按钮的可用性判定。

    只做存在性检查（权重文件 + 模块元数据），绝不 import torch/clip——
    冷进程里真 import 要 5-20 秒，会把状态接口卡到前端超时。
    真正的 import 推迟到 load_clip()（构建任务的后台线程里）。
    """
    ok = os.path.isfile(weights_file())
    reason = "" if ok else "缺少 CLIP 图像编码器权重 ViT-B-32.pt（weights/ 目录）"
    if ok:
        import importlib.util
        for mod in ("torch", "clip"):
            if importlib.util.find_spec(mod) is None:
                ok = False
                reason = f"依赖缺失：未安装 {mod}"
                break
    return {"ok": ok, "reason": reason, "weights": weights_file()}


def load_clip():
    """CLIP 单例（线程安全）。返回 (model, preprocess, device)。"""
    global _clip_model, _clip_preprocess, _clip_device
    with _clip_lock:
        if _clip_model is not None:
            return _clip_model, _clip_preprocess, _clip_device
        import clip
        path = weights_file()
        if not os.path.isfile(path):
            raise RuntimeError("缺少 weights/ViT-B-32.pt：运行 python download_weights.py ViT-B-32.pt")
        device = inference.inference_device()
        dev_arg = "cuda" if device == 0 else "cpu"
        model, preprocess = clip.load(path, device=dev_arg)
        model.eval()
        _clip_model, _clip_preprocess, _clip_device = model, preprocess, dev_arg
        log.info("CLIP 图像编码器就绪：%s（%s）", path, dev_arg)
        return _clip_model, _clip_preprocess, _clip_device


def _load_tensor(path: str):
    """读取并预处理单张图；失败返回 None（批量里单独记账）。"""
    from PIL import Image
    try:
        img = Image.open(path).convert("RGB")
        return _clip_preprocess(img)
    except Exception:
        return None


def image_embeddings(paths: list, batch_size: int = 32, on_item=None) -> list:
    """批量编码：返回与 paths 等长的列表，元素为 np.ndarray(512,) 或 {"error": str}。

    向量已 L2 归一化，余弦相似度 = 点积。
    """
    import torch
    model, _, device = load_clip()
    bs = max(1, int(batch_size or 32))
    out = [None] * len(paths)
    done = [0]
    paths = [str(p) for p in (paths or [])]
    for start in range(0, len(paths), bs):
        chunk = list(range(start, min(start + bs, len(paths))))
        batch, batch_idx = [], []
        for i in chunk:
            t = _load_tensor(paths[i])
            if t is None:
                out[i] = {"error": "图片读取或预处理失败"}
                done[0] += 1
                if on_item:
                    on_item(done[0] - 1)
            else:
                batch.append(t)
                batch_idx.append(i)
        if not batch:
            continue
        try:
            with torch.no_grad():
                feats = model.encode_image(torch.stack(batch).to(device))
                feats = feats / feats.norm(dim=-1, keepdim=True)
            arr = feats.float().cpu().numpy()
            for i, v in zip(batch_idx, arr):
                out[i] = v
                done[0] += 1
                if on_item:
                    on_item(done[0] - 1)
        except Exception as e:
            # 整批失败（显存不足等）→ 逐张降级
            for i in batch_idx:
                try:
                    with torch.no_grad():
                        f = model.encode_image(_load_tensor(paths[i]).unsqueeze(0).to(device))
                        f = f / f.norm(dim=-1, keepdim=True)
                    out[i] = f.float().cpu().numpy()[0]
                except Exception as e2:
                    out[i] = {"error": str(e2)}
                done[0] += 1
                if on_item:
                    on_item(done[0] - 1)
            if batch:
                log.warning("批量编码失败已降级逐张：%s", e)
    return out


def vec_to_blob(vec: np.ndarray) -> bytes:
    return np.asarray(vec, dtype="<f4").tobytes()


def blob_to_vec(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype="<f4")


def top_k(all_vecs: dict, query: np.ndarray, k: int = 12,
          exclude: str = "") -> list:
    """all_vecs: {image_id: vec}；返回 [{image_id, sim}] 按相似度降序。"""
    if not all_vecs:
        return []
    q = np.asarray(query, dtype=np.float32)
    q = q / (np.linalg.norm(q) + 1e-9)
    ids = [iid for iid in all_vecs if iid != exclude]
    if not ids:
        return []
    mat = np.stack([all_vecs[i] for i in ids]).astype(np.float32)
    sims = mat @ q
    order = np.argsort(-sims)[:max(1, int(k))]
    return [{"image_id": ids[i], "sim": round(float(sims[i]), 4)} for i in order]


def duplicate_pairs(all_vecs: dict, threshold: float = DUP_THRESHOLD) -> list:
    """近重复对：sim ≥ threshold 的所有 (a, b, sim)，按相似度降序。

    O(n²) 但纯矩阵运算：1 万张 ≈ 512×10000×10000 一次 matmul，<1s。
    """
    if len(all_vecs) < 2:
        return []
    ids = list(all_vecs)
    mat = np.stack([all_vecs[i] for i in ids]).astype(np.float32)
    sims = mat @ mat.T
    pairs = []
    for i in range(len(ids)):
        row = sims[i]
        for j in np.nonzero(row >= threshold)[0]:
            if int(j) > i:
                pairs.append({"a": ids[i], "b": ids[int(j)], "sim": round(float(row[j]), 4)})
    pairs.sort(key=lambda p: -p["sim"])
    return pairs


def duplicate_groups(pairs: list) -> list:
    """重复对 → 互斥分组（并查集）：组内任意两张互为近重复。"""
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for p in pairs or []:
        ra, rb = find(p["a"]), find(p["b"])
        if ra != rb:
            parent[ra] = rb
    groups = {}
    for node in parent:
        groups.setdefault(find(node), set()).add(node)
    return sorted(
        ({"members": sorted(g), "count": len(g)} for g in groups.values() if len(g) > 1),
        key=lambda g: -g["count"])
