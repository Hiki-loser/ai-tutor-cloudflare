import hashlib
import hmac
import json
import re
import secrets
import time
from urllib.parse import urlsplit

from js import AbortSignal, Object, fetch
from pyodide.ffi import to_js
from workers import DurableObject, Response

SESSION_AGE = 30 * 24 * 3600
CODE_AGE = 600
RESEND_INTERVAL = 60
EMAIL_DAILY_LIMIT = 5
SITE_DAILY_LIMIT = 30
DAY = 86_400
BEIJING_OFFSET = 8 * 3600
EMAIL = re.compile(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", re.ASCII)
CODE = re.compile(r"[0-9]{6}", re.ASCII)
RESEND_KEY = re.compile(r"re_[A-Za-z0-9_-]{20,}", re.ASCII)
SESSION_TOKEN = re.compile(r"[a-f0-9]{64}")
JSON_TYPE = "application/json; charset=utf-8"
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; connect-src 'self'; form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'none'; object-src 'none'"
    ),
}


class HttpError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def js_object(value):
    return to_js(value, dict_converter=Object.fromEntries)


def response(body, status=200, content_type=JSON_TYPE, headers=None):
    if content_type == JSON_TYPE:
        body = json.dumps(body, ensure_ascii=False, allow_nan=False)
    return Response(body, status=status, headers={
        **SECURITY_HEADERS, "Content-Type": content_type,
        "Cache-Control": "no-store", **(headers or {}),
    })


async def read_json(request, limit=16_384):
    headers = request.js_object.headers
    if (headers.get("Content-Type") or "").split(";", 1)[0].strip().lower() != "application/json":
        raise HttpError("请发送 JSON 请求", 415)
    declared = headers.get("Content-Length")
    if declared and (not declared.isdigit() or int(declared) > limit):
        raise HttpError("请求过大，请减小输入或附件大小", 413)
    body = request.js_object.body
    if not body:
        raise HttpError("请求内容为空")
    reader = body.getReader()
    raw = bytearray()
    while True:
        part = await reader.read()
        if part.done:
            break
        if len(raw) + part.value.byteLength > limit:
            await reader.cancel()
            raise HttpError("请求过大，请减小输入或附件大小", 413)
        raw.extend(part.value.to_py())
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise HttpError("请求不是有效的 JSON") from exc
    if not isinstance(data, dict):
        raise HttpError("请求内容应为 JSON 对象")
    return data


def cookie_name(secure):
    return "__Host-aitutor" if secure else "aitutor"


def session_cookie(secure, token="", age=0):
    return (f"{cookie_name(secure)}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={age}"
            + ("; Secure" if secure else ""))


def read_token(request, secure):
    pairs = (request.js_object.headers.get("Cookie") or "").split(";")
    name = cookie_name(secure)
    for pair in pairs:
        key, _, value = pair.strip().partition("=")
        if key == name and SESSION_TOKEN.fullmatch(value):
            return value
    return ""


def token_hash(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


async def lookup_session(db, token):
    if not token:
        return None
    row = await db.prepare(
        "SELECT a.id, a.email FROM accounts a JOIN account_sessions s ON s.account_id = a.id "
        "WHERE s.token_hash = ? AND s.expires_at > ?"
    ).bind(token_hash(token), int(time.time())).first()
    return {"id": row.id, "email": row.email} if row else None


async def check_limit(binding, key):
    status = await binding.limit(js_object({"key": key}))
    if not status.success:
        raise HttpError("操作过于频繁，请稍后再试", 429)


def otp_pepper(env):
    pepper = getattr(env, "OTP_PEPPER", None)
    if not pepper or not re.fullmatch(r"[0-9a-fA-F]{64}", pepper):
        raise HttpError("登录服务尚未配置，请联系站点管理员", 503)
    return bytes.fromhex(pepper)


def email_address(value):
    email = value.strip().lower() if isinstance(value, str) else ""
    if not email.isascii() or len(email) > 254 or not EMAIL.fullmatch(email):
        raise HttpError("请输入有效的邮箱地址")
    return email


def otp_digest(pepper, scope, value):
    return hmac.digest(pepper, f"{scope}:{value}".encode("ascii"), "sha256").hex()


async def authenticate(request, env, path, secure):
    ip = request.js_object.headers.get("CF-Connecting-IP") or "local"
    sending = path == "/api/auth/request-code"
    await check_limit(env.AUTH_LIMIT, ("send:" if sending else "verify:") + ip)
    body = await read_json(request)
    email = email_address(body.get("email"))
    pepper = otp_pepper(env)
    key = otp_digest(pepper, "email", email)
    if sending:
        return await request_code(env, email, key, pepper)
    return await verify_code(env.ACCOUNTS, email, key, pepper, body.get("code"), secure)


async def request_code(env, email, email_key, pepper):
    api_key = getattr(env, "RESEND_API_KEY", None)
    sender = getattr(env, "MAIL_FROM", None)
    if not api_key or not RESEND_KEY.fullmatch(api_key) or not sender or not EMAIL.fullmatch(sender):
        raise HttpError("发信服务尚未配置，请联系站点管理员", 503)
    db = env.ACCOUNTS
    now = int(time.time())
    day_start = (now + BEIJING_OFFSET) // DAY * DAY - BEIJING_OFFSET
    delivery_id = secrets.token_hex(16)
    code = f"{secrets.randbelow(1_000_000):06d}"
    code_hash = otp_digest(pepper, "code", f"{email}:{code}")
    # Reserve the cooldown and both daily quotas in one D1 write.
    reservation = await db.prepare(
        """INSERT INTO otp_deliveries (id, email_key, code_hash, created_at, expires_at)
           SELECT ?1, ?2, ?3, ?4, ?5
           WHERE NOT EXISTS (
               SELECT 1 FROM otp_deliveries WHERE email_key = ?2 AND created_at > ?6
           )
             AND (SELECT COUNT(*) FROM otp_deliveries WHERE email_key = ?2 AND created_at >= ?7) < ?8
             AND (SELECT COUNT(*) FROM otp_deliveries WHERE created_at >= ?7) < ?9
           RETURNING id"""
    ).bind(delivery_id, email_key, code_hash, now, now + CODE_AGE, now - RESEND_INTERVAL,
           day_start, EMAIL_DAILY_LIMIT, SITE_DAILY_LIMIT).first()
    if not reservation:
        raise HttpError("请等 60 秒后重试。若今日发信额度已用完，请明天再试", 429)

    try:
        delivery = await fetch("https://api.resend.com/emails", js_object({
            "method": "POST", "redirect": "manual", "signal": AbortSignal.timeout(8000),
            "headers": {
                "Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
                "Idempotency-Key": delivery_id,
            },
            "body": json.dumps({
                "from": f"AI 答疑助手 <{sender}>", "to": [email],
                "subject": "AI 答疑助手登录验证码",
                "text": f"你的登录验证码是 {code}，10 分钟内有效。若你没有发起登录，可忽略这封邮件。",
            }, ensure_ascii=False),
        }))
        if not delivery.ok:
            print(f"Resend rejected login email (HTTP {delivery.status})")
            raise HttpError("验证码暂时无法发送，请稍后重试", 503)
    except Exception as exc:
        await db.prepare("DELETE FROM otp_deliveries WHERE id = ? AND sent = 0").bind(delivery_id).run()
        raise HttpError("验证码暂时无法发送，请稍后重试", 503) from exc

    await db.prepare("UPDATE otp_deliveries SET sent = 1 WHERE id = ?").bind(delivery_id).run()
    return response({"ok": True, "cooldownSeconds": RESEND_INTERVAL})


async def verify_code(db, email, email_key, pepper, code, secure):
    if not isinstance(code, str) or not CODE.fullmatch(code.strip()):
        raise HttpError("请输入六位邮箱验证码")
    now = int(time.time())
    proof = secrets.token_hex(16)
    raw_session = secrets.token_hex(32)
    digest = otp_digest(pepper, "code", f"{email}:{code.strip()}")
    attempt = db.prepare(
        """UPDATE otp_deliveries
           SET attempts = attempts + 1,
               consumed_by = CASE WHEN code_hash = ?1 THEN ?2 ELSE NULL END
           WHERE id = (
               SELECT id FROM otp_deliveries WHERE email_key = ?3
               ORDER BY created_at DESC LIMIT 1
           )
             AND sent = 1 AND expires_at > ?4 AND attempts < 5 AND consumed_by IS NULL"""
    ).bind(digest, proof, email_key, now)
    create_account = db.prepare(
        """INSERT INTO accounts (id, email) SELECT ?1, ?2
           WHERE EXISTS (SELECT 1 FROM otp_deliveries WHERE consumed_by = ?3 AND email_key = ?4)
           ON CONFLICT(email) DO NOTHING"""
    ).bind(secrets.token_hex(16), email, proof, email_key)
    create_session = db.prepare(
        """INSERT INTO account_sessions (token_hash, account_id, expires_at)
           SELECT ?1, id, ?2 FROM accounts WHERE email = ?3
           AND EXISTS (SELECT 1 FROM otp_deliveries WHERE consumed_by = ?4 AND email_key = ?5)"""
    ).bind(token_hash(raw_session), now + SESSION_AGE, email, proof, email_key)
    # A valid code is consumed in the same transaction that creates the session.
    results = await db.batch(to_js([attempt, create_account, create_session]))
    if not results[2].meta.changes:
        raise HttpError("验证码无效或已过期，请重新获取", 401)
    return response({"ok": True}, headers={"Set-Cookie": session_cookie(secure, raw_session, SESSION_AGE)})


class LoginService(DurableObject):
    """Run email delivery and verification under the Durable Object CPU budget."""

    async def fetch(self, request):
        try:
            url = urlsplit(request.url)
            secure = url.scheme == "https"
            path = url.path.rstrip("/")
            if path == "/api/auth/logout":
                return await self._logout(request, secure)
            if path in {"/api/auth/request-code", "/api/auth/verify-code"}:
                return await authenticate(request, self.env, path, secure)
            raise HttpError("未知登录路径", 404)
        except HttpError as exc:
            return response({"error": str(exc)}, exc.status)
        except Exception as exc:
            print(f"Login request failed ({type(exc).__name__})")
            return response({"error": "登录服务暂时不可用，请稍后重试"}, 500)

    async def _logout(self, request, secure):
        token = read_token(request, secure)
        db = self.env.ACCOUNTS
        expected = request.js_object.headers.get("X-AI-Tutor-Account")
        if expected:
            account = await lookup_session(db, token)
            if not account or expected != account["id"]:
                return response({"error": "登录账号已更换，请刷新页面"}, 409,
                                headers={"X-AI-Tutor-Reload": "1"})
        if token:
            await db.prepare("DELETE FROM account_sessions WHERE token_hash = ?").bind(token_hash(token)).run()
        return response({"ok": True}, headers={"Set-Cookie": session_cookie(secure)})
