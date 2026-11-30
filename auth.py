# -*- coding: utf-8 -*-
"""认证：首启密码引导（仅限回环）、登录限流与会话管理、CSRF。
密码使用 werkzeug pbkdf2 哈希存储于 data/settings.json（不进版本库、不下发前端）。"""
import os
import secrets
import threading
import time

from flask import request, session
from werkzeug.security import check_password_hash, generate_password_hash

import iojson
import fsops
from utils import DATA_ROOT, SETTINGS_PATH, WEIGHTS_ROOT, load_json, new_id

IDLE_TIMEOUT = 3600  # 闲置 60 分钟失效
LOGIN_WINDOW = 60    # 每分钟窗口
LOGIN_MAX_FAIL = 5   # 同 IP 每分钟最多 5 次失败
LOCK_FAILS = 10      # 连错 10 次
LOCK_SECONDS = 300   # 锁定 5 分钟

# 密钥安全：VL API 密钥支持环境变量注入，优先于 settings.json 中的明文存储。
# 通过该变量配置的密钥不落盘，随交接包/源码分发时不会泄露。
ENV_API_KEY_VAR = "AUTOLABEL_API_KEY"

_lock = threading.Lock()
_fail_records = {}  # ip -> {fails: [(ts,)...], locked_until, consecutive, last}
FAIL_RECORDS_MAX = 512   # P1-9：公网扫描器用海量 IP 打 /api/login 时字典会无界增长


def _prune_fail_records(now: float) -> None:
    """登录失败记录防泄漏：1 小时无失败的 IP 直接删；总量超上限按插入序淘汰最旧。
    （同文件 _sms_send_by_ip 早就这么做了，这里补上同一套。）"""
    stale = [ip for ip, r in _fail_records.items()
             if now - max(r["fails"][-1:] or [r.get("last", 0)]) > 3600
             and r.get("locked_until", 0) < now]
    for ip in stale:
        _fail_records.pop(ip, None)
    while len(_fail_records) > FAIL_RECORDS_MAX:
        oldest = next(iter(_fail_records), None)
        if oldest is None:
            break
        _fail_records.pop(oldest, None)


def load_settings() -> dict:
    return load_json(SETTINGS_PATH, {}) or {}


def resolve_api_key() -> str:
    """读取 VL API 密钥：环境变量优先（避免明文落盘、随交接包分发时泄露），
    其次回落到 settings.json 中的 api_key。返回空串表示未配置。"""
    env = (os.environ.get(ENV_API_KEY_VAR) or "").strip()
    if env:
        return env
    return (load_settings().get("api") or {}).get("api_key", "") or ""


def save_settings(s: dict) -> None:
    fsops.makedirs(DATA_ROOT)
    iojson.write_json(SETTINGS_PATH + ".tmp", s)
    last_err = None
    for _ in range(3):   # .tmp 刚写完可能被杀软/索引器瞬时锁住，重试可消除偶发 WinError 5
        try:
            fsops.replace(SETTINGS_PATH + ".tmp", SETTINGS_PATH)
            return
        except PermissionError as e:
            last_err = e
            time.sleep(0.08)
    raise last_err


def client_ip() -> str:
    """隧道场景取 CF-Connecting-IP / X-Forwarded-For，本地直连取 remote_addr。"""
    for h in ("CF-Connecting-IP", "X-Forwarded-For"):
        v = request.headers.get(h, "")
        if v:
            return v.split(",")[0].strip()
    return request.remote_addr or "unknown"


def is_loopback_request() -> bool:
    """是否本机直连。cloudflared 从 127.0.0.1 回源，公网请求的 remote_addr 也是回环地址，
    因此必须同时看代理头：带 CF-Connecting-IP / X-Forwarded-For / X-Forwarded-Proto 的
    一律视为经隧道/代理的远端请求，不享受本机直连的免密与首启设置特权。

    P0-3（纵深防御）：本判断只认「有没有代理头」——用 frp/socat/SSH -L/路由器端口
    映射这类 TCP 层转发捅到公网时没有任何代理头，公网请求会被当成「本机」直接免密。
    因此加显式开关 AUTOLABEL_TRUST_LOOPBACK=0：隧道启动时自动设置（见 tunnel.py），
    手工部署到公网时也应在启动前设好。设 0 后所有请求一律要求登录。"""
    if os.environ.get("AUTOLABEL_TRUST_LOOPBACK", "1").strip() == "0":
        return False
    if (request.headers.get("CF-Connecting-IP") or request.headers.get("X-Forwarded-For")
            or request.headers.get("X-Forwarded-Proto")):
        return False
    ip = request.remote_addr or ""
    return ip in ("127.0.0.1", "::1", "localhost")


def has_password() -> bool:
    return bool(load_settings().get("password_hash"))


def set_password(pwd: str) -> bool:
    """首启引导设置密码：仅在尚未设置且请求来自本机时允许。"""
    if has_password():
        return False
    if not is_loopback_request():
        return False
    ok, msg = check_password_policy(pwd)
    if not ok:
        raise ValueError(msg)
    s = load_settings()
    s["password_hash"] = generate_password_hash(pwd)
    s.setdefault("api", {"base_url": "", "model": "", "api_key": "", "prompt_templates": []})
    # 权重目录与数据目录分开：数据可以搬到 U 盘/其它盘，权重始终留在程序目录 weights/
    s.setdefault("weights_dir", WEIGHTS_ROOT)
    s["auth_epoch"] = secrets.token_hex(8)   # 首次设置密码：同步建立认证纪元
    save_settings(s)
    return True


def check_password_policy(pwd: str):
    if len(pwd) < 8 or not any(c.isdigit() for c in pwd) or not any(c.isalpha() for c in pwd):
        return False, "密码需至少 8 位且同时包含字母与数字"
    return True, ""


def login_rate_state(ip: str) -> dict:
    now = time.time()
    with _lock:
        rec = _fail_records.setdefault(ip, {"fails": [], "locked_until": 0, "consecutive": 0})
        rec["fails"] = [t for t in rec["fails"] if now - t < LOGIN_WINDOW]
        _prune_fail_records(now)
        return dict(rec)


def register_fail(ip: str) -> dict:
    now = time.time()
    with _lock:
        rec = _fail_records.setdefault(ip, {"fails": [], "locked_until": 0, "consecutive": 0})
        rec["fails"].append(now)
        rec["fails"] = [t for t in rec["fails"] if now - t < LOGIN_WINDOW]
        rec["last"] = now
        rec["consecutive"] += 1
        if rec["consecutive"] >= LOCK_FAILS:
            rec["locked_until"] = now + LOCK_SECONDS
            rec["consecutive"] = 0
        # 插入后再剪枝：先剪后插会留下 513 条（上限+新条目）的 off-by-one
        _prune_fail_records(now)
        return dict(rec)


def check_login_allowed(ip: str) -> tuple:
    st = login_rate_state(ip)
    if st["locked_until"] > time.time():
        return False, "尝试次数过多，账号已临时锁定，请 5 分钟后重试"
    recent = len(st["fails"])
    if recent >= LOGIN_MAX_FAIL:
        return False, "失败次数过多，请 1 分钟后重试"
    return True, ""


def register_success(ip: str) -> None:
    with _lock:
        _fail_records.pop(ip, None)


def verify_login(pwd: str) -> bool:
    h = load_settings().get("password_hash", "")
    return bool(h) and check_password_hash(h, pwd)


def _auth_epoch() -> str:
    """认证纪元：密码设置/重置时变化，用于让旧会话立即失效。"""
    return str(load_settings().get("auth_epoch", ""))


def bump_auth_epoch() -> None:
    s = load_settings()
    s["auth_epoch"] = secrets.token_hex(8)
    save_settings(s)


def start_session() -> str:
    session.clear()
    session["sid"] = new_id()
    session["last_active"] = time.time()
    session["auth_epoch"] = _auth_epoch()
    session.permanent = True
    csrf = secrets.token_hex(16)
    session["csrf"] = csrf
    return csrf


def session_alive() -> bool:
    if not session.get("sid"):
        return False
    now = time.time()
    last = session.get("last_active", 0)
    if now - last > IDLE_TIMEOUT:
        session.clear()
        return False
    # 密码被重置后（含短信/恢复码找回），所有旧会话必须失效
    if session.get("auth_epoch") != _auth_epoch():
        session.clear()
        return False
    session["last_active"] = now
    return True


def logout() -> None:
    session.clear()


def csrf_token() -> str:
    if not session.get("csrf"):
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


def csrf_ok() -> bool:
    """状态变更接口校验：X-CSRF-Token 与 Origin/Referer 双重验证。"""
    header = request.headers.get("X-CSRF-Token", "")
    if not header or not secrets.compare_digest(header, session.get("csrf", "")):
        return False
    origin = request.headers.get("Origin") or request.headers.get("Referer", "")
    if origin:
        host = request.headers.get("Host", "")
        ok = False
        for prefix in ("https://", "http://"):
            if origin.startswith(prefix) and origin[len(prefix):].split("/")[0] == host:
                ok = True
                break
        if not ok:
            return False
    return True


# ---------- 忘记密码找回（手机号） ----------

CODE_TTL = 600          # 验证码 10 分钟有效
CODE_MAX_ATTEMPTS = 5   # 每个验证码最多尝试 5 次
SEND_COOLDOWN = 60      # 同一手机号发送冷却 60 秒

_code_lock = threading.Lock()
_pending_codes = {}  # phone -> {"hash", "expires", "attempts", "sent_at"}
SMS_SEND_IP_MAX_PER_HOUR = 5    # 审计 🟡4：每 IP 每小时最多触发 5 条真实短信
SMS_VERIFY_IP_MAX_PER_HOUR = 30 # 审计 🟡5：每 IP 每小时最多 30 次验证码核验
_sms_send_by_ip = {}  # ip -> [发送时间戳, ...]（滑窗 1 小时）
_verify_by_ip = {}    # ip -> [核验时间戳, ...]（滑窗 1 小时）


def get_recovery() -> dict:
    return load_settings().get("recovery", {}) or {}


def bind_phone(phone: str) -> str:
    """绑定手机号并生成一次性备份恢复码（明文仅本次返回）。"""
    from sms import PHONE_RE
    if not PHONE_RE.match(phone or ""):
        raise ValueError("手机号格式不正确（需为 11 位大陆手机号）")
    backup_code = secrets.token_hex(8)  # 16 位十六进制
    s = load_settings()
    s["recovery"] = {
        "phone": phone,
        "backup_code_hash": generate_password_hash(backup_code),
        "bound_at": time.time(),
    }
    save_settings(s)
    with _code_lock:
        _pending_codes.pop(phone, None)
    return backup_code


def unbind_phone() -> None:
    s = load_settings()
    s.pop("recovery", None)
    save_settings(s)


def check_send_allowed(phone: str, ip: str) -> tuple:
    """发送验证码前校验：手机号必须已绑定 + 冷却期 + IP 级限频。

    审计 🟡4：旧实现只限"同一手机号 60 秒一条"，ip 参数收了不用——公网访客可
    持续触发真实短信（≈1440 条/天），费用记机主阿里云账户。加每 IP 小时限额；
    另外统一"未绑定"文案，不再区分「从未绑定/该号未绑定」以防探测。"""
    rec = get_recovery()
    if not rec.get("phone"):
        return False, "该手机号未绑定本系统"
    if phone != rec.get("phone"):
        return False, "该手机号未绑定本系统"   # 统一文案，不泄露绑定状态
    with _code_lock:
        now = time.time()
        hits = [t for t in _sms_send_by_ip.get(ip, []) if now - t < 3600]
        if len(hits) >= SMS_SEND_IP_MAX_PER_HOUR:
            return False, "验证码发送过于频繁，请 1 小时后再试"
        p = _pending_codes.get(phone)
        if p and now - p.get("sent_at", 0) < SEND_COOLDOWN:
            return False, "验证码发送过于频繁，请 1 分钟后再试"
    return True, ""


def record_sms_send(ip: str) -> None:
    """发送成功后记一笔（check_send_allowed 与实际发送之间不再重复计数）。"""
    with _code_lock:
        now = time.time()
        hits = [t for t in _sms_send_by_ip.get(ip, []) if now - t < 3600]
        hits.append(now)
        _sms_send_by_ip[ip] = hits
        # 防无界增长：IP 指纹最多留 512 个
        if len(_sms_send_by_ip) > 512:
            for k in list(_sms_send_by_ip.keys())[: len(_sms_send_by_ip) - 512]:
                _sms_send_by_ip.pop(k, None)


def store_code(phone: str, code: str) -> None:
    with _code_lock:
        _pending_codes[phone] = {
            "hash": generate_password_hash(code),
            "expires": time.time() + CODE_TTL,
            "attempts": 0,
            "sent_at": time.time(),
        }


def check_verify_allowed(ip: str) -> tuple:
    """短信验证码核验的 IP 级限频（审计 🟡5）：每 IP 每小时最多 30 次核验尝试，
    与备份码路径的 check_login_allowed 限频标准对齐，堵住"换码绕过每码 5 次"的口子。"""
    with _code_lock:
        now = time.time()
        hits = [t for t in _verify_by_ip.get(ip, []) if now - t < 3600]
        _verify_by_ip[ip] = hits
        if len(hits) >= SMS_VERIFY_IP_MAX_PER_HOUR:
            return False, "验证尝试过于频繁，请 1 小时后再试"
        hits.append(now)
    return True, ""


def verify_code(phone: str, code: str) -> tuple:
    with _code_lock:
        p = _pending_codes.get(phone)
        if not p:
            return False, "请先获取验证码"
        if time.time() > p["expires"]:
            _pending_codes.pop(phone, None)
            return False, "验证码已过期（10 分钟有效），请重新获取"
        p["attempts"] += 1
        if check_password_hash(p["hash"], code):
            _pending_codes.pop(phone, None)
            return True, ""
        if p["attempts"] >= CODE_MAX_ATTEMPTS:
            _pending_codes.pop(phone, None)
            return False, "验证码错误次数过多，已作废，请重新获取"
        return False, "验证码不正确"


def verify_backup_code(code: str) -> bool:
    h = get_recovery().get("backup_code_hash", "")
    return bool(h) and check_password_hash(h, code or "")


def invalidate_backup_code() -> None:
    """重置密码成功后作废旧恢复码（需重新绑定生成）。"""
    s = load_settings()
    if "recovery" in s:
        s["recovery"]["backup_code_hash"] = ""
        save_settings(s)

