"""混合检索：BM25（关键词）+ 哈希向量（字面相似）→ 绝对分数标定 → 排序。

两个必须坚持的点：
1. **ACL 在 SQL 阶段过滤**，不是查完再筛 —— 后者一旦某处忘了过滤就是越权。
2. **分数用绝对标定**，不做「候选集内归一化」。后者会让再差的一组材料
   也产生一个 1.0 的第一名，于是无关问题也会被自信地回答出来。
"""
from __future__ import annotations

import math
from collections import Counter

from app.core.security import User, doc_acl_clause
from app.db import q
from app.rag.embed import cosine, embed_one, from_blob, tokenize

K1 = 1.5
B = 0.75

#: 绝对标定常数：把原始 BM25 / 余弦映射到 0~1。
#: BM_SCALE 按本库实测取 30：真实问题命中约 30~47，闲聊问题约 15，
#: 取 14 会让所有查询都饱和到 1.0，分数就失去区分度（踩过的坑）。
BM_SCALE = 30.0
VEC_SCALE = 0.38
W_BM, W_VEC, W_TITLE = 0.50, 0.30, 0.20

#: 问句里的高频虚词：它们几乎每篇都出现，参与打分只会抬高所有人的分数。
STOP_BIGRAMS = {
    "怎么", "么样", "什么", "今天", "明天", "天气", "可以", "我们", "你们", "他们",
    "这个", "那个", "一下", "请问", "如何", "是否", "多少", "为什", "怎样", "帮我",
}


def _bm25(query_tokens: list[str], docs: list[dict]) -> list[float]:
    n = len(docs)
    if not n or not query_tokens:
        return [0.0] * n
    doc_tokens = [tokenize(d["text"] + " " + (d.get("heading") or "")) for d in docs]
    avgdl = sum(len(t) for t in doc_tokens) / n or 1.0

    df: Counter = Counter()
    for toks in doc_tokens:
        for t in set(toks):
            df[t] += 1

    scores = []
    for toks in doc_tokens:
        tf = Counter(toks)
        dl = len(toks) or 1
        s = 0.0
        for term in query_tokens:
            if term not in tf:
                continue
            idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
            s += idf * (tf[term] * (K1 + 1)) / (tf[term] + K1 * (1 - B + B * dl / avgdl))
        scores.append(s)
    return scores


def _fetch(user: User, space_ids: list[str] | None, kinds: list[str] | None, limit: int) -> list[dict]:
    clause, params = doc_acl_clause(user, "c")
    sql = (
        "SELECT c.id, c.doc_id, c.space_id, c.seq, c.heading, c.text, c.embedding, "
        "       c.token_len, d.title, d.status, d.freshness_at, d.version, d.tags, "
        "       s.name AS space_name, s.kind AS space_kind "
        "  FROM chunk c "
        "  JOIN document d ON d.id = c.doc_id "
        "  JOIN knowledge_space s ON s.id = c.space_id "
        f" WHERE {clause} AND d.status != 'archived' "
    )
    p = list(params)
    if kinds:
        marks = ",".join(["?"] * len(kinds))
        sql += f" AND s.kind IN ({marks})"
        p.extend(kinds)
    if space_ids:
        marks = ",".join(["?"] * len(space_ids))
        sql += f" AND c.space_id IN ({marks})"
        p.extend(space_ids)
    sql += " LIMIT ?"
    p.append(limit)
    return q(sql, p)


def retrieve(
    user: User,
    query: str,
    *,
    space_ids: list[str] | None = None,
    kinds: list[str] | None = None,
    top_k: int = 6,
    limit: int = 600,
) -> list[dict]:
    """返回按相关度降序的块列表，每项含 score(0~1) 与两路原始分。"""
    query = (query or "").strip()
    if not query:
        return []
    docs = _fetch(user, space_ids, kinds, limit)
    if not docs:
        return []

    qtokens = [t for t in tokenize(query) if t not in STOP_BIGRAMS]
    if not qtokens:
        return []
    bm25 = _bm25(qtokens, docs)
    qvec = embed_one(query)
    vec = [cosine(qvec, from_blob(d["embedding"])) for d in docs]
    qset = set(qtokens)

    scored = []
    for i, d in enumerate(docs):
        bm_abs = min(1.0, bm25[i] / BM_SCALE)
        vec_abs = min(1.0, max(0.0, vec[i]) / VEC_SCALE)
        head = f"{d['title']} {d.get('heading') or ''}"
        title_hit = 1.0 if any(t in head for t in qset if len(t) > 1) else 0.0
        rel = W_BM * bm_abs + W_VEC * vec_abs + W_TITLE * title_hit

        dtokens = set(tokenize(d["text"] + " " + (d.get("heading") or "")))
        coverage = len(qset & dtokens) / len(qset) if qset else 0.0

        scored.append(
            {
                "chunk_id": d["id"],
                "doc_id": d["doc_id"],
                "space_id": d["space_id"],
                "space_name": d["space_name"],
                "space_kind": d["space_kind"],
                "title": d["title"],
                "heading": d["heading"],
                "text": d["text"],
                "version": d["version"],
                "freshness_at": d["freshness_at"],
                "score": round(rel, 4),
                "bm25": round(bm_abs, 4),
                "vector": round(vec_abs, 4),
                "coverage": round(coverage, 4),
            }
        )

    scored.sort(key=lambda x: -x["score"])
    return scored[:top_k]


def dedupe(hits: list[dict], per_doc: int = 2) -> list[dict]:
    """同一文档最多保留 2 个块。

    引用编号按块给，同一份文档出现三次会让 [1][2][3] 指向同一页，
    用户点开发现「来源重复」，会怀疑系统在凑数。
    """
    seen: dict[str, int] = {}
    out = []
    for h in hits:
        n = seen.get(h["doc_id"], 0)
        if n >= per_doc:
            continue
        seen[h["doc_id"]] = n + 1
        out.append(h)
    return out
