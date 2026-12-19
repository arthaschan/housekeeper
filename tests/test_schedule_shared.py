"""日程两类模型：共享日程（后台 Excel 导入，全员可见）与个人日程（仅本人可见）。"""
from __future__ import annotations

from io import BytesIO

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _xlsx(rows, headers=True) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    if headers:
        ws.append(["标题", "开始时间", "结束时间", "全天", "类型", "地点", "备注"])
    for r in rows:
        ws.append(r)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _upload(client, headers, data: bytes, name: str = "shared.xlsx", replace: str = "1"):
    return client.post(
        "/api/schedule/shared/import",
        headers=headers,
        files={"file": (name, data, XLSX_MIME)},
        data={"replace": replace},
    )


def _titles(client, headers, start: str = "2026-12-21", end: str = "2026-12-28") -> set[str]:
    r = client.get(f"/api/schedule/events?start={start}&end={end}", headers=headers)
    assert r.status_code == 200, r.text
    return {e["title"] for e in r.json()["items"]}


def test_personal_schedule_only_visible_to_owner(client, h_advisor, h_secretary, h_admin):
    r = client.post("/api/schedule/events", headers=h_advisor, json={
        "title": "个人 · 仅本人可见案例",
        "starts_at": "2026-12-21T12:00:00", "ends_at": "2026-12-21T13:00:00",
        "category": "personal", "location": "家", "note": "私人事务",
    })
    assert r.status_code == 200, r.text
    ev = r.json()
    assert ev["visibility"] == "self" and ev["source"] == "manual"
    assert ev["editable"] is True

    # 本人能看到
    assert "个人 · 仅本人可见案例" in _titles(client, h_advisor)
    # 秘书（有 view_all）、管理员、其他成员都看不到别人的个人日程
    for h in (h_secretary, h_admin):
        assert "个人 · 仅本人可见案例" not in _titles(client, h)
        all_items = client.get("/api/schedule/events?scope=all", headers=h).json()["items"]
        assert all(e["id"] != ev["id"] for e in all_items)
    # 秘书与管理员都不能改/删别人的个人日程
    payload = {"title": "强改", "starts_at": ev["starts_at"], "ends_at": ev["ends_at"]}
    assert client.put(f"/api/schedule/events/{ev['id']}", headers=h_secretary, json=payload).status_code == 403
    assert client.delete(f"/api/schedule/events/{ev['id']}", headers=h_secretary).status_code == 403
    assert client.delete(f"/api/schedule/events/{ev['id']}", headers=h_admin).status_code == 403
    # 本人可以改、可以删
    up = client.put(f"/api/schedule/events/{ev['id']}", headers=h_advisor, json={
        **payload, "title": "个人 · 改标题", "visibility": "self",
    })
    assert up.status_code == 200 and up.json()["title"] == "个人 · 改标题"
    assert client.delete(f"/api/schedule/events/{ev['id']}", headers=h_advisor).status_code == 200


def test_manual_create_cannot_publish_shared_or_assign_other(client, h_advisor, h_secretary):
    base = {"title": "越权", "starts_at": "2026-12-23T10:00:00", "ends_at": "2026-12-23T11:00:00"}
    # 指定别人（哪怕是秘书）
    for h in (h_advisor, h_secretary):
        r = client.post("/api/schedule/events", headers=h, json={**base, "owner_id": "emp_other"})
        assert r.status_code == 403
        # 手工发布全员
        r2 = client.post("/api/schedule/events", headers=h, json={**base, "visibility": "company"})
        assert r2.status_code == 403, r2.text


def test_admin_imports_shared_excel_with_row_validation(client, h_admin, h_advisor, h_secretary):
    data = _xlsx([
        ["共享导入 · 周一晨会", "2026-12-21 09:30", "2026-12-21 11:00", "否", "会议", "会议室 A", "全体参加"],
        ["共享导入 · 公司开放日", "2026-12-26", "", "是", "工作", "中环办公室", ""],
        ["共享导入 · 结束早于开始", "2026-12-22 10:00", "2026-12-22 09:00", "否", "工作", "", ""],
        ["", "2026-12-22 10:00", "2026-12-22 11:00", "否", "工作", "", ""],
        ["共享导入 · 时间乱填", "下周一上午", "", "否", "工作", "", ""],
    ])
    r = _upload(client, h_admin, data)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["added"] == 2
    assert d["total"] == 5
    assert [s["row"] for s in d["skipped"]] == [4, 5, 6]
    reasons = " / ".join(s["reason"] for s in d["skipped"])
    assert "结束时间" in reasons and "标题为空" in reasons and "开始时间无法识别" in reasons

    # 全体成员可见（顾问、秘书都能看到），且对成员只读
    for h in (h_advisor, h_secretary):
        items = client.get("/api/schedule/events?start=2026-12-21&end=2026-12-28", headers=h).json()["items"]
        got = {e["title"]: e for e in items}
        assert "共享导入 · 周一晨会" in got and "共享导入 · 公司开放日" in got
        ev = got["共享导入 · 周一晨会"]
        assert ev["visibility"] == "company" and ev["source"] == "import"
        assert ev["category"] == "meeting" and ev["location"] == "会议室 A"
        assert ev["editable"] is False
        allday = got["共享导入 · 公司开放日"]
        assert allday["all_day"] == 1
        assert allday["starts_at"] == "2026-12-26T00:00:00"
        assert allday["ends_at"] == "2026-12-27T00:00:00"
        # 成员改不了共享日程
        assert client.put(f"/api/schedule/events/{ev['id']}", headers=h, json={
            "title": "成员强改", "starts_at": ev["starts_at"], "ends_at": ev["ends_at"],
        }).status_code == 403

    # 非管理员不能用共享日程的管理接口
    for h in (h_advisor, h_secretary):
        assert client.get("/api/schedule/shared", headers=h).status_code == 403
        assert client.get("/api/schedule/shared/template", headers=h).status_code == 403
        assert _upload(client, h, data, replace="0").status_code == 403
        assert client.delete(f"/api/schedule/shared/{ev['id']}", headers=h).status_code == 403


def test_import_replace_and_template(client, h_admin, h_advisor):
    # 先有一条个人日程
    personal = client.post("/api/schedule/events", headers=h_advisor, json={
        "title": "个人 · 替换导入时保留", "starts_at": "2026-12-24T12:00:00",
        "ends_at": "2026-12-24T13:00:00",
    }).json()

    a = _upload(client, h_admin, _xlsx([["替换批次 A · 旧共享", "2026-12-24 09:00", "2026-12-24 10:00", "否", "工作", "", ""]]))
    assert a.status_code == 200 and a.json()["added"] == 1
    b = _upload(client, h_admin, _xlsx([["替换批次 B · 新共享", "2026-12-24 15:00", "2026-12-24 16:00", "否", "培训", "", ""]]))
    assert b.status_code == 200
    assert b.json()["replaced"] == 1

    titles = _titles(client, h_advisor, "2026-12-24", "2026-12-25")
    assert "替换批次 B · 新共享" in titles
    assert "替换批次 A · 旧共享" not in titles
    assert "个人 · 替换导入时保留" in titles, "覆盖导入不能影响成员的个人日程"
    assert "共享导入 · 周一晨会" not in _titles(client, h_advisor, "2026-12-21", "2026-12-28")

    # 模板可下载且可被 openpyxl 打开
    tpl = client.get("/api/schedule/shared/template", headers=h_admin)
    assert tpl.status_code == 200
    assert XLSX_MIME in tpl.headers["content-type"]
    from openpyxl import load_workbook
    wb = load_workbook(BytesIO(tpl.content))
    ws = wb.worksheets[0]
    assert [c.value for c in ws[1]] == ["标题", "开始时间", "结束时间", "全天", "类型", "地点", "备注"]
    assert "填写说明" in wb.sheetnames
    # 模板本身可以原样导入（两条示例都有效）
    imp = _upload(client, h_admin, tpl.content, name="template.xlsx", replace="0")
    assert imp.status_code == 200 and imp.json()["added"] == 2, imp.text


def test_delete_shared_event_admin_only(client, h_admin, h_advisor):
    r = _upload(client, h_admin, _xlsx([["待删除共享 · 管理员操作", "2026-12-25 09:00", "2026-12-25 10:00", "否", "工作", "", ""]]))
    assert r.status_code == 200
    items = client.get("/api/schedule/shared", headers=h_admin).json()["items"]
    target = [e for e in items if e["title"] == "待删除共享 · 管理员操作"][0]
    assert client.delete(f"/api/schedule/shared/{target['id']}", headers=h_advisor).status_code == 403
    ok = client.delete(f"/api/schedule/shared/{target['id']}", headers=h_admin)
    assert ok.status_code == 200 and ok.json()["ok"] is True
    assert "待删除共享 · 管理员操作" not in _titles(client, h_advisor, "2026-12-25", "2026-12-26")


def test_bad_excel_files_are_rejected_with_clear_message(client, h_admin):
    # 旧版 .xls 的 OLE 文件头
    r = _upload(client, h_admin, b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64, name="old.xls")
    assert r.status_code == 400
    assert "另存为 .xlsx" in r.json()["detail"]
    # 不是 Excel 的乱码
    r2 = _upload(client, h_admin, b"not an excel file at all", name="bad.xlsx")
    assert r2.status_code == 400
    assert "无法读取" in r2.json()["detail"]
    # 缺少必要表头
    r3 = _upload(client, h_admin, _xlsx([["只有备注"]], headers=False), name="nohead.xlsx")
    assert r3.status_code == 400
    assert "表头" in r3.json()["detail"]
    # 全部行都无效时不会清空已有数据（replace=1 也不清）
    r4 = _upload(client, h_admin, _xlsx([["", "2026-12-25 09:00", "", "否", "", "", ""]]), replace="1")
    assert r4.status_code == 200
    assert r4.json()["added"] == 0 and r4.json()["skipped"][0]["row"] == 2
