# -*- coding: utf-8 -*-
"""生成示例项目：20 张合成缺陷图（划痕/凹坑/污渍）+ 完整标注 + 两个快照。
用法：python tools/make_sample.py [项目名]（默认"示例项目-工件缺陷"；重复运行会新建项目）"""
import io
import math
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import iojson
import snapshots
import storage
from utils import PROJECTS_ROOT, content_hash_from_bytes, ensure_dirs, new_id

from PIL import Image, ImageDraw

CLASSES = [
    {"id": 0, "name": "scratch", "color": "#5b9bd5"},
    {"id": 1, "name": "dent", "color": "#ed7d31"},
    {"id": 2, "name": "stain", "color": "#70ad47"},
]

random.seed(20261024)


def blob_polygon(cx, cy, r, n=9):
    pts = []
    for i in range(n):
        ang = 2 * math.pi * i / n
        rr = r * random.uniform(0.65, 1.25)
        pts.append([round(cx + rr * math.cos(ang), 1), round(cy + rr * math.sin(ang), 1)])
    return pts


def make_image(idx: int):
    W, H = 800, 600
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    base = random.randint(96, 128)
    d.rectangle([0, 0, W, H], fill=(base, base, base + 4))
    for _ in range(2600):  # 噪点
        x, y = random.randint(0, W - 1), random.randint(0, H - 1)
        v = base + random.randint(-14, 14)
        d.point((x, y), fill=(v, v, v + 2))
    anns = []
    n_obj = random.randint(2, 4)
    for k in range(n_obj):
        kind = random.choice(["scratch", "dent", "stain"])
        cx, cy = random.randint(90, W - 90), random.randint(90, H - 90)
        if kind == "scratch":
            L, w = random.randint(110, 230), random.randint(5, 9)
            ang = random.uniform(0, math.pi)
            x1, y1 = cx - L / 2 * math.cos(ang), cy - L / 2 * math.sin(ang)
            x2, y2 = cx + L / 2 * math.cos(ang), cy + L / 2 * math.sin(ang)
            d.line([(x1, y1), (x2, y2)], fill=(60, 60, 66), width=w)
            bx = min(x1, x2) - w
            by = min(y1, y2) - w
            bw = abs(x2 - x1) + 2 * w
            bh = abs(y2 - y1) + 2 * w
            anns.append({"class_id": 0, "type": "bbox",
                         "data": {"bbox": {"x": round(bx, 1), "y": round(by, 1),
                                           "w": round(bw, 1), "h": round(bh, 1)}}})
        elif kind == "dent":
            rx, ry = random.randint(28, 62), random.randint(20, 46)
            d.ellipse([cx - rx, cy - ry, cx + rx, cy + ry],
                      fill=(base - 26, base - 26, base - 22),
                      outline=(base - 44, base - 44, base - 40), width=3)
            anns.append({"class_id": 1, "type": "bbox",
                         "data": {"bbox": {"x": cx - rx, "y": cy - ry,
                                           "w": 2 * rx, "h": 2 * ry}}})
        else:
            r = random.randint(30, 70)
            pts = blob_polygon(cx, cy, r)
            d.polygon([(p[0], p[1]) for p in pts],
                      fill=(96, 118, 84), outline=(70, 92, 60))
            anns.append({"class_id": 2, "type": "polygon", "data": {"polygon": pts}})
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue(), W, H, anns


def main(name="示例项目-工件缺陷"):
    ensure_dirs()
    proj = storage.create_project(name)
    pid = proj["id"]
    storage.save_classes(pid, CLASSES)
    root = os.path.join(PROJECTS_ROOT, pid)
    groups = ["train"] * 12 + ["val"] * 4 + ["test"] * 4
    random.shuffle(groups)
    tag_pool = ["blur", "small", "night"]
    for idx in range(20):
        data, W, H, anns = make_image(idx)
        h = content_hash_from_bytes(data)
        iojson.write_bytes(os.path.join(root, "images", h + ".jpg"), data)
        th = Image.open(io.BytesIO(data))
        th.thumbnail((320, 320))
        tb = io.BytesIO()
        th.save(tb, "WEBP", quality=80)
        iojson.write_bytes(os.path.join(root, "thumbs", h + ".webp"), tb.getvalue())
        iid = new_id()
        now = time.time() + idx
        storage.insert_image(pid, {"id": iid, "filename": h + ".jpg",
                                   "orig_name": f"sample_{idx:02d}.jpg", "hash": h,
                                   "width": W, "height": H, "size": len(data),
                                   "created_at": now})
        full = [{**a, "id": new_id(), "source": "manual", "confidence": None,
                 "reviewed": idx % 3 != 0, "created_at": now + k * 0.01}
                for k, a in enumerate(anns)]
        storage.save_annotations(pid, iid, full, 1)
        storage.update_image(pid, iid, group_id=groups[idx])
        if idx % 5 == 0:
            storage.set_image_tags(pid, iid, [random.choice(tag_pool)])
    print(f"已生成 20 张示例图片 → 项目 {pid}")

    # 快照 A：标注完成时点
    snapshots.create_snapshot(pid, "初始标注完成", "20 张全量标注后的基线")
    # 之后做一批修改（供差异对比与回退验证）
    ids = storage.all_image_ids(pid)
    d = storage.get_annotations(pid, ids[0])
    if d.get("annotations"):
        d["annotations"][0]["class_id"] = 1  # 改类别
        storage.save_annotations(pid, ids[0], d["annotations"], d["version"])
    storage.update_image(pid, ids[1], group_id="val")   # 改分组
    storage.set_image_tags(pid, ids[2], ["review"])
    storage.delete_image(pid, ids[-1])                   # 删除一张（进隔离区）
    # 快照 B：修订后状态
    snapshots.create_snapshot(pid, "修订版", "改类别+改分组+删1张之后的快照")
    print("已创建两个快照：初始标注完成 / 修订版")
    print(f"示例项目完成：data/projects/{pid}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "示例项目-工件缺陷")
