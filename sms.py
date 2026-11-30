# -*- coding: utf-8 -*-
"""阿里云短信发送（SendSms，RPC V1 签名）。无 SDK 依赖，仅 requests。
凭证缺失/发送失败均返回 (False, 中文原因)。验证码格式由调用方生成。"""
import base64
import hashlib
import hmac
import json
import re
import secrets
import urllib.parse
import uuid

import requests as rq

from utils import validate_outbound_url

ENDPOINT = "https://dysmsapi.aliyuncs.com"
API_VERSION = "2017-05-25"

PHONE_RE = re.compile(r"^1[3-9]\d{9}$")


def mask_phone(phone: str) -> str:
    if not phone or len(phone) != 11:
        return ""
    return phone[:3] + "****" + phone[-4:]


def _percent_encode(s: str) -> str:
    return urllib.parse.quote(str(s), safe="-_.~")


def _sign(params: dict, access_key_secret: str) -> str:
    query = "&".join(
        f"{_percent_encode(k)}={_percent_encode(params[k])}"
        for k in sorted(params))
    string_to_sign = "POST&%2F&" + _percent_encode(query)
    digest = hmac.new((access_key_secret + "&").encode("utf-8"),
                      string_to_sign.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def send_code(sms_cfg: dict, phone: str, code: str) -> tuple:
    """发送验证码短信。返回 (ok, message)。失败原因全中文。"""
    ak_id = (sms_cfg.get("access_key_id") or "").strip()
    ak_secret = (sms_cfg.get("access_key_secret") or "").strip()
    sign_name = (sms_cfg.get("sign_name") or "").strip()
    template_code = (sms_cfg.get("template_code") or "").strip()
    if not (ak_id and ak_secret and sign_name and template_code):
        return False, "短信服务未配置完整（需要 AccessKey、签名与模板），请使用备份恢复码找回"
    if not PHONE_RE.match(phone or ""):
        return False, "手机号格式不正确"
    params = {
        "AccessKeyId": ak_id,
        "Action": "SendSms",
        "Format": "JSON",
        "PhoneNumbers": phone,
        "RegionId": "cn-hangzhou",
        "SignName": sign_name,
        "SignatureMethod": "HMAC-SHA1",
        "SignatureNonce": uuid.uuid4().hex,
        "SignatureVersion": "1.0",
        "TemplateCode": template_code,
        "TemplateParam": json.dumps({"code": code}, ensure_ascii=False),
        "Timestamp": time_utc_iso(),
        "Version": API_VERSION,
    }
    params["Signature"] = _sign(params, ak_secret)
    ok, why = validate_outbound_url(ENDPOINT)
    if not ok:
        return False, f"短信接口地址被安全策略拒绝：{why}"
    try:
        resp = rq.post(ENDPOINT, data=params, timeout=15)
    except rq.Timeout:
        return False, "短信接口请求超时，请稍后重试"
    except rq.RequestException as e:
        return False, f"无法连接短信服务：{e.__class__.__name__}"
    if resp.status_code != 200:
        return False, f"短信服务返回异常状态码 {resp.status_code}"
    try:
        body = resp.json()
    except ValueError:
        return False, "短信服务返回非 JSON 结构"
    biz_code = str(body.get("Code", ""))
    if body.get("Code") == "OK":
        return True, "发送成功"
    friendly = {
        "isv.BUSINESS_LIMIT_CONTROL": "发送频率超限，请 1 小时后再试",
        "isv.SMS_SIGNATURE_ILLEGAL": "短信签名不合法，请检查签名名称",
        "isv.SMS_TEMPLATE_ILLEGAL": "短信模板不合法，请检查模板 Code",
        "isv.ACCOUNT_NOT_EXISTS": "阿里云账号不存在，请检查 AccessKey",
        "isv.ACCOUNT_ABNORMAL": "阿里云账号状态异常",
        "isv.RAM_PERMISSION_DENY": "AccessKey 权限不足（需要 AliyunDysmsFullAccess）",
        "isv.MOBILE_NUMBER_ILLEGAL": "手机号格式不正确",
        "isv.TEMPLATE_MISSING_PARAMETERS": "模板变量不匹配（模板需含 ${code}）",
        "isv.AMOUNT_NOT_ENOUGH": "短信套餐余额不足，请充值",
    }
    return False, friendly.get(biz_code, f"短信发送失败（{biz_code or '未知错误'}）")


def time_utc_iso() -> str:
    import datetime
    return datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")


def generate_code() -> str:
    return f"{secrets.randbelow(1000000):06d}"
