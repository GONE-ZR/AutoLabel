/* 画布标注引擎：contain 视口、滚轮/双指缩放、平移、矩形/多边形/顶点编辑工具、
   命令式撤销栈（手势级合并，上限 100 步）、触屏适配（顶点命中 24px）、客户端校验镜像。 */
"use strict";

/* 与后端 validation.py 对齐的客户端快速校验（用于画布实时红框） */
const VC = {
  segIntersect(p1, p2, p3, p4) {
    const cross = (o, a, b) => (a[0]-o[0])*(b[1]-o[1]) - (a[1]-o[1])*(b[0]-o[0]);
    const d1 = cross(p3,p4,p1), d2 = cross(p3,p4,p2), d3 = cross(p1,p2,p3), d4 = cross(p1,p2,p4);
    return ((d1>0)!==(d2>0)) && ((d3>0)!==(d4>0));
  },
  selfIntersects(pts) {
    const n = pts.length;
    if (n < 4) return false;
    for (let i=0;i<n;i++) {
      const a1 = pts[i], a2 = pts[(i+1)%n];
      for (let j=i+2;j<n;j++) {
        if (i===0 && j===n-1) continue;
        if (VC.segIntersect(a1,a2,pts[j],pts[(j+1)%n])) return true;
      }
    }
    return false;
  },
  issues(a, classes, W, H) {
    const out = [];
    const validIds = new Set(classes.map(c=>c.id));
    if (!validIds.has(a.class_id) || a.invalid_class) out.push("invalid_class");
    if (a.type === "bbox" || a.type === "rect") {
      const b = a.data.bbox || {};
      if (b.w <= 0 || b.h <= 0) out.push("zero_size");
      if (b.x < 0 || b.y < 0 || b.x+b.w > W+0.5 || b.y+b.h > H+0.5) out.push("out_of_bounds");
    } else if (a.type === "ellipse") {
      // 椭圆与其外接矩形同构：data.bbox 即外接框（导出时可退化为框或近似多边形）
      const b = a.data.bbox;
      if (!b || b.w <= 0 || b.h <= 0) out.push("zero_size");
      else if (b.x < 0 || b.y < 0 || b.x+b.w > W+0.5 || b.y+b.h > H+0.5) out.push("out_of_bounds");
    } else if (a.type === "polygon") {
      const pts = a.data.polygon;
      if (!pts || pts.length < 3) out.push("few_vertices");
      else {
        if (pts.some(p=>p[0]<0||p[1]<0||p[0]>W+0.5||p[1]>H+0.5)) out.push("out_of_bounds");
        if (VC.selfIntersects(pts.map(p=>[+p[0],+p[1]]))) out.push("self_intersect");
      }
    }
    return out;
  },
};

class Editor {
  constructor(canvas, opts = {}) {
    window.__ed = this;   // 排障用：万一渲染异常，可在控制台直接看编辑器状态
    this.cv = canvas;
    this.ctx = canvas.getContext("2d");
    this.opts = opts;
    this.anns = [];
    this.classes = [];
    this.activeClass = 0;
    this.tool = "select";
    this.sel = null;            // 选中标注 id（主选中）
    this.multi = new Set();     // 多选（含主选中）
    this.hover = null;
    this.imageId = null;
    this.projectId = null;
    this.clipboard = null;      // {w,h,imageId,items}
    this._pasteCount = 0;       // 同图连续粘贴的级联偏移计数
    this.classMemory = { rect: 0, ellipse: 0, polygon: 0 };
    this.view = { scale: 1, tx: 0, ty: 0, fitScale: 1 };
    this.img = null; this.imgW = 0; this.imgH = 0;
    this.cfg = { numbering: true, numSize: 14, numColor: "", mode: "per_image", lowConfTh: 0.6,
                 snapRadius: 12, continuous: true };
    this.undoStack = []; this.redoStack = [];
    this._drawing = null;       // {type:'rect'|'polygon', ...}
    this._drag = null;          // 手势状态
    this._pointers = new Map(); // 活动指针（双指缩放）
    this._spaceDown = false;
    this._rafPending = false;
    this._destroyed = false;
    this._edge = null;          // {data,w,h,scale,density} 边缘图
    this._edgeKey = "";
    this._edgeBuilding = false;
    this._snapGlow = null;      // {annId, vi} 当前吸附中的顶点
    this._selVertex = null;     // {ann, vi} 当前选中的顶点（供「删除点」按钮使用）
    this._sam = { points: [], labels: [], box: null, polygon: null, score: null,
                  loading: false, error: "", elapsed: null };
    this._samBoxStart = null;
    this._samBoxCur = null;
    this._bindEvents();
    this._resizeObserver = new ResizeObserver(() => this._resize());
    this._resizeObserver.observe(canvas.parentElement);
    this._resize();
  }

  destroy() {
    this._destroyed = true;
    this._resizeObserver.disconnect();
    this._unbindEvents();
  }

  // ---------- 数据 ----------
  /** 只替换标注、不动图片与视图。
   *
   *  合并重复框这类「图没变、只是标注变少」的场景必须走这里：
   *  以前图省事复用 setImage(重新加载同一张图)，会先清屏再等 onload 重绘，
   *  中间那一帧就是「旧图还在、新标注已经画上」的混合态 —— 用户截图里
   *  「只标了一个框却看到一堆框」的观感有一部分就是这么来的。
   */
  replaceAnnotations(annotations, keepSelection) {
    const keep = keepSelection ? this.sel : null;
    this.anns = (annotations || []).map((a) => {
      if (!a) return a;
      for (const k of Object.keys(a)) if (k.charAt(0) === "_") delete a[k];
      if (!a.id) a.id = crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2);
      if (a.type === "rect" || a.type === "circle") return { ...a, type: "bbox" };
      return { ...a };
    });
    this.sel = this.anns.some((a) => a.id === keep) ? keep : null;
    this.hover = null;
    this.multi.clear();
    this._drawing = null;
    this.undoStack = []; this.redoStack = [];
    this._issueCache = new WeakMap();
    this.requestRender();
    return this.anns;
  }

  setImage(src, w, h, annotations, imageId) {
    this.imgW = w; this.imgH = h;
    this.imageId = imageId || null;
    const loadSeq = (this._loadSeq = (this._loadSeq || 0) + 1);  // 代次：旧图回调迟到则丢弃
    // 归一化历史遗留的类型别名（rect→bbox），避免旧数据进入渲染/命中/校验分支时
    // 取到不存在的 data.polygon 而抛 "reading 'forEach'"。
    this.anns = (annotations || []).map((a) => {
      if (!a) return a;
      // 剥离历史落盘时混入的内部字段（旧数据 _paintCanvas 是 {}，渲染会崩）
      for (const k of Object.keys(a)) if (k.charAt(0) === "_") delete a[k];
      if (!a.id) a.id = crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2);
      if (a.type === "rect" || a.type === "circle") return { ...a, type: "bbox" };
      return a;
    });
    this.sel = null; this.hover = null; this.multi.clear();
    this._pasteCount = 0;
    this._drawing = null;
    this.undoStack = []; this.redoStack = [];
    this._issueCache = new WeakMap();
    this._imgError = "";
    this._imgLoading = true;
    // 关键：必须把旧图置空。否则下面的 fit()/requestRender() 会用「上一张图」配上
    // 「这一张的标注」去画——切图、合并重复框后看到的残影就是这么来的
    // （旧框还留在画布上，新框已经画上去，看起来像标注被复制了一堆）。
    this.img = null;
    this._edge = null; this._edgeKey = ""; this._snapGlow = null;
    this._sam = { points: [], labels: [], box: null, polygon: null, score: null,
                  loading: false, error: "", elapsed: null };
    this._samBoxStart = null; this._samBoxCur = null;
    const im = new Image();
    im.onload = () => {
      if (loadSeq !== this._loadSeq) return;   // 已被更新的 setImage 取代，丢弃旧图
      this.img = im;
      this._imgLoading = false;
      this.fit();
      this.requestRender();
      this._buildEdgeMap(src);
    };
    im.onerror = () => {
      if (loadSeq !== this._loadSeq) return;
      // 降采样地址失败时回退原图地址再试一次，避免「显示缓存缺失」导致整张打不开
      if (src.includes("variant=display")) {
        const retry = new Image();
        retry.onload = () => {
          if (loadSeq !== this._loadSeq) return;
          this.img = retry;
          this._imgLoading = false;
          this.fit();
          this.requestRender();
          this._buildEdgeMap(src);
        };
        retry.onerror = () => { if (loadSeq === this._loadSeq) this._failImage(src); };
        retry.src = src.split("?")[0];
        return;
      }
      this._failImage(src);
    };
    im.src = src;
    this.fit();
    this._render();          // 立即清屏，别等下一帧（缓存命中时 onload 回调和 RAF 的先后不可控）
    this.requestRender();
  }

  _failImage(src) {
    // 加载失败必须显式告知，否则画布一片空白且控制台无提示
    this.img = null;
    this._imgLoading = false;
    this._imgError = "图片加载失败（文件可能缺失或会话已过期）";
    this.requestRender();
    if (this.opts.onImageError) this.opts.onImageError(src);
  }

  setClasses(classes) { this.classes = classes || []; this.requestRender(); }

  // ---------- 类别记忆 / 多选 / 剪贴板 / 锁定 ----------
  _memoryKey() {
    return "al-class-memory:" + (this.projectId || "default");
  }
  _classKeyForTool(tool) {
    const t = tool || this.tool;
    if (t === "rect") return "rect";
    if (t === "ellipse") return "ellipse";
    if (t === "polygon" || t === "sam") return "polygon";
    return null;   // 选择/移动/编辑/删除不属于绘图工具，不更新记忆
  }
  _loadMemory() {
    try {
      const raw = localStorage.getItem(this._memoryKey());
      const obj = raw ? JSON.parse(raw) : null;
      if (obj && typeof obj === "object") {
        const valid = new Set((this.classes || []).map((c) => c.id));
        for (const k of Object.keys(this.classMemory)) {
          if (Number.isInteger(obj[k]) && valid.has(obj[k])) this.classMemory[k] = obj[k];
        }
      }
    } catch (e) { /* 忽略损坏的本地记忆 */ }
    const key = this._classKeyForTool();
    const cur = key ? this.classMemory[key] : null;
    if (Number.isInteger(cur) && (this.classes || []).some((c) => c.id === cur)) {
      this.activeClass = cur;
    }
  }
  _saveMemory() {
    try { localStorage.setItem(this._memoryKey(), JSON.stringify(this.classMemory)); }
    catch (e) { /* 忽略配额/隐私模式 */ }
  }
  setProject(pid) {
    this.projectId = pid || null;
    this.classMemory = { rect: this.activeClass, ellipse: this.activeClass, polygon: this.activeClass };
    this._loadMemory();
    this.requestRender();
  }
  setActiveClass(cid, remember = true) {
    const num = Number(cid);
    if (!Number.isInteger(num)) return;
    this.activeClass = num;
    if (typeof this.onActiveClassChange === "function") this.onActiveClassChange(num);
    if (remember) {
      const key = this._classKeyForTool();
      if (key) {
        this.classMemory[key] = num;
        this._saveMemory();
      }
    }
    this.requestRender();
  }
  setSelection(ids, primary) {
    const valid = new Set(this.anns.map((a) => a.id));
    this.multi = new Set((ids || []).filter((id) => valid.has(id)));
    this.sel = primary && valid.has(primary) ? primary : (this.multi.size ? [...this.multi][this.multi.size - 1] : null);
    if (this.sel) this.multi.add(this.sel);
    this._notifySelect();
    this.requestRender();
  }
  selectedAnns() {
    if (!this.multi.size && this.sel) return this.anns.filter((a) => a.id === this.sel);
    return this.anns.filter((a) => this.multi.has(a.id));
  }
  copySelection() {
    const items = this.selectedAnns();
    if (!items.length) {
      UI.toast("没有选中标注，先点选或 Ctrl+点击多选", "warn", 2600);
      return;
    }
    this.clipboard = {
      w: this.imgW, h: this.imgH, imageId: this.imageId,
      items: JSON.parse(JSON.stringify(items, Editor._skipInternal)),
    };
    this._pasteCount = 0;
    UI.toast(`已复制 ${items.length} 个标注`, "success", 1800);
  }
  pasteClipboard() {
    const clip = this.clipboard;
    if (!clip || !clip.items || !clip.items.length) {
      UI.toast("剪贴板为空：先选中标注并按 Ctrl+C", "warn", 2600);
      return;
    }
    if (!this.imgW || !this.imgH) {
      UI.toast("还没有打开图片", "warn");
      return;
    }
    const same = clip.imageId === this.imageId;
    const sx = same ? 1 : this.imgW / Math.max(1, clip.w);
    const sy = same ? 1 : this.imgH / Math.max(1, clip.h);
    // 同图连续粘贴时偏移逐次累加（10,20,30…），避免十次粘贴完全叠在同一处
    this._pasteCount = (this._pasteCount || 0) + 1;
    const off = same ? 10 * this._pasteCount : 0;
    const validIds = new Set((this.classes || []).map((c) => c.id));
    const now = Date.now() / 1000;
    const added = [];
    this._beginGesture();
    for (const src of clip.items) {
      const a = JSON.parse(JSON.stringify(src));
      a.id = crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2) + now;
      a.source = "manual"; a.locked = false; a.confirmed = 0; a.reviewed = false;
      a.created_at = now + added.length * 0.001;
      if (!validIds.has(a.class_id)) a.invalid_class = true;
      if (a.type === "bbox" || a.type === "ellipse") {
        const b = a.data.bbox;
        const x = b.x * sx + off, y = b.y * sy + off;
        a.data.bbox = {
          x: Math.round(Math.max(0, Math.min(x, this.imgW - 0.1)) * 10) / 10,
          y: Math.round(Math.max(0, Math.min(y, this.imgH - 0.1)) * 10) / 10,
          w: Math.round(Math.max(0.1, Math.min(b.w * sx, this.imgW - x)) * 10) / 10,
          h: Math.round(Math.max(0.1, Math.min(b.h * sy, this.imgH - y)) * 10) / 10,
        };
      } else if (a.type === "polygon") {
        const pts = (a.data.polygon || []).map((p) => [
          Math.round(Math.max(0, Math.min(p[0] * sx + off, this.imgW)) * 10) / 10,
          Math.round(Math.max(0, Math.min(p[1] * sy + off, this.imgH)) * 10) / 10,
        ]);
        if (pts.length < 3) continue;
        a.data.polygon = pts;
      } else if (a.type === "mask") {
        // 掩码粘贴：解码 RLE → 按目标图缩放/偏移重绘 → 重新编码。
        // 此前 mask 直接被 continue 跳过，复制掩码只会得到"粘贴失败"。
        const md = (src.data && src.data.mask) || {};
        const srcCv = Editor._rleToCanvas(md.rle, +md.w || clip.w, +md.h || clip.h, "#fff");
        if (!srcCv) continue;
        const cv = document.createElement("canvas");
        cv.width = this.imgW; cv.height = this.imgH;
        const dw = Math.round(srcCv._mw * sx), dh = Math.round(srcCv._mh * sy);
        if (dw < 1 || dh < 1) continue;
        cv.getContext("2d").drawImage(srcCv, off, off, dw, dh);
        const enc = Editor._canvasToMask(cv);
        if (!enc.area) continue;
        a.data = { mask: { w: cv.width, h: cv.height, rle: enc.rle }, bbox: enc.bbox, area: enc.area };
        a._maskKey = null;
      } else {
        continue;
      }
      this.anns.push(a);
      added.push(a);
    }
    if (!added.length) {
      this._gestureBefore = null;
      UI.toast("粘贴失败：剪贴板内容无法转换到当前图片", "error", 3000);
      return;
    }
    this.setSelection(added.map((a) => a.id), added[added.length - 1].id);
    this._endGesture("粘贴");
    UI.toast(`已粘贴 ${added.length} 个标注（Ctrl+Z 可撤销）`, "success", 2200);
  }
  toggleLock(force) {
    const items = this.selectedAnns();
    if (!items.length) {
      UI.toast("先选中要锁定的标注（也可在右侧标注列表里点选）", "warn", 2600);
      return;
    }
    const target = force == null ? !items.every((a) => a.locked) : !!force;
    this._beginGesture();
    for (const a of items) a.locked = target;
    this._endGesture(target ? "锁定标注" : "解锁标注");
    this._notifySelect();
    this.requestRender();
    UI.toast(target ? `已锁定 ${items.length} 个标注` : `已解锁 ${items.length} 个标注`,
      "info", 1800);
  }
  /* 删除单个标注（标注列表按钮 / 外部调用）。返回是否删掉。 */
  deleteAnn(id) {
    const a = this.anns.find((x) => x.id === id);
    if (!a) return false;
    if (a.locked) {
      UI.toast("该标注已锁定：先按 Shift+L 或点列表里的「解锁」", "warn", 2600);
      return false;
    }
    this._beginGesture();
    this.anns = this.anns.filter((x) => x.id !== id);
    this.multi.delete(id);
    if (this.sel === id) this.sel = this.multi.size ? [...this.multi][this.multi.size - 1] : null;
    this._endGesture("删除标注");
    this._notifySelect();
    this.requestRender();
    UI.toast("已删除 1 个标注（Ctrl+Z 可撤销）", "success", 1800);
    return true;
  }
  setSelectedClass(cid) {
    const num = Number(cid);
    if (!Number.isInteger(num)) return;
    const items = this.selectedAnns().filter((a) => !a.locked);
    if (items.length) {
      this._beginGesture();
      for (const a of items) {
        a.class_id = num;
        delete a.invalid_class;
      }
      this._endGesture("改类别");
      this._notifySelect();
    }
    this.setActiveClass(num);
  }
  cycleClass(delta) {
    const list = [...(this.classes || [])].sort((a, b) => a.id - b.id);
    if (!list.length) return;
    let idx = list.findIndex((c) => c.id === this.activeClass);
    if (idx < 0) idx = 0;
    const next = list[(idx + delta + list.length) % list.length];
    this.setSelectedClass(next.id);
    UI.toast(`当前类别：${next.name}`, "info", 1200);
  }
  setConfig(cfg) { Object.assign(this.cfg, cfg); this.requestRender(); }
  setTool(t) {
    this._cancelDrawing();
    // 智能圈选已有结果时切走工具：自动确认保存，而不是静默丢弃。
    // 此前点「移动画布/选择」等任何工具都会直接 _resetSam()，圈出的掩码无提示消失。
    if (t !== "sam" && this.tool === "sam" &&
        this._sam && this._sam.polygon && this._sam.polygon.length >= 3) {
      if (this.commitSam()) {
        UI.toast("智能圈选结果已自动保存（Ctrl+Z 可撤销）", "success", 2200);
      }
    } else if (t !== "sam") {
      this._resetSam();
    }
    this.tool = t;
    if (t !== "edit") this._selVertex = null;   // 离开顶点编辑工具时清除顶点选中
    if (["rect", "ellipse", "polygon", "sam"].includes(t)) {
      const key = this._classKeyForTool(t);
      const mem = this.classMemory[key];
      if (Number.isInteger(mem) && (this.classes || []).some((c) => c.id === mem)) {
        this.activeClass = mem;
      }
    }
    this.cv.style.cursor = t === "move" ? "grab" : (t === "select" ? "default" : "crosshair");
    this.requestRender();
  }
  /* ---------- 批量形状转换（bbox / polygon / ellipse / mask 互转） ---------- */
  _annBBox(a) {
    if (a.type === "mask") {
      const b = (a.data && a.data.bbox) || null;
      return b && b.w ? { x: +b.x, y: +b.y, w: +b.w, h: +b.h } : null;
    }
    if (a.type === "bbox" || a.type === "ellipse") {
      const b = a.data.bbox || {};
      return b.w ? { x: +b.x, y: +b.y, w: +b.w, h: +b.h } : null;
    }
    const pts = ((a.data && a.data.polygon) || []).map((p) => [+p[0], +p[1]]);
    if (!pts.length) return null;
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const [x, y] of pts) {
      if (x < x0) x0 = x;
      if (y < y0) y0 = y;
      if (x > x1) x1 = x;
      if (y > y1) y1 = y;
    }
    return { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
  }
  _ellipseToPolygon(b, n = 24) {
    const cx = b.x + b.w / 2, cy = b.y + b.h / 2;
    const rx = b.w / 2, ry = b.h / 2;
    const out = [];
    for (let i = 0; i < n; i++) {
      const t = (Math.PI * 2 * i) / n;
      out.push([Math.round((cx + rx * Math.cos(t)) * 10) / 10,
                Math.round((cy + ry * Math.sin(t)) * 10) / 10]);
    }
    return out;
  }
  _bboxToPolygon(b) {
    return [[b.x, b.y], [b.x + b.w, b.y], [b.x + b.w, b.y + b.h], [b.x, b.y + b.h]]
      .map((p) => [Math.round(p[0] * 10) / 10, Math.round(p[1] * 10) / 10]);
  }
  getAnnotations() { return JSON.parse(JSON.stringify(this.anns, Editor._skipInternal)); }
  /* 内部字段（_paintCanvas/_maskCv/_maskKey 等下划线开头）不进任何序列化产物：
     canvas 经 JSON.stringify 会变成 {}，撤销或落盘后复活成 truthy 空对象，
     _drawAnn 的 drawImage 会因「非 CanvasImageSource」抛 TypeError */
  static _skipInternal(k, v) { return k.charAt(0) === "_" ? undefined : v; }
  classColor(a) {
    const c = (this.classes || []).find(c => c.id === a.class_id);
    return c ? c.color : "#94a3b8";
  }
  /* 读取当前主题的主色/强调色，让画布绘制预览与应用主题一致（避免硬编码蓝色系） */
  _themePrimary() {
    try {
      const cs = getComputedStyle(document.documentElement);
      return cs.getPropertyValue("--primary").trim() || "#ff5a3c";
    } catch (e) { return "#ff5a3c"; }
  }
  _themeAccent() {
    try {
      const cs = getComputedStyle(document.documentElement);
      return cs.getPropertyValue("--accent").trim() || "#7fa8ff";
    } catch (e) { return "#7fa8ff"; }
  }

  /* ---------- 视口与渲染 ---------- */
  toImage(x, y) {
    return [(x - this.view.tx) / this.view.scale, (y - this.view.ty) / this.view.scale];
  }
  toScreen(ix, iy) {
    return [ix * this.view.scale + this.view.tx, iy * this.view.scale + this.view.ty];
  }
  fit() {
    if (!this.imgW || !this.cssW) return;
    const pad = 28;
    const s = Math.min((this.cssW - pad * 2) / this.imgW, (this.cssH - pad * 2) / this.imgH);
    this.view.fitScale = Math.max(0.02, s);
    this.view.scale = this.view.fitScale;
    this.view.tx = (this.cssW - this.imgW * s) / 2;
    this.view.ty = (this.cssH - this.imgH * s) / 2;
    this.requestRender();
  }
  zoomTo(rel, cx, cy) {
    // rel：相对「适配缩放」的倍率（fit=1），cx/cy 为屏幕锚点
    const rel2 = Math.max(0.1, Math.min(8, Number(rel) || 1));
    const s = rel2 * this.view.fitScale;
    // 锚点兜底：调用方漏传（例如键盘 +/-）时按画布中心缩放，
    // 否则 toImage(undefined) 会把 tx/ty 写成 NaN，整块画布不再绘制（图像像消失了一样）
    if (!Number.isFinite(cx)) cx = this.cssW / 2;
    if (!Number.isFinite(cy)) cy = this.cssH / 2;
    const [ix, iy] = this.toImage(cx, cy);
    this.view.scale = s;
    this.view.tx = cx - ix * s;
    this.view.ty = cy - iy * s;
    if (!Number.isFinite(this.view.tx) || !Number.isFinite(this.view.ty)) this.fit();
    this.requestRender();
    this.opts.onZoom && this.opts.onZoom(this.zoomPercent());
  }
  zoomPercent() {
    return Math.max(1, Math.round((this.view.scale / (this.view.fitScale || 1)) * 100));
  }
  _resize() {
    const wrap = this.cv.parentElement;
    if (!wrap) return;
    const w = wrap.clientWidth, h = wrap.clientHeight;
    if (!w || !h) return;
    const dpr = window.devicePixelRatio || 1;
    this.cssW = w; this.cssH = h; this._dpr = dpr;
    const bw = Math.round(w * dpr), bh = Math.round(h * dpr);
    if (this.cv.width !== bw || this.cv.height !== bh) {
      this.cv.width = bw; this.cv.height = bh;
    }
    this.cv.style.width = w + "px";
    this.cv.style.height = h + "px";
    if (this.imgW && !this._fittedOnce) { this._fittedOnce = true; this.fit(); return; }
    this.requestRender();
  }
  requestRender() {
    if (this._rafPending) return;
    this._rafPending = true;
    requestAnimationFrame(() => { this._rafPending = false; this._render(); });
  }
  _render() {
    const ctx = this.ctx || (this.ctx = this.cv.getContext("2d"));
    const dpr = this._dpr || 1;
    // 清屏必须按 canvas 的**物理像素**来，并且用单位变换：
    // 之前是 setTransform(dpr) 之后 clearRect(0,0,cssW,cssH)，一旦 dpr 或容器尺寸
    // 在两次渲染之间变过（切图、合并重复框、浏览器缩放），就会漏清一块，
    // 上一帧的框留在画布上叠着新的画 —— 看起来像「只标了一个框却变出一堆」。
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, this.cv.width, this.cv.height);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (this._imgLoading || !this.img) {
      ctx.fillStyle = "rgba(128,128,128,.08)";
      ctx.fillRect(0, 0, this.cssW, this.cssH);
      return;
    }
    const sc = this.view.scale;
    const [sx, sy] = this.toScreen(0, 0);
    ctx.imageSmoothingEnabled = sc < 3;
    ctx.drawImage(this.img, sx, sy, this.imgW * sc, this.imgH * sc);
    ctx.imageSmoothingEnabled = true;
    const multi = this.multi || new Set();
    for (const a of this.anns) {
      this._drawAnn(ctx, a, a.id === this.sel, a.id === this.hover, multi.has(a.id));
    }
    this._drawDrawing(ctx);
    this._drawSamPreview(ctx);
    if (this._snapGlow) this._drawSnapGlow(ctx);
    if (this._edgeMid) this._drawPlus(ctx, this._edgeMid);
    if (this._edgeDrag) this._drawEdgeDragHint(ctx, this._edgeDrag);
  }
  _issuesOf(a) {
    let v = this._issueCache.get(a);
    if (!v) {
      v = VC.issues(a, this.classes || [], this.imgW, this.imgH);
      this._issueCache.set(a, v);
    }
    return v;
  }
  _annPath(ctx, a) {
    /* 每条标注必须从一条**全新的路径**开始。
       这里以前只在 polygon 分支调 beginPath()，bbox / ellipse 直接把 rect() 追加到
       上一条路径上 —— 而 clearRect 只清像素、清不掉路径。结果：
         · 每渲染一次就往同一条路径里多加几个矩形；
         · 之后的 fill()/stroke() 会把**历史所有矩形**一起描出来；
         · 那些旧矩形是当时的屏幕坐标，切图/缩放后视图变了，它们就停在原位，
           看起来就是「一个目标上摞着一堆大小不一、位置漂移的框」。
       刷新页面（路径随 canvas 重建）会恢复正常，所以这个 bug 一直被当成「偶发」。
       2026-11-10 定位并修复。 */
    ctx.beginPath();
    if (a.type === "bbox" || a.type === "rect" || a.type === "mask") {
      const b = a.data.bbox;
      if (!b) return;
      const [x, y] = this.toScreen(b.x, b.y);
      ctx.rect(x, y, b.w * this.view.scale, b.h * this.view.scale);
    } else if (a.type === "ellipse") {
      const b = a.data.bbox;
      const [x, y] = this.toScreen(b.x + b.w / 2, b.y + b.h / 2);
      const rx = (b.w / 2) * this.view.scale, ry = (b.h / 2) * this.view.scale;
      ctx.ellipse(x, y, Math.max(rx, 0.1), Math.max(ry, 0.1), 0, 0, Math.PI * 2);
    } else {
      const pts = a.data.polygon || [];
      if (pts.length) {
        const [x0, y0] = this.toScreen(pts[0][0], pts[0][1]);
        ctx.moveTo(x0, y0);
        for (let i = 1; i < pts.length; i++) {
          const [x, y] = this.toScreen(pts[i][0], pts[i][1]);
          ctx.lineTo(x, y);
        }
        ctx.closePath();
      }
    }
  }

  /* ---------- 掩码：base64(uint32 小端) 游程 ↔ 位图 ---------- */
  /* _rleToFlat：把 RLE 解回原始分辨率的 0/1 位图（列优先，与编码端一致）。
     全图逐像素扫一遍是 O(w*h)，大图约几十毫秒，只在「开始落笔」时做一次。 */
  static _rleToFlat(rle, w, h) {
    const total = w * h;
    let bin;
    try { bin = atob(rle || ""); } catch (e) { return null; }
    const n = Math.floor(bin.length / 4);
    if (!n || !total) return null;
    const flat = new Uint8Array(total);
    let pos = 0, val = 0;
    for (let i = 0; i < n; i++) {
      const o = i * 4;
      const run = (bin.charCodeAt(o) | (bin.charCodeAt(o + 1) << 8) |
                   (bin.charCodeAt(o + 2) << 16) | (bin.charCodeAt(o + 3) << 24)) >>> 0;
      if (val && run) flat.fill(1, pos, Math.min(pos + run, total));
      pos += run; val ^= 1;
      if (pos >= total) break;
    }
    return flat;
  }
  /* 全分辨率位图：仅给「编辑」用（画笔/橡皮擦的底图）。
     渲染请用 _rleToCanvas（1024 上限，省内存、够显示）。 */
  static _rleToFullCanvas(rle, w, h) {
    const flat = Editor._rleToFlat(rle, w, h);
    if (!flat) return null;
    const cv = document.createElement("canvas");
    cv.width = w; cv.height = h;
    cv._mw = w; cv._mh = h;
    const ctx = cv.getContext("2d");
    const img = ctx.createImageData(w, h);
    const d = img.data;
    for (let x = 0; x < w; x++) {
      for (let y = 0; y < h; y++) {
        if (!flat[x * h + y]) continue;
        const o = (y * w + x) * 4;
        d[o] = d[o + 1] = d[o + 2] = 255;
        d[o + 3] = 255;
      }
    }
    ctx.putImageData(img, 0, 0);
    return cv;
  }
  static _rleToCanvas(rle, w, h, color) {
    const MAXSIDE = 1024;
    const total = w * h;
    let bin;
    try { bin = atob(rle || ""); } catch (e) { return null; }
    const n = Math.floor(bin.length / 4);
    if (!n || !total) return null;
    const flat = Editor._rleToFlat(rle, w, h);
    if (!flat) return null;
    const k = Math.min(1, MAXSIDE / Math.max(w, h));
    const w2 = Math.max(1, Math.round(w * k)), h2 = Math.max(1, Math.round(h * k));
    const cv = document.createElement("canvas");
    cv.width = w2; cv.height = h2;
    const ctx = cv.getContext("2d");
    const img = ctx.createImageData(w2, h2);
    const rgb = Editor._hexRgb(color);
    for (let x2 = 0; x2 < w2; x2++) {
      const sx = Math.min(w - 1, Math.floor(x2 / k));
      for (let y2 = 0; y2 < h2; y2++) {
        const sy = Math.min(h - 1, Math.floor(y2 / k));
        if (!flat[sx * h + sy]) continue;
        const o = (y2 * w2 + x2) * 4;
        img.data[o] = rgb[0]; img.data[o + 1] = rgb[1]; img.data[o + 2] = rgb[2];
        img.data[o + 3] = 255;
      }
    }
    ctx.putImageData(img, 0, 0);
    cv._mw = w; cv._mh = h;
    return cv;
  }
  static _hexRgb(hex) {
    const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || ""));
    if (!m) return [148, 163, 184];
    const v = parseInt(m[1], 16);
    return [(v >> 16) & 255, (v >> 8) & 255, v & 255];
  }
  _maskCanvas(a) {
    if (a._paintCanvas) {
      // 防御：历史数据里 _paintCanvas 可能是 JSON 复活的空对象（truthy 但不可绘制）
      if (typeof a._paintCanvas.getContext === "function") return a._paintCanvas;
      delete a._paintCanvas;
    }
    const md = (a.data && a.data.mask) || {};
    if (!md.rle) return null;
    const color = this.classColor(a);
    const key = md.rle.length + ":" + md.rle.slice(0, 40) + ":" + color;
    if (a._maskKey === key && a._maskCv && typeof a._maskCv.getContext === "function") {
      return a._maskCv;
    }
    const cv = Editor._rleToCanvas(md.rle, +md.w, +md.h, color);
    a._maskKey = key; a._maskCv = cv;
    return cv;
  }
  static _canvasToMask(cv) {
    const w = cv.width, h = cv.height;
    const px = cv.getContext("2d").getImageData(0, 0, w, h).data;
    const counts = [];
    let cur = 0, val = 0, area = 0;
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let x = 0; x < w; x++) {
      for (let y = 0; y < h; y++) {
        const on = px[(y * w + x) * 4 + 3] > 8 ? 1 : 0;
        if (on) {
          area++;
          if (x < x0) x0 = x; if (x > x1) x1 = x;
          if (y < y0) y0 = y; if (y > y1) y1 = y;
        }
        if (on === val) cur++;
        else { counts.push(cur); cur = 1; val = on; }
      }
    }
    counts.push(cur);
    if (!area) return { rle: "", bbox: null, area: 0 };
    const buf = new Uint32Array(counts.length);
    for (let i = 0; i < counts.length; i++) buf[i] = counts[i];
    const bytes = new Uint8Array(buf.buffer);
    let bin = "";
    for (let i = 0; i < bytes.length; i += 8192) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 8192));
    }
    return { rle: btoa(bin), bbox: { x: x0, y: y0, w: x1 - x0 + 1, h: y1 - y0 + 1 }, area };
  }
  /* 掩码整体平移（方向键微移用）：RLE 解码 → 平移 → 重编码，同步 bbox/area。
     平移出图像边界的部分被裁掉（与画布行为一致）；单次 O(w*h) 纯数组运算，无 canvas 开销。 */
  static _translateMaskData(data, dx, dy, W, H) {
    const md = (data && data.mask) || {};
    const w = +md.w || W, h = +md.h || H;
    if (!w || !h || (!dx && !dy)) return false;
    const flat = Editor._rleToFlat(md.rle, w, h);
    if (!flat) return false;
    const out = new Uint8Array(w * h);
    let area = 0, x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let x = 0; x < w; x++) {
      const sx = x - dx;
      if (sx < 0 || sx >= w) continue;
      for (let y = 0; y < h; y++) {
        const sy = y - dy;
        if (sy < 0 || sy >= h) continue;
        if (!flat[sx * h + sy]) continue;
        out[x * h + y] = 1;
        area++;
        if (x < x0) x0 = x; if (x > x1) x1 = x;
        if (y < y0) y0 = y; if (y > y1) y1 = y;
      }
    }
    if (!area) return false;   // 平移后完全出界：不改动，保留原掩码
    const counts = [];
    let cur = 0, val = 0;
    for (let x = 0; x < w; x++) {
      for (let y = 0; y < h; y++) {
        const on = out[x * h + y];
        if (on === val) cur++;
        else { counts.push(cur); cur = 1; val = on; }
      }
    }
    counts.push(cur);
    const buf = new Uint32Array(counts.length);
    for (let i = 0; i < counts.length; i++) buf[i] = counts[i];
    const bytes = new Uint8Array(buf.buffer);
    let bin = "";
    for (let i = 0; i < bytes.length; i += 8192) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 8192));
    }
    data.mask = { w, h, rle: btoa(bin) };
    data.bbox = { x: x0, y: y0, w: x1 - x0 + 1, h: y1 - y0 + 1 };
    data.area = area;
    return true;
  }
  _annToMaskCanvas(a) {
    const w = this.imgW, h = this.imgH;
    const cv = document.createElement("canvas");
    cv.width = w; cv.height = h;
    const ctx = cv.getContext("2d");
    ctx.fillStyle = "#fff";
    const box = this._annBBox(a);
    if (!box) return null;
    if (a.type === "polygon") {
      const pts = (a.data.polygon || []).map((p) => [+p[0], +p[1]]);
      if (pts.length < 3) return null;
      ctx.beginPath();
      ctx.moveTo(pts[0][0], pts[0][1]);
      for (let i = 1; i < pts.length; i++) ctx.lineTo(pts[i][0], pts[i][1]);
      ctx.closePath();
      ctx.fill();
    } else if (a.type === "ellipse") {
      ctx.beginPath();
      ctx.ellipse(box.x + box.w / 2, box.y + box.h / 2,
                  Math.max(box.w / 2, 0.5), Math.max(box.h / 2, 0.5), 0, 0, Math.PI * 2);
      ctx.fill();
    } else {
      ctx.fillRect(box.x, box.y, box.w, box.h);
    }
    return cv;
  }
  setBrush(size) { this.brushSize = Math.max(2, Math.min(200, Number(size) || 24)); }
  setBrushErase(on) { this.brushErase = !!on; }

  /* ---------- 掩码画笔 ---------- */
  _paintStart(x, y, erase) {
    const ip = this.toImage(x, y);
    const wantErase = !!(erase || this.brushErase);
    let target = this.anns.find((a) => a.id === this.sel && a.type === "mask" && !a.locked);
    if (!target) {
      const hit = this.hitAnn(x, y);
      target = hit && hit.type === "mask" && !hit.locked ? hit : null;
    }
    if (!target && wantErase) {
      // 橡皮擦模式下没有可擦的目标：明确告知，而不是静默无反应（会被当成"擦除坏了"）
      if (!this._eraseMissTip || Date.now() - this._eraseMissTip > 2500) {
        this._eraseMissTip = Date.now();
        UI.toast("这里没有可擦除的掩码：把画笔移到掩码上，或先在列表里选中它", "warn", 2200);
      }
      return;
    }
    let createdNew = false;
    if (!target) {
      // 快照必须先于 push：否则撤销栈里的 before 已含空掩码，Ctrl+Z 会留下空 RLE 标注
      this._beginGesture();
      target = {
        id: crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2),
        class_id: this.activeClass, type: "mask",
        data: { mask: { w: this.imgW, h: this.imgH, rle: "" }, bbox: null, area: 0 },
        source: "manual", confidence: null, reviewed: false,
        created_at: Date.now() / 1000,
      };
      this.anns.push(target);
      createdNew = true;
    }
    if (!target._paintCanvas) {
      // 编辑底图必须用「原始分辨率」的掩码，不能用渲染缓存（_maskCanvas 是 1024 上限的缩略图）：
      // 缩略图放大回原尺寸再重新编码会逐次把边缘撑胖（实测 1200×800 一次 +5%），
      // 大图（如 4577×2968 缩到 1024 再放回）失真更明显。
      const md = (target.data && target.data.mask) || {};
      const cv = document.createElement("canvas");
      cv.width = this.imgW; cv.height = this.imgH;
      cv._mw = this.imgW; cv._mh = this.imgH;
      if (md.rle && md.w && md.h) {
        const full = Editor._rleToFullCanvas(md.rle, +md.w, +md.h);
        if (full) cv.getContext("2d").drawImage(full, 0, 0, this.imgW, this.imgH);
      }
      target._paintCanvas = cv;
    }
    if (!createdNew) {
      // 复用已有掩码：快照在创建画笔画布之后，避免 _paintCanvas 进入撤销栈
      this._beginGesture();
    }
    this._paint = { ann: target, erase: wantErase, last: ip };
    this.sel = target.id;
    this.multi = new Set([target.id]);
    this._notifySelect();
    this._paintDot(ip, ip);
  }
  _paintDot(from, to) {
    const st = this._paint;
    if (!st) return;
    const ctx = st.ann._paintCanvas.getContext("2d");
    const radius = Math.max(1, this.brushSize / 2 / (this.view.scale || 1));
    ctx.save();
    ctx.globalCompositeOperation = st.erase ? "destination-out" : "source-over";
    ctx.strokeStyle = "#fff"; ctx.fillStyle = "#fff";
    ctx.lineWidth = radius * 2; ctx.lineCap = "round"; ctx.lineJoin = "round";
    if (from[0] !== to[0] || from[1] !== to[1]) {
      ctx.beginPath(); ctx.moveTo(from[0], from[1]); ctx.lineTo(to[0], to[1]); ctx.stroke();
    }
    ctx.beginPath(); ctx.arc(to[0], to[1], Math.max(0.5, radius), 0, Math.PI * 2); ctx.fill();
    ctx.restore();
    this.requestRender();
  }
  _paintEnd() {
    const st = this._paint;
    if (!st) return;
    this._paint = null;
    const ann = st.ann;
    const enc = Editor._canvasToMask(ann._paintCanvas);
    if (!enc.area) {
      this.anns = this.anns.filter((a) => a !== ann);
      this.sel = null; this.multi.clear();
      this._notifySelect();
      this._endGesture("擦除掩码");
      this.requestRender();
      return;
    }
    ann.data = { mask: { w: ann._paintCanvas.width, h: ann._paintCanvas.height, rle: enc.rle },
                 bbox: enc.bbox, area: enc.area };
    ann._maskKey = null;
    delete ann._paintCanvas;
    // 留置② 画笔连续笔画合并：同一掩码上 2 秒内的连续涂/擦合并成一个撤销步——
    // 旧实现一笔一个撤销步，涂 10 笔要 Ctrl+Z 十次才能回到没画的状态。
    // 合并的硬校验：本笔手势起点快照必须等于上一条的 after（中间插过 undo/其他手势
    // 就不能并），且 redo 栈为空。2 秒无操作则开新组，避免一口气吞掉整段涂绘。
    const last = this.undoStack[this.undoStack.length - 1];
    const snapshotNow = this._snapshot();
    if (last && last.brushAnnId === ann.id && last.brushAt &&
        Date.now() - last.brushAt < 2000 && !this.redoStack.length &&
        this._gestureBefore === last.after) {
      last.after = snapshotNow;
      last.brushAt = Date.now();
      this._gestureBefore = null;
      this._issueCache = new WeakMap();
      this.opts.onChange && this.opts.onChange(st.erase ? "掩码擦除" : "掩码涂绘");
    } else {
      this._endGesture(st.erase ? "掩码擦除" : "掩码涂绘",
                       { brushAnnId: ann.id, brushAt: Date.now() });
    }
    this.requestRender();
  }

  /* 把选中标注转成 target 类型；锁定项跳过，可撤销，沿用原 id / 类别 / 属性 */
  convertSelected(target) {
    const TYPES = ["bbox", "polygon", "ellipse", "mask"];
    if (!TYPES.includes(target)) return { changed: 0, skipped: 0 };
    const picked = this.selectedAnns();
    if (!picked.length) {
      UI.toast("先选中标注再转换（Ctrl+点击可多选）", "warn", 2600);
      return { changed: 0, skipped: 0 };
    }
    const before = this._snapshot();
    let changed = 0, skipped = 0;
    for (const a of picked) {
      if (a.locked) { skipped++; continue; }
      if (a.type === target) { skipped++; continue; }
      const box = this._annBBox(a);
      if (!box || !(box.w > 0) || !(box.h > 0)) { skipped++; continue; }
      if (target === "mask") {
        const cv = this._annToMaskCanvas(a);
        const enc = cv ? Editor._canvasToMask(cv) : null;
        if (!enc || !enc.area) { skipped++; continue; }
        a.data = { mask: { w: cv.width, h: cv.height, rle: enc.rle }, bbox: enc.bbox, area: enc.area };
        a.type = "mask";
        a._maskKey = null;
        changed++;
        continue;
      }
      if (target === "polygon") {
        a.data = { polygon: a.type === "ellipse" ? this._ellipseToPolygon(box) : this._bboxToPolygon(box) };
      } else {
        a.data = { bbox: { x: Math.round(box.x * 10) / 10, y: Math.round(box.y * 10) / 10,
                           w: Math.round(box.w * 10) / 10, h: Math.round(box.h * 10) / 10 } };
      }
      a.type = target;
      changed++;
    }
    if (!changed) {
      UI.toast(skipped ? "选中的已是该类型，或被锁定" : "没有可转换的标注", "info", 2000);
      return { changed: 0, skipped };
    }
    this._gestureBefore = before;
    this._endGesture("批量转换形状");
    this.requestRender();
    const label = { bbox: "矩形", polygon: "多边形", ellipse: "椭圆", mask: "掩码" }[target];
    UI.toast(`已转成${label}：${changed} 个${skipped ? `（跳过 ${skipped}）` : ""}`, "success", 2000);
    return { changed, skipped };
  }

  _drawAnn(ctx, a, selected, hovered, multi) {
    const color = this.classColor(a);
    const inSel = selected || multi;
    if (a.type === "mask") {
      // 掩码是位图：把缓存位图铺上去；不 return，让后面的编号/角标逻辑照常执行
      const mcv = this._maskCanvas(a);
      if (mcv) {
        const [sx0, sy0] = this.toScreen(0, 0);
        const sc0 = this.view.scale;
        // 画笔进行中的 _paintCanvas 没有 _mw/_mh 元数据，回退用画布自身尺寸
        const mw = mcv._mw || mcv.width, mh = mcv._mh || mcv.height;
        ctx.save();
        ctx.globalAlpha = inSel ? 0.62 : (hovered ? 0.5 : 0.42);
        ctx.imageSmoothingEnabled = false;
        ctx.drawImage(mcv, sx0, sy0, mw * sc0, mh * sc0);
        ctx.restore();
        if (selected) {
          const b = this._annBBox(a);
          if (b) {
            const [bx, by] = this.toScreen(b.x, b.y);
            ctx.save();
            ctx.strokeStyle = color;
            ctx.lineWidth = 2;
            ctx.setLineDash([6, 4]);
            ctx.strokeRect(bx, by, b.w * sc0, b.h * sc0);
            ctx.restore();
          }
        }
      }
      return;
    }
    // bbox / ellipse / polygon 的描边与填充（此前缺失，导致这三种标注在画布上完全不可见）
    this._annPath(ctx, a);
    if (!a.data || (!a.data.bbox && !(a.data.polygon && a.data.polygon.length))) return;
    ctx.save();
    ctx.lineJoin = "round";
    const lw = selected ? 2.5 : 2;
    if (hovered && !selected) { ctx.lineWidth = lw + 1; ctx.strokeStyle = color; ctx.stroke(); }
    ctx.lineWidth = lw;
    ctx.strokeStyle = color;
    if (a.type === "polygon") {
      ctx.fillStyle = color + (inSel ? "22" : "14");
      ctx.fill();
    } else {
      ctx.fillStyle = color + (inSel ? "18" : "0d");
      ctx.fill();
    }
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.restore();
    // 编号角标
    const num = this._numOf(a);
    if (num != null) {
      const b = this._annBBox(a);
      if (b) {
        const [tx, ty] = this.toScreen(b.x, b.y);
        const label = String(num);
        ctx.save();
        ctx.font = "11px sans-serif";
        const tw = ctx.measureText(label).width + 6;
        const bx = tx, by = ty - 18;
        ctx.fillStyle = color;
        ctx.fillRect(bx, by, tw, 15);
        ctx.fillStyle = "#fff";
        ctx.fillText(label, bx + 3, by + 11);
        ctx.restore();
      }
    }
    // 选中态控制点（bbox/ellipse 八向手柄）
    if (selected && (a.type === "bbox" || a.type === "ellipse")) {
      ctx.save();
      ctx.fillStyle = color;
      ctx.strokeStyle = "#fff";
      ctx.lineWidth = 1;
      for (const h of this._bboxHandles(a)) {
        ctx.beginPath(); ctx.arc(h.x, h.y, 4, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
      }
      ctx.restore();
    }
    if (selected && a.type === "polygon") {
      ctx.save();
      ctx.fillStyle = color; ctx.strokeStyle = "#fff"; ctx.lineWidth = 1;
      a.data.polygon.forEach((p, i) => {
        const [px, py] = this.toScreen(p[0], p[1]);
        const isSelV = this._selVertex && this._selVertex.ann === a && this._selVertex.vi === i;
        if (isSelV) {
          // 选中顶点：外圈高亮，提示可删除
          ctx.beginPath(); ctx.arc(px, py, 9, 0, Math.PI * 2);
          ctx.strokeStyle = "#ff3b30"; ctx.lineWidth = 2; ctx.stroke();
          ctx.strokeStyle = "#fff"; ctx.lineWidth = 1;
        }
        ctx.beginPath(); ctx.arc(px, py, isSelV ? 6 : 3.5, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
      });
      ctx.restore();
    }
  }

  /* ---------- 绘制中的预览 ---------- */
  _drawDrawing(ctx) {
    const d = this._drawing;
    if (!d) return;
    const primary = this._themePrimary();
    ctx.save();
    if ((d.type === "rect" || d.type === "ellipse") && d.start && d.cur) {
      const [x1, y1] = this.toScreen(...d.start), [x2, y2] = this.toScreen(...d.cur);
      const rx = Math.min(x1, x2), ry = Math.min(y1, y2);
      const rw = Math.abs(x2 - x1), rh = Math.abs(y2 - y1);
      ctx.setLineDash([5, 4]); ctx.strokeStyle = primary; ctx.lineWidth = 1.5;
      ctx.fillStyle = primary + "1f";
      ctx.beginPath();
      if (d.type === "ellipse") {
        ctx.ellipse(rx + rw / 2, ry + rh / 2, Math.max(rw / 2, 0.1), Math.max(rh / 2, 0.1), 0, 0, Math.PI * 2);
      } else {
        ctx.rect(rx, ry, rw, rh);
      }
      ctx.fill(); ctx.stroke();
    } else if (d.type === "polygon" && d.pts && d.pts.length) {
      const pts = d.pts.map((p) => this.toScreen(p[0], p[1]));
      ctx.setLineDash([5, 4]); ctx.strokeStyle = primary; ctx.lineWidth = 1.5;
      ctx.beginPath();
      pts.forEach((p, i) => (i ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1])));
      if (d.cur) { const [x, y] = this.toScreen(d.cur[0], d.cur[1]); ctx.lineTo(x, y); }
      ctx.stroke();
      for (const p of pts) {
        ctx.beginPath(); ctx.arc(p[0], p[1], 3, 0, Math.PI * 2);
        ctx.fillStyle = primary; ctx.fill();
      }
    }
    ctx.restore();
  }
  /* SAM 点/框预览：正样本绿点、负样本红点、Shift 框虚线（跟随主题强调色） */
  _drawSamPreview(ctx) {
    const sm = this._sam;
    if (!sm || (!sm.points.length && !sm.box && !sm.polygon)) return;
    const accent = this._themeAccent();
    ctx.save();
    for (let i = 0; i < sm.points.length; i++) {
      const [x, y] = this.toScreen(sm.points[i][0], sm.points[i][1]);
      const pos = sm.labels[i] !== 0;
      ctx.beginPath(); ctx.arc(x, y, pos ? 5 : 4, 0, Math.PI * 2);
      ctx.fillStyle = pos ? "#22c55e" : "#ef4444"; ctx.fill();
      ctx.lineWidth = 1.6; ctx.strokeStyle = "#fff"; ctx.stroke();
    }
    if (sm.box) {
      const [x1, y1] = this.toScreen(sm.box[0], sm.box[1]);
      const [x2, y2] = this.toScreen(sm.box[2], sm.box[3]);
      ctx.setLineDash([6, 4]); ctx.strokeStyle = accent; ctx.lineWidth = 1.6;
      ctx.strokeRect(Math.min(x1, x2), Math.min(y1, y2), Math.abs(x2 - x1), Math.abs(y2 - y1));
      ctx.setLineDash([]);
    }
    if (sm.polygon && sm.polygon.length >= 3) {
      ctx.beginPath();
      sm.polygon.forEach((p, i) => {
        const [x, y] = this.toScreen(p[0], p[1]);
        i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
      });
      ctx.closePath();
      ctx.fillStyle = accent + "2e"; ctx.fill();
      ctx.strokeStyle = accent; ctx.lineWidth = 1.6; ctx.stroke();
    }
    if (sm.loading) {
      ctx.font = '600 12px sans-serif'; ctx.fillStyle = accent;
      ctx.fillText("SAM 计算中…", 14, this.cssH - 46);
    } else if (sm.score != null) {
      ctx.font = '600 12px sans-serif'; ctx.fillStyle = "#94a3b8";
      ctx.fillText(`SAM 得分 ${sm.score.toFixed(2)}`, 14, this.cssH - 46);
    }
    ctx.restore();
  }
  /* 边缘中点 "+"：吸附可用时的提示（跟随主题强调色） */
  _drawPlus(ctx, mid) {
    if (!mid) return;
    const accent = this._themeAccent();
    ctx.save();
    ctx.strokeStyle = accent + "cc"; ctx.lineWidth = 1.4;
    ctx.beginPath(); ctx.moveTo(mid[0] - 6, mid[1]); ctx.lineTo(mid[0] + 6, mid[1]);
    ctx.moveTo(mid[0], mid[1] - 6); ctx.lineTo(mid[0], mid[1] + 6); ctx.stroke();
    ctx.restore();
  }
  _drawEdgeDragHint(ctx, h) {
    // 拖边悬停提示：沿边两端各画一个双箭头小三角，表示「按住拖整条边」
    const accent = this._themeAccent();
    const p1 = h.p1, p2 = h.p2;
    const [sx1, sy1] = this.toScreen(p1[0], p1[1]);
    const [sx2, sy2] = this.toScreen(p2[0], p2[1]);
    const midx = (sx1 + sx2) / 2, midy = (sy1 + sy2) / 2;
    ctx.save();
    ctx.strokeStyle = accent + "cc"; ctx.lineWidth = 1.6; ctx.fillStyle = accent + "cc";
    // 中点附近两个小三角，指向垂直于边的方向（示意可拖动）
    const dx = sx2 - sx1, dy = sy2 - sy1;
    const len = Math.hypot(dx, dy) || 1;
    const nx = -dy / len, ny = dx / len;   // 法向
    for (const s of [-1, 1]) {
      const cx = midx + nx * 5 * s, cy = midy + ny * 5 * s;
      ctx.beginPath();
      ctx.moveTo(cx + ny * 4, cy - nx * 4);
      ctx.lineTo(cx + nx * 5, cy + ny * 5);
      ctx.lineTo(cx - ny * 4, cy + nx * 4);
      ctx.closePath(); ctx.fill();
    }
    ctx.restore();
  }
  /* 吸附命中的顶点：强调色光圈 */
  _drawSnapGlow(ctx) {
    const g = this._snapGlow;
    const a = this.anns.find((v) => v.id === g.annId);
    if (!a || a.type !== "polygon" || !a.data.polygon || !a.data.polygon[g.vi]) return;
    const accent = this._themeAccent();
    const p = a.data.polygon[g.vi];
    const [x, y] = this.toScreen(p[0], p[1]);
    ctx.save();
    ctx.beginPath(); ctx.arc(x, y, 12, 0, Math.PI * 2);
    ctx.fillStyle = accent + "40"; ctx.fill();
    ctx.beginPath(); ctx.arc(x, y, 8, 0, Math.PI * 2);
    ctx.strokeStyle = accent; ctx.lineWidth = 2.5; ctx.stroke();
    ctx.restore();
  }

  /* ---------- 边缘图 + 顶点吸附 ---------- */
  _buildEdgeMap(src) {
    if (!this.img || this._edgeBuilding) return;
    const key = `${this.imgW}x${this.imgH}|${this.img.src || src}`;
    if (this._edge && this._edgeKey === key) return;
    this._edgeBuilding = true;
    const t0 = performance.now();
    setTimeout(() => {
      try {
        const maxSide = 800;
        const scale = Math.min(1, maxSide / Math.max(this.imgW, this.imgH));
        const w = Math.max(2, Math.round(this.imgW * scale));
        const h = Math.max(2, Math.round(this.imgH * scale));
        const c = document.createElement("canvas");
        c.width = w; c.height = h;
        const g = c.getContext("2d", { willReadFrequently: true });
        g.drawImage(this.img, 0, 0, w, h);
        const px = g.getImageData(0, 0, w, h).data;
        const gray = new Uint8Array(w * h);
        for (let i = 0, j = 0; i < px.length; i += 4, j++) {
          gray[j] = (px[i] * 0.299 + px[i + 1] * 0.587 + px[i + 2] * 0.114) | 0;
        }
        const mag = new Uint8Array(w * h);
        let strong = 0;
        // Sobel 梯度幅值：优先用 snap.js 的纯函数（同一份实现可被 Node 测试覆盖）
        if (window.Snap && window.Snap.sobelMagnitude) {
          const s = window.Snap.sobelMagnitude(gray, w, h);
          mag.set(s.mag);
          strong = s.strong;
        } else {
          // 兜底：与 snap.js 完全一致的算法（脚本加载失败也不会让吸附列能用但报错）
          for (let y = 1; y < h - 1; y++) {
            const row = y * w;
            for (let x = 1; x < w - 1; x++) {
              const i = row + x;
              const p00 = gray[i - w - 1], p01 = gray[i - w], p02 = gray[i - w + 1];
              const p10 = gray[i - 1], p12 = gray[i + 1];
              const p20 = gray[i + w - 1], p21 = gray[i + w], p22 = gray[i + w + 1];
              const gx = -p00 - 2 * p10 - p20 + p02 + 2 * p12 + p22;
              const gy = -p00 - 2 * p01 - p02 + p20 + 2 * p21 + p22;
              let m = Math.hypot(gx, gy);
              if (m > 255) m = 255;
              mag[i] = m;
              if (m >= 80) strong++;
            }
          }
        }
        const density = strong / Math.max(1, (w - 2) * (h - 2));
        this._edge = { data: mag, w, h, scale: w / this.imgW, density };
        this._edgeKey = key;
        this.opts.onEdgeReady && this.opts.onEdgeReady({
          density, ms: Math.round(performance.now() - t0), scale, w, h });
        if (density < 0.02) this.opts.onEdgeWeak && this.opts.onEdgeWeak();
      } catch (e) {
        this._edge = null;
      } finally {
        this._edgeBuilding = false;
        this.requestRender();
      }
    }, 0);
  }

  /* 在屏幕半径对应的图像范围内找梯度最强像素；无强边缘返回 null */
  _snapVertex(ix, iy) {
    const rScreen = +this.cfg.snapRadius || 0;
    if (!rScreen || !this._edge) return null;
    const radiusImage = rScreen / this.view.scale;   // 屏幕视觉吸力恒定
    if (window.Snap && window.Snap.snapPoint) {
      const hit = window.Snap.snapPoint(this._edge, ix, iy, radiusImage);
      return hit ? [hit.x, hit.y] : null;
    }
    const e = this._edge;
    const r = Math.max(1, radiusImage * e.scale);
    const cx = ix * e.scale, cy = iy * e.scale;
    const x0 = Math.max(1, Math.floor(cx - r)), x1 = Math.min(e.w - 2, Math.ceil(cx + r));
    const y0 = Math.max(1, Math.floor(cy - r)), y1 = Math.min(e.h - 2, Math.ceil(cy + r));
    let best = null, bestScore = -1;
    for (let y = y0; y <= y1; y++) {
      const row = y * e.w;
      for (let x = x0; x <= x1; x++) {
        const m = e.data[row + x];
        if (m < 60) continue;
        const d = Math.hypot(x - cx, y - cy);
        if (d > r) continue;
        const score = m * (1 - 0.35 * d / r);
        if (score > bestScore) { bestScore = score; best = [x, y]; }
      }
    }
    if (!best) return null;
    return [best[0] / e.scale, best[1] / e.scale];
  }

  /* ---------- SAM 状态 ---------- */
  _resetSam() {
    this._sam = { points: [], labels: [], box: null, polygon: null, score: null,
                  loading: false, error: "", elapsed: null };
    this._samBoxStart = null;
    this._samBoxCur = null;
    this.requestRender();
  }
  _requestSam() {
    const s = this._sam;
    s.loading = true; s.error = ""; s.polygon = null; s.score = null;
    this.requestRender();
    if (this.opts.onSamRequest) {
      this.opts.onSamRequest({ points: s.points.slice(), labels: s.labels.slice(), box: s.box });
    }
  }
  setSamResult(res) {
    const s = this._sam;
    s.loading = false;
    s.error = "";
    s.polygon = (res && res.polygon) || null;
    s.score = res ? res.score : null;
    s.elapsed = res ? res.elapsed_ms : null;
    this.requestRender();
  }
  setSamError(msg) {
    const s = this._sam;
    s.loading = false;
    s.error = msg || "分割失败";
    s.polygon = null;
    this.requestRender();
  }
  commitSam() {
    const s = this._sam;
    if (!s.polygon || s.polygon.length < 3) {
      UI.toast("还没有可确认的掩码：请在目标上点一下", "warn", 2600);
      return false;
    }
    this._beginGesture();
    const ann = {
      id: crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2),
      class_id: this.activeClass, type: "polygon",
      data: { polygon: s.polygon.map((p) => [Math.round(p[0] * 10) / 10, Math.round(p[1] * 10) / 10]) },
      source: "manual", confidence: s.score != null ? s.score : null,
      reviewed: false, created_at: Date.now() / 1000,
    };
    this.anns.push(ann);
    this.sel = ann.id;
    this.multi = new Set([ann.id]);
    this._notifySelect();
    this._endGesture("智能圈选");
    this._resetSam();
    return true;
  }

  _annCenter(a) {
    if (a.type === "mask") {
      const b = this._annBBox(a);
      if (b) return [b.x + b.w / 2, b.y + b.h / 2];
    }
    if (a.type === "bbox" || a.type === "rect" || a.type === "ellipse") {
      const b = a.data.bbox; return [b.x + b.w/2, b.y + b.h/2];
    }
    const pts = a.data.polygon || [];
    if (!pts.length) return [0, 0];
    return [pts.reduce((s,p)=>s+p[0],0)/pts.length, pts.reduce((s,p)=>s+p[1],0)/pts.length];
  }
  _numOf(a) {
    if (this.cfg.mode === "global" && a.seq) return a.seq;
    return this.anns.indexOf(a) + 1;
  }
  _vertexR() { return this._lastTouch ? 24 : 8; }
  _bboxHandles(a) {
    const b = a.data.bbox;
    const [x,y] = this.toScreen(b.x, b.y);
    const w = b.w*this.view.scale, h = b.h*this.view.scale;
    return [
      {k:"nw", x, y}, {k:"n", x:x+w/2, y}, {k:"ne", x:x+w, y},
      {k:"w", x, y:y+h/2}, {k:"e", x:x+w, y:y+h/2},
      {k:"sw", x, y:y+h}, {k:"s", x:x+w/2, y:y+h}, {k:"se", x:x+w, y:y+h},
    ];
  }

  // ---------- 命中测试 ----------
  hitVertex(x, y, r) {
    for (const a of this.anns) {
      if (a.type !== "polygon" || a.locked) continue;
      for (let i = 0; i < a.data.polygon.length; i++) {
        const [sx, sy] = this.toScreen(a.data.polygon[i][0], a.data.polygon[i][1]);
        if (Math.hypot(sx-x, sy-y) <= r) return { ann: a, vi: i };
      }
    }
    return null;
  }
  hitHandle(x, y) {
    const a = this.anns.find(v => v.id === this.sel);
    if (!a || a.locked || (a.type !== "bbox" && a.type !== "ellipse")) return null;
    for (const h of this._bboxHandles(a)) {
      if (Math.abs(h.x-x) <= 7 && Math.abs(h.y-y) <= 7) return { ann: a, k: h.k };
    }
    return null;
  }
  hitAnn(x, y) {
    const pt = this.toImage(x, y);
    for (let i = this.anns.length - 1; i >= 0; i--) {
      const a = this.anns[i];
      if (a.locked) continue;
      if (a.type === "bbox") {
        const b = a.data.bbox;
        const m = 3 / this.view.scale;
        if (pt[0] >= b.x-m && pt[0] <= b.x+b.w+m && pt[1] >= b.y-m && pt[1] <= b.y+b.h+m) return a;
      } else if (a.type === "ellipse") {
        const b = a.data.bbox;
        const cx = b.x + b.w/2, cy = b.y + b.h/2;
        const rx = Math.max(b.w/2, 1e-6), ry = Math.max(b.h/2, 1e-6);
        const dx = (pt[0]-cx)/rx, dy = (pt[1]-cy)/ry;
        if (dx*dx + dy*dy <= 1.05) return a;
      } else if (a.type === "mask") {
        const b = a.data.bbox || {};
        const m = 2 / this.view.scale;
        if (pt[0] < (b.x ?? 0) - m || pt[0] > (b.x ?? 0) + (b.w ?? 0) + m
            || pt[1] < (b.y ?? 0) - m || pt[1] > (b.y ?? 0) + (b.h ?? 0) + m) continue;
        const cv = this._maskCanvas(a);
        if (!cv) continue;
        const kx = cv._mw / cv.width;
        const ky = cv._mh / cv.height;
        const px = Math.floor(pt[0] / kx), py = Math.floor(pt[1] / ky);
        if (px < 0 || py < 0 || px >= cv._mw || py >= cv._mh) continue;
        const ctx2 = cv.getContext("2d");
        const d = ctx2.getImageData(px, py, 1, 1).data;
        if (d[3] > 8) return a;
      } else {
        const poly = (a.data.polygon || []).map(p=>[+p[0],+p[1]]);
        if (poly.length >= 3 && this._pip(pt, poly)) return a;
      }
    }
    return null;
  }
  _pip(pt, poly) {
    let inside = false;
    for (let i = 0, j = poly.length-1; i < poly.length; j = i++) {
      const [xi, yi] = poly[i], [xj, yj] = poly[j];
      if ((yi > pt[1]) !== (yj > pt[1]) && pt[0] < (xj-xi)*(pt[1]-yi)/(yj-yi)+xi) inside = !inside;
    }
    return inside;
  }
  hitEdge(x, y) {
    // 多边形边命中：边的中间 1/3 段 → {ann, idx, mid}（插入顶点，悬停显 +）；两端 1/3 → {ann, idx, drag}（拖整条边）
    const pt = this.toImage(x, y);
    const tol = 10 / this.view.scale;
    for (const a of this.anns) {
      if (a.type !== "polygon" || a.locked) continue;
      const pts = a.data.polygon;
      for (let i = 0; i < pts.length; i++) {
        const p1 = pts[i], p2 = pts[(i+1)%pts.length];
        const mid = [(p1[0]+p2[0])/2, (p1[1]+p2[1])/2];
        const d = this._distToSeg(pt, [p1[0],p1[1]], [p2[0],p2[1]]);
        if (d < tol) {
          // 投影点沿边到中点的距离；中间 1/3（即距中点 < 边长的 1/6）为插入区
          const segLen = Math.hypot(p2[0]-p1[0], p2[1]-p1[1]);
          const distMid = Math.hypot(pt[0]-mid[0], pt[1]-mid[1]);
          if (distMid < Math.max(tol * 2.2, segLen / 6)) return { ann: a, idx: i+1, mid };
          return { ann: a, idx: i, drag: true, p1: [p1[0], p1[1]], p2: [p2[0], p2[1]] };
        }
      }
    }
    return null;
  }
  _distToSeg(p, a, b) {
    const dx = b[0]-a[0], dy = b[1]-a[1];
    const l2 = dx*dx+dy*dy;
    if (!l2) return Math.hypot(p[0]-a[0], p[1]-a[1]);
    let t = ((p[0]-a[0])*dx + (p[1]-a[1])*dy) / l2;
    t = Math.max(0, Math.min(1, t));
    return Math.hypot(p[0]-(a[0]+t*dx), p[1]-(a[1]+t*dy));
  }

  // ---------- 撤销（命令快照，手势级合并，上限 100） ----------
  _snapshot() { return JSON.stringify(this.anns, Editor._skipInternal); }
  _beginGesture() { this._gestureBefore = this._snapshot(); }
  _endGesture(label, meta) {
    this._issueCache = new WeakMap();   // 标注变了，缓存过的校验结果全部失效
    const after = this._snapshot();
    if (after !== this._gestureBefore) {
      this.undoStack.push(Object.assign({ before: this._gestureBefore, after, label }, meta || {}));
      if (this.undoStack.length > 100) this.undoStack.shift();
      this.redoStack = [];
      this.opts.onChange && this.opts.onChange(label);
    }
    this._gestureBefore = null;
  }
  undo() {
    const cmd = this.undoStack.pop();
    if (!cmd) return;
    this.redoStack.push(cmd);
    // 防御：任何缺快照的命令都不允许把标注集打成 null（否则画布整体崩死）
    if (typeof cmd.before !== "string") { this.undoStack.pop(); this.redoStack.pop(); return; }
    let restored;
    try { restored = JSON.parse(cmd.before); } catch (err) { return; }
    if (!Array.isArray(restored)) return;
    this.anns = restored;
    this._issueCache = new WeakMap();
    this._selVertex = null;   // 撤销后 anns 是全新对象：旧顶点引用已悬空，必须清掉
    this.sel = this.anns.some(a => a.id === this.sel) ? this.sel : null;
    this.multi = new Set(this.sel ? [this.sel] : []);
    this.opts.onChange && this.opts.onChange("undo");
    this.requestRender();
  }
  redo() {
    const cmd = this.redoStack.pop();
    if (!cmd) return;
    if (typeof cmd.after !== "string") { this.redoStack.pop(); return; }
    let restored;
    try { restored = JSON.parse(cmd.after); } catch (err) { return; }
    if (!Array.isArray(restored)) return;
    this.undoStack.push(cmd);
    this.anns = restored;
    this._selVertex = null;   // 同 undo：重做后旧顶点引用悬空
    this.sel = this.anns.some(a => a.id === this.sel) ? this.sel : null;
    this.multi = new Set(this.sel ? [this.sel] : []);
    this.opts.onChange && this.opts.onChange("redo");
    this.requestRender();
  }

  // ---------- 事件 ----------
  _bindEvents() {
    const cv = this.cv;
    this._onDown = (e) => this._pointerDown(e);
    this._onMove = (e) => this._pointerMove(e);
    this._onUp = (e) => this._pointerUp(e);
    this._onWheel = (e) => this._wheel(e);
    this._onDbl = () => this._dblClick();
    this._onKey = (e) => this._key(e);
    this._onCtx = (e) => this._contextMenu(e);
    cv.addEventListener("pointerdown", this._onDown);
    cv.addEventListener("pointermove", this._onMove);
    cv.addEventListener("pointerup", this._onUp);
    cv.addEventListener("pointercancel", this._onUp);
    cv.addEventListener("wheel", this._onWheel, { passive: false });
    cv.addEventListener("dblclick", this._onDbl);
    cv.addEventListener("contextmenu", this._onCtx);
    window.addEventListener("keydown", this._onKey);
    window.addEventListener("keyup", this._onKeyUp);
  }
  _unbindEvents() {
    const cv = this.cv;
    cv.removeEventListener("pointerdown", this._onDown);
    cv.removeEventListener("pointermove", this._onMove);
    cv.removeEventListener("pointerup", this._onUp);
    cv.removeEventListener("pointercancel", this._onUp);
    cv.removeEventListener("wheel", this._onWheel);
    cv.removeEventListener("dblclick", this._onDbl);
    cv.removeEventListener("contextmenu", this._onCtx);
    window.removeEventListener("keydown", this._onKey);
    window.removeEventListener("keyup", this._onKeyUp);
  }
  _pos(e) {
    const r = this.cv.getBoundingClientRect();
    return [e.clientX - r.left, e.clientY - r.top];
  }

  _selectModifier(a, e) {
    const additive = e.ctrlKey || e.metaKey;
    const range = e.shiftKey && !additive;
    if (!additive && !range) return false;
    if (!a) {
      if (additive) this.setSelection([]);
      return true;
    }
    if (additive) {
      const s = new Set(this.multi);
      if (s.has(a.id)) s.delete(a.id); else s.add(a.id);
      let primary = this.sel;
      if (!s.size) primary = null;
      else if (primary === a.id && !s.has(a.id)) primary = [...s][s.size - 1];
      else primary = a.id;
      this.setSelection([...s], primary);
      return true;
    }
    const ids = this.anns.map((x) => x.id);
    const from = this.sel ? ids.indexOf(this.sel) : -1;
    const to = ids.indexOf(a.id);
    if (from < 0 || to < 0) {
      this.setSelection([a.id], a.id);
      return true;
    }
    const [lo, hi] = from < to ? [from, to] : [to, from];
    this.setSelection(ids.slice(lo, hi + 1), a.id);
    return true;
  }

  _altPickClass(x, y, e) {
    if (!e.altKey) return;
    const a = (this.sel && this.anns.find((v) => v.id === this.sel)) || this.hitAnn(x, y);
    if (a) this.setActiveClass(a.class_id);
  }

  _pointerDown(e) {
    this.cv.setPointerCapture(e.pointerId);
    this._lastTouch = e.pointerType === "touch";
    this._pointers.set(e.pointerId, this._pos(e));
    if (this._pointers.size === 2) {
      if (this._paint) this._paintEnd();   // 第二根手指落下 = 改为双指缩放，先把笔画收尾
      this._pinchStart(); this._cancelDrawing(); return;
    }
    const [x, y] = this._pos(e);
    const touch = e.pointerType === "touch";

    // 双指结束后的单指（移动工具）或空格平移
    if (this.tool === "move" || this._spaceDown || (touch && this.tool !== "select" && this._twoFingerWasActive)) {
      this._drag = { kind: "pan", sx: x, sy: y, tx0: this.view.tx, ty0: this.view.ty };
      return;
    }
    if (touch && this.tool !== "select" && this.tool !== "rect"
        && this.tool !== "sam" && this.tool !== "mask") {
      // 触屏（选择/多边形/编辑/删除工具）：单指拖动 = 平移；轻点 = 打点/选中
      // 矩形工具除外——触屏拖拽必须能直接画框（手机标注主路径）
      // 掩码画笔同样除外：单指=涂/擦，双指=缩放平移（与桌面画画工具一致）
      this._drag = { kind: "pan", sx: x, sy: y, tx0: this.view.tx, ty0: this.view.ty, maybeTap: [x, y], tapTool: this.tool };
      return;
    }

    if (this.tool === "mask") {
      if (this._imgLoading || !this.img) return;
      // 橡皮擦：Alt+拖动 或 右键拖动（右键需配合 contextmenu 阻止）
      this._paintStart(x, y, e.button === 2 || e.altKey);
      return;
    }
    if (this.tool === "sam") {
      // 智能圈选：点一下目标 = 正样本；Alt+点 = 负样本；Shift+拖 = 框选
      if (this._imgLoading || !this.img) return;
      if (e.shiftKey && !touch) {
        this._samBoxStart = [x, y];
        this._samBoxCur = [x, y];
        this.requestRender();
        return;
      }
      const ip = this.toImage(x, y);
      this._sam.points.push([Math.round(ip[0] * 10) / 10, Math.round(ip[1] * 10) / 10]);
      this._sam.labels.push(e.altKey ? 0 : 1);
      this._requestSam();
      return;
    }

    const vr = this._vertexR();
    if (this.tool === "edit") {
      const v = this.hitVertex(x, y, vr);
      if (v) {
        this._beginGesture();
        this._drag = { kind: "vertex", ann: v.ann, vi: v.vi };
        this.setSelection([v.ann.id], v.ann.id);
        this._selVertex = { ann: v.ann, vi: v.vi };   // 选中该顶点
        this.requestRender();
        this._notifyDraw();
        return;
      }
      const em = this.hitEdge(x, y);
      if (em) {
        if (em.drag) {
          // 拖整条边：两端点一起平移，边保持原方向与长度，相邻两条边拉伸变形
          this._beginGesture();
          this._drag = { kind: "edge-move", ann: em.ann, idx: em.idx,
                         o1: em.p1, o2: em.p2, sx: x, sy: y };
          this.setSelection([em.ann.id], em.ann.id);
          this._selVertex = null;
          this.requestRender();
          this._notifyDraw();
          return;
        }
        this._beginGesture();
        em.ann.data.polygon.splice(em.idx, 0, [em.mid[0], em.mid[1]]);
        this._drag = { kind: "vertex", ann: em.ann, vi: em.idx };
        this.setSelection([em.ann.id], em.ann.id);
        this._selVertex = { ann: em.ann, vi: em.idx };   // 新增的顶点立即被选中
        this.requestRender();
        this._notifyDraw();
        return;
      }
      const a = this.hitAnn(x, y);
      if (a) {
        if (this._selectModifier(a, e)) { this._selVertex = null; this.requestRender(); this._notifyDraw(); return; }
        this.setSelection([a.id], a.id);
      }
      this._selVertex = null;   // 点到标注空白/空白处：取消顶点选中
      this.requestRender();
      this._notifyDraw();
      return;
    }
    if (this.tool === "rect" || this.tool === "ellipse") {
      this._altPickClass(x, y, e);
      // 只有当命中「当前选中标注」的控制点/顶点时才进入缩放；
      // 否则一律开新图形。原实现里 hitAnn(x,y) 命中任意标注都会抢走手势，
      // 导致「在已有框上再画一个框」变成移动旧框——这正是画不出第二个框的根因。
      const handle = this.hitHandle(x, y);
      if (handle) {
        this._beginGesture();
        // 缩放起点必须缓存：旧实现每帧 JSON.parse 整个撤销快照来找原 bbox，
        // 掩码多的图快照是 MB 级字符串，一次拖动每 mousemove 都解析一遍（卡顿源）
        this._drag = { kind: "bbox-" + handle.k, ann: handle.ann,
                       orig: JSON.parse(JSON.stringify(handle.ann.data.bbox)) };
        return;
      }
      this._drawing = { type: this.tool, start: this.toImage(x, y), cur: this.toImage(x, y), pointerId: e.pointerId };
      this._beginGesture();
      return;
    }
    if (this.tool === "polygon") {
      this._altPickClass(x, y, e);
      // 点删除模式（「撤销上一个点」按钮长亮）：点哪个已画的点就删哪个；
      // 未命中点时什么都不做，防止模式期间误加点/误闭合
      if (this.ptDelMode) {
        const di = this.hitDrawingPoint(x, y, vr);
        if (di >= 0) {
          this._drawing.pts.splice(di, 1);
          this.requestRender();
          this._notifyDraw();
        }
        return;
      }
      // 开始新的多边形时开启手势快照，否则闭合时 before 为 undefined，
      // undo() 里 JSON.parse(undefined) 会抛异常并把画布标注集打成 null。
      // 双击闭合的第二击不再另起新多边形（否则会立刻吃到「至少 3 个顶点」的困惑提示）
      if (!this._drawing && performance.now() - (this._lastCloseAt || 0) < 350) return;
      if (!this._drawing) { this._drawing = { type: "polygon", pts: [], pointerId: e.pointerId }; this._beginGesture(); }
      const ip = this.toImage(x, y);
      // 点击首点附近 → 闭合
      if (this._drawing.pts.length >= 3) {
        const [fx, fy] = this.toScreen(this._drawing.pts[0][0], this._drawing.pts[0][1]);
        if (Math.hypot(fx-x, fy-y) <= vr) { this._closePolygon(); return; }
      }
      this._drawing.pts.push([Math.round(ip[0]*10)/10, Math.round(ip[1]*10)/10]);
      this.requestRender();
      this._notifyDraw();
      return;
    }
    if (this.tool === "delete") {
      const v = this.hitVertex(x, y, vr);
      const a = v ? v.ann : this.hitAnn(x, y);
      if (a) {
        if (a.locked) { UI.toast("该标注已锁定：先解锁再删", "warn", 2400); return; }
        // 留置③：删除工具点到多边形「顶点」= 只删这个顶点（精度语义，与画多边形时
        // 「点哪个点删哪个点」一致）；点在边/框体上 = 删除整个标注。顶点删到剩 <3 个
        // 已无法构成多边形，则连同整个标注一起删。都可 Ctrl+Z 撤销。
        if (v && a.type === "polygon" && a.data.polygon.length > 3) {
          this._beginGesture();
          a.data.polygon.splice(v.vi, 1);
          if (this._selVertex && this._selVertex.ann === a) this._selVertex = null;
          this._endGesture("删除顶点");
          this._notifyDraw();
          this.requestRender();
          UI.toast(`已删除 1 个顶点（剩 ${a.data.polygon.length} 个，Ctrl+Z 可撤销）`, "info", 1600);
        } else {
          this.deleteAnn(a.id);
        }
      }
      return;
    }
    // select 工具
    const h = this.hitHandle(x, y);
    if (h && this.sel) {
      this._beginGesture();
      this._drag = { kind: "bbox-" + h.k, ann: h.ann,
                     orig: JSON.parse(JSON.stringify(h.ann.data.bbox)) };   // 缓存起点，理由同上
      return;
    }
    const v = this.hitVertex(x, y, vr);
    if (v && v.ann.id === this.sel) { this._beginGesture(); this._drag = { kind: "vertex", ann: v.ann, vi: v.vi }; return; }
    const a = this.hitAnn(x, y);
    if (a) {
      if (this._selectModifier(a, e)) return;
      // 多选整体拖动：点到多选集合里的标注时，所有选中且未锁定的标注一起走
      //（留置①：此前只动主选中，用户多选后想整组挪位置做不到）
      if (this.multi.has(a.id) && this.multi.size > 1) {
        const items = this.selectedAnns().filter((it) => !it.locked);
        if (items.length) {
          this._beginGesture();
          let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
          for (const it of items) {
            const b = this._annBBox(it);
            if (b) {
              minX = Math.min(minX, b.x); minY = Math.min(minY, b.y);
              maxX = Math.max(maxX, b.x + b.w); maxY = Math.max(maxY, b.y + b.h);
            }
          }
          this._drag = {
            kind: "group-move", sx: x, sy: y,
            items: items.map((it) => ({
              ann: it,
              origB: it.data.bbox ? JSON.parse(JSON.stringify(it.data.bbox)) : null,
              origP: it.data.polygon ? JSON.parse(JSON.stringify(it.data.polygon)) : null,
            })),
            bounds: isFinite(minX) ? { minX, minY, maxX, maxY } : null,
            lastDx: 0, lastDy: 0,
          };
          this.requestRender();
          return;
        }
      }
      this.setSelection([a.id], a.id);
      // 留置补充：椭圆/掩码此前在 select 工具下根本拖不动本体（只有框/多边形能拖）
      if (a.type === "bbox" || a.type === "ellipse") {
        this._beginGesture();
        this._drag = { kind: "bbox-move", ann: a, sx: x, sy: y, orig: JSON.parse(JSON.stringify(a.data.bbox)) };
      } else if (a.type === "polygon") {
        this._beginGesture();
        this._drag = { kind: "poly-move", ann: a, sx: x, sy: y, orig: JSON.parse(JSON.stringify(a.data.polygon)) };
      } else if (a.type === "mask") {
        this._beginGesture();
        this._drag = { kind: "mask-move", ann: a, sx: x, sy: y, lastDx: 0, lastDy: 0 };
      }
      this.requestRender();
    } else {
      if (!this._selectModifier(null, e)) this.setSelection([]);
      this._drag = { kind: "pan", sx: x, sy: y, tx0: this.view.tx, ty0: this.view.ty }; // 空白处拖拽平移
    }
  }

  _pointerMove(e) {
    if (this._pointers.has(e.pointerId)) this._pointers.set(e.pointerId, this._pos(e));
    if (this._pointers.size === 2 && this._pinch) { this._pinchMove(); return; }
    const [x, y] = this._pos(e);
    if (this._paint) {
      const ip = this.toImage(x, y);
      this._paintDot(this._paint.last, ip);
      this._paint.last = ip;
      return;
    }
    // 悬停态：光标必须每轮重算（旧实现只设不 reset，拖边提示的 ns-resize 移开后会一直黏着）
    if (!this._drag && !this._drawing) {
      const h = this.hitEdge(x, y);
      this._edgeMid = (h && !h.drag) ? h.mid : null;
      this._edgeDrag = (h && h.drag) ? h : null;
      const HANDLE_CURSOR = { n: "ns-resize", s: "ns-resize", e: "ew-resize", w: "ew-resize",
                              ne: "nesw-resize", sw: "nesw-resize", nw: "nwse-resize", se: "nwse-resize" };
      let cur = null;
      if (this._edgeDrag) cur = "ns-resize";
      else {
        const hh = this.hitHandle(x, y);
        if (hh) cur = HANDLE_CURSOR[hh.k] || "pointer";       // 八向缩放柄此前无任何悬停提示
        else if (this.hitVertex(x, y, this._vertexR())) cur = "pointer";
      }
      const hv = this.hitVertex(x, y, this._vertexR());
      const a = hv ? hv.ann : this.hitAnn(x, y);
      if (!cur && this.tool === "select" && a) cur = "move";  // 选择工具悬停可拖动物体：给移动提示
      this.cv.style.cursor = cur || (this.tool === "move" ? "grab"
        : (this.tool === "select" ? "default" : "crosshair"));
      const newHover = a ? a.id : null;
      if (newHover !== this.hover) { this.hover = newHover; this.requestRender(); }
      else if (this._edgeMid || this._edgeDrag) this.requestRender();
    }
    if (this._drawing && (this._drawing.type === "rect" || this._drawing.type === "ellipse")) { this._drawing.cur = this.toImage(x, y); this.requestRender(); return; }
    if (this._drawing && (this._drawing.type === "polygon")) { this._drawing.cur = this.toImage(x, y); this.requestRender(); return; }
    if (this._samBoxStart) { this._samBoxCur = [x, y]; this.requestRender(); return; }
    if (!this._drag) return;
    const d = this._drag;
    if (d.kind === "pan") {
      if (d.maybeTap && Math.hypot(x-d.sx, y-d.sy) > 8) d.maybeTap = null;
      this.view.tx = d.tx0 + (x - d.sx);
      this.view.ty = d.ty0 + (y - d.sy);
      this.cv.style.cursor = "grabbing";
      this.requestRender();
      return;
    }
    const ip = this.toImage(x, y);
    if (d.kind === "edge-move") {
      // 平移整条边：两端点随位移一起动，保持边的向量不变
      const dx = (x - d.sx) / this.view.scale, dy = (y - d.sy) / this.view.scale;
      const n = d.ann.data.polygon.length;
      const p1 = d.ann.data.polygon[d.idx];
      const p2 = d.ann.data.polygon[(d.idx + 1) % n];
      // 只有图片尺寸已知时才做边界钳制；否则直接按位移写（避免 Math.min 得 NaN）
      const cx1 = Math.round(d.o1[0] + dx) * 10 / 10, cy1 = Math.round(d.o1[1] + dy) * 10 / 10;
      const cx2 = Math.round(d.o2[0] + dx) * 10 / 10, cy2 = Math.round(d.o2[1] + dy) * 10 / 10;
      if (this.imgW && this.imgH) {
        p1[0] = Math.min(Math.max(cx1, 0), this.imgW);
        p1[1] = Math.min(Math.max(cy1, 0), this.imgH);
        p2[0] = Math.min(Math.max(cx2, 0), this.imgW);
        p2[1] = Math.min(Math.max(cy2, 0), this.imgH);
      } else {
        p1[0] = cx1; p1[1] = cy1; p2[0] = cx2; p2[1] = cy2;
      }
      this.requestRender();
      return;
    }
    if (d.kind === "vertex") {
      let px = ip[0], py = ip[1];
      const snapped = (!e.altKey && d.ann.type === "polygon") ? this._snapVertex(px, py) : null;
      if (snapped) {
        px = snapped[0]; py = snapped[1];
        this._snapGlow = { annId: d.ann.id, vi: d.vi };
      } else {
        this._snapGlow = null;
      }
      const clamped = [
        Math.min(Math.max(px, 0), this.imgW || px),
        Math.min(Math.max(py, 0), this.imgH || py),
      ];
      d.ann.data.polygon[d.vi] = [Math.round(clamped[0] * 10) / 10, Math.round(clamped[1] * 10) / 10];
      this.requestRender();
      return;
    }
    if (d.kind === "bbox-move") {
      const dx = (x - d.sx) / this.view.scale, dy = (y - d.sy) / this.view.scale;
      // 与顶点编辑一致：钳制在图片范围内（拖出图外会造成 out_of_bounds 卡导出）
      const nx = d.orig.x + dx, ny = d.orig.y + dy;
      d.ann.data.bbox.x = Math.round((this.imgW ? Math.min(Math.max(nx, 0), Math.max(0, this.imgW - d.orig.w)) : nx) * 10) / 10;
      d.ann.data.bbox.y = Math.round((this.imgH ? Math.min(Math.max(ny, 0), Math.max(0, this.imgH - d.orig.h)) : ny) * 10) / 10;
      this.requestRender();
      return;
    }
    if (d.kind === "poly-move") {
      const dx0 = (x - d.sx) / this.view.scale, dy0 = (y - d.sy) / this.view.scale;
      // 整体平移钳制：以多边形包围盒贴住图片边界为限（顶点级拖动早已钳制，这里补齐一致）
      let cdx = dx0, cdy = dy0;
      if (this.imgW && this.imgH && d.orig.length) {
        const xs = d.orig.map(p => p[0]), ys = d.orig.map(p => p[1]);
        const minX = Math.min(...xs), maxX = Math.max(...xs);
        const minY = Math.min(...ys), maxY = Math.max(...ys);
        cdx = Math.min(Math.max(dx0, -minX), Math.max(0, this.imgW - maxX));
        cdy = Math.min(Math.max(dy0, -minY), Math.max(0, this.imgH - maxY));
      }
      d.ann.data.polygon = d.orig.map(p => [Math.round((p[0]+cdx)*10)/10, Math.round((p[1]+cdy)*10)/10]);
      this.requestRender();
      return;
    }
    if (d.kind === "mask-move") {
      // 掩码本体拖动（留置补充）：RLE 平移按整数步长做增量（浮点会采样错位），
      // 出界部分由 _translateMaskData 裁掉；缓存色失效让渲染按新 RLE 重画
      const dxr = Math.round((x - d.sx) / this.view.scale), dyr = Math.round((y - d.sy) / this.view.scale);
      const stepX = dxr - d.lastDx, stepY = dyr - d.lastDy;
      if (stepX || stepY) {
        Editor._translateMaskData(d.ann.data, stepX, stepY, this.imgW, this.imgH);
        d.ann._maskKey = null;
        d.lastDx = dxr; d.lastDy = dyr;
        this.requestRender();
      }
      return;
    }
    if (d.kind === "group-move") {
      // 多选整体拖动：整体包围盒钳制在图内；掩码成员按整数增量平移，矢量成员按原值重排
      let dx = (x - d.sx) / this.view.scale, dy = (y - d.sy) / this.view.scale;
      if (this.imgW && this.imgH && d.bounds) {
        dx = Math.min(Math.max(dx, -d.bounds.minX), Math.max(0, this.imgW - d.bounds.maxX));
        dy = Math.min(Math.max(dy, -d.bounds.minY), Math.max(0, this.imgH - d.bounds.maxY));
      }
      const dxr = Math.round(dx), dyr = Math.round(dy);
      const stepX = dxr - d.lastDx, stepY = dyr - d.lastDy;
      for (const it of d.items) {
        if (it.ann.type === "mask") {
          if (stepX || stepY) {
            Editor._translateMaskData(it.ann.data, stepX, stepY, this.imgW, this.imgH);
            it.ann._maskKey = null;
          }
        } else if (it.origB) {
          it.ann.data.bbox.x = Math.round((it.origB.x + dxr) * 10) / 10;
          it.ann.data.bbox.y = Math.round((it.origB.y + dyr) * 10) / 10;
        } else if (it.origP) {
          it.ann.data.polygon = it.origP.map(p =>
            [Math.round((p[0] + dxr) * 10) / 10, Math.round((p[1] + dyr) * 10) / 10]);
        }
      }
      d.lastDx = dxr; d.lastDy = dyr;
      this.requestRender();
      return;
    }
    if (d.kind && d.kind.startsWith("bbox-")) {  // 八方向缩放
      const k = d.kind.slice(5);
      const b = d.ann.data.bbox;
      let { x: bx, y: by, w: bw, h: bh } = d.orig;   // 拖拽起点缓存（旧实现每帧解析全量撤销快照）
      if (k.includes("e")) bw = ip[0] - bx;
      if (k.includes("s")) bh = ip[1] - by;
      if (k.includes("w")) { const x2 = bx + bw; bx = ip[0]; bw = x2 - bx; }
      if (k.includes("n")) { const y2 = by + bh; by = ip[1]; bh = y2 - by; }
      // 边界钳制 + 最小尺寸：对边不让拖翻（负宽高会落成 zero_size 卡校验），
      // 行为与顶点拖动的边界钳制对齐
      if (this.imgW && this.imgH) {
        bx = Math.min(Math.max(bx, 0), this.imgW);
        by = Math.min(Math.max(by, 0), this.imgH);
        bw = Math.min(Math.max(bw, 0.1), this.imgW - bx);
        bh = Math.min(Math.max(bh, 0.1), this.imgH - by);
      }
      b.x = Math.round(bx*10)/10; b.y = Math.round(by*10)/10;
      b.w = Math.round(bw*10)/10; b.h = Math.round(bh*10)/10;
      this.requestRender();
    }
  }

  _pointerUp(e) {
    this._pointers.delete(e.pointerId);
    if (this._pointers.size < 2) this._pinch = null;
    if (this._paint) { this._paintEnd(); return; }
    const [x, y] = this._pos(e);
    if (this._samBoxStart) {
      const a = this._samBoxStart, b = this._samBoxCur || [x, y];
      this._samBoxStart = null; this._samBoxCur = null;
      const ia = this.toImage(a[0], a[1]), ib = this.toImage(b[0], b[1]);
      const box = [Math.min(ia[0], ib[0]), Math.min(ia[1], ib[1]),
                   Math.max(ia[0], ib[0]), Math.max(ia[1], ib[1])];
      if (box[2] - box[0] > 3 && box[3] - box[1] > 3) {
        this._sam.box = box.map((v) => Math.round(v * 10) / 10);
        this._requestSam();
      } else {
        this.requestRender();
      }
      return;
    }
    const d = this._drag;
    if (d && d.kind === "pan" && d.maybeTap) {
      // 触屏轻点：按原工具执行打点/起框
      this._drag = null;
      const [tx, ty] = d.maybeTap;
      if (d.tapTool === "polygon") {
        this.tool = "polygon";
        if (!this._drawing) { this._drawing = { type: "polygon", pts: [] }; this._beginGesture(); }
        const ip = this.toImage(tx, ty);
        if (this._drawing.pts.length >= 3) {
          const [fx, fy] = this.toScreen(this._drawing.pts[0][0], this._drawing.pts[0][1]);
          if (Math.hypot(fx-tx, fy-ty) <= this._vertexR()) { this._closePolygon(); return; }
        }
        this._drawing.pts.push([Math.round(ip[0]*10)/10, Math.round(ip[1]*10)/10]);
        this.requestRender();
        this._notifyDraw();
      } else {
        this.tool = "rect";
        this._drawing = { type: "rect", start: this.toImage(tx, ty), cur: this.toImage(tx, ty) };
        this._beginGesture();
        // 轻点矩形：立即生成小矩形进入缩放（触屏无 hover 拖拽场景兜底）
        setTimeout(() => { if (this._drawing && this._drawing.type === "rect" && !this._drawing.cur) this.requestRender(); }, 50);
      }
      return;
    }
    this._drag = null;
    this._snapGlow = null;
    this._edgeMid = null;
    this._edgeDrag = null;
    this.cv.style.cursor = this.tool === "move" ? "grab"
      : (this.tool === "select" ? "default" : "crosshair");
    if (this._drawing && (this._drawing.type === "rect" || this._drawing.type === "ellipse") && this._gestureBefore != null) {
      const s = this._drawing.start, c = this.toImage(x, y);
      const b = { x: Math.min(s[0], c[0]), y: Math.min(s[1], c[1]),
                  w: Math.abs(c[0]-s[0]), h: Math.abs(c[1]-s[1]) };
      const shape = this._drawing.type;
      this._drawing = null;
      if (b.w * b.h > 9) {
        const box = { x: Math.round(b.x*10)/10, y: Math.round(b.y*10)/10,
                      w: Math.round(b.w*10)/10, h: Math.round(b.h*10)/10 };
        this.anns.push({
          id: crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2),
          // 注意：矩形必须落成 "bbox"（不是 "rect"）——全链路的类型契约是
          // bbox/polygon/ellipse，"rect" 会被服务端校验判为未知类型并阻断导出。
          class_id: this.activeClass, type: shape === "ellipse" ? "ellipse" : "bbox",
          data: { bbox: box },
          source: "manual", confidence: null, reviewed: false,
          created_at: Date.now() / 1000,
        });
        this.sel = this.anns[this.anns.length-1].id;
        this.multi = new Set([this.sel]);
        this._notifySelect();
        this._endGesture(shape === "ellipse" ? "新增椭圆" : "新增矩形");
        if (!this.cfg.continuous) {
          this.setTool("select");
          this.opts.onToolChange && this.opts.onToolChange("select");
        }
      } else {
        this._gestureBefore = null;
      }
    }
    if (this._gestureBefore != null && (d && d.kind !== "pan")) this._endGesture(d ? d.kind : "edit");
    this.requestRender();
  }

  _pinchStart() {
    const [p1, p2] = [...this._pointers.values()];
    this._pinch = {
      d0: Math.hypot(p2[0]-p1[0], p2[1]-p1[1]),
      s0: this.view.scale,
      c0: [(p1[0]+p2[0])/2, (p1[1]+p2[1])/2],
      t0: [this.view.tx, this.view.ty],
    };
    this._twoFingerWasActive = true;
    setTimeout(() => { this._twoFingerWasActive = false; }, 1500);
  }
  _pinchMove() {
    const [p1, p2] = [...this._pointers.values()];
    const d = Math.hypot(p2[0]-p1[0], p2[1]-p1[1]);
    if (!this._pinch || !this._pinch.d0) return;
    const target = Math.min(this.view.fitScale*8, Math.max(this.view.fitScale*0.1, this._pinch.s0 * d / this._pinch.d0));
    const [cx, cy] = this._pinch.c0;
    const k = target / this.view.scale;
    this.view.tx = cx - (cx - this.view.tx) * k;
    this.view.ty = cy - (cy - this.view.ty) * k;
    this.view.scale = target;
    // 双指平移（首帧无 lastMid，位移应为 0，不能用绝对中点坐标当增量）
    const mid = [(p1[0]+p2[0])/2, (p1[1]+p2[1])/2];
    if (this._pinch.lastMid) {
      this.view.tx += mid[0] - this._pinch.lastMid[0];
      this.view.ty += mid[1] - this._pinch.lastMid[1];
    }
    this._pinch.lastMid = mid;
    this.requestRender();
    this.opts.onZoom && this.opts.onZoom(this.zoomPercent());
  }

  _wheel(e) {
    e.preventDefault();
    const [x, y] = this._pos(e);
    const factor = Math.exp(-e.deltaY * 0.0015);
    this.zoomTo((this.view.scale * factor) / this.view.fitScale, x, y);
  }

  _dblClick() {
    if (this._drawing && this._drawing.type === "polygon") this._closePolygon();
  }

  _closePolygon() {
    this.ptDelMode = false;   // 闭合（含失败）都退出点删除模式，按钮高亮由 syncToolbarState 同步
    this._lastCloseAt = performance.now();   // 双击闭合的第二击会再开新多边形，靠时间窗拦掉
    const raw = this._drawing.pts;
    // 双击闭合的固定产物：第一击加点、第二击在同一位置再加一个点 → 相邻重复顶点
    //（零长边，导出后是脏数据）。闭合前去重。
    const pts = raw.filter((p, i) => i === 0 ||
      Math.hypot(p[0] - raw[i - 1][0], p[1] - raw[i - 1][1]) > 0.05);
    this._drawing = null;
    if (pts.length < 3) {   // 顶点 <3 禁止闭合
      UI.toast("多边形至少需要 3 个顶点，已取消", "warn");
      this._gestureBefore = null;
      this.requestRender();
      return;
    }
    this.anns.push({
      id: crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2),
      class_id: this.activeClass, type: "polygon",
      data: { polygon: pts },
      source: "manual", confidence: null, reviewed: false,
      created_at: Date.now() / 1000,
    });
    this.sel = this.anns[this.anns.length-1].id;
    this.multi = new Set([this.sel]);
    this._notifySelect();
    this._endGesture("新增多边形");
    this.requestRender();
    if (!this.cfg.continuous) {
      this.setTool("select");
      this.opts.onToolChange && this.opts.onToolChange("select");
    }
  }
  _cancelDrawing() {
    this.ptDelMode = false;
    if (this._drawing) { this._drawing = null; this._gestureBefore = null; this.requestRender(); }
  }
  /* 绘制多边形时撤销上一个点；删完则取消绘制。供退格键与「撤销点」按钮共用。 */
  undoPoint() {
    if (!(this._drawing && this._drawing.type === "polygon" && this._drawing.pts.length > 0)) {
      return false;
    }
    this._drawing.pts.pop();
    if (!this._drawing.pts.length) {
      this._cancelDrawing();
      UI.toast("已取消多边形", "info", 1400);
    } else {
      this.requestRender();
      UI.toast(`已删除一个顶点（剩 ${this._drawing.pts.length} 个）`, "info", 1200);
    }
    this._notifyDraw();
    return true;
  }
  _notifyDraw() { this.opts.onDrawChange && this.opts.onDrawChange(); }
  /* 删除「选中」的顶点（顶点编辑模式下点击某个顶点后）；顶点 <3 时删除整个多边形。 */
  deleteSelectedVertex() {
    const sv = this._selVertex;
    if (!sv || !sv.ann || !(sv.ann.data && Array.isArray(sv.ann.data.polygon))) return false;
    const ann = sv.ann;
    if (ann.locked) { UI.toast("该标注已锁定：先解锁再删点", "warn", 2200); return true; }
    this._beginGesture();
    ann.data.polygon.splice(sv.vi, 1);
    if (ann.data.polygon.length < 3) {
      this.anns = this.anns.filter((x) => x.id !== ann.id);
      if (this.sel === ann.id) this.sel = null;
      this.multi.delete(ann.id);
      UI.toast("顶点少于 3 个，已删除整个多边形", "info", 1600);
    } else {
      UI.toast("已删除选中的顶点", "info", 1200);
    }
    this._selVertex = null;
    this._endGesture("删除顶点");
    this._notifyDraw();
    this.requestRender();
    return true;
  }
  /* 「删除点」按钮 / 退格键统一入口：优先删选中顶点，其次删绘制中的最后一个点。 */
  removePoint() {
    if (this.deleteSelectedVertex()) return true;
    return this.undoPoint();
  }
  /* 点删除模式：命中绘制中多边形已放置的某个点，返回下标（-1 = 未命中）。 */
  hitDrawingPoint(x, y, vr) {
    if (!(this._drawing && this._drawing.type === "polygon" && this._drawing.pts.length)) return -1;
    let best = -1, bestD = vr;
    for (let i = 0; i < this._drawing.pts.length; i++) {
      const [sx, sy] = this.toScreen(this._drawing.pts[i][0], this._drawing.pts[i][1]);
      const d = Math.hypot(sx - x, sy - y);
      if (d <= bestD) { bestD = d; best = i; }
    }
    return best;
  }
  /* 右键菜单：标注上 = 复制/锁定·解锁/删除；空白 = 粘贴到此处/全选/适应窗口。 */
  _contextMenu(e) {
    e.preventDefault();                                  // 屏蔽 WebView2 原生菜单
    if (this.tool === "mask") return;                    // 掩码画笔的右键拖 = 橡皮擦，不弹菜单
    const [x, y] = this._pos(e);
    const imgPt = this.toImage(x, y);
    const hit = this.hitAnn(x, y);
    const hasClip = !!(this.clipboard && this.clipboard.items && this.clipboard.items.length);
    const items = [];
    if (hit) {
      items.push({ label: "复制标注", action: () => { this.setSelection([hit.id], hit.id); this.copySelection(); } });
      items.push(hit.locked
        ? { label: "解锁标注", action: () => { this.setSelection([hit.id], hit.id); this.toggleLock(false); } }
        : { label: "锁定标注", action: () => { this.setSelection([hit.id], hit.id); this.toggleLock(true); } });
      items.push({ sep: true });
      items.push({ label: "删除标注", danger: true, action: () => this.deleteAnn(hit.id) });
      items.push({ sep: true });
    }
    items.push({ label: "粘贴到此处", disabled: !hasClip, action: () => this.pasteAt(imgPt) });
    items.push({
      label: hit ? "取消选择" : "全选标注",
      disabled: !hit && !this.anns.length,
      action: () => hit ? this.setSelection([]) : this.setSelection(this.anns.filter((a) => !a.locked).map((a) => a.id)),
    });
    items.push({ sep: true });
    items.push({ label: "适应窗口 (F)", action: () => this.fit() });
    UI.ctxMenu(items, e.clientX, e.clientY);
  }
  /* 右键粘贴：粘出剪贴板内容后整体平移，把结果的包围盒中心对准右键位置（越界自动夹回图内）。 */
  pasteAt(imgPt) {
    if (!imgPt) return this.pasteClipboard();
    const before = new Set(this.anns.map((a) => a.id));
    this.pasteClipboard();
    const added = this.anns.filter((a) => !before.has(a.id));
    if (!added.length) return;
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (const a of added) {
      if (a.type === "polygon") {
        for (const p of (a.data.polygon || [])) {
          minX = Math.min(minX, p[0]); minY = Math.min(minY, p[1]);
          maxX = Math.max(maxX, p[0]); maxY = Math.max(maxY, p[1]);
        }
      } else if (a.data && a.data.bbox) {
        const b = a.data.bbox;
        minX = Math.min(minX, b.x); minY = Math.min(minY, b.y);
        maxX = Math.max(maxX, b.x + b.w); maxY = Math.max(maxY, b.y + b.h);
      }
    }
    if (!isFinite(minX)) return;
    let dx = Math.round(imgPt[0] - (minX + maxX) / 2);
    let dy = Math.round(imgPt[1] - (minY + maxY) / 2);
    dx = Math.round(Math.max(-minX, Math.min(this.imgW - maxX, dx)));
    dy = Math.round(Math.max(-minY, Math.min(this.imgH - maxY, dy)));
    if (!dx && !dy) return;
    for (const a of added) {
      if (a.type === "polygon") {
        for (const p of (a.data.polygon || [])) { p[0] = Math.round((p[0] + dx) * 10) / 10; p[1] = Math.round((p[1] + dy) * 10) / 10; }
      } else if (a.data && a.data.bbox) {
        const b = a.data.bbox;
        b.x = Math.round((b.x + dx) * 10) / 10; b.y = Math.round((b.y + dy) * 10) / 10;
      }
    }
    this.requestRender();
  }

  _key(e) {
    if (document.querySelector(".modal-mask:not(.hidden)")) return;
    // 视图页（图片/类别/统计…）里画布是隐藏的，标注快捷键必须停用，
    // 否则按 Delete / 方向键会改到看不见的标注
    if (document.body.classList.contains("view-open")) return;
    if (e.target && typeof e.target.matches === "function" &&
        e.target.matches("input, select, textarea")) return;
    // SAM 有待确认掩码时 Enter 必须确认，且要先于下面的按钮焦点守卫：
    // 点完工具栏按钮后焦点留在按钮上，Enter 会被守卫交给按钮吞掉，
    // 用户以为确认了，实际画布上只是预览——一换图预览消失，标注就「丢了」（实测踩过）
    if (e.key === "Enter" && this.tool === "sam" &&
        (this._sam.points.length || this._sam.polygon)) {
      e.preventDefault();
      this.commitSam();
      return;
    }
    // 焦点在按钮/列表行上时，Space 和 Enter 交给控件本身（避免同时触发平移/闭合多边形）
    if (e.target && e.target.closest &&
        e.target.closest("button, a, [role=button]") &&
        (e.code === "Space" || e.key === "Enter")) return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "c") {
      e.preventDefault(); this.copySelection(); return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "v") {
      e.preventDefault(); this.pasteClipboard(); return;
    }
    if (e.code === "Space") { this._spaceDown = true; this.cv.style.cursor = "grab"; e.preventDefault(); return; }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
      // 注意分支顺序：Ctrl+Shift+Z 也是 key="z"，必须先判 Shift 走重做，
      // 否则会被下面的撤销分支拦截，重做快捷键永远失效（实测踩过）
      e.preventDefault();
      if (e.shiftKey) this.redo(); else this.undo();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "y") { e.preventDefault(); this.redo(); return; }
    // 退格删除点：优先删「选中的顶点」，其次删绘制中的最后一个点
    if (e.key === "Backspace" && (this._selVertex || (this._drawing && this._drawing.type === "polygon"))) {
      e.preventDefault();
      this.removePoint();
      return;
    }
    if (e.key === "Delete" || e.key === "Backspace") {
      const items = this.selectedAnns();
      if (items.length) {
        const unlocked = items.filter((a) => !a.locked);
        if (!unlocked.length) {
          UI.toast("选中的标注已锁定：按 Shift+L 或点列表里的锁解锁", "warn", 2600);
          return;
        }
        this._beginGesture();
        const ids = new Set(unlocked.map((a) => a.id));
        this.anns = this.anns.filter((a) => !ids.has(a.id));
        this.setSelection([]);
        this._endGesture("删除标注");
        if (unlocked.length < items.length) {
          UI.toast(`已删除 ${unlocked.length} 个；${items.length - unlocked.length} 个锁定标注未删除`,
            "info", 2600);
        } else {
          UI.toast(`已删除 ${unlocked.length} 个标注（Ctrl+Z 可撤销）`, "success", 1800);
        }
      }
      return;
    }
    if (e.key === "Escape") {
      if (this.ptDelMode) { this.ptDelMode = false; this.requestRender(); return; }   // 先退点删除模式，别把整个多边形取消了
      // 拖拽/缩放/顶点拖动进行中：取消本次手势并恢复手势前快照。
      // 旧实现 Esc 完全不理会 _drag——移动/缩放拖到一半按 Esc 既停不下也撤不回，
      // 用户只能拖回去「凭手感还原」。平移手势无快照，直接松手即可。
      if (this._drag) {
        if (this._drag.kind !== "pan" && this._gestureBefore != null) {
          try {
            const restored = JSON.parse(this._gestureBefore);
            if (Array.isArray(restored)) {
              this.anns = restored;
              this._issueCache = new WeakMap();
              UI.toast("已取消本次拖动（恢复原位）", "info", 1400);
            }
          } catch (_) { /* 快照损坏时按普通 Esc 处理 */ }
          this._gestureBefore = null;
          this._selVertex = null;
          this._notifyDraw();
        }
        this._drag = null;
        this.cv.style.cursor = this.tool === "move" ? "grab"
          : (this.tool === "select" ? "default" : "crosshair");
        this.requestRender();
        return;
      }
      if (this._sam.points.length || this._sam.polygon) {
        this._resetSam();
        UI.toast("已取消智能圈选", "info", 1600);
        return;
      }
      this._cancelDrawing(); this.setSelection([]); this.requestRender(); return;
    }
    if (e.key.toLowerCase() === "f") { this.fit(); return; }
    if (e.key.toLowerCase() === "l") { this.toggleLock(e.shiftKey ? false : undefined); return; }
    if (e.key === "[") { this.cycleClass(-1); return; }
    if (e.key === "]") { this.cycleClass(1); return; }
    if (e.key === "Enter" && this.tool === "sam") { this.commitSam(); return; }
    if (e.key === "Enter" && this._drawing && this._drawing.type === "polygon") { this._closePolygon(); return; }
    if (/^[1-9]$/.test(e.key)) {
      const cid = parseInt(e.key, 10) - 1;
      const cls = this.classes.find(c => c.id === cid);
      if (!cls) return;
      this.setSelectedClass(cid);
      UI.toast(`当前类别：${cls.name}`, "info", 1200);
      return;
    }
    // 方向键微移（Shift 10px），作用于所有选中且未锁定的标注
    const moving = this.selectedAnns().filter((a) => !a.locked);
    if (moving.length && ["ArrowUp","ArrowDown","ArrowLeft","ArrowRight"].includes(e.key)) {
      e.preventDefault();
      const step = e.shiftKey ? 10 : 1;
      this._beginGesture();
      for (const a of moving) {
        if (a.type === "bbox" || a.type === "ellipse") {
          const b = a.data.bbox;
          if (e.key === "ArrowUp") b.y -= step;
          if (e.key === "ArrowDown") b.y += step;
          if (e.key === "ArrowLeft") b.x -= step;
          if (e.key === "ArrowRight") b.x += step;
          // 钳在图片范围内（与拖拽一致）：推出图外会落成 out_of_bounds 卡校验
          if (this.imgW) b.x = Math.min(Math.max(b.x, 0), Math.max(0, this.imgW - b.w));
          if (this.imgH) b.y = Math.min(Math.max(b.y, 0), Math.max(0, this.imgH - b.h));
        } else if (a.type === "polygon" && a.data.polygon) {
          const dx = e.key === "ArrowLeft" ? -step : e.key === "ArrowRight" ? step : 0;
          const dy = e.key === "ArrowUp" ? -step : e.key === "ArrowDown" ? step : 0;
          const pts = a.data.polygon;
          if (this.imgW && this.imgH && pts.length) {
            const minX = Math.min(...pts.map(p => p[0])), maxX = Math.max(...pts.map(p => p[0]));
            const minY = Math.min(...pts.map(p => p[1])), maxY = Math.max(...pts.map(p => p[1]));
            const cdx = Math.min(Math.max(dx, -minX), Math.max(0, this.imgW - maxX));
            const cdy = Math.min(Math.max(dy, -minY), Math.max(0, this.imgH - maxY));
            if (!cdx && !cdy) continue;
            for (const p of pts) { p[0] = Math.round((p[0] + cdx) * 10) / 10; p[1] = Math.round((p[1] + cdy) * 10) / 10; }
          } else {
            for (const p of pts) { p[0] += dx; p[1] += dy; }
          }
        } else if (a.type === "mask" && a.data && a.data.mask) {
          // 掩码微移：RLE 平移重编码，bbox/area 同步更新（此前 mask 被跳过，
          // 方向键按了没反应；平移出界部分裁掉，完全出界则不动）
          const dx = e.key === "ArrowLeft" ? -step : e.key === "ArrowRight" ? step : 0;
          const dy = e.key === "ArrowUp" ? -step : e.key === "ArrowDown" ? step : 0;
          Editor._translateMaskData(a.data, dx, dy, this.imgW, this.imgH);
        }
        // 其余类型无几何可微移，安全跳过
      }
      this._endGesture("微移");
      this.requestRender();
    }
  }

  _onKeyUp = (e) => {
    if (e.code === "Space") { this._spaceDown = false; this.cv.style.cursor = "default"; }
  };

  _notifySelect() { this.opts.onSelect && this.opts.onSelect(this.sel); }

  /* 外部直接改标注（如右栏改类别/复核）后调用 */
  externalChange(label = "外部修改") {
    this._issueCache = new WeakMap();
    this.requestRender();
    this.opts.onChange && this.opts.onChange(label);
  }
}
window.Editor = Editor;
window.VC = VC;
