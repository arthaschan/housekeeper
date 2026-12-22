"""品牌与内置账号：界面名称为 Zeto工作智能体，助理账号 lingling 是秘书岗位。"""
from __future__ import annotations

from app.core.security import load_user
from app.db import q1


def _login(client, account: str, password: str = "123456") -> dict:
    r = client.post("/api/auth/login", json={
        "tenant": "yunzhou", "account": account, "password": password,
    })
    assert r.status_code == 200, r.text
    return {"X-WS-Token": r.json()["token"]}


def test_meta_uses_new_brand_and_lists_lingling(client):
    m = client.get("/api/meta").json()
    assert m["product"] == "Zeto工作智能体"
    accounts = {a["account"]: a for a in m["demo_accounts"]}
    assert "lingling" in accounts
    assert accounts["lingling"]["role"] == "秘书（助理）"


def test_lingling_can_login_and_is_a_secretary(client):
    h = _login(client, "lingling")
    me = client.get("/api/auth/me", headers=h).json()["user"]
    assert me["account"] == "lingling"
    assert me["name"] == "玲玲"
    assert me["role_code"] == "secretary"
    assert me["role_name"] == "秘书"
    assert "秘书" in me["title"]

    # 秘书岗位的权限：能看全部共享日程、能替他人派任务，但不碰方案/情报审核
    assert "schedule.view_all" in me["perms"]
    assert "schedule.create_for_others" in me["perms"]
    assert "intel.review" not in me["perms"]
    assert "proposal.review" not in me["perms"]


def test_ensure_builtin_accounts_is_idempotent():
    from app.seed import ensure_builtin_accounts

    assert ensure_builtin_accounts() == []          # 已经存在，不再重复插入
    row = q1("SELECT id, role_code, title FROM employee WHERE tenant_id = ? AND account = ?",
             ("ten_yunzhou", "lingling"))
    assert row and row["role_code"] == "secretary"
    user = load_user(row["id"])
    assert user is not None and user.can("schedule.create_for_others")
