const authPaths = new Set([
  "/api/auth/request-code",
  "/api/auth/verify-code",
  "/api/auth/logout",
]);

function error(message, status) {
  return Response.json({error: message}, {
    status,
    headers: {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
  });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (!authPaths.has(url.pathname.replace(/\/+$/, ""))) return error("未知登录路径", 404);
    if (request.method !== "POST") return error("请求方法不支持", 405);
    if (request.headers.get("Origin") !== url.origin) return error("请从本站页面提交请求", 403);

    try {
      return await env.LOGIN.getByName("login").fetch(request);
    } catch {
      return error("登录服务暂时不可用，请稍后重试", 503);
    }
  },
};
