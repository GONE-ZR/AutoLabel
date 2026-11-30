/* API 客户端：统一 fetch 封装（CSRF 头、401 跳登录、错误格式 {code,message,hint}）与任务轮询 */
"use strict";

const API = {
  csrf: "",
  onUnauthorized: null,

  /* 本地构造的错误统一抛真 Error 对象（P2-12）：普通对象没有堆栈、
     instanceof Error 为 false，控制台里看不到出错位置，排障全靠猜。
     code/hint 挂在 Error 上，调用方的 e.code / e.message / e.hint 用法不变。 */
  _err(code, message, hint) {
    const e = new Error(message);
    e.code = code;
    if (hint !== undefined) e.hint = hint;
    return e;
  },

  async _fetch(method, url, body, isForm) {
    const opts = { method, headers: { "X-CSRF-Token": this.csrf } };
    if (body !== undefined && !isForm) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    } else if (isForm) {
      opts.body = body;
    }
    let resp;
    try {
      // 审计 🟡10：裸 fetch 无超时——隧道半开断连时上传进度条会永久冻结。
      // 上传（isForm）给足 300s（90MB 分包在弱网下也要时间），其余 60s。
      opts.signal = AbortSignal.timeout(isForm ? 300000 : 60000);
      resp = await fetch(url, opts);
    } catch (e) {
      if (e && e.name === "TimeoutError") {
        throw this._err("timeout", "请求超时" + (isForm ? "（大图弱网上传建议分批）" : "") + "，请重试", String(e));
      }
      throw this._err("network", "网络请求失败，请检查连接", String(e));
    }
    let data = null;
    try { data = await resp.json(); } catch (e) { /* 非 JSON */ }
    if (resp.status === 401) {
      // 登录接口的 401 是「密码错误」，保留服务端原文；其余接口 401 才跳登录
      if (url.includes("/api/login")) {
        throw data || this._err("login_failed", "账号或密码错误");
      }
      if (this.onUnauthorized) this.onUnauthorized();
      throw data || this._err("unauthorized", "请先登录");
    }
    if (!resp.ok) {
      throw data || this._err("http_" + resp.status, `请求失败（${resp.status}）`);
    }
    return data;
  },
  get(url) { return this._fetch("GET", url); },
  /* isForm 必须透传：上传图片走 FormData，若丢失会被当作 JSON 序列化成 "{}"，
     服务器收到空请求体报「未收到任何文件」——UI 上传全挂的真凶 */
  post(url, body, isForm) { return this._fetch("POST", url, body, isForm); },
  put(url, body, isForm) { return this._fetch("PUT", url, body, isForm); },
  patch(url, body, isForm) { return this._fetch("PATCH", url, body, isForm); },
  del(url) { return this._fetch("DELETE", url); },

  /* 任务轮询：每秒查询，回调接收任务对象；返回停止函数 */
  pollTask(taskId, onTick, intervalMs = 1000) {
    let stopped = false;
    const tick = async () => {
      if (stopped) return;
      let t = null;
      try { t = await this.get("/api/tasks/" + taskId); }
      catch (e) { onTick({ status: "error", errors: [e.message || "任务查询失败"] }); stopped = true; return; }
      try {
        onTick(t);
      } catch (e) {
        // P2-12：回调一抛异常，setTimeout 链会断掉（变成未处理 rejection），
        // 界面就停在原地不动——这里兜住并继续轮询，直到任务出结果为止。
        try { console.error("pollTask 回调异常（轮询继续）:", e); } catch (_e) { /* ignore */ }
      }
      if (t.status === "done" || t.status === "error" || t.status === "cancelled") { stopped = true; return; }
      setTimeout(tick, intervalMs);
    };
    tick();
    return () => { stopped = true; };
  },

  fmtTokens(n) { return n >= 1000 ? (n / 1000).toFixed(1) + "k" : String(n); },
  fmtEta(s) {
    if (s == null) return "";
    if (s < 60) return `约 ${s} 秒`;
    return `约 ${Math.floor(s / 60)} 分 ${s % 60} 秒`;
  },
  fmtSize(n) {
    if (n == null) return "";
    const u = ["B", "KB", "MB", "GB"]; let i = 0;
    while (n >= 1024 && i < 3) { n /= 1024; i++; }
    return n.toFixed(1) + u[i];
  },
};
