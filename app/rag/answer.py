"""检索增强回答：组上下文 → 生成 → 置信度校验 → 留痕。

三条铁律：
1. 回答必须带引用编号，且编号只来自实际检索到的块。
2. 置信度低于阈值时**拒答**，返回「资料里没有」，而不是让模型自由发挥。
3. 每次问答都写审计（谁问的、检索到哪些文档、模型答了什么）。
"""
from __future__ import annotations

import re
import time

from app.core.security import User, audit
from app.db import q
from app.llm import gateway
from app.rag.search import dedupe, retrieve

CONFIDENCE_FLOOR = 0.45
MAX_CONTEXT_CHARS = 4200

_SENT_SPLIT = re.compile(r"(?<=[。！？；!?;])\s*|\n+")


def _spaces(kinds: list[str] | None) -> list[dict] | None:
    if not kinds:
        return None
    marks = ",".join(["?"] * len(kinds))
    return q(f"SELECT id, name, kind FROM knowledge_space WHERE kind IN ({marks})", kinds)


def _build_context(hits: list[dict]) -> str:
    parts, used = [], 0
    for i, h in enumerate(hits, 1):
        head = h["title"] + (f" · {h['heading']}" if h["heading"] else "")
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
        if len(s) >= 8:
            lines.append(s)
    return "。".join(lines)


def _extractive_answer(question: str, hits: list[dict]) -> str:
    """本地引擎：抽取式回答。不生成新句子，只摘录 + 标注来源。

    这比「假装会回答」诚实：没接大模型时，用户看到的每句话都能在原文里找到。
    """
    from app.rag.embed import tokenize

    qset = set(tokenize(question))
    picked: list[tuple[float, str, int]] = []
    for idx, h in enumerate(hits[:3], 1):
        for sent in _SENT_SPLIT.split(_flatten(h["text"])):
            s = sent.strip(" ；。")
            if len(s) < 10:
                continue
            toks = set(tokenize(s))
            hit = len(qset & toks) / len(qset) if qset else 0
            if hit > 0.10:
                picked.append((hit, s, idx))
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
        return "资料里有相关章节，但这一段没有可摘录的完整句子，建议打开原文核对。"
    body = "\n".join(f"- {s} [{i}]" for _, s, i in top)
    return f"资料中的相关表述如下：\n{body}"


def answer(
    user: User,
    question: str,
    *,
    kinds: list[str] | None = ("training",),
    top_k: int = 6,
    ip: str = "",
    source: str = "kb.ask",
) -> dict:
    t0 = time.time()
    spaces = _spaces(list(kinds) if kinds else None)
    space_ids = [s["id"] for s in spaces] if spaces else None
    hits = dedupe(retrieve(user, question, space_ids=space_ids, top_k=top_k))

    if not hits:
        res = {
            "answer": "知识库里还没有可检索的资料。先把课件或讲义导入「培训知识库」，再问一次。",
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
            "answer": (
                "现有资料里找不到可靠依据，这个问题先不给结论。"
                "可以换个说法，或把对应讲义补充进知识库后再问。"
            ),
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
        "你是香港保险团队（UHOPE 区域）的培训知识助手。规则：\n"
        "1. 只依据【资料】回答，不使用资料以外的知识。\n"
        "2. 每个关键结论后用 [编号] 标注来源。\n"
        "3. 资料不足时直接说「资料中没有明确说明」，不要推测。\n"
        "4. 不做任何收益承诺、不承诺核保与理赔结果；涉及税务、跨境资金、监管的表述，"
        "必须提示「以现行规定与正式文件为准」。\n"
        "5. 用简体中文回答，保留原文的专有名词与条款编号。\n"
    )

    res = gateway.chat(
        "kb_answer",
        [
            {"role": "system", "content": system},
            {"role": "user", "content": f"【资料】\n{context}\n\n【问题】{question}"},
        ],
        mock=lambda: _extractive_answer(question, hits),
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

    return {
        "answer": res.text,
        "citations": citations,
        "confidence": confidence,
        "refused": False,
        "model": res.model,
        "status": res.status,
        "cost_cny": res.cost_cny,
        "latency_ms": int((time.time() - t0) * 1000),
        "retrieved": hits,
    }
