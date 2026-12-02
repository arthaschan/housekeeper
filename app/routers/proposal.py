"""保险方案制作接口。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app.core.security import User, require
from app.modules import proposal as mod
from app.routers.deps import client_ip, current_user

router = APIRouter(prefix="/api/proposals", tags=["proposal"])


class CreateIn(BaseModel):
    title: str = ""
    profile: dict


class SaveIn(BaseModel):
    content: str
    title: str = ""


class ReviewIn(BaseModel):
    approve: bool
    note: str = ""


@router.get("")
def list_proposals(status: str = "", user: User = Depends(current_user)):
    require(user, "proposal.read")
    return {"items": mod.list_for(user, status), "goals": mod.GOALS}


@router.post("")
def create(body: CreateIn, request: Request, user: User = Depends(current_user)):
    require(user, "proposal.generate")
    profile = body.profile or {}
    title = body.title.strip() or _auto_title(profile)
    return mod.create(user, title=title, profile=profile, ip=client_ip(request))


def _auto_title(profile: dict) -> str:
    name = profile.get("name") or "客户"
    goal = profile.get("goal") or "方案"
    return f"{name} · {goal}方案（草稿）"


@router.get("/{pid}")
def detail(pid: str, user: User = Depends(current_user)):
    require(user, "proposal.read")
    return mod.get(user, pid)


@router.put("/{pid}")
def save(pid: str, body: SaveIn, request: Request, user: User = Depends(current_user)):
    require(user, "proposal.generate")
    return mod.save_content(user, pid, body.content, body.title, ip=client_ip(request))


@router.post("/{pid}/submit")
def submit(pid: str, request: Request, user: User = Depends(current_user)):
    require(user, "proposal.generate")
    return mod.submit(user, pid, ip=client_ip(request))


@router.post("/{pid}/review")
def review(pid: str, body: ReviewIn, request: Request, user: User = Depends(current_user)):
    return mod.review(user, pid, approve=body.approve, note=body.note, ip=client_ip(request))


@router.post("/similar")
def similar(body: CreateIn, user: User = Depends(current_user)):
    require(user, "proposal.read")
    hits = mod.similar(user, body.profile, k=5)
    return {
        "items": [
            {"doc_id": h["doc_id"], "title": h["title"], "score": h["score"],
             "heading": h["heading"], "excerpt": h["text"][:180]}
            for h in hits
        ]
    }
