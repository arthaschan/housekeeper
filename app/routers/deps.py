"""FastAPI 依赖：当前用户、异常转换。"""
from __future__ import annotations

from fastapi import HTTPException, Request

from app.core.security import PermissionDenied, User, decode_token, load_user

#: 本应用专用令牌头。刻意不用 Authorization：部分托管环境的网关会用自己的
#: 平台令牌覆盖 Authorization，导致本地正常、线上整站 401。
TOKEN_HEADER = "x-ws-token"


def token_candidates(request: Request) -> list[str]:
    found: list[str] = []
    for name in (TOKEN_HEADER, "x-auth-token"):
        v = (request.headers.get(name) or "").strip()
        if v:
            found.append(v)
    qs = (request.query_params.get("token") or "").strip()
    if qs:
        found.append(qs)
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        found.append(auth[7:].strip())
    cookie = (request.cookies.get("ws_token") or "").strip()
    if cookie:
        found.append(cookie)
    return found


def current_user(request: Request) -> User:
    payload = None
    for tok in token_candidates(request):
        payload = decode_token(tok)
        if payload:
            break
    if not payload:
        raise HTTPException(status_code=401, detail="未登录或登录已过期")
    user = load_user(payload.get("sub", ""))
    if not user:
        raise HTTPException(status_code=401, detail="账号不存在或已停用")
    return user


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else ""


async def permission_error_handler(request: Request, exc: PermissionDenied):
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=403, content={"detail": str(exc), "perm": exc.perm})


async def domain_error_handler(request: Request, exc: Exception):
    """把业务层的 ValueError / PermissionError 翻译成合适的 HTTP 状态。"""
    from fastapi.responses import JSONResponse

    if isinstance(exc, PermissionError):
        return JSONResponse(status_code=403, content={"detail": str(exc)})
    if isinstance(exc, (ValueError, KeyError)):
        return JSONResponse(status_code=400, content={"detail": str(exc)})
    raise exc
