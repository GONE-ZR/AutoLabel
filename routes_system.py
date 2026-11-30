# -*- coding: utf-8 -*-
"""系统路由：任务查询 / 设置 / 权重清单 / 隧道 / 审计 / 忘记密码找回（由 app.py 拆出，路由行为不变）。"""
import contextlib
import io
import logging
import os
import time

from werkzeug.security import generate_password_hash

from flask import Blueprint, jsonify, request, send_file

import auth
import datalocation
import inference
import iotext
import tasks
import tunnel
import utils
from utils import (WEIGHTS_ROOT, api_error, fmt_size)

from appcommon import (AUDIT_PATH, TINY_JPEG_B64, audit,
                       current_settings, effective_weights_dir, validate_weight_path)

log = logging.getLogger("autolabel")


bp = Blueprint("system", __name__)


# ---------- 忘记密码找回（手机号） ----------

@bp.route("/api/settings/recovery", methods=["PUT"])
def api_recovery_bind():
    data = request.get_json(silent=True) or {}
    try:
        backup_code = auth.bind_phone(str(data.get("phone", "")))
    except ValueError as e:
        return api_error("bad_phone", str(e), 400)
    audit("recovery_bind", f"phone={data.get('phone', '')[:3]}****")
    return jsonify({"ok": True, "backup_code": backup_code,
                    "hint": "备份恢复码仅本次显示，请立即保存。用于未配置短信服务时找回密码"})


@bp.route("/api/settings/recovery", methods=["DELETE"])
def api_recovery_unbind():
    auth.unbind_phone()
    audit("recovery_unbind")
    return jsonify({"ok": True})


@bp.route("/api/forgot/send", methods=["POST"])
def api_forgot_send():
    """发送短信验证码。免登录；统一文案防手机号探测。"""
    data = request.get_json(silent=True) or {}
    phone = str(data.get("phone", ""))
    ip = auth.client_ip()
    ok, msg = auth.check_send_allowed(phone, ip)
    if not ok:
        return api_error("send_blocked", msg, 429 if "频繁" in msg else 400)
    import sms as smsmod
    code = smsmod.generate_code()
    sms_cfg = current_settings().get("sms", {})
    sent, send_msg = smsmod.send_code(sms_cfg, phone, code)
    audit("forgot_send", f"ok={sent} phone={phone[:3]}****")
    if not sent:
        return api_error("sms_failed", send_msg, 400,
                         "可在找回对话框中改用「备份恢复码」方式")
    auth.record_sms_send(ip)   # 实际发出才计数（审计 🟡4 的 IP 级限额）
    auth.store_code(phone, code)
    return jsonify({"ok": True, "hint": "验证码已发送，10 分钟内有效"})


@bp.route("/api/forgot/reset", methods=["POST"])
def api_forgot_reset():
    """短信验证码重置密码。"""
    data = request.get_json(silent=True) or {}
    phone = str(data.get("phone", ""))
    # IP 级核验限频（审计 🟡5）：与备份码路径的 check_login_allowed 对齐，
    # 堵住"每分钟换新码 → 每码 5 次尝试"变相爆破的口子
    ok, msg = auth.check_verify_allowed(auth.client_ip())
    if not ok:
        return api_error("rate_limited", msg, 429)
    ok, msg = auth.verify_code(phone, str(data.get("code", "")))
    if not ok:
        return api_error("bad_code", msg, 400)
    return _do_password_reset(phone, str(data.get("new_password", "")))


@bp.route("/api/forgot/reset-backup", methods=["POST"])
def api_forgot_reset_backup():
    """备份恢复码重置密码（离线可用，不依赖短信服务）。"""
    data = request.get_json(silent=True) or {}
    phone = str(data.get("phone", ""))
    if phone != auth.get_recovery().get("phone"):
        # 统一文案，不泄露绑定状态
        return api_error("bad_request", "手机号或恢复码不正确", 400)
    # 恢复码尝试限频（复用登录失败限流，按 IP 计）
    ip = auth.client_ip()
    ok, msg = auth.check_login_allowed(ip)
    if not ok:
        return api_error("rate_limited", msg, 429)
    if not auth.verify_backup_code(str(data.get("backup_code", ""))):
        auth.register_fail(ip)
        return api_error("bad_code", "手机号或恢复码不正确", 400)
    auth.register_success(ip)
    return _do_password_reset(phone, str(data.get("new_password", "")))


def _do_password_reset(phone: str, new_password: str):
    ok, msg = auth.check_password_policy(new_password)
    if not ok:
        return api_error("weak_password", msg, 400)
    s = auth.load_settings()
    s["password_hash"] = generate_password_hash(new_password)
    auth.save_settings(s)
    auth.bump_auth_epoch()      # 让所有旧会话（含其他浏览器/被盗 Cookie）立即失效
    auth.invalidate_backup_code()  # 旧恢复码作废，需重新绑定生成
    with auth._code_lock:
        auth._pending_codes.pop(phone, None)
    auth._fail_records.pop(auth.client_ip(), None)
    audit("password_reset_by_phone", f"phone={phone[:3]}****")
    return jsonify({"ok": True, "hint": "密码已重置，请使用新密码登录。原备份恢复码已作废"})


@bp.route("/api/tasks/<tid>")
def api_task(tid):
    t = tasks.manager.get(tid)
    if not t:
        return api_error("not_found", "任务不存在或已过期", 404)
    return jsonify(t.to_dict())


@bp.route("/api/tasks/<tid>/cancel", methods=["POST"])
def api_task_cancel(tid):
    t = tasks.manager.get(tid)
    if not t:
        return api_error("not_found", "任务不存在或已过期", 404)
    ok = tasks.manager.cancel(tid)
    audit("task_cancel", f"{tid} {t.kind}")
    return jsonify({"ok": ok, "status": t.status,
                    "hint": "" if ok else "任务已结束，无法取消"})


@bp.route("/api/settings")
def api_settings():
    s = current_settings()
    api = dict(s.get("api", {}))
    key = auth.resolve_api_key()
    if os.environ.get(auth.ENV_API_KEY_VAR):
        api["api_key"] = "已通过环境变量配置（未落盘）"
        api["api_key_source"] = "env"
    else:
        api["api_key"] = (key[:3] + "****" + key[-4:]) if len(key) > 8 else ("****" if key else "")
        api["api_key_source"] = "settings"
    rec = s.get("recovery", {}) or {}
    sms_cfg = s.get("sms", {}) or {}
    recovery = {
        "phone": (rec.get("phone", "")[:3] + "****" + rec.get("phone", "")[-4:]) if rec.get("phone") else "",
        "has_backup_code": bool(rec.get("backup_code_hash")),
        "bound_at": rec.get("bound_at"),
    }
    sms_out = {
        "configured": bool(sms_cfg.get("access_key_id") and sms_cfg.get("access_key_secret")
                           and sms_cfg.get("sign_name") and sms_cfg.get("template_code")),
        "sign_name": sms_cfg.get("sign_name", ""),
        "template_code": sms_cfg.get("template_code", ""),
        "access_key_id_masked": (sms_cfg.get("access_key_id", "")[:4] + "****") if sms_cfg.get("access_key_id") else "",
    }
    return jsonify({"api": api, "weights_dir": s.get("weights_dir", WEIGHTS_ROOT),
                    "recovery": recovery, "sms": sms_out})


@bp.route("/api/settings/api-test", methods=["POST"])
def api_settings_api_test():
    """测试 VL API 是否连得通、这个模型是否真的能看图（只发一张 16×16 白图）。"""
    s = current_settings()
    api = s.get("api", {}) or {}
    body = request.get_json(silent=True) or {}
    base = str(body.get("base_url") or api.get("base_url") or "").strip().rstrip("/")
    model = str(body.get("model") or api.get("model") or "").strip()
    key = str(body.get("api_key") or auth.resolve_api_key() or "").strip()
    if not (base and model and key):
        return jsonify({"ok": False, "code": "need_model",
                        "message": "还差配置：Base URL、模型、API Key 三项都要有（Key 保存过一次后可以不重填）"})
    if not base.endswith("/chat/completions"):
        base = base + "/chat/completions"
    ok, why = utils.validate_outbound_url(base)
    if not ok:
        return jsonify({"ok": False, "code": "bad_url", "message": "接口地址被拒绝：" + why})

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": "这是一张测试图。如果你能看到图片，只回复 OK；看不到图片就回复 NO_IMAGE。"},
            {"type": "image_url",
             "image_url": {"url": "data:image/jpeg;base64," + TINY_JPEG_B64}},
        ]}],
        "max_tokens": 16,
        "temperature": 0,
    }
    import requests as rq
    t0 = time.time()
    try:
        resp = rq.post(base, json=payload,
                       headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                       timeout=25)
    except rq.Timeout:
        return jsonify({"ok": False, "code": "timeout", "message": "接口 25 秒没有响应，检查网络或换节点"})
    except rq.ConnectionError as e:
        return jsonify({"ok": False, "code": "conn", "message": f"连不上这个地址：{str(e)[:120]}"})
    except Exception as e:  # noqa: BLE001
        return jsonify({"ok": False, "code": "err", "message": f"请求失败：{str(e)[:120]}"})
    latency = int((time.time() - t0) * 1000)

    if resp.status_code == 401:
        return jsonify({"ok": False, "code": "auth", "message": "API Key 无效或已过期（401）"})
    if resp.status_code == 402:
        return jsonify({"ok": False, "code": "quota", "message": "额度不足（402），需要充值"})
    if resp.status_code == 429:
        return jsonify({"ok": False, "code": "rate", "message": "请求过于频繁（429），稍后再试"})
    if resp.status_code != 200:
        hint = ""
        if resp.status_code in (400, 404, 422):
            hint = "常见原因：模型不支持图片输入（纯文本模型）、模型名写错、或接口不是 OpenAI 兼容格式"
        return jsonify({"ok": False, "code": "http",
                        "message": f"接口返回 {resp.status_code}：{resp.text[:200]}。{hint}"})
    try:
        data = resp.json()
        reply = data["choices"][0]["message"]["content"]
    except Exception:  # noqa: BLE001
        return jsonify({"ok": False, "code": "shape", "message": "返回结构不像是 OpenAI 兼容格式"})
    text = str(reply).strip()[:60]
    if "NO_IMAGE" in text.upper():
        return jsonify({"ok": False, "code": "no_vision",
                        "message": f"连上了，但这个模型看不了图（回复：{text}）。换一个视觉模型再试。"})
    audit("api_test", f"{model} {latency}ms")
    return jsonify({"ok": True, "latency_ms": latency, "reply": text,
                    "message": f"连接成功（{latency} ms）：{model} 回复「{text or 'OK'}」"})


@bp.route("/api/settings", methods=["PUT"])
def api_settings_put():
    data = request.get_json(silent=True) or {}
    s = current_settings()
    if "api" in data:
        api = data["api"]
        cur = s.setdefault("api", {})
        cur["base_url"] = str(api.get("base_url", cur.get("base_url", ""))).strip()[:300]
        cur["model"] = str(api.get("model", cur.get("model", ""))).strip()[:100]
        if api.get("api_key"):  # 空值表示保持不变；明文仅存后端
            cur["api_key"] = str(api["api_key"]).strip()[:200]
        if "prompt_templates" in api:
            cur["prompt_templates"] = api["prompt_templates"][:20]
    wd_changed = False
    if "weights_dir" in data:
        new_wd = str(data["weights_dir"]).strip()[:300]
        wd_changed = new_wd != s.get("weights_dir", "")
        s["weights_dir"] = new_wd
    if "sms" in data and isinstance(data["sms"], dict):
        sms_in = data["sms"]
        sms_cfg = s.setdefault("sms", {})
        # 明文凭证仅存后端；空值表示不修改
        if sms_in.get("access_key_id"):
            sms_cfg["access_key_id"] = str(sms_in["access_key_id"]).strip()[:64]
        if sms_in.get("access_key_secret"):
            sms_cfg["access_key_secret"] = str(sms_in["access_key_secret"]).strip()[:128]
        sms_cfg["sign_name"] = str(sms_in.get("sign_name", sms_cfg.get("sign_name", ""))).strip()[:64]
        sms_cfg["template_code"] = str(sms_in.get("template_code", sms_cfg.get("template_code", ""))).strip()[:64]
    auth.save_settings(s)
    if wd_changed:
        # 权重目录变了：旧目录的模型仍占显存/内存，主动卸载，下次推理按新目录重载
        try:
            import inference
            inference.release_models()
        except Exception:
            log.debug("释放旧模型失败，下次推理将重新加载", exc_info=True)
    audit("settings_update")
    return jsonify({"ok": True})


@bp.route("/api/weights")
def api_weights():
    # effective_weights_dir：weights_dir 设置悬空（换机/迁移后旧路径不存在）时回落内置
    # weights/，否则模型列表会全空（打包安装/数据迁移后的典型翻车点）
    wd = effective_weights_dir()
    out = []
    if os.path.isdir(wd):
        for fn in sorted(os.listdir(wd)):
            if fn.lower().endswith(".pt"):
                low = fn.lower()
                if low.startswith("vit-b-32"):
                    kind = "clip"        # 开放词表文本编码器，不能当 YOLO 权重用
                elif low.startswith("yoloe"):
                    kind = "yoloe"       # YOLOE：开放词表 + 自带实例分割掩码
                elif "world" in low:
                    kind = "world"
                elif low.startswith("fastsam") or low.startswith("sam2"):
                    kind = "sam"
                elif "-seg" in low:
                    kind = "seg"
                else:
                    kind = "yolo"
                with contextlib.suppress(OSError):
                    out.append({"name": fn, "path": os.path.join(wd, fn),
                                "size": fmt_size(os.path.getsize(os.path.join(wd, fn))),
                                "kind": kind})
    return jsonify({"weights": out, "weights_dir": wd})


@bp.route("/api/weights/names")
def api_weights_names():
    path = request.args.get("path", "")
    # 审计 🔵20：torch 反序列化 = 对该文件执行任意代码的能力。统一走
    # validate_weight_path，避免跨盘路径让 under_root 抛 ValueError 变成 500。
    ok, why = validate_weight_path(path)
    if not ok:
        return api_error("bad_path", why, 400)
    try:
        return jsonify({"names": inference.yolo_names(path)})
    except RuntimeError as e:
        return api_error("yolo_unavailable", str(e), 400)


@bp.route("/api/weights/browse", methods=["POST"])
def api_weights_browse():
    """桌面端：弹系统文件选择框选 .pt 权重。阻塞等待用户选择（最长 180 秒）。

    仅允许本机操作；这里只负责把路径拿回前端填进输入框，
    该路径能否被读取仍由 /api/weights/names 的 weights/ 与数据目录校验把关。
    """
    if not auth.is_loopback_request():
        return api_error("local_only", "权重文件选择框仅允许在本机操作", 403)
    wd = os.path.abspath(effective_weights_dir())
    path = datalocation.browse_file(initial=wd)
    if not path:
        return jsonify({"ok": False, "path": "",
                        "hint": "未选择文件（或当前环境不支持系统对话框）"})
    if not (os.path.isfile(path) and path.lower().endswith(".pt")):
        return jsonify({"ok": False, "path": path,
                        "hint": "所选的不是 .pt 文件，请选择 .pt 权重文件"})
    return jsonify({"ok": True, "path": path})


@bp.route("/api/tunnel")
def api_tunnel():
    st = tunnel.status()
    st["enabled"] = os.environ.get("AUTOLABEL_NO_TUNNEL") != "1"
    return jsonify(st)


@bp.route("/api/tunnel/qr")
def api_tunnel_qr():
    import qrcode
    url = tunnel.status().get("url", "")
    if not url:
        return api_error("no_tunnel", "隧道未就绪", 503, "请稍候或查看启动日志")
    buf = io.BytesIO()
    qrcode.make(url, box_size=8, border=2).save(buf, "PNG")
    buf.seek(0)
    return send_file(buf, mimetype="image/png", max_age=30)


@bp.route("/api/audit")
def api_audit():
    lines = []
    if os.path.exists(AUDIT_PATH):
        try:
            lines = iotext.tail_lines(AUDIT_PATH, 100)
        except OSError:
            lines = []
    return jsonify({"lines": [l.strip() for l in lines]})

# ---------- 页面内文件夹选择器（不依赖系统对话框） ----------

_SKIP_DIRS = {"$recycle.bin", "system volume information", "recovery",
              "config.msi", "perflogs", "windows.old"}


@bp.route("/api/fs/list")
def api_fs_list():
    """列出某个目录下的子文件夹（给「浏览…」用）。仅本机可用，防止公网借道翻盘。

    path 为空 → 返回所有盘符；path 给了 → 返回该目录的子目录 + 上级路径。"""
    if not auth.is_loopback_request():
        return api_error("local_only", "文件夹浏览仅允许在本机操作", 403)
    # 常用位置：选择器里一键直达，省得从盘符一层层点进桌面
    home = os.path.expanduser("~")
    places = [{"name": n, "path": p} for n, p in
              (("桌面", os.path.join(home, "Desktop")),
               ("文档", os.path.join(home, "Documents")),
               ("下载", os.path.join(home, "Downloads")),
               ("图片", os.path.join(home, "Pictures")))
              if os.path.isdir(p)]
    raw = str(request.args.get("path") or "").strip()
    if not raw:
        drives = utils.list_drives()
        return jsonify({"path": "", "parent": "", "dirs": [], "drives": drives,
                        "places": places, "writable": False})

    path = os.path.abspath(os.path.expanduser(raw))
    if ".." in raw.replace("\\", "/").split("/"):
        return api_error("bad_path", "路径不能包含 ..", 400)
    if not os.path.isdir(path):
        return api_error("not_found", "目录不存在：%s" % path, 404)

    dirs = []
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    if not e.is_dir():
                        continue
                except OSError:
                    continue
                name = e.name
                if name.startswith(".") or name.lower() in _SKIP_DIRS:
                    continue
                dirs.append({"name": name, "path": e.path})
    except PermissionError:
        return api_error("denied", "没有权限读取这个目录：%s" % path, 403)
    except OSError as e:
        return api_error("io", "读取目录失败：%s" % e, 400)

    dirs.sort(key=lambda d: d["name"].lower())
    parent = os.path.dirname(path.rstrip("\\/")) or path
    if parent == path:
        parent = ""
    return jsonify({"path": path, "parent": parent, "dirs": dirs,
                    "drives": utils.list_drives(), "places": places,
                    "writable": os.access(path, os.W_OK)})


@bp.route("/api/fs/mkdir", methods=["POST"])
def api_fs_mkdir():
    """在当前目录下新建一个子文件夹（给选择器的「新建文件夹」用）。仅本机可用。"""
    if not auth.is_loopback_request():
        return api_error("local_only", "新建文件夹仅允许在本机操作", 403)
    data = request.get_json(silent=True) or {}
    parent = str(data.get("parent") or "").strip()
    name = str(data.get("name") or "").strip()
    if not parent or not name:
        return api_error("bad_param", "需要 parent（当前目录）与 name（新文件夹名）", 400)
    if ".." in parent.replace("\\", "/").split("/") or ".." in name.replace("\\", "/").split("/"):
        return api_error("bad_path", "名称不能包含 ..", 400)
    if any(c in name for c in '\\/:*?"<>|'):
        return api_error("bad_name", '文件夹名不能包含 \\ / : * ? " < > |', 400)
    parent = os.path.abspath(os.path.expanduser(parent))
    if not os.path.isdir(parent):
        return api_error("not_found", "上级目录不存在：%s" % parent, 404)
    target = os.path.join(parent, name)
    if os.path.exists(target):
        return api_error("exists", "同名文件夹已存在：%s" % target, 400)
    try:
        os.makedirs(target)
    except OSError as e:
        return api_error("io", "创建文件夹失败：%s" % e, 400)
    return jsonify({"ok": True, "path": target})
