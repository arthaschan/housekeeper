"""系统页：改密码与运行信息。

守两件事，都是「界面点得动，但服务端到底怎么想」：
- 改自己的密码必须验旧密码；改完旧口令立刻失效、新口令立刻能登；
- 运行信息只给管理员看，顾问连门槛都进不来。

不测界面排版：那类断言在改版时会成片失效，且证明不了任何业务规则。
"""
from __future__ import annotations

_TENANT = "yunzhou"


def _login(client, account: str, password: str):
    return client.post("/api/auth/login", json={
        "tenant": _TENANT, "account": account, "password": password,
    })


def test_system_info_is_admin_only(client, h_advisor, h_admin):
    assert client.get("/api/system/info", headers=h_advisor).status_code == 403

    d = client.get("/api/system/info", headers=h_admin).json()
    assert d["build"], "排障要能看到跑的是哪一版"
    assert d["db_path"].endswith(".db")
    assert d["db_size_mb"] >= 0

    labels = {c["label"] for c in d["counts"]}
    assert {"账号", "资料", "简报"} <= labels, labels

    # 定时出稿是产品承诺（早上九点打开就有简报），状态要能被看到
    assert d["scheduler"]["at"] == "08:30"
    assert "running" in d["scheduler"]
    assert "model" in d and d["model"]["name"]


def test_change_password_requires_current_password(client, h_admin):
    r = client.post("/api/auth/password", headers=h_admin,
                    json={"old_password": "not-my-password", "new_password": "Whatever#2026"})
    assert r.status_code == 403
    # 旧口令没验过，绝不能把密码改掉
    assert _login(client, "admin", "123456").status_code == 200


def test_change_password_rejects_short(client, h_admin):
    r = client.post("/api/auth/password", headers=h_admin,
                    json={"old_password": "123456", "new_password": "abc123"})
    assert r.status_code == 400
    assert "8" in r.json()["detail"]


def test_change_password_roundtrip(client, h_admin):
    """改完必须立刻生效：新口令能登、旧口令不能登，并留一条审计。"""
    new_pwd = "Temp#2026ok"
    try:
        r = client.post("/api/auth/password", headers=h_admin,
                        json={"old_password": "123456", "new_password": new_pwd})
        assert r.status_code == 200

        assert _login(client, "admin", new_pwd).status_code == 200
        assert _login(client, "admin", "123456").status_code == 401

        actions = {a["action"] for a in client.get("/api/admin/audit", headers=h_admin).json()["items"]}
        assert "auth.password.change" in actions, "改密是高危动作，必须留痕"
    finally:
        # 恢复演示口令。123456 不满足 8 位自己改不回来，只能走管理员重置——
        # 这正好也是「同事忘记密码」的恢复路径。
        users = client.get("/api/admin/users", headers=h_admin).json()["items"]
        eid = next(u["id"] for u in users if u["account"] == "admin")
        client.patch(f"/api/admin/users/{eid}", headers=h_admin, json={"password": "123456"})

    assert _login(client, "admin", "123456").status_code == 200


def test_advisor_can_change_own_password(client, h_advisor, h_admin):
    """改自己的密码不需要任何管理权限：顾问（只有 5 项业务权限）也行。

    界面入口是右上角姓名下拉；后端必须是「本人 + 旧密码」，不是靠角色放行。
    """
    new_pwd = "Temp#2026adv"
    try:
        r = client.post("/api/auth/password", headers=h_advisor,
                        json={"old_password": "123456", "new_password": new_pwd})
        assert r.status_code == 200
        assert _login(client, "zhouyu", new_pwd).status_code == 200
        assert _login(client, "zhouyu", "123456").status_code == 401
    finally:
        users = client.get("/api/admin/users", headers=h_admin).json()["items"]
        eid = next(u["id"] for u in users if u["account"] == "zhouyu")
        client.patch(f"/api/admin/users/{eid}", headers=h_admin, json={"password": "123456"})

    assert _login(client, "zhouyu", "123456").status_code == 200


def test_advisor_cannot_reset_others_password(client, h_advisor, h_admin):
    """「管理员可以改所有人」的另一半：非管理员不能重置别人。"""
    users = client.get("/api/admin/users", headers=h_admin).json()["items"]
    other = next(u["id"] for u in users if u["account"] == "shenyan")
    r = client.patch(f"/api/admin/users/{other}", headers=h_advisor,
                     json={"password": "Hijack#2026"})
    assert r.status_code == 403
    assert _login(client, "shenyan", "123456").status_code == 200
