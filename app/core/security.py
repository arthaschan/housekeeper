"""权限中心：认证、RBAC、行级鉴权、脱敏、审计。

这一版和「AI 大总管」的差别在于：没有部门树，只有两种数据域
（all / self），因为团队是扁平结构；真正复杂的是**日程的隐私规则**，
它不靠数据域解决，而是靠每行业务数据自己的 visibility + owner_id
（见 app/modules/schedule.py），这一点刻意下沉到 SQL，避免查完再筛。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from app.config import APP_SECRET
from app.db import insert, new_id, now_iso, q, q1, update

TOKEN_TTL = 12 * 3600


# ============================================================ 密码
def hash_password(password: str, *, iterations: int = 120_000) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(iters))
        return hmac.compare_digest(dk.hex(), digest)
    except (ValueError, AttributeError):
        return False


# ============================================================ 会话令牌
def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def create_token(employee_id: str, tenant_id: str, ttl: int = TOKEN_TTL) -> str:
    payload = {"sub": employee_id, "tid": tenant_id, "exp": int(time.time()) + ttl}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(APP_SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def decode_token(token: str) -> dict | None:
    try:
        body, sig = token.split(".", 1)
    except ValueError:
        return None
    expect = hmac.new(APP_SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expect):
        return None
    try:
        payload = json.loads(_unb64(body))
    except (ValueError, TypeError):
        return None
    if payload.get("exp", 0) < time.time():
        return None
    return payload


# ============================================================ 当前用户
@dataclass
class User:
    id: str
    tenant_id: str
    name: str
    account: str
    title: str
    role_code: str
    role_name: str
    data_scope: str
    perms: list[str] = field(default_factory=list)

    def can(self, perm: str) -> bool:
        return "*" in self.perms or perm in self.perms

    @property
    def is_admin(self) -> bool:
        return self.can("admin.all")

    def public(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "account": self.account,
            "tenant_id": self.tenant_id,
            "title": self.title,
            "role_code": self.role_code,
            "role_name": self.role_name,
            "data_scope": self.data_scope,
            "perms": self.perms,
        }


def load_user(employee_id: str) -> User | None:
    row = q1(
        """SELECT e.*, r.name AS role_name, r.data_scope, r.perms
             FROM employee e
             LEFT JOIN role r ON r.code = e.role_code
            WHERE e.id = ? AND e.status = 'active'""",
        (employee_id,),
    )
    if not row:
        return None
    try:
        perms = json.loads(row.get("perms") or "[]")
    except ValueError:
        perms = []
    return User(
        id=row["id"],
        tenant_id=row["tenant_id"],
        name=row["name"],
        account=row["account"],
        title=row.get("title") or "",
        role_code=row["role_code"],
        role_name=row.get("role_name") or row["role_code"],
        data_scope=row.get("data_scope") or "self",
        perms=perms,
    )


def authenticate(tenant_code: str, account: str, password: str) -> User | None:
    row = q1(
        """SELECT e.id, e.password_hash FROM employee e
             JOIN tenant t ON t.id = e.tenant_id
            WHERE t.code = ? AND (lower(e.account) = lower(?) OR e.email = ? OR e.mobile = ?)
              AND e.status = 'active'""",
        (tenant_code, account, account, account),
    )
    if not row or not verify_password(password, row["password_hash"]):
        return None
    return load_user(row["id"])


#: 密码策略：够长比够花哨有用，这条只说下限，不强制大小写混排。
PASSWORD_MIN = 8


def change_password(user: User, old_password: str, new_password: str, *, ip: str = "") -> None:
    """本人改自己的密码。

    和「管理员重置他人密码」是两件事：那条走 admin.update_user，不需要旧密码；
    这条要求旧密码，避免有人拿到别人已登录的浏览器就能改掉密码把人锁在外面。
    """
    row = q1(
        "SELECT password_hash FROM employee WHERE id = ? AND tenant_id = ?",
        (user.id, user.tenant_id),
    )
    if not row:
        raise ValueError("账号不存在")
    if not verify_password(old_password or "", row["password_hash"]):
        raise PermissionError("当前密码不正确")

    pwd = (new_password or "").strip()
    if len(pwd) < PASSWORD_MIN:
        raise ValueError(f"新密码至少 {PASSWORD_MIN} 位")
    if verify_password(pwd, row["password_hash"]):
        raise ValueError("新密码不能与当前密码相同")

    update("employee", {"id": user.id}, {"password_hash": hash_password(pwd)})
    audit(user, "auth.password.change", resource_type="employee", resource_id=user.id,
          detail={"self_service": True}, risk="high", ip=ip)


# ============================================================ 行级鉴权
def doc_acl_clause(user: User, alias: str = "") -> tuple[str, list[Any]]:
    """文档/分块的行级过滤（供检索 SQL 直接拼接）。

    tenant 空间对所有角色开放；private 仅 owner 本人。
    管理员看全部，但仍然是「本租户」——跨租户永远不允许。
    """
    p = f"{alias}." if alias else ""
    if user.data_scope == "all":
        return f"{p}tenant_id = ?", [user.tenant_id]
    return (
        f"{p}tenant_id = ? AND ({p}acl_scope = 'tenant' OR {p}acl_owner_id = ?)",
        [user.tenant_id, user.id],
    )


# ============================================================ 脱敏
_MOBILE_RE = re.compile(r"(?<!\d)(1[3-9]\d)(\d{4})(\d{4})(?!\d)")
_IDCARD_RE = re.compile(r"(?<!\d)(\d{6})(\d{8})(\d{3}[0-9Xx])(?!\d)")
_EMAIL_RE = re.compile(r"([\w.+-]{1,3})[\w.+-]*(@[\w.-]+)")


def mask_mobile(v: str) -> str:
    return _MOBILE_RE.sub(lambda m: f"{m.group(1)}****{m.group(3)}", v or "")


def mask_email(v: str) -> str:
    return _EMAIL_RE.sub(lambda m: f"{m.group(1)}***{m.group(2)}", v or "")


def redact_pii(text: str) -> str:
    """入库前脱敏：手机号 / 身份证 / 邮箱。原始值不落库。"""
    if not text:
        return ""
    text = _MOBILE_RE.sub(lambda m: f"{m.group(1)}****{m.group(3)}", text)
    text = _IDCARD_RE.sub(lambda m: f"{m.group(1)}{'*' * 8}{m.group(3)[-4:]}", text)
    return _EMAIL_RE.sub(lambda m: f"{m.group(1)}***{m.group(2)}", text)


# ============================================================ 审计
def audit(
    user: User | None,
    action: str,
    *,
    resource_type: str = "",
    resource_id: str = "",
    detail: dict | None = None,
    risk: str = "low",
    ip: str = "",
    tenant_id: str = "",
) -> None:
    insert(
        "audit_log",
        {
            "id": new_id("aud"),
            "tenant_id": tenant_id or (user.tenant_id if user else ""),
            "actor_id": user.id if user else "",
            "actor_name": user.name if user else "system",
            "action": action,
            "resource_type": resource_type,
            "resource_id": resource_id,
            "detail": json.dumps(detail or {}, ensure_ascii=False),
            "risk": risk,
            "ip": ip,
            "created_at": now_iso(),
        },
    )


# ============================================================ 权限校验
class PermissionDenied(Exception):
    def __init__(self, perm: str):
        super().__init__(f"缺少权限：{perm}")
        self.perm = perm


def require(user: User, perm: str) -> None:
    if not user.can(perm):
        raise PermissionDenied(perm)


def require_admin(user: User) -> None:
    """仅系统管理员（* 或 admin.all）。知识库导入等按约定只给管理员的入口用它。"""
    if not user.is_admin:
        raise PermissionDenied("admin.all")
