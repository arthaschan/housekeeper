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


def test_duplicate_account_is_rejected_and_account_is_lowercased(client, h_admin):
    acct = _acct("Dup")
    r1 = client.post("/api/admin/users", headers=h_admin, json={
        "name": "重复", "account": acct, "role_code": "advisor", "password": "123456",
    })
    assert r1.status_code == 200 and r1.json()["account"] == acct.lower()
    r2 = client.post("/api/admin/users", headers=h_admin, json={
        "name": "重复二", "account": acct.lower(), "role_code": "advisor", "password": "123456",
    })
    assert r2.status_code == 400 and "已存在" in r2.json()["detail"]


def test_create_user_requires_user_manage_permission(client, h_advisor):
    r = client.post("/api/admin/users", headers=h_advisor, json={
        "name": "越权", "account": _acct("x"), "role_code": "advisor", "password": "123456",
    })
    assert r.status_code == 403


def test_frontend_exposes_add_user_entry_points():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    js = (root / "web" / "app.js").read_text(encoding="utf-8")
    html = (root / "web" / "index.html").read_text(encoding="utf-8")
    assert "function openUserCreateModal" in js
    assert "admAddUser" in js and "admGoUsers" in js
    assert "{ id: 'users', label: '用户管理'" in js
    assert "用户管理 → 新增用户" in html
