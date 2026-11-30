# -*- coding: utf-8 -*-
"""主动学习不确定度：批推理 vs 逐张推理 的吞吐对比（写 evidence/perf_uncertainty_batch.txt）。"""
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8")

import inference  # noqa: E402

N = int(os.environ.get("BENCH_N", "48"))
BATCH = int(os.environ.get("BENCH_BATCH", "8"))
WEIGHTS = os.path.join(ROOT, "weights", "yolo11n.pt")

if not os.path.isfile(WEIGHTS):
    raise SystemExit("缺少权重：%s（先跑 python download_weights.py yolo11n.pt）" % WEIGHTS)


def make_images(n, folder):
    from PIL import Image, ImageDraw
    paths = []
    for i in range(n):
        im = Image.new("RGB", (960, 640), (26 + i % 7 * 12, 40 + i % 5 * 9, 60))
        d = ImageDraw.Draw(im)
        for k in range(3):
            x = 60 + (i * 37 + k * 211) % 700
            y = 40 + (i * 53 + k * 97) % 420
            d.rectangle([x, y, x + 120, y + 90], outline=(220, 220, 220), width=3)
        p = os.path.join(folder, "b%03d.jpg" % i)
        im.save(p, quality=88)
        paths.append(p)
    return paths


def main():
    tmp = tempfile.mkdtemp(prefix="bench_unc_")
    paths = make_images(N, tmp)

    t0 = time.time()
    inference.yolo_uncertainty(paths[0], WEIGHTS)   # 预热（含模型加载）
    warm = time.time() - t0

    t0 = time.time()
    serial = [inference.yolo_uncertainty(p, WEIGHTS) for p in paths]
    t_serial = time.time() - t0

    t0 = time.time()
    batched = inference.yolo_uncertainty_batch(paths, WEIGHTS, batch_size=BATCH)
    t_batch = time.time() - t0

    # 一致性：两种方式对同一张图应给出相同的不确定度
    diff = max(abs(a["score"] - b["score"]) for a, b in zip(serial, batched))
    det_diff = [abs(a["detections"] - b["detections"]) for a, b in zip(serial, batched)]

    lines = [
        "主动学习不确定度 · 批推理基准（%s）" % time.strftime("%Y-%m-%d %H:%M:%S"),
        "权重：%s · 图片：%d 张 960×640 · batch=%d · 设备：%s" % (
            os.path.basename(WEIGHTS), N, BATCH, inference.inference_device()),
        "首次加载（含预热）：%.2f s" % warm,
        "逐张推理：%.2f s（%.3f s/张）" % (t_serial, t_serial / N),
        "批推理：  %.2f s（%.3f s/张）" % (t_batch, t_batch / N),
        "加速比：%.2f×" % (t_serial / t_batch if t_batch else 0),
        "两种方式 score 最大偏差：%.6f · 检出数最大差异：%d" % (diff, max(det_diff)),
    ]
    out = "\n".join(lines)
    print(out)
    with open(os.path.join(ROOT, "evidence", "perf_uncertainty_batch.txt"), "w",
              encoding="utf-8") as f:
        f.write(out + "\n")


main()
