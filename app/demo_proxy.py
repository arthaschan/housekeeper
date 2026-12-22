"""把演示系统挂在正式站点的 ``/demo`` 子路径下。

为什么需要它
------------
云服务器安全组只放行了 80/443，演示实例自己监听的 8080 从公网连不上
（TCP 能到但被安全组丢弃）。不改安全组的前提下，由正式站点在 80 端口上
把 ``/demo/...`` 转发给本机 8080 的演示实例，数据库与服务仍完全隔离。

转发规则
--------
- ``GET /demo`` → 307 到 ``/demo/``，前端才能用相对路径加载静态资源；
- ``/demo/<路径>`` → ``<target>/<路径>``，方法、查询串、请求体、请求头原样带过去；
- 演示实例没起或超时 → 502 + 中文提示，不把异常堆栈暴露给浏览器。
"""
from __future__ import annotations

import httpx
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

#: 逐跳头、以及由 httpx/Starlette 自己算的头，不透传
_SKIP_REQ = {"host", "content-length", "connection", "keep-alive", "transfer-encoding", "upgrade"}
_SKIP_RESP = {"content-length", "transfer-encoding", "connection", "keep-alive", "content-encoding"}


def build_router(target: str, *, transport: httpx.AsyncBaseTransport | None = None) -> APIRouter:
    """``target`` 形如 ``http://127.0.0.1:8080``；``transport`` 仅供测试注入。"""
    base = target.rstrip("/")
    router = APIRouter()

    @router.get("/demo", include_in_schema=False)
    def demo_root():
        return RedirectResponse("/demo/", status_code=307)

    @router.api_route(
        "/demo/{path:path}",
        methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"],
        include_in_schema=False,
    )
    async def demo_proxy(path: str, request: Request):
        url = f"{base}/{path}"
        if request.url.query:
            url = f"{url}?{request.url.query}"
        headers = {k: v for k, v in request.headers.items() if k.lower() not in _SKIP_REQ}
        body = await request.body() if request.method not in ("GET", "HEAD") else None
        try:
            async with httpx.AsyncClient(
                transport=transport,
                timeout=httpx.Timeout(300.0, connect=5.0),
                follow_redirects=False,
            ) as client:
                r = await client.request(request.method, url, headers=headers, content=body)
        except httpx.TimeoutException:
            return JSONResponse({"detail": "演示系统响应超时，请稍后再试"}, status_code=504)
        except httpx.HTTPError:
            return JSONResponse({"detail": "演示系统暂时不可用（演示实例未启动？）"}, status_code=502)
        resp_headers = {k: v for k, v in r.headers.items() if k.lower() not in _SKIP_RESP}
        return Response(content=r.content, status_code=r.status_code, headers=resp_headers)

    return router
