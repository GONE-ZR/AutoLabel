# -*- coding: utf-8 -*-
"""统计分析：类别分布看板（只读，不改任何标注数据）。

口径（写死，勿随意改动）：
- 只统计「类别仍存在」且未标记 invalid_class 的标注；
- images = 含该类标注的去重图片数；
- avg_per_image = annotations / images（images 为 0 时记 0）；
- status：<5 critical，<20 scarce，其余 ok；
- imbalance_ratio = 最大类标注数 / 最小类标注数（最小为 0 时用 1 兜底）；
- long_tail_classes = 标注数 < 最大类标注数 20% 的类别。
"""
import os
import time

import storage
from utils import load_json, safe_join

CRITICAL_BELOW = 5
SCARCE_BELOW = 20
LONG_TAIL_RATIO = 0.2


def _status_of(n: int) -> str:
    if n < CRITICAL_BELOW:
        return "critical"
    if n < SCARCE_BELOW:
        return "scarce"
    return "ok"


_STATS_CACHE = {}      # pid -> (expire_at, result)
_STATS_TTL = 2.0       # 秒；标注保存后最多滞后这么久


def compute_class_stats(pid: str) -> dict:
    """类别分布看板（带 2 秒 TTL 缓存）。

    为什么要缓存：底层要遍历 annotations/ 下全部 .json 逐个解析，1200 张图的
    项目实测约 0.7 秒；而每次切换项目都会调它，体感上就是「切项目卡一下」。
    统计口径不变，只是把 2 秒内的重复请求复用上一次结果；标注保存后最多滞后
    2 秒，对看板展示没有实际影响。
    """
    now = time.time()
    hit = _STATS_CACHE.get(pid)
    if hit and hit[0] > now:
        return hit[1]
    result = _compute_class_stats_uncached(pid)
    if len(_STATS_CACHE) > 64:
        _STATS_CACHE.clear()   # 防长期运行无限增长
    _STATS_CACHE[pid] = (now + _STATS_TTL, result)
    return result


def _compute_class_stats_uncached(pid: str) -> dict:
    """遍历项目标注文件，返回类别分布与总览指标（纯读，不写盘）。"""
    root = storage.proot(pid)
    classes = sorted(storage.get_classes(pid), key=lambda c: c["id"])
    valid_ids = {c["id"] for c in classes}
    counts = {c["id"]: 0 for c in classes}
    image_sets = {c["id"]: set() for c in classes}
    total_annotations = 0
    invalid_annotations = 0
    annotated_images = set()

    ann_dir = safe_join(root, "annotations")
    if os.path.isdir(ann_dir):
        for fn in os.listdir(ann_dir):
            if not fn.endswith(".json"):
                continue
            data = load_json(os.path.join(ann_dir, fn), {}) or {}
            anns = data.get("annotations") or []
            iid = fn[:-5]
            for a in anns:
                cid = a.get("class_id")
                # 类别已删除 / 历史失效标记：不参与统计
                if cid not in valid_ids or a.get("invalid_class"):
                    invalid_annotations += 1
                    continue
                counts[cid] += 1
                image_sets[cid].add(iid)
                annotated_images.add(iid)
                total_annotations += 1

    total_images = 0
    conn = storage._db(pid)
    try:
        total_images = conn.execute("SELECT COUNT(*) c FROM images").fetchone()["c"]
    finally:
        conn.close()

    list_out = []
    for c in classes:
        n = counts[c["id"]]
        imgs = len(image_sets[c["id"]])
        list_out.append({
            "class_id": c["id"],
            "name": c.get("name", ""),
            "color": c.get("color", "#5b9bd5"),
            "annotations": n,
            "images": imgs,
            "avg_per_image": round(n / imgs, 2) if imgs else 0,
            "share": round(n / total_annotations, 4) if total_annotations else 0,
            "status": _status_of(n),
        })

    max_n = max(counts.values()) if counts else 0
    min_n = min(counts.values()) if counts else 0
    imbalance = round(max_n / (min_n if min_n else 1), 2)
    long_tail = [c["name"] for c in list_out
                 if max_n and c["annotations"] < max_n * LONG_TAIL_RATIO]

    return {
        "classes": list_out,
        "summary": {
            "total_annotations": total_annotations,
            "total_images": total_images,
            "annotated_images": len(annotated_images),
            "classes_count": len(classes),
            "imbalance_ratio": imbalance,
            "long_tail_classes": long_tail,
            "invalid_annotations": invalid_annotations,
        },
    }
