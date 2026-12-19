"""日程与任务接口。隐私规则在模块层，这里只做参数转换。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.core.security import User, require, require_admin
from app.modules import schedule as mod
from app.modules.schedule_excel import (
    MAX_IMPORT_BYTES,
    XLSX_MIME,
    build_template,
    parse_workbook,
)
from app.routers.deps import client_ip, current_user

router = APIRouter(prefix="/api/schedule", tags=["schedule"])


class EventIn(BaseModel):
    title: str
    starts_at: str
    ends_at: str
    owner_id: str = ""
    visibility: str = "self"
    category: str = "work"
    location: str = ""
    note: str = ""
    all_day: bool = False
    status: str = "active"


class TaskIn(BaseModel):
    title: str
    owner_id: str = ""
    note: str = ""
    due_date: str = ""
    priority: str = "normal"


@router.get("/events")
def events(start: str = "", end: str = "", scope: str = "auto", user: User = Depends(current_user)):
    require(user, "schedule.write")
    return {
        "items": mod.list_events(user, start=start, end=end, scope=scope),
        "can_view_all": mod.can_view_all(user),
        "can_assign": mod.can_assign(user),
        "can_publish": mod.can_publish(user),
        "people": mod.colleague_options(user),
    }


# ---------------- 共享日程：仅系统管理员在后台用 Excel 批量导入与维护 ----------------
@router.get("/shared")
def shared_list(user: User = Depends(current_user)):
    require_admin(user)
    return mod.list_shared_events(user)


@router.get("/shared/template")
def shared_template(user: User = Depends(current_user)):
    require_admin(user)
    return Response(
        content=build_template(),
        media_type=XLSX_MIME,
        headers={"Content-Disposition": 'attachment; filename="shared-schedule-template.xlsx"'},
    )


@router.post("/shared/import")
async def shared_import(
    request: Request,
    file: UploadFile = File(...),
    replace: str = Form("0"),
    user: User = Depends(current_user),
):
    require_admin(user)
    data = await file.read(MAX_IMPORT_BYTES + 1)
    if len(data) > MAX_IMPORT_BYTES:
        raise ValueError("文件超过 5MB，请拆分后再导入")
    parsed = await run_in_threadpool(parse_workbook, data)
    do_replace = str(replace).strip().lower() in ("1", "true", "yes", "on")
    return await run_in_threadpool(
        mod.import_shared_events,
        user,
        parsed,
        replace=do_replace,
        filename=file.filename or "",
        ip=client_ip(request),
    )


@router.delete("/shared/{eid}")
def shared_delete(eid: str, request: Request, user: User = Depends(current_user)):
    require_admin(user)
    mod.delete_shared_event(user, eid, ip=client_ip(request))
    return {"ok": True}


@router.post("/events")
def create_event(body: EventIn, request: Request, user: User = Depends(current_user)):
    require(user, "schedule.write")
    return mod.create_event(user, body.model_dump(), ip=client_ip(request))


@router.put("/events/{eid}")
def update_event(eid: str, body: EventIn, request: Request, user: User = Depends(current_user)):
    require(user, "schedule.write")
    return mod.update_event(user, eid, body.model_dump(), ip=client_ip(request))


@router.delete("/events/{eid}")
def delete_event(eid: str, request: Request, user: User = Depends(current_user)):
    require(user, "schedule.write")
    mod.delete_event(user, eid, ip=client_ip(request))
    return {"ok": True}


@router.get("/tasks")
def tasks(scope: str = "auto", include_done: bool = False, user: User = Depends(current_user)):
    require(user, "schedule.write")
    return {"items": mod.list_tasks(user, scope=scope, include_done=include_done)}


@router.post("/tasks")
def create_task(body: TaskIn, request: Request, user: User = Depends(current_user)):
    require(user, "schedule.write")
    return mod.create_task(user, body.model_dump(), ip=client_ip(request))


@router.post("/tasks/{tid}/toggle")
def toggle_task(tid: str, user: User = Depends(current_user)):
    require(user, "schedule.write")
    return mod.toggle_task(user, tid)
