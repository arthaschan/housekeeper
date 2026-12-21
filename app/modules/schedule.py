"""日程与任务：隐私规则落在这里，而不是界面里。

日程分两类（对应业务要求）：
1. 共享日程：管理员在后台用 Excel 批量导入（source='import'、visibility='company'），
   全体成员可见、只读；只有管理员能在后台维护（修改/删除/重新导入）。
2. 个人日程：成员自己创建或自己用 Excel 导入（source='manual' 或 'import'、visibility='self'），
   仅本人可见。「仅本人可见」是硬规则：列表、详情、改、删都不会让任何人（包括管理员）
   看到别人的个人日程。

任务仍按原规则：自己的与指派给自己的；秘书/领导可以派任务。

手机日历订阅：每个成员一条私有只读订阅链接（calendar_feed.token 即凭证），
订阅内容 = 共享日程 ∪ 该成员自己的个人日程，绝不包含别人的个人日程。
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone

from app.core.security import User, audit, load_user
from app.db import delete, insert, new_id, now_iso, q, q1, tx, update

_CST = timezone(timedelta(hours=8))

#: 手机订阅返回的时间窗口：过去 30 天 ~ 未来 365 天，避免长期使用后文件无限增长
FEED_DAYS_BACK = 30
FEED_DAYS_AHEAD = 365

CATEGORIES = ["work", "meeting", "training", "client", "personal"]


def can_view_all(user: User) -> bool:
    return user.can("schedule.view_all")


def can_assign(user: User) -> bool:
    return user.can("schedule.create_for_others")


def can_publish(user: User) -> bool:
    return user.can("schedule.publish")


def _visible_clause(user: User) -> tuple[str, list]:
    """共享日程（全员可见）+ 自己的个人日程；别人的个人日程任何人都看不到。"""
    return (
        "e.tenant_id = ? AND (e.visibility = 'company' OR e.owner_id = ?)",
        [user.tenant_id, user.id],
    )


def list_events(user: User, *, start: str = "", end: str = "", scope: str = "auto") -> list[dict]:
    """scope：auto=共享+自己的；shared=只看共享；mine=只看自己的个人日程；all=同 auto（需 view_all）。

    注意：即使 scope=all 也不会返回别人的个人日程——「仅本人可见」优先于查看全部。
    """
    params: list
    if scope == "shared":
        where, params = "e.tenant_id = ? AND e.visibility = 'company'", [user.tenant_id]
    elif scope == "mine":
        where = "e.tenant_id = ? AND e.owner_id = ? AND e.visibility = 'self'"
        params = [user.tenant_id, user.id]
    elif scope == "all":
        if not can_view_all(user):
            raise PermissionError("无权查看全部日程")
        where, params = _visible_clause(user)
    else:
        where, params = _visible_clause(user)

    sql = (
        "SELECT e.*, o.name AS owner_name, c.name AS creator_name, "
        "       (e.owner_id = ?) AS is_mine "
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
    if row.get("visibility") == "company":
        # 共享日程只能由管理员在后台维护
        return user.can("admin.all")
    return row["owner_id"] == user.id


def _validate(starts_at: str, ends_at: str) -> None:
    if not starts_at or not ends_at:
        raise ValueError("开始与结束时间都要填")
    if ends_at <= starts_at:
        raise ValueError("结束时间必须晚于开始时间")


def create_event(user: User, payload: dict, ip: str = "") -> dict:
    """成员新建日程：一律为个人日程（仅本人可见）。"""
    owner_id = (payload.get("owner_id") or user.id).strip()
    if owner_id != user.id:
        raise PermissionError("只能给自己创建个人日程；共享日程请由管理员在后台批量导入")
    visibility = payload.get("visibility") or "self"
    if visibility != "self":
        raise PermissionError("共享日程请由管理员在后台通过 Excel 批量导入")

    starts_at = (payload.get("starts_at") or "").strip()
    ends_at = (payload.get("ends_at") or "").strip()
    _validate(starts_at, ends_at)
    cat = payload.get("category") or "work"
    if cat not in CATEGORIES:
        cat = "work"

    eid = new_id("evt")
    now = now_iso()
    insert(
        "calendar_event",
        {
            "id": eid, "tenant_id": user.tenant_id, "owner_id": user.id,
            "created_by": user.id,
            "title": (payload.get("title") or "").strip() or "未命名日程",
            "starts_at": starts_at, "ends_at": ends_at,
            "all_day": 1 if payload.get("all_day") else 0,
            "location": payload.get("location") or "",
            "category": cat,
            "note": payload.get("note") or "",
            "visibility": "self", "status": "active",
            "source": "manual", "batch_id": "",
            "created_at": now, "updated_at": now,
        },
    )
    audit(user, "schedule.create", resource_type="calendar", resource_id=eid,
          detail={"title": payload.get("title"), "visibility": "self"}, ip=ip)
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
    visible = row["owner_id"] == user.id or row["visibility"] == "company"
    if not visible:
        raise PermissionError("无权查看该日程")
    row["editable"] = _editable(user, row)
    return row


def update_event(user: User, eid: str, payload: dict, ip: str = "") -> dict:
    row = get_event(user, eid)
    if not row["editable"]:
        if row["visibility"] == "company":
            raise PermissionError("共享日程只能由管理员在后台维护")
        raise PermissionError("只能修改自己的个人日程")

    shared = row["visibility"] == "company"
    owner_id = row["owner_id"] if shared else (payload.get("owner_id") or row["owner_id"]).strip()
    if owner_id != row["owner_id"]:
        raise PermissionError("日程不能改派给他人；共享日程请由管理员在后台批量导入")
    if not shared and payload.get("visibility") == "company":
        raise PermissionError("共享日程请由管理员在后台通过 Excel 批量导入")

    starts_at = (payload.get("starts_at") or row["starts_at"]).strip()
    ends_at = (payload.get("ends_at") or row["ends_at"]).strip()
    _validate(starts_at, ends_at)
    cat = payload.get("category") or row["category"]
    if cat not in CATEGORIES:
        cat = row["category"] if row["category"] in CATEGORIES else "work"

    update(
        "calendar_event", {"id": eid},
        {
            "title": (payload.get("title") or row["title"]).strip(),
            "starts_at": starts_at, "ends_at": ends_at,
            "all_day": 1 if payload.get("all_day", row["all_day"]) else 0,
            "location": payload.get("location", row["location"]),
            "category": cat,
            "note": payload.get("note", row["note"]),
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
        if row["visibility"] == "company":
            raise PermissionError("共享日程只能由管理员在后台维护")
        raise PermissionError("只能删除自己的个人日程")
    delete("calendar_event", {"id": eid})
    audit(user, "schedule.delete", resource_type="calendar", resource_id=eid,
          detail={"title": row["title"]}, risk="medium", ip=ip)


# ---------------------------------------------------------------- 共享日程（管理员后台 Excel 导入）
def list_shared_events(user: User) -> dict:
    """管理后台：全部共享日程（含早期全员可见的与 Excel 导入的）。"""
    if not user.is_admin:
        raise PermissionError("只有系统管理员可以管理共享日程")
    rows = q(
        "SELECT e.*, o.name AS owner_name FROM calendar_event e "
        " LEFT JOIN employee o ON o.id = e.owner_id "
        " WHERE e.tenant_id = ? AND e.visibility = 'company' "
        " ORDER BY e.starts_at DESC",
        (user.tenant_id,),
    )
    batches: dict[str, dict] = {}
    for r in rows:
        r["editable"] = True
        b = r.get("batch_id") or ""
        if r.get("source") == "import" and b:
            info = batches.setdefault(
                b, {"batch_id": b, "count": 0, "created_at": r.get("created_at") or ""}
            )
            info["count"] += 1
    return {
        "items": rows,
        "batches": sorted(batches.values(), key=lambda x: x["created_at"], reverse=True),
        "total": len(rows),
    }


def import_shared_events(
    user: User, parsed: dict, *, replace: bool = False, filename: str = "", ip: str = ""
) -> dict:
    """把解析好的行写入共享日程。replace=True 时先清空此前 Excel 导入的批次（不动个人日程）。"""
    if not user.is_admin:
        raise PermissionError("只有系统管理员可以导入共享日程")
    rows = parsed.get("rows") or []
    skipped = parsed.get("skipped") or []
    total = parsed.get("total", len(rows) + len(skipped))
    if not rows:
        # 没有一行有效时不删旧数据，避免一份坏表把已有共享日程清空
        return {"batch_id": "", "total": total, "added": 0, "replaced": 0, "skipped": skipped}

    batch_id = new_id("batch")
    now = now_iso()
    cols = (
        "id", "tenant_id", "owner_id", "created_by", "title", "starts_at", "ends_at",
        "all_day", "location", "category", "note", "visibility", "status",
        "source", "batch_id", "created_at", "updated_at",
    )
    values = [
        (
            new_id("evt"), user.tenant_id, user.id, user.id, r["title"],
            r["starts_at"], r["ends_at"], r["all_day"], r["location"], r["category"],
            r["note"], "company", "active", "import", batch_id, now, now,
        )
        for r in rows
    ]
    replaced = 0
    with tx() as c:
        if replace:
            replaced = c.execute(
                "DELETE FROM calendar_event WHERE tenant_id = ? AND source = 'import'",
                (user.tenant_id,),
            ).rowcount
        marks = ", ".join(["?"] * len(cols))
        c.executemany(f"INSERT INTO calendar_event ({', '.join(cols)}) VALUES ({marks})", values)

    audit(
        user, "schedule.import", resource_type="calendar", resource_id=batch_id,
        detail={
            "file": filename, "added": len(rows), "replaced": replaced,
            "skipped": len(skipped), "replace": bool(replace),
        },
        risk="medium", ip=ip,
    )
    return {
        "batch_id": batch_id,
        "total": total,
        "added": len(rows),
        "replaced": replaced,
        "skipped": skipped,
    }


def delete_shared_event(user: User, eid: str, ip: str = "") -> None:
    if not user.is_admin:
        raise PermissionError("只有系统管理员可以删除共享日程")
    row = q1(
        "SELECT * FROM calendar_event WHERE id = ? AND tenant_id = ?",
        (eid, user.tenant_id),
    )
    if not row:
        raise ValueError("日程不存在")
    if row["visibility"] != "company":
        raise PermissionError("只能删除共享日程；个人日程由本人管理")
    delete("calendar_event", {"id": eid})
    audit(user, "schedule.delete_shared", resource_type="calendar", resource_id=eid,
          detail={"title": row["title"]}, risk="medium", ip=ip)


# ---------------------------------------------------------------- 个人日程（成员本人 Excel 导入）
def import_personal_events(
    user: User, parsed: dict, *, replace: bool = False, filename: str = "", ip: str = ""
) -> dict:
    """成员导入自己的个人日程：visibility='self'、owner=本人，任何其他角色都看不到。

    replace=True 只清空本人此前用 Excel 导入的个人日程，不动手工创建的个人日程，
    也不会碰共享日程。
    """
    rows = parsed.get("rows") or []
    skipped = parsed.get("skipped") or []
    total = parsed.get("total", len(rows) + len(skipped))
    if not rows:
        # 没有一行有效时不删旧数据，避免一份坏表把已有日程清空
        return {"scope": "personal", "batch_id": "", "total": total, "added": 0, "replaced": 0, "skipped": skipped}

    batch_id = new_id("batch")
    now = now_iso()
    cols = (
        "id", "tenant_id", "owner_id", "created_by", "title", "starts_at", "ends_at",
        "all_day", "location", "category", "note", "visibility", "status",
        "source", "batch_id", "created_at", "updated_at",
    )
    values = [
        (
            new_id("evt"), user.tenant_id, user.id, user.id, r["title"],
            r["starts_at"], r["ends_at"], r["all_day"], r["location"], r["category"],
            r["note"], "self", "active", "import", batch_id, now, now,
        )
        for r in rows
    ]
    replaced = 0
    with tx() as c:
        if replace:
            replaced = c.execute(
                "DELETE FROM calendar_event WHERE tenant_id = ? AND owner_id = ? "
                "AND visibility = 'self' AND source = 'import'",
                (user.tenant_id, user.id),
            ).rowcount
        marks = ", ".join(["?"] * len(cols))
        c.executemany(f"INSERT INTO calendar_event ({', '.join(cols)}) VALUES ({marks})", values)

    audit(
        user, "schedule.import_personal", resource_type="calendar", resource_id=batch_id,
        detail={
            "file": filename, "added": len(rows), "replaced": replaced,
            "skipped": len(skipped), "replace": bool(replace),
        },
        ip=ip,
    )
    return {
        "scope": "personal",
        "batch_id": batch_id,
        "total": total,
        "added": len(rows),
        "replaced": replaced,
        "skipped": skipped,
    }


# ---------------------------------------------------------------- 手机日历订阅（只读 ICS）
def feed_events(
    user: User, *, now: datetime | None = None, days_back: int = FEED_DAYS_BACK, days_ahead: int = FEED_DAYS_AHEAD
) -> list[dict]:
    """订阅内容：共享日程（全体）∪ 本人个人日程；别人的个人日程绝不进入 feed。"""
    now = now or datetime.now(_CST)
    start = (now - timedelta(days=days_back)).strftime("%Y-%m-%dT%H:%M:%S")
    end = (now + timedelta(days=days_ahead)).strftime("%Y-%m-%dT%H:%M:%S")
    return q(
        "SELECT e.* FROM calendar_event e "
        " WHERE e.tenant_id = ? AND e.status = 'active' "
        "   AND (e.visibility = 'company' OR (e.owner_id = ? AND e.visibility = 'self')) "
        "   AND e.starts_at < ? AND e.ends_at >= ? "
        " ORDER BY e.starts_at",
        (user.tenant_id, user.id, end, start),
    )


def get_feed_token(user: User) -> str:
    """取当前成员的订阅令牌；没有就生成一条。"""
    row = q1(
        "SELECT token FROM calendar_feed WHERE employee_id = ? AND tenant_id = ?",
        (user.id, user.tenant_id),
    )
    if row and row.get("token"):
        return row["token"]
    return reset_feed_token(user)


def reset_feed_token(user: User, ip: str = "") -> str:
    """重置订阅令牌：旧链接立即失效，需要重新复制新链接。"""
    token = secrets.token_urlsafe(32)
    now = now_iso()
    with tx() as c:
        c.execute(
            "INSERT INTO calendar_feed (employee_id, tenant_id, token, created_at, rotated_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(employee_id) DO UPDATE SET "
            "token = excluded.token, rotated_at = excluded.rotated_at",
            (user.id, user.tenant_id, token, now, now),
        )
    audit(user, "schedule.feed_reset", resource_type="calendar", resource_id=user.id,
          detail={"rotated": True}, risk="medium", ip=ip)
    return token


def user_by_feed_token(token: str) -> User | None:
    """按订阅令牌找成员（无需登录）；令牌无效、成员停用都返回 None。"""
    token = (token or "").strip()
    if len(token) < 20:
        return None
    row = q1("SELECT employee_id FROM calendar_feed WHERE token = ?", (token,))
    if not row:
        return None
    return load_user(row["employee_id"])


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
