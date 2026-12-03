"""Cloudflare entry point. Only an authenticated account can address its workspace."""

import time
from urllib.parse import urlsplit

from pyodide.ffi import to_js
from workers import Response, WorkerEntrypoint

from cloud_auth import (
    HttpError, LoginService, check_limit, lookup_session, read_token, response,
)
from cloud_workspace import AccountWorkspace  # Exported as a Durable Object class.

ASSETS = {"style.css", "cloud.css", "app.js", "cloud.js", "signin.js", "workspace.js", "md.js"}
MODEL_ROUTES = {"/api/ask", "/api/ablate", "/api/risk"}
AUTH_ROUTES = {"/api/auth/request-code", "/api/auth/verify-code", "/api/auth/logout"}


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        try:
            return await self._handle(request)
        except HttpError as exc:
            return response({"error": str(exc)}, exc.status)
        except Exception as exc:
            print(f"Worker request failed ({type(exc).__name__})")
            return response({"error": "服务暂时不可用，请稍后重试"}, 500)

    async def _handle(self, request):
        url = urlsplit(request.url)
        origin = f"{url.scheme}://{url.netloc}"
        secure = url.scheme == "https"
        path = url.path.rstrip("/") or "/"
        method = request.method

        if path.startswith("/static/") and path[8:] in ASSETS and method in {"GET", "HEAD"}:
            return await self.env.ASSETS.fetch(origin + "/" + path[8:])

        if path in {"/", "/index.html"} and method == "GET":
            token = read_token(request, secure)
            account = await lookup_session(self.env.ACCOUNTS, token)
            asset = await self.env.ASSETS.fetch(origin + ("/index.html" if account else "/signin.html"))
            if not asset.ok:
                raise HttpError("工作区页面暂时不可用", 503)
            html = await asset.text()
            if account:
                html = html.replace("</head>", '<link rel="stylesheet" href="/static/cloud.css">\n</head>')
                html = html.replace('<script src="/static/app.js">', '<script src="/static/cloud.js"></script>\n'
                                    '<script src="/static/app.js">')
            return response(html, content_type="text/html; charset=utf-8")

        if not path.startswith("/api/"):
            return Response("Not found", status=404)
        if method not in {"GET", "POST"}:
            raise HttpError("请求方法不支持", 405)
        if method == "POST" and request.js_object.headers.get("Origin") != origin:
            raise HttpError("请从本站页面提交请求", 403)

        if path in AUTH_ROUTES and method == "POST":
            return await self.env.LOGIN.getByName("login").fetch(request.js_object)

        token = read_token(request, secure)
        account = await lookup_session(self.env.ACCOUNTS, token)
        expected = request.js_object.headers.get("X-AI-Tutor-Account")
        if expected and (not account or expected != account["id"]):
            return response({"error": "登录账号已更换，请刷新页面"}, 409, headers={"X-AI-Tutor-Reload": "1"})
        if not account:
            raise HttpError("请先登录", 401)
        if path == "/api/account" and method == "GET":
            return response(account)
        if path in MODEL_ROUTES and method == "POST":
            await check_limit(self.env.MODEL_LIMIT, account["id"])

        workspace = self.env.WORKSPACES.getByName(account["id"])
        return await workspace.fetch(request.js_object)

    async def scheduled(self, controller, env, ctx):
        now = int(time.time())
        await env.ACCOUNTS.batch(to_js([
            env.ACCOUNTS.prepare("DELETE FROM account_sessions WHERE expires_at <= ?").bind(now),
            env.ACCOUNTS.prepare("DELETE FROM otp_deliveries WHERE created_at <= ?").bind(now - 2 * 86_400),
        ]))
