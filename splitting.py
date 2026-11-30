# -*- coding: utf-8 -*-
"""自动划分：固定随机种子可复现；三种模式（仅未分组 / 全量 / 按类别分层）。"""
import random
import time

import storage


def auto_split(pid: str, mode: str, seed: str, ratios: list) -> dict:
    if mode not in ("ungrouped", "all", "stratified"):
        raise ValueError("未知划分模式")
    ratios = [float(r) for r in (ratios or [0.7, 0.2, 0.1])]
    if len(ratios) != 3 or abs(sum(ratios) - 1) > 0.01 or min(ratios) <= 0:
        raise ValueError("比例需为三项且和为 1")

    conn = storage._db(pid)
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, group_id FROM images ORDER BY created_at")]
    finally:
        conn.close()
    if len(rows) < 10:
        raise ValueError(f"图片总数 {len(rows)} < 10，为避免划分失真已禁止自动划分")

    if mode == "ungrouped":
        pool = [r["id"] for r in rows if r["group_id"] == "default"]
    else:
        pool = [r["id"] for r in rows]

    def assign(ids):
        # 注：此处使用种子化 PRNG 是规格要求（固定种子 → 划分结果可复现），
        # 非加密用途，无需密码学随机源。
        rnd = random.Random(f"{seed}:{len(ids)}")
        ids = list(ids)
        rnd.shuffle(ids)
        n = len(ids)
        n_train = round(n * ratios[0])
        n_val = round(n * ratios[1])
        result = {}
        for i, iid in enumerate(ids[:n_train]):
            result[iid] = "train"
        for i, iid in enumerate(ids[n_train:n_train + n_val]):
            result[iid] = "val"
        for iid in ids[n_train + n_val:]:
            result[iid] = "test"
        return result

    if mode == "stratified":
        by_cls = {}
        for r in rows:
            if r["id"] not in pool:
                continue
            data = storage.get_annotations(pid, r["id"])
            cls = tuple(sorted({a.get("class_id") for a in data.get("annotations", [])
                                if isinstance(a.get("class_id"), int)})) or (-1,)
            by_cls.setdefault(cls, []).append(r["id"])
        final = {}
        for cls_ids in sorted(by_cls, key=str):
            final.update(assign(by_cls[cls_ids]))
    else:
        final = assign(pool)

    if final:
        conn = storage._db(pid)
        try:
            conn.executemany("UPDATE images SET group_id=?, updated_at=? WHERE id=?",
                             [(g, time.time(), iid) for iid, g in final.items()])
            conn.commit()
        finally:
            conn.close()
    counts = {g: 0 for g in ("train", "val", "test")}
    for g in final.values():
        counts[g] += 1
    return {"counts": counts, "total": len(final),
            "skipped": len(rows) - len(final) if mode == "ungrouped" else 0}
