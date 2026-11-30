# -*- coding: utf-8 -*-
"""掩码 ↔ 多边形互转（COCO 列主序 RLE）。

用途：导入 COCO 的像素级分割（`segmentation` 为 RLE 字典）时，把游程解码成
二值掩码，再取最大外轮廓近似成多边形，落到现有 polygon 标注模型上。

已知边界：多边形只保留最大外轮廓，**孔洞与不相交的碎片会被填平/丢弃**——
这是"多边形是一等数据"的固有限制，接入真正的掩码类型后才能无损保留。
"""
import numpy as np

MAX_POLY_POINTS = 200


def rle_decode(counts, h: int, w: int) -> np.ndarray:
    """COCO 列主序游程 → (h, w) 的 uint8 掩码（0/1）。

    counts 支持 list / np.ndarray / {"counts": [...]}；压缩字符串形式
    （COCO 的 LEB128）不支持，调用方应捕获 ValueError 并降级。
    """
    if isinstance(counts, dict):
        counts = counts.get("counts")
    if counts is None:
        raise ValueError("RLE 缺少 counts 字段")
    if isinstance(counts, str):
        raise ValueError("不支持压缩字符串形式的 RLE counts")
    c = np.asarray(counts, dtype=np.int64).ravel()
    h, w = int(h), int(w)
    total = h * w
    if c.size == 0:
        raise ValueError("RLE 游程为空")
    if int(c.sum()) != total:
        raise ValueError(f"RLE 游程总长 {int(c.sum())} 与尺寸 {w}×{h} 不符")
    flat = np.zeros(total, dtype=np.uint8)
    pos, val = 0, 0
    for run in c:
        run = int(run)
        if run > 0 and val:
            flat[pos:pos + run] = 1
        pos += run
        val ^= 1
    # COCO 的游程按列优先展开
    return flat.reshape((h, w), order="F")


def rle_encode(mask: np.ndarray) -> list:
    """(h, w) 0/1 掩码 → COCO 列主序游程（与 rle_decode 互逆）。"""
    flat = (np.asarray(mask) > 0).astype(np.uint8).flatten(order="F")
    if flat.size == 0:
        return []
    bounds = np.concatenate(([0], np.flatnonzero(np.diff(flat)) + 1, [flat.size]))
    counts = np.diff(bounds)
    if flat[0] == 1:
        counts = np.concatenate(([0], counts))
    return [int(c) for c in counts]


def resize_mask(mask: np.ndarray, w: int, h: int) -> np.ndarray:
    """最近邻缩放到目标尺寸（掩码缩放不能用插值，否则会出现 0/1 之间的值）。"""
    import cv2
    if mask.shape[1] == w and mask.shape[0] == h:
        return mask
    return cv2.resize(mask.astype(np.uint8), (int(w), int(h)), interpolation=cv2.INTER_NEAREST)


def mask_area(mask: np.ndarray) -> int:
    return int(np.count_nonzero(mask))


def bbox_from_mask(mask: np.ndarray):
    """返回 [x, y, w, h]（像素）；空掩码返回 None。"""
    ys, xs = np.nonzero(mask)
    if xs.size == 0:
        return None
    x0, x1 = int(xs.min()), int(xs.max())
    y0, y1 = int(ys.min()), int(ys.max())
    return [float(x0), float(y0), float(x1 - x0 + 1), float(y1 - y0 + 1)]


def polygon_from_mask(mask: np.ndarray, max_points: int = MAX_POLY_POINTS) -> list:
    """取最大外轮廓并近似为多边形（像素坐标）。无法取轮廓时返回 []。"""
    try:
        import cv2
    except ImportError as e:
        # 不要静默 return []：上层会误报「轮廓过小」，掩盖真正的依赖缺失
        raise RuntimeError("未安装 opencv-python，无法把掩码转成多边形（pip install opencv-python）") from e
    m = (np.asarray(mask).astype(np.uint8) * 255)
    if m.ndim != 2:
        return []
    cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return []
    c = max(cnts, key=cv2.contourArea)
    if cv2.contourArea(c) < 1.0:
        return []
    peri = cv2.arcLength(c, True)
    approx = cv2.approxPolyDP(c, max(0.002 * peri, 0.5), True).reshape(-1, 2)
    pts = [[float(x), float(y)] for x, y in approx]
    if len(pts) > max_points:
        step = int(np.ceil(len(pts) / max_points))
        pts = pts[::step]
    return pts if len(pts) >= 3 else []


def polygon_from_rle(counts, h: int, w: int, max_points: int = MAX_POLY_POINTS) -> list:
    """RLE 直通多边形：解码 + 取轮廓。异常时返回 []。"""
    try:
        mask = rle_decode(counts, h, w)
    except ValueError:
        return []
    return polygon_from_mask(mask, max_points)

# ---------- 存储格式：base64(uint32 小端) 的列主序游程 ----------
# 为什么不用 zlib：浏览器侧没有内置 zlib，用 CompressionStream 会引入异步渲染；
# uint32 打包后 base64 已足够紧凑（约 5.3 字符/游程），且前后端对称实现只有几行。

def pack_counts(counts) -> str:
    """游程 → base64 字符串（标注 JSON 里的 data.mask.rle）。"""
    import base64
    arr = np.asarray(counts, dtype="<u4")
    return base64.b64encode(arr.tobytes()).decode("ascii")


def unpack_counts(b64: str) -> list:
    """base64 字符串 → 游程列表。"""
    import base64
    raw = base64.b64decode((b64 or "").encode("ascii"))
    if len(raw) % 4 != 0:
        raise ValueError("掩码游程长度不是 4 的倍数")
    return np.frombuffer(raw, dtype="<u4").astype(np.int64).tolist()


def mask_from_b64(b64: str, h: int, w: int) -> np.ndarray:
    """标注里的掩码 → (h, w) 0/1 掩码。"""
    return rle_decode(unpack_counts(b64), h, w)


def polygon_from_b64(b64: str, h: int, w: int, max_points: int = MAX_POLY_POINTS) -> list:
    """标注里的掩码 → 最大外轮廓多边形（导出降级用）。异常返回 []。"""
    try:
        return polygon_from_mask(mask_from_b64(b64, h, w), max_points)
    except (ValueError, RuntimeError):
        return []
