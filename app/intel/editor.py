"""把采集到的标题，编辑成一份能读的简报。

采集器交上来的是「谁在哪天发了一篇稿」，标题还多半是机构的英文写法，
例如「Hong Kong's Latest Foreign Currency Reserve Assets Figures Released」。
这种东西直接贴进简报，读者看到的不是简报，是数据库导出。

这一层做的是**规则编辑**，只做三个确定性动作：

1. **认出话题**：同一类公告永远用同一套中文说法（今天、下月、明年都是这句）；
2. **补一句意义**：写给保险公司团队看的——客户会怎么问、顾问该怎么答、别用错什么话术；
3. **降级与丢弃**：票据投标、储备资产这类例行发布不进正文；与保险无关的政府新闻直接丢掉。

不做事实推断：数字只用采集器给的，规则里不写任何会被时间淘汰的具体数值。
接上大模型后，这层退为兜底与「事实锚点」，模型在它的骨架上写成连贯的段落。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

#: 板块，顺序就是读者关心程度的顺序
SEC_REG = "监管与合规"
SEC_FLOW = "跨境资金与香港市场"
SEC_RATE = "利率、汇率与黄金"
SEC_US = "美股"
SEC_HK = "港股"
SEC_CN = "A股"
SEC_CO = "公司与产品"
SECTION_ORDER = [SEC_REG, SEC_FLOW, SEC_RATE, SEC_US, SEC_HK, SEC_CN, SEC_CO]


@dataclass(frozen=True)
class Topic:
    key: str
    pattern: re.Pattern
    section: str
    say: str            # 这是什么。{org} {day}会被替换
    why: str = ""       # 对团队意味着什么（没有就不写，绝不硬凑）
    routine: bool = False   # 例行发布：不进正文


def T(pattern: str, section: str, say: str, why: str = "", routine: bool = False) -> Topic:
    return Topic(pattern=re.compile(pattern, re.I), section=section, say=say, why=why,
                 routine=routine, key=pattern[:28])


# 规则顺序＝优先级。越具体越靠前。
TOPICS: list[Topic] = [
    # ---------------------------------------------------------------- 监管与合规
    T(r"scams? and frauds|防詐騙|防诈骗|騙案|骗案|Guard(?:ing)? Against",
      SEC_REG,
      "香港金管局、证监会、保监局与积金局 {day}联合发文，提醒公众警惕冒充监管机构、"
      "冒充金融机构的诈骗，并列出近期高发手法。",
      "这类提示最适合直接转给客户：冒充「保监局职员」「保险公司客服」要求转账、"
      "索取保单或身份资料，是这两年最常见的套路。转给客户时只转原文链接与官方说法，"
      "不要顺着话题去讲产品。"),

    T(r"levy|徵費|征费|annual fee|年費|年费",
      SEC_REG,
      "香港保监局 {day}就年费及保费征费检讨发布消息。征费是监管成本，费率与保单"
      "保证、分红都不是一回事。",
      "客户看到「征费上调」容易以为是保费涨了。可以说清楚三层区别：保费是保单对价、"
      "征费是监管成本、保单费用是产品收费。仍处咨询阶段的，一律说「未生效」。"),

    T(r"consultation|諮詢|咨询",
      SEC_REG,
      "香港保监局 {day}就监管规则展开公众咨询。咨询期的意见会写进最终规则，"
      "公告日与生效日是两件事。",
      "咨询不等于生效。对外只能说「正在咨询、尚未实施」，并注明截止日；"
      "拿咨询内容当卖点促成，是这一行最容易踩的合规问题。"),

    T(r"Risk-based Capital|RBC|資本制度|资本制度|估值及資本",
      SEC_REG,
      "香港保监局 {day}就风险为本资本制度（RBC）的修订发布消息。这是**资本口径**"
      "（公司要留多少资本），不是偿付能力制度重建。",
      "资本口径不改变任何一张保单的条款、保证或红利。二手解读常把它和「分红险要变」"
      "「万用寿险要变」挂钩，缺官方依据，别跟着说。"),

    T(r"Insurance Authority.*[Ss]tatistic|保險業.*統計|保险业.*统计|Market Performance|"
      r"臨時統計|临时统计",
      SEC_REG,
      "香港保监局 {day}公布保险业统计数字，含毛保费与新造保单等全市场口径。",
      "引用时先确认口径：是全市场还是个人业务、是否仍单独公布内地访客数据。"
      "近年内地访客分项已不再单独发布，凡说「内地客户占多少」都要先找到官方出处。"),

    T(r"enforcement|disciplinary|紀律|纪律|制裁|suspension of licence|吊銷",
      SEC_REG,
      "香港保监局 {day}公布执法或纪律处分消息。",
      "内部培训可以用这类个案讲合规红线（销售流程、转介、客户资料），"
      "但对外不要拿个案去影射同业。"),

    T(r"forum|seminar|論壇|论坛|研討會|研讨会|appoints?|委任",
      SEC_REG,
      "香港保监局 {day}发布活动或人事消息。",
      "与保单业务无直接关系，可略。", routine=True),

    # ---------------------------------------------------------------- 跨境资金
    T(r"Offshore Renminbi|離岸人民幣|离岸人民币|Liquidity Tender|流動資金投標|流动资金.*标",
      SEC_FLOW,
      "香港金管局 {day}推出**七天期离岸人民币流动资金投标安排**，银行可用合资格"
      "抵押品向金管局拆借人民币头寸，为离岸市场补充短期流动性。",
      "这类安排的作用是让离岸人民币拆息在季末、缴税期不至于突然飙升。客户若担心"
      "「人民币保单的保费、保单贷款会不会因此变贵」，可以说明这是银行间资金工具，"
      "保单条款、保证与分红都不受影响。"),

    T(r"Renminbi Sovereign Bonds|人民幣國債|人民币国债|Central Moneymarkets",
      SEC_FLOW,
      "财政部 {day}通过金管局的债务工具中央结算系统（CMU）在香港发行人民币国债。",
      "离岸人民币债券供给增加，是「人民币资金在香港有处可去」的一个官方信号。"
      "客户谈人民币资产配置时可以提一句市场在扩容，但不要引申成产品建议。"),

    T(r"Faster Payment System|轉數快|转数快|FPS|QR payment|二維碼|二维码",
      SEC_FLOW,
      "香港金管局与银联国际 {day}推出「转数快 x 银联二维码支付」服务，"
      "两地零售支付实现互通。",
      "客户会问「缴保费是不是更方便」。只说明这是零售支付渠道的互通，"
      "缴费方式与时间仍以公司公布的渠道为准，不要承诺任何缴费便利或优惠。"),

    T(r"Coin Collection|硬幣收集|硬币收集",
      SEC_FLOW,
      "香港金管局 {day}公布硬币收集安排，属例行服务信息。",
      routine=True),

    T(r"Monetary Statistics|貨幣統計|货币统计",
      SEC_FLOW,
      "香港金管局 {day}公布月度货币统计，含存款结构与人民币存款余额。",
      "人民币存款余额是离岸人民币资金池的官方刻度。客户问「人民币到了香港放哪里」，"
      "可以用这个数字说明池子在扩容，但不构成配置建议。"),

    T(r"Residential Mortgage Survey|按揭統計|按揭统计",
      SEC_FLOW,
      "香港金管局 {day}公布月度按揭统计，含新批贷款与按揭申请宗数。",
      "客户问香港楼市时可以引官方数字，但它与保单利益无关，别拿来当促成理由。"),

    T(r"HKMC|按揭證券|按揭证券|infrastructure loan-backed",
      SEC_FLOW,
      "香港按揭证券公司 {day}就基建贷款证券化发布消息。",
      "这是机构层面的资产证券化进展，与个人保单无关，可作为香港债市深度的背景。",
      routine=True),

    T(r"Foreign Currency Reserve Assets|外匯儲備資產|外汇储备资产",
      SEC_FLOW,
      "香港金管局 {day}公布最新外汇储备资产数字，属每月例行发布。",
      routine=True),

    T(r"Exchange Fund Bills|外匯基金票據|外汇基金票据",
      SEC_FLOW,
      "外汇基金票据 {day}投标结果，反映短期港元资金价格，属每周例行发布。",
      routine=True),

    T(r"Abridged Balance Sheet|Currency Board Account|資產負債表|资产负债表",
      SEC_FLOW,
      "香港金管局 {day}公布外汇基金资产负债表摘要，属每月例行发布。",
      routine=True),

    T(r"Financial Leaders Programme|金融學院|金融学院|Academy of Finance",
      SEC_FLOW,
      "香港金融学院 {day}发布培训或活动消息。",
      routine=True),

    T(r"Institutional Government Bonds tender|政府債券.*投標|政府债券.*投标",
      SEC_FLOW,
      "香港政府机构债券 {day}投标结果，属例行发布。",
      routine=True),

    T(r"interest payment for series|派息|付息",
      SEC_FLOW,
      "香港政府债券 {day}派息安排，属例行发布。",
      routine=True),

    T(r"Swap Connect|互換通|互换通|FDR007",
      SEC_RATE,
      "港交所 {day}公布互换通相关安排（在岸人民币利率互换的境外通道）。",
      "这是机构做利率风险管理的工具，与个人保单无关；客户问「人民币利率工具」"
      "时可以说明这一层，不要延伸到产品。"),

    T(r"Exchange Fund Advisory Committee|外匯基金諮詢委員會|外汇基金咨询委员会",
      SEC_FLOW,
      "香港金管局 {day}公布外汇基金咨询委员会会议记录。",
      "讨论内容偏宏观与资产配置，可作为理解香港资金面的背景，不直接涉及保单。"),

    # ---------------------------------------------------------------- 利率汇率
    # 经济预测要排在 FOMC 之前：议息声明与预测摘要同一天发两条，
    # 都落到 FOMC 规则上会写出两句一模一样的话。
    T(r"economic projections|Summary of Economic Projections|經濟預測|经济预测",
      SEC_RATE,
      "美联储 {day}公布议息会议的经济预测摘要，含委员对增长、失业与政策利率的预测区间。",
      "客户容易把它当成「降息时间表」。要说明这是委员的预测区间、不是承诺，"
      "也不要把区间中位数讲成确定路径。"),

    T(r"FOMC|federal funds|Federal Reserve issues|Discount rate|貼現率|贴现率",
      SEC_RATE,
      "美联储 {day}发布货币政策相关公告。联邦基金利率目标区间决定美元短期资金成本。",
      "保费融资的成本基准跟着美元利率走。做杠杆方案的客户要按最新利率重算现金流，"
      "不要沿用上一季的测算表。"),

    T(r"^Adjustment of Base Rate|基本利率|基準利率|Base Rate",
      SEC_RATE,
      "香港金管局 {day}调整基本利率。基本利率是贴现窗的定价基准，跟随美元利率变动。",
      "客户看到「利率调整」会直接问保单会不会变。要说明这是银行间贴现窗的定价，"
      "与保单条款、保证和分红无关；分红与结算利率以公司正式公布为准。"),

    T(r"approval of application|enforcement action|cease and desist",
      SEC_RATE,
      "美联储 {day}发布银行监管类公告（并购审批或执法行动）。",
      routine=True),

    # ---------------------------------------------------------------- 公司与产品
    T(r"AIA|友邦",
      SEC_CO,
      "友邦集团 {day}发布公司公告。",
      "引用业绩时区分两个口径：**集团新业务价值**是公司经营指标，"
      "**保单保证与分红**是客户利益，两者不是一回事。"),

    T(r"對外投資|对外投资|Outbound Investment",
      SEC_FLOW,
      "国家发改委 {day}就对外投资管理发布消息。该办法把居民个人纳入「投资者」范围，"
      "港澳投资参照执行。",
      "「个人赴港投保要不要备案」办法全文没提保险，属解释问题，官方也无问答。"
      "不要让客户听自媒体的两种相反说法，如实说「口径待明确」。"),
]

#: 兜底：这些通道属于一级来源，没命中规则也要保留（宁可留着让人判断）
_KEEP_CHANNELS = {"ia_site", "ia_hist", "ia_mail", "hkma_api"}
#: 这些通道内容杂，没命中规则就丢掉（政府新闻网会夹带大量非金融稿件）
_DROP_CHANNELS = {"info_gov", "fed_rss"}


def _short_day(iso: str) -> str:
    m = re.match(r"\d{4}-(\d{2})-(\d{2})", iso or "")
    return f"{int(m.group(1))}月{int(m.group(2))}日" if m else ""


#: 「监管与合规」这一类的说法都写死了「保监局」「证监会」这类机构名，
#: 只有确认这条确实是保险监管的稿子才能套用，否则会把金管局的稿子说成保监局的。
_IA_HINT = re.compile(
    r"Insurance Authority|保監局|保监局|保險業|保险业|保險公司|保险公司|\bIA\b|MPFA", re.I)


def _short_source(name: str) -> str:
    return (name or "").split("·")[0].strip()


@dataclass
class Entry:
    section: str
    text: str          # 一句话事实（不含链接）
    why: str           # 对团队的意义（可能为空）
    routine: bool
    item: dict

    def render(self) -> str:
        body = self.text if self.text.endswith("。") else self.text + "。"
        if self.why:
            body += self.why
        line = f"- {body}"
        line += f" [原文]({self.item['url']})"
        alt = self.item.get("alt_zh") or {}
        if alt.get("url"):
            line += f" · [中文版]({alt['url']})"
        return line


def _ccpr(item: dict) -> Entry:
    """中间价是每天最稳定的一条，数字在摘要里，直接照抄。

    只留美元与港元两个口径：客户的缴费与换汇都按这两条算，
    欧元英镑一并列出来只是噪音。
    """
    day = _short_day(item.get("published_at"))
    raw = (item.get("summary") or "").strip().rstrip("。；")
    parts = [p.strip() for p in re.split(r"[；;]", raw) if p.strip()]
    keep = [p for p in parts if re.match(r"(USD|HKD)\s*/\s*CNY", p, re.I)]
    rest = [p for p in parts if p not in keep]

    if keep:
        text = f"人民币中间价 {day}：" + "；".join(keep)
        if rest:
            codes = [p.split("/")[0].strip() for p in rest]
            text += f"（另有 {'、'.join(codes)} 共 {len(codes)} 个币种未列）"
    else:
        text = f"人民币中间价 {day}：{raw}" if raw else f"人民币中间价 {day}已发布"
    text += "。"

    return Entry(SEC_RATE, text,
                 "中间价是官方定价口径，客户实际换汇成本以银行成交价加费用为准；"
                 "两者不是一个数，别混着说。", False, item)


def _hibor(item: dict) -> Entry:
    """HIBOR 与总结余：数字来自金管局 API，原样照抄。"""
    day = _short_day(item.get("published_at"))
    raw = (item.get("summary") or "").strip().rstrip("。；")
    text = (f"香港银行同业拆息（HIBOR）{day}：{raw}。" if raw
            else f"香港银行同业拆息（HIBOR）{day}已公布。")
    return Entry(SEC_RATE, text,
                 "HIBOR 是港元短期资金价格，也是保费融资与短期资金成本的参照；"
                 "保单条款、保证与分红不会随拆息直接变动，别把拆息说成保单收益或费率承诺。",
                 False, item)


def _aia(item: dict) -> Entry:
    """友邦集团官网新闻稿（公司公告 / 业绩 / 人事）。"""
    day = _short_day(item.get("published_at") or "")
    title = (item.get("title") or "").strip()
    text = f"友邦集团 {day}发布新闻稿：**{title}**。"
    return Entry(SEC_CO, text,
                 "引用业绩时区分两个口径：**集团新业务价值**是公司经营指标，"
                 "**保单保证与分红**是客户利益，两者不是一回事。", False, item)


#: 股市行情板块：通道 →（板块名，称谓，沟通口径）
_QUOTE_META = {
    "tx_us": (SEC_US, "美股三大指数",
              "美股三大指数反映美元利率与科技股盈利预期，是客户茶余饭后最常问的话题。"
              "指数涨跌与保单的保证利益、分红实现率没有直接关系，只作市场背景来讲；"
              "不拿指数表现对比产品收益，也不给买卖建议。"),
    "tx_hk": (SEC_HK, "港股主要指数",
              "恒生指数、恒生科技与国企指数反映香港市场情绪，投连险与强积金的短期表现可能受其影响；"
              "但保单保证与分红以公司正式公布的为准。客户问港股时只讲事实，"
              "不把指数涨跌当成产品收益承诺，也不作个股推荐。"),
    "tx_cn": (SEC_CN, "A股主要指数",
              "A股主要指数反映内地市场风险偏好。客户若拿 A 股行情来比较储蓄险，"
              "说明两者风险与期限不同：指数是波动资产，保单保证利益看合同条款；"
              "只作背景说明，不构成收益对比或投资建议。"),
}


def _quotes(item: dict) -> Entry:
    """腾讯自选股指数快照：数字来自腾讯行情接口，原样照抄。"""
    sec, label, why = _QUOTE_META[item["channel"]]
    day = _short_day(item.get("published_at") or "")
    raw = (item.get("summary") or "").strip().rstrip("。；")
    text = f"{label} {day}：{raw}。" if raw else f"{label} {day}行情已更新。"
    return Entry(sec, text, why, False, item)


def write(item: dict) -> Entry | None:
    """一条采集结果 → 一条能读的句子。返回 None 表示这条不进简报。"""
    title = item.get("title") or ""
    channel = item.get("channel") or ""

    if channel == "ccpr" or "人民币中间价" in title:
        return _ccpr(item)
    if channel == "hkma_hibor":
        return _hibor(item)
    if channel == "aia_news":
        return _aia(item)
    if channel in _QUOTE_META:
        return _quotes(item)

    org = _short_source(item.get("source_name") or "")
    day = _short_day(item.get("published_at") or "")

    for t in TOPICS:
        if t.section == SEC_REG and not _IA_HINT.search(title):
            continue
        if t.pattern.search(title):
            text = t.say.format(org=org, day=day)
            why = (t.why or "").strip()
            # 例行项不写意义：写了反而像在拔高它的重要性
            return Entry(t.section, text, "" if t.routine else why, t.routine, item)

    # 没命中：一级来源留着（保监局、金管局的稿子不能因为没见过就丢），其余丢掉
    if channel in _KEEP_CHANNELS:
        lead = f"{org} {day}发布新闻稿：" if org and day else f"{org} 发布新闻稿："
        return Entry(_section_by_channel(channel), f"{lead}**{title}**。", "", False, item)

    if channel in _DROP_CHANNELS:
        return None

    return Entry(_section_by_channel(channel), f"{org} {day}：**{title}**。", "", False, item)


def _section_by_channel(channel: str) -> str:
    if channel.startswith("ia"):
        return SEC_REG
    if channel == "hkma_hibor":
        return SEC_RATE
    if channel in ("hkma_api", "ccpr"):
        return SEC_FLOW
    if channel == "fed_rss":
        return SEC_RATE
    if channel == "aia_news":
        return SEC_CO
    if channel in _QUOTE_META:
        return _QUOTE_META[channel][0]
    return SEC_FLOW


def compose(items: list[dict]) -> tuple[list[tuple[str, list[Entry]]], list[Entry]]:
    """按板块归组；返回（正文板块，被降级的例行条目）。"""
    entries = [e for e in (write(it) for it in items) if e is not None]
    routine = [e for e in entries if e.routine]
    body = [e for e in entries if not e.routine]

    # 中间价、HIBOR 与三大市场指数天天有：窗口拉到 10 天后会同时出现好几天的数字。
    # 简报要的是「今天什么价」，不是一排历史数字，所以每类只留最新那一条。
    for ch in ("ccpr", "hkma_hibor", "tx_us", "tx_hk", "tx_cn"):
        rates = [e for e in body if e.item.get("channel") == ch]
        if len(rates) > 1:
            newest = max(rates, key=lambda e: e.item.get("published_at") or "")
            body = [e for e in body if e.item.get("channel") != ch or e is newest]

    # 同一件事常被两条公告写成同一句话（例如议息声明与预测摘要都落到同一条规则），
    # 正文里出现两遍就成了复制粘贴痕迹。同文只留第一条。
    seen: set[str] = set()
    deduped: list[Entry] = []
    for e in body:
        if e.text in seen:
            continue
        seen.add(e.text)
        deduped.append(e)
    body = deduped

    buckets: dict[str, list[Entry]] = {}
    for e in body:
        buckets.setdefault(e.section, []).append(e)
    groups = [(name, buckets[name]) for name in SECTION_ORDER if buckets.get(name)]
    return groups, routine
