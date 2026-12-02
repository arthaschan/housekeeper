"""管理后台接口：账号、角色、审计、概况。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app.core.security import User, require
from app.modules import admin as mod
from app.routers.deps import client_ip, current_user

router = APIRouter(prefix="/api/admin", tags=["admin"])


class UserIn(BaseModel):
    name: str
    account: str
    role_code: str
    title: str = ""
    password: str = "123456"


class UserPatch(BaseModel):
    role_code: str | None = None
    title: str | None = None
    status: str | None = None
    password: str | None = None


class RolePerms(BaseModel):
    perms: list[str]


@router.get("/overview")
def overview(user: User = Depends(current_user)):
    require(user, "admin.all")
    return mod.overview(user.tenant_id)


@router.get("/users")
def users(user: User = Depends(current_user)):
    require(user, "user.manage")
    return {"items": mod.list_users(user.tenant_id), "roles": mod.list_roles()}


@router.post("/users")
def create_user(body: UserIn, request: Request, user: User = Depends(current_user)):
    return mod.create_user(user, name=body.name, account=body.account, role_code=body.role_code,
                           title=body.title, password=body.password, ip=client_ip(request))


@router.patch("/users/{eid}")
def patch_user(eid: str, body: UserPatch, request: Request, user: User = Depends(current_user)):
    return mod.update_user(user, eid, role_code=body.role_code, title=body.title,
                           status=body.status, password=body.password, ip=client_ip(request))


@router.get("/roles")
def roles(user: User = Depends(current_user)):
    require(user, "role.manage")
    return {"items": mod.list_roles(), "catalog": [{"perm": p, "group": g, "note": n}
                                                   for p, g, n in mod.PERM_CATALOG]}


@router.put("/roles/{code}")
def patch_role(code: str, body: RolePerms, request: Request, user: User = Depends(current_user)):
    return mod.update_role(user, code, body.perms, ip=client_ip(request))


@router.get("/audit")
def audit(action: str = "", limit: int = 120, user: User = Depends(current_user)):
    require(user, "audit.read")
    return {"items": mod.audit_logs(user.tenant_id, limit=limit, action=action)}


@router.get("/llm-calls")
def llm_calls(limit: int = 60, user: User = Depends(current_user)):
    require(user, "audit.read")
    return {"items": mod.llm_calls(user.tenant_id, limit=limit)}
