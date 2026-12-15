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

from app import config
from app.core.security import User, audit
from app.db import q
from app.llm import gateway
from app.rag.search import dedupe, retrieve
from app.rag.zh import detect_locale, localize, to_traditional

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
    qset = set(tokenize(question)) - STOP_BIGRAMS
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
    hits = dedupe(retrieve(user, question, space_ids=space_ids, top_k=top_k))

    if not hits:
        res = {
            "answer": _NO_HIT[locale],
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
        return res

    context = _build_context(hits)
    system = (
        "你是香港保险团队的新人培训助手，服务对象是入行 0–1 年的保险顾问。\n"
        "回答按这个结构组织：① 先用一句话给直接结论或「这一步该怎么做」；"
        "② 再给 2–4 条能照着做的要点、步骤或资料里的话术原文；"
        "③ 最后给一条注意事项或合规提醒。术语第一次出现时用括号补一句白话解释，"
        "不要堆行业黑话。\n"
        "规则：\n"
        "1. 只依据【资料】回答，不使用资料以外的知识。\n"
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

    res = gateway.chat(
        "kb_answer",
        [
            {"role": "system", "content": system},
            {"role": "user", "content": f"【资料】\n{context}\n\n【问题】{question}"},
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
            "title": h["title"],
            "heading": h["heading"],
            "score": h["score"],
            "space": h["space_name"],
            "version": h["version"],
            "freshness_at": h["freshness_at"],
            "historical_year": _historical_year(h),
        }
        for i, h in enumerate(hits[:4], 1)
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
