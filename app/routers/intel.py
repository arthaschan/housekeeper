"""金融情报接口：来源台账、草稿、审核发布。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app.core.security import User, require
from app.modules import intel as mod
from app.routers.deps import client_ip, current_user

router = APIRouter(prefix="/api/intel", tags=["intel"])


class GenerateIn(BaseModel):
    brief_date: str = ""
    focus: str = ""
    refresh: bool = True


class CollectIn(BaseModel):
    days: int = 3


class SaveIn(BaseModel):
    content: str
    title: str = ""


class ReviewIn(BaseModel):
    publish: bool
    note: str = ""


class SourceIn(BaseModel):
    name: str
    url: str = ""
    kind: str = "media"
    note: str = ""


class ToggleIn(BaseModel):
    enabled: bool


@router.get("/briefs")
def briefs(user: User = Depends(current_user)):
    require(user, "intel.read")
    return {"items": mod.list_briefs(user), "month": mod.month_stats(user.tenant_id)}


@router.get("/today")
def today_brief(user: User = Depends(current_user)):
    """今天的简报。没有就现生成一份（定时任务没跑成时的兜底）。

    读者打开页面只发这一个请求：要么拿到稿子，要么拿到 null。
    前端不需要知道背后还有采集、模型、审核这些环节。
    """
    require(user, "intel.read")
    return {"brief": mod.ensure_today(user)}


@router.post("/briefs")
def generate(body: GenerateIn, request: Request, user: User = Depends(current_user)):
    require(user, "intel.generate")
    return mod.generate(user, brief_date=body.brief_date, focus=body.focus,
                        refresh=body.refresh)


@router.post("/collect")
def collect(body: CollectIn, user: User = Depends(current_user)):
    require(user, "intel.generate")
    return mod.collect_now(user, days=body.days)


@router.get("/items")
def items(on_date: str = "", limit: int = 60, raw: bool = False,
          user: User = Depends(current_user)):
    return mod.items_for(user, on_date=on_date, limit=limit, raw=raw)


@router.get("/briefs/{bid}")
def detail(bid: str, user: User = Depends(current_user)):
    require(user, "intel.read")
    return mod.get_brief(user, bid)


@router.put("/briefs/{bid}")
def save(bid: str, body: SaveIn, request: Request, user: User = Depends(current_user)):
    require(user, "intel.generate")
    return mod.save(user, bid, body.content, body.title)


@router.post("/briefs/{bid}/review")
def review(bid: str, body: ReviewIn, request: Request, user: User = Depends(current_user)):
    return mod.review(user, bid, publish=body.publish, note=body.note)


@router.get("/sources")
def sources(user: User = Depends(current_user)):
    require(user, "intel.read")
    return {"items": mod.list_sources(user.tenant_id)}


@router.post("/sources")
def add_source(body: SourceIn, user: User = Depends(current_user)):
    return mod.add_source(user, name=body.name, url=body.url, kind=body.kind, note=body.note)


@router.post("/sources/{sid}/toggle")
def toggle(sid: str, body: ToggleIn, user: User = Depends(current_user)):
    mod.toggle_source(user, sid, body.enabled)
    return {"ok": True}
