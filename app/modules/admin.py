"""管理后台：账号、角色、模型密钥、审计。

原则：管理动作一律留痕，密钥只写不读（界面只显示掩码）。
"""
from __future__ import annotations

import json
import re

from app.core.security import User, audit, hash_password, require
from app.db import insert, new_id, now_iso, q, q1, scalar, update

PERM_CATALOG = [
    ("admin.all", "系统管理", "账号、角色、模型密钥与全部数据"),
    ("user.manage", "用户管理", "新建与停用账号、重置密码"),
    ("role.manage", "角色管理", "调整角色权限"),
    ("kb.read", "知识库·读", "检索与提问"),
    ("proposal.read", "方案·读", "查看方案"),
    ("proposal.generate", "方案·生成", "新建与改写方案草稿"),
    ("proposal.review", "方案·复核", "审核通过方案"),
    ("proposal.manage", "方案·管", "查看全部方案"),
    ("intel.read", "情报·读", "查看已发布简报"),
    ("intel.generate", "情报·生成", "生成草稿、维护来源"),
    ("intel.review", "情报·审核", "审核与发布简报"),
    ("schedule.write", "日程·写", "新建与修改自己的个人日程"),
    ("schedule.view_all", "日程·全见", "查看全部共享日程与全部任务（不含他人个人日程）"),
    ("schedule.create_for_others", "日程·派任务", "替他人指派任务（日程共享改由后台导入）"),
    ("schedule.publish", "日程·发布（历史）", "已停用：共享日程统一由管理员在后台 Excel 导入"),
    ("audit.read", "审计·读", "查看操作与 AI 调用记录"),
]


def list_users(tenant_id: str) -> list[dict]:
    return q(
        """SELECT e.id, e.name, e.account, e.title, e.role_code, e.status, e.created_at,
                  r.name AS role_name, r.data_scope
             FROM employee e LEFT JOIN role r ON r.code = e.role_code
            WHERE e.tenant_id = ? ORDER BY e.created_at""",
        (tenant_id,),
    )


#: 登录账号规则：字母开头，2–30 位，大小写字母 / 数字 / 点 / 下划线 / 短横线（保留输入的大小写）
_ACCOUNT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{1,29}$")


def create_user(user: User, *, name: str, account: str, role_code: str, title: str = "",
                password: str = "123456", ip: str = "") -> dict:
    """新建登录账号（管理后台「用户管理 → 新增用户」）。"""
    require(user, "user.manage")
    name = (name or "").strip()
    account = (account or "").strip()
    title = (title or "").strip()
    password = password or ""
    if not name:
        raise ValueError("请填写姓名")
    if len(name) > 30:
        raise ValueError("姓名不能超过 30 个字")
    if not account:
        raise ValueError("请填写登录账号")
    if not _ACCOUNT_RE.match(account):
        raise ValueError("账号需以字母开头、2–30 位，可用大小写字母、数字、点、下划线或短横线")
    if len(password) < 6:
        raise ValueError("初始密码至少 6 位")
    if len(title) > 40:
        raise ValueError("职务不能超过 40 个字")
    if q1("SELECT id FROM employee WHERE tenant_id = ? AND lower(account) = lower(?)", (user.tenant_id, account)):
        raise ValueError("账号已存在，请换一个账号名")
    if not q1("SELECT code FROM role WHERE code = ?", (role_code,)):
        raise ValueError("角色不存在")
    eid = new_id("emp")
    insert(
        "employee",
        {
            "id": eid, "tenant_id": user.tenant_id, "name": name, "account": account,
            "email": f"{account.lower()}@yunzhou.example", "mobile": "",
            "password_hash": hash_password(password), "role_code": role_code,
            "title": title, "status": "active", "created_at": now_iso(),
        },
    )
    audit(user, "admin.user.create", resource_type="employee", resource_id=eid,
          detail={"account": account, "role": role_code, "name": name}, risk="medium", ip=ip)
    return q1(
        "SELECT e.id, e.name, e.account, e.title, e.role_code, e.status, r.name AS role_name "
        "FROM employee e LEFT JOIN role r ON r.code = e.role_code WHERE e.id = ?",
        (eid,),
    )


def update_user(user: User, eid: str, *, role_code: str | None = None, title: str | None = None,
                status: str | None = None, password: str | None = None, ip: str = "") -> dict:
    require(user, "user.manage")
    row = q1("SELECT * FROM employee WHERE id = ? AND tenant_id = ?", (eid, user.tenant_id))
    if not row:
        raise ValueError("账号不存在")
    data: dict = {}
    if role_code:
        data["role_code"] = role_code
    if title is not None:
        data["title"] = title
    if status:
        data["status"] = status
    if password:
        data["password_hash"] = hash_password(password)
    if data:
        update("employee", {"id": eid}, data)
    audit(user, "admin.user.update", resource_type="employee", resource_id=eid,
          detail={k: v for k, v in data.items() if k != "password_hash"},
          risk="medium", ip=ip)
    return q1("SELECT id, name, account, title, role_code, status FROM employee WHERE id = ?", (eid,))


def list_roles() -> list[dict]:
    rows = q("SELECT * FROM role ORDER BY CASE code WHEN 'admin' THEN 0 WHEN 'gm' THEN 1 "
             "WHEN 'secretary' THEN 2 ELSE 3 END")
    for r in rows:
        try:
            r["perms"] = json.loads(r.get("perms") or "[]")
        except ValueError:
            r["perms"] = []
    return rows


def update_role(user: User, code: str, perms: list[str], ip: str = "") -> dict:
    require(user, "role.manage")
    row = q1("SELECT * FROM role WHERE code = ?", (code,))
    if not row:
        raise ValueError("角色不存在")
    if code == "admin":
        raise ValueError("管理员角色的权限不可缩减，避免把自己锁在门外")
    known = {p[0] for p in PERM_CATALOG}
    clean = [p for p in perms if p in known]
    update("role", {"code": code}, {"perms": json.dumps(clean, ensure_ascii=False)})
    audit(user, "admin.role.update", resource_type="role", resource_id=code,
          detail={"perms": clean}, risk="high", ip=ip)
    return q1("SELECT * FROM role WHERE code = ?", (code,))


def audit_logs(tenant_id: str, *, limit: int = 120, action: str = "") -> list[dict]:
    sql = "SELECT * FROM audit_log WHERE tenant_id = ?"
    p: list = [tenant_id]
    if action:
        sql += " AND action LIKE ?"
        p.append(f"%{action}%")
    sql += " ORDER BY created_at DESC LIMIT ?"
    p.append(limit)
    rows = q(sql, p)
    for r in rows:
        try:
            r["detail"] = json.loads(r.get("detail") or "{}")
        except ValueError:
            r["detail"] = {}
    return rows


def llm_calls(tenant_id: str, *, limit: int = 60) -> list[dict]:
    return q(
        "SELECT * FROM llm_call_log WHERE tenant_id = ? ORDER BY created_at DESC LIMIT ?",
        (tenant_id, limit),
    )


def overview(tenant_id: str) -> dict:
    return {
        "users": scalar("SELECT COUNT(*) FROM employee WHERE tenant_id = ? AND status='active'", (tenant_id,), 0),
        "roles": scalar("SELECT COUNT(*) FROM role", default=0),
        "docs": scalar("SELECT COUNT(*) FROM document WHERE tenant_id = ? AND status!='archived'", (tenant_id,), 0),
        "chunks": scalar("SELECT COUNT(*) FROM chunk WHERE tenant_id = ?", (tenant_id,), 0),
        "proposals": scalar("SELECT COUNT(*) FROM proposal WHERE tenant_id = ?", (tenant_id,), 0),
        "briefs": scalar("SELECT COUNT(*) FROM intel_brief WHERE tenant_id = ?", (tenant_id,), 0),
        "events": scalar("SELECT COUNT(*) FROM calendar_event WHERE tenant_id = ?", (tenant_id,), 0),
        "ai_calls": scalar("SELECT COUNT(*) FROM llm_call_log WHERE tenant_id = ?", (tenant_id,), 0),
        "ai_cost": round(scalar("SELECT SUM(cost_cny) FROM llm_call_log WHERE tenant_id = ?", (tenant_id,), 0) or 0, 4),
    }
