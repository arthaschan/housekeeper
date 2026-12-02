"""金融情报：来源台账 → 草稿 → 审核 → 发布。

这条链的关键不是「AI 会写」，而是**每条事实都能落到一个可点开的来源**。
所以草稿模板里每个小节都强制包含：事实、来源链接、时点、对团队的意义、
以及「还要确认什么」。没有实时抓取时，就明确写成采集骨架，
而不是编几条看起来很像的新闻。
"""
from __future__ import annotations

import json
from datetime import datetime

from app.core.security import User, audit, require
from app.db import insert, new_id, now_iso, q, q1, today, update
from app.llm import gateway
from app.rag.search import retrieve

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


def generate(user: User, *, brief_date: str = "", focus: str = "") -> dict:
    require(user, "intel.generate")
    brief_date = brief_date or today()
    title = f"港险与市场简报 · {brief_date}"
    sources = [
        {"name": s["name"], "url": s["url"], "kind": s["kind"]}
        for s in list_sources(user.tenant_id) if s["enabled"]
    ]
    sample = _style_sample(user)

    system = (
        "你是香港保险团队的情报编辑，按王炎的写法产出内部晨报。要求：\n"
        "1. 五个小节：监管动态 / 跨境资金与香港市场 / 利率、汇率与黄金 / 公司与产品 / 待核实。\n"
        "2. 每条必须有「事实 + 来源名称与链接 + 日期或时点 + 对团队的意义」。\n"
        "3. 只用用户提供的事实；没有事实就写「待填」，绝不编造新闻、数字或链接。\n"
        "4. 区分「咨询启动」与「生效」；区分中间价与成交价；不承诺跨境资金可用性。\n"
        "5. 结尾写口径提醒：内部参考、不构成投资建议。\n"
    )
    user_msg = (
        f"日期：{brief_date}\n本期重点：{focus or '常规市场与监管动态'}\n\n"
        f"可用来源：\n" + "\n".join(f"- {s['name']} {s['url']}" for s in sources) +
        f"\n\n写法范本（已审稿节选）：\n{sample}\n\n"
        "请输出 Markdown 简报。若没有具体事实，就保留「待填」占位。"
    )

    res = gateway.chat(
        "intel",
        [{"role": "system", "content": system}, {"role": "user", "content": user_msg}],
        temperature=0.35,
        max_tokens=2400,
        mock=lambda: _local_draft(user, brief_date, focus),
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
            "sources": json.dumps(sources, ensure_ascii=False), "model": res.model,
            "created_by": user.id, "reviewed_by": "", "created_at": now, "updated_at": now,
        },
    )
    audit(user, "intel.generate", resource_type="intel_brief", resource_id=bid,
          detail={"date": brief_date, "model": res.model})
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
