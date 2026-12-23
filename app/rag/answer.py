"""检索增强回答：组上下文 → 生成 → 置信度校验 → 留痕。

三条铁律：
1. 回答必须带引用编号，且编号只来自实际检索到的块。
2. 置信度低于阈值时**拒答**，返回「资料里没有」，而不是让模型自由发挥。
3. 每次问答都写审计（谁问的、检索到哪些文档、模型答了什么）。
"""
from __future__ import annotations

import json
import re
import time
from collections import Counter

from app import config
from app.core.security import User, audit
from app.db import q
from app.llm import gateway
from app.rag.search import dedupe, is_boilerplate, retrieve, search_core, strip_fillers
from app.rag.zh import detect_locale, localize, normalize_for_match, to_traditional

#: 语料换成真实网盘后，命中分整体偏低（闲聊约 0.10，真实提问约 0.40~0.55），
#: 阈值定在 0.38：既能挡住无关闲聊，又不会把有依据的问题一律拒掉。可用环境变量覆盖。
CONFIDENCE_FLOOR = float(config._env("CONFIDENCE_FLOOR", "0.38"))
MAX_CONTEXT_CHARS = 4200

_SENT_SPLIT = re.compile(r"(?<=[。！？；!?;])\s*|\n+")


def _spaces(kinds: list[str] | None) -> list[dict] | None:
    if not kinds:
        return None
    marks = ",".join(["?"] * len(kinds))
    return q(f"SELECT id, name, kind FROM knowledge_space WHERE kind IN ({marks})", kinds)


def _historical_year(h: dict) -> int | None:
    """从文档标签读出「年份:20XX」；标记脚本 scripts/mark_historical_docs.py 写入。"""
    try:
        for tag in json.loads(h.get("tags") or "[]"):
            if isinstance(tag, str) and tag.startswith("年份:"):
                return int(tag[3:])
    except (ValueError, TypeError):
        pass
    return None


# ---------------------------------------------------------------- 产品分类题
# 「保险产品有哪几类」这类总览题和单点问答不同：答案不在某一个段落里，
# 而在「产品资料库覆盖了哪些系列」+「分类依据那几段原文」。
# 只靠字面检索会一直被产品册里重复的问卷/免责声明占满，所以单独走一条：
#   1) 资料库标签统计给出覆盖的产品系列（只读元数据，不让模型编造）；
#   2) 从候选里挑出真正在「列举分类」的段落（产品及服务分类、计划类别等）；
#   3) 再拼上普通检索结果一起交给模型。
_TAXONOMY_RE = re.compile(
    r"(?:产品|產品|保险|保險|险种|險種|计划|計劃).{0,10}"
    r"(?:哪几类|哪幾類|哪些类|哪些類|哪几种|哪幾種|有哪几|有哪幾|怎么分|怎麼分|如何分|分类|分類|类别|類別|种类|種類|类型|類型)"
    r"|(?:哪几类|哪幾類|哪些类|哪些類|哪几种|哪幾種|什么类型|什麼類型|分为几类|分為幾類|分几类|分幾類).{0,12}"
    r"(?:产品|產品|保险|保險|险种|險種|计划|計劃)"
)

#: 顶层目录标签/来源标记/年份：不是产品系列
_NON_SERIES_TAGS = {
    "新手", "网盘导入", "历史资料", "产品与条款", "牌照考试与入行", "核保与签单",
    "缴费与保单服务", "理赔", "销售话术与异议", "制度与报酬", "系统与工具",
    "市场与优惠", "培训与会议", "培训", "情报", "范本", "培训知识库", "MDP",
}

#: 产品类别词组（命中越多，说明这段在列举多类产品）
_TAX_GROUPS = (
    ("健康系列",), ("危疾", "重疾"), ("医疗",), ("意外",),
    ("终身寿险", "储蓄寿险", "储蓄", "人寿", "寿险"),
    ("投资相连", "投资连系", "投连"), ("年金",), ("万用", "万能"),
    ("定期寿险",), ("强积金", "强積金"), ("伤残",),
)
_TAX_ENUM = (
    "产品分类", "产品类别", "产品及服务分类", "分类重新命名", "产品类型",
    "产品种类", "产品系列", "险种", "产品资料库", "计划类别",
)


def is_taxonomy_query(question: str) -> bool:
    return bool(_TAXONOMY_RE.search(question or ""))


# ---------------------------------------------------------------- 强积金总览题
# 「强积金有哪些」这类问法很常见，但语料里没有一句「强积金有 A、B、C」：
# 计划名称、21 个成分基金名单、供款/账户类型散在主要计划资料文件、
# 强积金计划说明书（3.1 计划结构 / 3.2 成分基金列表）与成员资料册里。
# 只靠字面检索按「强积金」召回，排前面的大多是各种通告与表格；
# 所以和产品分类题一样单独走一条：从候选中挑出「计划总览」与「基金名单」两段置顶。
_MPF_RE = re.compile(r"(?:强积金|強積金|mpf|积金易|積金易)", re.IGNORECASE)
_MPF_LIST_RE = re.compile(
    r"有哪些|哪些|有邊啲|有边啲|有咩|有乜|有哪|邊啲|边啲|有什麼|有什么|有啥|"
    r"清单|清單|列表|列出|包括|种类|種類|类别|類別|类型|類型|哪几|哪幾|哪一?[个個种種类類隻只]"
)

#: 友邦强积金优选计划的成分基金（用于识别「基金名单」段落，不做答案生成）
_MPF_FUNDS = tuple(
    normalize_for_match(f)
    for f in (
        "美洲基金", "亞歐基金", "中港基金", "全球基金", "亞洲債券基金", "環球債券基金",
        "強積金保守基金", "中港動態資產配置基金", "基金經理精選退休基金", "亞洲股票基金",
        "歐洲股票基金", "大中華股票基金", "北美股票基金", "綠色退休基金", "保證組合",
        "增長組合", "均衡組合", "穩定資本組合", "核心累積基金", "65歲後基金", "退休收益基金",
    )
)
_MPF_LIST_SIGNALS = ("成分基金列表", "計劃結構", "计划结构", "成分基金數目", "成分基金数目", "成分基金名稱", "成分基金名称")
_MPF_OVERVIEW_SIGNALS = ("主要計劃資料文件", "主要计划资料文件", "強積金計劃說明書", "强积金计划说明书", "成員資料冊", "成员资料册")


def is_mpf_list_query(question: str) -> bool:
    q = question or ""
    return bool(_MPF_RE.search(q)) and bool(_MPF_LIST_RE.search(q))


#: 跨产品对比/区别类问法要同时看两边资料，不能只留强积金
_COMPARE_RE = re.compile(r"区别|分別|分别|差异|差異|对比|對比|比较|比較|不同|vs\.?|还是|還是", re.IGNORECASE)


def _mpf_focus(hits: list[dict], question: str) -> list[dict]:
    """提到强积金且不是跨产品对比时，只用讲强积金/MPF 的资料。

    踩过的坑：问「请带出强积金的产品小册子」，「产品小册子 / PTA 号」这类词
    把投资相连计划的文件编号表排到最前，答案只好解释一堆与强积金无关的
    PTA 编号（编号表还是从 PDF 表格里抠出来的，看不出行列关系）。
    过滤后若无命中再退回原始结果，避免把「强积金」问死。
    """
    q = question or ""
    if not _MPF_RE.search(q) or _COMPARE_RE.search(q):
        return hits

    def is_mpf(h: dict) -> bool:
        tags = h.get("tags") or ""
        if isinstance(tags, (list, tuple)):
            tags = " ".join(tags)
        blob = f"{h.get('title') or ''} {h.get('text') or ''} {tags}"
        return bool(_MPF_RE.search(blob))

    kept = [h for h in hits if is_mpf(h)]
    return kept if kept else hits


def mpf_evidence(hits: list[dict], limit: int = 2) -> list[dict]:
    """从候选里挑出「强积金计划总览」与「成分基金名单」两段（排除免责声明套话）。"""
    fund_best: tuple[int, dict] | None = None
    overview_best: tuple[int, dict] | None = None
    seen: set[str] = set()
    for h in hits:
        blob = normalize_for_match(f"{h['text']} {h.get('heading') or ''}")
        if is_boilerplate(blob):
            continue
        fp = blob[:48]
        if fp in seen:
            continue
        funds = sum(1 for f in _MPF_FUNDS if f and f in blob)
        list_sig = sum(1 for k in _MPF_LIST_SIGNALS if normalize_for_match(k) in blob)
        # 基金名单：列举的基金名称越多越好，带「成分基金列表 / 计划结构」抬头加分
        if funds >= 8 or (list_sig and funds >= 4):
            score = funds * 2 + list_sig * 6
            if fund_best is None or score > fund_best[0]:
                fund_best = (score, h)
                seen.add(fp)
                continue
        # 计划总览：写明计划名称与成分基金数目的那一段
        if "友邦强积金优选计划" in blob and "成分基金数目" in blob:
            score = 10 + sum(1 for k in _MPF_OVERVIEW_SIGNALS if normalize_for_match(k) in blob)
            if overview_best is None or score > overview_best[0]:
                overview_best = (score, h)
                seen.add(fp)
    out = []
    if overview_best:
        out.append(overview_best[1])
    if fund_best:
        out.append(fund_best[1])
    return out[:limit]


def product_catalog(user: User, space_ids: list[str] | None) -> str:
    """从资料标签统计产品系列覆盖；无系列标签时返回空串。"""
    if not space_ids:
        return ""
    marks = ",".join(["?"] * len(space_ids))
    rows = q(
        f"SELECT tags FROM document WHERE tenant_id = ? AND status != 'archived' "
        f"AND space_id IN ({marks})",
        [user.tenant_id, *space_ids],
    )
    cnt: Counter = Counter()
    for r in rows:
        try:
            tags = json.loads(r.get("tags") or "[]")
        except ValueError:
            tags = []
        for t in tags:
            if not isinstance(t, str) or t in _NON_SERIES_TAGS or t.startswith(("年份:", "年份：")):
                continue
            cnt[t] += 1
    items = [(t, n) for t, n in cnt.items() if n >= 2]
    items.sort(key=lambda x: (-x[1], x[0]))
    if not items:
        return ""
    lines = [f"资料库当前共 {len(rows)} 篇文档；按产品系列标签统计（同一篇可能归多个系列）："]
    lines += [f"- {t}：{n} 篇" for t, n in items[:20]]
    return "\n".join(lines)


def classification_evidence(hits: list[dict], limit: int = 2) -> list[dict]:
    """从候选里挑出真正在列举产品分类的段落（排除免责声明套话）。"""
    scored: list[tuple[int, dict]] = []
    seen: set[str] = set()
    for h in hits:
        blob = normalize_for_match(f"{h['text']} {h.get('heading') or ''}")
        if is_boilerplate(blob):
            continue
        groups = sum(1 for grp in _TAX_GROUPS if any(k in blob for k in grp))
        enum = sum(1 for k in _TAX_ENUM if k in blob)
        if groups < 3 or enum < 1:
            continue
        fp = blob[:48]
        if fp in seen:
            continue
        seen.add(fp)
        scored.append((2 * enum + groups, h))
    scored.sort(key=lambda x: -x[0])
    return [h for _, h in scored[:limit]]


def _build_context(hits: list[dict]) -> str:
    parts, used = [], 0
    for i, h in enumerate(hits, 1):
        head = h["title"] + (f" · {h['heading']}" if h["heading"] else "")
        year = _historical_year(h)
        if year:
            head += f"（历史资料·{year}）"
        block = f"[{i}] 《{head}》\n{h['text']}"
        if used + len(block) > MAX_CONTEXT_CHARS:
            break
        parts.append(block)
        used += len(block)
    return "\n\n".join(parts)


_TABLE_SEP = re.compile(r"^\|?[\s:\-|]{3,}\|?$")


def _flatten(text: str) -> str:
    """把 Markdown 表格 / 列表压成可读句子。

    讲义里最关键的话往往就写在表格单元格里（客户原话 → 示范回应），
    如果直接按行过滤，最有用的那句会被当成「表格噪声」丢掉。
    """
    lines: list[str] = []
    for raw in (text or "").split("\n"):
        s = raw.strip()
        if not s:
            continue
        if s.startswith("|"):
            if _TABLE_SEP.match(s):
                continue
            cells = [c.strip() for c in s.strip("|").split("|") if c.strip()]
            s = "；".join(cells)
        s = re.sub(r"^[#>*\-\s]+", "", s)
        s = re.sub(r"^\d+[.、]\s*", "", s)
        s = s.replace("**", "")
        # 构建脚本写进正文的来源抬头不是「资料里的表述」，不能被当成答案摘录
        if s.startswith(("分类：", "分类:", "来源：", "来源:")) or "仅供团队内部培训问答" in s:
            continue
        if len(s) >= 8:
            lines.append(s)
    return "。".join(lines)


_NO_HIT = {
    "zh-hans": "知识库里还没有可检索的资料。先把课件或讲义导入「培训知识库」，再问一次。",
    "zh-hant": "知識庫裡還沒有可檢索的資料。先把課件或講義匯入「培訓知識庫」，再問一次。",
    "yue": "知識庫仲未有可以檢索嘅資料。可以先把課件或者講義匯入「培訓知識庫」，然後再問我。",
}
#: 演示系统专用：演示库只放了固定的演示问答，不能叫用户「去导入讲义」
_DEMO_NO_HIT = {
    "zh-hans": "演示知识库只包含本次演示的 9 组问答，这个问题不在演示范围内。可以点首页的示例问题试试。",
    "zh-hant": "演示知識庫只包含本次演示的 9 組問答，這個問題不在演示範圍內。可以點首頁的示例問題試試。",
    "yue": "演示知識庫只包含今次演示嘅 9 組問答，呢條問題唔喺演示範圍入面。可以撳首頁嘅示例問題試下。",
}
_LOW_CONF = {
    "zh-hans": (
        "现有资料里找不到可靠依据，这个问题先不给结论，避免误导客户。"
        "新手可以把问题问得更具体（例如「产品名 + 想确认的步骤」），"
        "或请队长把对应讲义补进知识库后再问。"
    ),
    "zh-hant": (
        "現有資料裡找不到可靠依據，這個問題先不給結論，避免誤導客戶。"
        "可以把問題問得更具體（例如「產品名 + 想確認的步驟」），"
        "或請隊長把對應講義補進知識庫後再問。"
    ),
    "yue": (
        "現有資料入面搵唔到可靠依據，呢條問題暫時唔俾結論，避免誤導客戶。"
        "可以試下問得具體啲（例如「產品名 + 想確認嘅步驟」），"
        "或者請隊長將對應講義補入知識庫之後再問。"
    ),
}
_LANG_RULE = {
    "zh-hans": "用简体中文回答，保留原文的繁体专有名词、产品名与条款编号；",
    "zh-hant": "用户使用繁体中文提问：请用繁体中文（繁體中文）回答，用词贴近香港保险团队习惯；保留原文产品名、条款编号与讲义用词；",
    "yue": (
        "用户使用粤语提问：请用以繁体中文书写的自然粤语回答（可用「係、嘅、咗、唔、睇」等粤语词），"
        "语气像香港团队同事在讲话；引用讲义原文时保留原文，专业术语不要改成内地说法；"
    ),
}


def _extractive_answer(question: str, hits: list[dict], locale: str = "zh-hans") -> str:
    """本地引擎：抽取式回答。不生成新句子，只摘录 + 标注来源。

    这比「假装会回答」诚实：没接大模型时，用户看到的每句话都能在原文里找到。
    """
    from app.rag.embed import tokenize
    from app.rag.search import STOP_BIGRAMS

    #: 去掉「怎么 / 什么 / 可以」这类虚词，否则几乎每句话都算「命中」，
    #: 答案会摘录到完全不相干的句子。
    qset = set(tokenize(search_core(strip_fillers(question)))) - STOP_BIGRAMS
    picked: list[tuple[float, str, int]] = []
    for idx, h in enumerate(hits[:3], 1):
        for sent in _SENT_SPLIT.split(_flatten(h["text"])):
            s = sent.strip(" ；。")
            if len(s) < 10:
                continue
            toks = set(tokenize(s))
            common = qset & toks
            hit = len(common) / len(qset) if qset else 0
            #: 至少命中两个实词 bigram，避免只蹭到「客户」「怎么」就摘一句不相干的话
            if hit > 0.18 and len(common) >= 2:
                picked.append((hit + 0.05 * h["score"], s, idx))
    picked.sort(key=lambda x: -x[0])

    seen: set[str] = set()
    top: list[tuple[float, str, int]] = []
    for item in picked:
        key = item[1][:24]
        if key in seen:
            continue
        seen.add(key)
        top.append(item)
        if len(top) >= 4:
            break

    if not top:
        first = _SENT_SPLIT.split(_flatten(hits[0]["text"]))
        top = [(0, s.strip(" ；。"), 1) for s in first[:2] if len(s.strip()) > 10]
    if not top:
        return localize("资料里有相关章节，但这一段没有可摘录的完整句子，建议打开原文核对。", locale)
    body = "\n".join(f"- {s} [{i}]" for _, s, i in top)
    return localize(f"资料中的相关表述如下：\n{body}", locale)


def _invalidate_kb_docs(tenant_id: str) -> None:
    """零命中/低置信拒答会进入管理员看到的「内容缺口」，目录缓存需失效。"""
    try:
        from app.modules import kb as kb_mod

        kb_mod.invalidate_docs_cache(tenant_id)
    except Exception:  # noqa: BLE001  缓存失效失败不影响主流程
        pass


def answer(
    user: User,
    question: str,
    *,
    kinds: list[str] | None = ("training",),
    top_k: int = 6,
    ip: str = "",
    source: str = "kb.ask",
    locale: str | None = None,
) -> dict:
    t0 = time.time()
    locale = locale or detect_locale(question)
    spaces = _spaces(list(kinds) if kinds else None)
    space_ids = [s["id"] for s in spaces] if spaces else None
    catalog_text = ""
    mpf_list = False
    if is_taxonomy_query(question):
        # 总览题：取更多候选，挑出真正在列举分类的段落放在最前，再补普通检索结果
        all_hits = _mpf_focus(retrieve(user, question, space_ids=space_ids, top_k=200), question)
        evidence = classification_evidence(all_hits)
        hits = dedupe(evidence + dedupe(all_hits))[:top_k]
        catalog_text = product_catalog(user, space_ids)
    elif is_mpf_list_query(question):
        # 强积金总览题：把「计划总览 + 成分基金名单」放在最前，再补普通检索结果
        mpf_list = True
        all_hits = _mpf_focus(retrieve(user, question, space_ids=space_ids, top_k=200), question)
        evidence = mpf_evidence(all_hits)
        hits = dedupe(evidence + dedupe(all_hits))[:top_k]
    else:
        raw_hits = retrieve(user, question, space_ids=space_ids, top_k=max(top_k, 12))
        hits = dedupe(_mpf_focus(raw_hits, question))[:top_k]

    if not hits:
        res = {
            "answer": (_DEMO_NO_HIT[locale] if config.DEMO_MODE else _NO_HIT[locale]),
            "locale": locale,
            "citations": [],
            "confidence": 0.0,
            "refused": True,
            "model": "none",
            "status": "no_hit",
            "latency_ms": int((time.time() - t0) * 1000),
            "retrieved": [],
        }
        audit(user, "kb.ask", resource_type="knowledge", detail={"q": question, "hit": 0}, ip=ip)
        _invalidate_kb_docs(user.tenant_id)
        return res

    top_score = hits[0]["score"]
    confidence = round(min(1.0, top_score), 3)

    if top_score < CONFIDENCE_FLOOR:
        res = {
            "answer": _LOW_CONF[locale],
            "locale": locale,
            "citations": [
                {
                    "index": 1,
                    "doc_id": h["doc_id"],
                    "chunk_id": h.get("chunk_id", ""),
                    "seq": h.get("seq", 0),
                    "title": h["title"],
                    "heading": h["heading"],
                    "score": h["score"],
                    "space": h["space_name"],
                }
                for h in hits[:2]
            ],
            "confidence": confidence,
            "refused": True,
            "model": "guard",
            "status": "low_confidence",
            "latency_ms": int((time.time() - t0) * 1000),
            "retrieved": hits,
        }
        audit(
            user, "ai.output.refused", resource_type="knowledge",
            detail={"q": question, "confidence": confidence}, risk="medium", ip=ip,
        )
        _invalidate_kb_docs(user.tenant_id)
        return res

    context = _build_context(hits)
    system = (
        "你是香港保险团队的新人培训助手，服务对象是入行 0–1 年的保险顾问。\n"
        "回答按这个结构组织：① 先用一句话给直接结论或「这一步该怎么做」；"
        "② 再给 2–4 条能照着做的要点、步骤或资料里的话术原文；"
        "③ 最后给一条注意事项或合规提醒。术语第一次出现时用括号补一句白话解释，"
        "不要堆行业黑话。\n"
        "规则：\n"
        "1. 只依据【资料】（若提供【知识库产品目录】，目录也算资料的一部分，仅用于说明资料库覆盖范围）回答，不使用资料以外的知识。\n"
        "2. 每个关键结论后用 [编号] 标注来源，编号必须对应【资料】里的块。\n"
        "3. 资料不足时直接说「资料中没有明确说明」，不要推测、不要补常识。\n"
        "4. 不做任何收益承诺、不承诺核保与理赔结果；涉及税务、跨境资金、监管的表述，"
        "必须提示「以现行规定与正式文件为准」。\n"
        f"5. {_LANG_RULE[locale]}"
        "引用里带「第 N 页」时，可在结尾提示新人回看原文核对。\n"
        "6. 资料标注「历史资料·年份」时，涉及费率、优惠、奖励、竞赛、监管口径的数字与安排"
        "不可当成现行结论，必须提醒「该出处为 YYYY 年历史资料，以现行正式文件为准」；"
        "通用的流程与话术逻辑仍可引用，但要说明出处年份。\n"
    )
    if catalog_text:
        system += (
            "7. 用户在问「产品有哪几类 / 有哪些类型 / 怎么分类」：先依据【知识库产品目录】列出本知识库"
            "覆盖的产品系列（只列目录中出现的系列与篇数，不要编造目录以外的系列或数字），"
            "再结合【资料】里列举分类的原文说明各类别/计划类别；资料标注历史年份时，"
            "须提醒该分类为 YYYY 年内部通告或旧资料，以现行产品目录与正式文件为准。\n"
        )
    if mpf_list:
        system += (
            "8. 用户在问「强积金有哪些（计划 / 基金 / 产品）」：先直接回答知识库里的强积金计划名称"
            "（友邦强积金优选计划）及资料写明的成分基金数目，再把【资料】中列举的成分基金名称"
            "逐一完整列出（以原文为准，不遗漏、不编造、不增加资料以外的基金）；随后可补充资料提到的"
            "供款/账户类型（强制性供款、自愿性供款、可扣税自愿性供款等）与注意事项。"
            "若不同年份资料的基金名单不一致，以最新计划说明书/主要计划资料文件为准并说明旧资料年份。\n"
        )
    system += (
        "9. 用户说「带出 / 给我 / 发我 / 找某份文件（小册子、表格、讲义等）」时：先用一句话说清资料库中有没有这份文件；"
        "有就直接列出该资料的名称与目录/关键内容，并提示点击引用可看原文；"
        "只有相近资料时，说明「没有 X，但有 Y」，再给出 Y 的内容；"
        "不要拿其他产品线的文件编号表（如 PTA / ADD 编号）充数——那些编号只是原文里的文字，不是下载链接。\n"
    )

    user_content = f"【资料】\n{context}\n\n"
    if catalog_text:
        user_content += f"【知识库产品目录】\n{catalog_text}\n\n"
    user_content += f"【问题】{question}"
    res = gateway.chat(
        "kb_answer",
        [
            {"role": "system", "content": system},
            {"role": "user", "content": user_content},
        ],
        mock=lambda: _extractive_answer(question, hits, locale),
        tenant_id=user.tenant_id,
        employee_id=user.id,
        source=source,
    )

    citations = [
        {
            "index": i,
            "doc_id": h["doc_id"],
            "chunk_id": h.get("chunk_id", ""),
            "seq": h.get("seq", 0),
            "title": h["title"],
            "heading": h["heading"],
            "score": h["score"],
            "space": h["space_name"],
            "version": h["version"],
            "freshness_at": h["freshness_at"],
            "historical_year": _historical_year(h),
        }
        # 与交给模型的【资料】编号一一对应：上下文里有 [5][6]，引用列表就必须有，
        # 否则正文会出现点了没来源的编号（分类总览题会引用到第 5、6 条）。
        for i, h in enumerate(hits, 1)
    ]

    audit(
        user, "ai.output", resource_type="knowledge",
        detail={
            "q": question,
            "model": res.model,
            "status": res.status,
            "confidence": confidence,
            "docs": [c["doc_id"] for c in citations],
        },
        ip=ip,
    )

    # 模型偶尔忽略「用繁体作答」的指令（尤其简体提问时），这里兜底统一转繁，
    # 避免出现「繁體标签 + 简体正文」；已是繁体时转换保持原样。
    answer_text = to_traditional(res.text) if locale == "zh-hant" else res.text
    return {
        "answer": answer_text,
        "citations": citations,
        "confidence": confidence,
        "refused": False,
        "locale": locale,
        "model": res.model,
        "status": res.status,
        "cost_cny": res.cost_cny,
        "latency_ms": int((time.time() - t0) * 1000),
        "retrieved": hits,
    }
