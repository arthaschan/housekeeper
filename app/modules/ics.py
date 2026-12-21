"""iCalendar（.ics）生成：供「订阅到手机日历」与「下载 .ics」共用。

约定：
- 定时日程输出 UTC 时间（``DTSTART:...Z``），手机自带日历 / Google / Outlook 无需
  VTIMEZONE 即可正确落到本地时区；全天日程用 ``VALUE=DATE``，结束日为「不含」的次日。
- 文本按 RFC 5545 转义（反斜杠、分号、逗号、换行），每行按 75 字节折行且不切断
  UTF-8 多字节字符（中文不会被拆成乱码）。
- 只输出 status='active' 的日程；被删除/取消的日程不再出现，订阅刷新后手机自动移除。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

_CST = timezone(timedelta(hours=8))

CATEGORY_LABEL = {
    "work": "工作", "meeting": "会议", "training": "培训", "client": "客户", "personal": "私人",
}


def escape_text(value) -> str:
    s = str(value or "")
    s = s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    s = s.replace("\r\n", "\\n").replace("\r", "\\n").replace("\n", "\\n")
    return s


def fold_line(line: str, limit: int = 75) -> str:
    """按字节折行：首行 ≤ limit，续行以空格开头且整行 ≤ limit；不切断多字节字符。"""
    data = line.encode("utf-8")
    if len(data) <= limit:
        return line
    chunks: list[bytes] = []
    i = 0
    first = True
    while i < len(data):
        cap = limit if first else limit - 1
        end = min(i + cap, len(data))
        # UTF-8 续字节（10xxxxxx）不能作为新行起点，往前退到字符边界
        while end < len(data) and (data[end] & 0xC0) == 0x80:
            end -= 1
        if end <= i:  # 防御：单字符超过容量时硬切
            end = min(i + cap, len(data))
        chunks.append(data[i:end])
        i = end
        first = False
    return chunks[0].decode("utf-8") + "".join("\r\n " + c.decode("utf-8") for c in chunks[1:])


def _parse_local(value: str) -> datetime | None:
    """解析库里的本地时间（北京时间，无时区标记）。"""
    s = (value or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(_CST).replace(tzinfo=None)
    return dt


def _utc_stamp(dt: datetime) -> str:
    return dt.replace(tzinfo=_CST).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _all_day_range(start: datetime, end: datetime | None) -> tuple[str, str]:
    d0 = start.date()
    if end is not None and end.date() > d0:
        # 库里全天日程的结束时间可能是次日 00:00（已是「不含」边界），或带时分秒
        midnight = end.hour == 0 and end.minute == 0 and end.second == 0
        d1 = end.date() if midnight else end.date() + timedelta(days=1)
    else:
        d1 = d0 + timedelta(days=1)
    return d0.strftime("%Y%m%d"), d1.strftime("%Y%m%d")


def build_calendar(events: list[dict], *, cal_name: str = "云舟日程", now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    stamp = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Yunzhou AI Workstation//Calendar//ZH",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{escape_text(cal_name)}",
        "X-WR-TIMEZONE:Asia/Shanghai",
        "REFRESH-INTERVAL;VALUE=DURATION:PT30M",
        "X-PUBLISHED-TTL:PT30M",
    ]
    for e in events:
        start = _parse_local(str(e.get("starts_at") or ""))
        if not start:
            continue
        end = _parse_local(str(e.get("ends_at") or ""))
        all_day = bool(e.get("all_day"))
        shared = e.get("visibility") == "company"
        cat_label = CATEGORY_LABEL.get(str(e.get("category") or "work"), "工作")
        title = str(e.get("title") or "未命名日程")
        summary = ("【共享】" if shared else "") + title

        desc_parts: list[str] = []
        if e.get("note"):
            desc_parts.append(str(e["note"]))
        desc_parts.append(f"{'共享日程' if shared else '个人日程'} · {cat_label}")
        if e.get("location"):
            desc_parts.append(f"地点：{e['location']}")

        lines.append("BEGIN:VEVENT")
        lines.append(f"UID:{e.get('id', '')}@yunzhou")
        lines.append(f"DTSTAMP:{stamp}")
        lm = _parse_local(str(e.get("updated_at") or ""))
        if lm:
            lines.append(f"LAST-MODIFIED:{_utc_stamp(lm)}")
        if all_day:
            d0, d1 = _all_day_range(start, end)
            lines.append(f"DTSTART;VALUE=DATE:{d0}")
            lines.append(f"DTEND;VALUE=DATE:{d1}")
            lines.append("TRANSP:TRANSPARENT")
        else:
            if end is None or end <= start:
                end = start + timedelta(hours=1)
            lines.append(f"DTSTART:{_utc_stamp(start)}")
            lines.append(f"DTEND:{_utc_stamp(end)}")
            lines.append("TRANSP:OPAQUE")
        lines.append(f"SUMMARY:{escape_text(summary)}")
        if e.get("location"):
            lines.append(f"LOCATION:{escape_text(e['location'])}")
        lines.append(f"DESCRIPTION:{escape_text(chr(10).join(desc_parts))}")
        lines.append(f"CATEGORIES:{escape_text(cat_label)}")
        lines.append("STATUS:CONFIRMED")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(fold_line(line) for line in lines) + "\r\n"
