"""静态资源改为内存直出。

为什么不用 ``StaticFiles``
--------------------------
托管环境（WorkBuddy 沙箱）会给 Python 的 builtin ``open()`` 挂一层代理：
每次读文件都要向宿主进程要一个文件令牌。后台任务跑久之后执行上下文关闭，
之后每次 ``open()`` 都抛 ``_BrokerProtocolError: execution attempt 不存在或已关闭``。

``StaticFiles`` 是「先发 200 响应头、再流式读文件」的实现，一旦读失败，
响应头已经发出去了，改不成 500，浏览器拿到的就是 **200 + 0 字节**——白屏。
这就是之前反复出现的「接口正常、页面打不开」。

这里改成启动时读一次、之后全部从内存返回：请求路径上不再有任何文件 I/O，
沙箱代理是否存活都不影响页面。文件本来就只有 96 KB，内存成本可忽略。
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi import APIRouter, Request, Response
from fastapi.responses import PlainTextResponse

#: 扩展名 → Content-Type（就这三个文件，够用即可）
_MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}

#: 路径 → (字节, Content-Type, ETag)
_CACHE: dict[str, tuple[bytes, str, str]] = {}
_root: Path | None = None


def load(directory: Path) -> int:
    """把目录下的静态文件读进内存，返回文件数与字节数（供启动日志用）。"""
    global _root
    _root = directory
    _CACHE.clear()
    if not directory.exists():
        return 0
    total = 0
    for p in sorted(directory.rglob("*")):
        if not p.is_file() or p.name.startswith("."):
            continue
        rel = "/" + p.relative_to(directory).as_posix()
        data = p.read_bytes()
        etag = '"%s"' % hashlib.sha1(data).hexdigest()[:16]
        _CACHE[rel] = (data, _MIME.get(p.suffix.lower(), "application/octet-stream"), etag)
        total += len(data)
    return total


def _serve(path: str, request: Request) -> Response:
    hit = _CACHE.get(path)
    if hit is None:
        return PlainTextResponse("Not Found", status_code=404)
    data, ctype, etag = hit
    # 支持协商缓存：内容和上次一样就回 304，省流量也便于排查
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    headers = {"ETag": etag, "Cache-Control": "no-cache", "Content-Length": str(len(data))}
    return Response(content=data, media_type=ctype, headers=headers)


def build_router() -> APIRouter:
    """返回一个兜底路由，必须**最后**注册，否则会抢在 API 路由前面。"""
    router = APIRouter()

    @router.get("/", include_in_schema=False)
    def index(request: Request):
        return _serve("/index.html", request)

    @router.get("/{path:path}", include_in_schema=False)
    def static_or_spa(path: str, request: Request):
        # 带点的按文件找；不带的当作前端 hash 路由，回首页
        if "." in path.rsplit("/", 1)[-1]:
            return _serve("/" + path.lstrip("/"), request)
        return _serve("/index.html", request)

    return router
