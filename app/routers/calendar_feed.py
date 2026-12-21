"""手机日历订阅的公开只读入口：/api/calendar/feed/<token>.ics

- 不做登录态校验：手机自带日历 / Google 日历 / Outlook 拉取订阅时不会带我们的令牌头，
  凭证是 URL 里那段高强度随机 token（只属于一个成员）。
- 内容 = 共享日程 ∪ 该成员本人的个人日程；别人的个人日程绝不出现。
- 响应禁止缓存、禁止搜索引擎收录；不写访问日志、不写审计（避免每次刷新都刷记录）。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from app.modules import ics
from app.modules import schedule as mod

router = APIRouter(prefix="/api/calendar", tags=["calendar"])

_FEED_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, private, max-age=0",
    "Pragma": "no-cache",
    "X-Robots-Tag": "noindex, nofollow, noarchive",
    "Referrer-Policy": "no-referrer",
}


@router.get("/feed/{filename}")
def calendar_feed(filename: str):
    if not filename.lower().endswith(".ics"):
        raise HTTPException(status_code=404, detail="订阅链接无效")
    token = filename[:-4]
    user = mod.user_by_feed_token(token)
    if not user:
        raise HTTPException(status_code=404, detail="订阅链接无效或已重置")
    events = mod.feed_events(user)
    body = ics.build_calendar(events, cal_name=f"云舟日程 · {user.name}")
    return Response(
        content=body,
        media_type="text/calendar; charset=utf-8",
        headers={**_FEED_HEADERS, "Content-Disposition": 'inline; filename="yunzhou-calendar.ics"'},
    )
