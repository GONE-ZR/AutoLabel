/* AutoLabel 主应用：状态管理、面板渲染、上传/批量操作、任务进度、快照/导出编排 */
"use strict";

const S = {
  project: null, classes: [], images: [], filters: {}, selected: new Set(),
  curImage: null, curAnnotations: [], curVersion: 1,
  editor: null, saveTimer: null, saving: false,
  _openSeq: 0, _projSeq: 0,
  weights: [], yoloNames: [], exportStop: null, firstTunnelShown: false,
  classStats: null, alStatus: null, alTaskId: null,
  sam: null, ovPrompts: [], dlCheck: null, dlInfo: null, dlTaskId: null, samSeq: 0,
  imp: { format: "yolo", source: "", preview: null, classMap: {}, mode: "merge",
         step: 1, taskId: null },
  view: "canvas", layoutLegacy: false, viewMoved: [],
};

const $ = (id) => document.getElementById(id);

/* ---------- select 下拉弹层接管 ----------
   浏览器原生 <select> 的选项弹层不参与 DOM/CSS：位置由浏览器按「屏幕坐标」计算。
   页面缩放、移动端浏览器、弹窗内的控件等情况下，它会飘到窗口左上角、
   或者出现「从下往上滑一段才停住」的错位（CSS 完全管不到它）。
   这里拦掉原生弹层，改成页面内自绘浮层：始终贴住控件正下方展开；
   下方空间不足就向上翻；再按视口边界收敛，不会跑出屏幕。
   原生 select 仍然是唯一数据源——值、显示文本、disabled 都由它自己维护，
   只是不再由浏览器弹那个不受控的层。 */
const SelPop = (() => {
  let pop = null, cur = null, act = -1, openedAt = 0;

  function ensure() {
    if (pop) return pop;
    pop = document.createElement("div");
    pop.className = "sel-pop hidden";
    pop.setAttribute("role", "listbox");
    pop.addEventListener("mousedown", (e) => {
      const o = e.target.closest(".sel-opt");
      if (!o) return;
      e.preventDefault();          // 保住焦点，避免选择时页面跳动
      e.stopPropagation();
      pick(+o.dataset.i);
    });
    document.body.appendChild(pop);
    return pop;
  }

  function render(sel) {
    const p = ensure();
    p.innerHTML = Array.from(sel.options).map((o, i) =>
      `<div class="sel-opt${i === sel.selectedIndex ? " act" : ""}" role="option" data-i="${i}"` +
      ` aria-selected="${i === sel.selectedIndex}">${UI.esc(o.textContent)}</div>`).join("");
  }

  function place(sel) {
    const p = ensure();
    const r = sel.getBoundingClientRect();
    const vw = document.documentElement.clientWidth;
    const vh = document.documentElement.clientHeight;
    const GAP = 4, EDGE = 8, MAXH = 300;
    const w = Math.max(r.width, 150);
    p.style.width = w + "px";
    p.style.maxHeight = MAXH + "px";
    const h = Math.min(p.scrollHeight + 8, MAXH);          // 内容实际高度
    const below = vh - r.bottom - GAP - EDGE;
    const above = r.top - GAP - EDGE;
    const up = !(below >= h || below >= above);            // 下方放不下且不如上方 → 上翻
    const room = Math.max(88, Math.min(h, up ? above : below));
    p.style.maxHeight = room + "px";
    p.style.left = Math.max(EDGE, Math.min(r.left, vw - w - EDGE)) + "px";
    p.style.top = (up ? Math.max(EDGE, r.top - GAP - room) : r.bottom + GAP) + "px";
    p.classList.toggle("up", up);
  }

  function open(sel) {
    if (!sel || sel.disabled || sel.multiple || sel.options.length === 0) return;
    if (cur === sel) return;
    cur = sel; act = sel.selectedIndex; openedAt = Date.now();
    render(sel);
    const p = ensure();
    p.classList.remove("hidden");
    place(sel);
    // 首帧尺寸可能还没定，下一帧再校正一次，杜绝「先错位再跳正」
    requestAnimationFrame(() => { if (cur === sel) place(sel); });
  }

  function close() {
    if (!cur) return;
    cur = null; act = -1;
    if (pop) { pop.classList.add("hidden"); pop.innerHTML = ""; }
  }

  function pick(i) {
    const sel = cur;
    if (!sel || i < 0 || i >= sel.options.length) return close();
    close();
    if (sel.selectedIndex === i) return;
    sel.selectedIndex = i;
    sel.dispatchEvent(new Event("input", { bubbles: true }));
    sel.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function move(d) {
    if (!cur) return;
    act = Math.max(0, Math.min(cur.options.length - 1, act + d));
    Array.from(pop.children).forEach((el, i) => el.classList.toggle("act", i === act));
    const el = pop.children[act];
    if (el) el.scrollIntoView({ block: "nearest" });
  }

  // mousedown 的默认动作就是弹出原生列表——在这个阶段拦掉
  document.addEventListener("mousedown", (e) => {
    const sel = e.target.closest && e.target.closest("select");
    if (!sel || sel.disabled || sel.multiple) return;
    e.preventDefault();
    sel.focus({ preventScroll: true });
    if (cur === sel) close(); else open(sel);
  }, true);

  // 少数浏览器（iOS Safari）的 select 是在 click 的默认动作里弹原生选择器，
  // mousedown 拦不住，这里再补一道，防止出现「原生层 + 自绘层」叠两层
  document.addEventListener("click", (e) => {
    const sel = e.target.closest && e.target.closest("select");
    if (sel && !sel.disabled && !sel.multiple) e.preventDefault();
  }, true);

  // 键盘（空格/回车/方向键）同样会弹原生层，一并接管
  // 注：app 里「Esc 关闭弹窗」也是 document 捕获阶段监听，stopPropagation 拦不住同节点的
  //     其它监听器，必须用 stopImmediatePropagation，否则按 Esc 会把整个弹窗一起关掉。
  document.addEventListener("keydown", (e) => {
    const sel = e.target.closest && e.target.closest("select");
    if (!sel) {
      if (cur && e.key === "Escape") {
        e.preventDefault(); e.stopImmediatePropagation(); close();
      }
      return;
    }
    if ([" ", "Enter", "ArrowDown", "ArrowUp", "F4"].includes(e.key)) {
      e.preventDefault(); e.stopImmediatePropagation();
      if (cur !== sel) { open(sel); if (e.key !== "Enter" && e.key !== " ") move(e.key === "ArrowDown" ? 1 : -1); return; }
      if (e.key === "ArrowDown") move(1);
      else if (e.key === "ArrowUp") move(-1);
      else pick(act);
    } else if (e.key === "Escape") {
      if (cur === sel) { e.preventDefault(); e.stopImmediatePropagation(); close(); }
    } else if (e.key === "Tab") {
      close();
    }
  }, true);

  // 点空白处、页面滚动、改窗口大小 → 关闭
  document.addEventListener("pointerdown", (e) => {
    if (!cur) return;
    if (pop && pop.contains(e.target)) return;
    if (e.target.closest && e.target.closest("select") === cur) return;
    close();
  }, true);
  window.addEventListener("resize", close);
  document.addEventListener("scroll", (e) => {
    if (!cur) return;
    if (pop && (e.target === pop || pop.contains(e.target))) return;   // 弹层内部滚动不算
    if (Date.now() - openedAt < 200) return;                          // 打开瞬间的滚动忽略
    close();
  }, true);

  return { open, close };
})();

// 规范化 JSON：对象键排序后序列化，用于「内容是否真的变了」的稳定比较
function canon(v) {
  if (v === undefined) return "null";
  if (v === null || typeof v !== "object") return JSON.stringify(v);
  if (Array.isArray(v)) return "[" + v.map(canon).join(",") + "]";
  return "{" + Object.keys(v).sort().map(k => JSON.stringify(k) + ":" + canon(v[k])).join(",") + "}";
}

/* 全局兜底：任何未捕获异常/被拒绝的 Promise 都要有可见反馈。
   此前这类错误完全静默，表现就是「点了没反应」。 */
window.addEventListener("error", (e) => {
  // 显式取 stack 字符串：直接传 Error 对象时部分日志通道只保留首行，丢掉定位堆栈
  console.error("[window.error]", (e.error && e.error.stack) || e.message);
  if (window.UI && UI.toast) UI.toast("页面出错了：" + (e.message || "未知错误"), "error", 4000);
});
window.addEventListener("unhandledrejection", (e) => {
  const r = e.reason || {};
  if (r.code === "unauthorized") return;   // 401 已由 API 层统一跳登录
  console.error("[unhandledrejection]", r);
  if (window.UI && UI.toast) UI.toast("操作失败：" + (r.message || String(r)), "error", 4000);
});

/* ---------- 界面精简（隐藏非核心功能入口，仅改显示，后端逻辑不动） ---------- */
// 精简模式统一开关：受「设置 → 外观与布局 → 精简模式」控制，默认关闭（显示全部功能）。
// 旧的硬编码 SLIM_UI=true 已改为动态读取 al-slim，消除两套精简逻辑冲突（MS-A1 修复）。
function isSlimUI() {
  try { return localStorage.getItem("al-slim") === "1"; } catch (e) { return false; }
}
// 视图级黑名单：openView 时直接拦截，深链接/hash 也无法进入（旧版布局下不拦截）
const SLIM_HIDDEN_VIEWS = new Set(["stats", "snapshots"]);
const _SLIM_OPT_CACHE = [];   // 被精简模式移掉的 <option>：[选择器, value, 原始 HTML]
function _slimHideOptions() {
  [["#autoSource", "open"], ["#fltSort", "uncertainty"]].forEach(([sel, val]) => {
    const o = document.querySelector(`${sel} option[value="${val}"]`);
    if (!o) return;
    if (!_SLIM_OPT_CACHE.some((c) => c[0] === sel && c[1] === val)) {
      _SLIM_OPT_CACHE.push([sel, val, o.outerHTML]);
    }
    o.remove();
  });
}
function _slimRestoreOptions() {
  _SLIM_OPT_CACHE.forEach(([sel, val, html]) => {
    const s = document.querySelector(sel);
    if (!s || s.querySelector(`option[value="${val}"]`)) return;
    s.insertAdjacentHTML("beforeend", html);
  });
}
function applySlimUI() {
  // 旧版三栏布局 = 完整功能：不精简、保留所有选项
  if (localStorage.getItem("al-layout") === "legacy") {
    document.body.classList.remove("slim-ui");
    _slimRestoreOptions();
    return;
  }
  const on = isSlimUI();
  document.body.classList.toggle("slim-ui", on);
  if (on) _slimHideOptions(); else _slimRestoreOptions();
}

/* ---------- 启动 ---------- */
async function boot() {
  S._bootAt = Date.now();   // 软刷新还原的「基准时刻」：晚于这一刻的任何导航/开图都算用户自己的选择
  startSplashStages();
  applySlimUI();
  if ("serviceWorker" in navigator && location.protocol !== "file:") {
    // 根作用域 SW（/sw.js），才能控制页面并缓存应用外壳
    navigator.serviceWorker.register("/sw.js").then((reg) => {
      // 新版本提示（PW04）：静态资源本就是 network-first 即时生效，
      // 这里只兜底提醒「外壳已更新，刷新后完全切换」，不打断当前操作
      reg.addEventListener("updatefound", () => {
        const nw = reg.installing;
        if (!nw) return;
        nw.addEventListener("statechange", () => {
          if (nw.state === "installed" && navigator.serviceWorker.controller) {
            UI.toast("AutoLabel 已更新到新版本，刷新页面即可完全切换", "info", 6000);
          }
        });
      });
    }).catch(() => {});
  }
  UI.bindTabs($("panelRight"));
  UI.bindSections($("panelLeft"));
  bindLayout();
  bindViews();
  bindRightCardCollapse();
  bindAuth();
  bindPanels();
  bindCanvasTools();
  bindGlobalShortcuts();
  bindPredict();
  bindAnalysis();
  bindImport();
  bindAutoLabel();
  bindValidate();
  bindQc();
  bindExport();
  bindSnapshots();

  S.editor = new Editor($("cv"), {
    onChange: () => { scheduleSave(); syncToolbarState(); },
    onSelect: (id) => { renderAnnList(); renderAttrEditor(); syncToolbarState(); },
    onDrawChange: () => { syncToolbarState(); },
    onZoom: (pct) => { $("cvZoomInfo").innerHTML = `<span class="muted">${pct}%</span>`; },
    onImageError: (src) => UI.toast("图片打不开：请刷新页面重试，或检查文件是否还在", "error", 5000),
    onSamRequest: (req) => requestSamPrediction(req),
    onEdgeWeak: () => UI.toast("该图边缘不明显，顶点吸附可能无效（可在「模型接入 → SAM 智能圈选」里关闭吸附）", "info", 4000),
    onToolChange: (t) => {
      document.querySelectorAll("#cvToolbar .tool").forEach((x) => {
        const on = x.dataset.tool === t;
        x.classList.toggle("on", on);
        x.setAttribute("aria-pressed", String(on));   // 键盘/读屏可感知当前工具
      });
    },
  });
  initSnapAndSam();
  bindAnnConvert();
  if ($("brushSize")) S.editor.setBrush(+$("brushSize").value || 24);
  // 回放橡皮擦开关状态（S.editor 此刻才可用）
  if ($("brushErase") && localStorage.getItem("al-brush-erase") === "1") {
    $("brushErase").classList.add("on");
    $("brushErase").setAttribute("aria-pressed", "true");
    S.editor.setBrushErase(true);
  }
  syncToolbarState();
  // P0-4：标注落盘现在是三层保险——800ms 防抖（scheduleSave）→ 15 秒无条件兜底
  // → 页面隐藏/关闭时 keepalive 最后一搏（见文件尾部 beforeunload 处理器）。
  // 防抖因任何原因没触发时（隧道卡顿、主线程被长任务占用），丢失窗口上限 15 秒；
  // visibilitychange 覆盖「切走标签页再没回来」的情况。
  setInterval(() => { if (S.project && S.curImage) flushSave(); }, 15000);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && S.project && S.curImage) flushSave();
  });
  // 连浏览器自带的刷新按钮 / 关闭标签页也留一份界面快照：
  // 标注由 beforeunload 的 keepalive 保存尽力写盘，界面位置则靠 restoreSoftState() 还原
  window.addEventListener("beforeunload", () => {
    if (S.project) captureSoftState();
  });

  try {
    const me = await API.get("/api/me");
    API.csrf = me.csrf;
    if (me.needs_setup && me.is_local) { showAuth("setup"); return; }
    if (!me.auth) { showAuth("login"); return; }
  } catch (e) { showAuth("login"); return; }
  await enterApp();
}

const SPLASH_STAGES = ["正在初始化…", "加载标注工具…", "加载模型与权重…", "准备就绪"];
function startSplashStages() {
  const el = $("splashStatus");
  if (!el) return;
  let i = 0;
  const tick = () => { el.textContent = SPLASH_STAGES[i % SPLASH_STAGES.length]; i++; };
  tick();
  el._stageTimer = setInterval(tick, 520);
}

function hideSplash() {
  const s = $("splash");
  if (!s || s.dataset.hiding) return;
  s.dataset.hiding = "1";
  // 启动动画至少播放约 900ms（保留品牌动画的完整感），但不再无条件等满 2 秒：
  // 本地/打包态冷启动很快，白等 2 秒把可交互时间白白往后推（P3）
  const elapsed = Date.now() - (S._bootAt || Date.now());
  setTimeout(() => {
    s.classList.add("hide");
    setTimeout(() => {
      // 阶段定时器持续到 splash 真正移除，保证阶段文字完整轮播
      const status = $("splashStatus");
      if (status && status._stageTimer) { clearInterval(status._stageTimer); status._stageTimer = null; }
      if (s.parentNode) s.remove();
    }, 500);
  }, Math.max(0, 900 - elapsed));
}

function showAuth(mode) {
  hideSplash();
  $("app").classList.add("hidden");
  $("authOverlay").classList.remove("hidden");
  $("setupForm").classList.toggle("hidden", mode !== "setup");
  $("loginForm").classList.toggle("hidden", mode !== "login");
}

async function enterApp() {
  hideSplash();
  $("authOverlay").classList.add("hidden");
  $("app").classList.remove("hidden");
  S.editor._resize();
  initTheme();
  loadTunnelInfo();
  loadWeights();
  loadApiSettings();
  loadSamStatus();
  if (localStorage.getItem("al-sam-preload") === "1") {
    API.post("/api/sam/preload", {}).catch(() => {});
  }
  await loadProjects();
  applyLayoutMode();
  if (!S.layoutLegacy) {
    // 深链接 #/projects/<pid>：刷新后直接回到指定项目 + 项目视图
    const m = (location.hash || "").match(/^#\/projects\/([A-Za-z0-9_-]{1,64})$/);
    if (m) {
      try {
        await openProject(m[1]);
        openView("projects", false);
      } catch (e) {
        UI.toast("深链接项目打不开：" + (e.message || e), "error", 5000);
      }
    }
  }
  // 软刷新还原：项目 / 布局都就绪之后，再把上次那张图、那个工具、那个缩放位置摆回来
  if (await restoreSoftState()) {
    const btn = $("btnSoftReload");
    if (btn) btn.classList.remove("spin");
  }
  if (isMobile()) showGestureHintOnce();
}

/* ---------- 认证 ---------- */
function bindAuth() {
  UI.guard($("btnSetup"), async () => {
    const p1 = $("setupPwd1").value, p2 = $("setupPwd2").value;
    if (p1 !== p2) return UI.toast("两次输入的密码不一致", "error");
    if (p1.length < 8 || !/[a-zA-Z]/.test(p1) || !/[0-9]/.test(p1))
      return UI.toast("密码需至少 8 位且同时包含字母与数字", "error");
    try {
      const r = await API.post("/api/setup", { password: p1 });
      API.csrf = r.csrf;
      UI.toast("密码已设置，正在开启公网隧道…", "success");
      await enterApp();
      setTimeout(loadTunnelInfo, 4000);
    } catch (e) { UI.toast(e.message, "error"); }
  });
  UI.guard($("btnLogin"), doLogin);
  $("loginPwd").addEventListener("keydown", (e) => { if (e.key === "Enter") doLogin(); });
  $("btnLogout").onclick = async () => { try { await API.post("/api/logout"); } catch(e){} location.reload(); };
  API.onUnauthorized = () => showAuth("login");
  bindForgot();
  bindSecurity();
}

/* ---------- 忘记密码（手机号找回） ---------- */
function bindForgot() {
  const modal = $("forgotModal");
  $("btnForgot").onclick = () => {
    $("fpHint").textContent = "";
    modal.classList.remove("hidden");
  };
  $("fpClose").onclick = () => modal.classList.add("hidden");
  modal.addEventListener("click", (e) => { if (e.target === modal) modal.classList.add("hidden"); });
  // 通道切换
  modal.querySelectorAll(".tab[data-ftab]").forEach((t) => {
    t.onclick = () => {
      modal.querySelectorAll(".tab[data-ftab]").forEach((x) => x.classList.toggle("on", x === t));
      modal.querySelectorAll("[data-ftab-body]").forEach((b) =>
        b.classList.toggle("hidden", b.dataset.ftabBody !== t.dataset.ftab));
    };
  });
  // 发送短信验证码（60 秒倒计时）
  let sendTimer = null;
  UI.guard($("fpSend"), async () => {
    const phone = $("fpPhone").value.trim();
    if (!/^1[3-9]\d{9}$/.test(phone)) { $("fpHint").textContent = "请输入 11 位手机号"; return; }
    try {
      const r = await API.post("/api/forgot/send", { phone });
      $("fpHint").textContent = r.hint || "验证码已发送";
      let left = 60;
      const btn = $("fpSend");
      btn.disabled = true;
      sendTimer = setInterval(() => {
        btn.textContent = left-- + "s 后重发";
        if (left < 0) { clearInterval(sendTimer); btn.textContent = "获取验证码"; btn.disabled = false; }
      }, 1000);
    } catch (e) {
      $("fpHint").textContent = e.message + (e.hint ? `（${e.hint}）` : "");
    }
  });
  // 短信验证码重置
  UI.guard($("fpResetSms"), async () => {
    try {
      const r = await API.post("/api/forgot/reset", {
        phone: $("fpPhone").value.trim(), code: $("fpCode").value.trim(),
        new_password: $("fpNewPwd").value,
      });
      $("fpHint").textContent = r.hint || "密码已重置";
      UI.toast("密码已重置，请用新密码登录", "success");
      setTimeout(() => { modal.classList.add("hidden"); }, 1200);
    } catch (e) { $("fpHint").textContent = e.message; }
  });
  // 备份恢复码重置
  UI.guard($("fpResetBackup"), async () => {
    try {
      const r = await API.post("/api/forgot/reset-backup", {
        phone: $("fbPhone").value.trim(), backup_code: $("fbCode").value.trim(),
        new_password: $("fbNewPwd").value,
      });
      $("fpHint").textContent = r.hint || "密码已重置";
      UI.toast("密码已重置，请用新密码登录", "success");
      setTimeout(() => { modal.classList.add("hidden"); }, 1200);
    } catch (e) { $("fpHint").textContent = e.message; }
  });
}

/* ---------- 账号与安全（绑定手机号 + 短信配置） ---------- */
function bindSecurity() {
  const modal = $("securityModal");
  $("btnSecurity").onclick = async () => {
    try {
      const s = await API.get("/api/settings");
      $("secPhoneNow").textContent = s.recovery.phone || "未绑定";
      $("secSign").value = s.sms.sign_name || "";
      $("secTpl").value = s.sms.template_code || "";
      $("secSmsState").textContent = s.sms.configured
        ? `短信服务已配置（AccessKey ${s.sms.access_key_id_masked}）`
        : "短信服务未配置：找回时仅可使用备份恢复码";
    } catch (e) {
      // 读取失败不能无声：表单全空会让用户以为"从没配置过"（审计 #10）
      $("secSmsState").textContent = "设置读取失败：" + (e && e.message || "未知错误");
      console.warn("[security] 设置读取失败", e);
    }
    await refreshDataLocation();
    $("secBackup").textContent = "";
    modal.classList.remove("hidden");
  };
  $("secClose").onclick = () => modal.classList.add("hidden");
  modal.addEventListener("click", (e) => { if (e.target === modal) modal.classList.add("hidden"); });
  UI.guard($("secBind"), async () => {
    try {
      const r = await API.put("/api/settings/recovery", { phone: $("secPhone").value.trim() });
      $("secBackup").textContent = "备份恢复码（仅本次显示，请立即保存）： " + r.backup_code;
      $("secPhoneNow").textContent = $("secPhone").value.trim().replace(/^(\d{3})\d{4}/, "$1****");
      UI.toast("手机号已绑定", "success");
    } catch (e) { UI.toast(e.message, "error"); }
  });
  UI.guard($("secSaveSms"), async () => {
    try {
      await API.put("/api/settings", { sms: {
        access_key_id: $("secAkId").value.trim(),
        access_key_secret: $("secAkSecret").value.trim(),
        sign_name: $("secSign").value.trim(),
        template_code: $("secTpl").value.trim(),
      } });
      UI.toast("短信配置已保存（凭证仅存后端）", "success");
      $("btnSecurity").click();  // 刷新状态显示
    } catch (e) { UI.toast(e.message, "error"); }
  });
  // 数据存储位置
  bindDataLocation();
}

/* ---------- 数据存储位置（查看 / 校验 / 三选一迁移 / 进度 / 取消） ---------- */
let _dlCheckTimer = null;
async function refreshDataLocation() {
  try {
    const d = await API.get("/api/data-location");
    S.dlInfo = d;
    $("secDataNow").textContent = d.current;
    $("secDataSource").textContent = d.source_label || "—";
    $("secDataSize").textContent =
      `已占用 ${API.fmtSize(d.used_bytes)} · 剩余 ${d.free_bytes != null ? API.fmtSize(d.free_bytes) : "—"}` +
      (d.total_bytes ? `（共 ${API.fmtSize(d.total_bytes)}）` : "");
    $("secDataEnvRow").style.display = d.env_active ? "flex" : "none";
    $("secDataEnv").textContent = d.env_active ? `${d.env_name} = ${d.env_value}` : "";
    $("secDataHint").textContent = d.env_active ? d.env_hint : d.hint;
    const dis = !!d.env_active;
    ["secDataPath", "secDataBrowse", "secDataSave"].forEach((id) => { $(id).disabled = dis; });
    document.querySelectorAll('input[name="secDataMode"]').forEach((x) => { x.disabled = dis; });
    $("secDataCheck").textContent = dis
      ? "当前由环境变量指定，界面不能修改；取消环境变量后重启即可用界面切换。"
      : "输入路径后会实时校验（存在 / 可写 / 非文件 / 不含 ..）。";
  } catch (e) {
    $("secDataHint").textContent = "读取数据位置失败：" + (e.message || "未知错误");
  }
}

function bindDataLocation() {
  $("secDataPath").oninput = () => {
    clearTimeout(_dlCheckTimer);
    _dlCheckTimer = setTimeout(checkDataPath, 350);
  };
  const browse = $("secDataBrowse");
  browse.onclick = async () => {
    if (browse.dataset.busy) return;
    browse.dataset.busy = "1";
    browse.textContent = "打开中…";
    try {
      const r = await API.post("/api/data-location/browse",
        { initial: (S.dlInfo && S.dlInfo.current) || "" });
      if (r.ok) { $("secDataPath").value = r.path; await checkDataPath(); }
      else UI.toast(r.hint || "未选择文件夹", "info", 4000);
    } catch (e) {
      UI.toast("打开文件夹选择框失败：" + e.message, "error", 4000);
    } finally {
      browse.dataset.busy = "";
      browse.textContent = "浏览…";
    }
  };
  $("secDataOpenFolder").onclick = async () => {
    try {
      const r = await API.post("/api/data-location/open",
        { path: (S.dlInfo && S.dlInfo.current) || "" });
      if (!r.ok) UI.toast(r.hint || "无法打开目录", "warn");
    } catch (e) { UI.toast(e.message, "error"); }
  };
  $("secDataSave").onclick = () => saveDataLocation();
  $("secDataCancel").onclick = async () => {
    if (!S.dlTaskId) return;
    try {
      await API.post(`/api/tasks/${S.dlTaskId}/cancel`, {});
      $("secDataPct").textContent = "已请求取消，等待当前文件处理完…";
    } catch (e) { UI.toast("取消失败：" + e.message, "error"); }
  };
}

async function checkDataPath() {
  const p = $("secDataPath").value.trim();
  S.dlCheck = null;
  if (!p) {
    $("secDataCheck").textContent = "输入路径后会实时校验（存在 / 可写 / 非文件 / 不含 ..）。";
    $("secDataCheck").className = "muted";
    return null;
  }
  try {
    const r = await API.post("/api/data-location/check", { path: p });
    S.dlCheck = r;
    const parts = [];
    parts.push(r.ok ? "✅ 路径可用" : "❌ " + (r.reasons.join("；") || "不可用"));
    parts.push(r.exists ? `目标已有 ${r.projects} 个项目，切换后将使用其中的数据`
      : "目标目录不存在，保存时自动创建");
    if (r.free_bytes != null) parts.push(`该盘剩余 ${API.fmtSize(r.free_bytes)}`);
    $("secDataCheck").textContent = parts.join(" · ");
    $("secDataCheck").className = "muted " + (r.ok ? "ok-text" : "err-text");
    return r;
  } catch (e) {
    $("secDataCheck").textContent = "校验失败：" + e.message;
    $("secDataCheck").className = "muted err-text";
    return null;
  }
}

async function saveDataLocation() {
  const path = $("secDataPath").value.trim();
  if (!path) return UI.toast("请输入新位置路径（绝对路径）", "warn");
  const mode = (document.querySelector('input[name="secDataMode"]:checked') || {}).value || "pointer";
  const info = S.dlInfo || {};
  const check = S.dlCheck && S.dlCheck.path === path ? S.dlCheck : await checkDataPath();
  if (!check || !check.ok) return UI.toast("路径校验未通过，请先修正", "warn", 5000);
  const usd = check.used_bytes ? API.fmtSize(check.used_bytes) : "0B";
  if (mode === "move") {
    const ok = await UI.confirm({
      title: "移动数据（危险操作）",
      text: `新位置：${path}\n\n先复制到新位置并校验（文件数 + 抽样 SHA256），校验通过后会删除原位置的数据。\n原目录当前占用 ${API.fmtSize(info.used_bytes || 0)}。\n\n注意：迁移完成后必须立即重启服务。`,
      okText: "我已确认，开始移动", danger: true,
    });
    if (!ok) return;
  } else if (mode === "copy") {
    const ok = await UI.confirm({
      title: "复制数据到新位置",
      text: `新位置：${path}\n\n将复制项目/图片/标注/设置（约 ${API.fmtSize(info.used_bytes || 0)}），原位置保留作备份。` +
        (check.projects ? `\n目标目录已有 ${check.projects} 个项目，同名文件不会被覆盖。` : "") +
        `\n目标盘剩余 ${check.free_bytes != null ? API.fmtSize(check.free_bytes) : "未知"}。`,
      okText: "开始复制",
    });
    if (!ok) return;
  } else {
    const ok = await UI.confirm({
      title: "只改指针（不迁移）",
      text: `新位置：${path}\n\n只切换到该目录，不复制现有数据。` +
        (check.projects ? `该目录已有 ${check.projects} 个项目（${usd}），将直接使用。`
          : "该目录为空，切换后将看不到原有项目（原数据仍在旧位置）。") +
        "\n保存后需重启服务生效。",
      okText: "确认切换",
    });
    if (!ok) return;
  }
  let r;
  try {
    r = await API.post("/api/data-location", { path, mode, confirm_move: mode === "move" });
  } catch (e) {
    $("secDataHint").textContent = e.message + (e.hint ? "（" + e.hint + "）" : "");
    return UI.toast(e.message, "error", 6000);
  }
  $("secDataHint").textContent = r.hint || "";
  if (r.task_id) {
    S.dlTaskId = r.task_id;
    $("secDataProg").classList.remove("hidden");
    $("secDataBar").style.transform = "scaleX(0)";
    $("secDataPct").textContent = "迁移准备中…";
    API.pollTask(r.task_id, (t) => {
      $("secDataBar").style.transform = `scaleX(${(t.progress || 0) / 100})`;
      const res = t.result || {};
      const bytes = res.total_bytes
        ? ` · ${API.fmtSize(res.copied_bytes || 0)} / ${API.fmtSize(res.total_bytes)}` : "";
      $("secDataPct").textContent =
        `${t.current}/${t.total} 个文件（${t.progress || 0}%）${bytes}` +
        (t.eta_seconds != null ? " · 剩余 " + API.fmtEta(t.eta_seconds) : "");
      if (t.status === "done") {
        $("secDataProg").classList.add("hidden");
        const done = t.result || {};
        $("secDataHint").textContent =
          `迁移完成并校验通过：复制 ${done.copied || 0} 个，跳过 ${done.skipped || 0} 个` +
          (done.deleted ? `，删除源文件 ${done.deleted} 个` : "") +
          "。请重启服务（stop.bat → start.bat）生效。";
        UI.toast("数据迁移完成，请重启服务生效", "success", 8000);
        S.dlTaskId = null;
        refreshDataLocation();
      } else if (t.status === "cancelled") {
        $("secDataProg").classList.add("hidden");
        $("secDataHint").textContent = "迁移已取消：原数据未删除，指针未改动。";
        S.dlTaskId = null;
      } else if (t.status === "error") {
        $("secDataProg").classList.add("hidden");
        $("secDataHint").textContent = "迁移失败：" +
          ((t.errors && t.errors[0]) || "未知错误") + "（原数据未受影响）";
        S.dlTaskId = null;
      }
    });
  } else {
    UI.toast("数据位置已保存，重启服务后生效", "success", 5000);
  }
}
async function doLogin() {
  try {
    const r = await API.post("/api/login", { password: $("loginPwd").value });
    API.csrf = r.csrf;
    $("loginHint").textContent = "";
    await enterApp();
  } catch (e) {
    $("loginHint").textContent = e.message + (e.hint ? `（${e.hint}）` : "");
    UI.toast(e.message, "error");
  }
}

/* ---------- 主题 / 布局 ---------- */
const THEMES = ["ink", "manga"];                       // 水墨 / 漫画
const THEME_LEGACY = { light: "ink", dark: "manga" };   // 旧值迁移
const THEME_COLOR = { ink: "#f5f1e8", manga: "#ffffff" };
function _applyTheme(t) {
  document.documentElement.setAttribute("data-theme", t);
  // 让浏览器地址栏/状态栏颜色跟随主题，避免移动端与实际配色脱节
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", THEME_COLOR[t] || "#f5f1e8");
}
function _toggleTheme() {
  const cur = document.documentElement.getAttribute("data-theme");
  const next = cur === "manga" ? "ink" : "manga";
  _applyTheme(next);
  localStorage.setItem("al-theme", next);   // 刷新后偏好保留
  UI.toast(`已切换到${next === "manga" ? "漫画" : "水墨"}主题`, "info", 1500);
}
function initTheme() {
  // 与 theme-boot.js 保持同一规则：旧值 light/dark 先迁移，非法值回落水墨
  let saved = localStorage.getItem("al-theme");
  if (THEME_LEGACY[saved]) saved = THEME_LEGACY[saved];
  if (!THEMES.includes(saved)) saved = "ink";
  _applyTheme(saved);
  if ($("btnThemeTop")) $("btnThemeTop").onclick = _toggleTheme;   // 顶栏常驻入口
  $("btnTheme").onclick = _toggleTheme;
}
function isMobile() { return matchMedia("(max-width: 768px)").matches; }
/* 侧栏宽窄：类名与 body 上的 --nav-w 开关必须同步（浮层左栏靠它对齐） */
function applyNavState(on) {
  $("sideNav").classList.toggle("expanded", on);
  document.body.classList.toggle("nav-expanded", on);
  const label = $("navToggle") && $("navToggle").querySelector(".nav-label");
  if (label) label.textContent = on ? "收起" : "展开";
  const sw = $("setNavWide");
  if (sw) sw.classList.toggle("on", on);
}
/* ---------- 左右抽屉：边缘把手开合 + 状态记忆 ---------- */
const DRAWER_KEY = { left: "al-drawer-left", right: "al-drawer-right" };
function drawerOpen(which) {
  const el = which === "left" ? $("panelLeft") : $("panelRight");
  return !!el && !el.classList.contains("collapsed");
}
function syncDrawers() {
  const l = drawerOpen("left"), r = drawerOpen("right");
  const main = document.querySelector(".main");
  if (main) {
    main.classList.toggle("drawer-left-open", l);
    main.classList.toggle("drawer-right-open", r);
  }
  const bl = $("btnLeft"), br = $("btnRight");
  if (bl) {
    bl.setAttribute("aria-expanded", String(l));
    bl.textContent = l ? "\u2039" : "\u203a";
    bl.title = l ? "收起图片面板" : "图片与筛选（左，点击展开）";
  }
  if (br) {
    br.setAttribute("aria-expanded", String(r));
    br.textContent = r ? "\u203a" : "\u2039";
    br.title = r ? "收起标注工具" : "标注工具（右，点击展开）";
  }
}
function setDrawer(which, open, persist = true) {
  const el = which === "left" ? $("panelLeft") : $("panelRight");
  if (!el) return;
  // 两侧互斥：同时打开会把画布挤没
  if (open) {
    const other = which === "left" ? $("panelRight") : $("panelLeft");
    if (other) other.classList.add("collapsed");
  }
  el.classList.toggle("collapsed", !open);
  if (persist) localStorage.setItem(DRAWER_KEY[which], open ? "1" : "0");
  syncDrawers();
  if (S.editor) S.editor._resize();
}
function toggleDrawer(which) { setDrawer(which, !drawerOpen(which)); }

/* ---------- 批量形状转换：选中标注 → 矩形 / 多边形 / 椭圆 ---------- */
function bindAnnConvert() {
  const row = $("annConvertRow");
  if (!row) return;
  row.querySelectorAll("[data-convert]").forEach((b) => {
    b.onclick = () => {
      if (!S.curImage) { UI.toast("先打开一张图片", "warn", 2000); return; }
      if (!S.editor) return;
      S.editor.convertSelected(b.dataset.convert);
    };
  });
}

function bindLayout() {
  // 边缘把手：默认两侧收起，画布吃满；点一次滑出，再点收回
  if ($("btnLeft")) $("btnLeft").onclick = () => {
    if (isMobile()) { openMenuSheet(); return; }
    toggleDrawer("left");
  };
  if ($("btnRight")) $("btnRight").onclick = () => {
    if (isMobile()) { toggleDrawer("right"); return; }
    toggleDrawer("right");
  };
  // 移动端顶栏「工具」入口：打开标注工具抽屉（桌面端隐藏该按钮）
  if ($("btnToolsTop")) $("btnToolsTop").onclick = () => toggleTools();
  if ($("btnClosePanel")) $("btnClosePanel").onclick = () => setDrawer("right", false);
  // 顶栏「返回图片列表」：退出标注画布，回到图片视图
  if ($("btnBackImages")) $("btnBackImages").onclick = () => openView("images");
  // 首次进入与跨断点：宽屏恢复上次选择（默认收起），窄屏一律收起
  const applySaved = () => {
    if (tierOf(window.innerWidth) !== "wide") {
      setDrawer("left", false, false);
      setDrawer("right", false, false);
      return;
    }
    setDrawer("left", localStorage.getItem(DRAWER_KEY.left) === "1", false);
    setDrawer("right", localStorage.getItem(DRAWER_KEY.right) === "1", false);
  };
  applySaved();
  let lastTier = tierOf(window.innerWidth);
  window.addEventListener("resize", () => {
    const tier = tierOf(window.innerWidth);
    if (tier === lastTier) return;
    lastTier = tier;
    applySaved();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || _modalOpen() || S.view !== "canvas") return;
    if (drawerOpen("left")) setDrawer("left", false);
    else if (drawerOpen("right")) setDrawer("right", false);
  });
}
function tierOf(w) { return w <= 768 ? "mobile" : (w <= 1024 ? "tablet" : "wide"); }
/* 标注工具面板：桌面是右栏抽屉，手机是全屏抽屉 */
function toggleTools(force) {
  const open = force === true ? true : force === false ? false : !drawerOpen("right");
  setDrawer("right", open);
}
/* 兼容旧调用点（选完图回画布 / 打开工具） */
function switchMobileTab(which) {
  if (which === "canvas") { if (S.view !== "canvas") openView("canvas", false); }
  else if (which === "images") openView("images");
  else if (which === "meta") openView("classes");
  else if (which === "right") { if (S.view !== "canvas") openView("canvas", false); toggleTools(true); }
}
function openSection(name) {
  document.querySelectorAll(`.section[data-sec="${name}"]`).forEach((s) => s.classList.add("open"));
}

/* ---------- C 侧边导航 / 视图 / 折叠分组 ---------- */
const VIEW_TITLES = {
  canvas: "画布", images: "图片", classes: "类别", groups: "分组与标签",
  snapshots: "版本快照", projects: "项目", models: "模型接入", validate: "校验",
  export: "导出", stats: "统计", settings: "设置", numbering: "图片编号",
};
const VIEW_KICKERS = {
  canvas: "ANNOTATION", images: "IMAGE LIBRARY", classes: "CLASSES",
  groups: "GROUPS & TAGS", snapshots: "SNAPSHOTS", projects: "PROJECT",
  models: "MODEL & AUTO-LABEL", validate: "VALIDATION", export: "EXPORT",
  stats: "ANALYTICS", settings: "SETTINGS", numbering: "IMAGE NUMBERING",
};
const VIEW_SUBS = {
  canvas: "选图 · 画框 · 自动保存",
  images: "上传、筛选、批量操作都在这一页",
  classes: "类别顺序就是导出 data.yaml 的顺序",
  groups: "分组、样本标签与训练集划分",
  snapshots: "给数据集留一个可回退的存档点",
  projects: "切换项目、重命名、导入导出入口",
  models: "接入 YOLO / VL API，然后一键自动标注",
  validate: "先查错，再导出",
  export: "五种格式，按范围导出",
  stats: "类别分布与主动学习优先级",
  settings: "数据位置、外观与快捷键",
  numbering: "按顺序把图片改名为 001、002…，原名留档可查",
};


function _rememberNode(node) {
  if (!node || node._alOrig || !node.parentNode) return;
  // 用注释占位符记住原位置：多张卡片同父级时，按 index 回插会互相挤位导致顺序颠倒
  const ph = document.createComment("al-orig");
  node.parentNode.insertBefore(ph, node);
  node._alOrig = { placeholder: ph };
  S.viewMoved.push(node);
}

function restoreViewNodes() {
  if (!S.viewMoved.length) return;
  for (const node of S.viewMoved) {
    const o = node._alOrig;
    if (o && o.placeholder && o.placeholder.parentNode) {
      o.placeholder.parentNode.replaceChild(node, o.placeholder);
    } else if (o && o.parent) {
      o.parent.appendChild(node);
    }
    delete node._alOrig;
  }
  S.viewMoved = [];
}

function _hideCanvasPanels() {
  ["panelLeft", "canvasWrap", "panelRight"].forEach((id) => $(id).classList.add("hidden"));
}
function _showCanvasPanels() {
  ["panelLeft", "canvasWrap", "panelRight"].forEach((id) => $(id).classList.remove("hidden"));
}

function makeViewGroup(title, nodes, id) {
  const key = `al-collapse:${S.view}:${id}`;
  const open = localStorage.getItem(key) !== "0";
  const sec = document.createElement("section");
  sec.className = "view-group";
  sec.dataset.group = id;
  sec.dataset.open = open ? "1" : "0";
  const head = document.createElement("button");
  head.type = "button";
  head.className = "view-group-head";
  head.setAttribute("aria-expanded", String(open));
  head.innerHTML = `<span class="arrow">▾</span><span>${UI.esc(title)}</span>`;
  head.onclick = () => {
    const now = sec.dataset.open !== "1";
    sec.dataset.open = now ? "1" : "0";
    head.setAttribute("aria-expanded", String(now));
    localStorage.setItem(key, now ? "1" : "0");
  };
  head.onkeydown = (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); head.click(); }
  };
  const body = document.createElement("div");
  body.className = "view-group-body";
  (nodes || []).forEach((n) => {
    if (!n) return;
    // 卡片标题与折叠分组标题重复时，在视图内隐藏卡片自带的 h4；
    // 带徽章/按钮的 h4 保留（里面可能有实时计数）
    if (n.classList && n.classList.contains("card")) {
      const h4 = n.querySelector(":scope > h4");
      if (h4 && !h4.querySelector(".badge, button, .btn, input, select")) {
        n.classList.add("view-nohead");
      }
    }
    _rememberNode(n);
    body.appendChild(n);
  });
  sec.appendChild(head);
  sec.appendChild(body);
  return sec;
}

function _viewCard(title, html) {
  const card = document.createElement("div");
  card.className = "card";
  card.innerHTML = `<h4>${UI.esc(title)}</h4>${html}`;
  return card;
}

/* 设置「图片存放位置」：直接点选任意磁盘上的文件夹，不用手动输入路径 */
async function changeImageFolder(project) {
  if (!project || !project.id) return;
  const picked = await pickFolderModal(project.image_folder || "");
  if (!picked) return;
  const ok = await UI.confirm({
    title: "确认图片存放位置",
    text: `${picked}\n\n新导入的图片会原样存进这个文件夹，保留原文件名（重名自动加 _2）。`,
    okText: "就存这里",
  });
  if (!ok) return;
  try {
    await API.patch(`/api/projects/${project.id}`, { image_folder: picked });
    project.image_folder = picked;
    UI.toast(`已设置图片存放位置：${picked}`, "success", 3600);
    buildView("projects");
  } catch (e) { UI.toast(_errMsg(e), "error", 4200); }
}

function buildProjectsView(body) {
  const p = S.project;
  const card = _viewCard("当前项目", p ? `
    <div class="proj-name">${UI.esc(p.name)}</div>
    <div class="proj-stats">
      <span class="badge">图片 ${p.image_total || S.images.length || 0} 张</span>
      <span class="badge">类别 ${S.classes.length} 个</span>
      <span class="badge">分组 ${(p.groups || []).length} 个</span>
    </div>` :
    `<p class="muted">还没有打开项目</p>
    <button class="btn sm primary" id="vProjectNew">新建项目</button>`);
  if (p) {
    const row = document.createElement("div");
    row.className = "proj-actions";
    row.innerHTML = `<button class="btn sm" id="vProjectRename">重命名</button>
      <button class="btn sm" id="vProjectImport">导入标注</button>
      <button class="btn sm" id="vProjectExport">导出</button>
      <button class="btn sm" id="vProjectNew">新建项目</button>
      <button class="btn sm" id="vProjectToCanvas">去画布</button>
      <button class="btn sm danger" id="vProjectDelete" title="永久删除该项目及其全部数据">删除项目</button>`;
    card.appendChild(row);
    // 图片存放位置：默认存项目内部（data/projects/<id>/images，哈希名）；
    // 指定文件夹后，新导入的图片原样落到该目录、保留原文件名
    const folder = p.image_folder || "";
    const frow = document.createElement("div");
    frow.className = "proj-folder";
    frow.innerHTML = `<span class="lbl">图片存放位置</span>
      <span class="val" title="${folder ? UI.esc(folder) : ""}">${folder ? UI.esc(folder) : "项目内部（默认）"}</span>
      <button class="btn sm" id="vProjectFolder">修改…</button>
      ${folder ? `<button class="btn sm ghost" id="vProjectFolderReset">恢复默认</button>` : ""}`;
    card.appendChild(frow);
    // 注意：卡片此刻还没 append 进文档，不能走 $()（按 id 查文档会拿到 null 直接崩掉项目页），
    // 必须在刚创建的 frow 上就地绑定
    frow.querySelector("#vProjectFolder").onclick = () => changeImageFolder(S.project);
    const resetBtn = frow.querySelector("#vProjectFolderReset");
    if (resetBtn) resetBtn.onclick = async () => {
      try {
        await API.patch(`/api/projects/${S.project.id}`, { image_folder: "" });
        S.project.image_folder = "";
        UI.toast("已恢复默认：新图片存回项目内部目录", "success");
        buildView("projects");
      } catch (e) { UI.toast(e.message, "error"); }
    };
  }
  body.appendChild(makeViewGroup("当前项目", [card], "current"));
  if (p) {
    $("vProjectRename").onclick = async () => {
      const name = await UI.prompt({ title: "重命名项目", value: p.name, required: true });
      if (!name) return;
      try {
        await API.patch(`/api/projects/${p.id}`, { name });
        S.project.name = name;
        UI.toast("已重命名", "success");
        buildView("projects");
      } catch (e) { UI.toast(e.message, "error"); }
    };
    $("vProjectImport").onclick = openImportWizard;
    $("vProjectExport").onclick = () => openView("export");
    $("vProjectToCanvas").onclick = () => openView("canvas");
    $("vProjectNew").onclick = () => $("btnNewProject").click();
    // 删除/重命名的目标在点击时现取 S.project，而不用构建视图时的快照：
    // 以前 p 是 buildProjectsView 渲染那一刻的值，顶栏切过项目后视图没重建，
    // 删除确认框就会指向旧项目（审核 BUG-001）
    if ($("vProjectDelete")) $("vProjectDelete").onclick = () =>
      deleteProject(S.project.id, S.project.name);
  } else {
    $("vProjectNew").onclick = () => $("btnNewProject").click();
  }

  const listWrap = document.createElement("div");
  listWrap.innerHTML = `<p class="muted">加载中…</p>`;
  body.appendChild(makeViewGroup("项目列表", [listWrap], "list"));
  API.get("/api/projects").then((r) => {
    const list = r.projects || [];
    // MS28 列排序：点击列头 循环 升序→降序→默认；S.projSort 跨重建保持
    // MS-用户需求：默认按名称升序展示（用户要求全站默认升序）
    S.projSort = S.projSort || { key: "name", dir: 1 };
    const sorters = {
      name: (a, b) => a.name.localeCompare(b.name, "zh"),
      image_count: (a, b) => (a.image_count || 0) - (b.image_count || 0),
      updated_at: (a, b) => (a.updated_at || 0) - (b.updated_at || 0),
    };
    const arrow = (key) => S.projSort.key !== key ? "" : (S.projSort.dir > 0 ? " ▲" : " ▼");
    const renderRows = () => {
      let l = [...list];
      if (S.projSort.key && sorters[S.projSort.key]) {
        l.sort(sorters[S.projSort.key]);
        if (S.projSort.dir < 0) l.reverse();
      }
      const nameCount = {};
      l.forEach((x) => { nameCount[x.name] = (nameCount[x.name] || 0) + 1; });
      const rows = l.map((x) => `<tr data-pid="${x.id}">
      <td>${UI.esc(x.name)}${nameCount[x.name] > 1 ? ` <span class="muted" style="font-size:12px">#${x.id.slice(0, 6)}</span>` : ""}</td>
      <td>${x.image_count}</td>
      <td>${new Date((x.updated_at || 0) * 1000).toLocaleString()}</td>
      <td><button class="btn sm ghost" data-del-pid="${x.id}" data-del-name="${UI.esc(x.name)}"
                  title="永久删除该项目">删除</button></td></tr>`).join("");
      listWrap.innerHTML = rows
        ? `<table class="view-table"><thead><tr>
             <th class="sortable" data-sort="name">项目${arrow("name")}</th>
             <th class="sortable" data-sort="image_count">图片${arrow("image_count")}</th>
             <th class="sortable" data-sort="updated_at">更新时间${arrow("updated_at")}</th>
             <th>操作</th></tr></thead><tbody>${rows}</tbody></table>
           <p class="muted" style="margin-top:6px">点击一行打开项目并选择要看哪组图片（train / val / test…）；点列头按该列排序</p>`
        : `<div class="view-empty">还没有项目</div>`;
      listWrap.querySelectorAll("tr[data-pid]").forEach((tr) => {
        tr.style.cursor = "pointer";
        // MS-用户需求：点项目行后先选要看哪个分组的图片（train / val / test…），
        // 选完带着分组筛选打开图片墙；点空白处关菜单 = 项目已切换、留在本页
        tr.onclick = async (e) => {
          await openProject(tr.dataset.pid);
          const imgs = S.images || [];
          const items = [{ label: `全部图片（${imgs.length} 张）`, action: () => { $("fltGroup").value = ""; loadImages(); openView("images"); } }];
          for (const g of (S.project.groups || [])) {
            const n = imgs.filter((im) => im.group_id === g.id).length;
            items.push({
              label: `${g.name}（${n} 张）`,
              disabled: n === 0,
              action: () => { $("fltGroup").value = g.id; loadImages(); openView("images"); },
            });
          }
          UI.ctxMenu(items, e.clientX, e.clientY);
        };
      });
      listWrap.querySelectorAll("[data-del-pid]").forEach((b) => {
        b.onclick = async (e) => {
          e.stopPropagation();
          await deleteProject(b.dataset.delPid, b.dataset.delName);
        };
      });
      listWrap.querySelectorAll("th.sortable").forEach((th) => {
        th.onclick = () => {
          const key = th.dataset.sort;
          if (S.projSort.key !== key) S.projSort = { key, dir: 1 };
          else if (S.projSort.dir > 0) S.projSort.dir = -1;
          else S.projSort = { key: "", dir: 1 };   // 第三次点击恢复默认顺序
          renderRows();
        };
      });
    };
    renderRows();
  }).catch((e) => { listWrap.innerHTML = `<p class="muted err-text">${UI.esc(e.message)}</p>`; });
}

/* 单页挂载：把面板里的原始分区整块搬进视图（事件绑定原样保留） */
function _mountNodes(body, nodes, cls) {
  const wrap = document.createElement("div");
  wrap.className = "view-plain" + (cls ? " " + cls : "");
  (nodes || []).forEach((n) => {
    if (!n) return;
    _rememberNode(n);
    wrap.appendChild(n);
  });
  body.appendChild(wrap);
  return wrap;
}
function _section(sel) {
  const n = document.querySelector(sel);
  if (n) n.classList.add("open");
  return n;
}

function buildImagesView(body) {
  const sec = _section('.panel-left .section[data-sec="images"]');
  if (sec) _mountNodes(body, [sec], "view-images");
}

function buildClassesView(body) {
  // 项目切换器（MS-用户需求）：类别页就地换项目编辑标签，不用跑回顶栏下拉。
  // 复用 openProject()，切过去后画布/图片列表/顶栏与这里保持同一项目，不会出现两边不一致。
  const psCard = _viewCard("编辑哪个项目的标签？", `
    <div class="row wrap" style="gap:8px;align-items:center">
      <select class="select" id="clsProjPick" style="max-width:280px"></select>
      <span class="muted" style="font-size:12px">切换后：下面这份类别列表、画布、顶栏全部跟着切到该项目，增删改都作用于它</span>
    </div>`);
  body.appendChild(makeViewGroup("切换编辑的项目", [psCard], "cls-proj-pick"));
  API.get("/api/projects").then((r) => {
    const sel = $("clsProjPick");
    if (!sel) return;
    sel.innerHTML = r.projects.map((p) =>
      `<option value="${p.id}">${UI.esc(p.name)}（${p.image_count}）</option>`).join("");
    if (S.project) sel.value = S.project.id;
    sel.onchange = async () => {
      const pid = sel.value;
      if (!S.project || S.project.id !== pid) {
        await openProject(pid);   // 内部会把顶栏下拉一并同步（见 openProject 末尾）
      }
      buildView("classes");   // 就地重建：类别列表 / 收纳盒 / 一览 / 切换器全部指向新项目
      UI.toast(`已切到「${sel.options[sel.selectedIndex]?.text.split("（")[0] || pid}」`, "info", 1800);
    };
  }).catch((e) => {
    const sel = $("clsProjPick");
    if (sel) sel.outerHTML = `<span class="muted">项目列表读取失败：${UI.esc(_errMsg(e))}</span>`;
  });
  // 标签收纳盒放最上面，组头可自由展开/收起（makeViewGroup 自带折叠记忆）
  const box = _viewCard("标签收纳盒（整套标签的存取）", `
    <div class="row wrap" style="gap:8px;align-items:center">
      <button class="btn sm primary" id="boxSave">把当前标签存进收纳盒</button>
      <span class="muted" style="font-size:12px">比如存成「古建筑标签」「病虫害标签」，任何项目都能整套载入</span>
    </div>
    <div id="boxList" style="margin-top:10px"><p class="muted">读取中…</p></div>`);
  body.appendChild(makeViewGroup("标签收纳盒", [box], "preset-box"));
  const sec = _section('.panel-left .section[data-sec="classes"]');
  if (sec) _mountNodes(body, [sec], "view-narrow");
  $("boxSave").onclick = async () => {
    if (!S.classes.length) return UI.toast("当前项目还没有标签，没东西可存", "warn", 2600);
    const name = await UI.prompt({ title: "这套标签存成什么名字？", value: S.project.name || "", required: true,
      text: "比如「古建筑标签」「病虫害标签」。存好后任何项目都能在收纳盒里一键整套载入。" });
    if (!name) return;
    try {
      await API.post("/api/class-presets", { pid: S.project.id, name: name.trim() });
      UI.toast(`已存入收纳盒「${name.trim()}」（${S.classes.length} 个标签）`, "success", 3200);
      renderPresetBox();
    } catch (e) { UI.toast(_errMsg(e), "error", 4200); }
  };
  renderPresetBox();
  // 各项目标签一览：不切项目就能看清「哪套标签在哪个项目里」，
  // 避免跨项目复制/载入模板时因为看不出归属而把两套标签混进同一个项目。
  // 2026-11-06 起不再是纯只读：点卡片=切换当前项目，点项目名=重命名，点类别 chip=改类别名
  const ov = _viewCard("各项目标签一览", `
    <div class="row wrap" style="gap:8px;align-items:center">
      <button class="btn sm" id="ovRefresh">刷新</button>
      <span class="muted" style="font-size:12px">每个项目的类别（#编号）与样本标签分开列，互不合并 · 点卡片切换项目 · 点项目名重命名 · 点类别改类别名</span>
    </div>
    <div id="projLabelOv" style="margin-top:10px"><p class="muted">读取中…</p></div>`);
  body.appendChild(makeViewGroup("各项目标签一览", [ov], "proj-label-overview"));
  $("ovRefresh").onclick = renderProjectLabelOverview;
  renderProjectLabelOverview();
}

async function renderProjectLabelOverview() {
  const host = $("projLabelOv");
  if (!host) return;
  try {
    const r = await API.get("/api/projects");
    const list = r.projects || [];
    if (!list.length) {
      host.innerHTML = `<p class="muted">还没有任何项目。</p>`;
      return;
    }
    // 每个项目单独取详情（详情接口才带 classes / tags）；单个失败不影响其他项目
    const details = await Promise.all(list.map((p) =>
      API.get("/api/projects/" + p.id).then((x) => x.project).catch(() => null)));
    const detailMap = {};
    details.forEach((p) => { if (p) detailMap[p.id] = p; });
    const rows = details.filter(Boolean).map((p) => {
      const cur = S.project && S.project.id === p.id;
      const cls = p.classes || [];
      const tags = p.tags || [];
      const clsChips = cls.length
        ? cls.map((c) => `<span class="chip-mini" data-rencls="${c.id}" data-pid="${p.id}" title="点击：重命名这个类别（#${c.id}）"><i style="background:${UI.esc(c.color || "#94a3b8")}"></i>#${c.id} ${UI.esc(c.name)}</span>`).join("")
        : `<span class="muted" style="font-size:12px">（还没有类别）</span>`;
      const tagChips = tags.length
        ? tags.map((t) => `<span class="chip-mini chip-ro" title="样本标签在「分组与标签」页编辑；点卡片空白处切换项目"><i style="background:${UI.esc(t.color || "#94a3b8")}"></i>${UI.esc(t.name)}</span>`).join("")
        : `<span class="muted" style="font-size:12px">（还没有样本标签）</span>`;
      return `<div class="plov-card${cur ? " cur" : ""}" data-pid="${p.id}" title="${cur ? "当前项目：点项目名可重命名，点类别可改类别名" : "点击卡片：切换到该项目（顶栏 / 画布 / 类别列表一起切）"}" style="margin-bottom:10px;padding:8px 10px;border:1px solid var(--border);border-radius:8px">
          <div class="row" style="align-items:center;gap:10px;margin-bottom:6px">
            <b class="plov-name" data-rename="${p.id}" title="点击：重命名项目「${UI.esc(p.name)}」">${UI.esc(p.name)}</b>
            ${cur ? `<span class="badge">当前项目</span>` : ""}
            <span class="muted" style="font-size:12px">类别 ${cls.length} 个 · 样本标签 ${tags.length} 个 · 图片 ${p.image_total != null ? p.image_total : "—"}</span>
          </div>
          <div class="row wrap" style="gap:6px;margin-bottom:4px">${clsChips}</div>
          <div class="row wrap" style="gap:6px">${tagChips}</div>
        </div>`;
    }).join("");
    host.innerHTML = rows || `<p class="muted">项目详情读取失败，点「刷新」重试。</p>`;
    // 事件委托（每次 innerHTML 重建后重挂）：点项目名=重命名项目 · 点类别 chip=重命名该类别 ·
    // 点卡片其余区域=切换当前项目（与上方「切换编辑的项目」下拉同一套 openProject 流程）
    host.onclick = async (e) => {
      const nameEl = e.target.closest("[data-rename]");
      if (nameEl) {
        const p = detailMap[nameEl.dataset.rename];
        if (!p) return;
        const name = await UI.prompt({ title: "重命名项目", value: p.name, required: true });
        if (!name) return;
        try {
          await API.patch(`/api/projects/${p.id}`, { name });
          if (S.project && S.project.id === p.id) {
            S.project.name = name;
            const opt = document.querySelector(`#projectSelect option[value="${p.id}"]`);
            if (opt) opt.textContent = `${name}（${p.image_total != null ? p.image_total : "—"}）`;
          }
          UI.toast(`已重命名为「${name.trim()}」`, "success");
          renderProjectLabelOverview();
        } catch (err) { UI.toast(_errMsg(err), "error", 3600); }
        return;
      }
      const chip = e.target.closest("[data-rencls]");
      if (chip) {
        const pid = chip.dataset.pid, cid = chip.dataset.rencls;
        const p = detailMap[pid];
        const c = p && (p.classes || []).find((x) => String(x.id) === String(cid));
        if (!c) { renderProjectLabelOverview(); return; }
        const name = await UI.prompt({ title: "重命名类别", value: c.name });
        if (!name) return;
        try {
          await API.patch(`/api/projects/${pid}/classes/${cid}`, { name });
          if (S.project && S.project.id === pid) {
            const cc = S.classes.find((x) => String(x.id) === String(cid));
            if (cc) { cc.name = name; renderClasses(); S.editor.setClasses(S.classes); renderAnnList(); }
          }
          UI.toast(`已重命名：#${c.id} ${name.trim()}`, "success");
          renderProjectLabelOverview();
        } catch (err) { UI.toast(_errMsg(err), "error", 3600); }
        return;
      }
      if (e.target.closest(".chip-ro")) {
        UI.toast("样本标签请在「分组与标签」页编辑（点卡片空白处可切换项目）", "info", 2200);
        return;
      }
      const card = e.target.closest(".plov-card");
      if (card && !card.classList.contains("cur")) {
        const pid = card.dataset.pid;
        await openProject(pid);
        buildView("classes");   // 与上方「切换编辑的项目」下拉一致：就地重建整页，徽标/列表全部指向新项目
        UI.toast(`已切到「${(detailMap[pid] || {}).name || pid}」`, "info", 1800);
      }
    };
  } catch (e) {
    host.innerHTML = `<p class="muted">读取失败：${UI.esc(_errMsg(e))}</p>`;
  }
}

async function renderPresetBox() {
  const box = $("boxList");
  if (!box) return;
  try {
    const r = await API.get("/api/class-presets");
    const ps = r.presets || [];
    if (!ps.length) {
      box.innerHTML = `<p class="muted">收纳盒是空的：点上面按钮，把当前项目的整套标签存起来（比如「古建筑标签」），以后在任何项目里一键载入。</p>`;
      return;
    }
    box.innerHTML = ps.map((p, pi) => `
      <div class="row box-row" style="align-items:flex-start;gap:10px;margin-bottom:6px;padding:8px 10px;border:1px solid var(--border);border-radius:8px">
        <div style="flex:1;min-width:0">
          <div class="row" style="align-items:center;gap:10px;margin-bottom:4px">
            <b>${UI.esc(p.name)}</b>
            <span class="muted">${p.classes.length} 个标签 · 点下面的标签名可单个添加</span>
            <span class="spacer"></span>
            <button class="btn sm" data-load="${UI.esc(p.name)}">整套载入到本项目</button>
            <button class="btn sm ghost" data-boxdel="${UI.esc(p.name)}" title="从收纳盒删除（不影响项目里已有的标签）">✕</button>
          </div>
          <div class="row wrap" style="gap:6px">
            ${p.classes.map((c, ci) => `
              <span class="chip-mini" data-pi="${pi}" data-ci="${ci}" title="点击：只把「${UI.esc(c.name)}」添加到当前项目（已存在则跳过）">
                <i style="background:${UI.esc(c.color)}"></i>${UI.esc(c.name)}
              </span>`).join("")}
          </div>
        </div>
      </div>`).join("");
    box.querySelectorAll("[data-load]").forEach((el) => {
      el.onclick = async () => {
        if (!S.project) return UI.toast("先新建或打开一个项目再载入", "warn", 2600);
        const name = el.dataset.load;
        const preset = ps.find((x) => x.name === name);
        const ok = await UI.confirm({
          title: `载入标签集「${name}」`,
          text: `共 ${preset.classes.length} 个标签，将追加到当前项目「${S.project.name}」（同名跳过、不打乱已有编号）。`,
          okText: "载入",
        });
        if (!ok) return;
        try {
          const res = await API.post(`/api/projects/${S.project.id}/classes/import`,
            { text: preset.classes.map((c) => c.name).join("\n") });
          S.classes = res.classes;
          renderClasses(); S.editor.setClasses(S.classes);
          UI.toast(res.added ? `已载入「${name}」，新增 ${res.added} 个标签`
                             : "没有新增：这些标签当前项目里都已经有了", res.added ? "success" : "info", 3600);
        } catch (e) { UI.toast(_errMsg(e), "error", 4200); }
      };
    });
    box.querySelectorAll(".chip-mini").forEach((el) => {
      el.onclick = async () => {
        if (!S.project) return UI.toast("先在顶栏选好项目，再点标签添加", "warn", 3000);
        // 旧实现用 data-add="模板名|类名" 拼接再 split("|")：名字本身含 | 时会错乱，改用下标
        const pname = ps[Number(el.dataset.pi)]?.name || "";
        const cname = (ps[Number(el.dataset.pi)]?.classes || [])[Number(el.dataset.ci)]?.name || "";
        try {
          const r = await API.post(`/api/projects/${S.project.id}/classes`, { name: cname });
          if (r.created === false) {
            UI.toast(`「${cname}」已存在，无需添加`, "info", 2000);
          } else {
            S.classes.push(r.class);
            renderClasses(); S.editor.setClasses(S.classes);
            UI.toast(`已添加标签「${cname}」（来自「${pname}」）`, "success", 2400);
          }
        } catch (e) { UI.toast(_errMsg(e), "error", 3600); }
      };
    });
    box.querySelectorAll("[data-boxdel]").forEach((el) => {
      el.onclick = async () => {
        const name = el.dataset.boxdel;
        const ok = await UI.confirm({ title: `从收纳盒删除「${name}」`,
          text: "只删收纳盒里的这套标签，项目里已有的标签不受影响。", okText: "删除" });
        if (!ok) return;
        try {
          await API.del("/api/class-presets/" + encodeURIComponent(name));
          UI.toast(`已从收纳盒删除「${name}」`, "success", 2400);
          renderPresetBox();
        } catch (e) { UI.toast(_errMsg(e), "error", 4200); }
      };
    });
  } catch (e) { box.innerHTML = `<p class="muted">读取失败：${UI.esc(_errMsg(e))}</p>`; }
}

function buildGroupsView(body) {
  const sec = _section('.panel-left .section[data-sec="groups"]');
  if (sec) _mountNodes(body, [sec], "view-narrow");
}

function buildSnapshotsView(body) {
  const sec = _section('.panel-left .section[data-sec="snapshots"]');
  if (sec) _mountNodes(body, [sec], "view-narrow");
}

function buildValidateView(body) {
  const titles = ["校验结果", "校验项"];
  document.querySelectorAll('#panelRight .tab-body[data-tab="validate"] > .card').forEach((card, i) => {
    body.appendChild(makeViewGroup(titles[i] || "校验", [card], "validate-" + i));
  });
}

function buildExportView(body) {
  const titles = ["导出格式", "导出范围", "数据切分", "导出任务", "导出历史"];
  document.querySelectorAll('#panelRight .tab-body[data-tab="export"] > .card').forEach((card, i) => {
    body.appendChild(makeViewGroup(titles[i] || "导出", [card], "export-" + i));
  });
  // 回显已选保存位置（视图重建后状态不丢）
  if (S.exportDest) {
    $("exportDestVal").textContent = S.exportDest;
    $("exportDestVal").title = S.exportDest;
    updateExportDestButtons();
  }
  // 范围 chips（分组/标签）只在启动时渲染过一次：切项目或增删标签后打开导出页，
  // 会看到上一个项目的 chips，选中已不存在的 tid 导出结果为空。进视图必须重算。
  if ($("exportScope") && typeof renderExportScope === "function") renderExportScope();
}

/* 导出保存位置（MS-用户需求）：选桌面或任意文件夹，掩码/标注导出结果直接写进去 */
/* 导出保存位置的复制/打开按钮：没自定义目录（浏览器下载默认）时隐藏 */
function updateExportDestButtons() {
  const on = !!S.exportDest;
  ["btnCopyExportDest", "btnOpenExportDest"].forEach((id) => {
    const el = $(id); if (el) el.classList.toggle("hidden", !on);
  });
  if ($("btnExportDestReset")) $("btnExportDestReset").classList.toggle("hidden", !on);
  if ($("exportUnpackRow")) $("exportUnpackRow").style.display = on ? "flex" : "none";
}
$("btnCopyExportDest") && ($("btnCopyExportDest").onclick = () => { if (S.exportDest) copyTextToClipboard(S.exportDest); });
$("btnOpenExportDest") && ($("btnOpenExportDest").onclick = () => { if (S.exportDest) openFolderApi(S.exportDest); });

$("btnExportDest") && ($("btnExportDest").onclick = async () => {
  if (!S.project) return UI.toast("先打开项目", "warn", 2400);
  const picked = await pickFolderModal(S.exportDest || "");
  if (!picked) return;
  S.exportDest = picked;
  $("exportDestVal").textContent = picked;
  $("exportDestVal").title = picked;
  updateExportDestButtons();
  UI.toast("导出结果将保存到：" + picked, "success", 3200);
});
$("btnExportDestReset") && ($("btnExportDestReset").onclick = () => {
  S.exportDest = "";
  $("exportDestVal").textContent = "浏览器下载（默认）";
  updateExportDestButtons();
});

function buildStatsView(body) {
  const cards = [...document.querySelectorAll('#panelRight .tab-body[data-tab="analysis"] > .card')];
  cards.forEach((card, i) => {
    const title = i === 0 ? "类别分布看板" : (i === 1 ? "标注进度（主动学习）" : "分析");
    body.appendChild(makeViewGroup(title, [card], "analysis-" + i));
  });
}

function buildModelsView(body) {
  const howto = document.createElement("p");
  howto.className = "view-sub models-howto";
  howto.innerHTML = "<b>两步走：</b>① 在本页接入模型 —— 选一个 .pt 权重，或填自己的 VL API；" +
    "② 回画布点右下角「自动标注…」（或顶栏「自动标注」）选来源和范围。<br>" +
    "SAM 智能圈选是单图交互工具：画布切到魔法棒，点目标中心出掩码，Enter 确认。";
  body.appendChild(howto);
  const predict = document.querySelector('[data-stash="predict"]');
  const sam = document.querySelector('[data-stash="sam"]');
  if (predict) body.appendChild(makeViewGroup("接入模型：YOLO / VL API", [predict], "predict"));
  if (sam) body.appendChild(makeViewGroup("SAM 智能圈选 / 顶点吸附", [sam], "sam"));
}

function buildSettingsView(body) {
  const dataCard = _viewCard("数据位置", `<p class="muted" id="setDataText">读取中…</p>
    <div class="row wrap" style="margin-top:8px">
      <button class="btn sm" id="setDataOpen">修改数据位置</button>
      <button class="btn sm" id="setDataFolder">打开数据目录</button>
    </div>`);
  const dataGroup = makeViewGroup("数据位置", [dataCard], "data");
  if (isSlimUI()) dataGroup.classList.add("slim-data-card");
  body.appendChild(dataGroup);
  API.get("/api/data-location").then((d) => {
    const el = $("setDataText");
    if (!el) return;
    el.innerHTML = `当前：<span class="dl-path">${UI.esc(d.current)}</span><br>
      来源：${UI.esc(d.source_label)} · 已占用 ${API.fmtSize(d.used_bytes)}` +
      (d.free_bytes != null ? ` · 剩余 ${API.fmtSize(d.free_bytes)}` : "");
    const folder = $("setDataFolder");
    if (folder) {
      folder.onclick = () => API.post("/api/data-location/open", { path: d.current })
        .then((r) => {
          if (!r.ok) UI.toast(r.hint || "无法打开目录", "warn");
          else UI.toast("已在资源管理器打开数据目录", "success", 2200);
        })
        .catch((e) => UI.toast(e.message, "error"));
    }
  }).catch((e) => { const t = $("setDataText"); if (t) t.textContent = "读取失败：" + e.message; });
  $("setDataOpen").onclick = () => $("btnSecurity").click();

  const legacy = S.layoutLegacy;
  const appearance = _viewCard("外观与布局", `
    <div class="row slim-theme-row"><span class="muted">主题</span><div class="spacer"></div>
      <button class="btn sm" id="setTheme">切换深浅主题</button></div>
    <div class="row" style="margin-top:8px"><span class="muted">旧版三栏布局</span><div class="spacer"></div>
      <div class="switch ${legacy ? "on" : ""}" id="setLegacy" role="switch"></div></div>
    <p class="muted" style="margin-top:4px">开启后隐藏侧边导航、恢复三栏平铺，并<b>显示全部功能</b>（主题切换 / 统计 / 版本快照 / 嵌入查重 / 交叉质检等被精简掉的入口都会回来）。关闭则回到紧凑布局。</p>
    <div class="row" style="margin-top:8px"><span class="muted">侧边导航展开</span><div class="spacer"></div>
      <div class="switch ${$("sideNav").classList.contains("expanded") ? "on" : ""}" id="setNavWide" role="switch"></div></div>
    <div class="row" style="margin-top:8px"><span class="muted">精简模式</span><div class="spacer"></div>
      <div class="switch ${isSlimMode() ? "on" : ""}" id="setSlim" role="switch"></div></div>
    <p class="muted" style="margin-top:4px">开启后隐藏：外网访问、统计页、相似图片检索、归档、VOC/LabelMe 导出等进阶功能，界面更清爽。随时可回来打开。</p>`);
  body.appendChild(makeViewGroup("外观与布局", [appearance], "appearance"));
  $("setTheme").onclick = () => $("btnTheme").click();
  UI.bindSwitch($("setLegacy"), legacy, (v) => {
    localStorage.setItem("al-layout", v ? "legacy" : "new");
    applyLayoutMode();
    if (!v) openView("settings", false);
  });
  UI.bindSwitch($("setNavWide"), $("sideNav").classList.contains("expanded"), (v) => {
    localStorage.setItem("al-nav-expanded", v ? "1" : "0");
    applyNavState(v);
  });
  UI.bindSwitch($("setSlim"), isSlimMode(), (v) => {
    localStorage.setItem("al-slim", v ? "1" : "0");
    document.documentElement.setAttribute("data-slim", v ? "1" : "0");
    applySlimUI();   // 同步旧精简机制：隐藏/恢复 快照、统计、主动学习等入口（MS-A1 修复）
    openView("settings", false);   // 重挂设置页，让开关状态即时回显
  });

  const behavior = _viewCard("标注行为", `
    <div class="row"><span class="muted">连续标注</span><div class="spacer"></div>
      <div class="switch ${localStorage.getItem("al-continuous") !== "0" ? "on" : ""}" id="setContinuous" role="switch"></div></div>
    <p class="muted" style="margin-top:4px">关闭后画完一个图形自动切回选择工具；连续开启则保持当前工具。</p>
    <div class="row" style="margin-top:8px"><span class="muted">顶点吸附强度</span><div class="spacer"></div>
      <select class="select" id="setSnap" style="width:120px">
        <option value="0">关闭</option><option value="6">弱 6px</option>
        <option value="12">中 12px</option><option value="20">强 20px</option></select></div>`);
  body.appendChild(makeViewGroup("标注行为", [behavior], "behavior"));
  $("setSnap").value = localStorage.getItem("al-snap-strength") || "12";
  UI.bindSwitch($("setContinuous"), localStorage.getItem("al-continuous") !== "0", (v) => {
    localStorage.setItem("al-continuous", v ? "1" : "0");
    S.editor.setConfig({ continuous: v });
    $("swContinuous").classList.toggle("on", v);
  });
  $("setSnap").onchange = () => {
    const v = +$("setSnap").value;
    localStorage.setItem("al-snap-strength", String(v));
    $("snapStrength").value = String(v);
    S.editor.setConfig({ snapRadius: v });
  };

  const keys = _viewCard("快捷键", `
    <button class="btn sm" id="openShortcuts" style="margin-bottom:8px">打开快捷键面板（?）</button>
    <table class="view-table"><tbody>
      <tr><td>V / R / C / P / E / S / M</td><td>选择 / 矩形 / 椭圆 / 多边形 / 顶点编辑 / SAM / 移动</td></tr>
      <tr><td>Ctrl+C / Ctrl+V</td><td>复制 / 粘贴标注（可跨图，按尺寸缩放）</td></tr>
      <tr><td>Ctrl+A</td><td>全选当前图标注</td></tr>
      <tr><td>Ctrl+点击 / Shift+点击</td><td>多选 / 范围选择</td></tr>
      <tr><td>Alt+点击</td><td>取已有标注的类别（画图工具下）</td></tr>
      <tr><td>L / Shift+L</td><td>锁定 / 解锁选中标注</td></tr>
      <tr><td>[ / ]</td><td>上一个 / 下一个类别</td></tr>
      <tr><td>1–9</td><td>切换类别（并记住该工具上次类别）</td></tr>
      <tr><td>Ctrl+Z / Ctrl+Y</td><td>撤销 / 重做</td></tr>
      <tr><td>Delete / Backspace</td><td>删除选中标注（锁定跳过）</td></tr>
      <tr><td>Space / F / 0</td><td>平移画布 / 适配窗口</td></tr>
      <tr><td>+ / -</td><td>放大 / 缩小</td></tr>
      <tr><td>PageUp / PageDown</td><td>上一张 / 下一张图片</td></tr>
      <tr><td>Shift+PageUp / PageDown</td><td>跳过已标图，跳上/下一张未标注图</td></tr>
      <tr><td>N</td><td>复制选中标注到下一张（保持相对位置）</td></tr>
      <tr><td>Ctrl+S</td><td>立即保存当前图片</td></tr>
      <tr><td>?</td><td>打开快捷键面板</td></tr>
    </tbody></table>`);
  const security = _viewCard("账号与安全", `
    <p class="muted">修改密码、查看登录设备、退出登录。数据目录的迁移入口也在安全面板里。</p>
    <div class="row wrap" style="margin-top:8px">
      <button class="btn sm" id="setSecurity">打开账号与安全</button>
    </div>`);
  body.appendChild(makeViewGroup("快捷键", [keys], "keys"));
  body.appendChild(makeViewGroup("账号与安全", [security], "security"));
  $("setSecurity").onclick = () => $("btnSecurity").click();
  const scBtn = $("openShortcuts");
  if (scBtn) scBtn.onclick = openShortcuts;
}

/* ---------- 图片编号（侧栏「编号」页） ----------
   结构：批次（= 用户指定的磁盘文件夹）→ 批次内图片。
   - 批次图原样存在用户文件夹里，AutoLabel 只登记路径与哈希；
   - 编号既改数据库 orig_name，也**真的重命名磁盘文件**；
   - 删单张/批量删之后自动重排 1..N，编号不断档。 */
const NUM_PRESETS = [
  ["{n}", "001（纯编号）"],
  ["{batch}_{n}", "批次名_001"],
  ["{n}_{name}", "001_原名"],
  ["{name}_{n}", "原名_001"],
];

function numState() {
  if (S.num) return S.num;
  const nb = (S.project && S.project.numbering) || {};
  S.num = {
    batch: null,
    scope: "all",
    order: nb.order === "upload" ? "upload" : "name",
    fmt: nb.fmt || "{n}",
    width: Number.isFinite(nb.width) ? nb.width : 3,
    start: Number.isFinite(nb.start) ? nb.start : 1,
    auto_seq: !!nb.auto_seq,
    folder: "",    // 新批次保存位置（点选得来，不手输）
    srcDir: "",    // 批次导入来源（点选得来，可空）
    sel: new Set(),
  };
  return S.num;
}

/* 项目级筛选（「只给当前筛选结果编号」时用） */
function numFilters() {
  const v = (id) => ($(id) ? $(id).value : "");
  return { group: v("fltGroup"), status: v("fltStatus"), tag: v("fltTag"),
           archived: v("fltArchived"), q: v("fltName"), uncertainty: v("fltUnc") };
}

function numQuery() {
  const st = numState();
  const q = new URLSearchParams({
    order: st.order, fmt: st.fmt, start: String(st.start), width: String(st.width),
  });
  if (st.batch) {
    q.set("batch", st.batch);
    q.set("scope", "all");
  } else {
    q.set("scope", st.scope);
    if (st.scope === "filtered") {
      Object.entries(numFilters()).forEach(([k, v]) => { if (v) q.set(k, v); });
    }
    if (st.scope === "selected") q.set("ids", [...S.selected].join(","));
  }
  return q;
}

function numSaveRule() {
  const st = numState();
  if (!S.project) return;
  clearTimeout(S._numRuleTimer);
  S._numRuleTimer = setTimeout(async () => {
    try {
      if (st.batch) {
        await API.patch(`/api/projects/${S.project.id}/batches/${st.batch}`,
                        { fmt: st.fmt, width: st.width, start: st.start });
      } else {
        const patch = { fmt: st.fmt, order: st.order, start: st.start,
                        width: st.width, auto_seq: st.auto_seq };
        await API.patch(`/api/projects/${S.project.id}`, { numbering: patch });
        S.project.numbering = Object.assign({}, S.project.numbering, patch);
      }
    } catch (e) {
      UI.toast("编号规则没保存上：" + _errMsg(e), "error", 4000);
    }
  }, 450);
}

function numDebouncePreview() {
  clearTimeout(S._numPrevTimer);
  const box = $("numSummary");
  if (box) box.textContent = "即将刷新预览…";
  S._numPrevTimer = setTimeout(refreshNumberingPreview, 350);
}

async function refreshNumberingPreview() {
  const box = $("numSummary"), tbl = $("numTable"), more = $("numMore");
  if (!box || !tbl || !S.project) return;
  box.textContent = "计算中…";
  try {
    const r = await API.get(`/api/projects/${S.project.id}/numbering/preview?`
                            + numQuery().toString());
    if (!r.total) {
      box.textContent = "这个范围里没有图片。";
      tbl.innerHTML = "";
      if (more) more.textContent = "";
      return;
    }
    box.innerHTML = `共 <b>${r.total}</b> 张 · 会改动 <b>${r.changed}</b> 张 · 位宽 <b>${r.width}</b>` +
      (r.first ? ` · <span class="mono-num">${UI.esc(r.first)}</span> → <span class="mono-num">${UI.esc(r.last)}</span>` : "");
    if (!r.changed) {
      tbl.innerHTML = "";
      if (more) more.textContent = "已经是目标名字，无需改动（重复执行是安全的）。";
      if ($("btnNumApply")) $("btnNumApply").disabled = true;
      return;
    }
    const rows = (r.samples || []).map((x) => `<tr><td class="mono-num">${UI.esc(x.src || x.old)}</td>
        <td class="mono-num">${UI.esc(x.new)}</td></tr>`).join("");
    tbl.innerHTML = `<thead><tr><th>原名</th><th>编号后</th></tr></thead><tbody>${rows}</tbody>`;
    if (more) {
      more.textContent = r.changed > (r.samples || []).length
        ? `仅显示前 ${(r.samples || []).length} 条，共 ${r.changed} 条会变。` : "";
    }
    if ($("btnNumApply")) $("btnNumApply").disabled = false;
  } catch (e) {
    box.textContent = "预览失败：" + _errMsg(e);
  }
}

async function applyNumbering() {
  if (!S.project) return;
  const st = numState();
  if (!st.batch && st.scope === "selected" && !S.selected.size) {
    return UI.toast("还没勾选图片：先到「图片」页勾选，或改用「全部图片」", "warn", 3000);
  }
  const where = st.batch ? "本批次的磁盘文件" : "项目里的图片（只改显示名）";
  const ok = await UI.confirm({
    title: "按当前格式编号",
    okText: "开始编号",
    text: `将按「${st.fmt}」重排 ${where}。\n` +
      "上传时的原始文件名一直保存在数据库里，导出会写进 export_meta.json 的 name_map，可随时追溯。\n" +
      "重复编号是安全的：不会叠成 001_001_。",
  });
  if (!ok) return;
  try {
    const r = await API.post(`/api/projects/${S.project.id}/numbering/apply`,
                             Object.fromEntries(numQuery()));
    UI.toast(`已编号 ${r.count} 张（改动 ${r.changed} 张）`, "success", 3200);
    if (st.batch) await loadBatchDetail(st.batch);
    else await loadImages();
    await refreshNumberingPreview();
  } catch (e) {
    UI.toast("编号失败：" + _errMsg(e), "error", 4200);
  }
}

/* ---------- 批次 ---------- */

async function pickFolderInto(input, tip) {
  if (!input) return;
  const picked = await pickFolderModal((input.value || "").trim());
  if (picked) {
    input.value = picked;
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }
}

/* 页面内文件夹选择器：不依赖系统对话框（外部脚本在部分机器上弹不出来），
   直接读 /api/fs/list 列目录，点进去选。取消返回 null。 */
function pickFolderModal(initial, title) {
  return new Promise((resolve) => {
    const t = title || "选择文件夹";
    const mask = UI.el(`<div class="modal-mask"><div class="modal pick-modal" role="dialog"
        aria-modal="true" aria-label="${UI.esc(t)}">
      <h3>${UI.esc(t)}</h3>
      <div class="pick-bar">
        <button class="btn sm" type="button" data-act="up" title="上一级">↑ 上级</button>
        <input class="input mono-num" data-role="path"
               placeholder="（可以不用输入：直接点下面的磁盘和文件夹）" spellcheck="false">
        <button class="btn sm" type="button" data-act="go">进入</button>
        <button class="btn sm" type="button" data-act="mkdir" title="在当前目录下新建一个文件夹">＋ 新建</button>
      </div>
      <div class="row wrap" data-role="places" style="gap:6px;margin:0 0 8px"></div>
      <div class="pick-list" data-role="list"><div class="pick-empty">读取中…</div></div>
      <div class="pick-foot">
        <span class="muted" data-role="hint"></span>
        <div class="spacer"></div>
        <button class="btn" type="button" data-act="cancel">取消</button>
        <button class="btn primary" type="button" data-act="ok">选择此文件夹</button>
      </div>
    </div></div>`);
    $("modalHost").appendChild(mask);

    const pathInput = mask.querySelector('[data-role="path"]');
    const list = mask.querySelector('[data-role="list"]');
    const hint = mask.querySelector('[data-role="hint"]');
    const upBtn = mask.querySelector('[data-act="up"]');
    let cur = "";
    let parent = "";
    let chosen = initial || "";
    const prevFocus = document.activeElement;

    const done = (v) => {
      document.removeEventListener("keydown", onKey, true);
      mask.remove();
      if (prevFocus && prevFocus.focus && document.contains(prevFocus)) prevFocus.focus();
      resolve(v || null);
    };
    const onKey = (e) => {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); done(null); }
    };
    document.addEventListener("keydown", onKey, true);

    const render = (r) => {
      cur = r.path || "";
      parent = r.parent || "";
      chosen = cur || chosen || "";
      pathInput.value = cur;
      upBtn.disabled = !parent;
      // 常用位置一键直达（桌面 / 文档 / 下载 / 图片）
      const placesEl = mask.querySelector('[data-role="places"]');
      placesEl.innerHTML = (r.places || []).map((p) =>
        `<button class="btn sm ghost" type="button" data-place="${UI.esc(p.path)}"
                 title="${UI.esc(p.path)}">${UI.esc(p.name)}</button>`).join("");
      placesEl.querySelectorAll("[data-place]").forEach((el) => {
        el.onclick = () => load(el.dataset.place);
      });
      const okBtn = mask.querySelector('[data-act="ok"]');
      okBtn.disabled = !(cur || chosen);   // 还没进任何目录时不可点，避免点了没反应像坏了
      const items = [];
      if (!cur) {
        (r.drives || []).forEach((d) => {
          items.push(`<button class="pick-item" type="button" data-go="${UI.esc(d)}">
            <span class="pick-ico">💽</span>${UI.esc(d)}</button>`);
        });
        hint.textContent = "不需要输入：点一个磁盘（或上面的 桌面/文档 快捷位置）进去，再点「选择此文件夹」";
      } else {
        (r.dirs || []).forEach((d) => {
          items.push(`<button class="pick-item" type="button" data-go="${UI.esc(d.path)}">
            <span class="pick-ico">📁</span>${UI.esc(d.name)}</button>`);
        });
        if (!items.length) items.push(`<div class="pick-empty">这个目录下没有子文件夹</div>`);
        hint.textContent = r.writable ? `已选：${cur}（点「选择此文件夹」确认）` : `当前：${cur}（不可写，建议换一个）`;
      }
      list.innerHTML = items.join("");
      list.querySelectorAll("[data-go]").forEach((el) => {
        el.onclick = () => load(el.dataset.go);
      });
      list.scrollTop = 0;
    };

    const load = async (p) => {
      list.innerHTML = `<div class="pick-empty">读取中…</div>`;
      try {
        const r = await API.get(`/api/fs/list?path=${encodeURIComponent(p || "")}`);
        render(r);
      } catch (e) {
        list.innerHTML = `<div class="pick-empty">${UI.esc(_errMsg(e))}</div>`;
        hint.textContent = "读取失败，可直接输入绝对路径后点「选择此文件夹」";
      }
    };

    upBtn.onclick = () => load(parent || "");
    mask.querySelector('[data-act="go"]').onclick = () => {
      const v = pathInput.value.trim();
      if (v) load(v);
    };
    // 在当前目录下新建文件夹：只填名字，不用输入路径
    mask.querySelector('[data-act="mkdir"]').onclick = async () => {
      if (!cur) { hint.textContent = "先点一个磁盘或目录进去，再新建文件夹"; return; }
      const name = await UI.prompt({
        title: "新建文件夹",
        text: `在 ${cur} 下面新建一个文件夹，只填名字即可。`,
        value: "新建文件夹",
        required: true,
      });
      if (!name) return;
      try {
        const r = await API.post("/api/fs/mkdir", { parent: cur, name });
        await load(r.path);          // 建完直接进去，点「选择此文件夹」即可
      } catch (e) { hint.textContent = _errMsg(e); }
    };
    pathInput.onkeydown = (e) => {
      if (e.key === "Enter") { e.preventDefault(); const v = pathInput.value.trim(); if (v) load(v); }
    };
    mask.querySelector('[data-act="cancel"]').onclick = () => done(null);
    mask.querySelector('[data-act="ok"]').onclick = () => {
      const typed = pathInput.value.trim();
      done(typed || chosen);
    };
    mask.onclick = (e) => { if (e.target === mask) done(null); };

    load(initial || "");
    pathInput.focus();
  });
}

async function loadBatches() {
  const box = $("numBatches");
  if (!box || !S.project) return;
  try {
    const r = await API.get(`/api/projects/${S.project.id}/batches`);
    if (!r.batches.length) {
      box.innerHTML = `<div class="num-empty">还没有批次。填上面的表单，把一个文件夹导入成批次。</div>`;
      return;
    }
    box.innerHTML = r.batches.map((b) => {
      const badge = b.renamed ? `<span class="num-badge on">已编号 ${b.renamed}/${b.image_count}</span>`
                              : `<span class="num-badge">未编号</span>`;
      const miss = b.exists ? "" : `<span class="num-badge warn">目录不存在</span>`;
      return `<div class="num-batch" data-bid="${b.id}">
        <div class="num-batch-name"><span class="num-folder">📁</span>${UI.esc(b.name)}${badge}${miss}</div>
        <div class="num-batch-path mono-num" title="${UI.esc(b.folder)}">${UI.esc(b.folder)}</div>
        <div class="num-batch-meta">${b.image_count} 张 · 格式 ${UI.esc(b.fmt || "{n}_{name}")}</div>
        <div class="row" style="gap:6px;margin-top:8px">
          <button class="btn sm primary" data-open="${b.id}">打开</button>
          <button class="btn sm ghost" data-del="${b.id}" data-name="${UI.esc(b.name)}">删除批次</button>
        </div>
      </div>`;
    }).join("");
    box.querySelectorAll("[data-open]").forEach((el) => {
      el.onclick = () => openBatch(el.dataset.open);
    });
    box.querySelectorAll("[data-del]").forEach((el) => {
      el.onclick = () => deleteBatch(el.dataset.del, el.dataset.name);
    });
  } catch (e) {
    box.innerHTML = `<div class="num-empty">读取批次失败：${UI.esc(_errMsg(e))}</div>`;
  }
}

async function openBatch(bid) {
  const st = numState();
  st.batch = bid;
  st.sel = new Set();
  // 必须整页重建：st.batch 变了，「批次图片」这张卡才会被创建出来，
  // 直接 loadBatchDetail 会因为没有 #numImgs 容器而拿不到地方渲染。
  buildView("numbering");
}

/* 关掉批次后，规则卡要回到「项目级」的默认值——
   否则新建下一个批次会沿用上一个批次的起始序号（比如从 5 开始），看着像编号错乱。 */
function numResetRuleToProject() {
  const st = numState();
  const nb = (S.project && S.project.numbering) || {};
  st.fmt = nb.fmt || "{n}";
  st.width = Number.isFinite(nb.width) ? nb.width : 3;
  st.start = Number.isFinite(nb.start) ? nb.start : 1;
  st.order = nb.order === "upload" ? "upload" : "name";
}

async function closeBatch() {
  const st = numState();
  st.batch = null;
  st.sel = new Set();
  numResetRuleToProject();
  buildView("numbering");
}

async function loadBatchDetail(bid) {
  const head = $("numBatchHead"), box = $("numImgs");
  if (!head || !box) return;
  try {
    const r = await API.get(`/api/projects/${S.project.id}/batches/${bid}`);
    const b = r.batch, st = numState();
    st.fmt = b.fmt || st.fmt;
    st.width = Number.isFinite(b.width) ? b.width : 3;
    st.start = Number.isFinite(b.start) ? b.start : 1;
    if ($("numFmt")) $("numFmt").value = st.fmt;
    if ($("numStart")) $("numStart").value = st.start;
    if ($("numWidth")) $("numWidth").value = String(st.width);
    head.innerHTML = `<b>${UI.esc(b.name)}</b>
      <span class="num-batch-path mono-num" title="${UI.esc(b.folder)}">${UI.esc(b.folder)}</span>
      <span class="muted">${b.image_count} 张</span>`;
    if (!r.images.length) {
      box.innerHTML = `<div class="num-empty">这个批次还没有图片。点「继续导入到本批次…」把文件夹导进来。</div>`;
      updateNumSelCount();
      return;
    }
    // 自定义编号顺序（MS-用户需求）：↑↓ 手动调序 → 「按当前顺序重新编号」生效
    st.customIds = r.images.map((i) => i.id);
    st.customDirty = false;
    const imgById = {};
    r.images.forEach((i) => { imgById[i.id] = i; });
    const renderNumImgs = () => {
      box.innerHTML = st.customIds.map((iid) => {
        const i = imgById[iid];
        if (!i) return "";
        return `<div class="num-img${st.sel.has(i.id) ? " sel" : ""}" data-iid="${i.id}">
        <label class="num-check"><input type="checkbox" ${st.sel.has(i.id) ? "checked" : ""}></label>
        <img src="${i.thumb}" loading="lazy" alt="">
        <div class="num-img-name mono-num" title="${UI.esc(i.name)}">${UI.esc(i.name)}</div>
        ${i.missing ? `<div class="num-badge warn">文件缺失</div>` : ""}
        <span class="num-order">
          <button class="btn sm ghost num-up" data-up="${i.id}" title="上移（编号靠前）"${st.customIds[0] === i.id ? " disabled" : ""}>↑</button>
          <button class="btn sm ghost num-down" data-down="${i.id}" title="下移（编号靠后）"${st.customIds[st.customIds.length - 1] === i.id ? " disabled" : ""}>↓</button>
        </span>
        <button class="btn sm ghost num-img-del" data-delimg="${i.id}" data-name="${UI.esc(i.name)}" title="删除这张（删除后自动重排）">删除</button>
      </div>`;
      }).join("") + `<div class="row" style="margin-top:8px">
        <span class="muted" id="numOrderHint">${st.customDirty ? "顺序已手动调整，点右边生效" : "拖不动？用 ↑↓ 调整编号顺序"}</span>
        <div class="spacer"></div>
        <button class="btn sm" type="button" id="numApplyCustom" ${st.customDirty ? "" : "disabled"}
                title="把现在的排列保存为编号顺序，并按它重命名">按当前顺序重新编号</button>
      </div>`;
      box.querySelectorAll(".num-img").forEach((el) => {
        const cb = el.querySelector("input[type=checkbox]");
        cb.onchange = () => {
          if (cb.checked) st.sel.add(el.dataset.iid); else st.sel.delete(el.dataset.iid);
          el.classList.toggle("sel", cb.checked);
          updateNumSelCount();
        };
      });
      box.querySelectorAll("[data-delimg]").forEach((el) => {
        el.onclick = (e) => {
          e.stopPropagation();
          deleteBatchImage(el.dataset.delimg, el.dataset.name);
        };
      });
      const move = (id, delta) => {
        const k = st.customIds.indexOf(id);
        const j = k + delta;
        if (k < 0 || j < 0 || j >= st.customIds.length) return;
        [st.customIds[k], st.customIds[j]] = [st.customIds[j], st.customIds[k]];
        st.customDirty = true;
        renderNumImgs();
      };
      box.querySelectorAll("[data-up]").forEach((el) => { el.onclick = () => move(el.dataset.up, -1); });
      box.querySelectorAll("[data-down]").forEach((el) => { el.onclick = () => move(el.dataset.down, 1); });
      const applyBtn = box.querySelector("#numApplyCustom");
      if (applyBtn) applyBtn.onclick = async () => {
        applyBtn.disabled = true; applyBtn.textContent = "正在应用…";
        try {
          await API.post(`/api/projects/${S.project.id}/batches/${bid}/order`, { ids: st.customIds });
          const rr = await API.post(`/api/projects/${S.project.id}/batches/${bid}/renumber`,
            { order: "custom" });
          UI.toast(`已按自定义顺序重命名 ${rr.count} 张（Ctrl+Z 不适用于磁盘改名，可用快照回退）`, "success", 5000);
          st.customDirty = false;
          await loadBatchDetail(bid);
        } catch (e) {
          UI.toast("应用顺序失败：" + _errMsg(e), "error", 4200);
          applyBtn.disabled = false; applyBtn.textContent = "按当前顺序重新编号";
        }
      };
    };
    renderNumImgs();
    updateNumSelCount();
    await refreshNumberingPreview();
  } catch (e) {
    head.innerHTML = `<span class="muted">读取失败：${UI.esc(_errMsg(e))}</span>`;
    box.innerHTML = "";
  }
}

function updateNumSelCount() {
  const st = numState();
  const n = st.sel ? st.sel.size : 0;
  if ($("numDelSel")) {
    $("numDelSel").textContent = `删除选中（${n}）`;
    $("numDelSel").disabled = !n;
  }
}

async function deleteBatch(bid, name) {
  const mode = await pickOne(`删除批次「${name}」：`, [
    ["keep", "只解除登记（保留文件夹里的图片）"],
    ["wipe", "连文件夹一起删除（图片不可恢复）"],
  ]);
  if (!mode) return;
  const ok = await UI.confirm({
    title: mode === "wipe" ? "删除批次并删掉文件" : "删除批次",
    danger: mode === "wipe", okText: "删除",
    text: mode === "wipe"
      ? "会删除这个批次的登记，并把文件夹里的图片一起删掉。此操作不可恢复。"
      : "只删除登记与标注，你文件夹里的图片原样保留。",
  });
  if (!ok) return;
  try {
    const r = await API.del(`/api/projects/${S.project.id}/batches/${bid}?confirm=1`
      + (mode === "wipe" ? "&files=delete" : ""));
    UI.toast(`批次已删除（${r.images} 张${mode === "wipe" ? "，文件已删" : "，文件保留"}）`,
             "success", 3000);
    const st = numState();
    if (st.batch === bid) {
      st.batch = null;
      numResetRuleToProject();
      buildView("numbering");
      return;
    }
    await loadBatches();
  } catch (e) {
    UI.toast("删除失败：" + _errMsg(e), "error", 4000);
  }
}

async function deleteBatchImage(iid, name) {
  const st = numState();
  if (!st.batch) return;
  const ok = await UI.confirm({
    title: "删除这张图片", danger: true, okText: "删除",
    text: `将永久删除「${name}」的原图文件（从磁盘移除、不进待恢复区），`
        + `并把剩余图片自动重排编号（不留空号）。批次图删除不可恢复，请确认不再需要。`,
  });
  if (!ok) return;
  try {
    const r = await API.del(`/api/projects/${S.project.id}/batches/${st.batch}`
      + `/images/${iid}?confirm=1`);
    st.sel.delete(iid);
    await loadBatchDetail(st.batch);
    await loadBatches();
    UI.toast(`已删除，剩余 ${r.renumbered} 张已重排编号`, "success", 3000);
  } catch (e) {
    UI.toast("删除失败：" + _errMsg(e), "error", 4000);
  }
}

async function deleteSelectedBatchImages() {
  const st = numState();
  if (!st.batch || !st.sel.size) return;
  const ids = [...st.sel];
  const ok = await UI.confirm({
    title: `删除选中的 ${ids.length} 张`, danger: true, okText: "删除",
    text: "会从批次文件夹里删掉这些图片，然后把剩下的自动重排编号。",
  });
  if (!ok) return;
  try {
    const r = await API.post(`/api/projects/${S.project.id}/batches/${st.batch}/images/delete`,
                             { ids, confirm: true });
    st.sel.clear();
    await loadBatchDetail(st.batch);
    await loadBatches();
    UI.toast(`已删除 ${r.deleted} 张，剩余 ${r.renumbered} 张已重排`, "success", 3000);
  } catch (e) {
    UI.toast("批量删除失败：" + _errMsg(e), "error", 4000);
  }
}

/* ---------- 按顺序导入向导（MS-用户需求） ----------
   来源文件夹 → 目标文件夹 → 命名格式（前缀+起始+位数）→ 复制/移动
   → 建批次 → 导入（导入接口默认按批次规则自动重命名磁盘文件）*/
async function sequentialImportWizard() {
  if (!S.project) {
    // 无项目时先补一个：向导全程不出页面
    const nm = await UI.prompt({ title: "先给项目起个名（必填）", value: "我的项目", required: true });
    if (!nm) return;
    try {
      const r = await API.post("/api/projects", { name: nm.trim() });
      await loadProjects();
      if (!S.project || S.project.id !== r.project.id) await openProject(r.project.id);
      UI.toast(`项目「${nm.trim()}」已创建，继续按顺序导入`, "success", 2400);
    } catch (e) { return UI.toast(e.message, "error"); }
  }
  // ① 来源
  const src = await pickFolderModal("");
  if (!src) return;
  // ② 保存位置（可在选择器里用「＋新建」现建一个文件夹）
  const folder = await pickFolderModal(src);
  if (!folder) return;
  const norm = (x) => String(x || "").replace(/\//g, "\\").replace(/\\+$/, "").toLowerCase();
  if (norm(folder) === norm(src))
    return UI.toast("保存位置不能和来源文件夹相同：否则原图会被重命名覆盖", "warn", 4200);
  // ③ 批次名（默认 = 目标文件夹名）
  const defName = folder.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || "批次";
  const name = await UI.prompt({ title: "批次名称（显示在批次列表里）", value: defName, required: true });
  if (!name) return;
  // ④ 命名格式：预设或自定义模板（格式完全可自定义）
  const fmtChoice = await pickOne("编号格式（占位符：{n}=序号 {name}=原名 {ext}=扩展名 {batch}=批次名）", [
    ["prefix", "前缀 + 序号（如 虫_001）——最常用"],
    ["n_name", "001_原名"],
    ["name_n", "原名_001"],
    ["custom", "自定义模板（高级）"],
  ]);
  if (!fmtChoice) return;
  let fmt;
  if (fmtChoice === "prefix") {
    const prefix = await UI.prompt({
      title: "编号格式 · 前缀（可留空）",
      text: "重命名 = 前缀 + 序号。例：前缀「虫类_」→ 虫类_001.jpg、虫类_002.jpg；留空 → 001、002…",
      value: "",
    });
    if (prefix === null) return;
    fmt = (prefix || "") + "{n}";
  } else if (fmtChoice === "n_name") {
    fmt = "{n}_{name}";
  } else if (fmtChoice === "name_n") {
    fmt = "{name}_{n}";
  } else {
    fmt = await UI.prompt({
      title: "自定义格式模板（必须含 {n}）",
      text: "占位符：{n}=序号（{n:4}=4位序号） {name}=原文件名 {ext}=扩展名 {batch}=批次名\n"
          + "例：{batch}_{n:4}{ext} → 批次名_0001.jpg；{name}_标注 → 原始图_1_标注.jpg",
      value: "{n}_{name}",
      required: true,
    });
    if (!fmt) return;
  }
  const startW = await UI.prompt({ title: "编号格式 · 起始序号", text: "第一张的序号（默认 1）", value: "1", required: true });
  if (startW === null) return;
  const start = parseInt(startW, 10);
  if (!Number.isFinite(start) || start < 0)
    return UI.toast("起始序号不合法（需 ≥0）", "warn", 3600);
  // ⑤ 复制 / 移动
  const mode = await pickOne("文件怎么进目标文件夹？", [
    ["copy", "复制（源文件夹保留原件）"],
    ["move", "移动（源文件夹不再保留，请确认原件无用）"],
  ]);
  if (!mode) return;
  const go = await UI.confirm({
    title: "确认按顺序导入",
    text: `来源：${src}\n保存到：${folder}\n格式模板：${fmt}（序号从 ${start} 起）\n方式：${mode === "move" ? "移动（源文件夹不保留）" : "复制（源文件夹保留）"}\n\n内容重复的文件会自动跳过；导入完成自动按格式重命名。`,
    okText: "开始导入",
  });
  if (!go) return;
  try {
    const b = await API.post(`/api/projects/${S.project.id}/batches`,
      { name: name.trim(), folder, fmt, start });
    const r = await API.post(`/api/projects/${S.project.id}/batches/${b.batch.id}/import`,
      { src_dir: src, mode });
    // 导入是长活（2000 张上限，隧道 100s 下同步必超时——审计 🟡5），后端已异步任务化：
    // 这里只拿 task_id，进度/结果走轮询弹窗。
    if (r.task_id) {
      trackTask(r.task_id, `导入批次（${b.batch.name}）`, async (t) => {
        const res = (t && t.result) || {};
        let msg = `已导入 ${res.imported} 张，按「${fmt}」重命名（序号从 ${start} 起），存入 ${folder}`;
        if (res.renumbered != null) msg += `（实际重命名 ${res.renumbered} 张）`;
        if (res.duplicates) msg += `，重复跳过 ${res.duplicates}`;
        if (res.failed && res.failed.length) msg += `，失败 ${res.failed.length}：${res.failed[0].error}`;
        UI.toast(msg, (res.failed && res.failed.length) ? "warn" : "success", 7000);
        await openBatch(b.batch.id);
        await loadBatches();
      });
    } else {
      // 兼容旧后端（同步返回计数）
      const res = r;
      let msg = `已导入 ${res.imported} 张，按「${fmt}」重命名（序号从 ${start} 起），存入 ${folder}`;
      if (res.renumbered != null) msg += `（实际重命名 ${res.renumbered} 张）`;
      if (res.duplicates) msg += `，重复跳过 ${res.duplicates}`;
      if (res.failed && res.failed.length) msg += `，失败 ${res.failed.length}：${res.failed[0].error}`;
      UI.toast(msg, (res.failed && res.failed.length) ? "warn" : "success", 7000);
      await openBatch(b.batch.id);
      await loadBatches();
    }
  } catch (e) {
    UI.toast("按顺序导入失败：" + _errMsg(e), "error", 5000);
  }
}

/* ---------- 视图 ---------- */

function buildNumberingView(body) {
  if (!S.project) {
    // 空状态必须给出可点的出路（宣称缺失修复）：文案承诺了「新建批次」，
    // 就要真的给入口——先建/选项目，再回到本页。
    const card = _viewCard("图片编号", `
      <p class="muted">还没有打开项目。三步开始：<b>新建项目</b> → 去「图片」页导入图片 → 回到这里建批次编号。</p>
      <div class="proj-actions">
        <button class="btn sm primary" id="numWizard0">按顺序导入…</button>
        <button class="btn sm" id="numNewProject">新建项目</button>
        <button class="btn sm" id="numGotoImages">去「图片」页导入</button>
      </div>
      <p class="muted" style="margin-top:8px">也可以用顶栏的下拉框切换到已有项目。「按顺序导入」会先帮你建好项目。</p>`);
    body.appendChild(card);
    card.querySelector("#numWizard0").onclick = () => sequentialImportWizard();
    card.querySelector("#numNewProject").onclick = () => $("btnNewProject").click();
    card.querySelector("#numGotoImages").onclick = () => openView("images");
    return;
  }
  const st = numState();
  const sel = (id, opts, val) => `<select class="select" id="${id}">${opts
    .map(([v, t]) => `<option value="${v}"${String(v) === String(val) ? " selected" : ""}>${t}</option>`)
    .join("")}</select>`;

  // ① 批次文件夹（精简：向导为主，表单已并入向导）
  const batchCard = _viewCard("批次文件夹", `
    <p class="muted">一个批次 = 一个文件夹。点「按顺序导入…」跟着步骤走：选图来源 → 选保存位置 →
      定命名格式 → 图片自动重命名入库。建好的批次列在下面，点进去可继续导入、删除、重新编号。</p>
    <div class="row wrap" style="margin-top:6px;gap:8px">
      <button class="btn sm primary" id="numWizard">按顺序导入…</button>
      <button class="btn sm" id="numCreateOnly">只建空文件夹</button>
    </div>
    <div id="numBatches" class="num-batches"><div class="num-empty">读取中…</div></div>`);

  // ② 批次内图片（仅打开批次时出现）
  const detailCard = _viewCard("批次图片", `
    <div id="numBatchHead" class="num-batch-head"></div>
    <div class="row wrap" style="gap:8px;margin:8px 0">
      <button class="btn sm" id="numBack">← 返回批次列表</button>
      <button class="btn sm" id="numSelectAll">全选 / 反选</button>
      <button class="btn sm ghost" id="numDelSel" disabled>删除选中（0）</button>
      <button class="btn sm" id="numAddMore">继续导入到本批次…</button>
    </div>
    <div id="numImgs" class="num-imgs"></div>`);

  // ③ 编号规则
  const ruleCard = _viewCard("编号规则（可自定义格式）", `
    <div class="num-grid">
      <div class="field num-fmt-field"><label>格式模板（必须含 {n}）</label>
        <input class="input mono-num" id="numFmt" maxlength="60" placeholder="{n}" value="${UI.esc(st.fmt)}"></div>
      <div class="field"><label>起始序号</label>
        <input class="input" id="numStart" type="number" min="0" max="999999" value="${st.start}"></div>
      <div class="field"><label>位宽</label>
        ${sel("numWidth", [["3", "3 位 001"], ["4", "4 位 0001"], ["5", "5 位 00001"], ["0", "自动（≥3 位）"]], st.width)}</div>
      <div class="field"><label>排序依据</label>
        ${sel("numOrder", [["name", "原始文件名（自然序）"], ["upload", "导入顺序"]], st.order)}</div>
    </div>
    <div class="row wrap num-presets">
      ${NUM_PRESETS.map(([f, t]) => `<button class="btn sm ghost num-chip" type="button" data-fmt="${UI.esc(f)}">${UI.esc(t)}</button>`).join("")}
    </div>
    <p class="muted" style="margin-top:6px;font-size:12px">
      占位符：<span class="mono-num">{n}</span> 序号 · <span class="mono-num">{name}</span> 原名 ·
      <span class="mono-num">{ext}</span> 扩展名 · <span class="mono-num">{batch}</span> 批次名；
      <span class="mono-num">{n:4}</span> 可单独指定位宽。文件名里的非法字符会被自动剔除。</p>`);

  // ④ 预览与执行
  const runCard = _viewCard("预览与执行", `
    <p id="numSummary" class="muted">计算中…</p>
    <table class="view-table" id="numTable"></table>
    <p id="numMore" class="muted" style="margin-top:6px;font-size:12px"></p>
    <div class="row wrap" style="margin-top:10px;gap:8px">
      <button class="btn sm" id="btnNumRefresh">刷新预览</button>
      <button class="btn sm primary" id="btnNumApply">开始编号</button>
    </div>
    <p class="muted" style="margin-top:6px;font-size:12px" id="numScopeHint"></p>`);

  // ⑤ 上传后自动编号（项目级）
  const autoCard = _viewCard("上传后自动编号", `
    <div class="row"><span class="muted">开启后每次上传都会把整项目重排成 1..N</span>
      <div class="spacer"></div>
      <div class="switch${st.auto_seq ? " on" : ""}" id="swAutoNum" role="switch" aria-label="上传后自动编号"></div></div>
    <p class="muted" style="margin-top:8px;font-size:12px">
      这是给「图片」页上传的图用的，不影响批次文件夹里的图。想让它按你自己的格式编号，
      先把上面的「格式模板」调好再打开。</p>`);

  body.appendChild(makeViewGroup("批次文件夹", [batchCard], "num-batches"));
  if (st.batch) body.appendChild(makeViewGroup("批次图片", [detailCard], "num-detail"));
  body.appendChild(makeViewGroup("编号规则", [ruleCard], "num-rule"));
  body.appendChild(makeViewGroup("预览与执行", [runCard], "num-run"));
  body.appendChild(makeViewGroup("上传后自动编号", [autoCard], "num-auto"));

  // --- 绑定 ---
  $("numWizard").onclick = () => sequentialImportWizard();
  $("numCreateOnly").onclick = async () => {
    const folder = await pickFolderModal("", "选择新文件夹建在哪里（可用「＋新建」现场建）");
    if (!folder) return;
    const name = await UI.prompt({
      title: "文件夹（批次）名称", value: folder.replace(/[\\/]+$/, "").split(/[\\/]/).pop(), required: true });
    if (!name) return;
    try {
      const b = await API.post(`/api/projects/${S.project.id}/batches`, { name: name.trim(), folder });
      UI.toast("空文件夹（批次）已建好", "success", 2400);
      await openBatch(b.batch.id);
      await loadBatches();
    } catch (e) { UI.toast(_errMsg(e), "error", 4200); }
  };

  $("numFmt").oninput = (e) => { numState().fmt = e.target.value; numDebouncePreview(); };
  $("numFmt").onchange = () => numSaveRule();
  $("numStart").oninput = (e) => {
    const v = parseInt(e.target.value, 10);
    numState().start = Number.isFinite(v) && v >= 0 ? v : 1;
    numDebouncePreview();
  };
  $("numStart").onchange = () => numSaveRule();
  $("numWidth").onchange = (e) => {
    numState().width = parseInt(e.target.value, 10) || 0;
    numSaveRule(); numDebouncePreview();
  };
  $("numOrder").onchange = (e) => { numState().order = e.target.value; numSaveRule(); numDebouncePreview(); };
  document.querySelectorAll(".num-chip").forEach((el) => {
    el.onclick = () => {
      numState().fmt = el.dataset.fmt;
      $("numFmt").value = el.dataset.fmt;
      numSaveRule(); numDebouncePreview();
    };
  });
  $("btnNumRefresh").onclick = () => refreshNumberingPreview();
  $("btnNumApply").onclick = () => applyNumbering();

  if ($("numBack")) $("numBack").onclick = () => closeBatch();
  if ($("numSelectAll")) $("numSelectAll").onclick = () => {
    const st2 = numState();
    const boxes = [...document.querySelectorAll("#numImgs .num-img")];
    const allOn = boxes.length && boxes.every((el) => st2.sel.has(el.dataset.iid));
    boxes.forEach((el) => {
      const cb = el.querySelector("input[type=checkbox]");
      const on = !allOn;
      cb.checked = on;
      el.classList.toggle("sel", on);
      if (on) st2.sel.add(el.dataset.iid); else st2.sel.delete(el.dataset.iid);
    });
    updateNumSelCount();
  };
  if ($("numDelSel")) $("numDelSel").onclick = () => deleteSelectedBatchImages();
  if ($("numAddMore")) $("numAddMore").onclick = async () => {
    const st2 = numState();
    const p = await pickFolderModal("");
    if (!p) return;
    try {
      const r = await API.post(`/api/projects/${S.project.id}/batches/${st2.batch}/import`,
                               { src_dir: p.trim(), mode: "copy" });
      UI.toast(`已导入 ${r.imported} 张${r.duplicates ? `，跳过重复 ${r.duplicates} 张` : ""}`,
               "success", 3400);
      await loadBatchDetail(st2.batch);
      await loadBatches();
    } catch (e) {
      UI.toast("导入失败：" + _errMsg(e), "error", 4200);
    }
  };
  if ($("swAutoNum")) UI.bindSwitch($("swAutoNum"), st.auto_seq, async (v) => {
    numState().auto_seq = v;
    if (!S.project) return;
    // 这个开关是**项目级**的（作用于「图片」页上传的普通图片），
    // 不能走 numSaveRule —— 打开批次时那个函数会把规则写到批次上去，开关等于没保存。
    try {
      await API.patch(`/api/projects/${S.project.id}`, { numbering: { auto_seq: v } });
      S.project.numbering = Object.assign({}, S.project.numbering, { auto_seq: v });
      UI.toast(v ? "已开启：之后上传的图片会自动编号" : "已关闭上传后自动编号", "info", 2800);
    } catch (e) {
      numState().auto_seq = !v;
      $("swAutoNum").classList.toggle("on", !v);
      UI.toast("保存失败：" + _errMsg(e), "error", 3600);
    }
  });

  // 范围提示
  const hint = $("numScopeHint");
  if (hint) {
    hint.textContent = st.batch
      ? "范围 = 当前批次（会真的重命名磁盘文件）"
      : "范围 = 项目内的普通图片（只改显示名与导出名，不动磁盘文件）。批次图要在自己的批次里编号，先打开批次。";
  }

  // 数据加载
  loadBatches();
  if (st.batch) loadBatchDetail(st.batch);
  else refreshNumberingPreview();
}

function buildView(name) {
  // 原地重建（如类别页就地切换项目）时，必须先把上一轮搬进视图的面板分区还回原位：
  // 否则下面 innerHTML="" 会把 #classList 这类被搬走的节点连根销毁，
  // 下一次 openProject → renderClasses 就会拿到 null 直接抛错（第二次切换必炸）
  restoreViewNodes();
  const body = $("viewBody");
  body.innerHTML = "";
  $("viewTitle").textContent = VIEW_TITLES[name] || name;
  $("viewKicker").textContent = "AUTOLABEL / " + (VIEW_KICKERS[name] || name.toUpperCase());
  if ($("viewSub")) $("viewSub").textContent = VIEW_SUBS[name] || "";
  if (name === "images") buildImagesView(body);
  else if (name === "classes") buildClassesView(body);
  else if (name === "groups") buildGroupsView(body);
  else if (name === "snapshots") buildSnapshotsView(body);
  else if (name === "projects") buildProjectsView(body);
  else if (name === "models") buildModelsView(body);
  else if (name === "validate") buildValidateView(body);
  else if (name === "export") buildExportView(body);
  else if (name === "stats") buildStatsView(body);
  else if (name === "settings") buildSettingsView(body);
  else if (name === "numbering") buildNumberingView(body);
  body.querySelectorAll(".view-group").forEach((g) => {
    g.dataset.group = g.dataset.group || "g";
  });
  // 只有存在可折叠分组时才显示「全部展开 / 收起」
  const hasGroups = !!body.querySelector(".view-group");
  $("viewExpandAll").classList.toggle("hidden", !hasGroups);
  $("viewCollapseAll").classList.toggle("hidden", !hasGroups);
}

function openView(name, push = true) {
  if (!S._softSelfCall) S._lastUserAct = Date.now();   // 用户真的自己点了导航
  if (isSlimUI() && !S.layoutLegacy && SLIM_HIDDEN_VIEWS.has(name)) name = "canvas";
  if (!VIEW_TITLES[name]) name = "canvas";
  if (S.layoutLegacy) name = "canvas";
  S.view = name;
  document.querySelectorAll("#sideNav .nav-item[data-view]").forEach((b) => {
    const on = b.dataset.view === name;
    b.classList.toggle("on", on);
    if (on) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  });
  const primary = [...document.querySelectorAll("#sideNav .nav-item[data-view].nav-primary")]
    .map((b) => b.dataset.view);
  $("navMore").classList.toggle("on", !primary.includes(name));
  if (name === "canvas") {
    restoreViewNodes();
    $("viewHost").classList.add("hidden");
    _showCanvasPanels();
    if (S.editor) S.editor._resize();
  } else {
    restoreViewNodes();
    _hideCanvasPanels();
    $("viewHost").classList.remove("hidden");
    buildView(name);
    $("viewHost").scrollTop = 0;
  }
  document.body.classList.toggle("view-open", name !== "canvas");
  document.body.dataset.view = name;
  // hash 必须始终与当前视图一致：内部跳转（push=false）用 replaceState，
  // 否则会出现「视图是画布、hash 还是 #/classes」，此时刷新会莫名跳回上一页
  const want = "#/" + name;
  if (location.hash !== want) {
    if (push) location.hash = want;
    else {
      try { history.replaceState(null, "", want); } catch (e) { /* file:// 下可能受限 */ }
    }
  }
}

function applyLayoutMode() {
  const legacy = localStorage.getItem("al-layout") === "legacy";
  S.layoutLegacy = legacy;
  document.body.classList.toggle("legacy-layout", legacy);
  // 「旧版三栏布局」= 完整功能：同时摘掉 slim-ui（否则 app.css 里
  // `body.slim-ui … {display:none !important}` 会把主题/快照/嵌入/交叉质检等
  // 十几个入口继续藏住，开关看着有用实际救不回来）
  document.body.classList.toggle("slim-ui", isSlimUI() && !legacy);
  // data-slim 是 theme-boot 在首帧前打的第二套精简开关（CSS [data-slim="1"] 还有
  // 一批 display:none 规则）。旧版布局下必须一并清掉，否则 al-slim=1 的用户切旧版
  // 后部分精简 CSS 仍然生效（审计 drive legacy 段实测：#fltUnc 被残留属性藏住）。
  document.documentElement.setAttribute("data-slim", (!legacy && isSlimUI()) ? "1" : "0");
  if (legacy) _slimRestoreOptions();
  else _slimHideOptions();
  $("sideNav").classList.toggle("hidden", legacy);
  const stash = $("stash");
  if (legacy) {
    restoreViewNodes();
    // 旧版：右栏四组内容全部平铺；stash 里的两张大卡放回标注页
    const annotate = document.querySelector('#panelRight .tab-body[data-tab="annotate"]');
    ["sam", "predict"].forEach((k) => {
      const c = document.querySelector(`[data-stash="${k}"]`);
      if (c && annotate) annotate.appendChild(c);
    });
    document.querySelectorAll("#panelRight .tab-body").forEach((b) => b.classList.add("on"));
    $("viewHost").classList.add("hidden");
    _showCanvasPanels();
    if (S.editor) S.editor._resize();
    return;
  }
  ["sam", "predict"].forEach((k) => {
    const c = document.querySelector(`[data-stash="${k}"]`);
    if (c && stash && c.parentElement !== stash) stash.appendChild(c);
  });
  document.querySelectorAll("#panelRight .tab-body").forEach((b) => {
    b.classList.toggle("on", b.dataset.tab === "annotate");
  });
  const h = (location.hash || "").replace(/^#\//, "");
  // 布局切换后按当前 hash 重开视图：这是程序行为，不是用户操作
  withSoftSelfCall(() => openView(VIEW_TITLES[h] ? h : "canvas", false));
}

/* 右侧属性面板：每张卡片标题可折叠（当前标注 / 可视图层 / 画布工具…），状态持久化 */
function bindRightCardCollapse() {
  document.querySelectorAll("#panelRight .card > h4").forEach((h) => {
    const card = h.parentElement;
    const title = h.textContent.trim().replace(/\s+/g, " ");
    const key = "al-card:" + title;
    const collapsed = localStorage.getItem(key) === "0";
    card.classList.toggle("collapsed", collapsed);
    h.classList.add("card-toggle");
    h.setAttribute("role", "button");
    h.tabIndex = 0;
    h.setAttribute("aria-expanded", String(!collapsed));
    const toggle = (e) => {
      if (e) e.preventDefault();
      const now = card.classList.toggle("collapsed");
      h.setAttribute("aria-expanded", String(!now));
      localStorage.setItem(key, now ? "0" : "1");
    };
    h.onclick = toggle;
    h.onkeydown = (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); }
    };
  });
}

function bindViews() {
  document.querySelectorAll("#sideNav .nav-item[data-view]").forEach((b) => {
    b.onclick = () => { closeMenuSheet(false); openView(b.dataset.view); };
  });
  $("navToggle").onclick = () => {
    const on = !$("sideNav").classList.contains("expanded");
    applyNavState(on);
    localStorage.setItem("al-nav-expanded", on ? "1" : "0");
  };
  // 桌面默认展开（新导航有分组标题，收起只剩图标反而不好找）
  const savedNav = localStorage.getItem("al-nav-expanded");
  applyNavState(savedNav === "1" || (savedNav === null && window.innerWidth >= 1200));
  // 折叠分组（快捷 / 高级与帮助）：点开即用，收起时不占纵向空间
  document.querySelectorAll("#sideNav .nav-fold").forEach((fold) => {
    const head = fold.querySelector(".nav-fold-head");
    const savedFold = localStorage.getItem("al-fold:" + fold.id) === "1";
    fold.dataset.open = savedFold ? "1" : "0";
    if (!head) return;
    head.setAttribute("aria-expanded", String(savedFold));
    head.onclick = () => {
      const now = fold.dataset.open !== "1";
      // 互斥：同时展开两组会把导航撑过一屏，用一次开一组
      if (now) {
        document.querySelectorAll("#sideNav .nav-fold").forEach((other) => {
          if (other === fold) return;
          other.dataset.open = "0";
          localStorage.setItem("al-fold:" + other.id, "0");
          const oh = other.querySelector(".nav-fold-head");
          if (oh) oh.setAttribute("aria-expanded", "false");
        });
      }
      fold.dataset.open = now ? "1" : "0";
      head.setAttribute("aria-expanded", String(now));
      localStorage.setItem("al-fold:" + fold.id, now ? "1" : "0");
      if (now) {
        const first = fold.querySelector(".nav-item");
        if (first && first.scrollIntoView) first.scrollIntoView({ block: "nearest" });
      }
    };
  });
  // 高级入口：全部复用已有视图与动作，不新增后端路由
  document.querySelectorAll("#sideNav .nav-item[data-adv]").forEach((b) => {
    b.onclick = () => {
      const act = b.dataset.adv;
      if (act === "tunnel") { showTunnelModal(); return; }
      if (act === "shortcuts") { openShortcuts(); return; }
      if (S.layoutLegacy) { UI.toast("旧版布局下请在左栏直接操作", "warn"); return; }
      if (act === "active") { openView("stats"); return; }
      if (act === "import") { openView("images"); return; }
      if (act === "dataloc") { openView("settings"); return; }
      if (act === "weights") { openView("models"); }
    };
  });
  if ($("navMore")) $("navMore").onclick = () => {
    if ($("moreSheet").classList.contains("hidden")) openMenuSheet();
    else closeMenuSheet();
  };
  $("moreClose").onclick = () => closeMenuSheet();
  $("moreSheet").onclick = (e) => { if (e.target === $("moreSheet")) closeMenuSheet(); };
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("moreSheet").classList.contains("hidden")) closeMenuSheet();
  });
  $("viewBack").onclick = () => openView("canvas");
  $("viewExpandAll").onclick = () => {
    document.querySelectorAll("#viewBody .view-group").forEach((g) => {
      g.dataset.open = "1";
      const h = g.querySelector(".view-group-head");
      if (h) h.setAttribute("aria-expanded", "true");
      localStorage.setItem(`al-collapse:${S.view}:${g.dataset.group}`, "1");
    });
  };
  $("viewCollapseAll").onclick = () => {
    document.querySelectorAll("#viewBody .view-group").forEach((g) => {
      g.dataset.open = "0";
      const h = g.querySelector(".view-group-head");
      if (h) h.setAttribute("aria-expanded", "false");
      localStorage.setItem(`al-collapse:${S.view}:${g.dataset.group}`, "0");
    });
  };
  window.addEventListener("hashchange", () => {
    if (S.layoutLegacy) return;
    const h = (location.hash || "").replace(/^#\//, "");
    const m = h.match(/^projects\/([A-Za-z0-9_-]{1,64})$/);
    if (m) {
      openProject(m[1]).then(() => openView("projects", false))
        .catch((e) => UI.toast("深链接项目打不开：" + (e.message || e), "error", 5000));
      return;
    }
    if (VIEW_TITLES[h] && h !== S.view) openView(h, false);
  });
}

/* 手机端「更多」抽屉：把侧栏所有一级入口克隆进来（图标沿用同一套 SVG） */
function openMenuSheet() {
  const list = $("menuList");
  list.innerHTML = "";
  document.querySelectorAll("#sideNav .nav-item[data-view]").forEach((b) => {
    const c = b.cloneNode(true);
    c.classList.toggle("on", b.dataset.view === S.view);
    c.onclick = () => { closeMenuSheet(false); openView(b.dataset.view); };
    list.appendChild(c);
  });
  $("moreSheet").classList.remove("hidden");
  const first = list.querySelector("button");
  if (first) first.focus();
}
function closeMenuSheet(restoreFocus = true) {
  if (!closeMenuSheet.el) closeMenuSheet.el = $("navMore");
  $("moreSheet").classList.add("hidden");
  if (restoreFocus && closeMenuSheet.el) closeMenuSheet.el.focus();
}

/* ---------- 隧道信息 ---------- */
async function loadTunnelInfo() {
  try {
    const b = $("tunnelBadge");
    if (!b) return;   // 顶栏徽标已移除：不再轮询隧道状态
    const t = await API.get("/api/tunnel");
    if (t.enabled === false) {
      b.textContent = "隧道已禁用（调试模式）";
      b.style.color = "var(--text-3)";
      return;   // 调试模式下不轮询
    }
    if (t.status === "running" && t.url) {
      b.textContent = "公网已就绪";
      b.style.color = "var(--success)";
      b.onclick = showTunnelModal;   // 仅手动点击徽标才弹二维码，不再每次打开自动弹出
    } else if (t.status === "error") {
      b.textContent = "隧道不可用";
      b.style.color = "var(--danger)";
      b.title = t.error;
    } else {
      b.textContent = "隧道启动中…";
      b.style.color = "var(--text-3)";
      setTimeout(loadTunnelInfo, 3000);
    }
  } catch (e) {
    // 状态读不到时给出明确"未知"，别让徽标停留在上一轮的旧文案（审计 #10）
    b.textContent = "隧道状态未知";
    b.style.color = "var(--text-3)";
    b.title = "读取隧道状态失败：" + (e && e.message || "未知错误");
    console.warn("[tunnel] 状态读取失败", e);
  }
}
async function showTunnelModal() {
  try {
    const t = await API.get("/api/tunnel");
    if (!t.url) return;
    S.firstTunnelShown = true;
    $("tunnelUrl").textContent = t.url;
    $("tunnelQr").src = "/api/tunnel/qr";
    $("tunnelModal").classList.remove("hidden");
    $("tunnelOk").onclick = () => $("tunnelModal").classList.add("hidden");
  } catch (e) { console.warn("[tunnel] 首启弹窗读取失败", e); }
}

/* 隧道地址一键复制（绑一次, 弹窗每次显示/按钮均可发地址变化均读 tunnelUrl 当前文本） */
$("btnCopyTunnelUrl") && ($("btnCopyTunnelUrl").onclick = () => {
  const u = ($("tunnelUrl").textContent || "").trim();
  if (!u) return UI.toast("隧道地址还没就绪", "warn", 2400);
  copyTextToClipboard(u);
});

/* ---------- 项目 ---------- */
async function loadProjects() {
  const r = await API.get("/api/projects");
  const sel = $("projectSelect");
  sel.innerHTML = r.projects.map((p) => `<option value="${p.id}">${UI.esc(p.name)}（${p.image_count}）</option>`).join("");
  const last = localStorage.getItem("al-last-project");
  const target = r.projects.find((p) => p.id === last) || r.projects[0];
  if (target) { sel.value = target.id; await openProject(target.id); }
  else renderEmpty();
}
$("projectSelect") && ($("projectSelect").onchange = (e) => openProject(e.target.value));

/* 删除项目：磁盘目录会被真删（图片/标注/快照全没），仅弹一次确认框，无需再输入项目名 */
async function deleteProject(pid, name) {
  if (!pid) return;
  const ok = await UI.confirm({
    title: "删除项目",
    danger: true,
    okText: "永久删除",
    cancelText: "取消",
    text: `将永久删除项目「${name}」及其全部图片、标注、分组、标签与快照。\n`
        + `文件会直接从磁盘移除，不进回收站，无法恢复。\n`
        + `如果只是想清理列表，建议先「导出」备份一份。`,
  });
  if (!ok) return;
  try {
    await API.del(`/api/projects/${pid}?confirm=1`);
  } catch (e) {
    const busy = e.code === "project_busy";
    UI.toast(busy ? "该项目有任务进行中，先等它跑完或取消后再删"
                  : (e.message + (e.hint ? "：" + e.hint : "")), "error", 6000);
    return;
  }
  UI.toast(`项目「${name}」已删除`, "success");
  if (S.project && S.project.id === pid) { S.project = null; S.curImage = null; }
  await loadProjects();                     // 自动切到剩余的第一个项目；没有则进空态
  if (S.view === "projects") buildView("projects");
}

$("btnNewProject") && ($("btnNewProject").onclick = async () => {
  const name = await UI.prompt({ title: "新建项目", placeholder: "项目名称", required: true });
  if (!name) return;
  const r = await API.post("/api/projects", { name });
  UI.toast(`项目「${name}」已创建`, "success");
  await loadProjects();
  $("projectSelect").value = r.project.id;
  await openProject(r.project.id);
  // MS-用户需求：新项目可直接从收纳盒带一套类别进来（注意这是标注类别 classes，
  // 不是图片样本标签 tags——旧文案混用两者，还承诺了不存在的「切项目自动套用」）
  try {
    const ps = (await API.get("/api/class-presets")).presets || [];
    if (ps.length) {
      const pick = await pickOne(`给「${r.project.name}」从收纳盒带一套类别进来？`,
        [["__skip__", "先不要，我自己建"], ...ps.map((x) => [x.name, `${x.name}（${x.classes.length} 类）`])]);
      if (pick && pick !== "__skip__") {
        const preset = ps.find((x) => x.name === pick);
        const res = await API.post(`/api/projects/${r.project.id}/classes/import`,
          { text: preset.classes.map((c) => c.name).join("\n") });
        S.classes = res.classes;
        renderClasses(); S.editor.setClasses(S.classes);
        UI.toast(`已带上「${pick}」的 ${res.added} 个类别`, "success", 4200);
      }
    }
  } catch (e) {
    // 旧实现空 catch：收纳盒读取/导入失败用户完全不知道
    UI.toast("收纳盒类别载入失败（不影响新项目使用）：" + _errMsg(e), "warn", 4200);
  }
});

async function openProject(pid) {
  const seq = ++S._projSeq;   // 项目打开序号：旧响应迟到不覆盖新项目
  await flushSave();
  localStorage.setItem("al-last-project", pid);
  let r;
  try {
    r = await API.get("/api/projects/" + pid);
  } catch (e) {
    // 旧实现无兜底：项目详情请求失败后界面停在旧项目状态、无任何提示（审计 #8）
    if (seq !== S._projSeq) return;
    UI.toast("打开项目失败：" + _errMsg(e), "error", 4000);
    return;
  }
  if (seq !== S._projSeq) return;   // 已被更新的项目切换取代
  S.project = r.project;
  S.num = null;                 // 编号页参数按项目重读
  S.batchesList = [];           // 上传目标文件夹的候选按项目重读
  S.classes = r.project.classes || [];
  S.selected.clear();
  S.curImage = null;
  S.openGroup = null;   // 换项目回到文件夹列表
  refreshFilters();
  openSection("images");
  await loadImages();
  renderClasses();
  renderGroupChips();
  loadUploadBatches();
  renderTagChips();
  renderSnapshots();
  renderExportHistory();
  loadClassStats();
  loadActiveLearning();
  loadOpenVocab();
  S.editor.setClasses(S.classes);
  S.editor.setProject(S.project.id);
  const nbMode = (r.project.numbering && r.project.numbering.mode) || "per_image";
  S.editor.setConfig({ mode: nbMode });
  $("numberingMode").value = nbMode;
  // 项目类别变了，模型类别映射的下拉必须跟着重建 ——
  // 否则新加的类别在映射里选不到，用户会以为"项目里只有这几个类别"
  // 切项目后模型类别缺口要按新项目重算（旧项目的缺口不能留在界面上）
  if (S.yoloNames && S.yoloNames.length) reportMissingModelClasses(S.yoloNames);
  else if ($("yoloWeights") && $("yoloWeights").value) loadYoloNames();
  // 导出硬开关以服务端为准回读，避免界面显示与后端实际阻断状态不一致
  const blockOn = (r.project.validate_cfg && r.project.validate_cfg.block_export_on_errors !== false);
  const sw = $("swBlockExport");
  if (sw) sw.classList.toggle("on", blockOn);
  $("projectState").textContent = `${r.project.image_total} 张`;
  // 顶栏选择器必须跟当前打开的项目一致：从项目列表行/删除重建等入口切项目时，
  // 选择器会停在旧项目上，之后的项目页卡片就会看起来"对不上"（审核 BUG-001 的一半）
  const sel = $("projectSelect");
  if (sel && sel.value !== pid && [...sel.options].some((o) => o.value === pid)) sel.value = pid;
  // 正开着项目视图时同步重建：当前项目卡片与「删除项目」按钮才能指向刚打开的项目
  // （另一半：视图若已打开而状态变了，旧快照会一直留在屏幕上）
  if (S.view === "projects" || S.view === "numbering") buildView(S.view);
}

function renderEmpty() {
  S.project = null;
  $("imgList").innerHTML = `<div class="empty">还没有项目<br><span class="muted">直接拖入图片会自动创建一个「默认项目」，或点击右上角「新建」手动创建</span></div>`;
}

/* ---------- 图片列表 / 筛选 ---------- */
function refreshFilters() {
  const g = $("fltGroup");
  g.innerHTML = `<option value="">全部分组</option>` + (S.project.groups || [])
    .map((x) => `<option value="${x.id}">${UI.esc(x.name)}</option>`).join("");
  const t = $("fltTag");
  t.innerHTML = `<option value="">全部标签</option>` + (S.project.tags || [])
    .map((x) => `<option value="${x.id}">${UI.esc(x.name)}</option>`).join("");
}
["fltGroup", "fltStatus", "fltTag", "fltArchived", "fltSort", "fltUnc"].forEach((id) => {
  $(id).onchange = () => loadImages();
});
// 筛选栏「✎ 重命名分组」：重命名 fltGroup 当前选中的分组（未选则提示先选）
$("btnRenameGroup") && ($("btnRenameGroup").onclick = () => {
  const gid = $("fltGroup").value;
  if (!gid) return UI.toast("先在「按分组筛选」下拉里选中一个分组，再点重命名", "info", 2800);
  renameGroupById(gid);
});
// 文件名搜索（MS04）：输入停顿 300ms 自动触发；不走 onchange（需失焦才触发，体验差且会双重加载）
$("fltName").addEventListener("input", (() => {
  let t = null;
  return () => { clearTimeout(t); t = setTimeout(loadImages, 300); };
})());

async function loadImages() {
  if (!S.project) return;
  const pid = S.project.id;   // 固定本次目标项目：期间切项目不会把列表写错
  // 骨架屏加载态（与真实条目同尺寸，静态占位非旋转）
  $("imgList").innerHTML = Array.from({ length: 5 }, () => `
    <div class="img-skeleton" aria-hidden="true">
      <div class="sk-thumb skeleton"></div>
      <div class="sk-lines"><div class="sk-line skeleton"></div><div class="sk-line short skeleton"></div></div>
    </div>`).join("");
  const q = new URLSearchParams();
  ["fltGroup:group", "fltStatus:status", "fltTag:tag", "fltArchived:archived",
   "fltSort:sort", "fltUnc:uncertainty", "fltName:q"].forEach((pair) => {
    const [id, key] = pair.split(":");
    if ($(id).value) q.set(key, $(id).value);
  });
  try {
    const r = await API.get(`/api/projects/${pid}/images?` + q);
    if (!S.project || S.project.id !== pid) return;   // 已切到别的项目，丢弃过期列表
    S.images = r.images;
    S.images.forEach((im) => { im.tags = im.tags || []; });
    // P0-2：选择集只保留仍出现在当前结果里的图。切筛选/分组/搜索后列表全变了，
    // 旧选择若不清，底部仍显示「已选 N」，此时点「删除选中」删掉的是看不见的旧选择。
    // （切项目在 switchProject 里有 S.selected.clear()，这里补筛选场景。）
    const alive = new Set(S.images.map((im) => im.id));
    for (const id of [...S.selected]) if (!alive.has(id)) S.selected.delete(id);
    updateSelCount();
    // 记住当前筛选值：分组/标签 chip 的高亮靠它，否则改下拉后 chip 状态会过期
    S.filters = {
      group: $("fltGroup").value, status: $("fltStatus").value, tag: $("fltTag").value,
      archived: $("fltArchived").value, sort: $("fltSort").value,
      unc: $("fltUnc") ? $("fltUnc").value : "",
    };
    S.imgRenderLimit = 100;   // 分批渲染：首屏 100 条，「加载更多」递增
    $("imgCount").textContent = r.total;
    renderImageList();
    renderGroupChips();
    renderTagChips();
  } catch (e) {
    // 旧实现无兜底：请求失败后骨架屏永远转圈，用户分不清「加载中」还是「挂了」（审计 #8）
    if (!S.project || S.project.id !== pid) return;
    $("imgCount").textContent = "—";
    $("imgList").innerHTML = `
      <div class="card view-nohead" style="padding:22px;text-align:center">
        <p style="margin:0 0 10px">图片列表加载失败：${UI.esc(_errMsg(e))}</p>
        <button class="btn primary" data-retry-images>重试</button>
      </div>`;
    $("imgList").querySelector("[data-retry-images]").onclick = () => loadImages();
  }
}

function renderImageList() {
  // 缩略图加载失败兜底：error 事件不冒泡，用捕获委托绑在列表容器上绑一次。
  // 原先写在 <img onerror="..."> 内联属性里，CSP script-src 'self' 会拦内联处理器。
  const listEl = $("imgList");
  if (listEl && !listEl.dataset.errBound) {
    listEl.dataset.errBound = "1";
    listEl.addEventListener("error", (e) => {
      const img = e.target;
      if (!img || img.tagName !== "IMG" || img.dataset.fellBack) return;
      img.dataset.fellBack = "1";
      img.classList.add("thumb-fallback");
      const m = (img.getAttribute("src") || "").match(/\/images\/([0-9a-f]+)\/thumb/);
      if (m && S.project) img.src = `/api/projects/${S.project.id}/images/${m[1]}/file`;
    }, true);
  }
  const statusName = { none: "未标注", yolo: "预标注", api: "API", manual: "人工", reviewed: "已复核" };
  const hasFilter = ["fltGroup", "fltStatus", "fltTag", "fltArchived", "fltUnc", "fltName"].some((id) => $(id) && $(id).value);
  // MS-用户需求（固定规则）：导入的图片按来源文件夹合并成"文件夹"节点，
  // 默认收起，点组头才散开成缩略图网格。少量图（≤12 张）默认直接展开。
  const cardHtml = (im, inGroup) => `
    <div class="img-item ${S.curImage && S.curImage.id === im.id ? "active" : ""}" data-iid="${im.id}">
      <button class="img-hit" data-open aria-label="打开 ${UI.esc(im.orig_name)}"></button>
      <button class="img-del" data-img-del="${im.id}" title="删除这张图片（移入隔离区，可恢复）" aria-label="删除 ${UI.esc(im.orig_name)}">✕</button>
      <img loading="lazy" src="/api/projects/${S.project.id}/images/${im.id}/thumb" alt="${UI.esc(im.orig_name)} 缩略图">
      <div class="meta">
        <div class="name">${UI.esc(inGroup ? String(im.orig_name).split("/").pop() : im.orig_name)}</div>
        <div class="sub">
          ${uncBadge(im)}
          <span class="badge st-${im.archived ? "archived" : im.status}">${im.archived ? "已归档" : statusName[im.status] || im.status}</span>
          <span class="muted num">${im.width}×${im.height}</span>
          ${inGroup ? "" : `<button class="btn ghost sm" data-sim="${im.id}" title="找相似图片（CLIP 语义检索）"
                  style="padding:1px 7px;font-size:11px;margin-left:2px">相似</button>
          <button class="btn ghost sm" data-grp="${im.id}" title="移动到分组（档案）"
                  style="padding:1px 7px;font-size:11px;margin-left:2px">📁 ${im.group_id !== "default" ? UI.esc(groupName(im.group_id)) : "分组"}</button>`}
          ${(im.tags || []).slice(0, 2).map((t) => {
            const tt = tagById(t);
            return `<span class="badge">${tt ? `<span class="dot" style="background:${UI.esc(tt.color || "#94a3b8")}"></span>${UI.esc(tt.name)}` : "已删标签"}</span>`;
          }).join("")}
        </div>
      </div>
      <input type="checkbox" class="img-check" data-iid="${im.id}" ${S.selected.has(im.id) ? "checked" : ""} aria-label="勾选 ${UI.esc(im.orig_name)}">
    </div>`;
  const groupIds = [...new Set(S.images.map((im) => im.group_id))];
  const grouped = S.images.length > 0 && localStorage.getItem("al-grouped") !== "0";
  const gname = (g) => (g === "default" ? "未分组" : (groupName(g) || g));
  let html = "";
  if (!S.images.length) {
    html = hasFilter
      ? `<div class="empty">没有符合条件的图片<br><button class="btn sm" id="btnClearFilter" style="margin-top:8px">清除筛选</button></div>`
      : `<div class="empty">还没有图片<br><span class="muted">用上方上传区拖入或点击上传</span></div>`;
  } else if (grouped) {
    // 两级导航：文件夹列表（全部收起）↔ 打开的文件夹（含返回按钮）
    if (S.openGroup && !groupIds.includes(S.openGroup)) S.openGroup = null;
    if (S.openGroup) {
      const imgs = S.images.filter((im) => im.group_id === S.openGroup);
      // 用户要的第二种展开图示：缩略图网格（点图打开画布，右上角勾选可批量）
      html = `<div class="row wrap" style="align-items:center;gap:10px;margin-bottom:10px">
          <button class="btn sm" id="btnGroupBack">← 返回文件夹</button>
          <b style="font-family:var(--font-title);font-size:15px">📁 ${UI.esc(gname(S.openGroup))}</b>
          <span class="muted">${imgs.length} 张 · 按导入时间升序</span>
          <span class="spacer"></span>
          <button class="btn sm ghost" data-gdel="${S.openGroup}">删除本组图片</button>
        </div>
        <div class="thumb-grid">
          ${imgs.map((im) => `
            <div class="thumb-cell" data-iid="${im.id}" title="点击打开到画布标注">
              <img loading="lazy" src="/api/projects/${S.project.id}/images/${im.id}/thumb" alt="${UI.esc(im.orig_name)}">
              ${(im.tags || []).length ? `<div class="thumb-tags">${im.tags.slice(0, 3).map((tid) => {
                const t = tagById(tid);
                return `<span class="t-dot" title="${t ? UI.esc(t.name) : "已删标签"}" style="background:${t ? UI.esc(t.color || "#94a3b8") : "#94a3b8"}"></span>`;
              }).join("")}${im.tags.length > 3 ? `<span class="t-more num">+${im.tags.length - 3}</span>` : ""}</div>` : ""}
              <div class="t-name" title="${UI.esc(im.orig_name)}">${UI.esc(String(im.orig_name).split("/").pop())}</div>
              <input type="checkbox" class="img-check" data-iid="${im.id}" ${S.selected.has(im.id) ? "checked" : ""} aria-label="勾选 ${UI.esc(im.orig_name)}">
            </div>`).join("")}
        </div>`;
    } else {
      const order = [...groupIds].sort((a, b) => gname(a).localeCompare(gname(b), "zh"));
      const total = S.images.length;
      html = `<div class="row" style="align-items:center;gap:10px;margin-bottom:12px">
          <span class="muted">共 ${order.length} 个文件夹 · ${total} 张图片 · 按名称升序</span>
        </div>
        <div class="dir-list">
        ${order.map((g) => {
            const imgs = S.images.filter((im) => im.group_id === g);
            return `<div class="dir-row" data-gopen="${g}" role="button" tabindex="0"
                      title="打开「${UI.esc(gname(g))}」（${imgs.length} 张）">
              <span class="dir-ico">📁</span>
              <span class="dir-name">${UI.esc(gname(g))}</span>
              <span class="dir-count">${imgs.length} 张</span>
              <span class="dir-arrow">›</span>
            </div>`;
          }).join("")
        }</div>`;
    }
  } else {
    const shown = S.images.slice(0, S.imgRenderLimit || 100);
    html = shown.map((im) => cardHtml(im, false)).join("")
      + (S.images.length > shown.length
        ? `<button class="btn sm ghost" id="btnLoadMore" style="width:100%;margin-top:4px">加载更多（已显示 ${shown.length} / ${S.images.length}）</button>`
        : "")
      + `<button class="btn sm ghost" id="btnGroupedToggle" style="width:100%;margin-top:4px">按文件夹折叠显示</button>`;
  }
  $("imgList").innerHTML = html;
  $("imgList").querySelectorAll(".img-hit").forEach((el) => {
    el.onclick = () => {
      if (S._rbMoved) return;   // 框选拖拽刚结束，不当作点击打开
      openImage(el.closest(".img-item").dataset.iid);
    };
  });
  $("imgList").querySelectorAll("[data-img-del]").forEach((el) => {
    el.onclick = (e) => { e.stopPropagation(); deleteImage(el.dataset.imgDel); };
  });
  $("imgList").querySelectorAll("[data-sim]").forEach((el) => {
    el.onclick = (e) => { e.stopPropagation(); openSimSearch(el.dataset.sim); };
  });
  $("imgList").querySelectorAll("[data-grp]").forEach((el) => {
    el.onclick = async (e) => {
      e.stopPropagation();
      const iid = el.dataset.grp;
      const cur = (S.images.find((i) => i.id === iid) || {}).group_id;
      const opts = (S.project.groups || []).map((g) => [g.id, g.id === "default" ? "未分组" : g.name]);
      const gid = await pickOne("移动到分组（档案）：", opts);
      if (!gid || gid === cur) return;
      try {
        await API.post(`/api/projects/${S.project.id}/images/batch`, { ids: [iid], action: "move_group", group_id: gid });
        UI.toast("已移动", "success");
      } catch (err) {
        UI.toast(err.hint || err.message || "移动失败", "error");
      }
      await loadImages();
    };
  });
  $("imgList").querySelectorAll(".img-check").forEach((el) => {
    el.onclick = (e) => {
      e.stopPropagation();
      el.checked ? S.selected.add(el.dataset.iid) : S.selected.delete(el.dataset.iid);
      updateSelCount();
    };
  });
  const more = $("btnLoadMore");
  if (more) more.onclick = () => { S.imgRenderLimit += 100; renderImageList(); };
  // 分组折叠视图的交互（MS-用户需求）
  const gt = $("btnGroupedToggle");
  if (gt) gt.onclick = () => { localStorage.setItem("al-grouped", "1"); renderImageList(); };
  const ft = $("btnFlatToggle");
  if (ft) ft.onclick = () => { localStorage.setItem("al-grouped", "0"); renderImageList(); };
  $("imgList").querySelectorAll("[data-gopen]").forEach((el) => {
    el.onclick = () => { S.openGroup = el.dataset.gopen; renderImageList(); };
    el.onkeydown = (e) => {   // role=button 的键盘激活（此前回车/空格无效）
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); el.click(); }
    };
  });
  const back = $("btnGroupBack");
  if (back) back.onclick = () => { S.openGroup = null; renderImageList(); };
  $("imgList").querySelectorAll(".thumb-cell").forEach((el) => {
    el.onclick = (e) => {
      if (e.target.classList.contains("img-check")) return;   // 勾选不触发打开
      if (S._rbMoved) return;   // 框选拖拽刚结束，不当作点击打开
      openImage(el.dataset.iid);
    };
  });
  $("imgList").querySelectorAll("[data-gdel]").forEach((el) => {
    el.onclick = async (e) => {
      e.stopPropagation();
      const g = el.dataset.gdel;
      const ids = S.images.filter((im) => im.group_id === g).map((im) => im.id);
      const ok = await UI.confirm({
        title: `删除「${gname(g)}」整组图片`,
        text: `共 ${ids.length} 张，将移入待恢复区（可恢复）。`,
        okText: "删除",
      });
      if (!ok) return;
      try {
        const r = await API.post(`/api/projects/${S.project.id}/images/batch`,
          { ids, action: "delete", confirm: true });
        UI.toast("正在后台删除…", "info", 1600);
        API.pollTask(r.task_id, (t) => {
          if (t.status === "done") {
            UI.toast(`已删除 ${(t.result || {}).count || 0} 张（文件在待恢复区）`, "success");
            loadImages();
          } else if (t.status === "error" || t.status === "cancelled") {
            UI.toast((t.errors && t.errors[0]) || "删除未完成", "error");
            loadImages();
          }
        });
      } catch (err) { UI.toast(_errMsg(err), "error"); }
    };
  });
  // 滚动到底自动加载下一批（IntersectionObserver），避免手动点「加载更多」
  _setupAutoLoadMore();
  const clear = $("btnClearFilter");
  if (clear) clear.onclick = () => {
    ["fltGroup", "fltStatus", "fltTag", "fltArchived", "fltSort", "fltUnc", "fltName"].forEach((id) => { $(id).value = ""; });
    loadImages();
  };
  updateSelCount();
}
function uncBadge(im) {
  const v = im.uncertainty;
  if (v == null || v === "") return `<span class="unc-badge none" title="尚未评估（可用「分析 → 扫描优先级」计算）">未评估</span>`;
  const s = Number(v);
  return `<span class="unc-badge ${s >= 0.7 ? "high" : ""}" title="不确定度 ${s.toFixed(3)}（越高越该优先标注）">U ${s.toFixed(2)}</span>`;
}
function groupName(gid) { return (S.project.groups || []).find(g => g.id === gid)?.name || gid; }
function tagName(tid) { return (S.project.tags || []).find(t => t.id === tid)?.name || tid; }
function updateSelCount() {
  $("selCount").textContent = S.selected.size ? `已选 ${S.selected.size}` : "";
  const delBtn = $("btnDelSelected");
  if (delBtn) {
    delBtn.style.display = S.selected.size ? "" : "none";
    if (S.selected.size) delBtn.textContent = `删除选中（${S.selected.size}）`;
  }
}
/* 滚动到底自动加载下一批图片：监听「加载更多」按钮进入视口即追加渲染，
   避免图片多时手动点击；按钮仍保留作为兜底。 */
let _loadMoreObserver = null;
function _setupAutoLoadMore() {
  if (_loadMoreObserver) { _loadMoreObserver.disconnect(); _loadMoreObserver = null; }
  const more = $("btnLoadMore");
  if (!more || !("IntersectionObserver" in window)) return;
  _loadMoreObserver = new IntersectionObserver((entries) => {
    if (entries.some((e) => e.isIntersecting)) {
      S.imgRenderLimit += 100;
      renderImageList();
    }
  }, { rootMargin: "200px" });
  _loadMoreObserver.observe(more);
}

/* ---------- 上传（分批 4 张 + 失败重试） ---------- */
function collectDroppedFiles(dt) {
  // 拖拽收集：优先走 items（能识别文件夹递归取文件），拿不到 Entry 时回退 files。
  // 从资源管理器/相册拖入单张图片时，部分来源的 dataTransfer.files 为空，必须靠 getAsFile 兜底。
  const files = [];
  const items = dt && dt.items ? Array.from(dt.items) : [];
  if (items.length) {
    let hasEntry = false;
    const entries = [];
    for (const it of items) {
      const entry = it.webkitGetAsEntry ? it.webkitGetAsEntry() : null;
      if (entry) { hasEntry = true; entries.push(entry); }
      else { const f = it.getAsFile && it.getAsFile(); if (f) files.push(f); }
    }
    if (hasEntry) {
      return new Promise((resolve) => {
        let rest = entries.length;
        if (!rest) return resolve(files);
        const done = () => { if (--rest === 0) resolve(files); };
        const walk = (entry) => {
          if (entry.isFile) { entry.file((f) => { files.push(f); done(); }, done); }
          else if (entry.isDirectory) {
            const reader = entry.createReader();
            const batch = () => reader.readEntries((ents) => {
              if (!ents.length) return done();
              rest += ents.length;
              ents.forEach(walk);
              batch();   // readEntries 分批返回，需继续读直到空
            }, done);
            batch();
          } else done();
        };
        entries.forEach(walk);
      });
    }
  }
  return Promise.resolve(Array.from(dt && dt.files ? dt.files : []));
}

function bindUpload() {
  const dz = $("dropzone"), fi = $("fileInput"), fo = $("folderInput");
  dz.onclick = () => fi.click();
  // button 语义：Enter 与 Space 都应触发（此前 Space 无响应）
  dz.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fi.click(); } };
  if ($("btnBrowseFiles")) $("btnBrowseFiles").onclick = (e) => { e.stopPropagation(); fi.click(); };
  if ($("btnBrowseFolder") && fo) $("btnBrowseFolder").onclick = (e) => { e.stopPropagation(); fo.click(); };
  ["dragenter", "dragover"].forEach((ev) => dz.addEventListener(ev, (e) => {
    e.preventDefault(); dz.classList.add("drag");
  }));
  ["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, (e) => {
    e.preventDefault(); dz.classList.remove("drag");
    if (ev === "drop") { dz.classList.add("pop"); setTimeout(() => dz.classList.remove("pop"), 320);
      collectDroppedFiles(e.dataTransfer).then((fs) => uploadFiles(fs)); }
  }));
  fi.onchange = () => { uploadFiles([...fi.files]); fi.value = ""; };
  if (fo) fo.onchange = () => { uploadFiles([...fo.files]); fo.value = ""; };
  setupRubberBand();
  initBackTop();   // 缺失扫描 MS10：图片列表回到顶部
}

/* 回到顶部：滚动容器可能随布局切换（分区折叠 / 移动端 / 旧版三栏），
   用捕获级 scroll 监听动态识别真正的滚动容器，超 400px 显示按钮 */
function initBackTop() {
  const btn = $("btnBackTop"), list = $("imgList");
  if (!btn || !list || list.dataset.btBound) return;
  list.dataset.btBound = "1";
  const scrollerOf = () => {
    let el = list.parentElement;
    while (el && el !== document.body) {
      const ov = getComputedStyle(el).overflowY;
      if (/(auto|scroll)/.test(ov) && el.scrollHeight > el.clientHeight + 4) return el;
      el = el.parentElement;
    }
    return list;
  };
  const sync = () => {
    // 可见性判断不能用 offsetParent（fixed 祖先下恒为 null），用实际渲染盒判断
    const visible = list.getClientRects().length > 0 && list.getBoundingClientRect().width > 0;
    if (!visible) { btn.style.display = "none"; return; }
    const cur = scrollerOf();
    btn.style.display = (cur && cur.scrollTop > 400) ? "inline-flex" : "none";
  };
  document.addEventListener("scroll", () => sync(), true);
  window.addEventListener("resize", sync);
  btn.onclick = () => { const t = scrollerOf(); t && t.scrollTo({ top: 0, behavior: "smooth" }); };
}

/* ---------- 图片列表框选（鼠标左键拖拽，框内图片自动勾选） ---------- */
function setupRubberBand() {
  const list = $("imgList");
  if (!list || list.dataset.rb) return;
  list.dataset.rb = "1";
  let sx = 0, sy = 0, active = false, moved = false, band = null, base = null;

  const itemsIn = (x1, y1, x2, y2) => {
    const r = { left: Math.min(x1, x2), top: Math.min(y1, y2), right: Math.max(x1, x2), bottom: Math.max(y1, y2) };
    // 平铺卡片(.img-item)与文件夹缩略图(.thumb-cell)两种形态都支持框选
    list.querySelectorAll(".img-item, .thumb-cell").forEach((item) => {
      const b = item.getBoundingClientRect();
      const hit = !(b.right < r.left || b.left > r.right || b.bottom < r.top || b.top > r.bottom);
      const cb = item.querySelector(".img-check");
      if (base) {
        // Ctrl/Shift 追加式框选：命中的并入按下时的勾选基线，框外的保留原勾选
        if (hit) S.selected.add(item.dataset.iid);
        else if (!base.has(item.dataset.iid)) S.selected.delete(item.dataset.iid);
      } else {
        if (hit) S.selected.add(item.dataset.iid); else S.selected.delete(item.dataset.iid);
      }
      if (cb) cb.checked = S.selected.has(item.dataset.iid);
    });
    updateSelCount();
  };

  list.addEventListener("mousedown", (e) => {
    if (e.button !== 0) return;
    // 在透明打开层(.img-hit)与空白处按下可框选；真实按钮/勾选框/下拉不抢
    if (e.target.closest(".img-del, [data-sim], [data-grp], .img-check, select, input, a, label")) return;
    // Ctrl/Shift = 追加式框选（旧实现一律覆盖式，勾好的再框一次全被清掉）
    base = (e.ctrlKey || e.metaKey || e.shiftKey) ? new Set(S.selected) : null;
    sx = e.clientX; sy = e.clientY; active = true; moved = false;
  });
  document.addEventListener("mousemove", (e) => {
    if (!active) return;
    if (!moved && Math.hypot(e.clientX - sx, e.clientY - sy) < 6) return;
    if (!moved) {
      moved = true;
      band = document.createElement("div");
      band.className = "rubber-band";
      list.appendChild(band);
    }
    const rect = list.getBoundingClientRect();
    band.style.left = (Math.min(sx, e.clientX) - rect.left) + "px";
    band.style.top = (Math.min(sy, e.clientY) - rect.top) + "px";
    band.style.width = Math.abs(e.clientX - sx) + "px";
    band.style.height = Math.abs(e.clientY - sy) + "px";
    itemsIn(sx, sy, e.clientX, e.clientY);
  });
  document.addEventListener("mouseup", () => {
    if (!active) return;
    const wasMoved = moved;
    active = false; moved = false;
    if (band) { band.remove(); band = null; }
    if (wasMoved) {   // 框选拖拽后短暂屏蔽 click，避免误打开图片
      S._rbMoved = true;
      setTimeout(() => { S._rbMoved = false; }, 60);
    }
  });
}

/* 框选后清空选中（撤销框选） */
function clearSelection() {
  S.selected.clear();
  document.querySelectorAll("#imgList .img-check").forEach((cb) => { cb.checked = false; });
  updateSelCount();
}
// 图片视图下按 Esc 清空选中（撤销框选）
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && S.view === "images" && S.selected.size) {
    clearSelection();
    UI.toast("已取消选中", "info", 1200);
  }
});
/* 上传前确保已有一个项目：没有就自动创建一个「默认项目」，让「拖一张照片就开标」零门槛 */
async function ensureProject() {
  if (S.project) return true;
  try {
    const r = await API.post("/api/projects", { name: "默认项目" });
    UI.toast("已自动创建项目「默认项目」", "info", 2500);
    await loadProjects();                 // 会自动选中并打开新建的项目（无其它项目时即它）
    if (!S.project) await openProject(r.project.id);
    return !!S.project;
  } catch (e) {
    UI.toast("创建项目失败：" + (e.message || "未知错误"), "error", 4000);
    return false;
  }
}

async function uploadFiles(files) {
  if (!(await ensureProject())) return;
  files = files.filter((f) => /\.(jpe?g|png|webp)$/i.test(f.name));
  if (!files.length) return UI.toast("没有可上传的图片（仅支持 jpg/png/webp）", "warn");
  // 不限张数：动态分包 + 并发上传，带进度条与「取消」。
  // 仅在超大批量时提示预计耗时，不阻断（旧逻辑 >500 张直接拒绝，用户被迫手工分批）
  if (files.length > 2000) {
    const ok = await UI.confirm({
      title: `即将上传 ${files.length} 张图片`,
      text: "张数较多，上传会持续较久（多路并发，进度条实时显示已传张数）。\n"
          + "过程中可点「取消」随时停止，已上传的图片会保留。",
      okText: "继续上传",
    });
    if (!ok) return;
  }
  const pid = S.project.id;   // 固定目标项目：上传期间切项目也不会把剩余批次传到别处
  const gid = ($("uploadGroup") ? $("uploadGroup").value : "") || "";
  // 目标文件夹：选了文件夹就带上 batch_id，服务端把图片原样写进该目录
  const _dest = $("uploadDest") ? $("uploadDest").value : "";
  const bid = _dest && _dest !== "__new__" ? _dest : "";
  S.uploadCancel = false;   // 每次新上传重置取消标志（MS25 上传可取消）
  $("uploadProg").style.display = "flex";
  const failed = [];
  let done = 0, added = 0, dup = 0, cancelled = false;
  // 动态分包 + 并发上传（旧的固定每批 4 张太慢）：
  // 每个请求最多 40 张、且总体积 ≤90MB（服务端/隧道 100MB 上限留余量）——
  // 小图一次带满 40 张，大图自动少装；3 路并发利用 waitress 的多线程。
  const BATCH = 40;
  const BATCH_BYTES = 90 * 1024 * 1024;
  const CONCURRENCY = 3;
  // MS-用户需求：文件夹导入时按子文件夹自动建分组（「上传到档案」选了组则以它为准）。
  // 组名 = 图片的上一级文件夹名；同名组直接复用，没有就现建。
  let groupMap = null;
  if (!gid) {
    const partsOf = (f) => (f.webkitRelativePath || "").split("/").filter(Boolean);
    const subs = new Set(files.map((f) => { const ps = partsOf(f); return ps.length >= 2 ? ps[ps.length - 2] : ""; }).filter(Boolean));
    if (subs.size) {
      try {
        const groups = await API.get(`/api/projects/${pid}/groups`).then((r) => r.groups || []);
        groupMap = {};
        for (const sub of subs) {
          const exist = groups.find((g) => g.name === sub);
          if (exist) { groupMap[sub] = exist.id; continue; }
          try {
            const r = await API.post(`/api/projects/${pid}/groups`, { name: sub });
            groupMap[sub] = r.group.id;
            if (S.project) (S.project.groups = S.project.groups || []).push(r.group);
          } catch (e) {
            // 建组失败：这堆退回未分组——但要给用户一句说明，别让他们纳闷分组去哪了
            console.warn("[upload] 自动建分组失败:", sub, e && e.message);
            UI.toast(`自动建分组「${UI.esc(sub)}」失败，该子文件夹图片将归入未分组`, "warn", 3600);
          }
        }
      } catch (e) { groupMap = null; }
    }
  }
  const groupOf = (f) => {
    if (gid) return gid;
    if (!groupMap) return "";
    const ps = (f.webkitRelativePath || "").split("/").filter(Boolean);
    const sub = ps.length >= 2 ? ps[ps.length - 2] : "";
    return groupMap[sub] || "";
  };
  // 按分组归堆 → 每堆再按张数/体积分包（一个请求只带一个分组，避免服务端组冲突）
  const chunks = [];
  for (const gval of [...new Set(files.map(groupOf))]) {
    const gfiles = files.filter((f) => groupOf(f) === gval);
    let _cur = [], _bytes = 0;
    for (const f of gfiles) {
      if (_cur.length && (_cur.length >= BATCH || _bytes + (f.size || 0) > BATCH_BYTES)) {
        chunks.push({ files: _cur, gid: gval }); _cur = []; _bytes = 0;
      }
      _cur.push(f); _bytes += f.size || 0;
    }
    if (_cur.length) chunks.push({ files: _cur, gid: gval });
  }

  let next = 0;
  const worker = async () => {
    while (true) {
      if (S.uploadCancel) { cancelled = true; return; }
      const k = next++;
      if (k >= chunks.length) return;
      const chunk = chunks[k].files;
      const cg = chunks[k].gid;
      const fd = new FormData();
      chunk.forEach((f) => fd.append("files", f));
      if (cg) fd.append("group_id", cg);
      if (bid) fd.append("batch_id", bid);
      try {
        const r = await API.post(`/api/projects/${pid}/images`, fd, true);
        for (const res of r.results) {
          if (res.ok) { res.duplicate ? dup++ : added++; }
          else {
            // 记下原始 File，供「重试失败项」再次上传（MS26）
            const src = chunk.find((f) => f.name === res.orig_name);
            failed.push({ name: res.orig_name, error: res.error, file: src });
          }
        }
      } catch (e) {
        if (S.uploadCancel) { cancelled = true; return; }   // 取消后网络错误不再计入失败
        chunk.forEach((f) => failed.push({ name: f.name, error: e.message, file: f }));
      }
      done += chunk.length;
      const pct = Math.round(done / files.length * 100);
      $("uploadBar").style.transform = "scaleX(" + pct / 100 + ")";
      $("uploadPct").textContent = `${done} / ${files.length} 张（${pct}%）`;
    }
  };
  await Promise.all(Array.from({ length: Math.min(CONCURRENCY, chunks.length) }, worker));
  $("uploadProg").style.display = "none";
  $("uploadBar").style.transform = "scaleX(0)";
  const _destName = bid ? (((S.batchesList || []).find((b) => b.id === bid)) || {}).name || "" : "";
  let msg = cancelled
    ? `上传已取消：已新增 ${added} 张，剩余 ${files.length - done} 张未上传`
    : `上传完成：新增 ${added} 张`;
  if (_destName) msg += `，存入文件夹「${_destName}」`;
  if (dup) msg += `，重复跳过 ${dup} 张`;
  if (failed.length) msg += `，失败 ${failed.length} 张`;
  UI.toast(msg, failed.length ? "warn" : "success", 4000);
  if (failed.length) {
    // MS26 上传重试：失败清单可直接一键重传没成功的文件（格式不符的文件重试仍会失败，可放弃）
    const retryFiles = failed.map((f) => f.file).filter(Boolean);
    const retry = await UI.confirm({
      title: `${failed.length} 张上传失败`,
      text: failed.map((f) => `· ${UI.esc(f.name)}：${UI.esc(f.error)}`).join("\n")
          + "\n\n点「重试失败项」把没传成功的图再传一遍；格式不符的文件重试仍会失败。",
      okText: retryFiles.length ? "重试失败项" : "知道了",
      cancelText: retryFiles.length ? "放弃" : "关闭",
    });
    if (retry && retryFiles.length) return uploadFiles(retryFiles);
  }
  await loadImages();
  if (bid) {                       // 传进文件夹后同步「编号」页的文件夹卡片计数
    loadUploadBatches(bid);
    if ($("numBatches")) loadBatches();
  }
  if (isMobile()) switchMobileTab("canvas");
}
$("btnUploadCancel") && ($("btnUploadCancel").onclick = () => {
  S.uploadCancel = true;
  UI.toast("正在取消：当前批次完成后停止", "info", 2200);
});
$("btnSelectAll") && ($("btnSelectAll").onclick = () => {
  const allSelected = S.images.length && S.images.every((im) => S.selected.has(im.id));
  S.images.forEach((im) => allSelected ? S.selected.delete(im.id) : S.selected.add(im.id));
  // 直接同步已渲染条目的勾选态，不重建列表（避免图片多时全量 DOM 重建）
  $("imgList").querySelectorAll(".img-check").forEach((cb) => {
    cb.checked = allSelected ? false : true;
  });
  updateSelCount();
});
$("btnBatchMenu") && ($("btnBatchMenu").onclick = batchMenu);
// 删除选中（框选/勾选后一键删除，移入待恢复区可恢复）
$("btnDelSelected") && ($("btnDelSelected").onclick = () => {
  const ids = [...S.selected];
  if (!ids.length) return UI.toast("先框选或勾选要删除的图片", "warn", 2600);
  runImageDelete(ids, false).then(() => {
    S.selected.clear();
    updateSelCount();
  });
});

/* ---------- 图像嵌入：相似检索 / 查重（CLIP ViT-B/32） ---------- */
function _errMsg(e) {
  // 服务端错误格式是 {error} 或 {message}，网络层抛的是 {code, message}
  return (e && (e.message || e.error)) || String(e || "未知错误");
}
function _simThumb(pid, h, showSim) {
  return `<div style="text-align:center;cursor:pointer" data-open-iid="${h.image_id}">
    <img loading="lazy" src="${h.thumb_url}" alt="${UI.esc(h.orig_name)}"
         style="width:100%;aspect-ratio:1;object-fit:cover;border-radius:6px;border:1px solid var(--border)">
    <div class="muted" style="font-size:11px;margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${UI.esc(h.orig_name)}</div>
    ${showSim ? `<span class="badge">${Math.round(h.sim * 100)}%</span>` : ""}
  </div>`;
}
function _bindSimOpen(pid) {
  $("simBody").querySelectorAll("[data-open-iid]").forEach((el) => {
    el.onclick = () => { $("simModal").classList.add("hidden"); openImage(el.dataset.openIid); };
  });
}
function _simRebuild(label, fn) {
  const b = $("simRebuild");
  b.textContent = label;
  b.style.display = "";
  b.onclick = fn;
}
function openSimModal(title, hint, html) {
  $("simTitle").textContent = title;
  $("simHint").textContent = hint || "";
  $("simBody").innerHTML = html;
  const b = $("simRebuild");
  b.style.display = "none";
  b.onclick = null;
  $("simModal").classList.remove("hidden");
}
async function buildEmbeddings(after) {
  try {
    const r = await API.post(`/api/projects/${S.project.id}/embeddings/build`, {});
    $("simModal").classList.add("hidden");
    trackTask(r.task_id, "构建图像嵌入", () => {
      UI.toast("嵌入构建完成，可以查重 / 找相似了", "success");
      if (after) after();
    });
  } catch (e) { UI.toast("构建嵌入失败：" + _errMsg(e), "error", 4200); }
}
async function openSimSearch(iid) {
  try {
    const r = await API.post(`/api/projects/${S.project.id}/embeddings/search`,
                             { image_id: iid, top_k: 12 });
    openSimModal("相似图片", "按 CLIP 语义相似度排序，点击任意一张打开",
      `<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(110px,1fr));gap:10px">
        ${r.hits.map((h) => _simThumb(S.project.id, h, true)).join("") || '<div class="empty">没有找到其他图片</div>'}
      </div>`);
    _bindSimOpen();
  } catch (e) {
    const msg = _errMsg(e);
    if (msg.includes("嵌入")) {
      openSimModal("相似图片", "", `<div class="empty" style="padding:18px">该图片还没有嵌入向量。<br>构建一次全库嵌入后即可找相似。</div>`);
      _simRebuild("构建嵌入", () => buildEmbeddings(() => openSimSearch(iid)));
    } else {
      UI.toast("找相似失败：" + msg, "error", 4200);
    }
  }
}
async function openDupScan() {
  try {
    const st = await API.get(`/api/projects/${S.project.id}/embeddings/status`);
    if (!st.ok) { UI.toast(st.reason, "warn", 4200); return; }
    if (!st.embedded) {
      openSimModal("图像查重", "",
        `<div class="empty" style="padding:18px">尚未构建嵌入向量（项目共 ${st.total} 张图片）。<br>构建一次 CLIP 嵌入后，即可自动找出画面几乎相同的图片组。</div>`);
      _simRebuild("构建嵌入", () => buildEmbeddings(openDupScan));
      return;
    }
    const r = await API.get(`/api/projects/${S.project.id}/embeddings/duplicates`);
    if (!r.groups.length) {
      openSimModal("图像查重", `已对比 ${r.embedded} 张图片（阈值 ${Math.round(r.threshold * 100)}%）：未发现近重复`,
        `<div class="empty" style="padding:18px">每张图片画面都足够独特，无需清理。</div>`);
      return;
    }
    const groupsHtml = r.groups.map((g, gi) => {
      const pair = r.pairs.find((p) => g.members.includes(p.a) && g.members.includes(p.b));
      const sims = r.pairs.filter((p) => g.members.includes(p.a) && g.members.includes(p.b));
      const cards = g.members.map((mid) => {
        const pr = r.pairs.find((p) => (p.a === mid && g.members.includes(p.b)) ||
                                       (p.b === mid && g.members.includes(p.a)));
        const h = pr ? (pr.a === mid
          ? { image_id: mid, thumb_url: pr.a_thumb, orig_name: pr.a_name }
          : { image_id: mid, thumb_url: pr.b_thumb, orig_name: pr.b_name })
          : { image_id: mid, thumb_url: "", orig_name: mid };
        const best = sims.length ? Math.max(...sims.map((s) =>
          (s.a === mid || s.b === mid) ? s.sim : 0)) : null;
        return _simThumb(S.project.id, h, false) + (best != null ? "" : "");
      }).join("");
      return `<div style="margin-bottom:14px">
        <div class="row" style="margin-bottom:6px"><span class="badge">组 ${gi + 1}</span>
          <span class="muted">${g.count} 张 · 组内相似度最高 ${pair ? Math.round(pair.sim * 100) : "?"}%</span></div>
        <div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(110px,1fr));gap:10px">${cards}</div>
      </div>`;
    }).join("");
    openSimModal("图像查重",
      `发现 ${r.groups.length} 组近重复（共 ${r.groups.reduce((n, g) => n + g.count, 0)} 张）。建议保留每组一张，其余删除或归档`,
      groupsHtml);
  } catch (e) { UI.toast("查重失败：" + _errMsg(e), "error", 4200); }
}
$("btnEmbBuild") && ($("btnEmbBuild").onclick = () => buildEmbeddings());
$("btnDupScan") && ($("btnDupScan").onclick = openDupScan);
$("simOk") && ($("simOk").onclick = () => $("simModal").classList.add("hidden"));
$("simModal") && ($("simModal").onclick = (e) => {
  if (e.target === $("simModal")) $("simModal").classList.add("hidden");   // 点遮罩关闭，与其它弹窗一致
});
// 待恢复区（回收站）
$("btnTrash") && ($("btnTrash").onclick = openTrash);
$("isoOk") && ($("isoOk").onclick = () => $("isolationModal").classList.add("hidden"));
$("isolationModal") && ($("isolationModal").onclick = (e) => {
  if (e.target === $("isolationModal")) $("isolationModal").classList.add("hidden");
});
$("isoClear") && ($("isoClear").onclick = async () => {
  const ok = await UI.confirm({ title: "清空待恢复区", danger: true, okText: "清空",
    text: "清空后，待恢复区里的图片与历史隔离文件将彻底删除、不可恢复。确认继续？" });
  if (!ok) return;
  try {
    const r = await API.post(`/api/projects/${S.project.id}/snapshots/isolation/clear`, { confirm: true });
    UI.toast(`已清空 ${r.count} 个文件`, "success");
  } catch (e) {
    UI.toast(e.hint || e.message || "清空失败", "error");
  }
  await loadTrash();
});

// 删除图片后增量移除（不重建整个列表），避免全量 innerHTML 重写 + 缩略图重新加载导致的卡顿
function removeImageCards(ids) {
  const idSet = new Set(ids);
  S.images = S.images.filter((im) => !idSet.has(im.id));
  idSet.forEach((iid) => {
    const card = $("imgList").querySelector(`.img-item[data-iid="${iid}"]`);
    if (card) card.remove();
    S.selected.delete(iid);
  });
  if (S.curImage && idSet.has(S.curImage.id)) S.curImage = null;
  const cntEl = $("imgCount");
  if (cntEl) {
    const n = parseInt(cntEl.textContent, 10);
    if (!isNaN(n)) cntEl.textContent = Math.max(0, n - ids.length);
  }
  updateSelCount();
  // 列表清空时渲染空态（此时无图片，开销极小）
  if (!S.images.length) renderImageList();
}

async function deleteImage(iid) {
  const mode = await pickOne("删除这张图片？", [
    ["soft", "移入待恢复区（可恢复）"],
    ["hard", "彻底删除（不可恢复）"],
  ]);
  if (!mode) return;
  if (mode === "hard") {
    const ok = await UI.confirm({ title: "彻底删除", danger: true, okText: "彻底删除",
      text: "将直接物理删除这张图片，无法从待恢复区找回。确认继续？" });
    if (!ok) return;
  }
  try {
    const url = `/api/projects/${S.project.id}/images/${iid}?confirm=1` + (mode === "hard" ? "&hard=1" : "");
    await API.del(url);
    UI.toast(mode === "hard" ? "已彻底删除" : "已删除（可在「待恢复区」恢复）", "success");
  } catch (e) {
    UI.toast(e.hint || e.message || "删除失败", "error");
    return;   // 删除失败不更新列表
  }
  removeImageCards([iid]);
}

async function openTrash() {
  $("isolationModal").classList.remove("hidden");
  await loadTrash();
}

async function loadTrash() {
  const body = $("isoBody");
  const count = $("isoCount");
  if (!body) return;
  body.innerHTML = `<div class="muted">读取中…</div>`;
  let items = [];
  try {
    const r = await API.get(`/api/projects/${S.project.id}/isolation`);
    items = r.items || [];
  } catch (e) {
    body.innerHTML = `<div class="muted err-text">读取失败：${UI.esc(e.message || e.hint)}</div>`;
    if (count) count.textContent = "";
    return;
  }
  if (count) count.textContent = items.length ? `（${items.length} 张）` : "";
  if (!items.length) {
    body.innerHTML = `<div class="empty" style="padding:24px">待恢复区是空的<br><span class="muted">删除图片后会出现在这里，可随时恢复</span></div>`;
    return;
  }
  const fmtTime = (ts) => {
    if (!ts) return "";
    const d = new Date(ts * 1000);
    return `${d.getMonth() + 1}月${d.getDate()}日 ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  };
  body.innerHTML = items.map((it) => `
    <div class="iso-item" data-iid="${it.id}">
      <span class="iso-thumb" aria-hidden="true"></span>
      <div class="iso-meta">
        <div class="iso-name" title="${UI.esc(it.orig_name)}">${UI.esc(it.orig_name)}</div>
        <div class="muted" style="font-size:11px">
          ${it.width || "?"}×${it.height || "?"} · 标注 ${it.ann_count || 0} · 删除于 ${fmtTime(it.deleted_at)}
          ${it.recoverable ? "" : '<span class="err-text"> · 文件已丢失</span>'}
        </div>
      </div>
      <button class="btn sm primary" data-restore="${it.id}" ${it.recoverable ? "" : "disabled"}>恢复</button>
    </div>`).join("");
  body.querySelectorAll("[data-restore]").forEach((el) => {
    el.onclick = async () => {
      const iid = el.dataset.restore;
      el.disabled = true;
      try {
        await API.post(`/api/projects/${S.project.id}/isolation/${iid}/restore`, {});
        UI.toast("已恢复", "success");
      } catch (e) {
        UI.toast(e.message || e.hint || "恢复失败", "error");
      }
      await loadTrash();
      await loadImages();
    };
  });
}

/* 删除图片（选中 / 全部列表）：soft = 移入待恢复区；hard = 物理删除。
   后端单次 ≤5000 张，超量自动分包后台执行。 */
async function runImageDelete(ids, hard) {
  if (!ids.length) return UI.toast("当前列表没有图片", "info");
  const n = ids.length;
  const ok = await UI.confirm({
    title: hard ? `彻底删除 ${n} 张图片` : `删除 ${n} 张图片`,
    danger: hard,
    okText: hard ? "彻底删除" : "删除",
    text: hard
      ? "将直接物理删除这些图片，无法从待恢复区找回。\n"
        + "若图片存放在你自己指定的文件夹里，磁盘上的原文件也会一并删除！"
        + (n > 5000 ? "\n数量超过 5000，将自动分多次后台执行。" : "")
      : `图片会移入「待恢复区」，可随时恢复。（共 ${n} 张）`,
    // 用户明确要求去掉「输入删除两字确认」：保留红色确认弹窗一键即可
  });
  if (!ok) return;
  const groups = [];
  for (let i = 0; i < n; i += 5000) groups.push(ids.slice(i, i + 5000));
  UI.toast("正在后台删除…", "info", 2000);
  let total = 0;
  for (const g of groups) {
    const r = await API.post(`/api/projects/${S.project.id}/images/batch`,
      { ids: g, action: "delete", confirm: true, hard });
    await new Promise((res) => API.pollTask(r.task_id, (t) => {
      if (t.status === "done") { total += (t.result || {}).count || 0; res(); }
      else if (t.status === "error" || t.status === "cancelled") {
        UI.toast((t.errors && t.errors[0]) || "删除未完成", "error");
        res();
      }
    }));
  }
  S.selected.clear();
  UI.toast(hard ? `已彻底删除 ${total} 张` : `已删除 ${total} 张（文件在待恢复区）`, "success");
  // 先就地摘掉已删卡片并更新计数（毫秒级），列表全量刷新延后一拍：
  // 大列表（几百上千张）整页重建会长时间占用主线程，把画布渲染循环一起拖卡
  removeImageCards(ids);
  setTimeout(() => { if (S.project) loadImages(); }, 300);
}

async function batchMenu() {
  if (!S.project) return;
  const selIds = [...S.selected];
  if (selIds.length) {
    const act = await pickOne(`对 ${selIds.length} 张图片执行：`, [
      ["move_group", "移动到分组…"], ["add_tags", "添加样本标签…"],
      ["remove_tags", "移除样本标签…"],
      ["move_project", "移动到其他项目…"],
      ...(isSlimMode() ? [] : [["archive", "标记已归档"], ["unarchive", "取消归档"]]),
      ["delete_soft", "删除选中（移入待恢复区，可恢复）"],
      ["delete_hard", "删除选中（彻底删除，不可恢复）"],
    ]);
    if (!act) return;
    if (act === "delete_soft") return runImageDelete(selIds, false);
    if (act === "delete_hard") return runImageDelete(selIds, true);
    if (act === "move_project") {
      const others = (await API.get("/api/projects")).projects.filter((x) => !S.project || x.id !== S.project.id);
      if (!others.length) return UI.toast("没有其他项目可移动", "info", 2600);
      const target = await pickOne(`把 ${selIds.length} 张图片移动到哪个项目？（已有的标注不会跟着搬）`, 
        others.map((x) => [x.id, `${x.name}（${x.image_count} 图）`]));
      if (!target) return;
      const go = await UI.confirm({
        title: "移动到其他项目",
        text: `将把 ${selIds.length} 张图片的文件搬进目标项目的图片目录，并从当前项目移除。\n注意：图片上已有的标注、标签不会跟随移动。`,
        okText: "移动",
      });
      if (!go) return;
      try {
        const r = await API.post(`/api/projects/${S.project.id}/images/move-project`,
          { ids: selIds, target_pid: target });
        if (r.task_id) {
          // 异步任务（5000 张全图重编码，同步在隧道下必超时）：进度走任务弹窗
          trackTask(r.task_id, `移动 ${selIds.length} 张图片`, async (t) => {
            const res = (t && t.result) || {};
            let msg = `已移动 ${res.moved} 张`;
            if (res.duplicates) msg += `（${res.duplicates} 张目标项目已有同内容图，直接移除源）`;
            if (res.failed && res.failed.length) msg += `，失败 ${res.failed.length}`;
            UI.toast(msg, res.failed && res.failed.length ? "warn" : "success", 5000);
            S.selected.clear();
            await loadImages();
          });
        } else {
          let msg = `已移动 ${r.moved} 张`;
          if (r.duplicates) msg += `（${r.duplicates} 张目标项目已有同内容图，直接移除源）`;
          if (r.failed && r.failed.length) msg += `，失败 ${r.failed.length}`;
          UI.toast(msg, r.failed && r.failed.length ? "warn" : "success", 5000);
          S.selected.clear();
          await loadImages();
        }
      } catch (e) { UI.toast("移动失败：" + _errMsg(e), "error", 4500); }
      return;
    }
    if (act === "move_group") {
      const gid = await pickOne("目标分组：", S.project.groups.map((g) => [g.id, g.name]));
      if (!gid) return;
      const r = await API.post(`/api/projects/${S.project.id}/images/batch`,
        { ids: selIds, action: "move_group", group_id: gid });
      UI.toast(`已移动 ${r.count} 张${r.skipped_archived ? `，${r.skipped_archived} 张已归档被跳过（解锁需二次确认）` : ""}`, "success");
    } else if (act === "add_tags") {
      // 旧实现 pickOne 单选，一次只能挂一个标签；后端本就支持 tag_ids 数组
      const tids = await pickTagsMulti(`给 ${selIds.length} 张图添加样本标签（可多选）`, []);
      if (!tids || !tids.length) return;
      const r = await API.post(`/api/projects/${S.project.id}/images/batch`,
        { ids: selIds, action: "add_tags", params: { tag_ids: tids } });
      UI.toast(`已添加标签（${r.count} 处生效）`, "success");
    } else if (act === "remove_tags") {
      // 后端 remove_tags 一直支持，此前没有任何前端入口，移除标签只能整标签删掉
      const tids = await pickTagsMulti(`从 ${selIds.length} 张图移除样本标签（可多选）`, []);
      if (!tids || !tids.length) return;
      const r = await API.post(`/api/projects/${S.project.id}/images/batch`,
        { ids: selIds, action: "remove_tags", params: { tag_ids: tids } });
      UI.toast(r.count ? `已移除（${r.count} 处生效）` : "选中图片上没有这些标签", r.count ? "success" : "info");
    } else {
      await API.post(`/api/projects/${S.project.id}/images/batch`, { ids: selIds, action: act });
      UI.toast("操作完成", "success");
    }
    S.selected.clear();
    await loadImages();
    return;
  }
  // 未勾选任何图片：提供「全部删除」入口（作用范围 = 当前列表，含筛选结果）
  if (!S.images.length) return UI.toast("当前列表没有图片", "info");
  const act = await pickOne(
    `没有勾选图片。要删除当前列表的全部图片吗？（当前显示 ${S.images.length} 张，含筛选；可先点「全选筛选结果」只删勾选的）`, [
      ["delete_all_soft", `全部删除（移入待恢复区，可恢复）— ${S.images.length} 张`],
      ["delete_all_hard", "全部删除（彻底删除，不可恢复）"],
    ]);
  if (!act) return;
  return runImageDelete(S.images.map((im) => im.id), act === "delete_all_hard");
}

function pickOne(title, options) {
  return new Promise((resolve) => {
    const mask = UI.el(`<div class="modal-mask"><div class="modal" role="dialog" aria-modal="true" aria-label="${UI.esc(title)}"><h3>${UI.esc(title)}</h3>
      <div style="display:flex;flex-direction:column;gap:8px">
      ${options.map((o) => `<button class="btn" data-v="${UI.esc(String(o[0]))}">${UI.esc(String(o[1]))}</button>`).join("")}
      </div><div class="modal-actions"><button class="btn" data-v="__cancel">取消</button></div></div></div>`);
    $("modalHost").appendChild(mask);
    const prevFocus = document.activeElement;
    const done = (v) => {
      document.removeEventListener("keydown", onKey, true);
      mask.remove();
      if (prevFocus && prevFocus.focus && document.contains(prevFocus)) prevFocus.focus();
      resolve(v && v !== "__cancel" ? v : null);
    };
    // Esc 关闭 + Tab 焦点陷阱：和 UI.confirm / UI.prompt 对齐（以前只有鼠标能退）
    const onKey = (e) => {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); done(null); return; }
      if (e.key !== "Tab") return;
      const items = [...mask.querySelectorAll("button:not([disabled])")];
      if (!items.length) return;
      const first = items[0], last = items[items.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    };
    document.addEventListener("keydown", onKey, true);
    mask.onclick = (e) => {
      if (e.target === mask) { done(null); return; }
      const v = e.target.dataset && e.target.dataset.v;
      if (v) done(v);
    };
    const firstBtn = mask.querySelector("button");
    if (firstBtn) firstBtn.focus();
  });
}

/* ---------- 打开图片 / 自动保存 ---------- */
async function openImage(iid, annIdToSelect) {
  if (!S._softSelfCall) S._lastUserAct = Date.now();
  const seq = ++S._openSeq;   // 本次打开序号：响应回来时若不是最新一次打开，直接丢弃
  const list = $("imgList");
  if (list) list.classList.add("loading-img");
  try {
    // 切图前尽量把未保存的改动落盘，但最多等 1.2 秒：
    // 以前无上限地 await，一旦保存请求变慢，点击图片就表现为「点了没反应」
    await Promise.race([
      flushSave(),
      new Promise((r) => setTimeout(r, 1200)),
    ]);
    const r = await API.get(`/api/projects/${S.project.id}/images/${iid}`);
    if (seq !== S._openSeq) return;   // 已被更新的打开请求取代
    S.curImage = r.image;
    S.curAnnotations = r.annotations;
    S.curVersion = r.version;
    const displayUrl = `/api/projects/${S.project.id}/images/${iid}/file?variant=display`;
    S.editor.setImage(displayUrl, r.image.width, r.image.height, r.annotations, iid);
    S.annOpen = new Set();   // 换图了：上一张的展开状态不能再套到新图上
    // 编辑器会给历史遗留的缺失 id 补 id；基线必须用补全后的版本，
    // 否则 flushSave 会误判「有改动」并在预测合并后触发 409。
    S.curAnnotations = S.editor.getAnnotations();
    $("curImageInfo").innerHTML = `${UI.esc(r.image.orig_name)}<br>${r.image.width}×${r.image.height} · ${API.fmtSize(r.image.size)} · v${r.version}
      <div class="row wrap" id="curImageTags" style="margin-top:8px;gap:6px"></div>`;
    // 详情接口的 tags 在顶层（{image, annotations, version, tags}），不在 image 里
    S.curImageTags = r.tags || [];
    renderCurImageTags();
    // 局部更新选中高亮，避免整个列表重渲染（闪烁/滚动位置丢失）
    document.querySelectorAll("#imgList .img-item").forEach((el) =>
      el.classList.toggle("active", el.dataset.iid === iid));
    renderAnnList();
    if (annIdToSelect) S.editor.setSelection([annIdToSelect], annIdToSelect);
    // 从图片列表点开图片后直接回画布，少一次手动切换（卡片 tooltip 一直承诺
    // 「点击打开到画布标注」，桌面端此前只有 isMobile 才切，点了没有任何反馈——
    // 审计 #4）。软刷新还原路径（withSoftSelfCall）不切，避免打断还原的视图位置。
    if (isMobile()) switchMobileTab("canvas");
    else if (!S._softSelfCall && S.view && S.view !== "canvas") openView("canvas");
    syncToolbarState();
  } catch (e) {
    if (seq !== S._openSeq) return;
    // 以前这里没有兜底：任何异常都变成「点了没反应」，用户只能看到空白
    if (e && e.code !== "unauthorized") {
      UI.toast("打开图片失败：" + (e.message || "未知错误"), "error", 4000);
    }
    console.error("[openImage]", e);
  } finally {
    if (seq === S._openSeq && list) list.classList.remove("loading-img");
  }
}
function scheduleSave() {
  // 关键：S.curAnnotations 是「服务端已落盘基线」，绝不能在此被内存值覆盖。
  // 旧实现在这里赋值为当前内存标注，导致 flushSave 的「是否变化」比较恒等，
  // PUT 请求永远不发出 —— 画完的标注只留在内存，导出时标签全空。
  renderAnnList();
  clearTimeout(S.saveTimer);
  const st = $("cvStatus");
  if (st) { st.classList.remove("save-fail"); st.textContent = "保存中…"; }
  S.saveTimer = setTimeout(flushSave, 800);   // 800ms 防抖写盘
}
// 保存链：记录「最后一次待保存快照」，保存中再编辑会安排继续保存，不丢第二次改动
let _pendingSave = null;
async function flushSave() {
  clearTimeout(S.saveTimer);
  if (!S.project || !S.curImage) return null;
  // 固定本次保存的目标图片与版本：响应回来时若已经切到别的图，
  // 绝不能把版本号写回全局状态（否则新图会带着旧图的 version 去保存，触发 409）
  const imgId = S.curImage.id;
  const anns = S.editor.getAnnotations();
  if (canon(anns) === canon(S.curAnnotations)) { _pendingSave = null; return null; }
  _pendingSave = JSON.stringify(anns);
  if (S.saving) {
    // 保存进行中：把最新快照记下（接力保存会用它），并**有界等待**在途保存收尾。
    // 旧实现立即返回 "queued"——openImage 切图前的落盘等待被瞬间绕过，用户在保存
    // 在途窗口里的最后几笔改动会随切图被静默丢掉（丢标注老案的另一种形态）。
    const t0 = Date.now();
    while ((S.saving || _pendingSave) && Date.now() - t0 < 1200) {
      await new Promise((r) => setTimeout(r, 30));
      if (!S.saving && !_pendingSave) return true;   // 接力已落盘
    }
    return _pendingSave ? "queued" : true;
  }
  S.saving = true;
  let ver = S.curVersion;   // 必须逐轮更新：接力第二轮若仍用首轮的版本号，必然 409
  let ok = true;
  let savedN = 0;
  try {
    while (_pendingSave && S.curImage && S.curImage.id === imgId) {
      const snapshot = _pendingSave;
      _pendingSave = null;
      const body = JSON.parse(snapshot);
      try {
        const r = await API.put(`/api/projects/${S.project.id}/images/${imgId}/annotations`,
          { version: ver, annotations: body });
        if (S.curImage && S.curImage.id === imgId) {
          S.curVersion = r.version;
          S.curAnnotations = body;
        }
        ver = r.version;
        savedN = body.length;
      } catch (e) {
        if (e.code === "clear_confirm_needed") {
          // 空保存守卫：后端拒绝把非空标注覆盖成空。确认后带 confirm_clear 重发
          //（版本未被改动，可直接重试）；取消则保留磁盘数据，本次不保存。
          const yes = await UI.confirm({
            title: "确认清空这张图的标注？",
            text: e.message + "。此操作可用 Ctrl+Z 撤回，上一版也会自动留档。",
            okText: "确认清空", danger: true,
          });
          if (!yes) {
            UI.toast("已取消：磁盘上的标注原样保留，画布内容未保存", "warn", 5000);
            ok = false;
            break;
          }
          try {
            const r = await API.put(`/api/projects/${S.project.id}/images/${imgId}/annotations`,
              { version: ver, annotations: body, confirm_clear: true });
            if (S.curImage && S.curImage.id === imgId) {
              S.curVersion = r.version;
              S.curAnnotations = body;
            }
            savedN = body.length;
          } catch (e2) {
            UI.toast("保存失败：" + (e2.message || "未知错误"), "error");
            ok = false;
            break;
          }
        } else if (e.code === "version_conflict") {
          // 409 后自动同步最新版本号（不动画布内容）：不同步的话，提示里的
          // Ctrl+S 重试仍会用旧版本再撞 409，把用户引进死胡同。
          // 注意重试保存是「以当前画布为准」的全量替换，所以文案必须把
          // 覆盖后果说清楚，让用户知情选择（覆盖保存 or 刷新查看）。
          try {
            const r = await API.get(`/api/projects/${S.project.id}/images/${imgId}`);
            if (S.curImage && S.curImage.id === imgId) S.curVersion = r.version;
          } catch (_) { /* 拉取失败保持旧值，下次保存再同步 */ }
          // 本地接力版本号也要跟上：不跟的话循环下一轮还会拿旧 ver 再撞一次 409
          if (S.curImage && S.curImage.id === imgId) ver = S.curVersion;
          UI.toast("该图片已在其他窗口被修改（已同步最新版本）。"
            + "按 Ctrl+S 将以当前画布内容覆盖保存；刷新页面可先查看最新", "warn", 8000);
        } else {
          UI.toast("保存失败：" + (e.message || "未知错误"), "error");
          ok = false;
          break;
        }
        // clear_confirm_needed 且确认重发成功：不走 break，让保存链照常收尾
      }
    }
    // 切图竞争兜底：循环因「界面已切到别的图」退出时，排队的快照仍属于 imgId，
    // 必须落盘——否则「保存在途继续画 → 立即切图」会把窗口期里的改动静默丢掉
    //（丢标注老案的实锤形态之一）。此时界面上已看不到这张图，只落盘、不回写全局状态。
    if (_pendingSave && S.project) {
      const snapshot = _pendingSave;
      _pendingSave = null;
      const body = JSON.parse(snapshot);
      try {
        await API.put(`/api/projects/${S.project.id}/images/${imgId}/annotations`,
          { version: ver, annotations: body });
      } catch (e) {
        // 冲突则对账后按快照覆盖一次（与 Ctrl+S「画布为准」语义一致）；
        // 再失败就放弃——下次打开该图时保存按钮的对账/409 流程仍能兜住
        if (e.code === "version_conflict") {
          try {
            const d = await API.get(`/api/projects/${S.project.id}/images/${imgId}`);
            await API.put(`/api/projects/${S.project.id}/images/${imgId}/annotations`,
              { version: d.version, annotations: body });
          } catch (_) { /* 尽力而为 */ }
        }
      }
    }
  } finally {
    S.saving = false;
    // 保存结果落在画布底部状态条上：用户随时知道「存没存」
    const st = $("cvStatus");
    if (st && S.curImage && S.curImage.id === imgId) {
      st.textContent = ok ? `已保存 · ${savedN} 个标注`
                          : "其他窗口已修改此图 · 已同步版本：Ctrl+S 覆盖保存 / 刷新查看最新";
      st.classList.toggle("save-fail", !ok);
      clearTimeout(S._saveHintTimer);
      S._saveHintTimer = setTimeout(() => {
        st.classList.remove("save-fail");
        const t = S.editor ? S.editor.tool : "";
        st.textContent = (TOOL_HINTS && TOOL_HINTS[t]) || "滚轮缩放 · 空格拖拽平移 · F 适配窗口";
      }, 1600);
    }
  }
  return ok;
}
window.addEventListener("beforeunload", (e) => {
  if (S.project && S.curImage && S.editor) {
    const anns = S.editor.getAnnotations();
    if (canon(anns) !== canon(S.curAnnotations)) {
      // P0-4：旧代码 `navigator.sendBeacon && fetch(...)` 是假二选一——sendBeacon 只被
      // 当真值判断，实际永远走 fetch；且 keepalive fetch 有 64KB body 上限，超限被
      // 浏览器静默丢弃。这里保留 keepalive fetch 作为最后一搏（必须用 PUT 才能带上
      // CSRF 头；sendBeacon 只发 POST 且带不了自定义头，会被 CSRF 校验拒绝）。
      // 大 payload 超限仍会失败，但前面已有 15 秒兜底 + 隐藏页保存，正常轮不到这里。
      try {
        fetch(`/api/projects/${S.project.id}/images/${S.curImage.id}/annotations`, {
          method: "PUT", keepalive: true,
          headers: { "Content-Type": "application/json", "X-CSRF-Token": API.csrf },
          body: JSON.stringify({ version: S.curVersion, annotations: anns }),
        });
      } catch (err) { /* unload 处理器里不能抛异常 */ }
      e.preventDefault(); e.returnValue = "";
    }
  }
});

/* ---------- 标注列表（右栏） ---------- */
/* 预标注逐条接受/拒绝：接受=转人工（不会被后续预测替换），拒绝=删除；都可撤销 */
function acceptPreAnn(id) {
  const a = S.editor.anns.find((x) => x.id === id);
  if (!a) return;
  S.editor._beginGesture();
  a.source = "manual";
  a.reviewed = true;
  S.editor._endGesture("接受预标注");
  renderAnnList();
}
function rejectPreAnn(id) {
  const a = S.editor.anns.find((x) => x.id === id);
  if (!a) return;
  S.editor._beginGesture();
  S.editor.anns = S.editor.anns.filter((x) => x.id !== id);
  if (S.editor.sel === id) {
    S.editor.sel = null;
    S.editor.multi.clear();
    S.editor._notifySelect && S.editor._notifySelect();
  }
  S.editor._endGesture("拒绝预标注");
  renderAnnList();
}

function renderAnnList() {
  const host = $("annList");
  const lockedCount = S.editor ? S.editor.anns.filter((a) => a.locked).length : 0;
  const lockBadge = $("annLockCount");
  lockBadge.textContent = lockedCount ? `锁定 ${lockedCount}` : "";
  lockBadge.classList.toggle("hidden", !lockedCount);
  if (!S.editor || !S.editor.anns.length) {
    host.innerHTML = `<p class="muted">暂无标注。用 R 画矩形、C 画椭圆、P 画多边形。<br>
      画完可按 Ctrl+C 复制、Ctrl+V 粘贴；L 锁定，Shift+L 解锁。</p>`;
    return;
  }
  const TYPE_CN = { bbox: "矩形", polygon: "多边形", ellipse: "椭圆", mask: "掩码" };
  const PRE_SOURCES = new Set(["yolo", "api", "yoloe", "yolo_world"]);
  const SRC_CN = { manual: "人工", human: "人工", yolo: "模型", api: "API", import: "导入", yolo_world: "开放词表" };
  // 每条默认只占一行（展开箭头 + 名称 + 置信度 + ✓✗），点箭头才展开下面那排操作。
  // 之前每条固定 2~3 行，70 个标注要滚很久才找得到目标。
  const openSet = S.annOpen || (S.annOpen = new Set());
  // 组折叠（按类别）：默认全展开，点组头收起后列表变成"类别清单"，
  // 一屏就能看清有哪些类别、各多少个，再点进去看具体条目。
  const closedGroups = S.annGroupClosed || (S.annGroupClosed = new Set());
  // 重新渲染时保住滚动位置：改一次复核/锁定就跳回顶部，是"要滚很久"的另一半原因
  const scroller = host.closest(".tab-body") || host.parentElement;
  const keepTop = scroller ? scroller.scrollTop : 0;

  // 按 class_id 归组；顺序跟「类别」页一致，未知类别的组放最后
  const byKey = new Map();
  S.editor.anns.forEach((a) => {
    const key = a.class_id == null ? "__orphan__" : String(a.class_id);
    if (!byKey.has(key)) byKey.set(key, []);
    byKey.get(key).push(a);
  });
  const order = (S.classes || []).map((c) => String(c.id));
  const groupKeys = [...byKey.keys()].sort((x, y) => {
    const ix = order.indexOf(x), iy = order.indexOf(y);
    if (ix === iy) return 0;
    if (ix === -1) return 1;
    if (iy === -1) return -1;
    return ix - iy;
  });

  const renderItem = (a) => {
    const c = S.editor.classes.find((c) => c.id === a.class_id);
    const src = SRC_CN[a.source] || a.source;
    const orphan = !c;   // 类别已被删除 → 标注失效，导出被硬阻断，必须给出补救入口
    const multi = S.editor.multi && S.editor.multi.has(a.id);
    const num = S.editor._numOf(a);
    const open = openSet.has(a.id) || orphan;   // 失效类别的操作入口强制露出
    const conf = a.confidence != null ? Math.round(a.confidence * 100) + "%" : "";
    return `<div class="ann-item ${multi ? "multi-sel" : ""} ${open ? "open" : ""}" data-aid="${a.id}"
      role="button" tabindex="0" aria-label="标注 #${num} ${UI.esc(c ? c.name : "（类别已删除）")}"
      style="${orphan ? "background:rgba(239,68,68,.10);" : ""}${a.locked ? "opacity:.82;" : ""}">
      <div class="ann-main">
        <button type="button" class="ann-toggle" data-ann-toggle="${a.id}"
                aria-expanded="${open}" aria-label="展开或收起 #${num} 的操作"
                title="${open ? "收起操作" : "展开：锁定 / 改类别 / 复核 / 删除"}">▸</button>
        <span class="ann-dot" style="background:${c ? c.color : "#ef4444"}"></span>
        <span class="ann-name" title="${UI.esc(c ? c.name : "（类别已删除）")}">#${num} ${UI.esc(c ? c.name : "（类别已删除）")}${a.locked ? " 🔒" : ""}</span>
        ${conf ? `<span class="ann-conf muted">${conf}</span>` : ""}
        ${PRE_SOURCES.has(a.source) ? `<button class="ann-quick ok" data-accept="${a.id}"
             title="接受：转为人工标注（之后的自动标注不会替换它）" aria-label="接受 #${num}">✓</button>
        <button class="ann-quick no" data-reject="${a.id}" title="拒绝：删除该预标注" aria-label="拒绝 #${num}">✗</button>` : ""}
      </div>
      <div class="ann-actions">
        <span class="badge">${TYPE_CN[a.type] || a.type}</span>
        <span class="badge">${src}${conf ? " " + conf : ""}</span>
        <button class="btn sm ghost" data-lock="${a.id}" title="${a.locked ? "解锁 (Shift+L)" : "锁定 (L)"}">${a.locked ? "解锁" : "锁定"}</button>
        <button class="btn sm ghost" data-reclass="${a.id}" title="改类别" ${a.locked ? "disabled" : ""}>改类别</button>
        <button class="btn sm ghost" data-review="${a.id}" title="标记复核">${a.reviewed ? "✓已复核" : "复核"}</button>
        <button class="btn sm ghost" data-delann="${a.id}" title="删除这个标注（Ctrl+Z 可撤销）"
                ${a.locked ? "disabled" : ""} style="color:var(--danger)">删除</button>
      </div>
    </div>`;
  };
  host.innerHTML = groupKeys.map((key) => {
    const list = byKey.get(key);
    const cls = S.classes.find((c) => String(c.id) === key);
    const name = cls ? cls.name : "（类别已删除）";
    const color = cls ? cls.color : "#ef4444";
    // 失效类别（orphan）的组不允许收起：里面的操作入口是唯一补救途径
    const closed = !!cls && closedGroups.has(key);
    return `<section class="ann-group ${closed ? "closed" : ""}" data-gkey="${key}">
      <button type="button" class="ann-group-head" data-gtoggle="${key}"
              aria-expanded="${!closed}" aria-label="${UI.esc(name)} 共 ${list.length} 个，点击展开或收起">
        <span class="ann-group-chev">▾</span>
        <span class="ann-dot" style="background:${color}"></span>
        <span class="ann-group-name">${UI.esc(name)}</span>
        <span class="badge">${list.length}</span>
      </button>
      <div class="ann-group-body">${list.map(renderItem).join("")}</div>
    </section>`;
  }).join("");
  if (scroller) scroller.scrollTop = keepTop;

  // 选中项若滚出可视区，拉回来（只滚列表，不动画布）；
  // 如果它正好在收起的分组里，先把那组展开，否则永远看不到
  const selEl = S.editor.sel ? host.querySelector(`.ann-item[data-aid="${S.editor.sel}"]`) : null;
  if (selEl) {
    const grp = selEl.closest(".ann-group");
    if (grp && grp.classList.contains("closed")) {
      closedGroups.delete(grp.dataset.gkey);
      grp.classList.remove("closed");
      const gb = grp.querySelector("[data-gtoggle]");
      if (gb) gb.setAttribute("aria-expanded", "true");
    }
    if (scroller) {
      const r = selEl.getBoundingClientRect(), sr = scroller.getBoundingClientRect();
      if (r.top < sr.top || r.bottom > sr.bottom) selEl.scrollIntoView({ block: "nearest" });
    }
  }

  // 总折叠：一键收起/展开全部「类别分组」（不是单条的操作区）
  const expandAll = $("btnAnnExpandAll");
  if (expandAll) {
    const allClosed = groupKeys.every((k) => closedGroups.has(k));
    expandAll.textContent = allClosed ? "展开全部" : "收起全部";
    expandAll.title = allClosed
      ? "把所有类别分组都展开"
      : "把所有类别分组都收起（变成类别清单，一屏看全）";
    expandAll.onclick = (e) => {
      e.stopPropagation();   // h4 自己也是卡片折叠开关，别把整张卡收起来
      if (allClosed) groupKeys.forEach((k) => closedGroups.delete(k));
      else groupKeys.forEach((k) => closedGroups.add(k));
      renderAnnList();
    };
  }
  // 组头：点一下折叠/展开该类别
  host.querySelectorAll("[data-gtoggle]").forEach((b) => {
    b.onclick = (e) => {
      e.stopPropagation();
      const key = b.dataset.gtoggle;
      const sec = b.closest(".ann-group");
      const willClose = !closedGroups.has(key);
      if (willClose) closedGroups.add(key); else closedGroups.delete(key);
      sec.classList.toggle("closed", willClose);
      b.setAttribute("aria-expanded", String(!willClose));
    };
  });
  host.querySelectorAll("[data-ann-toggle]").forEach((b) => {
    b.onclick = (e) => {
      e.stopPropagation();
      const id = b.dataset.annToggle;
      const item = b.closest(".ann-item");
      const willOpen = !openSet.has(id);
      if (willOpen) openSet.add(id); else openSet.delete(id);
      item.classList.toggle("open", willOpen);
      b.setAttribute("aria-expanded", String(willOpen));
      b.title = willOpen ? "收起操作" : "展开：锁定 / 改类别 / 复核 / 删除";
    };
  });

  const focusAnn = (id) => {
    const a = S.editor.anns.find((x) => x.id === id);
    if (!a) return;
    if (a.locked) return;   // 锁定标注只在列表高亮，不缩放画布，避免误操作
    const [cx, cy] = S.editor._annCenter(a);
    const needZoom = S.editor.view.scale < S.editor.view.fitScale * 1.5;
    if (needZoom) S.editor.zoomTo(1.6, S.editor.cssW / 2, S.editor.cssH / 2);
    const [nx, ny] = S.editor.toScreen(cx, cy);
    S.editor.view.tx += S.editor.cssW / 2 - nx;
    S.editor.view.ty += S.editor.cssH / 2 - ny;
    S.editor.requestRender();
  };

  host.querySelectorAll("[data-aid]").forEach((el) => {
    el.onkeydown = (e) => {
      if (e.target !== el) return;
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); el.click(); }
    };
    el.onclick = (e) => {
      if (e.target.dataset.review || e.target.dataset.lock || e.target.dataset.reclass
          || e.target.dataset.accept || e.target.dataset.reject
          || e.target.dataset.annToggle || e.target.dataset.delann) return;
      const id = el.dataset.aid;
      if (e.ctrlKey || e.metaKey) {
        const s = new Set(S.editor.multi || []);
        if (s.has(id)) s.delete(id); else s.add(id);
        S.editor.setSelection([...s], id);
      } else if (e.shiftKey && S.editor.sel) {
        const ids = S.editor.anns.map((a) => a.id);
        const from = ids.indexOf(S.editor.sel), to = ids.indexOf(id);
        if (from >= 0 && to >= 0) {
          const [lo, hi] = from < to ? [from, to] : [to, from];
          S.editor.setSelection(ids.slice(lo, hi + 1), id);
        } else {
          S.editor.setSelection([id], id);
        }
      } else {
        S.editor.setSelection([id], id);
      }
      focusAnn(id);
    };
  });
  host.querySelectorAll("[data-lock]").forEach((b) => {
    b.onclick = () => {
      const a = S.editor.anns.find((x) => x.id === b.dataset.lock);
      if (!a) return;
      S.editor.setSelection([a.id], a.id);
      S.editor.toggleLock(!a.locked);
    };
  });
  host.querySelectorAll("[data-review]").forEach((b) => {
    b.onclick = () => {
      const a = S.editor.anns.find((x) => x.id === b.dataset.review);
      if (a) {
        S.editor._beginGesture(); a.reviewed = !a.reviewed; S.editor._endGesture("复核");
        renderAnnList();   // onChange 不触发列表重渲染，行内状态需手动刷新
      }
    };
  });
  host.querySelectorAll("[data-accept]").forEach((b) => {
    b.onclick = () => acceptPreAnn(b.dataset.accept);
  });
  host.querySelectorAll("[data-reject]").forEach((b) => {
    b.onclick = () => rejectPreAnn(b.dataset.reject);
  });
  host.querySelectorAll("[data-delann]").forEach((b) => {
    b.onclick = () => {
      if (S.editor.deleteAnn(b.dataset.delann)) renderAnnList();
    };
  });
  host.querySelectorAll("[data-reclass]").forEach((b) => {
    b.onclick = async () => {
      const a = S.editor.anns.find((x) => x.id === b.dataset.reclass);
      if (!a) return;
      if (a.locked) return UI.toast("该标注已锁定：先按 L / 点「解锁」再改类别", "warn", 2600);
      if (!S.classes.length) return UI.toast("项目里还没有类别，请先新建类别", "warn");
      const pick = await UI.prompt({
        title: "改类别",
        text: "该标注的类别已被删除或需要更换，请选择新类别：",
        options: S.classes.map((c) => ({ label: c.name, value: c.id })),
      });
      if (pick == null) return;
      const cid = typeof pick === "object" && pick !== null ? pick.value : pick;
      const num = Number(cid);
      if (!Number.isInteger(num)) return;
      S.editor._beginGesture();
      a.class_id = num;
      delete a.invalid_class;   // 换类别后必须清掉失效标记，否则校验错误永久存在
      S.editor._endGesture("改类别");
      S.editor._notifySelect();
      scheduleSave();
    };
  });
  renderAttrEditor();
}

/* ---------- 标注属性（自由键值，导出 LabelMe 时写入 flags） ---------- */
function renderAttrEditor() {
  const host = $("attrEditor");
  if (!host) return;
  const badge = $("attrCount");
  const ed = S.editor;
  const picked = ed ? ed.selectedAnns() : [];
  const hideBadge = () => { if (badge) { badge.textContent = ""; badge.classList.add("hidden"); } };
  if (picked.length !== 1) {
    host.innerHTML = `<p class="muted">${picked.length ? "多选状态不能编辑属性，请只选一个" : "未选中标注"}</p>`;
    hideBadge();
    return;
  }
  const a = picked[0];
  if (!a.attrs || typeof a.attrs !== "object" || Array.isArray(a.attrs)) a.attrs = {};
  const keys = Object.keys(a.attrs);
  if (badge) {
    badge.textContent = keys.length ? String(keys.length) : "";
    badge.classList.toggle("hidden", !keys.length);
  }
  const dis = a.locked ? "disabled" : "";
  const rows = keys.map((k) => `
    <div class="row" style="margin-bottom:6px;gap:6px" data-attr-row>
      <input class="input" style="flex:0 0 38%" value="${UI.esc(k)}" data-attr-key="${UI.esc(k)}"
             title="属性名" ${dis}>
      <input class="input" style="flex:1;min-width:0" value="${UI.esc(String(a.attrs[k] ?? ""))}"
             data-attr-val="${UI.esc(k)}" title="属性值" placeholder="值" ${dis}>
      <button class="btn ghost sm" data-attr-del="${UI.esc(k)}" title="删除该属性" ${dis}>×</button>
    </div>`).join("");
  host.innerHTML = rows + `
    <button class="btn sm ghost" id="attrAdd" ${dis}>＋ 添加属性</button>`;

  // 值：边输边存到内存，失焦才落盘（避免每敲一个字发一次请求）
  host.querySelectorAll("[data-attr-val]").forEach((inp) => {
    inp.oninput = () => { a.attrs[inp.dataset.attrVal] = inp.value; };
    inp.onchange = () => {
      a.attrs[inp.dataset.attrVal] = inp.value;
      S.editor.externalChange("修改属性");
    };
  });
  // 键：改名要重建对象（保留原有顺序），再重绘
  host.querySelectorAll("[data-attr-key]").forEach((inp) => {
    inp.onchange = () => {
      const oldKey = inp.dataset.attrKey;
      const newKey = inp.value.trim();
      if (!newKey || newKey === oldKey) { inp.value = oldKey; return; }
      const rebuilt = {};
      for (const k of Object.keys(a.attrs)) rebuilt[k === oldKey ? newKey : k] = a.attrs[k];
      a.attrs = rebuilt;
      S.editor.externalChange("修改属性");
      renderAttrEditor();
    };
  });
  host.querySelectorAll("[data-attr-del]").forEach((b) => {
    b.onclick = () => {
      delete a.attrs[b.dataset.attrDel];
      S.editor.externalChange("修改属性");
      renderAttrEditor();
    };
  });
  const add = $("attrAdd");
  if (add) add.onclick = () => {
    let i = Object.keys(a.attrs).length + 1;
    let key = `属性${i}`;
    while (Object.prototype.hasOwnProperty.call(a.attrs, key)) { i += 1; key = `属性${i}`; }
    a.attrs[key] = "";
    S.editor.externalChange("新增属性");
    renderAttrEditor();
    const last = $("attrEditor").querySelector("[data-attr-val]:last-of-type");
    if (last) last.focus();
  };
}

/* ---------- 类别 ---------- */
function renderClasses() {
  // 画布工具栏上的当前类别选择器（用户要求：画布上能直接选类别，别只会默认第一种）
  const pick = $("cvClassPick");
  if (pick) {
    pick.innerHTML = S.classes.map((c) =>
      `<option value="${c.id}">#${c.id} ${UI.esc(c.name)}</option>`).join("")
      || `<option value="0">（还没有类别）</option>`;
    if (S.classes.some((c) => c.id === S.editor.activeClass)) pick.value = S.editor.activeClass;
    const dot = $("cvClassDot");
    const cur = S.classes.find((c) => c.id === S.editor.activeClass);
    if (dot && cur) dot.style.background = cur.color;
  }
  $("classList").innerHTML = S.classes.map((c, i) => `
    <div class="row cls-row${c.id === S.editor.activeClass ? " cls-on" : ""}" style="margin-bottom:4px" data-row="${c.id}">
      <input type="color" value="${c.color}" data-cid="${c.id}" aria-label="类别 ${UI.esc(c.name)} 的颜色" style="width:28px;height:28px;border:none;background:none;cursor:pointer" title="类别颜色">
      <span class="badge" data-pick="${c.id}" style="cursor:pointer" title="设为当前类别">#${c.id}</span>
      <span style="flex:1" class="cls-name" data-cid="${c.id}" title="点击改名">${UI.esc(c.name)}</span>
      <button class="btn sm ghost" data-up="${c.id}" title="上移（导出 data.yaml 的顺序跟着变）"
              aria-label="上移类别 ${UI.esc(c.name)}" ${i === 0 ? "disabled" : ""}>↑</button>
      <button class="btn sm ghost" data-down="${c.id}" title="下移（导出 data.yaml 的顺序跟着变）"
              aria-label="下移类别 ${UI.esc(c.name)}" ${i === S.classes.length - 1 ? "disabled" : ""}>↓</button>
      <button class="btn sm ghost" data-del="${c.id}" title="删除">✕</button>
    </div>`).join("");
  $("classList").querySelectorAll("input[type=color]").forEach((inp) => {
    inp.onchange = async () => {
      // 类别可能在别的入口被删过：find 结果必须判空，否则点颜色直接 TypeError
      const c = S.classes.find((x) => x.id == inp.dataset.cid);
      if (!c) { renderClasses(); return UI.toast("该类别已不存在，列表已刷新", "warn", 2600); }
      try {
        await API.patch(`/api/projects/${S.project.id}/classes/${inp.dataset.cid}`, { color: inp.value });
        c.color = inp.value;
        S.editor.setClasses(S.classes);
      } catch (e) { inp.value = c.color; UI.toast(_errMsg(e), "error", 3600); }
    };
  });
  // 类别排序：后端 PUT /classes/reorder 一直有（会连标注 class_id 一起重映射），
  // 前端此前没有任何入口，类别只能按导入顺序排。
  // 重映射现在走后台任务（大项目逐图重写要几十秒，同步请求会被隧道 100 秒上限掐断）：
  // 提交拿 task_id → 轮询 → 完成后统一刷新类别表与当前图。
  const refreshAfterClassRemap = async (result) => {
    S.classes = await API.get(`/api/projects/${S.project.id}/classes`).then((r) => r.classes);
    // 服务端已把受影响标注的 class_id 重映射并升版本：内存里的当前图必须跟上，
    // 否则下一次保存会带旧 id / 旧版本触发 409
    if (S.curImage) {
      const d = await API.get(`/api/projects/${S.project.id}/images/${S.curImage.id}`);
      if (S.curImage && d.image.id === S.curImage.id) {
        S.curVersion = d.version;
        const canvas = S.editor.getAnnotations();
        if (canon(canvas) === canon(S.curAnnotations)) {
          // 画布干净：直接采用服务端重映射后的最新状态
          S.curAnnotations = d.annotations;
          S.editor.anns = d.annotations.map((a) => ({ ...a }));
        } else {
          // 画布有未保存修改（任务运行的几秒里用户还在画）：绝不能整体覆盖画布，
          // 那是丢标注老案的形态之一。做 id 感知合并：
          //   · 用户没动过 class_id 的标注 → 跟随服务端 remap（含被删类 → invalid_class）
          //   · 用户自己改过类别 / 新画的标注 → 保留（id 都是新类别表的有效值）
          const remap = (result && result.remap) || {};
          const deleted = result ? result.deleted_cid : null;
          const baseline = {};   // 重映射前的服务端基线：annId -> class_id
          (S.curAnnotations || []).forEach((a) => { baseline[a.id] = a.class_id; });
          for (const a of S.editor.anns) {
            const old = baseline[a.id];
            if (deleted != null && a.class_id === deleted) {
              a.invalid_class = true;
              a.class_id = -1;
            } else if (old !== undefined && a.class_id === old &&
                       remap[String(old)] !== undefined) {
              a.class_id = remap[String(old)];
            }
          }
          S.curAnnotations = d.annotations;   // 基线换成服务端重映射后的真相
        }
        S.editor._issueCache = new WeakMap();
        S.editor.requestRender();
        renderAnnList();
      }
    }
    renderClasses(); S.editor.setClasses(S.classes);
  };
  const pollClassRemap = (taskId, doneMsg, doneType) => {
    API.pollTask(taskId, (t) => {
      if (t.status === "done") {
        refreshAfterClassRemap(t.result || {}).catch((e) => UI.toast(_errMsg(e), "error", 4000));
        UI.toast(doneMsg, doneType || "success", 2200);
      } else if (t.status === "error") {
        UI.toast((doneMsg.includes("重排") ? "类别重排" : "类别删除") + "失败：" +
          ((t.errors && t.errors[0]) || "未知错误"), "error", 5200);
      } else if (t.status === "cancelled") {
        UI.toast("类别操作已取消（已完成的部分保留）", "warn", 3600);
        refreshAfterClassRemap(t.result || {}).catch(() => {});
      }
    });
  };
  const applyReorder = async (movedId, dir) => {
    const idx = S.classes.findIndex((c) => c.id == movedId);
    const to = idx + dir;
    if (idx < 0 || to < 0 || to >= S.classes.length) return;
    const next = [...S.classes];
    [next[idx], next[to]] = [next[to], next[idx]];
    try {
      // 提交前先落盘当前画布：未保存的改动先进服务端，才会被这次重排一起重映射
      if (S.curImage) await flushSave();
      const r = await API.put(`/api/projects/${S.project.id}/classes/reorder`,
        { ids: next.map((c) => c.id) });
      if (r.task_id) {
        UI.toast("类别重排已在后台进行（图多时需几秒），完成后自动刷新", "info", 3000);
        pollClassRemap(r.task_id, "类别顺序已更新（导出 data.yaml 同步）");
      } else {
        // 兼容旧的同步响应（万一后端回退）
        S.classes = r.classes;
        renderClasses(); S.editor.setClasses(S.classes);
        UI.toast("类别顺序已更新（导出 data.yaml 同步）", "success", 2200);
      }
    } catch (e) { UI.toast(_errMsg(e), "error", 3600); }
  };
  $("classList").querySelectorAll("[data-up]").forEach((b) => {
    b.onclick = () => applyReorder(b.dataset.up, -1);
  });
  $("classList").querySelectorAll("[data-down]").forEach((b) => {
    b.onclick = () => applyReorder(b.dataset.down, 1);
  });
  $("classList").querySelectorAll("[data-pick]").forEach((el) => {
    el.onclick = () => {
      const cid = Number(el.dataset.pick);
      S.editor.setActiveClass(cid);
      const c = S.classes.find((x) => x.id === cid);
      UI.toast(`当前类别：${c ? c.name : cid}`, "info", 1400);
    };
  });
  if (pick) pick.onchange = () => {
    S.editor.setActiveClass(Number(pick.value));
    const c = S.classes.find((x) => x.id === Number(pick.value));
    if (c) UI.toast(`当前类别：${c.name}`, "info", 1200);
  };
  // 当前类别变化（无论来自键盘数字、左栏还是画布下拉）：三处状态同步
S.editor.onActiveClassChange = (cid) => {
  const pick = $("cvClassPick");
  if (pick && S.classes.some((c) => c.id === cid)) pick.value = cid;
  const dot = $("cvClassDot");
  const cur = S.classes.find((c) => c.id === cid);
  if (dot && cur) dot.style.background = cur.color;
  document.querySelectorAll("#classList .cls-row").forEach((row) => {
    row.classList.toggle("cls-on", Number(row.dataset.row) === cid);
  });
};
$("classList").querySelectorAll(".cls-name").forEach((el) => {
    el.onclick = async () => {
      const name = await UI.prompt({ title: "重命名类别", value: el.textContent });
      if (!name) return;
      const c = S.classes.find((x) => x.id == el.dataset.cid);
      if (!c) { renderClasses(); return UI.toast("该类别已不存在，列表已刷新", "warn", 2600); }
      try {
        await API.patch(`/api/projects/${S.project.id}/classes/${el.dataset.cid}`, { name });
        c.name = name;
        renderClasses(); S.editor.setClasses(S.classes); renderAnnList();
      } catch (e) { UI.toast(_errMsg(e), "error", 3600); }
    };
  });
  $("classList").querySelectorAll("[data-del]").forEach((b) => {
    b.onclick = async () => {
      const cid = b.dataset.del;
      const usage = await API.get(`/api/projects/${S.project.id}/classes/${cid}/usage`);
      const c = S.classes.find((x) => x.id == cid);
      if (!c) { renderClasses(); return UI.toast("该类别已不存在，列表已刷新", "warn", 2600); }
      const ok = await UI.confirm({ title: "删除类别", danger: true, okText: "删除",
        text: `类别「${c.name}」被 ${usage.count} 个标注使用。\n确认后这些标注将标记为 invalid_class 进入校验面板（不会静默删除）。` });
      if (!ok) return;
      // 提交前先落盘当前画布（与重排同理：未保存改动先进服务端，才会被这次删除重映射）
      if (S.curImage) await flushSave();
      const r = await API.del(`/api/projects/${S.project.id}/classes/${cid}?confirm=1`);
      if (r.task_id) {
        UI.toast("删除已在后台进行（受影响标注逐图改写），完成后自动刷新", "info", 3000);
        pollClassRemap(r.task_id, `已删除，${usage.count} 个标注待处理（见校验面板）`, "warn");
      } else {
        // 兼容旧的同步响应（万一后端回退）
        S.classes = await API.get(`/api/projects/${S.project.id}/classes`).then((res) => res.classes);
        renderClasses(); S.editor.setClasses(S.classes);
        UI.toast(`已删除，${usage.count} 个标注待处理（见校验面板）`, "warn");
      }
    };
  });
  // 类别增删改后同步刷新「模型类别 → 项目类别」下拉，
  // 否则新加的类别在映射里根本选不到（用户会以为项目里只有旧的那几个）
  if (S.yoloNames && S.yoloNames.length) renderYoloMapping();
}
$("btnAddClass") && ($("btnAddClass").onclick = async () => {
  const btn = $("btnAddClass");
  if (btn._busy) return;   // FD03 防重：请求进行中忽略后续点击
  const raw = $("newClassName").value;
  // 支持一次粘多行 / 逗号分隔的一串名字：自动拆开逐个建，
  // 不再整坨塞成一个类名（以前粘 "虫类\n幼虫\n成虫" 会得到一个名叫"虫类 幼虫 成虫"的类别）
  const names = raw.split(/[\n\r,，、;；]+/).map((s) => s.trim()).filter(Boolean);
  if (!names.length) return;
  btn._busy = true;
  try {
    if (names.length === 1) {
      const r = await API.post(`/api/projects/${S.project.id}/classes`, { name: names[0] });
      if (r.created === false) {
        UI.toast(`类别「${names[0]}」已存在`, "info", 2400);
      } else {
        S.classes.push(r.class);
      }
    } else {
      await runClassImport({ text: names.join("\n"), source: "类别输入框手输" });
    }
    $("newClassName").value = "";
    renderClasses(); S.editor.setClasses(S.classes);
  } catch (e) { UI.toast(e.message, "error"); }
  finally { btn._busy = false; }
});
/* 类别并入的统一入口（2026-11-10 重做）。
   背景：11-04 已经加过 confirmClassAppend，但之后 audit.log 里仍反复出现
   `class_import +14`（古建筑整套标签被并进玉米虫 / 病虫害 / 另外两个项目）。
   说明「只报个数字、点一下就确认」拦不住手滑。这次改成三道关：
     1. 先 dry_run 拿真实清单，把「哪 14 个类名」逐条摆出来 —— 用户能一眼认出
        这不是自己项目的标签；
     2. ≥5 个时升级为危险确认，必须手打目标项目名才能继续（GitHub 删仓库那套）；
     3. 落库后记批次，随时「撤销导入」，不用再一个个点删除。
   任何入口（复制 / 模板 / 文本导入 / 批量添加）都只走这里，不再各自拼请求。 */
const CLASS_IMPORT_BULK = 5;

async function runClassImport({ text, source }) {
  if (!S.project) return false;
  const pid = S.project.id;

  /* 清单在前端本地算，不依赖后端 dry_run：
     打包后的后端代码在 PYZ 里，界面资源可以单独更新、服务端逻辑不能，
     若这里先打 dry_run，老版本后端不认识该字段会直接执行导入 —— 预览就成了误写。
     本地算法与 /classes/import 保持一致：同名跳过，批内重复也只算一次。 */
  const existing = new Set((S.classes || []).map((c) => c.name));
  const names = [], skipped = [];
  for (const raw of text.split("\n")) {
    const n = raw.trim().slice(0, 40);
    if (!n) continue;
    if (existing.has(n)) { if (!skipped.includes(n)) skipped.push(n); continue; }
    names.push(n);
    existing.add(n);
  }
  if (!names.length) {
    UI.toast(`没有新增：这 ${skipped.length} 个类名项目里都已经有了`, "info", 3200);
    return false;
  }

  const shown = names.slice(0, 24).map((n, i) => `${String(i + 1).padStart(2, "0")}  ${n}`);
  if (names.length > 24) shown.push(`… 另有 ${names.length - 24} 个`);
  const lines = [
    `来源：${source}`,
    `目标项目：${S.project.name}（现有 ${(S.classes || []).length} 个类别）`,
    "",
    `将新增 ${names.length} 个类别：`,
    ...shown,
  ];
  if (skipped.length) {
    lines.push("", `同名跳过 ${skipped.length} 个：`
      + skipped.slice(0, 8).join("、")
      + (skipped.length > 8 ? "…" : ""));
  }
  lines.push("", `完成后共 ${(S.classes || []).length + names.length} 个类别；`
    + "批量并入可用「撤销导入」整批回退。");

  const bulk = names.length >= CLASS_IMPORT_BULK;
  const ok = await UI.confirm({
    title: bulk ? `⚠ 批量并入 ${names.length} 个类别` : `新增 ${names.length} 个类别`,
    text: lines.join("\n"),
    okText: bulk ? `并入「${S.project.name}」` : "确认新增",
    cancelText: "取消",
    danger: bulk,
    requireText: bulk ? S.project.name : null,
  });
  if (!ok) return false;

  try {
    const r = await API.post(`/api/projects/${pid}/classes/import`,
      { text, source, confirm: true });
    S.classes = r.classes;
    S.lastClassBatch = r.batch_id || "";
    renderClasses(); S.editor.setClasses(S.classes);
    UI.toast(r.batch_id
      ? `已并入 ${r.added} 个类别（来源：${source}）· 可用「撤销导入」回退`
      : `已并入 ${r.added} 个类别（来源：${source}）· 当前版本不支持撤销`,
      "success", 4000);
    return true;
  } catch (e) { UI.toast(_errMsg(e), "error", 4200); return false; }
}

/* 撤销最近一次类别导入：只删该批次新增、且当前没有任何标注引用的类别 */
async function undoLastClassImport() {
  if (!S.project) return;
  const pid = S.project.id;
  let batch;
  try {
    const r = await API.get(`/api/projects/${pid}/classes/batches`);
    batch = (r.batches || [])[0];
  } catch (e) { UI.toast(_errMsg(e), "error", 4200); return; }
  if (!batch) return UI.toast("没有可撤销的导入记录", "info", 2800);

  const when = new Date((batch.ts || 0) * 1000).toLocaleString();
  const ok = await UI.confirm({
    title: "撤销这次类别导入",
    text: `来源：${batch.source || "未记录"}\n时间：${when}\n数量：${batch.count || 0} 个\n\n`
        + "会删掉这批新增的类别。其中已经被标注用到的会保留（删了会把标注变成孤儿引用）。",
    okText: "撤销导入",
    cancelText: "保留",
    danger: true,
  });
  if (!ok) return;
  try {
    const r = await API.post(`/api/projects/${pid}/classes/undo-import`,
      { batch_id: batch.batch_id });
    S.classes = r.classes;
    renderClasses(); S.editor.setClasses(S.classes);
    let msg = `已撤销：删除 ${r.removed} 个类别`;
    if (r.kept) msg += `，${r.kept} 个因已被标注引用而保留`;
    UI.toast(msg, r.removed ? "success" : "warn", 3600);
  } catch (e) {
    const m = _errMsg(e);
    UI.toast(/404|not_batch|找不到|导入记录/i.test(m)
      ? "当前运行的版本还不支持撤销导入，更新到含批次记录的版本后可用"
      : m, "error", 4600);
  }
}

$("btnClassUndo") && ($("btnClassUndo").onclick = undoLastClassImport);

/* 合并当前图里重复叠加的框：先算后确认，再落盘。
   存量污染（历史预标注在人工框上又摞了一层）靠这个自救，不用一张张手删。 */
$("btnAnnDedupe") && ($("btnAnnDedupe").onclick = async (e) => {
  e.stopPropagation();   // h4 是卡片折叠开关，别顺带把整张卡收起来
  if (!S.curImage) return UI.toast("先打开一张图片", "info", 2400);
  const pid = S.project.id, iid = S.curImage.id;
  await flushSave();   // 先把画布改动落盘，否则去重算的是磁盘旧数据
  let pre;
  try {
    pre = await API.post(`/api/projects/${pid}/images/${iid}/annotations/dedupe`, {});
  } catch (err) { return UI.toast(_errMsg(err), "error", 4200); }
  if (!pre.dropped) {
    return UI.toast(`没有发现重复框（当前 ${pre.before} 个）`, "info", 3000);
  }
  const ok = await UI.confirm({
    title: "合并重复框",
    text: `当前这张图有 ${pre.before} 个标注，其中 ${pre.dropped} 个是同一目标上的重复框。\n\n`
        + `合并后保留 ${pre.after} 个。只合并「同类且高度重叠」的框，`
        + `不同类别的嵌套（例如门里嵌窗）不会被动。\n\n上一版会自动留档。`,
    okText: `合并掉 ${pre.dropped} 个`,
    cancelText: "不改",
    danger: true,
  });
  if (!ok) return;
  try {
    const r = await API.post(`/api/projects/${pid}/images/${iid}/annotations/dedupe`,
      { apply: true });
    if (!r.applied) return UI.toast("没有需要合并的重复框", "info", 2800);
    // 用服务端结果替换画布标注。这里**不能**复用 setImage 重载图片：
    // 图没变，重载只会多出一帧「旧图配新标注」的混合态（残影的来源）。
    S.curVersion = r.version;
    S.editor.replaceAnnotations(r.annotations);
    S.curAnnotations = S.editor.getAnnotations();
    renderAnnList();
    UI.toast(`已合并 ${r.dropped} 个重复框（${r.before} → ${r.after}）`, "success", 3600);
  } catch (err) { UI.toast(_errMsg(err), "error", 4200); }
});

$("btnClassImport") && ($("btnClassImport").onclick = async () => {
  const text = await UI.prompt({
    title: "导入 classes.txt",
    text: "每行一个类名（重复和空行会被校验）。Enter 换行，Ctrl+Enter 提交。",
    placeholder: "rigid_gable\noverhanging_gable\ngable_hip\nhip\n…",
    multiline: true,
  });
  if (!text) return;
  // 逗号/顿号分隔的一行也能拆成多个（与换行等价）
  const lines = text.split(/[\n\r,，、;；]+/).map((s) => s.trim()).filter(Boolean).join("\n");
  await runClassImport({ text: lines, source: "导入 classes.txt 文本" });
});
/* 批量添加类别：一个专门的入口，多行文本框里一行一个（也认逗号/顿号分隔） */
$("btnClassBatchAdd") && ($("btnClassBatchAdd").onclick = async () => {
  const text = await UI.prompt({
    title: "批量添加类别",
    text: "一行一个类别名（逗号 / 顿号 / 分号分隔也可以）：",
    placeholder: "虫类\n幼虫\n成虫",
    multiline: true,
    required: true,
  });
  if (!text) return;
  const names = text.split(/[\n\r,，、;；]+/).map((s) => s.trim()).filter(Boolean);
  if (!names.length) return UI.toast("没有读到任何类别名", "warn");
  await runClassImport({ text: names.join("\n"), source: "批量添加输入" });
});

$("btnClassExport") && ($("btnClassExport").onclick = async () => {
  const r = await fetch(`/api/projects/${S.project.id}/classes/export`);
  const blob = await r.blob();
  downloadBlob(blob, "classes.txt");
  UI.toast(`已导出 classes.txt（${S.classes.length} 个类别）`, "success", 2400);
});

/* 跨项目复用：从其他项目复制类别 / 类别模板（存 / 取） */
async function reloadClassesFromServer() {
  S.classes = await API.get(`/api/projects/${S.project.id}/classes`).then((r) => r.classes);
  renderClasses(); S.editor.setClasses(S.classes);
}
$("btnClassCopy") && ($("btnClassCopy").onclick = async () => {
  try {
    const r = await API.get("/api/projects");
    const others = (r.projects || []).filter((x) => !S.project || x.id !== S.project.id);
    if (!others.length) return UI.toast("没有其他项目可复制", "info", 2600);
    const src = await UI.prompt({
      title: "从哪个项目复制类别",
      text: "会把那个项目的类别追加进来（同名跳过，不会覆盖现有类别）。",
      options: others.map((x) => [x.id, `${x.name}（${x.image_count} 图）`]),
      required: true,
    });
    if (!src) return;
    const srcClasses = await API.get(`/api/projects/${src}/classes`).then((r2) => r2.classes);
    if (!srcClasses.length) return UI.toast("那个项目还没有类别", "info", 2600);
    const srcName = (r.projects || []).find((x) => x.id === src)?.name || src;
    await runClassImport({
      text: srcClasses.map((c) => c.name).join("\n"),
      source: `从项目「${srcName}」复制整套类别`,
    });
  } catch (e) { UI.toast(_errMsg(e), "error", 4200); }
});
$("btnClassPresetSave") && ($("btnClassPresetSave").onclick = async () => {
  if (!S.classes.length) return UI.toast("当前项目没有类别，没东西可存", "warn", 2600);
  const name = await UI.prompt({ title: "存为类别模板", value: S.project.name || "", required: true,
    text: "模板会保存在本软件的数据目录里，任何项目都能加载。" });
  if (!name) return;
  try {
    await API.post("/api/class-presets", { pid: S.project.id, name: name.trim() });
    UI.toast(`已存为模板「${name.trim()}」（${S.classes.length} 个类别）`, "success", 3000);
  } catch (e) { UI.toast(_errMsg(e), "error", 4200); }
});
$("btnClassPresetLoad") && ($("btnClassPresetLoad").onclick = async () => {
  try {
    const r = await API.get("/api/class-presets");
    const ps = r.presets || [];
    if (!ps.length) return UI.toast("还没有模板：先在某个项目里点「存为模板」", "info", 3000);
    const pick = await UI.prompt({
      title: "加载类别模板",
      text: "会把模板里的类别追加到当前项目（同名跳过）。",
      options: ps.map((x) => [x.name, `${x.name}（${x.classes.length} 类）`]),
      required: true,
    });
    if (!pick) return;
    const preset = ps.find((x) => x.name === pick);
    await runClassImport({
      text: preset.classes.map((c) => c.name).join("\n"),
      source: `类别模板「${pick}」`,
    });
  } catch (e) { UI.toast(_errMsg(e), "error", 4200); }
});

/* ---------- 分组 / 标签 / 自动划分 ---------- */
/* 上传目标文件夹：项目内部 / 已有文件夹（批次）/ 新建。
   选中的文件夹会随上传请求以 batch_id 提交，图片原样落到该目录、保留原文件名。 */
function updateUploadDestHint() {
  const el = $("uploadDestHint");
  if (!el || !S.project) return;
  const v = $("uploadDest") ? $("uploadDest").value : "";
  const b = (S.batchesList || []).find((x) => x.id === v);
  const p = (S.project.image_folder || "");
  el.innerHTML = b
    ? `图片会原样存进：${UI.esc(b.folder)} <span class="muted">（保留原文件名）</span>`
    : (p ? `图片会原样存进：${UI.esc(p)} <span class="muted">（项目设置，可在「项目」页修改）</span>`
         : `图片存在项目内部目录 <span class="muted">（可在「项目」页设置一个固定文件夹）</span>`);
}

function fillUploadDest() {
  const sel = $("uploadDest");
  if (!sel || !S.project) return;
  const cur = sel.value;
  const projFold = (S.project.image_folder || "");
  const opts = [`<option value="">项目内部${projFold ? "（" + UI.esc(projFold) + "）" : ""}</option>`];
  (S.batchesList || []).forEach((b) => {
    opts.push(`<option value="${b.id}">${UI.esc(b.name)} · ${UI.esc(b.folder)}</option>`);
  });
  opts.push(`<option value="__new__">＋ 选择其他文件夹…</option>`);
  sel.innerHTML = opts.join("");
  if (cur && [...sel.options].some((o) => o.value === cur)) sel.value = cur;
  updateUploadDestHint();
}

async function loadUploadBatches(pick) {
  if (!S.project) return;
  try {
    const r = await API.get(`/api/projects/${S.project.id}/batches`);
    S.batchesList = r.batches || [];
  } catch { S.batchesList = []; }
  fillUploadDest();
  if (pick && $("uploadDest")) { $("uploadDest").value = pick; updateUploadDestHint(); }
}

/* 选择其他文件夹：点选任意磁盘（C: / D: …）上的目录，图片就存到那里。
   已是登记过的目录就直接复用，避免同一个文件夹出现两个条目。 */
async function uploadPickFolder(title) {
  const sel = $("uploadDest");
  const reset = () => { if (sel) sel.value = ""; updateUploadDestHint(); };
  const picked = await pickFolderModal(S.project.image_folder || "",
    title || "选择保存位置（图片将复制到这个文件夹）");
  if (!picked) return reset();
  const norm = (p) => String(p || "").replace(/\//g, "\\").replace(/\\+$/, "").toLowerCase();
  const exist = (S.batchesList || []).find((b) => norm(b.folder) === norm(picked));
  if (exist) {
    if (sel) sel.value = exist.id;
    updateUploadDestHint();
    return;
  }
  const name = picked.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || "图片文件夹";
  try {
    const r = await API.post(`/api/projects/${S.project.id}/batches`, { name, folder: picked });
    await loadUploadBatches(r.batch.id);
    UI.toast(`已选择文件夹：${r.batch.folder}`, "success", 3200);
  } catch (e) { UI.toast(_errMsg(e), "error", 4200); reset(); }
}

$("uploadDest") && ($("uploadDest").onchange = () => {
  if ($("uploadDest").value === "__new__") uploadPickFolder();
  else updateUploadDestHint();
});

function fillUploadGroup() {
  const sel = $("uploadGroup");
  if (!sel) return;
  const cur = sel.value;
  const groups = (S.project.groups || []).filter((g) => !g.builtin);
  sel.innerHTML = `<option value="">未分组</option>` +
    groups.map((g) => `<option value="${g.id}">${UI.esc(g.name)}</option>`).join("");
  if (cur && [...sel.options].some((o) => o.value === cur)) sel.value = cur;
  fillUploadDest();
}
/* 重命名分组（MS-用户需求）：分组芯片右键与筛选栏「✎ 重命名分组」按钮共用入口。
   只改标签不动图片；导出进 train/val/test 按分组 id 判定，再划分请配合批量移动。 */
async function renameGroupById(gid) {
  const g = (S.project.groups || []).find((x) => x.id === gid);
  if (!g) return;
  const name = await UI.prompt({
    title: "重命名分组", value: g.name, required: true,
    text: "只改这组的名字，图片不动。提醒：导出时进 train/val/test 目录按分组本身判定，想调整划分请配合「批量移动到分组」。",
  });
  if (!name) return;
  // 与其他分组同名时不再硬拦（用户场景「train 改名 val」必然同名），改为确认提醒
  const dup = (S.project.groups || []).some((x) => x.name === name.trim() && x.id !== gid);
  if (dup) {
    const go = await UI.confirm({
      title: "已有同名分组", okText: "仍然改名",
      text: `项目里已经有叫「${name.trim()}」的分组。\n两个分组会显示相同的名字（靠内部编号区分），确定要这样改吗？`,
    });
    if (!go) return;
  }
  try {
    await API.patch(`/api/projects/${S.project.id}/groups/${gid}`, { name: name.trim() });
    S.project = await API.get("/api/projects/" + S.project.id).then((r) => r.project);
    renderGroupChips(); refreshFilters();
    if ($("fltGroup").querySelector(`option[value="${gid}"]`)) $("fltGroup").value = gid;   // 改完名停在原地，别跳回「全部分组」
    if (typeof renderExportScope === "function") renderExportScope();
    UI.toast(`分组已改名「${name.trim()}」`, "success");
  } catch (e) { UI.toast(_errMsg(e), "error", 3600); }
}
function renderGroupChips() {
  fillUploadGroup();
  const counts = {};
  S.images.forEach((im) => counts[im.group_id] = (counts[im.group_id] || 0) + 1);
  $("groupChips").innerHTML = (S.project.groups || []).map((g) => `
    <span class="chip ${S.filters.group === g.id ? "on" : ""}" data-gid="${g.id}"
          title="点击筛选该分组 · 右键重命名/删除">
      ${UI.esc(g.name)} <span class="muted">${counts[g.id] || 0}</span>
      ${g.builtin ? "" : `<button type="button" class="chip-x" data-delg="${g.id}"
           title="删除分组「${UI.esc(g.name)}」" aria-label="删除分组 ${UI.esc(g.name)}">✕</button>`}
    </span>`).join("");
  // ✕ 是真正的按钮：以前把 ✕ 当普通文字写进 chip，e.target 永远是整个 chip，
  // 删除分支永远进不去 —— 界面里等于没有删除入口。
  const deleteGroup = async (gid) => {
    const g = (S.project.groups || []).find((x) => x.id === gid);
    const n = S.images.filter((im) => im.group_id === gid).length;
    const ok = await UI.confirm({
      title: "删除分组", danger: true, okText: "删除",
      text: `「${g ? g.name : gid}」内有 ${n} 张图片，删除后它们将移入「未分组」（图片本身不删除）。`,
    });
    if (!ok) return;
    await API.del(`/api/projects/${S.project.id}/groups/${gid}`);
    S.project = await API.get("/api/projects/" + S.project.id).then((r) => r.project);
    if (S.filters.group === gid) S.filters.group = "";
    renderGroupChips(); refreshFilters(); loadImages();
    UI.toast("已删除分组，组内图片移入「未分组」", "success");
  };
  // 重命名分组入口：见全局 renameGroupById（芯片右键与此处共用）
  $("groupChips").querySelectorAll("[data-delg]").forEach((btn) => {
    btn.onclick = async (e) => { e.stopPropagation(); await deleteGroup(btn.dataset.delg); };
  });
  // 右键 chip：重命名 / 删除（内置分组只给重命名——builtin 只保护删除不保护改名）
  const gHost = $("groupChips");
  if (gHost && !gHost._ctxBound) {
    gHost._ctxBound = 1;
    gHost.addEventListener("contextmenu", (e) => {
      const chip = e.target.closest && e.target.closest(".chip");
      if (!chip || !chip.dataset.gid) return;
      e.preventDefault();
      const gid = chip.dataset.gid;
      const g = (S.project.groups || []).find((x) => x.id === gid);
      if (!g) return;
      const items = [{ label: "重命名分组", action: () => renameGroup(gid) }];
      if (!g.builtin) items.push({ label: "删除分组", danger: true, action: () => deleteGroup(gid) });
      UI.ctxMenu(items, e.clientX, e.clientY);
    });
  }
  $("groupChips").querySelectorAll(".chip").forEach((el) => {
    el.onclick = () => {
      if (S.filters.group === el.dataset.gid) {
        $("fltGroup").value = ""; S.filters.group = "";
      } else {
        $("fltGroup").value = el.dataset.gid; S.filters.group = el.dataset.gid;
      }
      renderGroupChips();
      loadImages();
    };
  });
}
function renderTagChips() {
  const host = $("tagChips");
  if (!host) return;
  // 每个标签在当前列表里的张数：与分组 chip 的计数口径一致（当前筛选结果）
  const counts = {};
  S.images.forEach((im) => (im.tags || []).forEach((t) => { counts[t] = (counts[t] || 0) + 1; }));
  host.innerHTML = (S.project.tags || []).map((t) => `
    <span class="chip ${S.filters.tag === t.id ? "on" : ""}" data-tid="${t.id}"
          title="点击筛选该标签">
      <span class="dot" style="background:${UI.esc(t.color || "#94a3b8")}"></span>${UI.esc(t.name)}
      <span class="muted">${counts[t.id] || 0}</span>
      <button type="button" class="chip-x" data-delt="${t.id}"
              title="删除标签「${UI.esc(t.name)}」" aria-label="删除标签 ${UI.esc(t.name)}">✕</button>
    </span>`).join("");
  host.querySelectorAll("[data-delt]").forEach((btn) => {
    btn.onclick = async (e) => {
      e.stopPropagation();
      const tid = btn.dataset.delt;
      const t = (S.project.tags || []).find((x) => x.id === tid);
      const ok = await UI.confirm({
        title: "删除标签", danger: true, okText: "删除",
        text: `将从所有图片上移除标签「${t ? t.name : tid}」（图片与标注不受影响）。`,
      });
      if (!ok) return;
      const r = await API.del(`/api/projects/${S.project.id}/tags/${tid}`);
      S.project.tags = (S.project.tags || []).filter((x) => x.id !== tid);
      // 旧实现删完只刷 chip 不动筛选：若正按该标签筛选，fltTag 显示「全部标签」
      // 而列表还卡在旧筛选结果，两张数对不上。这里与删分组的做法对齐。
      if (S.filters.tag === tid) {
        S.filters.tag = "";
        if ($("fltTag")) $("fltTag").value = "";
      }
      renderTagChips(); refreshFilters(); loadImages();
      UI.toast(`已删除，影响 ${r.affected_images} 张图片`, "success");
    };
  });
  host.querySelectorAll(".chip").forEach((el) => {
    el.onclick = (e) => {
      if (e.target.closest(".chip-x")) return;   // 点 ✕ 不当筛选
      const tid = el.dataset.tid;
      $("fltTag").value = S.filters.tag === tid ? "" : tid;
      S.filters.tag = $("fltTag").value;
      renderTagChips();
      loadImages();
    };
  });
}
$("btnAddGroup") && ($("btnAddGroup").onclick = async () => {
  const name = $("newGroupName").value.trim();
  if (!name) return;
  await API.post(`/api/projects/${S.project.id}/groups`, { name });
  S.project = await API.get("/api/projects/" + S.project.id).then(r => r.project);
  $("newGroupName").value = "";
  renderGroupChips(); refreshFilters();
});
// 上传区「＋ 新建」：新建档案并自动选中，上传即归入该档案
$("btnNewGroupQuick") && ($("btnNewGroupQuick").onclick = async () => {
  const name = (await UI.prompt({ title: "新建档案", placeholder: "档案名，如：正面 / 侧面 / 模糊废图", value: "" }))?.trim();
  if (!name) return;
  try {
    const r = await API.post(`/api/projects/${S.project.id}/groups`, { name });
    S.project = await API.get("/api/projects/" + S.project.id).then(r => r.project);
    renderGroupChips(); refreshFilters();
    if (r.group && $("uploadGroup")) $("uploadGroup").value = r.group.id;
    UI.toast(`已新建档案「${name}」`, "success");
  } catch (e) {
    UI.toast(e.hint || e.message || "新建失败", "error");
  }
});
$("btnAddTag") && ($("btnAddTag").onclick = async () => {
  const name = $("newTagName").value.trim();
  if (!name) return;
  // 后端对重名返回 400（dup），旧实现没接错误：界面零反馈、输入框不清空，
  // 用户会以为「点了没反应」。这里前端先查重给即时提示，后端仍兜底。
  if ((S.project.tags || []).some((t) => t.name === name)) {
    return UI.toast(`标签「${name}」已存在`, "warn", 2600);
  }
  const color = ($("newTagColor") && $("newTagColor").value) || "#94a3b8";
  try {
    await API.post(`/api/projects/${S.project.id}/tags`, { name, color });
    S.project = await API.get("/api/projects/" + S.project.id).then(r => r.project);
    $("newTagName").value = "";
    renderTagChips(); refreshFilters();
    UI.toast(`已添加标签「${name}」`, "success", 2200);
  } catch (e) { UI.toast(_errMsg(e), "error", 3600); }
});

/* ---------- 单图样本标签 / 多选标签弹窗 ----------
   此前详情接口返回 tags 但前端从不展示，后端 PUT /images/<iid>/tags 全站零调用：
   单图标签只能看列表徽章，不能改。现在「当前图片」卡可见可改，批量菜单加/移也用它。 */
function tagById(tid) {
  return (S.project.tags || []).find((t) => t.id === tid) || null;
}

function pickTagsMulti(title, selectedIds) {
  return new Promise((resolve) => {
    const tags = S.project.tags || [];
    if (!tags.length) {
      UI.toast("项目还没有样本标签：先在「分组与标签」页添加", "warn", 3000);
      return resolve(null);
    }
    const sel = new Set(selectedIds || []);
    const mask = UI.el(`<div class="modal-mask"><div class="modal" role="dialog" aria-modal="true" aria-label="${UI.esc(title)}">
      <h3>${UI.esc(title)}</h3>
      <p class="muted" style="font-size:12px;margin:4px 0 8px">点标签切换选中，可多选；确定后按当前勾选生效。</p>
      <div class="row wrap" id="_tagPickChips" style="gap:6px">
        ${tags.map((t) => `<span class="chip ${sel.has(t.id) ? "on" : ""}" data-tid="${t.id}" role="checkbox"
             aria-checked="${sel.has(t.id)}" tabindex="0">
            <span class="dot" style="background:${UI.esc(t.color || "#94a3b8")}"></span>${UI.esc(t.name)}</span>`).join("")}
      </div>
      <div class="modal-actions">
        <button class="btn primary" data-v="__ok">确定</button>
        <button class="btn" data-v="__cancel">取消</button>
      </div></div></div>`);
    $("modalHost").appendChild(mask);
    const prevFocus = document.activeElement;
    const done = (v) => {
      document.removeEventListener("keydown", onKey, true);
      mask.remove();
      if (prevFocus && prevFocus.focus && document.contains(prevFocus)) prevFocus.focus();
      resolve(v === "__ok" ? [...sel] : null);
    };
    const toggle = (chip) => {
      const tid = chip.dataset.tid;
      if (sel.has(tid)) { sel.delete(tid); chip.classList.remove("on"); chip.setAttribute("aria-checked", "false"); }
      else { sel.add(tid); chip.classList.add("on"); chip.setAttribute("aria-checked", "true"); }
    };
    const onKey = (e) => {
      if (e.key === "Escape") { e.preventDefault(); e.stopImmediatePropagation(); done(null); return; }
      if (e.key === " " || e.key === "Enter") {
        const chip = e.target.closest && e.target.closest("#_tagPickChips .chip");
        if (chip) { e.preventDefault(); toggle(chip); return; }
      }
      if (e.key !== "Tab") return;
      const items = [...mask.querySelectorAll("button:not([disabled]), [tabindex='0']")];
      if (!items.length) return;
      const first = items[0], last = items[items.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    };
    document.addEventListener("keydown", onKey, true);
    mask.onclick = (e) => {
      if (e.target === mask) { done(null); return; }
      const chip = e.target.closest && e.target.closest("#_tagPickChips .chip");
      if (chip) { toggle(chip); return; }
      const v = e.target.dataset && e.target.dataset.v;
      if (v) done(v);
    };
    const okBtn = mask.querySelector("[data-v='__ok']");
    if (okBtn) okBtn.focus();
  });
}

function renderCurImageTags() {
  const host = $("curImageTags");
  if (!host) return;
  if (!S.curImage) { host.innerHTML = ""; return; }
  const tags = S.curImageTags || [];
  const chips = tags.map((tid) => {
    const t = tagById(tid);
    const label = t ? UI.esc(t.name) : "已删标签";
    const color = t ? UI.esc(t.color || "#94a3b8") : "#94a3b8";
    return `<span class="chip" title="点击 ✕ 从这张图移除该标签">
        <span class="dot" style="background:${color}"></span>${label}
        <button type="button" class="chip-x" data-rmtag="${tid}" aria-label="移除标签 ${label}">✕</button></span>`;
  }).join("");
  host.innerHTML = (chips || `<span class="muted" style="font-size:12px">这张图还没有标签</span>`)
    + `<button class="btn sm ghost" id="btnEditImageTags" title="勾选这张图应有的标签（整体覆盖）">编辑…</button>`;
  host.querySelectorAll("[data-rmtag]").forEach((btn) => {
    btn.onclick = async (e) => {
      e.stopPropagation();
      await saveCurImageTags((S.curImageTags || []).filter((x) => x !== btn.dataset.rmtag));
    };
  });
  const edit = host.querySelector("#btnEditImageTags");
  if (edit) edit.onclick = async () => {
    const picked = await pickTagsMulti(`「${S.curImage.orig_name}」的样本标签`, S.curImageTags || []);
    if (picked) await saveCurImageTags(picked);
  };
}

async function saveCurImageTags(tagIds) {
  if (!S.curImage) return;
  try {
    const r = await API.put(`/api/projects/${S.project.id}/images/${S.curImage.id}/tags`, { tags: tagIds });
    S.curImageTags = r.tags || [];
    // 列表缓存同步：徽章即时更新，不等下一次 loadImages
    const it = S.images.find((x) => x.id === S.curImage.id);
    if (it) it.tags = [...S.curImageTags];
    renderCurImageTags();
    // 局部刷新列表并保住滚动位置（整表重渲染会把滚动清零）
    const listEl = $("imgList");
    const st = listEl ? listEl.scrollTop : 0;
    renderImageList();
    if (listEl) listEl.scrollTop = st;
    UI.toast(S.curImageTags.length ? `已更新，这张图现有 ${S.curImageTags.length} 个标签`
                                   : "已清空这张图的标签", "success", 2200);
  } catch (e) { UI.toast(_errMsg(e), "error", 3600); }
}
$("btnSplit") && ($("btnSplit").onclick = async () => {
  const mode = await pickOne("自动划分模式：", [
    ["ungrouped", "① 仅划分未分组图片（默认，保护手工分组）"],
    ["stratified", "③ 按类别分层抽样（避免某类只在训练集）"],
    ["all", "② 全量重划分（覆盖手工分组！）"],
  ]);
  if (!mode) return;
  const seed = await UI.prompt({ title: "随机种子", text: "固定种子可保证两次划分结果完全一致", value: localStorage.getItem("al-seed") || "autolabel" });
  if (seed == null) return;
  localStorage.setItem("al-seed", seed);
  try {
    const r = await API.post(`/api/projects/${S.project.id}/split`,
      { mode, seed, ratios: [0.7, 0.2, 0.1], confirm_all: mode === "all" });
    UI.toast(`划分完成：train ${r.counts.train} / val ${r.counts.val} / test ${r.counts.test}${r.skipped ? `，跳过已分组 ${r.skipped}` : ""}`, "success", 5000);
    UI.toast(r.hint, "info", 6000);
    await loadImages(); renderGroupChips();
  } catch (e) { UI.toast(e.message, "error"); }
});

/* ---------- 画布工具 ---------- */
function setCanvasTool(tool) {
  document.querySelectorAll("#cvToolbar .tool").forEach((x) => x.classList.toggle("on", x.dataset.tool === tool));
  S.editor.setTool(tool);
  const st = $("cvStatus");
  if (st && typeof TOOL_HINTS !== "undefined" && TOOL_HINTS[tool]) st.textContent = TOOL_HINTS[tool];
  syncToolbarState();
}
/* ---------- 软刷新：存盘 → 记住界面 → 重载 → 原样还原 ----------
   页面卡住时用户想刷新，但浏览器原生刷新会：① 丢掉 800ms 防抖窗口内还没写盘的标注；
   ② 回到默认视图、关掉左右面板、丢掉当前图片/工具/选中/缩放/筛选。
   所以这里自己做一套：先把标注强制写盘，再把「人眼看得见的位置」拍成快照塞 sessionStorage，
   reload 后由 restoreSoftState() 逐个还原。标注本身不存快照 —— 从服务器重新读，天然不会过期。 */
const SOFT_STATE_KEY = "al-soft-state";
const SOFT_STATE_TTL = 180000;   // 快照 3 分钟内有效（超过就当用户已经换了心思，不还原）

function _uiVal(id) { const el = $(id); return el ? el.value : ""; }

/* 标记「这次 openView / openImage 是程序自己调的」（布局切换、软刷新还原），
   避免被误判成「用户在刷新后主动操作了」，从而把还原逻辑中途叫停。 */
function withSoftSelfCall(fn) {
  const prev = S._softSelfCall;
  S._softSelfCall = true;
  try { return fn(); } finally { S._softSelfCall = prev; }
}

function captureSoftState() {
  const ed = S.editor;
  const sc = (id) => { const el = $(id); return el ? Math.round(el.scrollTop) : 0; };
  const st = {
    t: Date.now(),
    projectId: S.project ? S.project.id : null,
    view: S.view,
    imageId: S.curImage ? S.curImage.id : null,
    tool: ed ? ed.tool : "select",
    activeClass: ed ? ed.activeClass : 0,
    sel: ed ? [...(ed.multi || [])] : [],
    selPrimary: ed ? ed.sel : null,
    filters: {
      fltGroup: _uiVal("fltGroup"), fltStatus: _uiVal("fltStatus"), fltTag: _uiVal("fltTag"),
      fltArchived: _uiVal("fltArchived"), fltSort: _uiVal("fltSort"), fltUnc: _uiVal("fltUnc"),
      fltName: _uiVal("fltName"),
    },
    zoom: ed ? { scale: ed.view.scale, tx: ed.view.tx, ty: ed.view.ty } : null,
    scroll: { imgList: sc("imgList"), viewHost: sc("viewHost"), annList: sc("annList") },
    drawer: { left: drawerOpen("left"), right: drawerOpen("right") },
  };
  try { sessionStorage.setItem(SOFT_STATE_KEY, JSON.stringify(st)); } catch (e) { /* 隐私模式忽略 */ }
  return st;
}

function takeSoftState() {
  let st = null;
  try {
    st = JSON.parse(sessionStorage.getItem(SOFT_STATE_KEY) || "null");
    sessionStorage.removeItem(SOFT_STATE_KEY);
  } catch (e) { return null; }
  if (!st || !st.t || Date.now() - st.t > SOFT_STATE_TTL) return null;
  return st;
}

/* 强制把内存里的标注写完：flushSave() 在 S.saving 时会立刻返回（只记下待存），
   所以还要等正在飞的那次请求收尾；整体有上限，卡死时不许把刷新按钮也一起卡住。 */
async function flushAllBeforeReload(maxMs) {
  const t0 = Date.now();
  for (let i = 0; i < 4; i++) {
    try {
      const ok = await Promise.race([flushSave(), new Promise((r) => setTimeout(() => r("timeout"), 1500))]);
      if (ok === false) return false;
    } catch (e) { /* 网络错误：交给下面的重试/兜底 */ }
    while (S.saving && Date.now() - t0 < maxMs) {
      await new Promise((r) => setTimeout(r, 100));
    }
    if (!S.saving && !_pendingSave) return true;
    if (Date.now() - t0 >= maxMs) break;
  }
  return !S.saving && !_pendingSave;
}

async function softReload() {
  if (S._softReloading) return;
  // 画布以外的视图：只就地刷新当前页（重建视图、重新拉取该页数据），不整页重载——
  // 整页重载哪怕有软还原兜底，观感也是被甩回最初页面；用户要求：刷当前页就停在当前页
  if (S.view && S.view !== "canvas" && VIEW_TITLES[S.view]) {
    const btn = $("btnSoftReload");
    if (btn) { btn.disabled = true; btn.classList.add("spin"); }
    try {
      buildView(S.view);                             // 各视图构建时自行重新拉取数据
      if (S.view === "images") await loadImages();   // 图片页：列表额外重拉一遍
      UI.toast("已刷新当前页", "info", 1500);
    } catch (e) { UI.toast(_errMsg(e), "error", 3600); }
    finally { if (btn) { btn.disabled = false; btn.classList.remove("spin"); } }
    return;
  }
  S._softReloading = true;
  const btn = $("btnSoftReload");
  if (btn) { btn.disabled = true; btn.classList.add("spin"); }
  captureSoftState();                       // 先拍一张：后面即使保存卡住，界面位置也还在
  UI.toast("正在保存标注并刷新…", "info", 2000);

  const saved = await flushAllBeforeReload(6000);
  if (!saved) {
    if (btn) { btn.disabled = false; btn.classList.remove("spin"); }
    S._softReloading = false;
    const go = await UI.confirm({
      title: "保存还没完成", danger: true, okText: "仍然刷新", cancelText: "再等等",
      text: "服务器还没确认最后一次保存。现在刷新，这期间改动的标注有可能丢失。\n"
          + "建议点「再等等」，或先看画布底部状态条是不是「已保存」。",
    });
    if (!go) return;
    S._softReloading = true;
    if (btn) { btn.disabled = true; btn.classList.add("spin"); }
  }
  captureSoftState();                       // 保存后滚动位置/选中可能变过，重拍一次
  // 硬刷新保留给排障（Ctrl+Shift+R / Ctrl+F5 不拦），这里用 replace 语义避免多一条历史
  location.reload();
}

async function restoreSoftState() {
  const st = takeSoftState();
  if (!st) return false;
  const t0 = S._bootAt || Date.now();
  // 还原是异步的（要拉项目/图片），期间用户可能已经自己点了导航或另一张图。
  // 基准取「本次页面开始加载的时刻」而不是「还原开始的时刻」：还原本身要排队，
  // 用户完全可能在这之前就点了（实测：刷新后立刻进设置页，被还原逻辑拽回画布）。
  // 一旦检测到这种人为操作，立刻停手 —— 还原逻辑绝不能把用户的操作拽回去。
  const aborted = () => (S._lastUserAct || 0) > t0;
  try {
    // 1) 项目（快照里的项目优先于「上次打开的项目」）
    if (st.projectId && (!S.project || S.project.id !== st.projectId)) {
      const sel = $("projectSelect");
      if (sel && [...sel.options].some((o) => o.value === st.projectId)) {
        sel.value = st.projectId;
        await openProject(st.projectId);
        if (aborted()) return true;
      }
    }
    if (!S.project) return false;

    // 2) 筛选：下拉先回填，再按它重拉列表（否则列表还是全量）
    const f = st.filters || {};
    Object.keys(f).forEach((id) => { const el = $(id); if (el) el.value = f[id] || ""; });
    await loadImages();
    if (aborted()) return true;

    // 3) 视图（精简模式下被屏蔽的视图按规矩回落画布）
    const wantView = VIEW_TITLES[st.view] ? st.view : "canvas";
    withSoftSelfCall(() => {
      if (isSlimUI() && !S.layoutLegacy && SLIM_HIDDEN_VIEWS.has(wantView)) openView("canvas", false);
      else openView(wantView, false);
    });
    // 4) 图片：标注从服务器重新读，保证和磁盘一致（不拿快照里的副本）
    const hasImg = st.imageId && (S.images || []).some((im) => im.id === st.imageId);
    if (hasImg) {
      await withSoftSelfCall(() => openImage(st.imageId));
      if (aborted()) return true;
      // 5) 工具 / 类别 / 选中
      if (st.tool) setCanvasTool(st.tool);
      if (Number.isInteger(st.activeClass) && S.editor.setSelectedClass) {
        S.editor.setSelectedClass(st.activeClass);
      }
      const alive = new Set((S.editor.anns || []).map((a) => a.id));
      const sel = (st.sel || []).filter((id) => alive.has(id));
      if (sel.length) {
        const primary = alive.has(st.selPrimary) ? st.selPrimary : sel[sel.length - 1];
        S.editor.setSelection(sel, primary);
        renderAnnList();
      }
      // 缩放 / 平移放到方法最后统一恢复：openImage 的 fit()、applyLayoutMode/setDrawer 触发的
      // _resize() 都会重算视图，提前设会被覆盖（实测提前设完只剩 fitScale）
    }

    // 7) 抽屉开合（两侧互斥，只按快照里打开的那一侧恢复）
    if (st.drawer) {
      if (st.drawer.left) setDrawer("left", true, false);
      else if (st.drawer.right) setDrawer("right", true, false);
      else { setDrawer("left", false, false); setDrawer("right", false, false); }
    }
    // 8) 滚动位置（等这一轮渲染落地再设，否则会被重排吃掉）
    await new Promise((r) => setTimeout(r, 80));
    const sc = st.scroll || {};
    if ($("imgList")) $("imgList").scrollTop = sc.imgList || 0;
    if ($("viewHost")) $("viewHost").scrollTop = sc.viewHost || 0;
    if ($("annList")) $("annList").scrollTop = sc.annList || 0;

    // 10) 缩放 / 平移：必须最后设。openImage 的 fit() 与 setDrawer → _resize() 的首次 fit
    //     都可能晚一帧发生，所以连续兜三帧，任一次被覆盖都会被下一次纠正。
    const z = st.zoom;
    if (z && Number.isFinite(z.scale) && z.scale > 0
        && Number.isFinite(z.tx) && Number.isFinite(z.ty)) {
      let tries = 0;
      const applyZoom = () => {
        const ed = S.editor;
        if (!ed || !S.curImage || aborted()) return;
        ed.view.scale = z.scale; ed.view.tx = z.tx; ed.view.ty = z.ty;
        ed.requestRender();
        ed.opts.onZoom && ed.opts.onZoom(ed.zoomPercent());
        if (++tries < 3) requestAnimationFrame(applyZoom);
      };
      applyZoom();
    }
    return true;
  } catch (e) {
    // 还原失败不能拦住用户：界面停在默认状态，但至少标注是服务器上的最新版
    console.warn("[soft-reload] 界面还原失败", e);
    UI.toast("界面还原没完成（标注未受影响）：" + (e.message || e), "warn", 5000);
    return false;
  } finally {
    S._softSelfCall = false;
  }
}

/* ---------- 全局快捷键 / 快捷键面板 ---------- */
function _isTyping(e) {
  const t = e.target;
  return !!t && ((typeof t.matches === "function" && t.matches("input, select, textarea")) || t.isContentEditable);
}
function _modalOpen() {
  return !!document.querySelector(".modal-mask:not(.hidden)");
}
function trapFocus(mask) {
  if (!mask || mask._alTrap) return;
  mask._alTrap = true;
  mask.addEventListener("keydown", (e) => {
    if (e.key !== "Tab") return;
    const items = [...mask.querySelectorAll(
      'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
    )].filter((el) => el.offsetParent !== null);
    if (!items.length) return;
    const first = items[0], last = items[items.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  });
}
/* 快捷键唯一真源：面板、需要时 tooltip 都从这里渲染，避免"代码里有、面板里没写" */
const SHORTCUTS = [
  { group: "工具", items: [
    ["V", "选择"],
    ["R", "矩形"],
    ["C", "椭圆"],
    ["P", "多边形"],
    ["E", "顶点编辑"],
    ["S", "智能圈选（SAM）"],
    ["B", "掩码画笔（Alt/右键拖动 = 橡皮擦）"],
    ["M", "移动画面"],
  ] },
  { group: "编辑", items: [
    ["Ctrl+C / Ctrl+V", "复制 / 粘贴标注"],
    ["Ctrl+A", "全选当前图标注"],
    ["Ctrl+Z / Ctrl+Y / Ctrl+Shift+Z", "撤销 / 重做"],
    ["Ctrl+点击 / Shift+点击", "多选 / 范围选择"],
    ["Alt+点击", "取已有标注的类别（画图工具下）"],
    ["Delete / Backspace", "删除选中（锁定项跳过，可 Ctrl+Z 撤销）"],
    ["L / Shift+L", "锁定 / 解锁"],
    ["1–9 / [ ]", "切换类别"],
    ["方向键 / Shift+方向键", "微移 1px / 10px"],
  ] },
  { group: "视图", items: [
    ["Space+拖拽", "平移画布"],
    ["滚轮", "以指针为中心缩放"],
    ["F / 0", "适配窗口"],
    ["+ / -", "放大 / 缩小"],
    ["PageUp / PageDown", "上一张 / 下一张图片"],
    ["Shift+PageUp / Shift+PageDown", "跳到上一张 / 下一张「未标注」的图"],
    ["N", "复制选中标注到下一张（保持相对位置）"],
    ["Ctrl+S", "立即保存当前图片"],
    ["F5 / Ctrl+R", "软刷新（先存盘，再回到同一张图、工具与缩放位置）"],
  ] },
  { group: "其它", items: [
    ["Enter", "确认 SAM / 闭合多边形"],
    ["Esc", "取消绘制 / 取消选中 / 关闭弹窗"],
    ["?", "打开 / 关闭这个面板"],
    ["Alt+← / Alt+→", "返回上一个 / 下一个视图（浏览器历史）"],
  ] },
];
function _kbd(str) {
  return String(str).split(" / ").map((combo) =>
    combo.split("+").map((k) => `<kbd>${UI.esc(k)}</kbd>`).join("+")).join(" / ");
}
function renderShortcutPanel() {
  const grid = document.querySelector("#shortcutModal .sc-grid");
  if (!grid) return;
  grid.innerHTML = SHORTCUTS.map((s) => `
    <section>
      <h4>${UI.esc(s.group)}</h4>
      <dl>${s.items.map(([k, d]) => `<dt>${_kbd(k)}</dt><dd>${UI.esc(d)}</dd>`).join("")}</dl>
    </section>`).join("");
}
function openShortcuts() {
  S._scPrevFocus = document.activeElement;
  const host = $("toasts");
  if (host) host.innerHTML = "";
  $("shortcutModal").classList.remove("hidden");
  const btn = $("scClose");
  if (btn) btn.focus();
}
function closeShortcuts(restoreFocus = true) {
  $("shortcutModal").classList.add("hidden");
  if (restoreFocus && S._scPrevFocus && S._scPrevFocus.focus) S._scPrevFocus.focus();
}
function stepImage(delta) {
  const ids = S.images.filter((im) => !im.archived).map((im) => im.id);
  if (!ids.length) return UI.toast("当前筛选结果里没有可打开的图片", "warn", 2200);
  let idx = S.curImage ? ids.indexOf(S.curImage.id) : -1;
  idx = idx < 0 ? (delta > 0 ? 0 : ids.length - 1) : (idx + delta + ids.length) % ids.length;
  const im = S.images.find((x) => x.id === ids[idx]);
  if (S.view !== "canvas") openView("canvas", false);
  openImage(ids[idx]).then(() =>
    UI.toast(`${idx + 1} / ${ids.length} · ${im ? im.orig_name : ""}`, "info", 1400));
}
/* 跳转到下一张/上一张「未标注」的图：单人标注时跳过已标图、专注还没标的。
   status === "none" 视为未标注；已预标注（yolo/api）也算「有标注」，不跳过。
   在当前筛选排序结果（S.images）里就近查找。 */
function stepUnannotated(delta) {
  const ids = S.images.filter((im) => !im.archived).map((im) => im.id);
  if (!ids.length) return UI.toast("当前筛选结果里没有图片", "warn", 2200);
  const cur = S.curImage ? ids.indexOf(S.curImage.id) : -1;
  const n = ids.length;
  // 从当前位置沿 delta 方向找第一个 status === "none" 的图
  for (let step = 1; step <= n; step++) {
    const idx = ((cur < 0 ? (delta > 0 ? 0 : n - 1) : cur) + delta * step + n * 100) % n;
    const im = S.images.find((x) => x.id === ids[idx]);
    if (im && im.status === "none") {
      if (S.view !== "canvas") openView("canvas", false);
      openImage(ids[idx]).then(() =>
        UI.toast(`未标注 · ${idx + 1} / ${n} · ${im.orig_name}`, "info", 1400));
      return;
    }
  }
  UI.toast("没有未标注的图了（当前筛选结果里都已标注）", "info", 2500);
}

/* 复制选中标注到下一张（保持相对位置）：序列同构场景一次按键完成 */
async function copyToNext() {
  if (!S.curImage) return UI.toast("还没有打开图片", "warn", 1800);
  if (!S.editor.selectedAnns().length) {
    return UI.toast("没有选中标注，先点选或 Ctrl+点击多选", "warn", 2600);
  }
  const ids = S.images.filter((im) => !im.archived).map((im) => im.id);
  const idx = ids.indexOf(S.curImage.id);
  if (idx < 0 || idx >= ids.length - 1)
    return UI.toast("已经是最后一张图（按当前列表排序），没有下一张可复制", "info", 2400);
  const srcN = S.editor.selectedAnns().length;
  const dst = S.images.find((x) => x.id === ids[idx + 1]);
  S.editor.copySelection();
  await openImage(ids[idx + 1]);
  S.editor.pasteClipboard();
  // 目标图名进提示：避免「下一张到底是哪张」的歧义（按列表排序而非上传顺序）
  UI.toast(`已复制 ${srcN} 个标注到「${dst ? dst.orig_name : "下一张"}」`, "success", 2400);
}

function bindGlobalShortcuts() {
  renderShortcutPanel();
  if ($("btnSoftReload")) $("btnSoftReload").onclick = () => softReload();
  $("scClose").onclick = () => closeShortcuts();
  $("shortcutModal").onclick = (e) => { if (e.target === $("shortcutModal")) closeShortcuts(); };
  $("shortcutModal").addEventListener("keydown", (e) => {
    if (e.key === "Tab") { e.preventDefault(); $("scClose").focus(); }
  });
  ["importModal", "autoModal", "moreSheet", "tunnelModal", "forgotModal",
   "securityModal", "isolationModal", "simModal"].forEach((id) => trapFocus($(id)));

  // 自定义弹窗的 Esc：捕获阶段先处理，避免同时触发画布的取消绘制
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!$("shortcutModal").classList.contains("hidden")) {
      e.preventDefault(); e.stopPropagation(); closeShortcuts(); return;
    }
    if (!$("moreSheet").classList.contains("hidden")) {
      e.preventDefault(); e.stopPropagation(); $("moreClose").click(); return;
    }
    if (!$("importModal").classList.contains("hidden")) {
      e.preventDefault(); e.stopPropagation();
      if (S.imp.taskId) {
        UI.toast("导入仍在进行：关闭窗口不会停止后台任务", "info", 4000);
        return;
      }
      $("importModal").classList.add("hidden");
      return;
    }
    if (!$("autoModal").classList.contains("hidden")) {
      e.preventDefault(); e.stopPropagation();
      $("autoModal").classList.add("hidden");
      return;
    }
    // 相似检索弹窗此前漏了 Esc：其它弹窗都能 Esc 关，只有它得去点按钮
    if (!$("simModal").classList.contains("hidden")) {
      e.preventDefault(); e.stopPropagation(); $("simOk").click(); return;
    }
    // 待恢复区（隔离区）同样只有 ✕/关闭按钮，补 Esc
    if (!$("isolationModal").classList.contains("hidden")) {
      e.preventDefault(); e.stopPropagation(); $("isoOk").click(); return;
    }
    if (!$("tunnelModal").classList.contains("hidden")) {
      e.preventDefault(); e.stopPropagation(); $("tunnelOk").click(); return;
    }
    if (!$("forgotModal").classList.contains("hidden")) {
      e.preventDefault(); e.stopPropagation(); $("fpClose").click(); return;
    }
    if (!$("securityModal").classList.contains("hidden")) {
      e.preventDefault(); e.stopPropagation(); $("secClose").click();
    }
  }, true);

  window.addEventListener("keydown", (e) => {
    const mod = e.ctrlKey || e.metaKey;
    // 软刷新：F5 / Ctrl+R 不再走浏览器硬刷新（会丢未保存标注 + 界面状态），
    // 换成「存盘 → 拍界面快照 → 重载 → 原样还原」。
    // Shift/Ctrl+F5 与 Ctrl+Shift+R 不拦，留给排障用的硬刷新。
    if ((e.key === "F5" || (mod && !e.shiftKey && e.key.toLowerCase() === "r"))) {
      e.preventDefault();
      softReload();
      return;
    }
    // Ctrl+S 在任何输入框里都应该保存，不能弹出浏览器的「另存网页」
    if (mod && e.key.toLowerCase() === "s") {
      e.preventDefault();
      if (!S.curImage) return UI.toast("还没有打开图片", "warn", 1800);
      // 与画布保存按钮同一心智：SAM 待确认预览先自动确认，不要求额外按 Enter
      try {
        if (S.editor && S.editor.tool === "sam" && S.editor._sam && S.editor._sam.polygon) {
          S.editor.commitSam();
        }
      } catch (_) { /* 自动确认失败不阻断保存 */ }
      // flushSave 返回值：true=已写盘 / false=失败 / "queued"=接力保存中 / null=无改动
      flushSave().then((ok) => {
        if (ok === false) return UI.toast("保存失败，请重试", "error", 4000);
        if (ok === true) return UI.toast("已保存当前图片", "success", 1400);
        if (ok === "queued") return UI.toast("正在保存…", "info", 1400);
        return UI.toast("无改动，已是最新", "info", 1400);
      }).catch(() => UI.toast("保存失败", "error", 4000));
      return;
    }
    if (_isTyping(e) || e.altKey) return;
    if (e.key === "?" || e.key === "？" || (e.key === "/" && e.shiftKey)) {
      e.preventDefault();
      if (!$("shortcutModal").classList.contains("hidden")) closeShortcuts();
      else if (!_modalOpen()) openShortcuts();
      return;
    }
    if (_modalOpen()) return;
    if (mod && e.key.toLowerCase() === "a") {
      e.preventDefault();
      if (!S.curImage || !S.editor.anns.length) return UI.toast("当前图没有标注", "warn", 1800);
      if (S.view !== "canvas") openView("canvas", false);
      const ids = S.editor.anns.map((a) => a.id);
      S.editor.setSelection(ids, ids[ids.length - 1]);
      UI.toast(`已全选 ${ids.length} 个标注`, "info", 1400);
      return;
    }
    if (S.view !== "canvas") return;   // 视图页里画布是隐藏的，翻图/缩放快捷键不生效
    if (e.key === "PageDown" || e.key === "PageUp") {
      e.preventDefault();
      if (e.shiftKey) {
        // Shift+PageDown/PageUp：跳过已标图，直接跳下一张/上一张未标注图
        stepUnannotated(e.key === "PageDown" ? 1 : -1);
      } else {
        stepImage(e.key === "PageDown" ? 1 : -1);
      }
      return;
    }
    if (!mod && (e.key === "n" || e.key === "N")) {
      e.preventDefault();
      copyToNext();
      return;
    }
    if (e.key === "0") { e.preventDefault(); S.editor.fit(); return; }
    if (e.key === "+" || e.key === "=" || e.key === "Add" ||
        e.key === "-" || e.key === "Subtract") {
      if (!S.editor.img) return;
      e.preventDefault();
      const factor = (e.key === "-" || e.key === "Subtract") ? 1 / 1.2 : 1.2;
      S.editor.zoomTo((S.editor.view.scale * factor) / S.editor.view.fitScale,
                      S.editor.cssW / 2, S.editor.cssH / 2);
      return;
    }
  });
}

/* 工具条状态：撤销/重做有没有货、画图类工具在没有图片时禁用 */
const TOOL_HINTS = {
  select: "选择：点标注选中 · 拖拽移动 · 拖动控制点改大小",
  rect: "矩形：在画布上按住拖出框（R）",
  ellipse: "椭圆：按住拖出椭圆/圈（C）",
  polygon: "多边形：逐点单击，回到首点或 Enter 闭合，退格删除上一个点（P）",
  edit: "顶点编辑：点顶点/边中点拖动；单击顶点可选中（红色圈），再点工具栏「删除点」或退格删除（E）",
  sam: "智能圈选：点目标中心出掩码，Alt+点=负样本，Enter 确认（S）",
  move: "移动画布：按住拖动，或用空格临时平移（M）",
  delete: "删除：点一下要删的标注（Del 也可删选中项）",
};
function syncToolbarState() {
  const ed = S.editor;
  if (!ed) return;
  const hasImg = !!S.curImage;

  // 画布空态：已按用户要求关闭，不再显示「还没有打开图片」提示
  const emptyCard = $("cvEmpty");
  if (emptyCard) emptyCard.hidden = true;
  const hasAnn = !!(ed.anns && ed.anns.length);
  // 画布可见保存按钮：标完一张点一下立即落盘（自动保存之外的双保险）。
  // 用户心智：「点保存 = 画布上看到的全都要存」。SAM 待确认的预览先自动确认，
  // 不要求额外按 Enter（实测这个心智差导致过丢标注）。
  // 按返回值如实提示——没改动就说没改动，不再无条件弹「已保存」误导用户。
  $("btnCvSave") && ($("btnCvSave").onclick = async () => {
    try {
      if (S.editor && S.editor.tool === "sam" && S.editor._sam && S.editor._sam.polygon) {
        S.editor.commitSam();
      }
    } catch (_) { /* 自动确认失败不阻断保存 */ }
    const ok = await flushSave();
    if (ok === true) { UI.toast("已保存", "success", 1500); return; }
    if (ok === "queued") { UI.toast("正在保存…", "info", 1500); return; }
    if (ok === false) return;   // flushSave 内部已提示具体原因（冲突/失败/取消清空）
    // ok === null：内存基线一致。但基线可能被异常会话污染（历史实测丢标注），
    // 磁盘才是真相——手动保存是用户的明确意志，与服务器对账，不一致按画布强制落盘。
    try {
      const d = await API.get(`/api/projects/${S.project.id}/images/${S.curImage.id}`);
      const canvas = S.editor.getAnnotations();
      if (canon(d.annotations) === canon(canvas)) {
        S.curVersion = d.version;   // 顺手对齐服务器版本
        UI.toast("画布与已保存内容一致，没有需要保存的改动", "info", 2200);
        return;
      }
      const doPut = async () => API.put(
        `/api/projects/${S.project.id}/images/${S.curImage.id}/annotations`,
        { version: d.version, annotations: canvas });
      let r;
      try {
        r = await doPut();
      } catch (e) {
        if (e.code !== "clear_confirm_needed") throw e;
        const yes = await UI.confirm({
          title: "确认清空这张图的标注？",
          text: e.message + "。此操作可用 Ctrl+Z 撤回，上一版也会自动留档。",
          okText: "确认清空", danger: true,
        });
        if (!yes) { UI.toast("已取消：磁盘上的标注原样保留", "warn", 4000); return; }
        r = await API.put(`/api/projects/${S.project.id}/images/${S.curImage.id}/annotations`,
          { version: d.version, annotations: canvas, confirm_clear: true });
      }
      S.curVersion = r.version;
      S.curAnnotations = canvas;
      UI.toast(`检测到保存基线异常，已按画布内容强制保存（${canvas.length} 个标注）`, "success", 3000);
    } catch (e) {
      UI.toast("对账保存失败：" + (e.message || "未知错误"), "error", 4000);
    }
  });
  // 上一张 / 下一张：复用 stepImage，避免每次切到侧栏点图片
  $("btnCvPrev") && ($("btnCvPrev").onclick = () => stepImage(-1));
  $("btnCvNext") && ($("btnCvNext").onclick = () => stepImage(1));
  const undo = $("btnUndo"), redo = $("btnRedo");
  if (undo) {
    undo.disabled = !ed.undoStack.length;
    undo.title = undo.disabled ? "撤销 (Ctrl+Z)：暂无可撤销的操作" : "撤销 (Ctrl+Z)";
  }
  if (redo) {
    redo.disabled = !ed.redoStack.length;
    redo.title = redo.disabled ? "重做 (Ctrl+Y)：暂无可重做的操作" : "重做 (Ctrl+Y)";
  }
  // 删除点按钮：选中了某个顶点、或正在绘制多边形时可用
  const undoPt = $("btnUndoPoint");
  if (undoPt) {
    const drawingPoly = !!(ed._drawing && ed._drawing.type === "polygon" && ed._drawing.pts.length > 0);
    const hasSelVertex = !!(ed._selVertex && ed._selVertex.ann && ed._selVertex.ann.data && ed._selVertex.ann.data.polygon);
    const canDel = drawingPoly || hasSelVertex;
    undoPt.disabled = !canDel;
    undoPt.classList.toggle("on", !!(drawingPoly && ed.ptDelMode));
    undoPt.title = drawingPoly && ed.ptDelMode
      ? `点删除模式：点哪个已画的点就删哪个（再按一次或 Esc 退出，剩 ${ed._drawing.pts.length} 个点）`
      : hasSelVertex
        ? "删除选中的这个顶点（红色高亮圈）"
        : (drawingPoly
          ? "点删除模式开关：按一下，之后点哪个已画的点就删哪个（退格键仍=删最后一个）"
          : "顶点编辑模式下点击某个顶点可选中它，再点这里删除");
  }
  const samDown = !!(S.sam && S.sam.available === false);
  document.querySelectorAll("#cvToolbar .tool[data-tool]").forEach((b) => {
    const t = b.dataset.tool;
    const needImg = t !== "select" && t !== "move";
    const needAnn = t === "edit" || t === "delete";
    const off = (needImg && !hasImg) || (needAnn && !hasAnn) || (t === "sam" && samDown);
    b.disabled = off;
    if (off) {
      b.title = samDown && t === "sam"
        ? "分割模型不可用：" + ((S.sam && S.sam.hint) || "缺少权重")
        : (needImg ? "先打开一张图片再用这个工具" : "这张图还没有标注");
    } else {
      b.title = b.dataset.tool === "select" ? "选择 (V)" :
        b.dataset.tool === "rect" ? "矩形 (R)" :
        b.dataset.tool === "ellipse" ? "椭圆/圈 (C)" :
        b.dataset.tool === "polygon" ? "多边形 (P)" :
        b.dataset.tool === "edit" ? "顶点编辑 (E)" :
        b.dataset.tool === "sam" ? "智能圈选 (S)：点一下目标出掩码" :
        b.dataset.tool === "mask" ? "掩码画笔 (B)：Alt+拖动 或 右键拖动 = 橡皮擦" :
        b.dataset.tool === "move" ? "移动画布 (Space / M)" : "删除标注 (Del)";
    }
  });
}
function bindCanvasTools() {
  document.querySelectorAll("#cvToolbar .tool[data-tool]").forEach((b) => {
    if (!b.dataset.tool) return;
    b.onclick = () => setCanvasTool(b.dataset.tool);
  });
  if ($("btnUndo")) $("btnUndo").onclick = () => {
    S.editor.undo();
    syncToolbarState();
  };
  if ($("btnRedo")) $("btnRedo").onclick = () => {
    S.editor.redo();
    syncToolbarState();
  };
  if ($("btnUndoPoint")) {
    // 正在画多边形：按一下 = 进入/退出「点删除模式」——点哪个已画的点就删哪个，
    // 模式常开直到再按一次 / Esc / 闭合多边形；
    // 顶点编辑下选中了顶点：保持旧逻辑，按一下删选中的顶点。
    $("btnUndoPoint").onclick = () => {
      const ed = S.editor;
      if (ed._drawing && ed._drawing.type === "polygon" && ed._drawing.pts.length > 0) {
        ed.ptDelMode = !ed.ptDelMode;
        UI.toast(ed.ptDelMode
          ? "点删除模式：点哪个已画的点就删哪个；再按一次本键或 Esc 退出"
          : "已退出点删除模式", "info", 2600);
        syncToolbarState();
        return;
      }
      if (ed.removePoint()) syncToolbarState();
    };
  }
  // 标注列表（右栏）右键菜单：复制 / 锁定·解锁 / 删除（容器级委托，行重渲染不用重绑）
  const annHost = $("annList");
  if (annHost) {
    annHost.addEventListener("contextmenu", (e) => {
      const row = e.target.closest && e.target.closest(".ann-item");
      if (!row) return;
      e.preventDefault();
      const ann = S.editor.anns.find((a) => a.id === row.dataset.aid);
      if (!ann) return;
      UI.ctxMenu([
        { label: "复制标注", action: () => { S.editor.setSelection([ann.id], ann.id); S.editor.copySelection(); } },
        { label: ann.locked ? "解锁标注" : "锁定标注", action: () => { S.editor.setSelection([ann.id], ann.id); S.editor.toggleLock(!ann.locked); } },
        { sep: true },
        { label: "删除标注", danger: true, action: () => S.editor.deleteAnn(ann.id) },
      ], e.clientX, e.clientY);
    });
  }
  const sel = document.querySelector('#cvToolbar .tool[data-tool="select"]');
  if (sel) sel.classList.add("on");
  // 键盘快捷键（工具栏 title 里已声明 V/R/C/P/E，之前完全没实现）
  const TOOL_KEYS = { v: "select", r: "rect", c: "ellipse", p: "polygon", e: "edit",
                      s: "sam", b: "mask", m: "move" };
  window.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (_modalOpen() || _isTyping(e)) return;
    if (S.view !== "canvas") return;
    const t = TOOL_KEYS[e.key.toLowerCase()];
    if (!t) return;
    const btn = document.querySelector(`#cvToolbar .tool[data-tool="${t}"]`);
    if (btn && btn.disabled) { UI.toast(btn.title, "warn", 2200); return; }
    setCanvasTool(t);
  });
  // 掩码画笔尺寸（屏幕像素）
  if ($("brushSize")) {
    $("brushSize").oninput = (e) => {
      $("brushSizeV").textContent = e.target.value;
      S.editor.setBrush(+e.target.value);
      localStorage.setItem("al-brush", e.target.value);
    };
    $("brushSize").value = String(Number(localStorage.getItem("al-brush") || 24));
    $("brushSizeV").textContent = $("brushSize").value;
    // S.editor 在 boot 里晚于本函数创建，真正的 setBrush 在编辑器创建后回放
  }
  // 橡皮擦开关：开启后掩码画笔涂抹即擦除（Alt/右键拖动也可临时擦除）
  const eraseBtn = $("brushErase");
  if (eraseBtn) {
    eraseBtn.onclick = () => {
      const on = !eraseBtn.classList.contains("on");
      eraseBtn.classList.toggle("on", on);
      eraseBtn.setAttribute("aria-pressed", String(on));
      if (S.editor) S.editor.setBrushErase(on);
      localStorage.setItem("al-brush-erase", on ? "1" : "0");
      if (on && S.editor && S.editor.tool !== "mask") {
        // 橡皮擦只在掩码画笔工具下生效：别的工具下开着等于没开（用户会以为擦除坏了）
        setCanvasTool("mask");
        UI.toast("橡皮擦已开启：已切到掩码画笔，涂抹即擦除掩码", "info", 2400);
      } else {
        UI.toast(on ? "橡皮擦已开启：涂抹即擦除掩码" : "已切回画笔：涂抹即添加掩码", "info", 1800);
      }
    };
  }
  UI.bindSwitch($("swNumbering"), true, (v) => S.editor.setConfig({ numbering: v }));
  const cont = localStorage.getItem("al-continuous") !== "0";
  UI.bindSwitch($("swContinuous"), cont, (v) => {
    localStorage.setItem("al-continuous", v ? "1" : "0");
    S.editor.setConfig({ continuous: v });
    UI.toast(v ? "连续标注：画完保持当前工具" : "连续标注已关闭：画完切回选择工具", "info", 2000);
  });
  $("numSize").oninput = (e) => { $("numSizeV").textContent = e.target.value; S.editor.setConfig({ numSize: +e.target.value }); };
  $("numberingMode").onchange = async (e) => {
    S.editor.setConfig({ mode: e.target.value });
    if (!S.project) return;
    try {
      await API.patch(`/api/projects/${S.project.id}`,
        { numbering: { mode: e.target.value, counter: 0 } });
      // 本地状态同步：否则界面切了、S.project 还是旧值，要刷新才一致
      S.project.numbering = S.project.numbering || {};
      S.project.numbering.mode = e.target.value;
      UI.toast(`编号策略已切换为「${e.target.value === "global" ? "全局连续" : "单图重置"}」并保存`, "info", 2000);
    } catch (err) { UI.toast("编号策略保存失败：" + err.message, "error"); }
  };
  $("cvStatus").textContent = "滚轮缩放 · 空格拖拽平移 · F 适配窗口";
  syncToolbarState();
}
function showGestureHintOnce() {
  if (localStorage.getItem("al-gesture-hint")) return;
  localStorage.setItem("al-gesture-hint", "1");
  UI.toast("手机操作提示：双指缩放/平移；画布工具条在底部；顶点按住拖动即可编辑", "info", 6000);
}

/* ---------- 预标注 ---------- */
function bindPredict() {
  document.querySelectorAll('.tab[data-subtab]').forEach((t) => {
    t.onclick = () => {
      document.querySelectorAll('.tab[data-subtab]').forEach((x) => x.classList.remove("on"));
      t.classList.add("on");
      document.querySelectorAll("[data-subtab-body]").forEach((b) =>
        b.classList.toggle("hidden", b.dataset.subtabBody !== t.dataset.subtab));
    };
  });
  $("yoloConf").oninput = (e) => { $("yoloConfV").textContent = e.target.value; };
  if ($("yoloMaskOut")) {
    $("yoloMaskOut").onchange = (e) => setMaskOut(e.target.checked);
    syncMaskOutUI();
  }
  $("yoloIou").oninput = (e) => { $("yoloIouV").textContent = (+e.target.value).toFixed(2); };
  $("btnReloadWeights").onclick = async () => {
    await loadWeights();
    const n = ($("yoloWeights").options || []).length;
    UI.toast(n && $("yoloWeights").value ? `已刷新权重列表（${n} 个）` : "没找到 .pt 权重：可用 download_weights.py 下载",
      n ? "success" : "warn", 2600);
  };
  $("yoloWeights").onchange = () => {
    const c = $("yoloCustomPath");
    if (c && c.value.trim()) {   // 用户改用下拉 → 清掉会静默覆盖它的自定义路径
      c.value = "";
      UI.toast("已改用下拉选中的权重（自定义路径框已清空）", "info", 2600);
    }
    loadYoloNames();
  };
  /* 自定义路径框支持回车立即生效（原来必须失焦才触发, 容易以为没反应） */
  if ($("yoloCustomPath")) {
    $("yoloCustomPath").addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); loadYoloNames(); }
    });
  }
  /* 「浏览…」：弹系统文件选择框选 .pt，选完直接填路径并读类别 —— 不用再手打绝对路径 */
  if ($("btnBrowseWeightFile")) {
    $("btnBrowseWeightFile").onclick = async () => {
      try {
        const r = await API.post("/api/weights/browse", { initial: (S.weightsDir || "") });
        if (r && r.ok && r.path) {
          $("yoloCustomPath").value = r.path;
          UI.toast("已选择：" + r.path.split(/[\\/]/).pop(), "success", 2400);
          loadYoloNames();
        } else if (r && r.path) {
          UI.toast(r.hint || "所选的不是 .pt 文件", "warn", 4000);
        }
      } catch (e) { UI.toast(e.message || "选择框不可用，可手动输入路径", "warn", 4000); }
    };
  }
  /* 「📂 打开权重目录」：去这个目录放/换 .pt 最省事 */
  if ($("btnOpenWeightsDir")) {
    $("btnOpenWeightsDir").onclick = () => {
      if (!S.weightsDir) return UI.toast("权重目录未知（列表未加载）", "warn", 2600);
      openFolderApi(S.weightsDir);
    };
  }
  // 权重与接口配置的加载在登录成功后进行（enterApp），避免登录前白打 401
  UI.guard($("btnPredictYolo"), runPredictYolo);
  UI.guard($("btnPredictApi"), runPredictApi);
  UI.guard($("btnSaveApi"), saveApiSettings);
  bindApiPresets();
  // 开放词表
  $("ovConf").oninput = (e) => { $("ovConfV").textContent = e.target.value; };
  $("btnOvAddRow").onclick = () => {
    S.ovPrompts.push({ text: "", class_id: S.classes.length ? S.classes[0].id : null });
    renderOvMap();
  };
  $("ovMode").onchange = () => { saveOvConfig().catch(() => {}); };
  UI.guard($("btnPredictOpen"), runPredictOpenVocab);
  UI.guard($("btnOvDownload"), downloadOvWeights);
}

async function downloadOvWeights() {
  let r;
  try {
    r = await API.post("/api/weights/download", { name: "yolov8s-worldv2.pt" });
  } catch (e) { return UI.toast(e.message + (e.hint ? "：" + e.hint : ""), "error", 5000); }
  if (r.already) {
    await loadWeights();
    await loadOpenVocab();
    return UI.toast("权重已存在，可直接使用", "success");
  }
  trackTask(r.task_id, "下载开放词表权重（约 25MB）", async () => {
    await loadWeights();
    await loadOpenVocab();
  });
}

/* ---------- 分析页（看板 + 主动学习） ---------- */
function bindAnalysis() {
  UI.guard($("btnAlScan"), runAlScan);
  $("btnAlCancel").onclick = async () => {
    if (!S.alTaskId) return;
    try {
      await API.post(`/api/tasks/${S.alTaskId}/cancel`, {});
      $("alStatus").textContent = "已请求取消，等待当前图片处理完…";
    } catch (e) { UI.toast("取消失败：" + e.message, "error"); }
  };
  $("btnAlUneval").onclick = () => {
    $("fltSort").value = "uncertainty";
    $("fltUnc").value = "unevaluated";
    loadImages();
    UI.toast("已筛选：未评估的图片（按优先标注顺序）", "info", 2600);
  };
  $("btnAlHigh").onclick = () => {
    $("fltSort").value = "uncertainty";
    $("fltUnc").value = "high";
    loadImages();
    UI.toast("已筛选：不确定度 ≥ 0.7 的图片", "info", 2600);
  };
  $("btnAlAll").onclick = () => {
    $("fltUnc").value = "";
    $("fltSort").value = "name_asc";   // 恢复默认：按编号/文件名升序
    loadImages();
  };
  $("alSource").onchange = () => {
    $("alWeights").disabled = $("alSource").value !== "local";
  };
}
async function loadWeights() {
  try {
    const r = await API.get("/api/weights");
    S.weights = r.weights;
    S.weightsDir = r.weights_dir || "";
    if ($("yoloWeightsDirLabel")) $("yoloWeightsDirLabel").textContent = S.weightsDir ? "权重目录：" + S.weightsDir : "";
    const usable = r.weights.filter((w) => w.kind === "yolo" || w.kind === "seg" || !w.kind);
    $("yoloWeights").innerHTML = usable.map((w) =>
      `<option value="${UI.esc(w.path)}">${UI.esc(w.name)}（${w.size}）</option>`).join("")
      || `<option value="">（未发现 .pt 权重，请运行 download_weights.py）</option>`;
    fillAlWeights();
    const ov = $("ovWeights");
    if (ov) {
      // YOLOE 权重排前面当默认（输出框 + 掩码，能力是 YOLO-World 的超集）
      const world = r.weights.filter((w) => w.kind === "world" || w.kind === "yoloe"
                                             || /world|yoloe/i.test(w.name))
                          .sort((a, b) => (b.kind === "yoloe") - (a.kind === "yoloe"));
      const prefer = world.find((w) => w.kind === "yoloe");
      ov.innerHTML = (prefer
        ? `<option value="${UI.esc(prefer.path)}">${UI.esc(prefer.name)}（${prefer.size}，推荐）</option>`
        : `<option value="">（默认 yolov8s-worldv2.pt）</option>`) +
        world.filter((w) => w !== prefer)
             .map((w) => `<option value="${UI.esc(w.path)}">${UI.esc(w.name)}（${w.size}）</option>`).join("");
    }
    updateAutoEntry();
    // 权重列表就绪后顺手把「模型类别」读出来：
    // 不主动读的话，映射区一直是空白的，用户既不知道有映射这回事，也没法提前建类别
    if ($("yoloWeights") && $("yoloWeights").value) loadYoloNames();
  } catch (e) {
    // 读取失败别套用"未发现权重"的文案误导用户去跑下载脚本（审计 #10）
    const opt = `<option value="">（权重列表读取失败：${UI.esc(_errMsg(e))}）</option>`;
    if ($("yoloWeights")) $("yoloWeights").innerHTML = opt;
    if ($("alWeights")) $("alWeights").innerHTML = opt;
    if ($("ovWeights")) $("ovWeights").innerHTML = opt;
    console.warn("[weights] 列表读取失败", e);
  }
}
/* 自定义权重路径：填完（失焦/回车）也自动读模型类别并建标签，与下拉选择行为一致 */
if ($("yoloCustomPath")) {
  $("yoloCustomPath").addEventListener("change", () => { if ($("yoloCustomPath").value.trim()) loadYoloNames(); });
}
/* 画布右栏「自动标注」入口：把当前接入状态直接写在卡上，找不到按钮的问题不再发生 */
function updateAutoEntry() {
  const badge = $("autoModelBadge");
  const hint = $("autoModelHint");
  if (!badge || !hint) return;
  const ws = (S.weights || []).filter((w) => w.kind === "yolo" || w.kind === "seg" || !w.kind);
  const hasApi = !!(S.apiBase || "").trim();
  const parts = [];
  if (ws.length) parts.push(`本地权重 ${ws.length} 个`);
  if (hasApi) parts.push("VL API");
  badge.textContent = parts.length ? parts.join(" · ") : "未接入";
  hint.textContent = parts.length
    ? `已接入：${parts.join(" · ")}。点「自动标注…」选来源和范围。`
    : "还没接入模型：点「模型接入 →」选权重或填 VL API，再回来自动标注。";
}
/* 预标注输出形态：polygon（默认可编辑）/ mask（像素级，保留孔洞与碎片）。
   按项目记忆——构件分割与稠密匹配要 mask，普通框标注用 polygon 更省。 */
function maskOutKey() { return "al-mask-out-" + (S.project ? S.project.id : ""); }
function getMaskOut() {
  try { return localStorage.getItem(maskOutKey()) === "1"; } catch (e) { return false; }
}
function setMaskOut(v) {
  try { localStorage.setItem(maskOutKey(), v ? "1" : "0"); } catch (e) { /* 隐私模式忽略 */ }
  syncMaskOutUI();
}
function syncMaskOutUI() {
  const on = getMaskOut();
  ["yoloMaskOut", "autoMaskOut"].forEach((id) => { const el = $(id); if (el) el.checked = on; });
}
function maskOutShape() { return getMaskOut() ? "mask" : "polygon"; }

/* ---------- 通用小工具：复制到剪贴板 / 在资源管理器打开文件夹 ---------- */
async function copyTextToClipboard(text) {
  try {
    await navigator.clipboard.writeText(text);          // localhost 属安全上下文, 直接可用
    UI.toast("已复制：" + text.slice(0, 60) + (text.length > 60 ? "…" : ""), "success", 2400);
  } catch (e) {
    // 兜底：临时选区复制（避开非安全上下文/权限被拒）
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.cssText = "position:fixed;opacity:0";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch (e2) { ok = false; }
    ta.remove();
    if (ok) UI.toast("已复制：" + text.slice(0, 60) + (text.length > 60 ? "…" : ""), "success", 2400);
    else UI.toast("复制失败，请手动选中文本复制", "warn", 3000);
  }
}
async function openFolderApi(path) {
  try {
    const r = await API.post("/api/data-location/open", { path });
    if (r && r.ok) UI.toast("已在资源管理器打开", "success", 2000);
    else UI.toast((r && r.hint) || "无法打开资源管理器", "warn", 3000);
  } catch (e) { UI.toast(e.message || "打开失败", "warn", 3000); }
}

/* 统一裁决用哪个权重路径：
   - 自定义框非空 → 优先它（保持原有优先级）；
   - 但不以 .pt 结尾时判定为手滑（比如只填了目录名），明确提示「哪个框」的问题，
     并自动回落到下拉选中值，不再让页面被打回 400 而卡死。 */
function resolveYoloPath() {
  const customEl = $("yoloCustomPath");
  const custom = (customEl && customEl.value.trim()) || "";
  const sel = $("yoloWeights");
  const picked = (sel && sel.value) || "";
  if (custom) {
    if (/\.pt$/i.test(custom)) return { path: custom, from: "自定义路径" };
    if (picked) {
      const shown = sel.selectedOptions[0] ? sel.selectedOptions[0].text : picked;
      UI.toast(`自定义权重路径无效（需为完整 .pt 文件路径）：已自动改用下拉选中的「${shown}」`, "warn", 5000);
      return { path: picked, from: "下拉选择" };
    }
    UI.toast("自定义权重路径无效（需为完整 .pt 文件路径），下拉框也未选权重", "warn", 5000);
    return null;
  }
  return picked ? { path: picked, from: "下拉选择" } : null;
}

async function loadYoloNames() {
  const pick = resolveYoloPath();
  const path = pick ? pick.path : "";
  if (!path) { S.yoloNames = []; return; }
  // enterApp 与 openProject 启动期各调一次，并发时两次请求都会算出「缺 14 类」，
  // 各自 POST 建类 → 弹两次 toast。同一路径只保留一个在跑的 promise，后来者直接复用。
  if (S._yoloNamesBusy && S._yoloNamesBusyPath === path) return S._yoloNamesBusy;
  S._yoloNamesBusyPath = path;
  S._yoloNamesBusy = (async () => {
    try {
      const r = await API.get("/api/weights/names?path=" + encodeURIComponent(path));
      S.yoloNames = r.names;
      reportMissingModelClasses(r.names);   // 只统计缺口并提示，绝不自动写项目类别
      renderYoloMapping();
    } catch (e) { UI.toast(e.message, "warn"); S.yoloNames = []; }
    finally { S._yoloNamesBusy = null; S._yoloNamesBusyPath = null; }
  })();
  return S._yoloNamesBusy;
}

/* 权重里的模型类别 → 项目标签。

   ⚠ 这里**只统计、不写库**（2026-11-10 修复）。
   旧实现是「缺的自动创建」，而它被 openProject() → loadYoloNames() 一路带起来：
   只要顶栏权重下拉里有值，**每次打开项目都会把该模型的全部类别静默灌进当前项目**
   （直接 API.post，连确认框都不弹）。审计日志里表现为「程序启动后 4~5 秒出现
   class_import +14」，用户什么都没做，类别却凭空多出另一个项目的 14 个标签 ——
   这既解释了反复删反复回来的循环，也是一直被误判为「手滑点到从项目复制」的真凶。

   现在的口径：模型类别与项目类别是两回事。项目要标什么是用户定的，
   不能被一个权重文件改写；缺的类别只在映射区提示，用户点「添加」并且走
   统一的导入确认流程（runClassImport：列清单 + 大批量手打项目名）才会落库。 */
function reportMissingModelClasses(names) {
  if (!names || !names.length || !S.project) { S._missingModelCls = []; return; }
  const have = new Set(S.classes.map((c) => c.name));
  S._missingModelCls = names.filter((n) => n && !have.has(n));
  if (S._missingModelCls.length) renderYoloMapping();   // 让提示条立刻出现
}
function renderYoloMapping() {
  const host = $("yoloMapping");
  if (!S.yoloNames.length) {
    // 以前这里直接清空，监控区一片空白，用户根本不知道"要映射"这回事
    host.innerHTML = `<div class="muted" style="margin:6px 0">还没读到模型类别：先在「本地权重」里选一个 .pt`
      + `（没有可选项就点「刷新权重列表」），选好后这里会列出该模型的所有类名。</div>`;
    return;
  }
  const total = S.yoloNames.length;
  const rows = S.yoloNames.map((n, i) => {
    const match = S.classes.find(c => c.name === n);
    return `<div class="row map-row" style="margin-bottom:4px">
      <span class="badge" style="min-width:100px;text-align:left">${i}: ${UI.esc(n)}</span>→
      <select class="select map-sel" data-mi="${i}" style="flex:1" aria-label="模型类别 ${UI.esc(n)} 对应的项目类别">
        <option value="">（忽略）</option>
        ${S.classes.map(c => `<option value="${c.id}" ${match && match.id === c.id ? "selected" : ""}>${UI.esc(c.name)}</option>`).join("")}
      </select></div>`;
  }).join("");
  // 模型有、项目没有的类别：只在这里提示，绝不自动写入（见 reportMissingModelClasses）
  const miss = S._missingModelCls || [];
  const missBar = miss.length
    ? `<div class="row wrap" style="gap:8px;align-items:center;margin:6px 0;padding:6px 8px;`
      + `border:1px dashed var(--border);border-radius:6px">`
      + `<span class="muted" style="font-size:12px">这个权重有 <b>${miss.length}</b> 个类别本项目还没有：`
      + `${miss.slice(0, 5).map((n) => UI.esc(n)).join("、")}${miss.length > 5 ? "…" : ""}`
      + `（不会自动加入，需要你确认）</span>`
      + `<span class="spacer"></span>`
      + `<button class="btn sm" id="mapAddMissing">加入本项目…</button></div>`
    : "";
  host.innerHTML = `
    ${missBar}
    <div class="map-head">
      <span class="muted">模型类别 → 项目类别（共 ${total} 类）</span>
      <span class="badge" id="mapCount">已映射 0 / ${total}</span>
      <div class="spacer"></div>
      <button class="btn sm ghost" id="mapAuto" title="名称相同的自动选中">按同名匹配</button>
      <button class="btn sm ghost" id="mapIgnore" title="全部设为忽略">全部忽略</button>
    </div>
    <div class="map-body">${rows}</div>
    <p class="muted" style="margin-top:6px">只映射你真正要标的类，其余留「忽略」；映射表会跟着权重路径记住。</p>`;
  const sels = () => [...host.querySelectorAll(".map-sel")];
  const updateCount = () => {
    const all = sels();
    const n = all.filter((s) => s.value !== "").length;
    const b = $("mapCount");
    if (b) b.textContent = `已映射 ${n} / ${all.length}`;
    // 用户一改映射就清掉上次的拦截文案，并重算弹窗里的提示
    S._autoBlocked = null;
    if (!$("autoModal") || $("autoModal").classList.contains("hidden")) return;
    if (typeof autoUpdateEstimate === "function") autoUpdateEstimate();
  };
  sels().forEach((s) => { s.onchange = updateCount; });
  const auto = $("mapAuto"), ignore = $("mapIgnore");
  if (auto) auto.onclick = () => {
    let n = 0;
    sels().forEach((s) => {
      const name = S.yoloNames[+s.dataset.mi];
      const c = S.classes.find((x) => x.name === name);
      s.value = c ? String(c.id) : "";
      if (c) n++;
    });
    updateCount();
    UI.toast(n ? `已按同名匹配 ${n} 个类别` : "没有同名的类别：请手动选几行，其余保持忽略",
      n ? "success" : "warn", 3000);
  };
  if (ignore) ignore.onclick = () => { sels().forEach((s) => { s.value = ""; }); updateCount(); };
  const addMiss = $("mapAddMissing");
  if (addMiss) addMiss.onclick = async () => {
    const names = S._missingModelCls || [];
    if (!names.length) return;
    const sel = $("yoloWeights");
    const wname = sel && sel.selectedOptions && sel.selectedOptions[0]
      ? sel.selectedOptions[0].textContent.trim() : "当前权重";
    // 走统一导入通道：会先列出全部类名、≥5 个必须手打项目名，落库后可撤销
    const ok = await runClassImport({
      text: names.join("\n"),
      source: `模型权重「${wname}」的类别`,
    });
    if (ok) { S._missingModelCls = []; renderYoloMapping(); }
  };
  updateCount();
}
async function runPredictYolo() {
  if (!S.project) return;
  await flushSave();   // 先把未落盘的人工改动写回，避免推理合并后前端版本号落后触发 409
  let path = (resolveYoloPath() || {}).path || "";
  if (!path || !path.toLowerCase().endsWith(".pt")) return UI.toast("请先在「模型接入 → 本地 YOLO」里选择 .pt 权重", "warn");
  const mapping = {};
  document.querySelectorAll(".map-sel").forEach((s) => { if (s.value !== "") mapping[s.dataset.mi] = +s.value; });
  const ids = S.selected.size ? [...S.selected] : undefined;
  try { await API.get("/api/weights/names?path=" + encodeURIComponent(path)); }
  catch (e) { return UI.toast(e.message, "error"); }
  const r = await API.post(`/api/projects/${S.project.id}/predict`,
    { mode: "yolo", image_ids: ids, params: { weights_path: path, conf: +$("yoloConf").value, iou: +$("yoloIou").value, class_mapping: mapping, output_shape: maskOutShape() } });
  UI.toast("本地推理已开始（全程离线）", "info");
  trackTask(r.task_id, "本地 YOLO 推理", async () => {
    if (S.curImage) await openImage(S.curImage.id);
    await loadImages();
  });
}
async function runPredictApi() {
  if (!S.project) return;
  const ids = S.selected.size ? [...S.selected] : undefined;
  const n = ids ? ids.length : S.images.length;
  const ok = await UI.confirm({ title: "API 模式确认",
    text: `将对 ${n} 张图片调用视觉模型识别（图片会上传到你配置的接口）。\n注意：API 模式仅支持检测框，不支持像素级掩码。`, okText: "开始" });
  if (!ok) return;
  await flushSave();
  try {
    const r = await API.post(`/api/projects/${S.project.id}/predict`, { mode: "api", image_ids: ids, params: {} });
    UI.toast("API 识别已开始", "info");
    trackTask(r.task_id, "VL API 识别", async () => {
      if (S.curImage) await openImage(S.curImage.id);
      await loadImages();
    }, true);
  } catch (e) { UI.toast(e.message + (e.hint ? "：" + e.hint : ""), "error", 5000); }
}
async function saveApiSettings() {
  const body = { api: { base_url: $("apiBase").value.trim(), model: $("apiModel").value.trim() } };
  if ($("apiKey").value) body.api.api_key = $("apiKey").value;
  try {
    await API.put("/api/settings", body);
    $("apiKey").value = "";
    S.apiBase = body.api.base_url;
    updateAutoEntry();
    UI.toast("接口配置已保存（Key 仅存后端）", "success");
    loadApiSettings();
  } catch (e) { UI.toast(e.message, "error"); }
}
async function loadApiSettings() {
  try {
    const r = await API.get("/api/settings");
    $("apiBase").value = r.api.base_url || "";
    $("apiModel").value = r.api.model || "";
    $("apiKey").placeholder = r.api.api_key ? `已保存：${r.api.api_key}` : "sk-...";
    S.apiBase = r.api.base_url || "";
    updateAutoEntry();
  } catch (e) {
    UI.toast("VL API 设置读取失败：" + _errMsg(e), "error", 4000);
  }
}

/* ---------- VL API：服务商预设 + 测试连接 ---------- */
const API_PRESETS = {
  deepseek: { base: "https://api.deepseek.com", model: "deepseek-flash",
              tip: "DeepSeek V4.1 Flash 原生支持图片输入（V4.1-Flash-1017 同价）。" +
                   "Key 在 platform.deepseek.com 拿；注意别填成 deepseek-chat / deepseek-reasoner，那两个是纯文本。" },
  qwen: { base: "https://dashscope.aliyuncs.com/compatible-mode/v1", model: "qwen-vl-max",
          tip: "通义千问-VL：DashScope 的 OpenAI 兼容模式。Key 在阿里云百炼控制台拿（sk- 开头）。" },
  zhipu: { base: "https://open.bigmodel.cn/api/paas/v4", model: "glm-4v-plus",
           tip: "智谱 GLM-4V：能看图出框。Key 在 bigmodel.cn 控制台拿。" },
  openai: { base: "https://api.openai.com/v1", model: "gpt-4o-mini",
            tip: "OpenAI：国内网络通常连不上，需要自备代理地址。" },
  kimi: { base: "https://api.moonshot.cn/v1", model: "moonshot-v1-8k-vision-preview",
          tip: "Kimi 视觉：模型名以 Moonshot 官方文档为准，失效就换成当前的视觉模型名。" },
};
function bindApiPresets() {
  const sel = $("apiPreset"), apply = $("apiPresetApply"), hint = $("apiPresetHint");
  if (!sel || !apply) return;
  const baseHint = hint ? hint.textContent : "";
  apply.onclick = () => {
    const p = API_PRESETS[sel.value];
    if (!p) {
      if (hint) hint.textContent = baseHint;
      return;
    }
    $("apiBase").value = p.base;
    $("apiModel").value = p.model;
    if ($("apiTestOut")) $("apiTestOut").textContent = "";   // 清掉上一次的测试结论，免得看成新结果
    if (hint) hint.textContent = p.tip + "（记得填 Key 后点「保存接口配置」，再点「测试连接」）";
    UI.toast(`已套用 ${p.model} 的地址与模型名`, "info", 2400);
  };
  ["apiBase", "apiModel", "apiKey"].forEach((id) => {
    const el = $(id);
    if (el) el.addEventListener("input", () => {
      if ($("apiTestOut")) $("apiTestOut").textContent = "";
    });
  });
  const test = $("btnTestApi");
  if (!test) return;
  test.onclick = async () => {
    const out = $("apiTestOut");
    test.disabled = true;
    const old = test.textContent;
    test.textContent = "测试中…";
    if (out) out.textContent = "正在发一张 16×16 的测试图给接口…";
    try {
      const r = await API.post("/api/settings/api-test", {
        base_url: $("apiBase").value.trim(),
        model: $("apiModel").value.trim(),
        api_key: $("apiKey").value.trim() || undefined,
      });
      if (out) out.innerHTML = `<span class="${r.ok ? "ok-text" : "err-text"}">${UI.esc(r.message)}</span>`;
      UI.toast(r.message, r.ok ? "success" : "error", 6000);
      if (r.ok) {
        S.apiBase = $("apiBase").value.trim();
        updateAutoEntry();
      }
    } catch (e) {
      if (out) out.innerHTML = `<span class="err-text">${UI.esc(e.message || "测试失败")}</span>`;
      UI.toast(e.message || "测试失败", "error", 5000);
    } finally {
      test.disabled = false;
      test.textContent = old;
    }
  };
}

/* 跳到「模型接入」页的某个子标签，并把要操作的区块滚进视野闪一下（提示不再是死胡同） */
function gotoModelTab(subtab, focusSel) {
  if (S.view !== "models") openView("models");
  const t = document.querySelector(`.tab[data-subtab="${subtab}"]`);
  if (t) t.click();
  setTimeout(() => {
    const el = focusSel ? document.querySelector(focusSel) : null;
    if (!el) return;
    el.scrollIntoView({ block: "center", behavior: "smooth" });
    el.classList.add("flash-target");
    setTimeout(() => el.classList.remove("flash-target"), 1600);
  }, 150);
}

/* ---------- A5 顶部「自动标注」 ---------- */
function autoScopeIds() {  const scope = $("autoScope").value;
  if (scope === "current") return S.curImage ? [S.curImage.id] : [];
  if (scope === "selected") return [...S.selected];
  if (scope === "unlabeled") return S.images.filter((im) => im.status === "none" && !im.archived).map((im) => im.id);
  return S.images.filter((im) => !im.archived).map((im) => im.id);
}

function autoUpdateEstimate() {
  const source = $("autoSource").value;
  $("autoConfField").style.display = source === "sam" ? "none" : "";
  $("autoSamHint").classList.toggle("hidden", source !== "sam");
  // 掩码开关只对本地分割权重有意义（VL API 走框 + SAM2 精修，产出多边形）
  if ($("autoMaskOutRow")) $("autoMaskOutRow").style.display = source === "local" ? "" : "none";
  const ids = autoScopeIds();
  let n = ids.length;
  if ($("autoTrial").checked) n = Math.min(n, 20);
  const gpu = S.sam && S.sam.device === "cuda";
  let per = 0.25;
  if (source === "local") per = gpu ? 0.08 : 0.25;
  else if (source === "open") per = gpu ? 0.18 : 0.45;
  else if (source === "api") per = 2.0;
  else per = 0;
  const secs = n ? Math.max(1, Math.round(n * per)) : 0;
  const needApi = source === "api" && !(S.apiBase || "").trim();

  // 本地权重：把「实际会被采用几类」摆在按钮上方。
  // 手动映射 + 后端按同名自动匹配都算数（后端 final_map 就是这个规则），
  // 没被采用的那几类会被整类丢弃，且不报错 —— 不提示的话用户只会看到"跑完了但什么都没标出来"。
  let mapWarn = "";
  if (source === "local") {
    const names = S.yoloNames || [];
    const sels = [...document.querySelectorAll("#yoloMapping .map-sel")];
    if (!sels.length && !names.length) {
      mapWarn = `<br><b style="color:var(--warn)">还没读到模型类别</b>：先选好 .pt 权重，再到`
        + `「模型接入 → 本地 YOLO → 类别映射」确认映射。`;
    } else if (names.length) {
      const manual = new Set();
      sels.forEach((s) => { if (s.value !== "") manual.add(+s.dataset.mi); });
      const autoHit = names.filter(
        (nm, i) => !manual.has(i) && S.classes.some((c) => c.name === nm)).length;
      const effective = manual.size + autoHit;
      const total = names.length;
      if (effective === 0) {
        mapWarn = `<br><b style="color:var(--danger)">模型类别和项目类别一个都对不上</b>：`
          + `现在跑去也是一条都不会被采用。先到「类别」页把模型里的类名建成项目类别，`
          + `或在「模型接入 → 本地 YOLO → 类别映射」至少映射一行。`;
      } else if (effective < total) {
        mapWarn = `<br><b style="color:var(--warn)">只有 ${effective}/${total} 类会被采用</b>`
          + `（手动映射 ${manual.size} + 按同名自动 ${autoHit}），`
          + `其余 ${total - effective} 类的检出会被直接丢弃。`;
      }
    }
  }

  // 上一次点「开始」被拦下的原因（映射对不上）：留在原地显示，
  // 不要被这次重算的估算文案冲掉 —— 否则用户只会看到"弹窗没反应"
  if (S._autoBlocked) {
    $("autoEstimate").innerHTML = S._autoBlocked;
    return;
  }

  $("autoEstimate").innerHTML = source === "sam"
    ? "SAM 交互式：一次处理当前图，点一下目标即可"
    : needApi
      ? `还没有配置 VL API：先点下面的「去「模型接入」→」填 Base URL / 模型 / Key，再回来跑。`
      : `将处理 ${n} 张图（${source === "local" ? "本地 YOLO" : source === "open" ? "开放词表" : "VL API"}），` +
        `预估 ${secs < 60 ? secs + " 秒" : Math.ceil(secs / 60) + " 分钟"}（${gpu ? "GPU" : "CPU"}，不含首次模型加载）` +
        mapWarn;
  $("autoStart").disabled = needApi || (source !== "sam" && n === 0);
}

function bindAutoLabel() {
  const openAuto = () => {
    if (!S.project) return UI.toast("请先打开一个项目", "warn");
    $("toasts").innerHTML = "";
    S._autoBlocked = null;   // 重新打开弹窗 = 重新算，不带上次的拦截文案
    $("autoSource").value = "local";
    $("autoScope").value = "current";
    $("autoTrial").checked = false;
    $("autoReplace").checked = true;
    $("autoConf").value = $("yoloConf") ? $("yoloConf").value : "0.25";
    $("autoConfV").textContent = $("autoConf").value;
    syncMaskOutUI();
    autoUpdateEstimate();
    $("autoModal").classList.remove("hidden");
    setTimeout(() => { const f = $("autoSource"); if (f) f.focus(); }, 30);
  };
  $("btnAutoLabel").onclick = openAuto;
  // 手机端顶栏的快捷入口（左栏折叠组在底栏模式下不显示）
  if ($("btnAutoLabelTop")) $("btnAutoLabelTop").onclick = () => $("btnAutoLabel").click();
  if ($("btnAutoRun")) $("btnAutoRun").onclick = openAuto;
  if ($("btnAutoConfig")) $("btnAutoConfig").onclick = () => {
    if (S.view !== "canvas") openView("canvas", false);
    openView("models");
  };
  if ($("autoToModel")) $("autoToModel").onclick = () => {
    $("autoModal").classList.add("hidden");
    openView("models");
  };
  $("autoCancel").onclick = () => $("autoModal").classList.add("hidden");
  $("autoModal").onclick = (e) => {
    if (e.target === $("autoModal")) $("autoModal").classList.add("hidden");
  };
  ["autoSource", "autoScope", "autoTrial"].forEach((id) => {
    $(id).onchange = autoUpdateEstimate;
  });
  if ($("autoMaskOut")) $("autoMaskOut").onchange = (e) => setMaskOut(e.target.checked);
  $("autoConf").oninput = () => {
    $("autoConfV").textContent = $("autoConf").value;
    if ($("yoloConf")) {
      $("yoloConf").value = $("autoConf").value;
      $("yoloConfV").textContent = $("autoConf").value;
    }
  };
  // 防重复提交：runAutoLabel 开头有 await flushSave()，连点两下会各起一个任务
  let _autoSubmitting = false;
  $("autoStart").onclick = async () => {
    if (_autoSubmitting) return;
    _autoSubmitting = true;
    const btn = $("autoStart");
    const label = btn.textContent;
    btn.disabled = true;
    btn.textContent = "正在提交…";
    try {
      await runAutoLabel();
    } finally {
      _autoSubmitting = false;
      btn.textContent = label;
      // 是否可用交给 autoUpdateEstimate 判（无图/未配 API 时需要保持禁用）
      autoUpdateEstimate();
    }
  };
}

async function runAutoLabel() {
  if (!S.project || !S.curImage) {
    if (!S.curImage) return UI.toast("请先打开一张图片", "warn");
  }
  const source = $("autoSource").value;
  if (source === "sam") {
    $("autoModal").classList.add("hidden");
    setCanvasTool("sam");
    UI.toast("智能圈选已就绪：点目标中心出掩码，Enter 确认 / Esc 取消", "info", 4000);
    return;
  }
  await flushSave();   // 先落盘未保存的人工改动，避免自动标注合并后版本冲突
  let ids = autoScopeIds();
  if (!ids.length) return UI.toast("当前范围没有图片", "warn");
  if ($("autoTrial").checked) ids = ids.slice(0, 20);
  const conf = +$("autoConf").value;
  const replace = $("autoReplace").checked;

  if (source === "local") {
    const wp = (resolveYoloPath() || {}).path || "";
    if (!wp || !wp.toLowerCase().endsWith(".pt")) {
      return UI.toast("未选择本地 .pt 权重：去「模型接入 → 本地 YOLO」里选择", "warn", 5000);
    }
    let names = S.yoloNames || [];
    if (!names.length) {
      try {
        names = (await API.get("/api/weights/names?path=" + encodeURIComponent(wp))).names;
        S.yoloNames = names;
        renderYoloMapping();
      } catch (e) { return UI.toast(e.message, "error", 5000); }
    }
    const mapping = {};
    document.querySelectorAll(".map-sel").forEach((sel) => {
      if (sel.value !== "") mapping[sel.dataset.mi] = +sel.value;
    });
    const anyNameMatch = names.some((n) => S.classes.some((c) => c.name === n));
    if (!Object.keys(mapping).length && !anyNameMatch) {
      // 以前这里直接关弹窗 + 跳到模型页，用户只看到"弹窗没了"，以为点了没反应。
      // 现在留在弹窗里把原因写清楚，并且可直接点下面「去「模型接入」」。
      S._autoBlocked =
        `<b style="color:var(--danger)">模型类别和项目类别完全对不上</b>，这 ${names.length} 个类名`
        + `一条都不会被采用。<br>先到「类别」页把这些类名建成项目类别，`
        + `再到「模型接入 → 本地 YOLO → 类别映射」确认（其余类别可留「忽略」）。`;
      $("autoEstimate").innerHTML = S._autoBlocked;
      return UI.toast("模型类别和项目类别对不上：先建类别或映射一行，再点开始", "warn", 9000);
    }
    S._autoBlocked = null;
    const r = await API.post(`/api/projects/${S.project.id}/predict`, {
      mode: "yolo", image_ids: ids,
      params: { weights_path: wp, conf, iou: 0.7, class_mapping: mapping, replace_model: replace,
                output_shape: maskOutShape() },
    });
    $("autoModal").classList.add("hidden");
    trackTask(r.task_id, "自动标注（本地 YOLO）", async () => {
      if (S.curImage) await openImage(S.curImage.id);
      await loadImages();
      loadClassStats();
    });
    return;
  }

  if (source === "open") {
    const prompts = collectOvPrompts();
    if (!prompts.length) {
      $("autoModal").classList.add("hidden");
      gotoModelTab("open", "#ovMap");
      return UI.toast("开放词表还没有提示词：在「模型接入 → 开放词表」加一行提示词并选好对应类别", "warn", 6000);
    }
    const mode = $("ovMode").value;
    if (mode === "mapped" && prompts.some((p) => p.class_id == null)) {
      $("autoModal").classList.add("hidden");
      gotoModelTab("open", "#ovMap");
      return UI.toast("开放词表有提示词还没选对应类别：在「模型接入 → 开放词表」补全映射", "warn", 6000);
    }
    try { await saveOvConfig(); } catch (e) { return UI.toast("保存映射失败：" + e.message, "error"); }
    const r = await API.post(`/api/projects/${S.project.id}/predict`, {
      mode: "open_vocab", image_ids: ids,
      params: { weights_path: $("ovWeights").value || "", conf, iou: 0.7,
                prompts, map_mode: mode, replace_model: replace },
    });
    $("autoModal").classList.add("hidden");
    trackTask(r.task_id, "自动标注（开放词表）", async () => {
      if (S.curImage) await openImage(S.curImage.id);
      await loadImages();
      loadClassStats();
    });
    return;
  }

  const r = await API.post(`/api/projects/${S.project.id}/predict`, {
    mode: "api", image_ids: ids, params: { replace_model: replace },
  });
  $("autoModal").classList.add("hidden");
  trackTask(r.task_id, "自动标注（VL API）", async () => {
    if (S.curImage) await openImage(S.curImage.id);
    await loadImages();
    loadClassStats();
  }, true);
}

/* ---------- A1 导入已有标注（三步向导） ---------- */
function openImportWizard() {
  if (!S.project) return UI.toast("请先打开一个项目", "warn");
  $("toasts").innerHTML = "";
  S.imp = { format: "yolo", source: "", preview: null, classMap: {}, mode: "merge",
            step: 1, taskId: null };
  $("impFormat").value = "yolo";
  $("impPath").value = "";
  $("impSummary").textContent = "";
  $("impMap").innerHTML = "";
  $("impStats").innerHTML = "";
  $("impConflicts").innerHTML = "";
  $("impPreview").innerHTML = "";
  $("impResult").textContent = "";
  $("impResult").className = "muted";
  $("impProg").classList.add("hidden");
  $("impStart").disabled = true;
  document.querySelector('input[name="impMode"][value="merge"]').checked = true;
  setImpMode("merge");
  impStep(1);
  $("importModal").classList.remove("hidden");
  setTimeout(() => { const f = $("impFormat"); if (f) f.focus(); }, 30);
}

function impStep(n) {
  S.imp.step = n;
  document.querySelectorAll("#importModal [data-istep-body]").forEach((el) => {
    el.classList.toggle("hidden", +el.dataset.istepBody !== n);
  });
  document.querySelectorAll("#importModal [data-istep-dot]").forEach((el) => {
    el.classList.toggle("on", +el.dataset.istepDot <= n);
  });
}

function setImpMode(mode) {
  S.imp.mode = mode;
  const hint = $("impModeHint");
  if (!hint) return;
  if (mode === "replace") {
    hint.className = "muted err-text";
    hint.textContent = "替换会覆盖已有人工/confirmed 标注（锁定标注保留），执行前需要输入「替换」二次确认。";
  } else if (mode === "skip_existing") {
    hint.className = "muted";
    hint.textContent = "只要图片已有人工/confirmed 标注，整张图跳过不导入。";
  } else {
    hint.className = "muted";
    hint.textContent = "合并模式把导入标注追加到现有标注后面，人工标注不会被覆盖。";
  }
}

function impCollectMap() {
  const map = {};
  document.querySelectorAll("#impMap .imp-map-sel").forEach((sel) => {
    if (sel.value) map[sel.dataset.ext] = sel.value;
  });
  return map;
}

async function impFetchPreview(map) {
  return API.post(`/api/projects/${S.project.id}/import/preview`, {
    format: $("impFormat").value,
    source_path: $("impPath").value.trim(),
    class_map: map || {},
  });
}

function impStatsHtml(r) {
  const items = [
    ["匹配图片", r.images_matched],
    ["将新增", r.would_add],
    ["将跳过", r.would_skip],
    ["未匹配文件", r.unmatched],
    ["缺标注图片", r.images_missing],
    ["冲突图片", (r.conflicts || []).length],
  ];
  return items.map(([k, v]) =>
    `<div class="imp-stat"><span class="muted">${k}</span><b>${v}</b></div>`).join("");
}

function impRenderStep2(r) {
  $("impSummary").textContent =
    `扫描 ${r.total_files} 个标注文件：匹配 ${r.matched} 个（${r.images_matched} 张图），` +
    `未匹配 ${r.unmatched} 个；项目里另有 ${r.images_missing} 张图没有对应标注文件。`;
  const rows = (r.detected_classes || []).map((ext) => {
    const sug = (r.class_map_suggestion || {})[ext] || "";
    const cur = S.imp.classMap[ext] || sug;
    const opts = `<option value="">（忽略 / 不导入）</option>` + (r.classes || []).map((c) =>
      `<option value="${UI.esc(c.name)}" ${String(c.name) === String(cur) ? "selected" : ""}>${UI.esc(c.name)}</option>`).join("");
    return `<div class="imp-map-row">
      <span class="ext" title="${UI.esc(ext)}">${UI.esc(ext)}</span>
      <span class="arrow">→</span>
      <select class="select imp-map-sel" data-ext="${UI.esc(ext)}">${opts}</select>
    </div>`;
  }).join("");
  $("impMap").innerHTML = rows
    ? `<div class="muted" style="margin-bottom:6px">外部类别 → 项目类别（未映射的标注会跳过并计数）：</div>${rows}`
    : `<div class="tip-warn">没有识别到任何类别；请确认标注格式与文件内容。</div>`;
  impStep(2);
}

function impRenderStep3(r) {
  $("impStats").innerHTML = impStatsHtml(r);
  const cs = r.conflicts || [];
  $("impConflicts").innerHTML = cs.length
    ? `<div class="imp-conflict">有 ${cs.length} 张图已有人工/confirmed 标注：` +
      cs.slice(0, 5).map((x) => UI.esc(x.image)).join("、") +
      (cs.length > 5 ? " …" : "") + `。当前策略：${S.imp.mode}</div>`
    : "";
  const rows = (r.preview || []).map((x) =>
    `<tr><td>${UI.esc(x.image)}</td><td>${x.would_add}</td><td>${x.would_skip}</td>
     <td>${UI.esc((x.warnings || []).join("；"))}</td></tr>`).join("");
  $("impPreview").innerHTML = rows
    ? `<table class="imp-table"><thead><tr><th>图片</th><th>新增</th><th>跳过</th><th>提示</th></tr></thead><tbody>${rows}</tbody></table>`
    : `<p class="muted" style="padding:8px">没有可预览的写入项。</p>`;
  $("impStart").disabled = !r.would_add;
  $("impStart").textContent = S.imp.mode === "replace" ? "确认替换" : "确认导入";
  if (!r.would_add) {
    $("impResult").className = "muted err-text";
    $("impResult").textContent = "没有可导入的标注：请先在类别映射里选择目标类别。";
  } else {
    $("impResult").className = "muted";
    $("impResult").textContent = `确认后将向 ${r.images_matched} 张图写入 ${r.would_add} 条标注，跳过 ${r.would_skip} 条。`;
  }
  impStep(3);
}

async function impStart() {
  if (S.imp.taskId) return;
  const mode = (document.querySelector('input[name="impMode"]:checked') || {}).value || "merge";
  const map = impCollectMap();
  const r = S.imp.preview;
  if (!r || !r.would_add) return UI.toast("没有可导入的标注", "warn");
  let ok;
  if (mode === "replace") {
    ok = await UI.confirm({
      title: "替换导入（破坏性操作）",
      text: `将覆盖 ${r.images_matched} 张图上的已有标注（锁定标注保留），新增 ${r.would_add} 条。`,
      okText: "确认替换", danger: true,
    });
  } else {
    ok = await UI.confirm({
      title: "确认导入标注",
      text: `将向 ${r.images_matched} 张图写入 ${r.would_add} 条标注（策略：${mode}），跳过 ${r.would_skip} 条。\n` +
            `导入标注会标记为 source=import，可随时用快照回退。`,
      okText: "开始导入",
    });
  }
  if (!ok) return;
  let resp;
  try {
    resp = await API.post(`/api/projects/${S.project.id}/import/execute`, {
      format: $("impFormat").value,
      source_path: $("impPath").value.trim(),
      class_map: map, mode, confirm_replace: mode === "replace",
    });
  } catch (e) {
    $("impResult").className = "muted err-text";
    $("impResult").textContent = "导入失败：" + e.message + (e.hint ? "（" + e.hint + "）" : "");
    return UI.toast(e.message, "error", 6000);
  }
  S.imp.taskId = resp.task_id;
  $("impStart").disabled = true;
  $("impProg").classList.remove("hidden");
  $("impBar").style.transform = "scaleX(0)";
  $("impProgText").textContent = "排队中…";
  API.pollTask(resp.task_id, (t) => {
    $("impBar").style.transform = `scaleX(${(t.progress || 0) / 100})`;
    $("impProgText").textContent =
      `${t.current}/${t.total} 个文件（${t.progress || 0}%）` +
      (t.eta_seconds != null ? " · 剩余 " + API.fmtEta(t.eta_seconds) : "");
    if (t.status === "done") {
      const res = t.result || {};
      S.imp.taskId = null;
      $("impProg").classList.add("hidden");
      $("impStart").disabled = false;
      $("impResult").className = "muted ok-text";
      $("impResult").innerHTML =
        `✅ 成功 ${res.images || 0} 张图，新增 ${res.added || 0} 条，` +
        `跳过 ${res.skipped || 0} 条，失败 ${res.failed || 0} 条。` +
        (res.warnings && res.warnings.length
          ? `<br><span class="warn-text">${res.warnings.slice(0, 5).map(UI.esc).join("<br>")}</span>` : "");
      UI.toast(`导入完成：新增 ${res.added || 0} 条标注`, "success", 5000);
      loadImages();
      loadClassStats();
      if (S.curImage) openImage(S.curImage.id);
    } else if (t.status === "cancelled") {
      S.imp.taskId = null;
      $("impProg").classList.add("hidden");
      $("impStart").disabled = false;
      $("impResult").className = "muted";
      $("impResult").textContent = "导入已取消：已完成的部分保留，未处理的图片未改动。";
      loadImages();
    } else if (t.status === "error") {
      S.imp.taskId = null;
      $("impProg").classList.add("hidden");
      $("impStart").disabled = false;
      $("impResult").className = "muted err-text";
      $("impResult").textContent = "导入失败：" + ((t.errors && t.errors[0]) || "未知错误");
    }
  });
}

function bindImport() {
  $("btnImportLabels").onclick = openImportWizard;
  $("impClose").onclick = () => {
    if (S.imp.taskId) {
      UI.confirm({ title: "导入进行中", text: "关闭窗口不会停止后台任务，完成后会提示。是否关闭？", okText: "关闭" })
        .then((ok) => { if (ok) $("importModal").classList.add("hidden"); });
      return;
    }
    $("importModal").classList.add("hidden");
  };
  $("impCancel1").onclick = () => $("importModal").classList.add("hidden");
  $("importModal").onclick = (e) => {
    if (e.target !== $("importModal")) return;
    if (S.imp.taskId) {
      UI.toast("导入仍在进行：关闭窗口不会停止后台任务", "info", 4000);
      return;
    }
    $("importModal").classList.add("hidden");
  };
  $("impBack2").onclick = () => impStep(1);
  $("impBack3").onclick = () => impStep(2);
  UI.guard($("impBrowse"), async () => {
    try {
      const r = await API.post("/api/import/browse", { initial: $("impPath").value.trim() });
      if (r.ok) $("impPath").value = r.path;
      else UI.toast(r.hint || "未选择文件夹", "info", 4000);
    } catch (e) { UI.toast("打开文件夹失败：" + e.message, "error"); }
  });
  UI.guard($("impNext1"), async () => {
    if (!S.project) return;
    if (!$("impPath").value.trim()) return UI.toast("请先填写标注文件/文件夹路径", "warn");
    try {
      const r = await impFetchPreview({});
      S.imp.preview = r;
      S.imp.classMap = {};
      impRenderStep2(r);
    } catch (e) {
      UI.toast(e.message + (e.hint ? "（" + e.hint + "）" : ""), "error", 6000);
    }
  });
  UI.guard($("impNext2"), async () => {
    const map = impCollectMap();
    S.imp.classMap = map;
    try {
      const r = await impFetchPreview(map);
      S.imp.preview = r;
      impRenderStep3(r);
    } catch (e) {
      UI.toast(e.message + (e.hint ? "（" + e.hint + "）" : ""), "error", 6000);
    }
  });
  $("impStart").onclick = impStart;
  $("impTaskCancel").onclick = async () => {
    if (!S.imp.taskId) return;
    try {
      await API.post(`/api/tasks/${S.imp.taskId}/cancel`, {});
      $("impProgText").textContent = "已请求取消，等待当前文件处理完…";
    } catch (e) { UI.toast("取消失败：" + e.message, "error"); }
  };
  document.querySelectorAll('input[name="impMode"]').forEach((el) => {
    el.onchange = () => setImpMode(el.value);
  });
}

/* ---------- 类别分布看板 ---------- */
async function loadClassStats() {
  if (!S.project) return;
  try {
    const r = await API.get(`/api/projects/${S.project.id}/stats/classes`);
    S.classStats = r;
    renderClassStats();
  } catch (e) {
    $("clsDist").innerHTML = `<p class="muted">统计加载失败：${UI.esc(e.message)}</p>`;
  }
}

function renderClassStats() {
  const r = S.classStats;
  if (!r) return;
  const sum = r.summary || {};
  $("clsStatBadge").textContent = `${sum.classes_count || 0} 类`;
  $("clsStatMetrics").innerHTML = [
    ["总标注", sum.total_annotations || 0],
    ["总图片", sum.total_images || 0],
    ["失衡比", (sum.imbalance_ratio || 1) + "×"],
  ].map(([k, v]) => `<div class="metric"><span class="muted">${k}</span><b>${v}</b></div>`).join("");

  const classes = r.classes || [];
  if (!classes.length) {
    $("clsDist").innerHTML = `<div class="empty">
      <div class="empty-ico">📊</div>还没有类别数据<br>
      <span class="muted">先建类别、导入图片并标注</span><br>
      <button class="btn sm primary" id="btnStatUpload" style="margin-top:8px">去上传图片</button></div>`;
    const b = $("btnStatUpload");
    if (b) b.onclick = () => $("fileInput").click();
    $("clsLongTail").innerHTML = "";
    return;
  }
  if (!sum.total_annotations) {
    $("clsDist").innerHTML = `<div class="empty">
      <div class="empty-ico">🖼</div>还没有标注数据，先导入图片并标注<br>
      <button class="btn sm primary" id="btnStatUpload" style="margin-top:8px">去上传图片</button></div>`;
    const b = $("btnStatUpload");
    if (b) b.onclick = () => $("fileInput").click();
    $("clsLongTail").innerHTML = "";
    return;
  }
  const max = Math.max(1, ...classes.map((c) => c.annotations));
  $("clsDist").innerHTML = classes.map((c) => {
    const pct = Math.max(c.annotations ? 2 : 0, Math.round(c.annotations / max * 100));
    const tip = `${c.annotations} 条标注 / ${c.images} 张图 / 占比 ${(c.share * 100).toFixed(1)}% · 平均每图 ${c.avg_per_image}`;
    const ico = c.status === "critical" ? "⛔" : (c.status === "scarce" ? "⚠" : "");
    return `<div class="cls-bar-row ${c.status}" title="${UI.esc(tip)}">
      <span class="cls-bar-name">${UI.esc(c.name)}</span>
      <div class="cls-track"><div class="cls-fill" style="width:${pct}%;background:${UI.esc(c.color || "#5b9bd5")}"></div></div>
      <span class="cls-bar-val num">${c.annotations}</span>
      <span class="cls-bar-flag">${ico}</span>
    </div>`;
  }).join("") + `
    <div class="cls-legend">
      <span><i class="lg-fill"></i>条形颜色 = 该类别在「类别」里设的颜色</span>
      <span><i class="lg-track scarce"></i>黄框 = 样本偏少</span>
      <span><i class="lg-track critical"></i>红框 = 严重不足</span>
      <span><i class="lg-ico">⛔</i>右侧图标标出不足程度（鼠标悬停看具体数字）</span>
    </div>`;
  const tails = sum.long_tail_classes || [];
  $("clsLongTail").innerHTML = tails.length
    ? `<div class="tip-warn">以下类别样本偏少，训练时可能欠拟合：<b>${tails.map(UI.esc).join("、")}</b></div>`
    : `<div class="tip-ok">各类别样本量相对均衡，没有明显长尾。</div>`;
}

/* ---------- 主动学习 ---------- */
function fillAlWeights() {
  const sel = $("alWeights");
  if (!sel) return;
  const cur = sel.value;
  const usable = (S.weights || []).filter((w) => w.kind === "yolo" || w.kind === "seg" || !w.kind);
  sel.innerHTML = usable.map((w) =>
    `<option value="${UI.esc(w.path)}">${UI.esc(w.name)}</option>`).join("")
    || `<option value="">（无 .pt 权重，请先下载）</option>`;
  if (cur) sel.value = cur;
}

async function loadActiveLearning() {
  fillAlWeights();
  await loadAlSummary();
}

async function loadAlSummary() {
  if (!S.project) return;
  try {
    const r = await API.get(`/api/projects/${S.project.id}/active-learning`);
    S.alStatus = r;
    $("alBadge").textContent = `${r.evaluated}/${r.total_images} 已评估`;
    $("alModel").textContent = (r.model_sources && r.model_sources.length)
      ? `评估所用模型：${r.model_sources.join("、")}` +
        (r.latest_at ? `（最近 ${new Date(r.latest_at * 1000).toLocaleString()}）` : "")
      : "尚未扫描。不确定度 = 1 − 平均置信度，无检测结果记 1.0。";
    $("alSummary").textContent = r.evaluated
      ? `已评估 ${r.evaluated} 张，其中高不确定（≥0.7）${r.high_uncertainty} 张，未评估 ${r.unevaluated} 张。图片列表选择「主动学习优先级」即按最该先标排序。`
      : "还没有评估数据，点「扫描优先级」开始。";
  } catch (e) {
    $("alSummary").textContent = "主动学习摘要读取失败：" + (e && e.message || "未知错误");
    console.warn("[al] 摘要读取失败", e);
  }
}

async function runAlScan() {
  if (!S.project) return;
  const source = $("alSource").value;
  const body = { model_source: source, limit: 500 };
  if (source === "local") {
    const wp = $("alWeights").value;
    if (!wp) return UI.toast("未配置本地模型：请先下载/选择 .pt 权重", "warn", 5000);
    body.weights_path = wp;
  }
  if (S.selected.size) body.image_ids = [...S.selected];
  let r;
  try {
    r = await API.post(`/api/projects/${S.project.id}/active-learning/scan`, body);
  } catch (e) {
    return UI.toast(e.message + (e.hint ? "：" + e.hint : ""), "error", 6000);
  }
  S.alTaskId = r.task_id;
  $("alProg").classList.remove("hidden");
  $("alBar").style.transform = "scaleX(0)";
  $("alStatus").textContent = "排队中…";
  const btn = $("btnAlScan");
  btn.disabled = true;
  API.pollTask(r.task_id, async (t) => {
    $("alBar").style.transform = `scaleX(${(t.progress || 0) / 100})`;
    const eta = t.eta_seconds != null ? ` · 剩余 ${API.fmtEta(t.eta_seconds)}` : "";
    $("alStatus").textContent = `${t.current}/${t.total}（${t.progress || 0}%）${eta}`;
    if (t.status === "done") {
      $("alProg").classList.add("hidden");
      btn.disabled = false;
      const res = t.result || {};
      UI.toast(`已评估 ${res.evaluated || t.current} 张，建议优先标注不确定度前 50 张` +
        (res.elapsed_seconds ? `（耗时 ${res.elapsed_seconds}s）` : ""), "success", 6000);
      await loadImages();
      await loadAlSummary();
      await loadClassStats();
      // 闭环：扫描完成即引导进入「连续标注」，从最没把握的图开始逐张往下标
      const go = await UI.confirm({
        title: "开始连续标注？",
        okText: "从最难的开始", cancelText: "先不",
        text: `已评估 ${res.evaluated || t.current} 张。\n\n`
          + `现在按「不确定度从高到低」排好序，从模型最没把握的图开始，\n`
          + `标完一张按 PageDown 自动切到下一张——模型持续指引你该标哪张。`,
      });
      if (go) startActiveLearningFlow();
    } else if (t.status === "cancelled") {
      $("alProg").classList.add("hidden");
      btn.disabled = false;
      UI.toast("扫描已取消：已完成的评估保留", "info", 4000);
      await loadImages();
      await loadAlSummary();
    } else if (t.status === "error") {
      $("alProg").classList.add("hidden");
      btn.disabled = false;
      UI.toast("扫描失败：" + ((t.errors && t.errors[0]) || "未知错误"), "error", 6000);
    }
  });
}

/* 主动学习闭环：按不确定度降序排好，从最难的一张开始连续标注。
   复用的是图片列表已有的「主动学习优先级」排序 + PageDown 翻页机制，
   不另起一套跳转逻辑，保证和用户平时的浏览行为一致。 */
async function startActiveLearningFlow() {
  if (!S.project) return;
  // 排序 = 主动学习优先级（高不确定在前），筛掉已评估的低不确定图，只看「最该标」的
  $("fltSort").value = "uncertainty";
  $("fltUnc").value = "high";   // 只留 ≥0.7 的高不确定图
  await loadImages();
  const ids = S.images.filter((im) => !im.archived).map((im) => im.id);
  if (!ids.length) {
    // 没有高不确定的图了：说明这一轮已基本标完，提示回到全量或重扫
    $("fltUnc").value = "";
    await loadImages();
    const all = S.images.filter((im) => !im.archived).map((im) => im.id);
    if (!all.length) return UI.toast("没有可标注的图片", "warn", 2500);
    UI.toast("没有 ≥0.7 的高不确定图了，已回到全部图片（可重新扫描或继续按顺序标注）", "info", 5000);
    openView("canvas", false);
    return openImage(all[0]);
  }
  openView("canvas", false);
  await openImage(ids[0]);
  UI.toast(`已按难度排序，从最难的开始（共 ${ids.length} 张）。按 PageDown 切下一张。`, "info", 5000);
}

/* ---------- 开放词表 ---------- */
async function loadOpenVocab() {
  try {
    const r = await API.get("/api/models/open-vocab");
    S.ov = r;
    if ($("ovMode")) $("ovMode").value = r.mode || "mapped";
    const rows = (r.prompts || []).map((p) => ({ text: p.text, class_id: p.class_id }));
    S.ovPrompts = rows.length ? rows
      : [{ text: "", class_id: S.classes.length ? S.classes[0].id : null }];
    renderOvMap();
    if ($("ovHint")) {
      $("ovHint").textContent = r.has_weights
        ? ((r.device === "cuda"
            ? `GPU：${r.device_name}（${r.vram_total_mb || "?"} MB）`
            : "CPU 模式（无 GPU，速度较慢）")
           + (r.has_clip ? "" : " · 缺少文本编码器 ViT-B-32.pt"))
        : "缺少 yolov8s-worldv2.pt，点「下载」走镜像获取";
    }
    if ($("btnPredictOpen")) $("btnPredictOpen").disabled = !r.import_ok;
  } catch (e) {
    if ($("ovHint")) $("ovHint").textContent = "开放词表状态读取失败：" + (e && e.message || "未知错误");
    console.warn("[ov] 状态读取失败", e);
  }
}

function renderOvMap() {
  const host = $("ovMap");
  if (!host) return;
  if (!S.classes.length) {
    host.innerHTML = `<p class="muted">项目还没有类别，请先在左侧添加类别。</p>`;
    return;
  }
  host.innerHTML = `<div class="muted" style="margin-bottom:4px">文字提示（英文效果最好） → 项目类别：</div>` +
    S.ovPrompts.map((p, i) => `
      <div class="row ov-row" data-ovi="${i}" style="margin-bottom:4px;gap:4px">
        <input class="input ov-text" aria-label="开放词表提示词" placeholder="cracked tile" value="${UI.esc(p.text || "")}" style="flex:1">
        <select class="select ov-cls" aria-label="提示词映射到的项目类别" style="width:110px">
          <option value="">（忽略）</option>
          ${S.classes.map((c) => `<option value="${c.id}" ${String(p.class_id) === String(c.id) ? "selected" : ""}>${UI.esc(c.name)}</option>`).join("")}
        </select>
        <button class="btn sm ghost ov-del" title="删除这一行">✕</button>
      </div>`).join("");
  host.querySelectorAll(".ov-row").forEach((row) => {
    row.querySelector(".ov-del").onclick = () => {
      const i = +row.dataset.ovi;
      S.ovPrompts.splice(i, 1);
      if (!S.ovPrompts.length) S.ovPrompts.push({ text: "", class_id: S.classes[0] ? S.classes[0].id : null });
      renderOvMap();
    };
  });
}

function collectOvPrompts() {
  const host = $("ovMap");
  if (!host) return [];
  return [...host.querySelectorAll(".ov-row")].map((row) => ({
    text: row.querySelector(".ov-text").value.trim(),
    class_id: row.querySelector(".ov-cls").value === ""
      ? null : Number(row.querySelector(".ov-cls").value),
  })).filter((p) => p.text);
}

async function saveOvConfig() {
  const prompts = collectOvPrompts();
  const r = await API.put("/api/models/open-vocab", { prompts, mode: $("ovMode").value });
  S.ovPrompts = (r.prompts || []).map((p) => ({ text: p.text, class_id: p.class_id }));
  return prompts;
}

async function runPredictOpenVocab() {
  if (!S.project) return;
  await flushSave();
  const prompts = collectOvPrompts();
  if (!prompts.length) return UI.toast("提示词不能为空：至少填一行，如 cracked tile", "error", 5000);
  const mode = $("ovMode").value;
  if (mode === "mapped" && prompts.some((p) => p.class_id == null)) {
    return UI.toast("映射模式下每行提示词都要选择项目类别（或点 ✕ 删掉该行）", "warn", 5000);
  }
  try { await saveOvConfig(); }
  catch (e) { return UI.toast("保存映射失败：" + e.message, "error"); }
  for (const p of prompts) {
    if (p.class_id == null && mode === "direct") {
      const c = S.classes.find((x) => x.name === p.text);
      if (c) p.class_id = c.id;
    }
  }
  const ids = S.selected.size ? [...S.selected] : undefined;
  const r = await API.post(`/api/projects/${S.project.id}/predict`, {
    mode: "open_vocab", image_ids: ids,
    params: {
      weights_path: $("ovWeights").value || "",
      conf: +$("ovConf").value, iou: 0.7,
      prompts, map_mode: mode, replace_model: true,
    },
  });
  UI.toast("开放词表检测已开始", "info");
  trackTask(r.task_id, "开放词表检测", async () => {
    if (S.curImage) await openImage(S.curImage.id);
    await loadImages();
  });
}

/* ---------- 智能圈选 / 顶点吸附 ---------- */
async function loadSamStatus() {
  try {
    const r = await API.get("/api/sam/status");
    S.sam = r;
    const badge = $("samBadge");
    const isGpu = r.device === "cuda";
    badge.textContent = r.available ? `${r.label} · ${isGpu ? "GPU" : "CPU"}` : "不可用";
    badge.classList.toggle("danger", !r.available);
    badge.title = isGpu
      ? `${r.device_name} · 显存 ${r.vram_free_mb || "?"}/${r.vram_total_mb || "?"} MB 可用`
      : "CPU 模式（未检测到 CUDA）";
    const tool = document.querySelector('#cvToolbar .tool[data-tool="sam"]');
    if (tool) {
      tool.disabled = !r.available;
      tool.classList.toggle("disabled", !r.available);
      tool.title = r.available ? "智能圈选：点目标出掩码（Enter 确认 / Esc 取消）"
        : "分割模型不可用：" + (r.hint || "缺少权重");
      // 交给统一的工具条状态机：无图时同样要禁用（以前这里覆盖掉「先打开图片」的判定）
      if (typeof syncToolbarState === "function") syncToolbarState();
    }
    $("samHint").textContent = r.available
      ? (r.loaded ? `模型已加载（${r.load_ms || "?"} ms）` : "首次点击后加载模型（约 5-10 秒），请稍候。")
        + (isGpu ? ` 设备：${r.device_name}` : " 设备：CPU（无 CUDA）")
      : (r.hint || "未找到可用的分割后端");
    // 本地推理速度提示：跟着真实设备走，不再写死 CPU 数值（有 GPU 时那句话是错的）
    const perf = $("yoloPerfHint");
    if (perf) {
      perf.textContent = isGpu
        ? `全程不联网；已用 GPU 加速（${r.device_name || "CUDA"}），按权重训练分辨率推理，约 0.1–0.3 秒/张`
        : "全程不联网；当前为 CPU 推理，约 1–3 秒/张（1080p）";
    }
  } catch (e) {
    if ($("samHint")) $("samHint").textContent = "SAM 状态读取失败：" + (e && e.message || "未知错误");
    console.warn("[sam] 状态读取失败", e);
  }
}

function initSnapAndSam() {
  const v = localStorage.getItem("al-snap-strength") || "12";
  $("snapStrength").value = v;
  S.editor.setConfig({ snapRadius: +v });
  S.editor.setConfig({ continuous: localStorage.getItem("al-continuous") !== "0" });
  $("snapStrength").onchange = () => {
    const n = +$("snapStrength").value;
    localStorage.setItem("al-snap-strength", String(n));
    S.editor.setConfig({ snapRadius: n });
    UI.toast(n ? `顶点吸附：${$("snapStrength").selectedOptions[0].textContent}` : "顶点吸附已关闭", "info", 1600);
  };
  $("samPreload").checked = localStorage.getItem("al-sam-preload") === "1";
  $("samPreload").onchange = async () => {
    const on = $("samPreload").checked;
    localStorage.setItem("al-sam-preload", on ? "1" : "0");
    if (on) {
      try {
        await API.post("/api/sam/preload", {});
        UI.toast("正在后台加载分割模型，就绪后可点魔法棒使用", "info", 4000);
      } catch (e) { UI.toast(e.message, "error"); }
    }
  };
}

let _samTimer = null;
async function requestSamPrediction(req) {
  if (!S.project || !S.curImage || !S.editor) return;
  if (S.sam && !S.sam.available) {
    S.editor.setSamError(S.sam.hint || "分割模型不可用");
    return;
  }
  clearTimeout(_samTimer);
  // 300ms 防抖：连续点多个点只发最后一次（SAM 单次推理 1-3 秒）
  _samTimer = setTimeout(async () => {
    const seq = (S.samSeq || 0) + 1;
    S.samSeq = seq;
    const imgId = S.curImage.id;
    try {
      const r = await API.post(`/api/projects/${S.project.id}/sam/predict`, {
        image_id: imgId, points: req.points, labels: req.labels, box: req.box || null,
      });
      if (seq !== S.samSeq) return;              // 丢弃过期响应
      if (!S.curImage || S.curImage.id !== imgId) return;
      S.editor.setSamResult(r);
      if (r.cached) $("samHint").textContent = "命中缓存：同图同点集 5 分钟内直接复用";
      else if (r.elapsed_ms) $("samHint").textContent = `${r.backend} 单次推理 ${r.elapsed_ms} ms`;
    } catch (e) {
      if (seq !== S.samSeq) return;
      S.editor.setSamError(e.message || "分割失败");
      if (e.hint) UI.toast(e.hint, "warn", 5000);
    }
  }, 300);
}

/* 任务进度浮层 */function trackTask(taskId, label, onDone, showTokens, onCancel) {
  const mask = UI.el(`<div class="modal-mask"><div class="modal" role="dialog" aria-modal="true" aria-label="${UI.esc(label)}">
    <h3>${UI.esc(label)}</h3>
    <div class="progress"><div class="taskBar" style="width:0"></div></div>
    <div class="row" style="margin-top:8px">
      <span class="muted taskStatus">排队中…</span><div class="spacer"></div>
      <span class="muted taskEta"></span>
    </div>
    ${showTokens ? `<p class="muted taskTokens" style="margin-top:4px"></p>` : ""}
    <div class="taskErrs muted" style="margin-top:6px;max-height:120px;overflow-y:auto"></div>
    <div class="row" style="margin-top:10px">
      <div class="spacer"></div>
      <button class="btn sm ghost" type="button" data-act="taskcancel">取消任务</button>
    </div>
  </div></div>`);
  $("modalHost").appendChild(mask);
  // MS34 长任务可取消：接后端 /api/tasks/<tid>/cancel（任务已结束时会提示不可取消）
  mask.querySelector('[data-act="taskcancel"]').onclick = async () => {
    const btn = mask.querySelector('[data-act="taskcancel"]');
    btn.disabled = true; btn.textContent = "正在取消…";
    try {
      const r = await API.post(`/api/tasks/${taskId}/cancel`);
      UI.toast(r.ok ? "已请求取消：任务将在当前步骤完成后停止" : (r.hint || "该任务已结束，无法取消"),
               r.ok ? "info" : "warn", 3600);
      if (!r.ok) { btn.disabled = false; btn.textContent = "取消任务"; }
    } catch (e) {
      UI.toast(e.message, "error");
      btn.disabled = false; btn.textContent = "取消任务";
    }
  };
  const set = (sel, v) => { const el = mask.querySelector(sel); if (el) el.textContent = v; };
  API.pollTask(taskId, (t) => {
    mask.querySelector(".taskBar").style.transform = "scaleX(" + (t.progress || 0) / 100 + ")";
    set(".taskStatus", `${t.current}/${t.total}（${t.progress}%）${t.eta_seconds != null ? "" : ""}`);
    set(".taskEta", API.fmtEta(t.eta_seconds));
    if (showTokens) set(".taskTokens", "已用 Token：" + API.fmtTokens(t.tokens_used || 0));
    if (t.errors && t.errors.length) set(".taskErrs", t.errors.slice(-8).map(UI.esc).join("\n"));
    if (t.status === "done") {
      mask.remove();
      if (t.errors && t.errors.length) {
        UI.toast(`${label}完成，但有 ${t.errors.length} 项失败：${t.errors[0]}`, "warn", 6000);
      } else {
        UI.toast(`${label}完成`, "success");
      }
      onDone && onDone(t);
    } else if (t.status === "error") {
      mask.remove();
      UI.toast(`${label}失败：${(t.errors && t.errors[0]) || "未知错误"}`, "error", 6000);
    } else if (t.status === "cancelled") {
      mask.remove();
      UI.toast(`${label}已取消（已完成的部分保留）`, "info", 4000);
      onCancel && onCancel();
    }
  });
}

/* ---------- 校验 ---------- */
function bindValidate() {
  UI.guard($("btnValidate"), runValidate);
  UI.bindSwitch($("swBlockExport"), true, async (v) => {
    if (!S.project) return;
    S.project.validate_cfg = S.project.validate_cfg || {};
    S.project.validate_cfg.block_export_on_errors = v;
    // 必须落库：后端 api_export 直接读服务端 project.validate_cfg，
    // 只改内存会导致开关无效，导出仍被永久阻断。
    try {
      await API.patch(`/api/projects/${S.project.id}`, { validate_cfg: { block_export_on_errors: v } });
    } catch (e) {
      UI.toast("导出设置保存失败：" + e.message, "error");
    }
  });
}
async function runValidate(thenExport) {
  if (!S.project) return null;
  const btn = $("btnValidate");
  btn.disabled = true; btn.textContent = "校验中…";
  try {
    const r = await API.post(`/api/projects/${S.project.id}/validate`, {});
    S.lastValidation = r;
    $("valSummary").innerHTML = `<span class="err-pill">错误 ${r.errors}</span> <span class="warn-pill">警告 ${r.warnings}</span>`;
    const t = { empty: "图片无标注", out_of_bounds: "坐标越界", zero_size: "宽高为 0", few_vertices: "顶点不足",
      self_intersect: "多边形自相交", invalid_class: "类别 id 非法", deleted_class: "类别已删除",
      too_small: "面积过小", duplicate: "重复标注" };
    $("issueList").innerHTML = r.issues.map((i) => `
      <div class="issue-item" data-iid="${i.image_id}" data-aid="${i.annotation_id || ""}">
        <span class="sev ${i.severity}"></span>
        <div><b>${UI.esc(i.image_name)}</b>：${t[i.type] || i.type}<br><span class="muted">${UI.esc(i.message)}</span></div>
      </div>`).join("") || `<p class="muted">✔ 未发现问题${r.empty_images ? `（${r.empty_images} 张图片尚无标注，仅统计）` : ""}</p>`;
    $("issueList").querySelectorAll(".issue-item").forEach((el) => {
      el.onclick = async () => {
        await openImage(el.dataset.iid, el.dataset.aid || null);
        // 必须切到画布：不切的话数据加载了，用户却还停在校验页，看不到要修的那条
        if (S.view !== "canvas") openView("canvas", false);
      };
    });
    return r;
  } finally { btn.disabled = false; btn.textContent = "运行校验"; }
}

/* ---------- 模型交叉质检 ---------- */
const QC_KIND = { missed: "疑似漏标", false_pos: "疑似误标", wrong_class: "错类别", drift: "边界漂移" };
const QC_SEV = { error: "err-pill", warn: "warn-pill" };
function bindQc() {
  UI.guard($("btnQc"), runQc);
}
async function runQc() {
  if (!S.project) return null;
  const btn = $("btnQc");
  btn.disabled = true; btn.textContent = "质检中…";
  try {
    const r = await API.get(`/api/projects/${S.project.id}/qc`);
    S.lastQc = r;
    $("qcSummary").innerHTML =
      `<span class="err-pill">错误 ${r.error_count}</span> <span class="warn-pill">警告 ${r.warn_count}</span>`;
    const kindPill = Object.entries(r.kind_count).filter(([, n]) => n > 0)
      .map(([k, n]) => `<span class="muted">${QC_KIND[k] || k} ${n}</span>`).join(" ");
    const head = kindPill ? `<p class="muted" style="margin-top:4px">${kindPill}</p>` : "";
    const items = r.issues.map((img) => `
      <div class="issue-item" data-iid="${img.image_id}">
        <span class="sev ${img.issues.some(i => i.severity === "error") ? "error" : "warn"}"></span>
        <div><b>${UI.esc(img.image_name)}</b>（${img.issues.length} 处）<br>
          <span class="muted">${img.issues.map(i => `${QC_KIND[i.kind] || i.kind}（${UI.esc(i.class_name)}）`).join("、")}</span>
        </div>
      </div>`).join("");
    $("qcList").innerHTML = head + (items ||
      `<p class="muted">✔ 未发现交叉质检问题${r.skipped_images ? `（${r.skipped_images} 张图无模型参照，已跳过）` : ""}</p>`);
    $("qcList").querySelectorAll(".issue-item").forEach((el) => {
      el.onclick = async () => {
        await openImage(el.dataset.iid, null);
        if (S.view !== "canvas") openView("canvas", false);
      };
    });
    return r;
  } catch (e) {
    UI.toast("交叉质检失败：" + e.message, "error");
    return null;
  } finally { btn.disabled = false; btn.textContent = "运行交叉质检"; }
}

/* ---------- 导出 ---------- */
const FORMATS = [["yolo", "YOLO 检测"], ["yolo_seg", "YOLO-Seg"], ["voc", "VOC XML"], ["coco", "COCO"], ["labelme", "LabelMe"]];
function isSlimMode() { try { return localStorage.getItem("al-slim") === "1"; } catch (e) { return false; } }
function bindExport() {
  const fmtList = isSlimMode() ? FORMATS.filter(([k]) => k !== "voc" && k !== "labelme") : FORMATS;
  $("fmtChips").innerHTML = fmtList.map(([k, n]) => `<span class="chip ${k === "yolo" ? "on" : ""}" data-fmt="${k}">${n}</span>`).join("");
  $("fmtChips").querySelectorAll(".chip").forEach((c) => { c.onclick = () => c.classList.toggle("on"); });
  $("exportScope").onchange = renderExportScope;
  renderExportScope();
  if ($("exportSplit")) $("exportSplit").onchange = renderExportSplit;
  renderExportSplit();
  // 跳过未标注图片：默认开启，localStorage 记住用户选择
  const skipEmpty = localStorage.getItem("al-skip-empty") !== "0";
  if ($("swSkipEmpty")) UI.bindSwitch($("swSkipEmpty"), skipEmpty, (v) => {
    localStorage.setItem("al-skip-empty", v ? "1" : "0");
  });
  UI.guard($("btnExport"), doExport);
}
function renderExportScope() {
  const mode = $("exportScope").value;
  const host = $("exportScopeDetail");
  if (mode === "groups") {
    host.innerHTML = (S.project.groups || []).filter(g => g.id !== "default")
      .map(g => `<span class="chip on" data-gid="${g.id}">${UI.esc(g.name)}</span>`).join("");
    host.querySelectorAll(".chip").forEach(c => c.onclick = () => c.classList.toggle("on"));
  } else if (mode === "tags") {
    host.innerHTML = (S.project.tags || [])
      .map(t => `<span class="chip on" data-tid="${t.id}">${UI.esc(t.name)}</span>`).join("");
    host.querySelectorAll(".chip").forEach(c => c.onclick = () => c.classList.toggle("on"));
  } else if (mode === "status") {
    // MS-用户需求：只导出已标注的图片，可选「人工标注/已复核」或「有任意标注」
    host.innerHTML = `
      <label class="row" style="gap:8px;align-items:center;margin-top:4px;cursor:pointer">
        <input type="radio" name="exportStatus" value="manual" checked style="width:auto">
        <span class="muted" style="font-size:12px">仅「人工标注 / 已复核」的图片（推荐，训练集干净）</span>
      </label>
      <label class="row" style="gap:8px;align-items:center;margin-top:4px;cursor:pointer">
        <input type="radio" name="exportStatus" value="annotated" style="width:auto">
        <span class="muted" style="font-size:12px">任何有标注的图片（含模型预标注）</span>
      </label>`;
  } else host.innerHTML = "";
}
/* 导出前预检：把「会让数据集不可用」的问题在导出前讲清楚，而不是导出后才发现要返工 */
async function preflightExport() {
  const pid = S.project.id;
  let v;
  try {
    v = await API.post(`/api/projects/${pid}/validate`, {});
  } catch (e) {
    console.warn("导出预检失败，按放行处理", e);   // 预检本身不该成为导出的阻塞点
    return true;
  }
  S.lastValidation = v;
  const errors = v.errors || 0, warns = v.warnings || 0, empty = v.empty_images || 0;
  const blockOn = $("swBlockExport") && $("swBlockExport").classList.contains("on");

  if (errors > 0 && blockOn) {
    const go = await UI.confirm({
      title: "导出被阻断", danger: true,
      okText: "去校验并修复", cancelText: "先不导出",
      text: `校验发现 ${errors} 个错误${warns ? `、${warns} 个警告` : ""}。\n`
          + `当前开着「导出时禁止存在错误」，所以不会生成数据集。\n\n`
          + `坐标越界、类别丢失这类问题导出后才处理，返工成本远高于现在修。`,
    });
    // 跳过去顺手把校验跑出来，否则用户落到一个空面板还得再点一次「运行校验」
    if (go) { openView("validate"); setTimeout(() => { if ($("btnValidate")) runValidate(); }, 80); }
    return false;
  }
  if (!errors && !warns && !empty) return true;    // 干净就直接导出，不打扰

  const lines = [];
  if (errors) lines.push(`· ${errors} 个错误：坐标越界 / 类别丢失 / 自相交等，部分样本可能不可用`);
  if (warns) lines.push(`· ${warns} 个警告：面积过小 / 顶点不足等，对训练影响有限`);
  const skipEmpty = $("swSkipEmpty") && $("swSkipEmpty").classList.contains("on");
  if (empty && !skipEmpty) lines.push(`· ${empty} 张图片没有任何标注，会以「空标注」形式导出（可在下方关掉「跳过未标注的图片」以保留它们）`);
  if (empty && skipEmpty) lines.push(`· ${empty} 张未标注的图片将被自动跳过（已开「跳过未标注的图片」）`);
  return await UI.confirm({
    title: "导出前预检", danger: errors > 0,
    okText: "仍然导出", cancelText: "返回修改",
    text: `这些情况你需要先知道：\n\n${lines.join("\n")}\n\n`
        + `具体是哪些图片，可以点左侧「校验」逐条查看并跳转修复。`,
  });
}

function renderExportSplit() {
  const el = $("exportSplit");
  if (!el) return;
  const mode = el.value;
  const box = $("exportSplitRatio");
  if (box) box.classList.toggle("hidden", mode !== "ratio");
  const note = $("exportSplitNote");
  if (!note) return;
  note.textContent = mode === "ratio"
    ? "训练集拿剩余比例；图片很少时会自动保证验证集至少 1 张、训练集至少 1 张。"
    : mode === "all"
      ? "全部进 images/train，data.yaml 不写 val——YOLO 训练前需要自己补验证集。"
      : "按图片现有的 train / val / test 分组打包，没分组的图默认进 train。";
}

async function doExport() {
  if (!S.project) return;
  const formats = [...$("fmtChips").querySelectorAll(".chip.on")].map(c => c.dataset.fmt);
  if (!formats.length) return UI.toast("请至少选择一种导出格式", "warn");
  const mode = $("exportScope").value;
  const picked = [...$("exportScopeDetail").querySelectorAll(".chip.on")];
  if (mode === "groups" && !picked.length) return UI.toast("还没选分组：在下面点上要导出的分组，或把范围改成「整个项目」", "warn", 5000);
  if (mode === "tags" && !picked.length) return UI.toast("还没选标签：在下面点上要导出的标签，或把范围改成「整个项目」", "warn", 5000);
  // 导出前先把未保存的编辑落盘，否则防抖窗口内的最新标注会缺席导出
  await flushSave();
  if (!(await preflightExport())) return;
  const scope = { mode };
  if (mode === "groups") scope.group_ids = picked.map(c => c.dataset.gid);
  if (mode === "tags") scope.tag_ids = picked.map(c => c.dataset.tid);
  if (mode === "status") {
    const r = document.querySelector('input[name="exportStatus"]:checked');
    scope.status = r ? r.value : "manual";
  }
  // 跳过未标注的空图（默认开）：导出范围计算时直接排除，空图不再以「空标注」形式混入数据集
  if (mode !== "status" && $("swSkipEmpty") && $("swSkipEmpty").classList.contains("on")) {
    scope.skip_empty = true;
  }

  // 数据切分：ratio 时按比例随机分 train/val/test，group 时沿用图片已有分组
  const splitMode = $("exportSplit") ? $("exportSplit").value : "group";
  const split = { mode: splitMode };
  if (splitMode === "ratio") {
    const pct = (id, def) => {
      const v = parseFloat(($(id) || {}).value);
      return Number.isFinite(v) ? Math.min(Math.max(v, 0), 50) / 100 : def;
    };
    split.val = pct("exportValPct", 0.2);
    split.test = pct("exportTestPct", 0);
    split.seed = ($("exportSeed") && $("exportSeed").value) || "42";
    if (split.val + split.test >= 0.9) {
      return UI.toast("验证集 + 测试集不能超过 90%：训练集至少要留 10%，否则训不出东西", "warn", 5500);
    }
  }
  try {
    const r = await API.post(`/api/projects/${S.project.id}/export`,
      { formats, scope, split, dest_dir: S.exportDest || "", unpack: !!(S.exportDest && $("exportUnpack") && $("exportUnpack").checked) });
    $("exportProg").classList.remove("hidden");
    S.exportTaskId = r.task_id;   // 供「取消」按钮调用 /api/tasks/<tid>/cancel（MS34）
    S.exportStop = API.pollTask(r.task_id, (t) => {
      $("exportBar").style.transform = "scaleX(" + (t.progress || 0) / 100 + ")";
      $("exportStatus").textContent = `${t.current}/${t.total}（${t.progress}%）`;
      $("exportEta").textContent = API.fmtEta(t.eta_seconds);
      if (t.status === "done") {
        $("exportProg").classList.add("hidden");
        S.exportTaskId = null;
        const dl = t.result && t.result.delivered;
        if (dl && dl.dest) {
          // 保存到自定义文件夹：不触发浏览器下载，直接提示落盘位置
          UI.toast(dl.unpacked ? `已解包保存到：${dl.dest}` : `已保存到：${dl.dest}`, "success", 8000);
        } else {
          UI.toast("导出完成，正在下载…", "success");
          if (t.result && t.result.download_url) {
            const a = document.createElement("a");
            a.href = t.result.download_url; a.download = "";
            document.body.appendChild(a); a.click(); a.remove();
          }
        }
        renderExportHistory();
      } else if (t.status === "error") {
        $("exportProg").classList.add("hidden");
        S.exportTaskId = null;
        UI.toast("导出失败：" + ((t.errors && t.errors[0]) || "未知"), "error", 6000);
      } else if (t.status === "cancelled") {
        $("exportProg").classList.add("hidden");
        S.exportTaskId = null;
        UI.toast("导出任务已取消（已完成的导出历史不受影响）", "info", 3600);
      }
    });
  } catch (e) { UI.toast(e.message + (e.hint ? "：" + e.hint : ""), "error", 6000); }
}
$("btnExportCancel") && ($("btnExportCancel").onclick = async () => {  if (!S.exportTaskId) return UI.toast("当前没有进行中的导出任务", "info", 2000);
  try {
    await API.post(`/api/tasks/${S.exportTaskId}/cancel`, {});
    if (S.exportStop) S.exportStop();   // 立即停止前端轮询，状态以后端确认为准
    UI.toast("已请求取消导出任务", "info", 2400);
  } catch (e) { UI.toast("取消失败：" + _errMsg(e), "error", 4000); }
});
async function renderExportHistory() {
  if (!S.project) return;
  let r;
  try {
    r = await API.get(`/api/projects/${S.project.id}/exports`);
  } catch (e) {
    // 旧实现无兜底：失败后历史卡停在上一次内容或空白（审计 #8）
    $("exportHistory").innerHTML = `<p class="muted">导出历史读取失败（${UI.esc(_errMsg(e))}）</p>`;
    return;
  }
  $("exportHistory").innerHTML = r.exports.slice().reverse().map((e) => `
    <div class="row" style="margin-bottom:6px">
      <span class="badge">${e.delivered ? "已交付" : "未交付"}</span>
      <a class="muted" href="/api/projects/${S.project.id}/exports/${encodeURIComponent(e.file)}" style="flex:1;text-overflow:ellipsis;overflow:hidden">${UI.esc(e.file)}</a>
      ${e.delivered ? "" : `<button class="btn sm ghost" data-deliver="${UI.esc(e.file)}">标记已交付</button>`}
    </div>`).join("") || `<p class="muted">暂无导出记录</p>`;
  $("exportHistory").querySelectorAll("[data-deliver]").forEach((b) => {
    b.onclick = async () => {
      await API.post(`/api/projects/${S.project.id}/exports/deliver`, { file: b.dataset.deliver });
      UI.toast("已标记为交付", "success");
      renderExportHistory();
    };
  });
}

/* ---------- 快照 ---------- */
function bindSnapshots() {
  $("btnSnapCreate").onclick = async () => {
    if (!S.project) return;
    const name = await UI.prompt({ title: "创建快照", text: "快照只保存标注/分组/标签元数据，不复制图片文件", placeholder: "如：第一轮标注完成" });
    if (name == null) return;
    await flushSave();
    const r = await API.post(`/api/projects/${S.project.id}/snapshots`, { name });
    trackTask(r.task_id, "创建快照", renderSnapshots);
  };
  $("btnIsolation").onclick = manageIsolation;
}
async function renderSnapshots() {
  if (!S.project) return;
  let r;
  try {
    r = await API.get(`/api/projects/${S.project.id}/snapshots`);
  } catch (e) {
    $("snapList").innerHTML = `<p class="muted">快照列表读取失败（${UI.esc(_errMsg(e))}）</p>`;
    return;
  }
  $("snapList").innerHTML = r.snapshots.map((s) => `
    <div class="snap-item" data-sid="${s.id}">
      <div class="row"><b>${UI.esc(s.name)}</b>${s.backup ? '<span class="badge">备份</span>' : ""}<div class="spacer"></div>
        <span class="t">${new Date(s.created_at * 1000).toLocaleString("zh-CN")}</span></div>
      <div class="row" style="margin-top:4px">
        <span class="muted">${s.image_count} 张 · ${API.fmtSize(s.size)}</span>
        <div class="spacer"></div>
        <button class="btn sm" data-restore="${s.id}">回退</button>
        <button class="btn sm ghost" data-diff="${s.id}">对比</button>
        <button class="btn sm ghost" data-dels="${s.id}">✕</button>
      </div>
    </div>`).join("") || `<p class="muted">暂无快照</p>`;
  $("snapList").querySelectorAll("[data-restore]").forEach((b) => {
    b.onclick = async () => {
      const sid = b.dataset.restore;
      const ok = await UI.confirm({ title: "回退到该快照", danger: true, okText: "回退",
        text: "标注、分组、标签将完全还原为快照时状态；\n快照之后新增的图片移入隔离区（不删除）；\n系统会先自动创建「回退前备份」。" });
      if (!ok) return;
      await flushSave();
      // P0-2：快照可能带回「当前已清理掉」的类别。后端检测到类别差异会回 409，
      // 这里弹一次选择：一起还原类别 / 只还原标注（多数场景用户真正想要的）。
      let restoreClasses = true;
      let r;
      try {
        r = await API.post(`/api/projects/${S.project.id}/snapshots/${sid}/restore`);
      } catch (e) {
        if (e.code !== "classes_diff") throw e;
        const d = e.classes_diff || {};
        const names = (d.only_in_snapshot || []).join("、");
        const pick = await UI.confirm({
          title: "快照包含当前不存在的类别",
          danger: false,
          okText: "一起还原类别",
          cancelText: "只还原标注",
          text: `该快照有 ${d.count} 个当前不存在的类别：\n${UI.esc(names || "（明细缺失）")}\n\n「只还原标注」后这些类别不会回来；\n「一起还原」则完全恢复到快照时的类别表。` });
        restoreClasses = pick;
        r = await API.post(`/api/projects/${S.project.id}/snapshots/${sid}/restore`,
                           { restore_classes: restoreClasses, confirm_classes: true });
      }
      trackTask(r.task_id, "回退快照", async () => {
        await openProject(S.project.id);
        UI.toast(restoreClasses ? "回退完成" : "回退完成（未还原类别）", "success");
      });
    };
  });
  $("snapList").querySelectorAll("[data-diff]").forEach((b) => {
    b.onclick = async () => {
      const opts = [["current", "当前状态"]];
      for (const s of r.snapshots) {
        if (!s.backup && s.id !== b.dataset.diff) opts.push([s.id, s.name]);
      }
      const a = await pickOne("对比基准：", opts);
      if (!a) return;
      const d = await API.get(`/api/projects/${S.project.id}/snapshots/diff?a=${a}&b=${b.dataset.diff}`);
      const st = d.stats;
      UI.confirm({ title: "差异对比结果", okText: "关闭",
        text: `新增图片：${st.added}\n删除图片：${st.removed}\n标注变更：${st.annotations_changed}\n分组/标签变更：${st.group_tag_changed}${d.truncated ? "\n（超过 5000 张，已降级为仅统计）" : ""}` });
    };
  });
  $("snapList").querySelectorAll("[data-dels]").forEach((b) => {
    b.onclick = async () => {
      const ok = await UI.confirm({ title: "删除快照", danger: true, okText: "删除", text: "删除后不可恢复，确认？" });
      if (!ok) return;
      await API.del(`/api/projects/${S.project.id}/snapshots/${b.dataset.dels}?confirm=1`);
      renderSnapshots();
    };
  });
}
async function manageIsolation() {
  const st = await API.get(`/api/projects/${S.project.id}/snapshots/isolation`);
  const ok = await UI.confirm({ title: "隔离区管理", okText: "清理", danger: true,
    text: `隔离区现有 ${st.count} 个文件，占用 ${API.fmtSize(st.size)}。\n清理后：删除过的图片与历史回退隔离文件将不可恢复。\n确认清理？` });
  if (!ok) return;
  const r = await API.post(`/api/projects/${S.project.id}/snapshots/isolation/clear`, { confirm: true });
  UI.toast(`已清理 ${r.count} 个文件，释放 ${API.fmtSize(r.size)}`, "success");
}

/* ---------- 工具 ---------- */
function downloadBlob(blob, name) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 3000);
}
function bindPanels() {
  bindUpload();
}

boot().catch((e) => {
  // P1-7：boot 里任何一步抛错（new Editor 失败、DOM id 改名、/api/me 超时），
  // 旧实现没有兜底 → 启动页永远停在「正在初始化…」，用户只看到黑屏死等。
  // 打包桌面版无控制台，这条提示是唯一的排障入口。
  try {
    console.error("AutoLabel 启动失败：", e);
  } catch (_e) { /* console 被环境禁掉时也不能炸 */ }
  const s = document.getElementById("splashStatus");
  if (s) {
    if (s._stageTimer) { clearInterval(s._stageTimer); s._stageTimer = null; }
    s.textContent = "启动失败：" + ((e && (e.message || e.code)) || e) +
      "（请刷新重试；反复出现按 F12 看控制台）";
  }
});
// 加载超过 20 秒还没有进入应用/登录页：多半是服务没起来或隧道半死不活，
// 给一句人话提示，别让用户对着转圈的启动页猜（P1-7）
setTimeout(() => {
  const appEl = document.getElementById("app");
  const authEl = document.getElementById("authOverlay");
  const s = document.getElementById("splashStatus");
  if (s && appEl && appEl.classList.contains("hidden") &&
      authEl && authEl.classList.contains("hidden")) {
    s.textContent = "加载时间过长：请确认 AutoLabel 服务已启动，或刷新页面重试";
  }
}, 20000);
