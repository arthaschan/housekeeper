"""工作台：今日日程、待办、模块概况、AI 对话框。"""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app import config
from app.core.security import User
from app.db import q, q1, scalar, today
from app.modules import intel, kb, proposal, schedule
from app.rag.answer import answer
from app.routers.deps import client_ip, current_user

router = APIRouter(prefix="/api", tags=["workbench"])


@router.get("/workbench")
def workbench(user: User = Depends(current_user)):
    day = today()
    start = f"{day}T00:00:00"
    end = (datetime.fromisoformat(day) + timedelta(days=1)).strftime("%Y-%m-%dT00:00:00")

    events = schedule.list_events(user, start=start, end=end)
    week_end = (datetime.fromisoformat(day) + timedelta(days=7)).strftime("%Y-%m-%dT00:00:00")
    upcoming = schedule.list_events(user, start=start, end=week_end)
    tasks = schedule.list_tasks(user)

    published = q(
        "SELECT id, brief_date, title, status FROM intel_brief WHERE tenant_id = ? "
        "AND status IN ('approved','published') ORDER BY brief_date DESC LIMIT 3",
        (user.tenant_id,),
    )
    my_proposals = proposal.list_for(user)[:3]
    stats = kb.stats(user.tenant_id)

    return {
        "today": day,
        "events_today": events,
        "events_week": upcoming,
        "tasks": tasks,
        "briefs": published,
        "proposals": my_proposals,
        "stats": {
            **stats,
            # 与列表口径一致：能看全部的人看到的就是全部
            "proposal_total": len(proposal.list_for(user)),
            "task_open": len(tasks),
        },
        "runtime": config.runtime_profile(),
        "intel_month": intel.month_stats(user.tenant_id),
        "greeting": _greeting(user),
    }


def _greeting(user: User) -> str:
    hour = datetime.now().hour
    if hour < 6:
        part = "夜深了"
    elif hour < 11:
        part = "早上好"
    elif hour < 14:
        part = "中午好"
    elif hour < 19:
        part = "下午好"
    else:
        part = "晚上好"
    return f"{part}，{user.name}"


class ChatIn(BaseModel):
    question: str
    mode: str = "auto"


@router.post("/chat")
def chat(body: ChatIn, request: Request, user: User = Depends(current_user)):
    qtext = (body.question or "").strip()
    if not qtext:
        return {"answer": "想问什么？可以直接问培训资料里的做法，也可以问某个客户场景怎么谈。",
                "citations": [], "refused": True, "status": "empty"}
    res = answer(user, qtext, kinds=["training"], ip=client_ip(request), source="workbench.chat")
    if res.get("refused"):
        res["hint"] = "可以换个问法，或到「培训知识库」看看已导入的讲义目录。"
    return res
