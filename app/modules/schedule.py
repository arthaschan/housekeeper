"""日程与任务：隐私规则落在这里，而不是界面里。

规则（对应王炎的要求）：
1. 每个人都能看到自己的日程；
2. 秘书、总经理、管理员可以给任何人排期，并发布「全员日程」；
3. 其余人只能编辑自己的，能看到秘书与领导发布的日程；
4. 能看全部 ≠ 能改全部：秘书能看到所有人的时间，但改不了别人自己建的私人事项。

第 4 条是刻意的：如果「可见」自动等于「可改」，隐私规则等于没有。
"""
from __future__ import annotations

from app.core.security import User, audit
from app.db import delete, insert, new_id, now_iso, q, q1, update

CATEGORIES = ["work", "meeting", "training", "client", "personal"]


def can_view_all(user: User) -> bool:
    return user.can("schedule.view_all")


def can_assign(user: User) -> bool:
    return user.can("schedule.create_for_others")


def can_publish(user: User) -> bool:
    return user.can("schedule.publish")


def _visible_clause(user: User) -> tuple[str, list]:
    if can_view_all(user):
        return "e.tenant_id = ?", [user.tenant_id]
    return (
        "e.tenant_id = ? AND (e.owner_id = ? OR e.visibility = 'company')",
        [user.tenant_id, user.id],
    )


def list_events(user: User, *, start: str = "", end: str = "", scope: str = "auto") -> list[dict]:
    """scope=mine 只看自己的；all 需要 view_all；auto 按角色给默认可见范围。"""
    params: list = []
    if scope == "mine":
        where = "e.tenant_id = ? AND e.owner_id = ?"
        params = [user.tenant_id, user.id]
    elif scope == "all":
        if not can_view_all(user):
            raise PermissionError("无权查看全部日程")
        where = "e.tenant_id = ?"
        params = [user.tenant_id]
        audit(user, "schedule.view_all", resource_type="calendar",
              detail={"start": start, "end": end}, risk="low")
    else:
        where, params = _visible_clause(user)

    sql = (
        "SELECT e.*, o.name AS owner_name, c.name AS creator_name, "
        "       (e.created_by = ?) AS is_mine "
        "  FROM calendar_event e "
        "  LEFT JOIN employee o ON o.id = e.owner_id "
        "  LEFT JOIN employee c ON c.id = e.created_by "
        f" WHERE {where} "
    )
    p = [user.id, *params]
    if start:
        sql += " AND e.starts_at >= ?"
        p.append(start)
    if end:
        sql += " AND e.starts_at < ?"
        p.append(end)
    sql += " ORDER BY e.starts_at"
    rows = q(sql, p)
    for r in rows:
        r["editable"] = _editable(user, r)
        r["is_mine"] = bool(r.get("is_mine"))
    return rows


def _editable(user: User, row: dict) -> bool:
    if user.can("admin.all"):
        return True
    if row["owner_id"] == user.id:
        return True
    # 代排的人可以改自己排的那条，但改不了别人自己建的
    return row.get("created_by") == user.id and can_assign(user)


def _validate(starts_at: str, ends_at: str) -> None:
    if not starts_at or not ends_at:
        raise ValueError("开始与结束时间都要填")
    if ends_at <= starts_at:
        raise ValueError("结束时间必须晚于开始时间")


def create_event(user: User, payload: dict, ip: str = "") -> dict:
    owner_id = (payload.get("owner_id") or user.id).strip()
    if owner_id != user.id and not can_assign(user):
        raise PermissionError("只有秘书、总经理或管理员可以替他人排期")
    visibility = payload.get("visibility") or "self"
    if visibility == "company" and not can_publish(user):
        raise PermissionError("只有秘书、总经理或管理员可以发布全员日程")

    starts_at = (payload.get("starts_at") or "").strip()
    ends_at = (payload.get("ends_at") or "").strip()
    _validate(starts_at, ends_at)

    eid = new_id("evt")
    now = now_iso()
    insert(
        "calendar_event",
        {
            "id": eid, "tenant_id": user.tenant_id, "owner_id": owner_id,
            "created_by": user.id,
            "title": (payload.get("title") or "").strip() or "未命名日程",
            "starts_at": starts_at, "ends_at": ends_at,
            "all_day": 1 if payload.get("all_day") else 0,
            "location": payload.get("location") or "",
            "category": payload.get("category") or "work",
            "note": payload.get("note") or "",
            "visibility": visibility, "status": "active",
            "created_at": now, "updated_at": now,
        },
    )
    audit(user, "schedule.create", resource_type="calendar", resource_id=eid,
          detail={"owner": owner_id, "title": payload.get("title"), "visibility": visibility},
          ip=ip)
    return get_event(user, eid)


def get_event(user: User, eid: str) -> dict:
    row = q1(
        "SELECT e.*, o.name AS owner_name FROM calendar_event e "
        " LEFT JOIN employee o ON o.id = e.owner_id "
        " WHERE e.id = ? AND e.tenant_id = ?",
        (eid, user.tenant_id),
    )
    if not row:
        raise ValueError("日程不存在")
    visible = (
        can_view_all(user) or row["owner_id"] == user.id or row["visibility"] == "company"
    )
    if not visible:
        raise PermissionError("无权查看该日程")
    row["editable"] = _editable(user, row)
    return row


def update_event(user: User, eid: str, payload: dict, ip: str = "") -> dict:
    row = get_event(user, eid)
    if not row["editable"]:
        raise PermissionError("只能修改自己创建或自己名下的日程")

    owner_id = (payload.get("owner_id") or row["owner_id"]).strip()
    if owner_id != row["owner_id"]:
        if not can_assign(user):
            raise PermissionError("只有秘书、总经理或管理员可以改派给他人")
    visibility = payload.get("visibility") or row["visibility"]
    if visibility == "company" and not can_publish(user):
        raise PermissionError("只有秘书、总经理或管理员可以发布全员日程")

    starts_at = (payload.get("starts_at") or row["starts_at"]).strip()
    ends_at = (payload.get("ends_at") or row["ends_at"]).strip()
    _validate(starts_at, ends_at)

    update(
        "calendar_event", {"id": eid},
        {
            "owner_id": owner_id,
            "title": (payload.get("title") or row["title"]).strip(),
            "starts_at": starts_at, "ends_at": ends_at,
            "all_day": 1 if payload.get("all_day", row["all_day"]) else 0,
            "location": payload.get("location", row["location"]),
            "category": payload.get("category") or row["category"],
            "note": payload.get("note", row["note"]),
            "visibility": visibility,
            "status": payload.get("status") or row["status"],
            "updated_at": now_iso(),
        },
    )
    audit(user, "schedule.update", resource_type="calendar", resource_id=eid,
          detail={"title": payload.get("title", row["title"])}, ip=ip)
    return get_event(user, eid)


def delete_event(user: User, eid: str, ip: str = "") -> None:
    row = get_event(user, eid)
    if not row["editable"]:
        raise PermissionError("只能删除自己创建或自己名下的日程")
    delete("calendar_event", {"id": eid})
    audit(user, "schedule.delete", resource_type="calendar", resource_id=eid,
          detail={"title": row["title"]}, risk="medium", ip=ip)


# ---------------------------------------------------------------- 任务
def list_tasks(user: User, *, scope: str = "auto", include_done: bool = False) -> list[dict]:
    if scope == "all":
        if not can_view_all(user):
            raise PermissionError("无权查看全部任务")
        where, params = "t.tenant_id = ?", [user.tenant_id]
    elif scope == "mine":
        where, params = "t.tenant_id = ? AND t.owner_id = ?", [user.tenant_id, user.id]
    else:
        where = "t.tenant_id = ? AND (t.owner_id = ? OR t.created_by = ?)"
        params = [user.tenant_id, user.id, user.id]
    sql = (
        "SELECT t.*, o.name AS owner_name FROM work_task t "
        " LEFT JOIN employee o ON o.id = t.owner_id "
        f" WHERE {where} "
    )
    if not include_done:
        sql += " AND t.status = 'open'"
    sql += " ORDER BY CASE t.priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END, t.due_date"
    rows = q(sql, params)
    for r in rows:
        r["editable"] = user.can("admin.all") or r["owner_id"] == user.id or (
            r["created_by"] == user.id and can_assign(user)
        )
    return rows


def create_task(user: User, payload: dict, ip: str = "") -> dict:
    owner_id = (payload.get("owner_id") or user.id).strip()
    if owner_id != user.id and not can_assign(user):
        raise PermissionError("只有秘书、总经理或管理员可以给他人派任务")
    tid = new_id("tsk")
    now = now_iso()
    insert(
        "work_task",
        {
            "id": tid, "tenant_id": user.tenant_id, "owner_id": owner_id,
            "created_by": user.id,
            "title": (payload.get("title") or "").strip() or "未命名任务",
            "note": payload.get("note") or "",
            "due_date": payload.get("due_date") or "",
            "priority": payload.get("priority") or "normal",
            "status": "open", "linked_event": payload.get("linked_event") or "",
            "created_at": now, "updated_at": now,
        },
    )
    audit(user, "task.create", resource_type="task", resource_id=tid,
          detail={"owner": owner_id, "title": payload.get("title")}, ip=ip)
    return q1("SELECT * FROM work_task WHERE id = ?", (tid,))


def toggle_task(user: User, tid: str) -> dict:
    row = q1("SELECT * FROM work_task WHERE id = ? AND tenant_id = ?", (tid, user.tenant_id))
    if not row:
        raise ValueError("任务不存在")
    editable = user.can("admin.all") or row["owner_id"] == user.id or (
        row["created_by"] == user.id and can_assign(user)
    )
    if not editable:
        raise PermissionError("只能修改自己的任务")
    new_status = "done" if row["status"] == "open" else "open"
    update("work_task", {"id": tid}, {"status": new_status, "updated_at": now_iso()})
    audit(user, "task.toggle", resource_type="task", resource_id=tid,
          detail={"status": new_status, "title": row["title"]})
    return q1("SELECT * FROM work_task WHERE id = ?", (tid,))


def colleague_options(user: User) -> list[dict]:
    """可代排的对象：只有具备代排权限的人才配看到完整名单。"""
    if not can_assign(user):
        return [{"id": user.id, "name": user.name, "title": user.title}]
    return [
        {"id": r["id"], "name": r["name"], "title": r.get("title") or ""}
        for r in q(
            "SELECT id, name, title FROM employee WHERE tenant_id = ? AND status = 'active' "
            "ORDER BY CASE role_code WHEN 'gm' THEN 0 WHEN 'secretary' THEN 1 ELSE 2 END, name",
            (user.tenant_id,),
        )
    ]
