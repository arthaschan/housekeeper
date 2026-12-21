"""个人日程 Excel 导入 + 手机日历订阅（ICS 只读 feed）。"""
from __future__ import annotations

from io import BytesIO

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _xlsx(rows) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["标题", "开始时间", "结束时间", "全天", "类型", "地点", "备注"])
    for r in rows:
        ws.append(r)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _personal_import(client, headers, rows, replace: str = "0", name: str = "personal.xlsx"):
    return client.post(
        "/api/schedule/import",
        headers=headers,
        files={"file": (name, _xlsx(rows), XLSX_MIME)},
        data={"replace": replace},
    )


def _titles(client, headers, start="2026-12-21", end="2027-01-10") -> set[str]:
    r = client.get(f"/api/schedule/events?start={start}&end={end}", headers=headers)
    assert r.status_code == 200, r.text
    return {e["title"] for e in r.json()["items"]}


def _shared_import(client, headers, rows, replace: str = "0"):
    return client.post(
        "/api/schedule/shared/import",
        headers=headers,
        files={"file": ("shared.xlsx", _xlsx(rows), XLSX_MIME)},
        data={"replace": replace},
    )


def _feed(client, url: str):
    path = url.split("://", 1)[1].split("/", 1)[1]
    return client.get("/" + path)


# ---------------------------------------------------------------- 个人 Excel 导入
def test_personal_import_only_visible_to_self_and_replace_keeps_others(client, h_admin, h_secretary, h_advisor):
    data = [
        ["个人导入 · 客户回访 A", "2026-12-22 10:00", "2026-12-22 11:00", "否", "客户", "福田", "带资料"],
        ["个人导入 · 体检复查", "2026-12-23", "", "是", "私人", "医院", ""],
        ["个人导入 · 时间乱填", "明天上午", "", "否", "工作", "", ""],
    ]
    r = _personal_import(client, h_advisor, data)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["scope"] == "personal" and d["added"] == 2 and d["total"] == 3
    assert [s["row"] for s in d["skipped"]] == [4]

    assert {"个人导入 · 客户回访 A", "个人导入 · 体检复查"} <= _titles(client, h_advisor)
    # 其他任何角色（含秘书与管理员）都看不到别人的个人日程
    for h in (h_secretary, h_admin):
        assert "个人导入 · 客户回访 A" not in _titles(client, h)
        all_items = client.get("/api/schedule/events?scope=all", headers=h).json()["items"]
        assert all(e["title"] != "个人导入 · 客户回访 A" for e in all_items)

    # 个人日程模板：普通成员也能下载，且表名与说明是「个人日程」
    tpl = client.get("/api/schedule/template", headers=h_advisor)
    assert tpl.status_code == 200 and XLSX_MIME in tpl.headers["content-type"]
    from openpyxl import load_workbook
    wb = load_workbook(BytesIO(tpl.content))
    assert "个人日程" in wb.sheetnames and "填写说明" in wb.sheetnames
    assert client.get("/api/schedule/template").status_code == 401

    # 手工创建的个人日程不受「清空我此前导入的个人日程」影响
    manual = client.post("/api/schedule/events", headers=h_advisor, json={
        "title": "个人手工 · 保留", "starts_at": "2026-12-24T12:00:00", "ends_at": "2026-12-24T13:00:00",
    })
    assert manual.status_code == 200
    # 管理员导入一条共享日程，同样不能被成员的个人覆盖导入清掉
    shared = _shared_import(client, h_admin, [["个人导入测试 · 共享保留", "2026-12-24 09:00", "2026-12-24 10:00", "否", "工作", "", ""]])
    assert shared.status_code == 200 and shared.json()["added"] == 1

    r2 = _personal_import(client, h_advisor, [
        ["个人导入 · 新批次", "2026-12-25 10:00", "2026-12-25 11:00", "否", "工作", "", ""],
    ], replace="1")
    assert r2.status_code == 200
    assert r2.json()["added"] == 1 and r2.json()["replaced"] == 2
    t = _titles(client, h_advisor, "2026-12-21", "2026-12-28")
    assert "个人导入 · 新批次" in t and "个人手工 · 保留" in t
    assert "个人导入 · 客户回访 A" not in t and "个人导入 · 体检复查" not in t
    assert "个人导入测试 · 共享保留" in t, "个人覆盖导入不能影响共享日程"

    # 无效文件与越权
    bad = client.post("/api/schedule/import", headers=h_advisor,
                      files={"file": ("bad.xlsx", b"not excel", XLSX_MIME)}, data={"replace": "0"})
    assert bad.status_code == 400
    assert client.post("/api/schedule/import", files={"file": ("a.xlsx", _xlsx([]), XLSX_MIME)}).status_code == 401


# ---------------------------------------------------------------- ICS 订阅
def test_feed_link_contains_shared_and_own_personal_only(client, h_admin, h_secretary, h_advisor):
    assert _shared_import(client, h_admin, [
        ["订阅 · 全员晨会", "2026-12-24 09:00", "2026-12-24 10:00", "否", "会议", "会议室 A", "全员"],
    ]).status_code == 200
    assert _personal_import(client, h_advisor, [
        ["订阅 · 顾问个人拜访", "2026-12-24 14:00", "2026-12-24 15:00", "否", "客户", "福田", "备注一"],
    ]).status_code == 200
    assert _personal_import(client, h_secretary, [
        ["订阅 · 秘书私人事务", "2026-12-24 16:00", "2026-12-24 17:00", "否", "私人", "", ""],
    ]).status_code == 200

    link = client.get("/api/schedule/calendar-link", headers=h_advisor)
    assert link.status_code == 200, link.text
    info = link.json()
    assert "/api/calendar/feed/" in info["url"] and info["url"].endswith(".ics")
    assert info["webcal_url"].startswith("webcal://")
    assert info["shared"] >= 1 and info["personal"] >= 1

    # 订阅端点不需要登录头（手机日历客户端不会带）
    r = _feed(client, info["url"])
    assert r.status_code == 200, r.text
    assert "text/calendar" in r.headers["content-type"]
    assert "no-store" in r.headers["cache-control"]
    assert "noindex" in r.headers["x-robots-tag"]
    body = r.text
    assert body.startswith("BEGIN:VCALENDAR\r\n") and body.rstrip().endswith("END:VCALENDAR")
    assert "X-WR-TIMEZONE:Asia/Shanghai" in body
    assert "SUMMARY:【共享】订阅 · 全员晨会" in body
    assert "订阅 · 顾问个人拜访" in body
    assert "订阅 · 秘书私人事务" not in body, "feed 绝不能出现别人的个人日程"
    # 北京时间 09:00 → UTC 01:00
    assert "DTSTART:20261224T010000Z" in body and "DTEND:20261224T020000Z" in body
    assert "LOCATION:会议室 A" in body

    # 改标题：UID 不变、标题更新；删除后从 feed 消失
    items = client.get("/api/schedule/events?scope=mine&start=2026-12-24&end=2026-12-25", headers=h_advisor).json()["items"]
    ev = [e for e in items if e["title"] == "订阅 · 顾问个人拜访"][0]
    uid_line = f"UID:{ev['id']}@yunzhou"
    assert uid_line in body
    up = client.put(f"/api/schedule/events/{ev['id']}", headers=h_advisor, json={
        "title": "订阅 · 顾问个人拜访（改）", "starts_at": ev["starts_at"], "ends_at": ev["ends_at"],
        "category": "client", "location": "福田", "note": "备注一", "visibility": "self",
    })
    assert up.status_code == 200, up.text
    body2 = _feed(client, info["url"]).text
    assert uid_line in body2 and "SUM" in body2 and "· 顾问个人拜访（改）" in body2
    assert client.delete(f"/api/schedule/events/{ev['id']}", headers=h_advisor).status_code == 200
    body3 = _feed(client, info["url"]).text
    assert uid_line not in body3 and "顾问个人拜访" not in body3
    # 共享日程仍在
    assert "订阅 · 全员晨会" in body3


def test_feed_all_day_uses_date_value(client, h_advisor):
    r = _personal_import(client, h_advisor, [
        ["订阅 · 全天培训", "2026-12-26", "", "是", "培训", "深圳", ""],
    ])
    assert r.status_code == 200 and r.json()["added"] == 1
    body = _feed(client, client.get("/api/schedule/calendar-link", headers=h_advisor).json()["url"]).text
    assert "SUMMARY:订阅 · 全天培训" in body
    assert "DTSTART;VALUE=DATE:20261226" in body and "DTEND;VALUE=DATE:20261227" in body


def test_feed_reset_invalidates_old_link_and_bad_tokens_are_404(client, h_advisor, h_secretary):
    a = client.get("/api/schedule/calendar-link", headers=h_advisor).json()["url"]
    b = client.get("/api/schedule/calendar-link", headers=h_secretary).json()["url"]
    assert a != b, "每个成员应有各自独立的订阅链接"
    # 再次获取保持同一个 token（不会每次刷新都变）
    assert client.get("/api/schedule/calendar-link", headers=h_advisor).json()["url"] == a

    new = client.post("/api/schedule/calendar-link/reset", headers=h_advisor)
    assert new.status_code == 200, new.text
    new_url = new.json()["url"]
    assert new_url != a
    assert _feed(client, a).status_code == 404, "重置后旧链接必须立即失效"
    assert _feed(client, new_url).status_code == 200
    assert client.post("/api/schedule/calendar-link/reset").status_code == 401
    assert client.get("/api/calendar/feed/not-a-real-token-0123456789abcdef.ics").status_code == 404
    assert client.get("/api/calendar/feed/whatever.txt").status_code == 404
    # 重置的只是自己的链接，别人的不受影响
    assert _feed(client, b).status_code == 200


def test_export_ics_requires_login_and_never_leaks_others(client, h_advisor, h_secretary):
    assert client.get("/api/schedule/export.ics").status_code == 401
    assert _personal_import(client, h_secretary, [
        ["导出 · 秘书私密日程", "2026-12-27 09:00", "2026-12-27 10:00", "否", "私人", "", ""],
    ]).status_code == 200
    r = client.get("/api/schedule/export.ics", headers=h_advisor)
    assert r.status_code == 200 and "text/calendar" in r.headers["content-type"]
    assert "attachment" in r.headers["content-disposition"]
    assert r.text.startswith("BEGIN:VCALENDAR")
    assert "导出 · 秘书私密日程" not in r.text
    assert "订阅 · 全员晨会" in r.text


def test_ics_builder_escaping_folding_and_multiday_allday():
    from app.modules.ics import build_calendar, fold_line

    long_title = "超长标题测试，" * 12 + "带分号;反斜杠\\和换行\n第二行"
    events = [
        {
            "id": "evt_demo1", "title": long_title, "starts_at": "2026-12-28T09:30:00",
            "ends_at": "2026-12-28T10:30:00", "all_day": 0, "location": "A, B; C",
            "category": "meeting", "note": "第一行\n第二行", "visibility": "company",
            "updated_at": "2026-12-20T08:00:00",
        },
        {
            "id": "evt_demo2", "title": "两天会议", "starts_at": "2026-12-29T00:00:00",
            "ends_at": "2026-12-31T00:00:00", "all_day": 1, "location": "", "category": "meeting",
            "note": "", "visibility": "self", "updated_at": "2026-12-20T08:00:00",
        },
    ]
    body = build_calendar(events)
    raw_lines = body.split("\r\n")
    # 每行字节数 ≤ 75，且没有从 UTF-8 字符中间截断（换行都是合法文本）
    assert all(len(line.encode("utf-8")) <= 75 for line in raw_lines if line)
    unfolded = body.replace("\r\n ", "")
    assert "LOCATION:A\\, B\\; C" in unfolded
    assert "DESCRIPTION:第一行\\n第二行\\n共享日程 · 会议\\n地点：A\\, B\\; C" in unfolded
    assert "SUMMARY:【共享】超长标题测试" in unfolded
    assert "带分号\\;反斜杠\\\\和换行\\n第二行" in unfolded
    assert "DTSTART;VALUE=DATE:20261229" in unfolded and "DTEND;VALUE=DATE:20261231" in unfolded
    assert "UID:evt_demo1@yunzhou" in unfolded
    # 时间戳：UTC，且 LAST-MODIFIED 正确从北京时间换算
    assert "LAST-MODIFIED:20261220T000000Z" in unfolded
    # 折行函数本身：折行后再展开与原串一致
    long_line = "SUMMARY:" + "中文标题" * 40
    folded = fold_line(long_line)
    assert folded.replace("\r\n ", "") == long_line
    assert all(len(l.encode("utf-8")) <= 75 for l in folded.split("\r\n"))
