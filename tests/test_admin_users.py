"""管理后台：新增用户（正式系统与演示系统共用同一套代码与接口）。"""
from __future__ import annotations

import uuid


def _acct(prefix: str = "t") -> str:
    return prefix + uuid.uuid4().hex[:8]


def test_admin_can_create_user_and_new_user_can_login(client, h_admin):
    acct = _acct("new")
    r = client.post("/api/admin/users", headers=h_admin, json={
        "name": "新同事", "account": acct, "title": "顾问", "role_code": "advisor", "password": "secret123",
    })
    assert r.status_code == 200, r.text
    u = r.json()
    assert u["account"] == acct and u["name"] == "新同事" and u["status"] == "active"
    assert u["role_name"] == "顾问"

    lr = client.post("/api/auth/login", json={"tenant": "yunzhou", "account": acct, "password": "secret123"})
    assert lr.status_code == 200, lr.text
    assert lr.json()["user"]["name"] == "新同事"
    assert "kb.read" in lr.json()["user"]["perms"]

    items = client.get("/api/admin/users", headers=h_admin).json()["items"]
    assert any(x["account"] == acct and x["role_name"] == "顾问" for x in items)


def test_create_user_validates_inputs(client, h_admin):
    cases = [
        ({"name": "", "account": "validname", "role_code": "advisor", "password": "123456"}, "请填写姓名"),
        ({"name": "甲", "account": "1bad", "role_code": "advisor", "password": "123456"}, "字母开头"),
        ({"name": "甲", "account": "x", "role_code": "advisor", "password": "123456"}, "字母开头"),
        ({"name": "甲", "account": "okname", "role_code": "advisor", "password": "123"}, "至少 6 位"),
        ({"name": "甲", "account": "okname2", "role_code": "no_such_role", "password": "123456"}, "角色不存在"),
    ]
    for body, msg in cases:
        r = client.post("/api/admin/users", headers=h_admin, json=body)
        assert r.status_code == 400, r.text
        assert msg in r.json()["detail"], r.text


def test_account_keeps_case_and_login_is_case_insensitive(client, h_admin):
    acct = "Mixed" + uuid.uuid4().hex[:6]
    r1 = client.post("/api/admin/users", headers=h_admin, json={
        "name": "大小写", "account": acct, "role_code": "advisor", "password": "secret123",
    })
    assert r1.status_code == 200, r1.text
    assert r1.json()["account"] == acct, "账号应保留输入的大小写"
    # 登录时大小写不敏感（输入小写也能登录）
    for variant in (acct, acct.lower(), acct.upper()):
        lr = client.post("/api/auth/login", json={"tenant": "yunzhou", "account": variant, "password": "secret123"})
        assert lr.status_code == 200, f"{variant}: {lr.text}"
        assert lr.json()["user"]["account"] == acct


def test_duplicate_account_is_rejected_case_insensitively(client, h_admin):
    acct = _acct("Dup")
    r1 = client.post("/api/admin/users", headers=h_admin, json={
        "name": "重复", "account": acct, "role_code": "advisor", "password": "123456",
    })
    assert r1.status_code == 200 and r1.json()["account"] == acct
    r2 = client.post("/api/admin/users", headers=h_admin, json={
        "name": "重复二", "account": acct.upper(), "role_code": "advisor", "password": "123456",
    })
    assert r2.status_code == 400 and "已存在" in r2.json()["detail"]


def test_create_user_requires_user_manage_permission(client, h_advisor):
    r = client.post("/api/admin/users", headers=h_advisor, json={
        "name": "越权", "account": _acct("x"), "role_code": "advisor", "password": "123456",
    })
    assert r.status_code == 403


def test_frontend_exposes_add_user_entry_points():
    """用户管理与角色权限只放在「系统设置」里，管理后台不出现用户入口，登录页也不加提示。"""
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    js = (root / "web" / "app.js").read_text(encoding="utf-8")
    html = (root / "web" / "index.html").read_text(encoding="utf-8")
    assert "function openUserCreateModal" in js
    assert "{ id: 'users', label: '用户管理'" in js
    assert "{ id: 'roles', label: '角色与权限'" in js
    # 管理后台不再有用户标签与概况入口
    assert "['users', '用户管理']" not in js
    assert "admAddUser" not in js and "admGoUsers" not in js
    # 旧链接会跳到系统设置
    assert "location.hash = '#/system/users'" in js
    # 登录页不再提示新增账号
    assert "需要新账号" not in html
