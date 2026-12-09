"""金融情报：来源台账 → 草稿 → 审核 → 发布。

这条链的关键不是「AI 会写」，而是**每条事实都能落到一个可点开的来源**。
所以草稿模板里每个小节都强制包含：事实、来源链接、时点、对团队的意义、
以及「还要确认什么」。没有实时抓取时，就明确写成采集骨架，
而不是编几条看起来很像的新闻。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from app.core.security import User, audit, require
from app.db import insert, new_id, now_iso, q, q1, today, update
from app.intel import collect as collector
from app.intel import compose
from app.llm import gateway
from app.rag.search import retrieve

#: 简报覆盖窗口：当日 + 前两日（周一能覆盖到周五，也能接住周末漏掉的公告）
WINDOW_DAYS = 3

SECTIONS = [
    ("监管动态", "保监局新闻稿与咨询文件", "发布日 / 事项 / 适用范围 / 生效日；咨询期与生效日分开写"),
    ("跨境资金与香港市场", "外汇局、金管局", "款项性质、适用场景、经办银行要求"),
    ("利率、汇率与黄金", "美联储、中国货币网、路透", "时点、币种、口径（中间价 vs 成交价）"),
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


def _style_sample(user: User) -> str:
    hits = retrieve(user, "港险与市场简报 审核 待核实 口径", kinds=["intel"], top_k=2, limit=120)
    return "\n\n".join(h["text"][:1200] for h in hits)


def _local_draft(user: User, brief_date: str, focus: str) -> str:
    srcs = [s for s in list_sources(user.tenant_id) if s["enabled"]]
    src_line = "、".join(s["name"] for s in srcs[:6]) or "尚未登记来源"

    blocks = []
    for name, src, check in SECTIONS:
        blocks.append(
            f"## {name}\n\n"
            f"**采集点**：{src}\n\n"
            f"- 事实：待填（一句话说清发生了什么）\n"
            f"- 来源：待填链接 · 发布日期：待填\n"
            f"- 口径提醒：{check}\n"
            f"- 对团队的意义：待填（客户会怎么问、顾问该怎么答）\n"
        )

    focus_block = f"\n**本期重点**：{focus}\n" if focus else ""
    return f"""# 港险与市场简报 · {brief_date}

> 生成方式：本地引擎（来源台账 + 已审范本结构）· 状态：草稿（待审核）
> 当前未接入实时抓取，以下是**采集骨架**：每条须补齐「事实 + 来源 + 时点」，
> 核对后方可发布。宁可少发一条，也不要发一条查不到出处的。
{focus_block}
已启用来源：{src_line}

{chr(10).join(blocks)}
## 待核实

- 草稿中所有「待填」项。
- 咨询期与生效日是否混淆；生效日以正式公告为准。
- 汇率与金价是否标注时点与口径（中间价 / 成交价 / 盘中快照）。

## 口径提醒

- 本简报为团队内部参考，不构成投资建议或收益承诺。
- 涉及税务、跨境资金、监管适用范围的表述，以现行规定与正式文件为准。
"""


def _local_brief(brief_date: str, items: list[dict], gaps: list[dict], focus: str) -> str:
    """本地引擎：事实照抄采集结果，解读留白。

    不编解读，是因为「意义」一旦编出来就没人去核了；宁可写「待补」，
    让审核人必须动一次手。事实部分（标题、日期、链接）全部来自采集库，可点开原文。
    """
    out = [f"# 港险与市场简报 · {brief_date}", "",
           "> 生成方式：本地引擎（未接大模型）· 事实取自官方通道采集结果，解读待补 · 状态：草稿",
           "> 每条的事实与链接未经改写；「对客户/团队的意义」需人工补齐后再发布。", ""]
    if focus:
        out += [f"**本期重点**：{focus}", ""]

    for name, group in compose.group(items):
        out += [f"## {name}", ""]
        for it in group:
            out.append(f"- **{it['title']}**（{it['published_at'] or '日期未标注'}）")
            out.append(f"  - 来源：{it['source_name']} · [原文]({it['url']})")
            if it.get("alt_zh"):
                out.append(f"  - 中文版：{it['alt_zh']['source']} · [阅读]({it['alt_zh']['url']})")
            if it.get("summary"):
                out.append(f"  - 数据：{it['summary']}")
            out.append("  - 对团队的意义：待补（客户会怎么问、顾问该怎么答）")
        out.append("")

    if gaps:
        out += ["## 覆盖缺口", "",
                "以下通道本期未取得内容，缺的是这一块，不是「今天没事发生」：", ""]
        for g in gaps:
            out.append(f"- {g['source_name']}：{g.get('error') or '未取到内容'}")
        out.append("")

    out += ["## 待核实", "",
            "- 上表每条「对团队的意义」尚未填写。",
            "- 标题中的数字与适用范围以原文为准；本稿未改写原文措辞。",
            "- 咨询期与生效日是两件事，引用时须分开写。", ""]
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


def generate(user: User, *, brief_date: str = "", focus: str = "", refresh: bool = True) -> dict:
    require(user, "intel.generate")
    brief_date = brief_date or today()
    day_from = (datetime.fromisoformat(brief_date) - timedelta(days=WINDOW_DAYS)).date().isoformat()

    if refresh:
        collector.collect(user.tenant_id, days=WINDOW_DAYS)

    items = compose.select_items(user.tenant_id, day_from, brief_date)
    channels = collector.list_channels(user.tenant_id)
    gaps = [
        {"source_name": c["source_name"], "error": c["last_error"]}
        for c in channels if c["enabled"] and c["last_error"]
    ]

    title = f"港险与市场简报 · {brief_date}"
    sources = [
        {"name": s["name"], "url": s["url"], "kind": s["kind"]}
        for s in list_sources(user.tenant_id) if s["enabled"]
    ]

    if items:
        system = (
            "你是香港保险团队的情报编辑。只能使用给定的事实条目，规则：\n"
            "1. 每条保留原编号、原标题、原链接，一个字都不要改写标题。\n"
            "2. 不得新增任何条目里没有的事实、数字、日期或链接；宁可少写，不许补全。\n"
            "3. 按给定的小节分组输出；每条写「事实（标题）+ 来源与日期 + 对团队的意义」。\n"
            "4. 「意义」只写沟通影响（客户会怎么问、顾问怎么答），不要预测价格与收益。\n"
            "5. 结尾写「覆盖缺口」（若给出）与「待核实」。不构成投资建议。\n"
        )
        user_msg = (
            f"日期：{brief_date}\n本期重点：{focus or '常规市场与监管动态'}\n\n"
            f"事实清单（只能引用这些，编号必须保留）：\n{compose.render_facts(items)}\n\n"
            + ("覆盖缺口：\n" + "\n".join(f"- {g['source_name']}：{g['error']}" for g in gaps) + "\n\n"
               if gaps else "")
            + "请输出 Markdown 简报。"
        )
        mock = lambda: _local_brief(brief_date, items, gaps, focus)  # noqa: E731
    else:
        system = (
            "你是香港保险团队的情报编辑。本期采集没有取得任何条目，"
            "请如实说明「本期无新增可核实内容」，并列出采集缺口的通道。"
            "绝对不要编造新闻、数字或链接。"
        )
        user_msg = f"日期：{brief_date}\n采集窗口：{day_from} 至 {brief_date}\n"
        mock = lambda: _local_draft(user, brief_date, focus)  # noqa: E731

    sample = _style_sample(user)
    user_msg += f"\n写法范本（已审稿节选，仅参考语气，不要照抄其中事实）：\n{sample}"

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

    bid = new_id("brf")
    now = now_iso()
    insert(
        "intel_brief",
        {
            "id": bid, "tenant_id": user.tenant_id, "brief_date": brief_date, "title": title,
            "content_md": res.text, "status": "draft",
            "sources": json.dumps(sources + [{"name": it["source_name"], "url": it["url"],
                                              "kind": "collected"} for it in items],
                                  ensure_ascii=False),
            "model": res.model,
            "created_by": user.id, "reviewed_by": "", "created_at": now, "updated_at": now,
        },
    )
    for it in items:
        update("intel_item", {"id": it["id"]}, {"status": "used"})
    audit(user, "intel.generate", resource_type="intel_brief", resource_id=bid,
          detail={"date": brief_date, "model": res.model, "items": len(items)})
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
