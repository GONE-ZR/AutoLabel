/* UI 组件：Toast、确认/输入对话框、开关、Tab、折叠分区 */
"use strict";

const UI = {
  toast(msg, type = "info", ms = 3000) {
    const host = document.getElementById("toasts");
    // 最多同时显示 3 条，避免叠成一片把内容挡住
    while (host.children.length >= 3) host.firstElementChild.remove();
    const el = document.createElement("div");
    el.className = "toast " + type;
    el.textContent = msg;
    el.setAttribute("role", "status");
    el.onclick = () => this.dismiss(el);
    host.appendChild(el);
    setTimeout(() => this.dismiss(el), ms);
  },
  dismiss(el) {
    if (!el.parentNode || el.classList.contains("out")) return;
    el.classList.add("out");
    setTimeout(() => el.remove(), 260);
  },

  /* 确认对话框（危险操作居中 + 缩放淡入 + Esc 关闭 + 焦点管理）
     P2-11：title/text/requireText 在出口统一 UI.esc —— 调用方直接传原始字符串即可，
     不用（也不应）再自己包一层 UI.esc。项目名/模板名是用户可控文本，且项目包
     可以导入（别人分享的 zip 里带项目名），这是注入面的根因修：以前靠调用点自觉
     esc，漏一处就是存储型注入入口（app.js 标签集载入那处就漏过）。 */
  confirm({ title, text, okText = "确认", cancelText = "取消", danger = false, requireText = null }) {
    return new Promise((resolve) => {
      const mask = document.createElement("div");
      mask.className = "modal-mask";
      mask.innerHTML = `
        <div class="modal" role="dialog" aria-modal="true">
          <h3>${UI.esc(title)}</h3><p>${UI.esc(text)}</p>
          ${requireText ? `<div class="field"><label>请输入「${UI.esc(requireText)}」以确认</label><input class="input" id="_confirmInput"></div>` : ""}
          <div class="modal-actions">
            <button class="btn" data-act="cancel">${UI.esc(cancelText)}</button>
            <button class="btn ${danger ? "danger" : "primary"}" data-act="ok">${UI.esc(okText)}</button>
          </div>
        </div>`;
      document.getElementById("modalHost").appendChild(mask);
      const okBtn = mask.querySelector('[data-act="ok"]');
      const cancelBtn = mask.querySelector('[data-act="cancel"]');
      // 危险按钮不占默认焦点（焦点先落在取消上），Esc 关闭，焦点归还
      const prevFocus = document.activeElement;
      (requireText ? mask.querySelector("#_confirmInput") : cancelBtn).focus();
      const close = (v) => {
        mask.remove();
        document.removeEventListener("keydown", onKey, true);
        if (prevFocus && prevFocus.focus) prevFocus.focus();
        resolve(v);
      };
      const onKey = (e) => {
        if (e.key === "Escape") { e.stopPropagation(); close(false); }
        if (e.key === "Tab") {  // 焦点陷阱：在弹窗内循环
          const focusables = [requireText ? mask.querySelector("#_confirmInput") : null,
                              cancelBtn, okBtn].filter(Boolean);
          const idx = focusables.indexOf(document.activeElement);
          e.preventDefault();
          const next = e.shiftKey ? (idx <= 0 ? focusables.length - 1 : idx - 1)
                                  : (idx === focusables.length - 1 ? 0 : idx + 1);
          focusables[next].focus();
        }
      };
      document.addEventListener("keydown", onKey, true);
      mask.addEventListener("click", (e) => {
        if (e.target === mask) close(false);
        const act = e.target.dataset && e.target.dataset.act;
        if (act === "cancel") close(false);
        if (act === "ok") {
          if (requireText) {
            const v = mask.querySelector("#_confirmInput").value.trim();
            if (v !== requireText) { UI.toast("输入不一致，已阻止操作", "warn"); return; }
          }
          close(true);
        }
      });
    });
  },

  prompt({ title, text = "", placeholder = "", value = "", options = null, multiline = false, required = false }) {
    return new Promise((resolve) => {
      const mask = document.createElement("div");
      mask.className = "modal-mask";
      // options 存在时渲染下拉选择框；否则渲染文本输入框。
      // multiline=true 用多行文本域：classes.txt 这种"每行一个"的内容塞进单行
      // <input> 会把换行吞掉，粘进去等于只导入了一行（导入 classes.txt 曾经就是这样）。
      /* options 兼容两种写法：[value, label] 数组 与 {value, label} 对象。
         以前只认对象，而「从项目复制 / 加载类别模板」传的是数组，于是每个 <option>
         的 value 都变成字符串 "undefined"、可见文字为空 —— 用户选不了项目，
         提交后请求打到 /api/projects/undefined/classes 直接 404。
         （2026-11-10 随类别导入闸门一并修复） */
      const opts = (options || []).map((o) => (Array.isArray(o)
        ? { value: o[0], label: o[1] }
        : (o && typeof o === "object"
            ? { value: o.value, label: (o.label === undefined ? o.value : o.label) }
            : { value: o, label: o })));
      const fieldHtml = options
        ? `<div class="field"><select class="input" id="_promptSelect">${opts.map(o =>
            `<option value="${UI.esc(String(o.value))}"${String(o.value) === String(value) ? " selected" : ""}>${UI.esc(o.label)}</option>`
          ).join("")}</select></div>`
        : multiline
          ? `<div class="field"><textarea class="input" id="_promptInput" rows="8"
               placeholder="${UI.esc(placeholder)}"
               style="font-family:var(--mono);line-height:1.6;min-height:160px;resize:vertical"
             ></textarea></div>`
          : `<div class="field"><input class="input" id="_promptInput" placeholder="${UI.esc(placeholder)}"></div>`;
      mask.innerHTML = `
        <div class="modal" role="dialog" aria-modal="true">
          <h3>${UI.esc(title)}</h3>${text ? `<p>${UI.esc(text)}</p>` : ""}
          ${fieldHtml}
          <div class="modal-actions">
            <button class="btn" data-act="cancel">取消</button>
            <button class="btn primary" data-act="ok">确定</button>
          </div>
        </div>`;
      document.getElementById("modalHost").appendChild(mask);
      const input = mask.querySelector("#_promptInput");
      const select = mask.querySelector("#_promptSelect");
      const prevFocus = document.activeElement;
      if (input) { input.value = value; setTimeout(() => input.focus(), 50); }
      else setTimeout(() => select && select.focus(), 50);
      const close = (v) => {
        mask.remove();
        document.removeEventListener("keydown", onKey, true);
        if (prevFocus && prevFocus.focus) prevFocus.focus();
        resolve(v);
      };
      /* required 校验：空值不关闭对话框，标红并给文字提示（以前空值静默关闭，
         用户分不清是取消了还是提交失败——新建项目空名就是这样丢反馈的） */
      const tryClose = (v) => {
        if (required && !(v && String(v).trim())) {
          const el = select || input;
          if (el) { el.classList.add("input-error"); el.focus(); }
          let tip = mask.querySelector("._promptErr");
          if (!tip) {
            tip = document.createElement("p");
            tip.className = "_promptErr";
            (el && el.parentElement ? el.parentElement : mask.querySelector(".modal")).appendChild(tip);
          }
          tip.textContent = "内容不能为空";
          return;
        }
        close(v);
      };
      const onKey = (e) => {
        if (e.key === "Escape") { e.stopPropagation(); close(null); return; }
        if (e.key === "Enter") {
          // 多行模式：Enter 换行，Ctrl/⌘+Enter 才提交（否则 classes.txt 永远只能写一行）
          if (multiline && !(e.ctrlKey || e.metaKey)) return;
          e.preventDefault();
          tryClose(select ? select.value : input.value.trim());
          return;
        }
        if (e.key === "Tab") {
          const focusables = [select || input, mask.querySelector('[data-act="cancel"]'),
                              mask.querySelector('[data-act="ok"]')].filter(Boolean);
          if (!focusables.length) return;
          const idx = focusables.indexOf(document.activeElement);
          const next = idx < 0
            ? (e.shiftKey ? focusables.length - 1 : 0)
            : (e.shiftKey ? (idx - 1 + focusables.length) % focusables.length
                          : (idx + 1) % focusables.length);
          e.preventDefault();
          focusables[next].focus();
        }
      };
      document.addEventListener("keydown", onKey, true);
      mask.addEventListener("click", (e) => {
        if (e.target === mask) close(null);
        if (e.target.dataset && e.target.dataset.act === "cancel") close(null);
        if (e.target.dataset && e.target.dataset.act === "ok") {
          tryClose(select ? select.value : input.value.trim());
        }
      });
    });
  },

  /* 防重复提交：所有发请求的按钮统一包裹（禁用 + busy 标记 + is-loading）。
     返回注册的处理器：调用方要拿返回值做解绑时可用（旧实现不返回，
     `el.onclick = UI.guard(el, fn)` 这种写法等于把 undefined 赋给 onclick）。 */
  guard(el, fn) {
    if (!el) return null;
    const handler = async (e) => {
      if (el.dataset.busy) return;
      el.dataset.busy = "1";
      const prevText = el.textContent;
      el.disabled = true;
      el.classList.add("is-loading");
      el.innerHTML = '<span class="spinner"></span>' + prevText;
      try { await fn(e); }
      finally {
        delete el.dataset.busy;
        el.disabled = false;
        el.classList.remove("is-loading");
        el.textContent = prevText;
      }
    };
    el.addEventListener("click", handler);
    return handler;
  },

  bindSwitch(el, initial, onChange) {
    el.classList.toggle("on", !!initial);
    el.setAttribute("role", "switch");
    el.setAttribute("aria-checked", String(!!initial));
    el.tabIndex = 0;   // 可聚焦：键盘用户能通过 Tab 到达并切换
    const flip = () => {
      const v = !el.classList.contains("on");
      el.classList.toggle("on", v);
      el.setAttribute("aria-checked", String(v));
      onChange && onChange(v);
    };
    el.onclick = flip;
    el.onkeydown = (e) => {
      if (e.key === " " || e.key === "Enter") { e.preventDefault(); flip(); }
    };
  },

  /* Tab 组（容器内 .tab[data-tab] + .tab-body[data-tab]） */
  bindTabs(container) {
    container.addEventListener("click", (e) => {
      const tab = e.target.closest(".tab[data-tab]");
      if (!tab) return;
      const key = tab.dataset.tab;
      const scope = container.closest(".panel-right, .panel-left, body") || document;
      container.querySelectorAll(".tab[data-tab]").forEach((t) => t.classList.toggle("on", t === tab));
      scope.querySelectorAll(`.tab-body[data-tab="${key}"]`).forEach((b) => {
        scope.querySelectorAll(".tab-body").forEach((x) => {
          if (x.closest(".panel-right") === b.closest(".panel-right")) x.classList.remove("on");
        });
        b.classList.add("on");
      });
    });
  },

  bindSections(root) {
    root.querySelectorAll(".section-head").forEach((head) => {
      head.addEventListener("click", () => {
        head.parentElement.classList.toggle("open");
      });
    });
  },

  el(html) {
    const t = document.createElement("template");
    t.innerHTML = html.trim();
    return t.content.firstChild;
  },

  esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  },

  /* 右键菜单：UI.ctxMenu(items, x, y)
     items 项：{ label, action, disabled, danger } 或 { sep: true }（分隔线）。
     全局同时只存在一个菜单；点击菜单外 / Esc / 滚轮 / 窗口失焦都会关闭；
     位置超出屏幕边缘时自动向内收（先渲染量尺寸再钳位）。 */
  ctxMenu(items, x, y) {
    this.closeCtxMenu();
    if (!items || !items.length) return;
    const menu = document.createElement("div");
    menu.className = "ctx-menu";
    menu.setAttribute("role", "menu");
    for (const it of items) {
      if (it.sep) {
        const s = document.createElement("div");
        s.className = "ctx-sep";
        menu.appendChild(s);
        continue;
      }
      const b = document.createElement("button");
      b.type = "button";
      b.className = "ctx-item" + (it.danger ? " danger" : "");
      b.textContent = it.label;
      b.setAttribute("role", "menuitem");
      if (it.disabled) b.disabled = true;
      else b.onclick = (ev) => { ev.stopPropagation(); this.closeCtxMenu(); it.action && it.action(); };
      menu.appendChild(b);
    }
    document.body.appendChild(menu);
    const r = menu.getBoundingClientRect();
    menu.style.left = Math.max(4, Math.min(x, window.innerWidth - r.width - 4)) + "px";
    menu.style.top = Math.max(4, Math.min(y, window.innerHeight - r.height - 4)) + "px";
    const close = (e) => {
      if (e.type === "keydown" && e.key !== "Escape") return;
      if (e.type === "mousedown" && menu.contains(e.target)) return;
      this.closeCtxMenu();
      if (e.type === "keydown") e.stopPropagation();   // Esc 只关菜单，不往下取消绘制/清选中
    };
    this._ctxClose = close;
    setTimeout(() => {   // 等本回合右键事件走完再挂监听，避免菜单刚开就被同一次点击关掉
      document.addEventListener("mousedown", close, true);
      document.addEventListener("keydown", close, true);
      window.addEventListener("wheel", close, { passive: true });
      window.addEventListener("blur", close);
    }, 0);
  },
  closeCtxMenu() {
    const m = document.querySelector(".ctx-menu");
    if (m) m.remove();
    const close = this._ctxClose;
    if (close) {
      document.removeEventListener("mousedown", close, true);
      document.removeEventListener("keydown", close, true);
      window.removeEventListener("wheel", close);
      window.removeEventListener("blur", close);
      this._ctxClose = null;
    }
  },
};
