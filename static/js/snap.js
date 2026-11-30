/* 边缘图 + 顶点吸附的纯函数实现（不依赖 DOM，可在 Node 里直接测试）。
   坐标约定：edge.scale = 边缘图像素 / 原图像素；输入输出均为原图像素。 */
(function (global) {
  "use strict";

  /* Sobel 梯度幅值：gray 为 Uint8Array（长度 w*h）。返回 {mag, strong, density}。 */
  function sobelMagnitude(gray, w, h) {
    const mag = new Uint8Array(w * h);
    let strong = 0;
    for (let y = 1; y < h - 1; y++) {
      const row = y * w;
      for (let x = 1; x < w - 1; x++) {
        const i = row + x;
        const p00 = gray[i - w - 1], p01 = gray[i - w], p02 = gray[i - w + 1];
        const p10 = gray[i - 1], p12 = gray[i + 1];
        const p20 = gray[i + w - 1], p21 = gray[i + w], p22 = gray[i + w + 1];
        const gx = -p00 - 2 * p10 - p20 + p02 + 2 * p12 + p22;
        const gy = -p00 - 2 * p01 - p02 + p20 + 2 * p21 + p22;
        // Math.hypot 在 V8 有硬件加速，且避免 gx² 中间值溢出；饱和到 255
        let m = Math.hypot(gx, gy);
        if (m > 255) m = 255;
        mag[i] = m;
        if (m >= 80) strong++;
      }
    }
    return { mag, strong, density: strong / Math.max(1, (w - 2) * (h - 2)) };
  }

  /* 半径内找梯度最强像素。radiusImage 为原图像素半径（调用方用 屏幕半径/缩放 得到）。
     返回 {x, y, magnitude} 或 null（无强边缘）。 */
  function snapPoint(edge, ix, iy, radiusImage, minMag) {
    if (!edge || !edge.data || !(radiusImage > 0)) return null;
    const e = edge;
    const min = minMag == null ? 60 : minMag;
    const r = Math.max(1, radiusImage * e.scale);
    const cx = ix * e.scale, cy = iy * e.scale;
    const x0 = Math.max(1, Math.floor(cx - r)), x1 = Math.min(e.w - 2, Math.ceil(cx + r));
    const y0 = Math.max(1, Math.floor(cy - r)), y1 = Math.min(e.h - 2, Math.ceil(cy + r));
    let best = null, bestScore = -1, bestMag = 0;
    for (let y = y0; y <= y1; y++) {
      const row = y * e.w;
      for (let x = x0; x <= x1; x++) {
        const m = e.data[row + x];
        if (m < min) continue;
        const d = Math.hypot(x - cx, y - cy);
        if (d > r) continue;
        // 强边缘优先，同时用距离做轻微惩罚（避免舍近求远）
        const score = m * (1 - 0.35 * d / r);
        if (score > bestScore) { bestScore = score; best = [x, y]; bestMag = m; }
      }
    }
    if (!best) return null;
    return { x: best[0] / e.scale, y: best[1] / e.scale, magnitude: bestMag };
  }

  const Snap = { sobelMagnitude: sobelMagnitude, snapPoint: snapPoint };
  global.Snap = Snap;
  if (typeof module !== "undefined" && module.exports) module.exports = Snap;
})(typeof window !== "undefined" ? window : globalThis);
