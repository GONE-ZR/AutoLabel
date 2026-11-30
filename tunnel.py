# -*- coding: utf-8 -*-
"""Cloudflare quick tunnel 管理：
启动时下载 cloudflared(windows-amd64) → 运行 quick tunnel → 从 stderr 解析公网地址；
崩溃自动重启（最多 5 次，指数退避）；进程退出时清理子进程。
注意：quick tunnel 每次启动地址会变；固定地址请参考 README 配置命名隧道。"""
import contextlib
import hashlib
import logging
import os
import re
import subprocess
import threading
import time
from urllib.parse import urlparse

import requests as rq

import iojson
from utils import DEFAULT_PORT, validate_outbound_url

log = logging.getLogger("autolabel.tunnel")

# 固定到具体版本并校验 SHA256：cloudflared 是会被直接执行的二进制，
# "latest" 地址每次下载内容都可能变化，等于把执行权限交给下载链路。
# 升级步骤：改 CLOUDFLARED_VERSION，重新核对官方发布资产摘要后同步 CLOUDFLARED_SHA256。
CLOUDFLARED_HOST = "github.com"
CLOUDFLARED_VERSION = "2026.10.3"
CLOUDFLARED_URL = ("https://github.com/cloudflare/cloudflared/releases/download/"
                   f"{CLOUDFLARED_VERSION}/cloudflared-windows-amd64.exe")
CLOUDFLARED_SHA256 = os.environ.get(
    "AUTOLABEL_CLOUDFLARED_SHA256",
    "76b2805253d0d6ffacb092a7acfbee99e7af6917835c0c5410e23f3ef5052da2",
).strip().lower()
MAX_RESTARTS = 5
URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")

_state = {"url": "", "status": "stopped", "error": "", "proc": None,
          "restarts": 0, "thread": None}


def cloudflared_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "cloudflared.exe")


def _fetch(url: str) -> bytes:
    """下载指定 URL 到内存。下载源仅允许 github.com 官方发布地址，且通过外发 URL 安全校验。"""
    if urlparse(url).hostname != CLOUDFLARED_HOST or urlparse(url).scheme != "https":
        raise RuntimeError("下载地址校验失败，仅允许 github.com 官方发布地址")
    ok, why = validate_outbound_url(url)
    if not ok:
        raise RuntimeError(f"下载地址被安全策略拒绝：{why}")
    import io as _io
    buf = _io.BytesIO()
    resp = rq.get(url, stream=True, timeout=60)
    resp.raise_for_status()
    for chunk in resp.iter_content(chunk_size=1 << 20):
        if chunk:
            buf.write(chunk)
    return buf.getvalue()


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download_cloudflared() -> bool:
    """下载 cloudflared 二进制（失败返回 False，不阻塞本地服务启动）。"""
    dest = cloudflared_path()
    if os.path.exists(dest) and os.path.getsize(dest) > 1_000_000:
        if not CLOUDFLARED_SHA256 or _sha256_file(dest) == CLOUDFLARED_SHA256:
            return True
        log.warning("本机 cloudflared.exe 摘要与内置清单不符，重新下载校验")
    try:
        log.info("正在从 github.com 下载 cloudflared %s ...", CLOUDFLARED_VERSION)
        data = _fetch(CLOUDFLARED_URL)
        if len(data) < 1_000_000:
            raise RuntimeError(f"下载内容异常（{len(data)} 字节）")
        if CLOUDFLARED_SHA256:
            got = hashlib.sha256(data).hexdigest()
            if got != CLOUDFLARED_SHA256:
                raise RuntimeError(
                    f"SHA256 校验失败（期望 {CLOUDFLARED_SHA256[:12]}…，实际 {got[:12]}…）")
        else:
            log.warning("未配置 cloudflared 摘要，跳过校验（不推荐）")
        iojson.write_bytes(dest, data)
        log.info("cloudflared 下载完成")
        return True
    except Exception as e:
        log.warning("cloudflared 下载失败：%s（公网访问不可用，本地功能不受影响）", e)
        return False


def stop() -> None:
    _state["status"] = "stopped"
    proc = _state.get("proc")
    if proc and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            with contextlib.suppress(Exception):
                proc.kill()
    _state["proc"] = None
    _state["url"] = ""


def _origin_ready(port: int, timeout: float = 30.0) -> bool:
    """回源自检：确认服务真的监听在隧道回源端口上。

    cloudflared 拿到公网地址后即返回，但 waitress 可能尚未就绪；这里轮询本地
    /api/health 最多 timeout 秒，避免「隧道起来了，但其实连到了错误端口/其它应用」
    这类静默失败——端口默认值不一致时能在启动后 30 秒内暴露出来。

    必须绕过系统代理（与 launcher 的 BUG-09 同因）：机器上开着 Clash 一类工具且
    NO_PROXY 未含 127.0.0.1 时，urlopen 会把回环请求也送进代理并拿到 502，
    于是隧道明明正常却被误报「回源无响应」。
    """
    import json as _json
    import urllib.request as _ur
    opener = _ur.build_opener(_ur.ProxyHandler({}))
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=1.5) as r:
                if _json.loads(r.read().decode("utf-8")).get("ok"):
                    return True
        except Exception:
            time.sleep(0.5)
    return False


def _drain_stderr(pipe) -> None:
    """持续读空 stderr 管道直到进程退出（P1-6）。

    cloudflared 运行期会不停往 stderr 打日志（连接、重连、请求错误），Windows 管道
    缓冲区约 64 KB：读到 URL 后如果不再读，写满后 cloudflared 会阻塞在写日志上，
    隧道表现为「突然不通，但进程还在」。单独线程排空即可。"""
    with contextlib.suppress(Exception):
        for _ in iter(pipe.readline, b""):
            pass


# 注意（2026-11-10 实测回归后撤销的改动）：
# 曾在这里于隧道建立时把 AUTOLABEL_TRUST_LOOPBACK 设成 0，想让「隧道一开、本机也
# 要求登录」作为 P0-3 的纵深防御。实机启动后立刻暴露两个问题：
#   1) 桌面用户双击应用、在**自己机器**上也被要求登录（设了密码就会自动起隧道，
#      等于永远要登录）；
#   2) 隧道的回源自检 _origin_ready() 用的是无会话的 /api/health，被 401 打回，
#      日志误报「隧道已建立但回源无响应」。
# 而且对本项目真正用到的 cloudflared 隧道它毫无收益：cloudflared 必带 CF 头，
# is_loopback_request 本来就判成远端。只有 frp/socat/SSH -L 这类「自己把 127.0.0.1
# 捅到公网」的部署才需要，那种情况应当由部署者**显式**设环境变量：
#     set AUTOLABEL_TRUST_LOOPBACK=0
# 见 docs/ 与《上线指南》§5.3 方案 C。


def _run_loop():
    backoff = 2
    port = int(os.environ.get("AUTOLABEL_PORT", str(DEFAULT_PORT)) or DEFAULT_PORT)
    while _state["status"] != "stopped" and _state["restarts"] < MAX_RESTARTS:
        try:
            proc = subprocess.Popen(
                [cloudflared_path(), "tunnel", "--url", f"http://127.0.0.1:{port}",
                 "--no-autoupdate"],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                # 无控制台启动（pythonw 场景下 cloudflared 否则会自带弹出终端窗口）
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
        except OSError as e:
            _state["status"] = "error"
            _state["error"] = f"cloudflared 启动失败：{e}"
            return
        _state["proc"] = proc
        url = ""
        deadline = time.time() + 30
        while time.time() < deadline and proc.poll() is None:
            line = proc.stderr.readline().decode("utf-8", "ignore")
            if not line:
                time.sleep(0.2)
                continue
            m = URL_RE.search(line)
            if m:
                url = m.group(0)
                break
        if url:
            _state["url"] = url
            _state["status"] = "running"
            _state["error"] = ""
            _state["restarts"] = 0
            backoff = 2
            log.info("公网地址：%s", url)
            if not _origin_ready(port):
                log.error("隧道已建立，但回源 http://127.0.0.1:%d/api/health 无响应。"
                          "请确认 AUTOLABEL_PORT 与监听端口一致（默认 %d）。", port, DEFAULT_PORT)
                _state["error"] = f"回源端口 {port} 无响应，公网地址可能指向了错误的应用"
            threading.Thread(target=_drain_stderr, args=(proc.stderr,),
                             daemon=True, name="al-tunnel-drain").start()
            proc.wait()  # 阻塞直至 cloudflared 退出
        else:
            # 30 秒没解析到 URL：必须先把旧进程收掉，否则下一轮会再拉起一个，
            # 多个 cloudflared 同时挂着，_state 只记录最后一个，无法清理。
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                with contextlib.suppress(Exception):
                    proc.kill()
            with contextlib.suppress(Exception):
                proc.stderr.close()
        _state["proc"] = None
        # cloudflared 退出 → 判断是否需要重启
        _state["url"] = ""
        if _state["status"] == "stopped":
            return
        _state["restarts"] += 1
        _state["status"] = "restarting"
        log.warning("cloudflared 退出，第 %d 次重启（%ds 后）", _state["restarts"], backoff)
        time.sleep(backoff)
        backoff = min(backoff * 2, 60)
    if _state["restarts"] >= MAX_RESTARTS:
        _state["status"] = "error"
        _state["error"] = "cloudflared 连续崩溃超过 5 次，已放弃重启；本地服务不受影响"


def start() -> None:
    """启动隧道（仅在密码已设置的条件下调用，避免无认证暴露公网）。"""
    if _state.get("thread") and _state["thread"].is_alive():
        return
    if not download_cloudflared():
        _state["status"] = "error"
        _state["error"] = "cloudflared 下载失败（可能断网），公网访问暂不可用"
        return
    _state["status"] = "starting"
    _state["restarts"] = 0
    t = threading.Thread(target=_run_loop, daemon=True, name="al-tunnel")
    _state["thread"] = t
    t.start()


def status() -> dict:
    return {"url": _state["url"], "status": _state["status"], "error": _state["error"],
            "restarts": _state["restarts"]}
