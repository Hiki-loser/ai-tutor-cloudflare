import hashlib
import hmac
import json
import re
import secrets
import time

from js import Object, crypto
from pyodide.ffi import to_js
from workers import Response

SESSION_AGE = 30 * 24 * 3600
PASSWORD_ITERATIONS = 100_000
USERNAME = re.compile(r"[a-z0-9_]{3,32}", re.ASCII)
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
        "SELECT a.id, a.username FROM accounts a JOIN account_sessions s ON s.account_id = a.id "
        "WHERE s.token_hash = ? AND s.expires_at > ?"
    ).bind(token_hash(token), int(time.time())).first()
    return {"id": row.id, "username": row.username} if row else None


async def derive_password(password, salt, iterations, env):
    pepper = getattr(env, "PASSWORD_PEPPER", None)
    if not pepper or not re.fullmatch(r"[a-fA-F0-9]{64}", pepper):
        raise HttpError("登录服务尚未配置，请联系站点管理员", 503)
    material = hmac.digest(bytes.fromhex(pepper), password.encode("utf-8"), "sha256")
    algo = js_object({"name": "PBKDF2", "hash": "SHA-256",
                      "salt": to_js(bytes.fromhex(salt)), "iterations": iterations})
    key = await crypto.subtle.importKey(
        "raw", to_js(material), "PBKDF2", False, to_js(["deriveBits"]),
    )
    digest = await crypto.subtle.deriveBits(algo, key, 256)
    return bytes(digest.to_py()).hex()


async def check_limit(binding, key):
    status = await binding.limit(js_object({"key": key}))
    if not status.success:
        raise HttpError("操作过于频繁，请稍后再试", 429)


async def authenticate(request, env, path, secure):
    db = env.ACCOUNTS
    ip = request.js_object.headers.get("CF-Connecting-IP") or "local"
    await check_limit(env.AUTH_LIMIT, "ip:" + ip)
    body = await read_json(request)
    username = body.get("username")
    password = body.get("password")
    if not isinstance(username, str) or not USERNAME.fullmatch(username.strip().lower()):
        raise HttpError("用户名需为 3–32 位英文字母、数字或下划线")
    if not isinstance(password, str) or not 12 <= len(password) <= 128:
        raise HttpError("密码长度需为 12–128 个字符")
    username = username.strip().lower()
    await check_limit(env.AUTH_LIMIT, "name:" + username)

    token = secrets.token_hex(32)
    now = int(time.time())
    if path == "/api/auth/register":
        account_id = secrets.token_hex(16)
        salt = secrets.token_hex(16)
        digest = await derive_password(password, salt, PASSWORD_ITERATIONS, env)
        insert_account = db.prepare(
            "INSERT INTO accounts (id, username, salt, password_hash, iterations) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(username) DO NOTHING"
        ).bind(account_id, username, salt, digest, PASSWORD_ITERATIONS)
        insert_session = db.prepare(
            "INSERT INTO account_sessions (token_hash, account_id, expires_at) "
            "SELECT ?, id, ? FROM accounts WHERE id = ?"
        ).bind(token_hash(token), now + SESSION_AGE, account_id)
        results = await db.batch(to_js([insert_account, insert_session]))
        if not results[0].meta.changes:
            raise HttpError("该用户名已被使用", 409)
    else:
        row = await db.prepare(
            "SELECT id, salt, password_hash, iterations FROM accounts WHERE username = ?"
        ).bind(username).first()
        salt = row.salt if row else "0" * 32
        digest = await derive_password(password, salt, row.iterations if row else PASSWORD_ITERATIONS, env)
        expected = row.password_hash if row else "0" * 64
        valid = hmac.compare_digest(digest, expected)
        if not row or not valid:
            raise HttpError("用户名或密码不正确", 401)
        await db.prepare(
            "INSERT INTO account_sessions (token_hash, account_id, expires_at) VALUES (?, ?, ?)"
        ).bind(token_hash(token), row.id, now + SESSION_AGE).run()

    return response({"username": username}, headers={"Set-Cookie": session_cookie(secure, token, SESSION_AGE)})
