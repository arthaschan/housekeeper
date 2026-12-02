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


@router.post("/briefs")
def generate(body: GenerateIn, request: Request, user: User = Depends(current_user)):
    require(user, "intel.generate")
    return mod.generate(user, brief_date=body.brief_date, focus=body.focus)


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
