"""把采集条目组装成简报。

两件事必须在代码里做，不能交给模型自由发挥：
1. **筛选**：金管局每天都有「外汇基金票据投标结果」，这类例行公告进简报只会淹掉重点。
   排除规则写死在这里，可复核、可调整。
2. **跨通道去重**：同一件事金管局英文稿 + 政府公报中文稿会各来一条，
   去重时保留层级更高的那条（官方原文优先于转载）。

组装出来的每一条都带编号与原始链接，模型只负责写「对团队的意义」，
不许改标题、不许补事实、不许生成没出现过的数字。
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from app.db import q

#: 例行公告与礼节性稿件：不排除会把简报变成流水账
NOISE = re.compile(
    r"tender results|exchange fund bills|record of discussion|"
    r"^\s*results? of [^.]{0,80}tender|"
    r"approval of application|granted approval|"
    r"投標結果|投标结果|議息紀錄|会议纪录|"
    r"致辭|致辞|論壇|论坛|代表團|代表团|開幕|开幕|典禮|典礼|酒會|酒会|"
    r"參觀|参观|拜訪|拜访|午宴|晚宴",
    re.I,
)

#: 中英概念表：跨通道去重靠它。同一件事金管局出英文稿、政府公报出中文稿，
#: 字符串比对必然失败，但概念集合能对上。
CONCEPTS = [
    ("rmb", r"人民幣|人民币|\brmb\b|renminbi"),
    ("offshore", r"離岸|离岸|offshore"),
    ("liquidity", r"流動資金|流动资金|liquidity"),
    ("tender", r"投標|投标|tender"),
    ("reserve", r"儲備|储备|reserve"),
    ("fx", r"外匯|外汇|foreign currency"),
    ("exchange_fund", r"外匯基金|外汇基金|exchange fund"),
    ("bills", r"票據|票据|\bbills?\b"),
    ("insurance", r"保險|保险|insurance"),
    ("levy", r"徵費|征费|levy"),
    ("consultation", r"諮詢|咨询|consultation"),
    ("bond", r"債券|债券|\bbonds?\b"),
    ("rate", r"利率|interest rate|hibor"),
    ("scam", r"詐騙|诈骗|scam|fraud"),
    ("infra", r"基建|infrastructure"),
    ("retail", r"零售|retail"),
    ("sovereign", r"國債|国债|sovereign"),
    ("mof", r"財政部|财政部|ministry of finance"),
    ("cmu", r"\bcmu\b|債務工具中央結算|债务工具中央结算"),
    ("seven_day", r"\b7[- ]day\b|七天|7天"),
    ("stress_test", r"壓力測試|压力测试|stress test"),
    ("capital", r"資本|资本|capital"),
]
_CONCEPT_PATTERNS = [(name, re.compile(pat, re.I)) for name, pat in CONCEPTS]


def _concepts(title: str) -> set[str]:
    return {name for name, pat in _CONCEPT_PATTERNS if pat.search(title)}

#: 有客户沟通价值的关键词：命中则优先保留
VALUABLE = re.compile(
    r"consultation|consult|guideline|circular|policy|liquidity|reserve|"
    r"renminbi|rmb|interest rate|hibor|exchange rate|scam|fraud|warning|"
    r"insurance|premium|levy|capital|stress test|\bAIA\b|友邦|指数行情|美股|港股|A股|"
    r"諮詢|咨询|指引|通函|政策|流動資金|流动资金|儲備|储备|人民幣|人民币|"
    r"利率|拆息|匯率|汇率|詐騙|诈骗|警示|保險|保险|保費|保费|徵費|征费|資本|資本",
    re.I,
)

#: 条目归入哪个小节
SECTIONS = [
    ("监管动态", re.compile(
        r"insurance|premium|levy|consultation|guideline|circular|"
        r"保險|保险|保費|保费|徵費|征费|諮詢|咨询|指引|通函", re.I)),
    ("跨境资金与香港市场", re.compile(
        r"renminbi|rmb|liquidity|reserve|exchange|remittance|cross-boundary|"
        r"人民幣|人民币|流動資金|流动资金|儲備|储备|跨境|匯率|汇率|離岸|离岸", re.I)),
    ("利率与价格", re.compile(
        r"interest rate|hibor|federal funds|fomc|monetary|"
        r"利率|拆息|聯邦基金|联邦基金|貨幣政策|货币政策", re.I)),
    ("美股", re.compile(r"美股|道琼斯|纳指|纳斯达克|标普500|道瓊斯|納指|納斯達克|標普500", re.I)),
    ("港股", re.compile(r"港股|恒生指数|恒生科技|国企指数|恆生指數|國企指數", re.I)),
    ("A股", re.compile(r"A股|上证指数|深证成指|创业板指|沪深300|上證指數|深證成指|創業板指|滬深300", re.I)),
]


def _norm_title(t: str) -> str:
    """粗归一：去掉空白与标点，用于判断「两条是不是同一件事」。"""
    return re.sub(r"[\s\-—·、,，。.：:；;（）()《》\"'“”‘’]+", "", t).lower()


def _same_event(a: str, b: str) -> bool:
    """同一天 + 概念高度重合 → 判定为同一件事（用于中英稿去重）。"""
    na, nb = _norm_title(a), _norm_title(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    short, long_ = (na, nb) if len(na) <= len(nb) else (nb, na)
    if len(short) >= 12 and short in long_:
        return True
    ca, cb = _concepts(a), _concepts(b)
    if not ca or not cb:
        return False
    inter = ca & cb
    return len(inter) >= 2 and len(inter) / len(ca | cb) >= 0.5


def _has_cjk(s: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", s or ""))


def select_items(tenant_id: str, day_from: str, day_to: str, *, limit: int = 17) -> list[dict]:
    # 公司稿（友邦官网）是低频的：10 天窗口经常一条都没有，「公司与产品」板块
    # 就长期空着。这里给 aia_news 单独放宽到最近 90 天，只取最新那一条，
    # 日期照实显示，不冒充今天新闻。
    company_from = (date.fromisoformat(day_from) - timedelta(days=80)).isoformat()
    rows = q(
        """SELECT * FROM intel_item
            WHERE tenant_id = ?
              AND ( (published_at >= ? AND published_at <= ?)
                    OR (channel = 'aia_news' AND published_at >= ?) )
            ORDER BY tier ASC, published_at DESC""",
        (tenant_id, day_from, day_to, company_from),
    )
    kept: list[dict] = []
    for r in rows:
        if NOISE.search(r["title"]):
            continue
        dup = next((k for k in kept if _same_event(r["title"], k["title"])), None)
        if dup is not None:
            # 同一件事：官方原稿留下，另一语言的版本挂成「中文版 / 英文版」，方便对照
            if _has_cjk(r["title"]) and not _has_cjk(dup["title"]):
                dup["alt_zh"] = {"title": r["title"], "url": r["url"],
                                 "source": r["source_name"], "date": r["published_at"]}
            elif _has_cjk(dup["title"]) and not _has_cjk(r["title"]):
                dup.setdefault("alt_en", {"title": r["title"], "url": r["url"],
                                          "source": r["source_name"], "date": r["published_at"]})
            continue
        kept.append(r)

    # 每日行情（人民币中间价 / HIBOR 与总结余 / 美股、港股、A股指数）只留窗口内最新一条。
    # 10 天窗口里这些每天都有一条，全算「有价值」会把金管局的支付卡统计、
    # SVF 统计这类真正的新闻稿挤出候选上限，简报反而变空。
    _DAILY = ("ccpr", "hkma_hibor", "tx_us", "tx_hk", "tx_cn")
    _newest: dict[str, str] = {}
    for r in kept:
        ch = r.get("channel")
        if ch in _DAILY and (r.get("published_at") or "") > _newest.get(ch, ""):
            _newest[ch] = r.get("published_at") or ""
    kept = [r for r in kept
            if r.get("channel") not in _DAILY or (r.get("published_at") or "") == _newest.get(r.get("channel"))]
    # 公司稿放宽到 90 天后只保留最新一条
    company = [r for r in kept if r.get("channel") == "aia_news"]
    if len(company) > 1:
        newest_co = max(company, key=lambda r: r.get("published_at") or "")
        kept = [r for r in kept if r.get("channel") != "aia_news" or r is newest_co]

    # 有沟通价值的排前面，同级内保持时间倒序
    # 稳定排序：同类别内沿用 SQL 的日期倒序，不把最旧的翻上来
    kept.sort(key=lambda r: (0 if VALUABLE.search(r["title"]) else 1, r["tier"]))
    valuable = [r for r in kept if VALUABLE.search(r["title"])]
    rest = [r for r in kept if not VALUABLE.search(r["title"])]
    picked = (valuable + rest)[:limit]

    for i, r in enumerate(picked, 1):
        r["no"] = i
        r["section"] = _section_of(r["title"], r["channel"])
    return picked


def _section_of(title: str, channel: str) -> str:
    for name, pat in SECTIONS:
        if pat.search(title):
            return name
    if channel == "ccpr":
        return "跨境资金与香港市场"
    if channel == "fed_rss":
        return "利率与价格"
    if channel == "tx_us":
        return "美股"
    if channel == "tx_hk":
        return "港股"
    if channel == "tx_cn":
        return "A股"
    return "其他动态"


def group(items: list[dict]) -> list[tuple[str, list[dict]]]:
    order = ["监管动态", "跨境资金与香港市场", "利率与价格", "美股", "港股", "A股", "其他动态"]
    buckets: dict[str, list[dict]] = {}
    for it in items:
        buckets.setdefault(it["section"], []).append(it)
    return [(name, buckets[name]) for name in order if buckets.get(name)]


def gaps(channels: list[dict]) -> list[dict]:
    return [c for c in channels if not c.get("ok")]


def render_facts(items: list[dict]) -> str:
    """给模型的「事实清单」：只有标题、日期、来源、链接，没有解读。"""
    lines = []
    for it in items:
        block = (
            f"[{it['no']}] {it['title']}\n"
            f"    来源：{it['source_name']}（T{it['tier']}）\n"
            f"    日期：{it['published_at'] or '未标注'}\n"
            f"    链接：{it['url']}\n"
            + (f"    数据：{it['summary']}\n" if it.get("summary") else "")
        )
        zh = it.get("alt_zh")
        if zh:
            block += f"    中文版：{zh['title']}（{zh['source']}）{zh['url']}\n"
        lines.append(block)
    return "\n".join(lines)
