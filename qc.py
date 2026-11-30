# -*- coding: utf-8 -*-
"""模型交叉质检（单人场景的「第二双眼睛」）。

核心思路：把「模型预标注的结果」与「人工最终标注的结果」做逐项比对，
自动识别四类典型问题：
  - missed     漏标：模型检出、但人工最终标注里没有对应目标（可能人工漏画）
  - false_pos  误标：人工画了、但模型在同一区域什么都没检出（可能人工多画/误标）
  - wrong_class 错类别：同一目标模型判为 A 类、人工判为 B 类
  - drift      边界漂移：同一目标两边都标了、但 IoU 偏低（边界/位置差异大，可能有一方不准）

设计原则（严格遵循项目约定）：
  - 纯只读：本模块不写任何标注数据，只产出「需复核清单」。
  - 坐标一律原图像素（比对在存储坐标上直接进行，不做任何归一化）。
  - 不依赖模型运行状态：比对的对象是「已落盘的标注记录」，source 字段区分来源。
    source ∈ {yolo, api, yolo_world, yoloe, import} 视为「模型侧」，
    source ∈ {manual, review}（或 reviewed=True 的人工结果）视为「人工侧」。

比对对象选择：
  一张图可能存在多轮预标注（replace 会删旧模型结果、merge 会保留）。
  这里把「模型侧 = 当前标注里 source 属模型的所有项」，
      「人工侧 = source 属人工 或 reviewed=True 的所有项」。
  若一张图没有任何模型侧标注（纯人工标注），则该图无可比对对象，跳过并计入
  no_reference（可在 UI 上提示「此图未经模型预标注，无法交叉质检」）。

输出结构（供前端渲染质检面板）：
  { image_id, image_name,
    model_count, human_count,
    issues: [
      { kind, severity, class_id, class_name, model_box, human_box, iou, detail }
    ], ... }
"""
import logging

log = logging.getLogger("autolabel.qc")

# 模型侧来源（预标注 / 导入的标注，视为「机器的判断」）
MODEL_SOURCES = {"yolo", "api", "yolo_world", "yoloe", "import"}
# 人工侧来源
HUMAN_SOURCES = {"manual", "review"}

# 匹配阈值：IoU 高于该值认为「是同一个目标」（用于配对模型侧与人工侧）。
# 取 0.2：小目标（50×50）平移 20px 时 IoU 已跌到 ~0.22，若阈值更高会把「粗糙但同类同位置」的
# 匹配漏掉，误判成 missed+false_pos。真正的漏标/误标是位置完全无关（IoU≈0）。
# 边界是否漂移由 _is_drift 用中心偏移比例判定，与匹配阈值解耦。
MATCH_IOU = 0.2
# 漂移判定不只看 IoU（对小目标不公平：50×50 平移 10px IoU 就掉到 0.47，
# 但 500×500 平移 10px IoU 仍 ≈0.96），改用「中心点偏移相对尺寸」度量：
# 中心偏移超过短边的该比例 → 认为边界漂移，需人工复核。
DRIFT_CENTER_RATIO = 0.25


def _bbox(a: dict):
    """取标注的外接框（原图像素），返回 [x, y, w, h] 或 None。"""
    t = a.get("type")
    data = a.get("data") or {}
    if t in ("bbox", "ellipse", "mask"):
        b = data.get("bbox")
        if b and b.get("w"):
            return [float(b["x"]), float(b["y"]), float(b["w"]), float(b["h"])]
        if t == "mask":
            # 掩码缺外接框时用 RLE 反算（与 exporters.ann_bbox 行为一致）
            try:
                import maskops
                m = data.get("mask") or {}
                mask = maskops.mask_from_b64(m.get("rle"), int(m.get("h") or 0),
                                             int(m.get("w") or 0))
                return maskops.bbox_from_mask(mask)
            except Exception:
                return None
        return None
    if t == "polygon":
        pts = data.get("polygon") or []
        if not pts:
            return None
        xs = [float(p[0]) for p in pts]
        ys = [float(p[1]) for p in pts]
        return [min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)]
    return None


def _iou(a: list, b: list) -> float:
    """两个 [x,y,w,h] 的 IoU（原图像素坐标，无需归一化）。"""
    ax1, ay1, ax2, ay2 = a[0], a[1], a[0] + a[2], a[1] + a[3]
    bx1, by1, bx2, by2 = b[0], b[1], b[0] + b[2], b[1] + b[3]
    iw = max(0.0, min(ax2, bx2) - max(ax1, bx1))
    ih = max(0.0, min(ay2, by2) - max(ay1, by1))
    inter = iw * ih
    ua = max(0.0, a[2]) * max(0.0, a[3]) + max(0.0, b[2]) * max(0.0, b[3]) - inter
    return inter / ua if ua > 0 else 0.0


def _is_drift(a: list, b: list) -> bool:
    """判断两个「已确认同一目标」的框是否边界漂移。

    不用 IoU 阈值（对小目标不公平），改用「中心点偏移 / 短边」的比值：
    中心点偏移超过短边的 DRIFT_CENTER_RATIO → 认为边界漂移需复核。
    50×50 平移 10px → 中心偏移 10 / 50 = 0.20 < 0.25 → 不算漂移；
    平移 15px → 15 / 50 = 0.30 > 0.25 → 算漂移。对大目标同样公平（按短边比例）。
    """
    acx, acy = a[0] + a[2] / 2.0, a[1] + a[3] / 2.0
    bcx, bcy = b[0] + b[2] / 2.0, b[1] + b[3] / 2.0
    center_dx = abs(acx - bcx)
    center_dy = abs(acy - bcy)
    # 短边：取两个框各自短边中较小的一个作为归一化基准
    short = min(a[2], a[3], b[2], b[3])
    if short <= 0:
        return False
    return max(center_dx, center_dy) / short > DRIFT_CENTER_RATIO


def _split_sides(annotations: list) -> tuple:
    """把一张图的标注拆成 (模型侧, 人工侧)。

    优先级：reviewed=True 的人工结果优先归人工侧；
    否则按 source 字段归类。source 缺失时视为人工（历史数据默认 manual）。
    """
    model, human = [], []
    for a in annotations:
        src = a.get("source", "manual")
        if a.get("reviewed"):
            human.append(a)
        elif src in MODEL_SOURCES:
            model.append(a)
        else:
            human.append(a)
    return model, human


def qc_image(annotations: list, classes: list, width: int, height: int,
             image_id: str = "", image_name: str = "") -> dict:
    """对单张图做交叉质检，返回 issue 列表 + 统计。

    classes: [{id, name}]（用于把 class_id 换成可读类别名）。
    """
    id2name = {c["id"]: c.get("name", "") for c in classes}
    model, human = _split_sides(annotations)
    issues = []

    # 无可比对对象：纯人工标注的图跳过（返回 no_reference 标记）
    if not model:
        return {
            "image_id": image_id, "image_name": image_name,
            "model_count": 0, "human_count": len(human),
            "issues": [], "skippable": True,
        }

    # 预处理外接框（丢弃取不到框的标注，如空 polygon）
    m_boxes = []
    for a in model:
        bb = _bbox(a)
        if bb:
            m_boxes.append({"ann": a, "bbox": bb})
    h_boxes = []
    for a in human:
        bb = _bbox(a)
        if bb:
            h_boxes.append({"ann": a, "bbox": bb})

    # 全局贪心匹配（跨类别）：先按 IoU 把「模型侧 ↔ 人工侧」配对，再按类别是否一致分类。
    # 这样能正确区分四种情况：
    #   同类匹配（IoU 高）→ 正常（再判 drift）
    #   异类匹配（IoU 高）→ wrong_class
    #   模型侧无匹配 → missed（模型检出、人工没有）
    #   人工侧无匹配 → false_pos（人工标了、模型没有）
    m_matched = [False] * len(m_boxes)
    h_matched = [False] * len(h_boxes)
    # 用「(模型 idx, 人工 idx, iou)」贪心：每次取当前最高 IoU 的未匹配对
    pairs = []
    for mi in range(len(m_boxes)):
        for hj in range(len(h_boxes)):
            pairs.append((mi, hj, _iou(m_boxes[mi]["bbox"], h_boxes[hj]["bbox"])))
    pairs.sort(key=lambda p: p[2], reverse=True)

    for mi, hj, iou in pairs:
        if iou < MATCH_IOU:
            break  # 已按 IoU 降序，后面都低于阈值
        if m_matched[mi] or h_matched[hj]:
            continue
        m_matched[mi] = True
        h_matched[hj] = True
        m_ann, h_ann = m_boxes[mi]["ann"], h_boxes[hj]["ann"]
        m_bb, h_bb = m_boxes[mi]["bbox"], h_boxes[hj]["bbox"]
        if m_ann.get("class_id") != h_ann.get("class_id"):
            # 同一目标、类别不一致 → 错类别
            issues.append(_issue("wrong_class", "warn", m_ann, m_bb, h_ann, h_bb, iou,
                                 id2name,
                                 "同一目标模型判为「%s」、人工判为「%s」，请确认类别" % (
                                     id2name.get(m_ann.get("class_id"), "?"),
                                     id2name.get(h_ann.get("class_id"), "?"))))
        elif _is_drift(m_bb, h_bb):
            # 同类同目标、但边界差异大 → 边界漂移
            issues.append(_issue("drift", "warn", m_ann, m_bb, h_ann, h_bb, iou,
                                 id2name,
                                 "模型与人工都标了该目标，但边界差异较大（IoU %.2f），请复核边界" % iou))

    # 模型侧未匹配项 → 漏标（模型检出、人工没有）
    for mi in range(len(m_boxes)):
        if not m_matched[mi]:
            a = m_boxes[mi]
            issues.append(_issue("missed", "error", a["ann"], a["bbox"], None, None, 0.0,
                                 id2name, "模型检出了该目标，但人工标注中未找到对应项（可能漏标）"))

    # 人工侧未匹配项 → 误标（人工标了、模型没有）
    for hj in range(len(h_boxes)):
        if not h_matched[hj]:
            a = h_boxes[hj]
            issues.append(_issue("false_pos", "warn", None, None, a["ann"], a["bbox"], 0.0,
                                 id2name,
                                 "人工标注了该目标，但模型未检出（可能是误标，也可能是模型漏检，请确认）"))

    # 严重度排序：error 在前，warn 在后
    issues.sort(key=lambda i: (0 if i["severity"] == "error" else 1, i["kind"]))
    return {
        "image_id": image_id, "image_name": image_name,
        "model_count": len(model), "human_count": len(human),
        "issues": issues, "skippable": False,
    }


def _issue(kind, severity, model_ann, model_box, human_ann, human_box, iou,
           id2name, detail):
    cid = (model_ann or human_ann).get("class_id")
    return {
        "kind": kind,
        "severity": severity,
        "class_id": cid,
        "class_name": id2name.get(cid, ""),
        "model_box": model_box,
        "human_box": human_box,
        "iou": round(iou, 3),
        "detail": detail,
    }


def qc_project(pid: str, storage, image_ids: list = None) -> dict:
    """对一个项目（或指定图片子集）做交叉质检，返回汇总 + 逐图明细。

    纯只读，不写盘。image_ids 为空时遍历全项目。
    """
    classes = storage.get_classes(pid)
    if image_ids is None:
        image_ids = storage.all_image_ids(pid)

    per_image = []
    kind_count = {"missed": 0, "false_pos": 0, "wrong_class": 0, "drift": 0}
    error_count = warn_count = 0
    reference_count = 0   # 有模型侧参照、可参与比对的图数
    skipped = 0           # 无模型参照、跳过的图数

    for iid in image_ids:
        img = storage.get_image(pid, iid)
        if not img:
            continue
        data = storage.get_annotations(pid, iid)
        anns = data.get("annotations", [])
        r = qc_image(anns, classes, img["width"], img["height"],
                     image_id=iid, image_name=img.get("orig_name", ""))
        if r.get("skippable"):
            skipped += 1
            continue
        reference_count += 1
        for iss in r["issues"]:
            kind_count[iss["kind"]] = kind_count.get(iss["kind"], 0) + 1
            if iss["severity"] == "error":
                error_count += 1
            else:
                warn_count += 1
        if r["issues"]:
            per_image.append(r)

    # 有问题的图排前面（问题多的优先）
    per_image.sort(key=lambda r: len(r["issues"]), reverse=True)
    return {
        "reference_images": reference_count,
        "skipped_images": skipped,
        "total_images": reference_count + skipped,
        "kind_count": kind_count,
        "error_count": error_count,
        "warn_count": warn_count,
        "issues": per_image,
    }
