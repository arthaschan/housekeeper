"""金融情报：采集 → 简报 → 审核 → 发布。

产品形态只有一句话：**早上九点打开，看到的是一份能直接读完的今日简报。**

所以分两类信息，严格分开：

- 给读者的：今天发生了什么、关键数字、原文在哪、要注意什么口径。
- 给运维的：哪条通道挂了、缺了哪个源、最近采了多少条。

后者只留在采集台账和审计日志里，**不进简报正文**。读者不需要知道
「保监局接口被 WAF 拦了」，他需要知道今天有没有值得跟客户提的事。
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timedelta

from app.core.security import User, audit, require
from app.db import insert, new_id, now_iso, q, q1, today, update
from app.intel import collect as collector
from app.intel import compose, editor
from app.llm import gateway

#: 简报覆盖窗口：近 10 天（含当日）。
#: 不用 3 天是因为一夹周末就只剩一两条，周一的简报基本是空的；而监管稿与市场数据
#: 在一周内都还算「客户会问到的事」。例行发布由编辑层降级，不会因为这个窗口变长而变吵。
WINDOW_DAYS = 10

#: 出稿锁。定时任务和第一个打开页面的人可能同时触发，不加锁会生成两份同日简报。
_GEN_LOCK = threading.Lock()

SECTIONS = [
    ("监管动态", "保监局新闻稿与咨询文件", "发布日 / 事项 / 适用范围 / 生效日；咨询期与生效日分开写"),
    ("跨境资金与香港市场", "外汇局、金管局", "款项性质、适用场景、经办银行要求"),
    ("利率、汇率与黄金", "美联储、中国货币网、路透", "时点、币种、口径（中间价 vs 成交价）"),
    ("美股", "腾讯自选股（腾讯行情接口）", "指数点位 / 涨跌幅 / 报价时间（北京时间）；不构成投资建议"),
    ("港股", "腾讯自选股（腾讯行情接口）、香港保监局", "指数点位 / 涨跌幅；与保单收益分开讲"),
    ("A股", "腾讯自选股（腾讯行情接口）", "指数点位 / 涨跌幅；与储蓄险不作收益对比"),
    ("公司与产品", "友邦等公司公告", "指标口径（集团新业务价值 ≠ 保单利益）"),
]


def list_sources(tenant_id: str) -> list[dict]:
    return q("SELECT * FROM intel_source WHERE tenant_id = ? ORDER BY kind, name", (tenant_id,))


def add_source(user: User, *, name: str, url: str, kind: str, note: str = "") -> dict:
    require(user, "intel.generate")
    sid = new_id("src")
    insert(
        "intel_source",
        {
            "id": sid, "tenant_id": user.tenant_id, "name": name.strip(), "url": url.strip(),
            "kind": kind or "media", "note": note, "enabled": 1, "created_at": now_iso(),
        },
    )
    audit(user, "intel.source.add", resource_type="intel_source", resource_id=sid,
          detail={"name": name, "url": url})
    return q1("SELECT * FROM intel_source WHERE id = ?", (sid,))


def toggle_source(user: User, sid: str, enabled: bool) -> None:
    require(user, "intel.generate")
    update("intel_source", {"id": sid, "tenant_id": user.tenant_id}, {"enabled": 1 if enabled else 0})


def list_briefs(user: User) -> list[dict]:
    rows = q(
        """SELECT b.id, b.brief_date, b.title, b.status, b.model, b.created_by, b.reviewed_by,
                  b.created_at, b.updated_at, e.name AS creator_name
             FROM intel_brief b LEFT JOIN employee e ON e.id = b.created_by
            WHERE b.tenant_id = ? ORDER BY b.brief_date DESC, b.updated_at DESC""",
        (user.tenant_id,),
    )
    if user.can("intel.review") or user.can("intel.generate"):
        return rows
    return [r for r in rows if r["status"] in ("approved", "published")]


def get_brief(user: User, bid: str) -> dict:
    row = q1("SELECT * FROM intel_brief WHERE id = ? AND tenant_id = ?", (bid, user.tenant_id))
    if not row:
        raise ValueError("简报不存在")
    if row["status"] == "draft" and row["created_by"] != user.id and not user.can("intel.review"):
        raise PermissionError("草稿仅作者与审核人可见")
    row["sources"] = json.loads(row.get("sources") or "[]")
    return row


def _brief_on(tenant_id: str, brief_date: str) -> dict | None:
    """某一天该看哪一篇：已发布优先，其次是最新的那份。

    同一天理论上只有一行（重出是改写，不是新增），这里仍按优先级取，
    是为了兼容历史数据里已经存在的同日多稿。
    """
    return q1(
        """SELECT * FROM intel_brief
            WHERE tenant_id = ? AND brief_date = ?
            ORDER BY CASE status WHEN 'published' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END,
                     created_at DESC
            LIMIT 1""",
        (tenant_id, brief_date),
    )


def _today_row(tenant_id: str) -> dict | None:
    """今天这一篇（不看状态）。"""
    return _brief_on(tenant_id, today())


def today_brief(user: User) -> dict | None:
    row = _today_row(user.tenant_id)
    if not row:
        return None
    try:
        return get_brief(user, row["id"])
    except PermissionError:
        # 别人写的草稿：读者看不到，就当今天还没有
        return None


def ensure_today(user: User, *, focus: str = "") -> dict | None:
    """今天的简报，没有就现在生成。

    这是「早上九点打开就有」的兜底：正常情况下定时任务八点半已经出好稿，
    打开页面只是读取；只有服务是当天第一次起来、或者定时任务没跑成时，才在这里补一次。
    用 `autopublish` 直接放行给全员——简报是给人读的，读者不该看到「草稿」或等审核。
    """
    brief = today_brief(user)
    if brief:
        return brief

    with _GEN_LOCK:
        brief = today_brief(user)  # 拿到锁再确认一次，避免并发重复生成
        if brief:
            return brief
        if not user.can("intel.generate"):
            return None
        return generate(user, focus=focus, autopublish=True)


def _md_day(iso: str) -> str:
    """2026-12-09 → 2026年12月9日"""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", iso or "")
    return f"{m.group(1)}年{int(m.group(2))}月{int(m.group(3))}日" if m else (iso or "")


def _local_draft(user: User, brief_date: str, focus: str) -> str:
    """采集窗口内没有条目时的简报。

    这种情况最忌讳摆一屏「待填」。读者早上打开只想知道今天有没有事，
    所以只写一句实话。
    """
    focus_block = f"**本期重点**：{focus}\n\n" if focus else ""
    return (
        f"# 港险与市场简报 · {_md_day(brief_date)}\n\n"
        f"{focus_block}"
        f"{_md_day(brief_date)}的采集窗口内，官方通道没有新的公告或数据。\n"
    )


def _local_brief(brief_date: str, items: list[dict], focus: str) -> str:
    """本地引擎：按板块把条目编辑成一份能直接读完的简报。

    每条都是「发生了什么 + 关键数字 + 对团队意味着什么」，末尾附原文与中文版链接。
    例行发布（票据投标、储备资产、政府债券派息）不进正文——简报要的是取舍，
    不是把当天的公告搬一遍。这一层判断全在 `app/intel/editor.py` 里。
    """
    groups, routine = editor.compose(items)

    out = [f"# 港险与市场简报 · {_md_day(brief_date)}", ""]
    if focus:
        out += [f"**本期重点**：{focus}", ""]

    if not groups:
        out.append("本期窗口内只有例行发布，没有需要转给客户的新动态。")
        return "\n".join(out)

    for name, entries in groups:
        out += [f"## {name}", ""]
        out += [e.render() for e in entries]
        out.append("")

    if len(routine) >= 3:
        # 例行项不占正文，但也不能让读者以为「今天只有这两条」
        out.append(f"> 另例行发布 {len(routine)} 条（票据投标、储备资产、债券派息等），"
                   f"均与保单业务无关，未列入正文。")
        out.append("")
    return "\n".join(out)


#: 模型爱加的「内部说明」痕迹。正文里出现即删——这些话是写给运维和法务的，不是写给读者。
_STRIP_HINTS = ("团队内部参考", "口径提醒", "本期无更新", "另例行发布", "采集通道", "覆盖缺口")


def _clean_brief(text: str, brief_date: str) -> str:
    """把模型稿里不该给读者看的东西清掉，并统一标题。

    模型有两个稳定习惯：开头加一行「团队内部参考」、段尾加一条免责声明或
    「本期无更新」的说明；还有凭空生成 `[4]` 这种编号引用的倾向。
    prompt 里已经明说过不要，但规则不能只靠模型自觉，出口处必须有这一道。
    """
    lines = []
    for raw in (text or "").splitlines():
        s = raw.strip()
        if not s:
            lines.append("")
            continue
        if s.startswith(">"):                      # 「团队内部参考｜香港时间」这类说明行
            continue
        if any(h in s for h in _STRIP_HINTS):
            continue
        if s in {"---", "***", "___"}:             # 段落分隔符，正文里只会显得零碎
            continue
        lines.append(raw)

    body = "\n".join(lines).strip()
    # 行内编号引用（「……稳健（[4]）」）：读者点不开，留着只是干扰
    body = re.sub(r"\s*\[(\d{1,2})\]", "", body)
    title = f"# 港险与市场简报 · {_md_day(brief_date)}"
    if not body.startswith("# "):
        return f"{title}\n\n{body}"
    if not body.startswith("# 港险与市场简报"):
        # 模型自己另起了标题，换回统一格式，保证每天看起来是同一份刊物
        body = re.sub(r"^# .*\n+", f"{title}\n\n", body, count=1)
    return body


def _facts_for_model(groups, routine) -> str:
    """给模型的事实卡。

    事实已经由 `editor.py` 写成中文、挂好链接，模型拿到的不再是一堆英文标题，
    而是「可以直接用」的素材——它只负责组织语言，不负责翻译与取舍。
    """
    out: list[str] = []
    for name, entries in groups:
        out.append(f"## {name}")
        for e in entries:
            out.append(f"- 事实：{e.text}")
            if e.why:
                out.append(f"  沟通口径：{e.why}")
            alt = (e.item.get("alt_zh") or {}).get("url")
            link = f"  原文链接：{e.item['url']}"
            if alt:
                link += f"（中文版：{alt}）"
            out.append(link)
        out.append("")
    if routine:
        out.append(f"另有例行发布 {len(routine)} 条，不要写进正文。")
    return "\n".join(out)


def collect_now(user: User, *, days: int = WINDOW_DAYS) -> dict:
    """手动触发一次采集，返回每条通道的结果。"""
    require(user, "intel.generate")
    res = collector.collect(user.tenant_id, days=days)
    audit(user, "intel.collect", resource_type="intel_channel",
          detail={"window": res["window"],
                  "ok": [c["channel"] for c in res["channels"] if c["ok"]],
                  "failed": [c["channel"] for c in res["channels"] if not c["ok"]]})
    return res


def items_for(user: User, *, on_date: str = "", limit: int = 60,
              raw: bool = False) -> dict:
    """条目列表。默认隐藏例行公告（票据投标、礼节性稿件），库里仍保留原始记录。"""
    require(user, "intel.read")
    rows = collector.list_items(user.tenant_id, on_date=on_date, limit=limit * 4)
    total = len(rows)
    if not raw:
        # 与生成简报用同一套规则：去掉例行公告，并按「同一件事」合并中英稿
        rows = compose.select_items(user.tenant_id, "2000-01-01", "2999-12-31",
                                    limit=limit * 3)
        rows.sort(key=lambda r: r["published_at"] or "", reverse=True)
        rows = rows[:limit]
    else:
        rows = rows[:limit]
    for r in rows:
        r.pop("payload", None)
    return {
        "items": rows,
        "hidden": max(total - len(rows), 0) if not raw else 0,
        "channels": collector.list_channels(user.tenant_id),
    }


def generate(user: User, *, brief_date: str = "", focus: str = "", refresh: bool = True,
             autopublish: bool = False) -> dict:
    require(user, "intel.generate")
    brief_date = brief_date or today()
    # 含当日在内的 WINDOW_DAYS 天，所以减 WINDOW_DAYS-1；减 WINDOW_DAYS 会多算一天
    day_from = (datetime.fromisoformat(brief_date)
                - timedelta(days=WINDOW_DAYS - 1)).date().isoformat()

    if refresh:
        collector.collect(user.tenant_id, days=WINDOW_DAYS)

    items = compose.select_items(user.tenant_id, day_from, brief_date)
    # 通道缺口只记审计，不进简报正文：运维要知道哪条接口挂了，读者不需要
    gaps = [
        c["channel"] for c in collector.list_channels(user.tenant_id)
        if c["enabled"] and c["last_error"]
    ]

    title = f"港险与市场简报 · {brief_date}"
    sources = [
        {"name": s["name"], "url": s["url"], "kind": s["kind"]}
        for s in list_sources(user.tenant_id) if s["enabled"]
    ]

    if items:
        groups, routine = editor.compose(items)
        system = (
            "你在给香港一家保险公司的团队整理每日简报，读者是带团队的营业主管，"
            "早上九点会从头读完，再转述给客户。\n"
            "下面这份素材已经整理过：事实是中文、链接已经挂好。你的工作是把它组织成一篇能顺读的简报。\n"
            "规则：\n"
            "1. 事实、数字、日期一个字都不要改；不得新增素材里没有的内容，不许推算，不许补全。\n"
            "2. 每一条都必须保留它自己的链接，写成 Markdown 行内链接：[原文](URL)，"
            "有中文版就再加 [中文版](URL)。不要输出 [1]、[4] 这种编号引用，链接要真的能点开。\n"
            "3. 每条先写事实，再写一句「对团队意味着什么」：客户会怎么问、顾问该怎么答、"
            "哪个说法不能用。只写沟通层面，不预测价格与收益。\n"
            "4. 板块名照抄给定的，不要自己另起。\n"
            "5. 不写开头说明行，不写免责声明、口径提醒，不写「本期无更新」「另例行发布」这类栏目名。\n"
        )
        user_msg = (
            f"日期：{brief_date}\n"
            f"第一行用「# 港险与市场简报 · {_md_day(brief_date)}」，之后直接进板块。\n\n"
            f"素材（只能使用这些）：\n{_facts_for_model(groups, routine)}\n\n"
            "请输出 Markdown 简报正文。"
        )
        mock = lambda: _local_brief(brief_date, items, focus)  # noqa: E731
    else:
        system = (
            "你是香港保险团队的情报编辑。本期采集没有取得任何条目。"
            "只写一句「今日采集窗口内，官方通道没有新的公告或数据」。"
            "不要写采集通道、不要列缺口、不要编造任何新闻或数字。"
        )
        user_msg = f"日期：{brief_date}\n采集窗口：{day_from} 至 {brief_date}\n"
        mock = lambda: _local_draft(user, brief_date, focus)  # noqa: E731

    res = gateway.chat(
        "intel",
        [{"role": "system", "content": system}, {"role": "user", "content": user_msg}],
        temperature=0.25,
        max_tokens=2600,
        mock=mock,
        tenant_id=user.tenant_id,
        employee_id=user.id,
        source="intel.generate",
    )

    # 模型稿在入库前统一过一遍格式：标题、说明行、编号引用这些不能靠 prompt 自觉
    content_md = _clean_brief(res.text, brief_date) if res.status == "ok" else res.text

    payload_sources = sources + [
        {"name": it["source_name"], "url": it["url"], "kind": "collected"} for it in items
    ]
    now = now_iso()
    existing = _brief_on(user.tenant_id, brief_date)

    # 一天只有一篇：已有稿就改写它，不再插第二条。
    # 以前是每次都新插一行，结果同一天躺两条（一条已发布、一条草稿），
    # 读者打开不知道该读哪条，列表里也分不清哪份是最终版。
    if existing:
        worse = res.status != "ok" and existing["status"] in ("published", "approved")
        if worse:
            # 已发布/已通过的稿不能被一次失败的出稿覆盖掉：那等于把团队看得到的
            # 稿子换成降级产物。保留原稿，把这次失败记进审计。
            audit(user, "intel.regenerate", resource_type="intel_brief",
                  resource_id=existing["id"],
                  detail={"date": brief_date, "skipped": "model_not_ok",
                          "model": res.model, "status": res.status})
            return get_brief(user, existing["id"])

        update(
            "intel_brief", {"id": existing["id"]},
            {
                "title": title,
                "content_md": content_md,
                "sources": json.dumps(payload_sources, ensure_ascii=False),
                "model": res.model,
                "updated_at": now,
                # status / created_by / reviewed_by 一律不动：
                # 已发布的稿重出后仍然对全员可见（读者的「九点就有稿」不能被一次重出打断），
                # 原作者的草稿仍归原作者，审核人不因为重出就被抹掉。
            },
        )
        bid = existing["id"]
        mode = "rewrite"
        action = "intel.regenerate"
    else:
        bid = new_id("brf")
        insert(
            "intel_brief",
            {
                "id": bid, "tenant_id": user.tenant_id, "brief_date": brief_date, "title": title,
                "content_md": content_md, "status": "published" if autopublish else "draft",
                "sources": json.dumps(payload_sources, ensure_ascii=False),
                "model": res.model,
                "created_by": user.id, "reviewed_by": "", "created_at": now, "updated_at": now,
            },
        )
        mode = "insert"
        action = "intel.generate"

    for it in items:
        update("intel_item", {"id": it["id"]}, {"status": "used"})
    audit(user, action, resource_type="intel_brief", resource_id=bid,
          detail={"date": brief_date, "model": res.model, "items": len(items),
                  "auto": autopublish, "mode": mode, "channel_gaps": gaps})
    return get_brief(user, bid)


def save(user: User, bid: str, content: str, title: str = "") -> dict:
    row = get_brief(user, bid)
    if row["status"] == "published" and not user.can("intel.review"):
        raise PermissionError("已发布的简报不能直接改")
    data = {"content_md": content, "updated_at": now_iso()}
    if title:
        data["title"] = title
    update("intel_brief", {"id": bid}, data)
    audit(user, "intel.edit", resource_type="intel_brief", resource_id=bid,
          detail={"title": title or row["title"]})
    return get_brief(user, bid)


def review(user: User, bid: str, *, publish: bool, note: str = "") -> dict:
    require(user, "intel.review")
    get_brief(user, bid)
    update(
        "intel_brief", {"id": bid},
        {
            "status": "published" if publish else "approved",
            "reviewed_by": user.id,
            "updated_at": now_iso(),
        },
    )
    audit(user, "intel.review", resource_type="intel_brief", resource_id=bid,
          detail={"publish": publish, "note": note}, risk="medium")
    return get_brief(user, bid)


def month_stats(tenant_id: str) -> dict:
    ym = datetime.now().strftime("%Y-%m")
    return {
        "published": q1(
            "SELECT COUNT(*) AS n FROM intel_brief WHERE tenant_id = ? AND status = 'published' "
            "AND brief_date LIKE ?", (tenant_id, ym + "%"),
        )["n"],
        "draft": q1(
            "SELECT COUNT(*) AS n FROM intel_brief WHERE tenant_id = ? AND status = 'draft'",
            (tenant_id,),
        )["n"],
    }
