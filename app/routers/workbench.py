"""工作台：今日日程、待办、模块概况、AI 对话框。"""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app import config
from app.core.security import User
from app.db import q, q1, scalar, today
from app.modules import intel, kb, proposal, schedule
from app.qa_gate import run_qa
from app.rag.answer import answer
from app.rag.zh import detect_locale, localize, normalize_for_match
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
    locale: str = ""      # 界面语种：zh-hant 时即使提问是简体也用繁体作答


@router.post("/chat")
async def chat(body: ChatIn, request: Request, user: User = Depends(current_user)):
    qtext = (body.question or "").strip()
    want_hant = (body.locale or "").strip().lower() in ("zh-hant", "zh-hant-tw", "zh-tw")
    if not qtext:
        msg = localize("想问什么？可以直接问培训资料里的做法，也可以问今天的日程或情报。",
                       "zh-hant" if want_hant else "zh-hans")
        return {"answer": msg, "locale": "zh-hant" if want_hant else "zh-hans",
                "citations": [], "refused": True, "status": "empty"}
    locale = detect_locale(qtext)
    # 界面切到繁體时，简体提问也按繁体作答（粤语提问保持粤语）
    if want_hant and locale == "zh-hans":
        locale = "zh-hant"
    mode = _route_mode(body.mode, qtext)
    if mode == "intel":
        return _intel_reply(user, locale)
    if mode == "schedule":
        return _schedule_reply(user, locale)
    # 走问答闸门：专用线程池执行 + 限流排队，人再多也不占满普通接口的线程池
    res = await run_qa(answer, user, qtext, kinds=["training"], ip=client_ip(request),
                       source="workbench.chat", locale=locale)
    res["mode"] = "kb"
    if res.get("refused"):
        hint = "可以换个问法，或到「培训知识库」看看已导入的讲义目录。"
        if locale == "yue":
            hint = "可以試下換個問法，或者去「培訓知識庫」睇下已導入嘅講義目錄。"
        res["hint"] = localize(hint, locale)
    return res


def _route_mode(mode: str, qtext: str) -> str:
    """auto 模式下按关键词分流；用户手动点技能标签时不猜。

    先用统一规范形（粤语→书面、繁→简）匹配，粤语问「今日有咩安排」也能分流。
    """
    mode = (mode or "auto").strip().lower()
    if mode in ("kb", "intel", "schedule"):
        return mode
    norm = normalize_for_match(qtext)
    if any(k in norm for k in (
        "日程", "待办", "安排", "会议", "提醒", "今天要做什么", "今天有什么要做",
        "今天有什么做", "行程", "约了",
    )):
        return "schedule"
    if any(k in norm for k in ("情报", "简报", "晨报", "监管", "市场动态", "新闻", "动态")):
        return "intel"
    return "kb"


def _intel_reply(user: User, locale: str = "zh-hans") -> dict:
    if not user.can("intel.read"):
        return {"answer": localize("当前账号没有查看情报简报的权限。", locale), "locale": locale,
                "citations": [], "refused": True, "status": "forbidden", "mode": "intel"}
    brief = intel.today_brief(user)
    if not brief:
        return {
            "answer": localize("今天的情报简报还没生成。可以到「金融情报」页查看或生成，稍后再来问我。", locale),
            "locale": locale,
            "citations": [], "refused": True, "status": "empty", "mode": "intel",
            "links": [{"href": "#/intel", "label": localize("打开金融情报", locale)}],
        }
    body = (brief.get("content_md") or "").strip()
    lines = body.split("\n")
    while lines and (not lines[0].strip() or lines[0].lstrip().startswith("# ")):
        lines.pop(0)
    body = "\n".join(lines).strip()
    excerpt = body[:700] + ("…" if len(body) > 700 else "")
    return {
        "answer": localize(f"**{brief.get('title') or '今日情报'}**\n\n{excerpt}", locale),
        "locale": locale,
        "citations": [],
        "refused": False,
        "status": "ok",
        "mode": "intel",
        "brief_id": brief["id"],
        "links": [{"href": f"#/intel/{brief['id']}", "label": localize("查看完整简报", locale)}],
    }


def _schedule_reply(user: User, locale: str = "zh-hans") -> dict:
    day = today()
    start = f"{day}T00:00:00"
    end = (datetime.fromisoformat(day) + timedelta(days=1)).strftime("%Y-%m-%dT00:00:00")
    events = schedule.list_events(user, start=start, end=end)
    tasks = schedule.list_tasks(user)
    lines: list[str] = []
    lines.append(f"## 今日日程（{day}，{len(events)} 项）")
    if events:
        for e in events:
            t = (e.get("starts_at") or "")[11:16]
            t2 = (e.get("ends_at") or "")[11:16]
            extra = []
            if e.get("location"):
                extra.append(e["location"])
            if e.get("owner_name"):
                extra.append(f"负责人 {e['owner_name']}")
            lines.append(f"- {t}–{t2} {e.get('title', '')}" + (f"（{' · '.join(extra)}）" if extra else ""))
    else:
        lines.append("- 今天没有排日程。")
    lines.append("")
    lines.append(f"## 未完成待办（{len(tasks)} 件）")
    if tasks:
        for task in tasks[:12]:
            due = f"，截止 {task['due_date']}" if task.get("due_date") else ""
            pri = "【优先】" if task.get("priority") == "high" else ""
            lines.append(f"- {pri}{task.get('title', '')}{due}")
        if len(tasks) > 12:
            lines.append(f"- ……还有 {len(tasks) - 12} 件，到日程页查看全部。")
    else:
        lines.append("- 没有未完成的待办。")
    answer = "\n".join(lines)
    if locale == "yue":
        # 粤语提问：固定模板也换成口语化的繁体粤语，资料内容照常显示
        answer = localize(answer, locale)
        answer = answer.replace("今天沒有排日程。", "今日冇排日程。").replace(
            "沒有未完成的待辦。", "冇未完成嘅待辦。").replace(
            "到日程頁查看全部。", "去日程頁睇全部。")
    else:
        answer = localize(answer, locale)
    return {
        "answer": answer,
        "locale": locale,
        "citations": [],
        "refused": False,
        "status": "ok",
        "mode": "schedule",
        "links": [{"href": "#/schedule", "label": localize("打开日程与待办", locale)}],
    }
