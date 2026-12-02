"""保险方案制作：相似案例检索 → 结构化草稿 → 人工复核。

为什么不是「一句话生成方案」：保险方案的错误成本极高，且每家客户的条件不同。
这里做的是**把顾问脑子里的检索动作外化**：
先找出历史上最像的三五个方案，标出哪些部分可以复用、哪些必须重算，
再生成一份待复核的草稿。草稿永远不直接发给客户。
"""
from __future__ import annotations

import json
from datetime import datetime

from app.core.security import User, audit, require
from app.db import insert, json_loads, new_id, now_iso, q, q1, update
from app.llm import gateway
from app.rag.search import dedupe, retrieve

GOALS = ["教育金", "退休现金流", "家庭保障", "传承安排", "储蓄增值"]

GOAL_STRUCTURE = {
    "教育金": [
        ("应急层", "6 个月家庭支出", "不计入保费", "活期 / 货币基金", "不放进保单"),
        ("保障层", "定期寿险 + 重疾，保额优先", "约 20%", "20–25 年", "先补收入中断风险"),
        ("教育层", "保证型储蓄，按学年分批提取", "约 65%", "10 年缴", "提取点对齐用款年"),
        ("弹性层", "少量权益类（可选）", "约 15%", "10 年以上", "波动自担，不承诺"),
    ],
    "退休现金流": [
        ("现金流底座", "60 岁起每年固定领取", "约 55%", "5–10 年缴", "以合同保证部分测算"),
        ("医疗补充", "高端医疗 / 重疾加保", "约 10%", "年度", "核保看体检结果"),
        ("传承层", "终身寿险，指定受益人", "约 25%", "5–10 年缴", "与遗嘱口径一致"),
        ("流动性", "保留备用金", "约 10%", "—", "不投入保单"),
    ],
    "家庭保障": [
        ("保障层", "定期寿险覆盖负债 + 5 年支出", "约 45%", "20–25 年", "保额优先于返还"),
        ("医疗层", "住院 / 手术补充，与团险衔接", "约 25%", "年度", "避免重复投保"),
        ("重疾层", "3–5 倍年收入", "约 25%", "定期或终身", "健康告知要完整"),
        ("储蓄层", "视结余再启动", "约 5%", "—", "不急于成交"),
    ],
    "传承安排": [
        ("传承层", "终身寿险，指定受益人", "约 50%", "5–10 年缴", "与遗嘱、信托安排协同"),
        ("现金流底座", "退休后稳定领取", "约 30%", "5–10 年缴", "保证部分打底"),
        ("流动性", "企业与家庭备用金", "约 15%", "—", "防资产混同"),
        ("医疗补充", "高端医疗", "约 5%", "年度", "看核保"),
    ],
    "储蓄增值": [
        ("储蓄层", "长期保证 + 非保证组合", "约 60%", "5–10 年缴", "保证与非保证分开看"),
        ("保障层", "重疾 + 定期寿险打底", "约 25%", "20 年", "先保后储"),
        ("流动性", "12 个月支出", "约 15%", "—", "不投入保单"),
    ],
}

FIELD_LABELS = [
    ("name", "客户称呼"),
    ("age", "年龄"),
    ("gender", "性别"),
    ("family", "家庭结构"),
    ("budget", "年缴预算（万元）"),
    ("currency", "币种"),
    ("pay_years", "缴费年期"),
    ("goal", "主要目标"),
    ("years_to_use", "距离用款（年）"),
    ("risk", "风险偏好"),
    ("existing", "现有保障"),
    ("concerns", "客户原话 / 顾虑"),
]


def _profile_text(p: dict) -> str:
    bits = []
    for key, label in FIELD_LABELS:
        v = p.get(key)
        if v not in (None, "", 0):
            bits.append(f"{label}：{v}")
    return "；".join(bits)


def _query(p: dict) -> str:
    bits = [str(p.get("goal") or ""), str(p.get("family") or ""), str(p.get("concerns") or "")]
    if p.get("age"):
        bits.append(f"{p['age']}岁")
    if p.get("budget"):
        bits.append(f"预算{p['budget']}万")
    bits.append(str(p.get("risk") or ""))
    return " ".join(b for b in bits if b)


def similar(user: User, profile: dict, k: int = 4) -> list[dict]:
    hits = retrieve(user, _query(profile), kinds=["proposal"], top_k=k * 2, limit=200)
    # 同一篇方案只保留最相关的一块，避免参考列表里出现重复标题
    seen: set[str] = set()
    out = []
    for h in hits:
        if h["doc_id"] in seen:
            continue
        seen.add(h["doc_id"])
        out.append(h)
        if len(out) >= k:
            break
    return out


def _reuse_hint(hit: dict) -> str:
    heading = hit.get("heading") or ""
    if "客户画像" in heading:
        return "画像维度与提问顺序"
    if "需求判断" in heading:
        return "把条件换掉就能复用的判断链"
    if "方案结构" in heading:
        return "层级、占比与期限的排法"
    if "时间轴" in heading:
        return "用款年序与分批提取"
    if "沟通" in heading:
        return "客户原话与回应方式"
    if "复核" in heading:
        return "复核清单与口径提醒"
    return heading or "表达结构与口径"


def _timeline(p: dict) -> list[tuple[str, str, str]]:
    goal = p.get("goal") or ""
    try:
        years = int(p.get("years_to_use") or 0)
    except (TypeError, ValueError):
        years = 0
    if not years:
        years = {"教育金": 15, "退休现金流": 20, "传承安排": 25}.get(goal, 10)
    this_year = datetime.now().year
    if goal == "教育金":
        return [
            (f"第 {years} 年（{this_year + years}）", "第一学年", "教育层第一笔，约占教育层 40%"),
            (f"第 {years + 1}–{years + 3} 年", "后续学年", "每年提取，剩余按合同继续增值"),
            ("第 20 年", "家庭责任变化", "视房贷与收入情况调整保障层"),
        ]
    if goal == "退休现金流":
        return [
            (f"第 {years} 年（{this_year + years}）", "开始领取", "按合同保证部分测算年领取额"),
            (f"第 {years}–{years + 15} 年", "退休生活", "保证打底，非保证部分只作补充"),
            ("不确定", "身故传承", "传承层按指定受益人给付"),
        ]
    if goal == "传承安排":
        return [
            ("第 5 年", "缴清", "确认保费来源与账目清晰"),
            ("不确定", "身故传承", "按指定受益人给付，与遗嘱口径一致"),
            ("第 20 年", "子女接班评估", "视子女管理能力决定是否分批给付"),
        ]
    return [
        ("第 1 年", "保障生效", "等待期与免责条款要讲清"),
        (f"第 {years} 年", "首次复盘", "按收入与家庭结构变化调整"),
        ("长期", "续保与升级", "医疗类按年度核保"),
    ]


def compose_local(user: User, profile: dict, hits: list[dict], title: str) -> str:
    """本地引擎：用模板 + 检索结果拼一份可复核的草稿。

    刻意写得像「顾问的工作底稿」而不是「成品方案」：
    参考哪几篇、哪些能复用、哪些必须重算、还缺什么，全部摆在明面上。
    """
    goal = profile.get("goal") or "教育金"
    structure = GOAL_STRUCTURE.get(goal, GOAL_STRUCTURE["教育金"])
    name = profile.get("name") or "客户"

    rows = "\n".join(
        f"| {label} | {profile.get(key) if profile.get(key) not in (None, '') else '待填'} |"
        for key, label in FIELD_LABELS
    )

    ref_rows = []
    for i, h in enumerate(hits[:4], 1):
        ref_rows.append(
            f"| {i} | {h['title']} | {int(h['score'] * 100)}% | {_reuse_hint(h)} |"
        )
    ref_table = "\n".join(ref_rows) or "| — | 方案库里还没有可比案例 | — | 先导入历史方案 |"

    struct_rows = "\n".join(
        f"| {a} | {b} | {c} | {d} | {e} |" for a, b, c, d, e in structure
    )

    timeline = "\n".join(f"| {a} | {b} | {c} |" for a, b, c in _timeline(profile))

    concerns = profile.get("concerns") or ""
    concern_block = (
        f"\n> 客户原话：「{concerns}」\n>\n"
        f"> 回应顺序：先接住顾虑 → 问一个能改变判断的问题 → 讲事实与限制 → 确认下一步。\n"
        if concerns else ""
    )

    return f"""# {title}

> 生成方式：本地引擎（模板 + 方案库检索）· 参考 {len(hits)} 篇相似方案
> 状态：草稿，须顾问复核后使用；不构成收益承诺。

## 一、客户与需求摘要

| 项目 | 内容 |
| --- | --- |
{rows}

**需求判断（草稿）**

1. 先确认「这笔钱最晚哪一年要用」，用款时间决定产品期限，而不是反过来。
2. 预算 {profile.get('budget') or '待填'} 万元 / 年、{profile.get('pay_years') or '待填'} 年缴，
   需与家庭现金流匹配；缴费期宁长勿短，避免中途退保。
3. 现有保障：{profile.get('existing') or '待确认'}；先补收入中断风险，再谈增值。
{concern_block}
## 二、相似的已交付方案（参考）

| # | 方案 | 相似度 | 可复用的部分 |
| --- | --- | --- | --- |
{ref_table}

> 相似度来自文本与结构的混合检索，只代表「值得先看」，不代表可直接套用。
> 每篇都要回到原文核对客户条件、币种、缴费期与条款版本。

## 三、建议方案结构（按 {goal}）

| 层 | 作用 | 大致占比 | 期限 | 备注 |
| --- | --- | --- | --- | --- |
{struct_rows}

占比是讨论起点，不是报价。产品名、条款与费率在正式利益说明中确认。

## 四、用款时间轴

| 时间 | 事件 | 安排 |
| --- | --- | --- |
{timeline}

## 五、与参考方案的差异（必须人工确认）

- 年龄与健康状况不同：核保结论可能改变产品选择。
- 币种与未来用款地不同：跨境汇出按当时规定与银行要求，不作承诺。
- 家庭责任不同：保额、受益人与缴费期需重算，不能照抄。
- 税务与监管环境不同：以现行规定与正式文件为准。

## 六、待确认项

- [ ] 年缴预算是否包含现有保单保费？是否有房贷、企业经营波动？
- [ ] 健康告知是否完整（结节、手术、用药史）？
- [ ] 用款年份与金额是否已与客户书面确认？
- [ ] 受益人与遗嘱安排是否一致？
- [ ] 产品版本、条款编号与费率表是否为本月最新？

## 七、口径与限制

- 本文件为内部讨论稿，不构成任何收益承诺或销售建议。
- 保证与非保证利益分别展示；分红演示不等于实际派发。
- 涉及理赔、核保、税务、跨境资金、资产隔离的表述，须按个案核实并保留限制条件。
"""


def compose_with_model(user: User, profile: dict, hits: list[dict], title: str) -> tuple[str, str]:
    """有模型时：把检索结果作为资料，按同一结构生成。返回 (文本, 模型名)。"""
    ctx = "\n\n".join(
        f"【参考{i}】《{h['title']}》· {h['heading']}\n{h['text'][:900]}"
        for i, h in enumerate(hits[:4], 1)
    )
    system = (
        "你是香港保险团队的方案顾问，替王炎团队起草内部讨论稿。要求：\n"
        "1. 只使用【参考方案】里的结构与口径，不编造产品名、费率、分红数字。\n"
        "2. 输出 Markdown，固定七节：客户与需求摘要 / 相似的已交付方案 / 建议方案结构 / "
        "用款时间轴 / 与参考方案的差异 / 待确认项 / 口径与限制。\n"
        "3. 方案结构用表格（层、作用、占比、期限、备注）；时间轴用表格。\n"
        "4. 明确写出「本文件为内部讨论稿，不构成收益承诺」，分红与非保证利益分别说明。\n"
        "5. 不确定的地方写「待确认」，不要补全成看起来完整但没依据的数字。\n"
    )
    res = gateway.chat(
        "proposal",
        [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": (
                    f"【客户信息】\n{_profile_text(profile)}\n\n"
                    f"【参考方案】\n{ctx}\n\n"
                    f"请生成方案草稿，标题：{title}"
                ),
            },
        ],
        temperature=0.25,
        max_tokens=2600,
        mock=lambda: compose_local(user, profile, hits, title),
        tenant_id=user.tenant_id,
        employee_id=user.id,
        source="proposal.generate",
    )
    return res.text, res.model


def create(user: User, *, title: str, profile: dict, ip: str = "") -> dict:
    require(user, "proposal.generate")
    hits = similar(user, profile, k=4)
    text, model = compose_with_model(user, profile, hits, title)
    now = now_iso()
    pid = new_id("prp")
    insert(
        "proposal",
        {
            "id": pid, "tenant_id": user.tenant_id, "created_by": user.id, "title": title,
            "client": json.dumps(profile, ensure_ascii=False), "content_md": text,
            "status": "draft",
            "refs": json.dumps(
                [{"doc_id": h["doc_id"], "title": h["title"], "score": h["score"],
                  "heading": h["heading"]} for h in hits],
                ensure_ascii=False,
            ),
            "model": model, "reviewed_by": "", "review_note": "",
            "created_at": now, "updated_at": now,
        },
    )
    audit(user, "proposal.generate", resource_type="proposal", resource_id=pid,
          detail={"title": title, "refs": len(hits), "model": model}, ip=ip)
    return get(user, pid)


def get(user: User, pid: str) -> dict:
    row = q1("SELECT * FROM proposal WHERE id = ? AND tenant_id = ?", (pid, user.tenant_id))
    if not row:
        raise ValueError("方案不存在")
    if row["created_by"] != user.id and not (user.can("proposal.manage") or user.can("proposal.review")):
        raise PermissionError("无权查看他人的方案")
    row["client"] = json_loads(row.get("client"), {})
    row["refs"] = json_loads(row.get("refs"), [])
    creator = q1("SELECT name FROM employee WHERE id = ?", (row["created_by"],))
    row["creator_name"] = (creator or {}).get("name", "")
    return row


def list_for(user: User, status: str = "") -> list[dict]:
    sql = (
        "SELECT p.id, p.title, p.status, p.created_by, p.model, p.created_at, p.updated_at, "
        "       e.name AS creator_name "
        "  FROM proposal p LEFT JOIN employee e ON e.id = p.created_by "
        " WHERE p.tenant_id = ? "
    )
    params: list = [user.tenant_id]
    if not (user.can("proposal.manage") or user.can("proposal.review")):
        sql += " AND p.created_by = ?"
        params.append(user.id)
    if status:
        sql += " AND p.status = ?"
        params.append(status)
    sql += " ORDER BY p.updated_at DESC"
    return q(sql, params)


def save_content(user: User, pid: str, content: str, title: str = "", ip: str = "") -> dict:
    row = get(user, pid)
    if row["status"] in ("approved",) and not user.can("proposal.manage"):
        raise PermissionError("已通过的方案不能直接改，请另存新版本")
    data = {"content_md": content, "updated_at": now_iso()}
    if title:
        data["title"] = title
    if row["status"] == "draft":
        data["status"] = "review"
    update("proposal", {"id": pid}, data)
    audit(user, "proposal.edit", resource_type="proposal", resource_id=pid,
          detail={"title": title or row["title"]}, ip=ip)
    return get(user, pid)


def submit(user: User, pid: str, ip: str = "") -> dict:
    get(user, pid)
    update("proposal", {"id": pid}, {"status": "review", "updated_at": now_iso()})
    audit(user, "proposal.submit", resource_type="proposal", resource_id=pid, ip=ip)
    return get(user, pid)


def review(user: User, pid: str, *, approve: bool, note: str = "", ip: str = "") -> dict:
    require(user, "proposal.review")
    row = get(user, pid)
    update(
        "proposal", {"id": pid},
        {
            "status": "approved" if approve else "draft",
            "reviewed_by": user.id,
            "review_note": note,
            "updated_at": now_iso(),
        },
    )
    audit(user, "proposal.review", resource_type="proposal", resource_id=pid,
          detail={"approve": approve, "note": note, "title": row["title"]},
          risk="medium", ip=ip)
    return get(user, pid)
