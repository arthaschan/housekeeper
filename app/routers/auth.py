"""登录与会话。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app import config
from app.core.security import authenticate, audit, change_password, create_token
from app.routers.deps import client_ip, current_user

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginIn(BaseModel):
    tenant: str = "yunzhou"
    account: str
    password: str


class PasswordIn(BaseModel):
    old_password: str
    new_password: str


@router.post("/login")
def login(body: LoginIn, request: Request):
    user = authenticate(body.tenant.strip(), body.account.strip(), body.password)
    if not user:
        raise HTTPException(status_code=401, detail="账号或密码不正确")
    token = create_token(user.id, user.tenant_id)
    audit(user, "auth.login", resource_type="session", detail={"account": user.account},
          ip=client_ip(request))
    return {"token": token, "user": user.public(), "runtime": config.runtime_profile()}


@router.get("/me")
def me(user=Depends(current_user)):
    return {"user": user.public(), "runtime": config.runtime_profile()}


@router.post("/logout")
def logout(user=Depends(current_user), request: Request = None):  # type: ignore[assignment]
    audit(user, "auth.logout", resource_type="session", ip=client_ip(request) if request else "")
    return {"ok": True}


@router.post("/password")
def set_password(body: PasswordIn, request: Request, user=Depends(current_user)):
    """改自己的密码。令牌是无状态的，改完当前会话仍然有效，其他设备也仍有效——
    真正的「踢下线」要等会话表，这一版不做，界面上讲明白即可。"""
    change_password(user, body.old_password, body.new_password, ip=client_ip(request))
    return {"ok": True, "min_length": 8}
