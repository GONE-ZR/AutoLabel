# -*- coding: utf-8 -*-
"""AutoLabel 主应用：Flask + waitress（仅绑定 127.0.0.1，端口默认 5180，禁止 0.0.0.0）。
所有批量推理 / 导入 / 移动 / 导出 / 快照回退均为异步任务（适配 Cloudflare 隧道 100 秒超时）。"""
import contextlib
import gzip

import iojson
import logging
import os
import secrets as pysecrets
import sys
import threading
import time
import webbrowser

from flask import Flask, Response, jsonify, render_template, request
from flask.sessions import SecureCookieSessionInterface
from waitress import serve

import auth
import instancelock
import storage
import tunnel
import utils
from utils import (DATA_ROOT, DEFAULT_PORT, api_error,
                   ensure_dirs, safe_join)
from appcommon import audit, current_settings, tunnel_start_if_ready  # noqa: F401

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024  # 与 Cloudflare 100MB 上限对齐

# 全局收紧 Pillow 的解压炸弹阈值；上传/批次导入另有显式像素检查。
with contextlib.suppress(ImportError):
    from PIL import Image as _PILImage
    _PILImage.MAX_IMAGE_PIXELS = utils.MAX_IMAGE_PIXELS


def _initial_secret_key() -> str:
    """会话签名密钥：环境变量 > settings.json > 随机兜底。

    不允许用公开常量兜底——否则用 waitress-serve / flask run 直接起服务时，
    任何人都能用已知密钥伪造会话绕过登录。随机兜底保证非 main() 启动时密钥也不可预测
    （代价仅是这种非常规启动方式下重启后旧会话失效；正常 start.bat 路径不受影响）。"""
    env = (os.environ.get("AUTOLABEL_SECRET_KEY") or "").strip()
    if env:
        return env
    try:
        stored = auth.load_settings().get("secret_key")
        if stored:
            return stored
    except Exception:
        logging.getLogger("autolabel").debug("读取已保存会话密钥失败，使用随机密钥", exc_info=True)
    return pysecrets.token_hex(32)


app.config["SESSION_COOKIE_NAME"] = "al_session"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["PERMANENT_SESSION_LIFETIME"] = 3600
app.secret_key = _initial_secret_key()  # 兜底也必须是随机的，不能是公开常量


class _TunnelSecureSessionInterface(SecureCookieSessionInterface):
    """P1-8：经隧道（https）访问时会话 Cookie 补 Secure；本地 http 不加。

    旧实现在 before_request 里改 app.config["SESSION_COOKIE_SECURE"]——全局可变状态
    被 16 线程并发读写：隧道线程刚设 True、本地线程又设 False，响应生成 Set-Cookie
    时读到哪个全看运气。改在这里按「当次请求」的特征决定，天然无线程竞态。
    注意必须挂在 save_session 上而不是 after_request：Flask 3 的会话保存发生在
    所有 after_request 之后，在那里改 Set-Cookie 时会话 Cookie 还没写进去。
    信号与原判断一致：cloudflared 回源必带 CF-Connecting-IP + CF-Visitor
    {"scheme":"https"}（客户端伪造不了、waitress 也不剥；X-Forwarded-Proto 会被剥）。"""

    def save_session(self, appobj, session, response):
        super().save_session(appobj, session, response)
        if (request.headers.get("CF-Connecting-IP")
                and '"https"' in request.headers.get("CF-Visitor", "")):
            cookies = response.headers.getlist("Set-Cookie")
            if cookies:
                del response.headers["Set-Cookie"]
                for cv in cookies:
                    if "Secure" not in cv:
                        cv += "; Secure"
                    response.headers.add("Set-Cookie", cv)


app.session_interface = _TunnelSecureSessionInterface()

log = logging.getLogger("autolabel")

# 进程启动时间（用于 /api/health 上报 uptime）
_STARTED_AT = time.time()


# ---------- 请求前后处理 ----------

@app.before_request
def before_req():
    # 经隧道（https）访问时会话 Cookie 需要 Secure 标记；本地 http 不加，否则无法设置 Cookie。
    # P1-8：旧实现在这里改 app.config["SESSION_COOKIE_SECURE"]——这是全局可变状态，
    # waitress 16 线程下隧道线程刚设 True、本地线程又设 False，响应生成 Set-Cookie 时
    # 读到哪个全看运气。已改为在 after_request 里按请求特征补写 Secure（见下方）。
    if request.path.startswith("/api/"):
        parts = request.path.strip("/").split("/")
        key = parts[1] if len(parts) > 1 else ""
        # forgot/* 为找回密码专用免登录接口（自身有验证码/恢复码与限频保护）
        if key not in ("login", "setup", "me", "forgot"):
            if not auth.session_alive():
                if auth.is_loopback_request():
                    auth.start_session()   # 本机免密：127.0.0.1 直接建立会话，无需登录
                else:
                    return api_error("unauthorized", "请先登录", 401,
                                     "会话可能已过期，请重新登录")
            if request.method in ("POST", "PUT", "PATCH", "DELETE"):
                if not auth.csrf_ok():
                    return api_error("csrf_failed", "安全校验失败（CSRF）", 403,
                                     "请刷新页面后重试")
    return None


# 可 gzip 压缩的响应类型（文本类）；图片/二进制/zip 等已压缩格式不在内
_GZIP_MIMES = frozenset({
    "text/html", "text/css", "text/plain", "text/xml",
    "application/javascript", "application/json", "application/xml",
    "image/svg+xml", "application/manifest+json",
})


def _gzip_response(resp):
    """对文本类响应做 gzip 压缩（标准库零依赖，传输体积约降 70%）。

    跳过：304、已压缩、请求不接受 gzip、非文本类型、过小或压缩不缩小的响应。
    静态文件由 send_file 流式返回（direct_passthrough），单独从磁盘读取压缩。
    """
    if resp.status_code == 304 or resp.headers.get("Content-Encoding"):
        return resp
    if "gzip" not in request.headers.get("Accept-Encoding", ""):
        return resp
    ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    if ctype not in _GZIP_MIMES:
        return resp

    # 静态文件（流式响应）：从磁盘读取原始字节再压缩
    if resp.direct_passthrough and request.path.startswith("/static/"):
        fp = safe_join(app.static_folder, request.path[len("/static/"):])
        if not fp or not os.path.isfile(fp):
            return resp
        try:
            with open(fp, "rb") as fh:
                data = fh.read()
        except OSError:
            return resp
        if len(data) < 512:
            return resp
        gz = gzip.compress(data, 6)
        if len(gz) >= len(data):
            return resp
        headers = {k: v for k, v in resp.headers.items()}
        headers["Content-Encoding"] = "gzip"
        headers["Content-Length"] = str(len(gz))
        headers["Vary"] = "Accept-Encoding"
        return Response(gz, status=resp.status_code, headers=headers,
                        content_type=ctype, direct_passthrough=False)

    # 普通内存响应（模板 / JSON / 自建文本路由）
    # 兜底：任何残留的直通响应（如 send_file 的 sw.js）宁可不错压，也不能在 get_data() 上抛 500
    if resp.direct_passthrough:
        return resp
    data = resp.get_data()
    if len(data) < 512:
        return resp
    gz = gzip.compress(data, 6)
    if len(gz) >= len(data):
        return resp
    resp.set_data(gz)
    resp.headers["Content-Encoding"] = "gzip"
    resp.headers["Content-Length"] = str(len(gz))
    resp.headers.setdefault("Vary", "Accept-Encoding")
    return resp


@app.after_request
def after_req(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    # CSP：本应用无第三方脚本、无 eval/内联处理器（防 FOUC 的主题内联脚本已外置为
    # theme-boot.js），script-src 可以收得最严；style-src 需 unsafe-inline（面板/离线页
    # 大量 style 属性）；img-src 需 blob:（导出/预览的 createObjectURL）。
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'")
    # 浏览器特性按需最小化：标注工具用不到这些高权限接口
    resp.headers.setdefault(
        "Permissions-Policy",
        "camera=(), microphone=(), geolocation=(), payment=(), usb=(), interest-cohort=()")
    # HSTS 只在隧道（https）下有意义：本地 http 加了会导致浏览器拒绝明文回环访问。
    # 信号用 CF-Connecting-IP：waitress 会把 X-Forwarded-Proto 剥掉（不可用），
    # 而 cloudflared 必带 CF 头且客户端无法伪造（见 is_loopback_request）
    if request.headers.get("CF-Connecting-IP"):
        resp.headers.setdefault("Strict-Transport-Security", "max-age=15552000; includeSubDomains")
    return _gzip_response(resp)


@app.errorhandler(404)
def not_found(e):
    if request.path.startswith("/api/"):
        return api_error("not_found", "接口不存在", 404)
    # 带返回入口的 404 页（缺失扫描 MS07）：不再用 Flask 默认裸 404。
    # 纯静态 HTML，无内联脚本，兼容最严 CSP。
    return ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>404 · AutoLabel</title>'
            '<style>body{font-family:system-ui,sans-serif;background:#0b1020;color:#e8ecf4;'
            'display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0}'
            '.box{text-align:center;padding:24px}h1{font-size:64px;margin:0 0 8px}'
            'p{color:#9aa7bd;margin:0 0 20px}a{display:inline-block;padding:10px 22px;'
            'border-radius:8px;background:#3b82f6;color:#fff;text-decoration:none;font-size:15px}</style>'
            '</head><body><div class="box"><h1>404</h1>'
            '<p>这个地址不存在，或文件已被移动/删除。</p>'
            '<a href="/">← 回 AutoLabel 首页</a></div></body></html>'), 404


@app.errorhandler(storage.ProjectNotFound)
def project_not_found(e):
    # 统一把「项目不存在/非法 id」映射为 404，避免各路由遗漏 try/except 时落到 500
    return api_error("not_found", str(e), 404)


@app.errorhandler(413)
def too_large(e):
    return api_error("too_large", "请求体超过 100MB 上限", 413,
                     "请减少单次上传图片数量（每次 ≤4 张）后分批上传")


@app.errorhandler(500)
def server_error(e):
    log.exception("服务器内部错误: %s", e)
    if not request.path.startswith("/api/"):
        # 审计 🔵16：页面路由出错时返回裸 JSON 会把用户晾在白屏上；给一个人话页面
        return ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                '<title>出错了 · AutoLabel</title>'
                '<style>body{font-family:system-ui,sans-serif;background:#0b1020;color:#e8ecf4;'
                'display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0}'
                '.box{text-align:center;padding:24px}h1{font-size:48px;margin:0 0 8px}'
                'p{color:#9aa7bd;margin:0 0 20px}a{display:inline-block;padding:10px 22px;'
                'border-radius:8px;background:#3b82f6;color:#fff;text-decoration:none;font-size:15px}</style>'
                '</head><body><div class="box"><h1>500</h1>'
                '<p>服务器内部错误，请稍后重试；详情见 logs/server.log。</p>'
                '<a href="/">← 回 AutoLabel 首页</a></div></body></html>'), 500
    return api_error("internal", "服务器内部错误", 500, "请查看 logs/server.log")


# ---------- 页面 ----------

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/offline.html")
def offline_page():
    return render_template("offline.html")


@app.route("/sw.js")
def service_worker():
    # 必须从根作用域提供，否则 SW 只能控制 /static/ 而无法缓存应用外壳
    # 用内存响应而非 send_file：send_file 是直通响应，会触发 gzip 后处理的 get_data() 崩溃（500）
    with open(os.path.join(app.static_folder, "sw.js"), "rb") as f:
        body = f.read()
    resp = Response(body, mimetype="application/javascript")
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/api/health")
def api_health():
    """健康检查端点。本机直连免密（经隧道/公网仍需登录，见 before_request）。
    供启动脚本与监控探测服务存活状态，避免仅凭 server.json 残留误判。
    不回 data_root 绝对路径（信息泄露面最小化：登录用户也能看到磁盘布局）。"""
    return jsonify({
        "ok": True,
        "pid": os.getpid(),
        "uptime_seconds": int(time.time() - _STARTED_AT),
        "data_source": utils.data_source_label(),
        "versions": _lib_versions(),
    })




# ---------- 蓝图注册（由 app.py 拆出的路由模块） ----------
import routes_ai
import routes_batches
import routes_core
import routes_data
import routes_images
import routes_system

app.register_blueprint(routes_core.bp)
app.register_blueprint(routes_images.bp)
app.register_blueprint(routes_batches.bp)
app.register_blueprint(routes_ai.bp)
app.register_blueprint(routes_data.bp)
app.register_blueprint(routes_system.bp)


# ---------- 启动 ----------


def _warmup_inference() -> None:
    """后台预热推理相关模块，消除「启动后第一次切项目」的长卡顿。

    实测：`from ultralytics import YOLOWorld` 首次约 5~10 秒（依赖检查 + CUDA
    context 初始化），而 /api/models/open-vocab 每次切项目都会调用它。不预热时，
    用户启动程序后第一次切项目要顿约 10 秒；预热后首屏照常秒开，等用户真正点开
    项目时这些模块已经是热的。

    失败只记 debug 日志，不影响任何功能（推理不可用时界面本来就有降级提示）。
    """
    try:
        import inference
        import segmentation
        inference.open_vocab_available()
        segmentation.device_info()
        log.info("推理模块预热完成")
    except Exception:
        log.debug("推理模块预热失败（不影响功能）", exc_info=True)


def _lib_versions() -> dict:
    """关键库版本（P0-1）。打包成 exe 后依赖不可复现，出问题时客服要能一眼查到
    「用户机器上到底跑的是哪套依赖」，否则只能反编译 PYZ。"""
    import importlib.metadata as md
    out = {}
    for name in ("flask", "waitress", "ultralytics", "torch", "numpy",
                 "opencv-python", "pillow", "lxml", "pyotp", "qrcode"):
        try:
            out[name] = md.version(name)
        except Exception:
            out[name] = "未安装"
    return out


def _install_crash_hooks() -> None:
    """未捕获异常落盘（P1-3）。

    线程里抛出的异常默认只打到 stderr——无控制台运行时（pythonw / console=False）
    stderr 是 devnull，于是「后台线程静默死掉」变成玄学问题。这里统一写进日志
    （ERROR 级另有 logs/error.log 单独落一份，带堆栈）。"""
    import threading
    import traceback

    def _write(exc_type, exc, tb) -> None:
        try:
            log.error("未捕获异常", exc_info=(exc_type, exc, tb))
        except Exception:
            with contextlib.suppress(Exception):
                traceback.print_exception(exc_type, exc, tb)

    def _hook(exc_type, exc, tb):
        _write(exc_type, exc, tb)

    def _thread_hook(args):
        if args.exc_type is SystemExit:
            return
        _write(args.exc_type, args.exc_value, args.exc_traceback)

    sys.excepthook = _hook
    with contextlib.suppress(Exception):
        threading.excepthook = _thread_hook


def main():
    ensure_dirs()
    # P1-6：后端也抢一把互斥量——launcher 的锁只保护外壳，直接跑 app.py / exe --server
    # 能并存第二个后端写同一份数据（进程内锁互相看不见，后写的静默覆盖前者）。
    if not instancelock.acquire(DATA_ROOT):
        msg = (f"另一个 AutoLabel 实例正在使用数据目录：{DATA_ROOT}\n"
               "同一份数据不允许两个后端同时写入（会互相覆盖标注）。\n"
               "请先关闭已运行的窗口；如需并行使用，请为另一份数据单独设置 "
               f"环境变量 {utils.ENV_DATA_VAR}。")
        print(msg, flush=True)
        log.error(msg)
        return
    s = current_settings()
    # 会话签名密钥：环境变量优先（避免明文落盘随交接包分发），否则自动生成/复用 settings 中的值
    env_secret = (os.environ.get("AUTOLABEL_SECRET_KEY") or "").strip()
    if env_secret:
        app.secret_key = env_secret
    else:
        if not s.get("secret_key"):
            s["secret_key"] = pysecrets.token_hex(32)
            auth.save_settings(s)
        app.secret_key = s["secret_key"]
    app.config.update(SESSION_COOKIE_SECURE=False)

    # 日志落盘到 DATA_ROOT/logs/（五项增强新增日志位置），同时保留控制台输出
    try:
        from logging.handlers import RotatingFileHandler
        fh = RotatingFileHandler(os.path.join(utils.LOGS_ROOT, "autolabel.log"),
                                 maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
        fh.setFormatter(logging.Formatter(
            "%(asctime)s %(name)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        logging.getLogger().addHandler(fh)
        # P1-3：错误单独落一份 error.log（含堆栈）——排查时不必在大日志里翻上下文
        eh = RotatingFileHandler(os.path.join(utils.LOGS_ROOT, "error.log"),
                                 maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
        eh.setLevel(logging.ERROR)
        eh.setFormatter(logging.Formatter(
            "%(asctime)s %(name)s [%(levelname)s] %(message)s\n%(pathname)s:%(lineno)d",
            "%Y-%m-%d %H:%M:%S"))
        logging.getLogger().addHandler(eh)
    except OSError as e:
        log.warning("日志文件初始化失败（不影响使用）：%s", e)

    _install_crash_hooks()

    # P0-1：版本可追溯。打包产物出问题时，第一行就能确认用户机器上的依赖组合。
    try:
        vers = _lib_versions()
        log.info("依赖版本：%s", " ".join("%s=%s" % kv for kv in vers.items()))
        print("依赖版本：" + "  ".join("%s=%s" % kv for kv in vers.items()), flush=True)
    except Exception as e:
        log.warning("依赖版本采集失败（不影响运行）：%s", e)

    # 启动第一行：数据根目录 + 来源（环境变量 / 指针文件 / 默认），便于一眼确认数据落在哪
    print(f"数据根目录：{DATA_ROOT}（来源：{utils.data_source_label()}）", flush=True)
    log.info("数据根目录：%s（来源：%s）", DATA_ROOT, utils.data_source_label())
    if utils.DATA_ROOT_SOURCE == "env":
        print(f"注意：当前由环境变量 {utils.ENV_DATA_VAR} 指定。取消：setx "
              f"{utils.ENV_DATA_VAR} \"\" 后重开终端", flush=True)

    # P1-1：磁盘上可能存在多份同名数据（切换过位置、或从不同入口启动过）。
    # 有内容却不在用的那份会让人以为「数据丢了 / 改完没生效」，启动即告警。
    utils.log_data_candidates(log)

    # 写 PID 供 stop.bat 使用
    iojson.write_json(os.path.join(DATA_ROOT, "server.json"),
                      {"pid": os.getpid(), "started_at": time.time()})
    # 顺带清掉上次进程崩溃残留的原子写临时文件（server.json.<pid>.<ts>.tmp：
    # write_json 是 tmp+replace 两步，进程中途死掉 tmp 会留下，用户会当成垃圾文件）
    with contextlib.suppress(OSError):
        for fn in os.listdir(DATA_ROOT):
            if fn.startswith("server.json") and fn.endswith(".tmp"):
                os.remove(os.path.join(DATA_ROOT, fn))

    tunnel_start_if_ready()
    # 默认端口改为 5180：5000 已被 DeepSeek 余额监控面板占用，两者不能共存
    port = int(os.environ.get("AUTOLABEL_PORT", str(DEFAULT_PORT)) or DEFAULT_PORT)
    if os.environ.get("AUTOLABEL_NO_BROWSER") != "1":
        threading.Timer(1.2, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()
    log.info("AutoLabel 已启动：http://127.0.0.1:%d（仅本机监听，公网经 Cloudflare 隧道）", port)
    # 后台预热推理模块：不阻塞服务就绪，但能让首次切项目不再等 10 秒
    threading.Thread(target=_warmup_inference, daemon=True, name="warmup").start()
    try:
        serve(app, host="127.0.0.1", port=port, threads=16)   # 8→16：导出+标注并发时 waitress 队列深度告警（K04）
    except OSError as e:
        log.error("端口 %d 被占用（%s）。请关闭占用程序，或设置环境变量 AUTOLABEL_PORT 换端口后重新运行 start.bat",
                  port, e)
        raise
    finally:
        # 退出时清理状态文件，避免残留陈旧 PID 误导健康探测/状态判断
        with contextlib.suppress(OSError):
            sp = os.path.join(DATA_ROOT, "server.json")
            if os.path.exists(sp):
                os.remove(sp)


if __name__ == "__main__":
    # 无控制台运行（pythonw / PyInstaller console=False）时 sys.stdout 与 sys.stderr 可能为
    # None，此时任何 print 都会抛 AttributeError 让进程在启动阶段直接退出且无任何提示。
    # 这里兜底到 os.devnull：print 继续可用（信息同时已经由下方 RotatingFileHandler 落盘），
    # 只是不再进控制台。改动原因见 docs/FOUND_BUGS.md BUG-01。
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8", errors="replace")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="replace")
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        with contextlib.suppress((ValueError, OSError)):
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s",
                        datefmt="%H:%M:%S")
    try:
        main()
    except KeyboardInterrupt:
        tunnel.stop()