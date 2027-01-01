"""混合检索：FTS 召回 → BM25（关键词）+ 哈希向量（字面相似）→ 绝对分数标定 → 排序。

三个必须坚持的点：
1. **ACL 在 SQL 阶段过滤**，不是查完再筛 —— 后者一旦某处忘了过滤就是越权。
2. **分数用绝对标定**，不做「候选集内归一化」。后者会让再差的一组材料
   也产生一个 1.0 的第一名，于是无关问题也会被自信地回答出来。
3. **候选先从全库召回**，不能靠 `LIMIT 600` 扫最早插入的 600 个块 ——
   素材上量之后，后面的资料会永远检索不到（本项目踩过的坑）。
   FTS 索引缺失/关闭时走 `_scan_candidates` 分批扫全库，不许退回 LIMIT 取前 N 行。
"""
from __future__ import annotations

import heapq
import math
import re
from collections import Counter

from app import config
from app.core.security import User, doc_acl_clause
from app.db import q
from app.rag.embed import cosine, embed_one, from_blob, tokenize, tokenize_normalized
from app.rag.path_index import match_folders, norm_path
from app.rag.zh import normalize_for_match, to_traditional

K1 = 1.5
B = 0.75

#: 绝对标定常数：把原始 BM25 / 余弦映射到 0~1。
#: BM_SCALE 按本库实测取 30：真实问题命中约 30~47，闲聊问题约 15，
#: 取 14 会让所有查询都饱和到 1.0，分数就失去区分度（踩过的坑）。
#: 语料规模变化后可用环境变量 BM_SCALE 现场校准，不必改代码。
BM_SCALE = float(config._env("BM_SCALE", "30"))
VEC_SCALE = 0.38
W_BM, W_VEC, W_TITLE = 0.50, 0.30, 0.20
#: 目录路径精确归属：命中产品目录的块加 PATH_BOOST，目录外块乘 OUT_FOLDER_FACTOR。
#: 解决「输入产品名却被同系列长册/会议记录刷榜」的问题（实测 AVPU 附加契约 Top40 为 0）。
PATH_BOOST = float(config._env("PATH_BOOST", "0.35"))
#: 别名目录兜底时，同内容通用条款（跨多个产品目录重复）的保留系数，
#: 让标题明确点名该产品的专属资料排在前面，同时保留通用条款间的相对排序
ALIAS_GENERIC_FACTOR = float(config._env("ALIAS_GENERIC_FACTOR", "0.75"))
OUT_FOLDER_FACTOR = float(config._env("OUT_FOLDER_FACTOR", "0.55"))
FOLDER_CHUNK_LIMIT = int(config._env("FOLDER_CHUNK_LIMIT", "4000"))
#: 目录型提问中每篇原始文档 / 每个子目录类型最多进入 top_k 的块数，
#: 防止长保单契约霸占引用名额，让小册子 / 助销配套等原始资料都能出现
FOLDER_PER_DOC = int(config._env("FOLDER_PER_DOC", "2"))
FOLDER_PER_SUBDIR = int(config._env("FOLDER_PER_SUBDIR", "2"))
#: 目录块两阶段筛选：先用廉价字面命中按每篇文档挑出最有希望的若干块，
#: 再对这批短名单做全文规范化 / BM25 / 向量精排。这样既保留「每篇原始文档
#: 都能入选」的引用多样性，又避免 4,000 块 × 每块数万字全量重算拖到 15 秒。
FOLDER_STAGE1_PER_DOC = int(config._env("FOLDER_STAGE1_PER_DOC", "3"))
FOLDER_STAGE1_MAX = int(config._env("FOLDER_STAGE1_MAX", "600"))

#: 常见文件类型词：提问点名「产品小册子 / 保单契约 / 助销配套」时据此优先展示同类
_SUBDIR_LABELS = tuple(
    norm_path(x) for x in (
        "保單契約", "助銷配套", "產品小冊子", "宣傳單張", "產品內容", "產品資料冊", "通告",
    )
)


def _subdir_key(title: str) -> str:
    """标题中 `__` 后的第一层子目录（规范化），用于按文件类型分散引用。"""
    parts = (title or "").split("__")
    return norm_path(parts[1]) if len(parts) >= 2 else ""


def _subdir_relevance(title: str, qn: str) -> int:
    """该文档所属子目录类型是否被提问点名（命中的类型词个数）。"""
    key = _subdir_key(title)
    if not key or not qn:
        return 0
    return sum(1 for lab in _SUBDIR_LABELS if lab and lab in key and lab in qn)

#: 新人常用口语 → 资料里的书面说法。只用于「召回」，绝不作为答案依据：
#: 新手会问「客户说怕锁太久怎么回应」，讲义却写成「流动性 / 现金价值 / 异议处理」。
#: 不补这一层，口语提问在专业资料里几乎检索不到东西。
QUERY_EXPANSION: list[tuple[tuple[str, ...], tuple[str, ...]]] = [
    (("怕锁太久", "锁太久", "鎖太久", "锁死", "鎖死", "资金锁", "資金鎖"),
     ("流动性", "現金價值", "现金价值", "提取", "退保", "資金靈活", "资金灵活")),
    (("买房", "買房", "要用钱", "要用錢", "结婚用", "結婚用", "教育金"),
     ("提取", "靈活", "现金价值", "現金價值", "部分退保", "用款")),
    (("怎么回应", "怎麼回應", "怎么回答", "如何回应", "客户说", "客戶說", "异议", "異議"),
     ("話術", "话术", "異議處理", "异议处理", "回應", "回应", "示範", "示范")),
    (("核保", "體檢", "体检", "既往症"), ("健康告知", "核保指引", "財務核保", "财务核保", "病歷")),
    (("理赔", "理賠", "索赔", "索償", "赔偿", "賠償", "claim"),
     ("索償文件", "索赔文件", "理賠申請", "理赔申请", "住院收據", "理賠指引", "理赔指引")),
    (("佣金", "報酬", "报酬", "收入"), ("佣金表", "報酬及福利", "报酬及福利", "獎賞", "奖赏")),
    (("医疗险", "醫療險", "医保", "醫保"),
     ("醫療保險", "医疗保险", "醫療", "医疗", "住院", "手術", "手术", "保障")),
    (("重疾险", "重疾險", "重疾", "危疾", "重大疾病"),
     ("危疾", "重疾", "重大疾病", "嚴重疾病", "严重疾病", "危疾保障")),
    (("储蓄险", "儲蓄險", "储蓄", "儲蓄", "教育金"),
     ("儲蓄", "储蓄", "現金價值", "现金价值", "教育金", "部分提取")),
    (("分红", "分紅", "红利", "紅利"), ("非保證", "非保证", "示範", "示范", "利益說明", "利益说明")),
    (("意外险", "意外險", "意外"), ("意外保險", "意外保险", "意外保障", "傷殘", "伤残")),
    (("寿险", "壽險", "人寿", "人壽"), ("人壽", "人寿", "身故", "保障", "受益人")),
    # 强积金 / MPF：香港团队常直接用英文缩写，补上中英对照；这类题不要套用
    # 上面的「保险产品分类」扩展（险种词会把医疗/人寿资料拉进来）。
    (("强积金", "強積金", "mpf", "积金易", "積金易"),
     ("强积金", "強積金", "mpf", "友邦强积金优选计划", "成分基金", "积金易")),
]
#: 「保险产品有哪几类」这类分类题：讲义里通常写成「產品類別 / 產品類型 / 險種」，
#: 不带这层扩展时，三个字的滑动窗口几乎对不上，只能靠「保險」「產品」乱撞。
#: 单独放一组：强积金/MPF 问题命中「有哪些产品」时不应套用险种词。
_TAXONOMY_KEYS = (
    "哪几类", "哪幾類", "哪些类", "哪些類", "哪几种", "哪幾種", "分为几类", "分為幾類",
    "产品分类", "產品分類", "产品类别", "產品類別", "产品种类", "產品種類", "产品类型", "產品類型",
    "险种", "險種", "有哪些产品", "有哪些產品", "产品有哪些", "產品有哪些",
)
_TAXONOMY_ADDS = (
    "产品类别", "产品类型", "产品种类", "产品分类", "险种", "人寿", "储蓄", "医疗", "危疾",
    "意外", "投资相连", "年金",
)
W_EXPAND = 0.06

#: 产品册里的免责声明/「重要事项」套话：匹配度高但没有信息量，降权处理
_BOILERPLATE_MARKERS = (
    "不应视作内容提及", "不應視作內容提及",
    "有关财务需要分析及产品销售之重要事项", "有關財務需要分析及產品銷售之重要事項",
    "此文件只在香港及澳门使用", "此文件只在香港及澳門使用",
)
BOILER_PENALTY = 0.15


def is_boilerplate(text: str) -> bool:
    """正文/规范形文本里是否只有产品册免责声明、『重要事项』这类套话。"""
    return any(m in text for m in _BOILERPLATE_MARKERS)

#: 口语提问里常见的开场白：只影响召回，不改变用户原问题（问题仍原样交给大模型）。
#: 不剥掉「我是保险新手，请告诉我」这类字，BM25 / 向量会被这些对资料无意义的词占满。
_LEAD_FILLER_RE = re.compile(
    r"^\s*(?:"
    r"(?:你好|您好|嗨|hi|hello)[，,。！!、\s]*"
    r"|(?:我(?:是|係|系))?[^，,。！？!?]{0,10}(?:新手|新人)[，,。！!？?\s]*"
    r"|(?:请问一下|请问|請教一下|請教|我想问一下|我想問一下|我想问|我想問|我想知道"
    r"|请告诉我|請告訴我|可以告诉我|可以告訴我|帮我看看|幫我看看|帮我|幫我|告诉我|告訴我)"
    r"[，,。！!？?\s]*"
    r")+",
    re.IGNORECASE,
)


def strip_fillers(query: str) -> str:
    """去掉开场白，留下真正用来检索的问题。剥完为空则退回原句。"""
    q = (query or "").strip()
    core = _LEAD_FILLER_RE.sub("", q, count=1).strip(" ，,。！!？?")
    return core or q


#: 问句里的疑问词/尾缀：只剥掉「问法」本身，不动问题里的实词。
#: 不剥的话，「强积金有哪些」的「有哪 / 哪些」二元组会把全库所有含「有哪些」的
#: 讲义顶到前面（实测前两条是 MDRT 疑虑、卓健医疗网络），真正的强积金资料反而排第五。
_QUESTION_WORDS = tuple(sorted({
    "有哪幾類", "有哪几类", "有哪幾種", "有哪几种", "有哪幾個", "有哪几个",
    "有邊啲", "有边啲", "有乜嘢", "有咩", "有乜",
    "有哪些", "有甚麼", "有什麼", "有什么", "有啥",
    "哪幾類", "哪几类", "哪幾種", "哪几种", "哪些類", "哪些类", "哪些類型", "哪些类型",
    "哪些", "哪類", "哪类", "哪種", "哪种", "哪個", "哪个", "哪一種", "哪一种", "哪一類", "哪一类",
    "是什麼意思", "是什么意思", "什麼意思", "什么意思", "咩意思",
    "是什麼", "是什麼", "是什么", "是甚麼", "是咩", "係咩", "系咩", "是啥",
    "什麼", "甚麼", "什么",
    "怎麼樣", "怎么样", "怎麼", "怎么", "怎樣", "怎样", "如何", "點樣", "点样",
    "有什麼不同", "有什么不同", "有什麼分別", "有什么分别", "有什麼區別", "有什么区别",
    "有何區別", "有何区别", "有咩分別", "有咩分别", "有咩唔同",
    "分別", "分别", "區別", "区别", "差異", "差异", "不同",
}, key=len, reverse=True))
_QUESTION_RE = re.compile("|".join(re.escape(w) for w in _QUESTION_WORDS), re.IGNORECASE)
_TAIL_PARTICLE_RE = re.compile(r"[吗嗎呢吧啊呀啦]+$")


def search_core(query: str) -> str:
    """用于召回/词法打分的实词核心：在 strip_fillers 之后再去掉「有哪些 / 是什么 / 怎么」等问法。

    扩展词仍按 strip_fillers 后的 core 计算（「产品有哪几类」的扩展依赖「哪几类」），
    这里只影响 FTS 词、BM25 词、向量与字面探针。剥完为空则退回原句。
    """
    q = (query or "").strip()
    s = _QUESTION_RE.sub(" ", q)
    s = _TAIL_PARTICLE_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip(" ，,。！!？?、")
    return s or q


def expansion_terms(query: str) -> list[str]:
    """口语→术语扩展；对原文、规范形与小写形式各匹配一次（兼容繁体、粤语与英文缩写大小写）。"""
    norm = normalize_for_match(query)
    probe = f"{query} {norm}".lower()
    is_mpf = any(k in probe for k in ("强积金", "強積金", "mpf", "积金易", "積金易"))
    out: list[str] = []
    for keys, adds in QUERY_EXPANSION:
        if any(k.lower() in probe for k in keys):
            out.extend(adds)
    if not is_mpf and any(k in query or k in norm for k in _TAXONOMY_KEYS):
        out.extend(_TAXONOMY_ADDS)
    # 术语统一成规范形，和规范化后的文档词表对得上
    return list(dict.fromkeys(normalize_for_match(t) for t in out if t))


#: 问句里的高频虚词：它们几乎每篇都出现，参与打分只会抬高所有人的分数。
STOP_BIGRAMS = {
    "怎么", "么样", "什么", "今天", "明天", "天气", "可以", "我们", "你们", "他们",
    "这个", "那个", "一下", "请问", "如何", "是否", "多少", "为什", "怎样", "帮我",
    "没有", "是不", "不是", "有没", "需要", "时候", "么时", "怎样", "怎么",
    "哪些", "有哪", "哪有", "哪几", "几类", "哪类", "哪種", "哪种", "有啥",
    "区别", "分别", "分别", "不同",
}


def _cheap_probes(qtokens: list[str]) -> list[str]:
    """两阶段预筛用的字面探针：提问二元组 + 繁体 + 规范形，丢掉单字（几乎每篇都命中）。"""
    probes: list[str] = []
    seen: set[str] = set()
    for t in qtokens:
        if len(t) < 2:
            continue
        for v in (t.lower(), to_traditional(t), normalize_for_match(t)):
            if v and v not in seen:
                seen.add(v)
                probes.append(v)
    return probes or [t for t in qtokens if t]


def _cheap_shortlist(docs: list[dict], qtokens: list[str]) -> list[dict]:
    """阶段一：按廉价字面命中从目录块中挑出短名单，按文档均衡配额外额。

    只做 C 层正则计数，不跑 OpenCC / 粤语规则 / 二元组切词。每篇原始文档
    至少保留命中最高的 FOLDER_STAGE1_PER_DOC 块；总量超预算时按各文档最佳
    命中轮转截取，避免长保单契约把小册子 / 助销配套挤出短名单。
    """
    if len(docs) <= FOLDER_STAGE1_MAX:
        return docs
    probes = _cheap_probes(qtokens)
    if not probes:
        return docs[:FOLDER_STAGE1_MAX]
    pat = re.compile("|".join(re.escape(p) for p in sorted(probes, key=len, reverse=True)), re.IGNORECASE)
    by_doc: dict[str, list[tuple[int, int, dict]]] = {}
    for i, d in enumerate(docs):
        title = d["title"] or ""
        heading = d.get("heading") or ""
        cheap = 3 * len(pat.findall(title + " " + heading)) + len(pat.findall(d["text"] or ""))
        by_doc.setdefault(d["doc_id"], []).append((cheap, d.get("seq", i), d))
    for arr in by_doc.values():
        arr.sort(key=lambda x: (-x[0], x[1]))
    # 文档按各自最佳命中降序，之后每轮从每篇取下一块，保证覆盖尽量多的原始文档
    order = sorted(by_doc.values(), key=lambda arr: (-arr[0][0], arr[0][1]))
    picked: list[dict] = []
    rounds = FOLDER_STAGE1_PER_DOC
    for rnd in range(rounds):
        for arr in order:
            if rnd < len(arr):
                picked.append(arr[rnd][2])
                if len(picked) >= FOLDER_STAGE1_MAX:
                    return picked
    return picked


def _doc_tokens_for_bm25(query_tokens: list[str], docs: list[dict], blobs: list[str] | None = None) -> list[list[str]]:
    """复用已规范化的 blobs，用廉价包含判断预筛后再切词（避免重复跑繁简规则）。"""
    out: list[list[str]] = []
    for i, d in enumerate(docs):
        blob = blobs[i] if blobs is not None else normalize_for_match(d["text"] + " " + (d.get("heading") or ""))
        if any(t in blob for t in query_tokens):
            out.append(tokenize_normalized(blob.lower()))
        else:
            out.append([])
    return out


def _bm25(
    query_tokens: list[str],
    docs: list[dict],
    blobs: list[str] | None = None,
    doc_tokens: list[list[str]] | None = None,
) -> list[float]:
    n = len(docs)
    if not n or not query_tokens:
        return [0.0] * n

    #: FTS 用 OR 召回，多数候选只沾到一个 3 字片段。先用字符串包含做廉价预筛，
    #: 只对真正可能出现 query bigram 的块做 tokenize —— 语料上万块时差别是秒级。
    if doc_tokens is None:
        doc_tokens = _doc_tokens_for_bm25(query_tokens, docs, blobs)
    lengths = [len(toks) or 1 for toks in doc_tokens]
    avgdl = sum(lengths) / n or 1.0

    df: Counter = Counter()
    for toks in doc_tokens:
        for t in set(toks):
            df[t] += 1

    scores = []
    for toks, dl in zip(doc_tokens, lengths):
        if not toks:
            scores.append(0.0)
            continue
        tf = Counter(toks)
        s = 0.0
        for term in query_tokens:
            if term not in tf:
                continue
            idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
            s += idf * (tf[term] * (K1 + 1)) / (tf[term] + K1 * (1 - B + B * dl / avgdl))
        scores.append(s)
    return scores


#: FTS5 trigram 最少 3 个字符，中文按 3 字滑窗切片，英文按词切。
_TERM_MAX = 96
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]{3,}")
_WORD = re.compile(r"[a-zA-Z0-9]{3,}")


def _fts_terms(query: str, extra: list[str] | None = None) -> list[str]:
    """FTS trigram 词：同时取原文、规范简体、规范繁体，简繁/粤语提问都能召回。"""
    norm = normalize_for_match(query or "")
    sources = [query or "", norm, to_traditional(norm)]
    for e in extra or []:
        sources.append(e)
        if e:
            sources.append(to_traditional(e))
    terms: list[str] = []
    for source in sources:
        for seg in _CJK_RUN.findall(source):
            terms.extend(seg[i : i + 3] for i in range(len(seg) - 2))
        terms.extend(_WORD.findall(source.lower()))
    seen: set[str] = set()
    out: list[str] = []
    for t in terms:
        if t not in seen:
            seen.add(t)
            out.append(t)
        if len(out) >= _TERM_MAX:
            break
    return out


def _candidate_ids(query: str, budget: int, extra: list[str] | None = None) -> list[int] | None:
    """用 FTS 从全库召回候选 chunk rowid；返回 None 表示「退回顺序扫描」。

    FTS 只负责召回，不负责权限与排序：ACL / kind / space 仍由 _fetch 在 SQL 里过滤，
    最终分数仍由 BM25 + 向量 + 标题命中三路绝对标定给出。
    """
    terms = _fts_terms(query, extra)
    if not terms:
        return None
    expr = " OR ".join(f'"{t}"' for t in terms)
    try:
        rows = q(
            # 标题/小标题命中比正文里蹭到一个 3 字片段更有价值，召回时给更高权重
            "SELECT rowid FROM chunk_fts WHERE chunk_fts MATCH ? "
            "ORDER BY bm25(chunk_fts, 1.0, 2.0, 3.0) LIMIT ?",
            (expr, budget),
        )
        return [int(r["rowid"]) for r in rows]
    except Exception:  # noqa: BLE001
        return None


def _fetch(
    user: User,
    space_ids: list[str] | None,
    kinds: list[str] | None,
    limit: int,
    candidate_ids: list[int] | None = None,
    doc_ids: list[str] | None = None,
) -> list[dict]:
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
    if candidate_ids is not None:
        if not candidate_ids:
            return []
        marks = ",".join(["?"] * len(candidate_ids))
        sql += f" AND c.rowid IN ({marks})"
        p.extend(candidate_ids)
    if doc_ids is not None:
        if not doc_ids:
            return []
        marks = ",".join(["?"] * len(doc_ids))
        sql += f" AND c.doc_id IN ({marks})"
        p.extend(doc_ids)
    sql += " LIMIT ?"
    p.append(limit)
    return q(sql, p)


def _probe_terms(query: str, extra: list[str]) -> list[str]:
    """顺序扫描用的字面探针：提问二元组 + 扩展术语，简繁各一份。"""
    terms = [t for t in tokenize(query) if t not in STOP_BIGRAMS and len(t) >= 2]
    terms.extend(extra)
    out: list[str] = []
    seen: set[str] = set()
    for t in terms:
        for v in (t, to_traditional(t)):
            v = v.lower()
            if v and v not in seen:
                seen.add(v)
                out.append(v)
    return out


def _scan_candidates(
    user: User,
    space_ids: list[str] | None,
    kinds: list[str] | None,
    probes: list[str],
    budget: int,
    batch_size: int = 20000,
) -> list[dict]:
    """没有 FTS 索引时的全库候选召回（必须扫完整个库，不能只取前 N 行）。

    按 rowid 分批流式扫描，正则一次匹配所有探针，命中块按「命中次数 + 标题加权」
    留下最好的 budget 个，再交给后续的统一精排。438k 块约几秒，是可以接受的
    降级档；生产环境应保持 FTS 索引开启（毫秒级召回）。
    """
    if not probes:
        return []
    pat = re.compile("|".join(re.escape(t) for t in sorted(probes, key=len, reverse=True)), re.IGNORECASE)
    clause, params = doc_acl_clause(user, "c")
    sql = (
        "SELECT c.rowid AS _rid, c.id, c.doc_id, c.space_id, c.seq, c.heading, c.text, c.embedding, "
        "       c.token_len, d.title, d.status, d.freshness_at, d.version, d.tags, "
        "       s.name AS space_name, s.kind AS space_kind "
        "  FROM chunk c "
        "  JOIN document d ON d.id = c.doc_id "
        "  JOIN knowledge_space s ON s.id = c.space_id "
        f" WHERE {clause} AND d.status != 'archived' "
    )
    p = list(params)
    if kinds:
        sql += f" AND s.kind IN ({','.join(['?'] * len(kinds))})"
        p.extend(kinds)
    if space_ids:
        sql += f" AND c.space_id IN ({','.join(['?'] * len(space_ids))})"
        p.extend(space_ids)

    heap: list[tuple[int, int, dict]] = []
    last = 0
    while True:
        rows = q(sql + " AND c.rowid > ? ORDER BY c.rowid LIMIT ?", p + [last, batch_size])
        if not rows:
            break
        last = rows[-1]["_rid"]
        for r in rows:
            body = r.get("text") or ""
            head = f"{r.get('title') or ''} {r.get('heading') or ''}"
            hb = len(pat.findall(body))
            hh = len(pat.findall(head))
            if not hb and not hh:
                continue
            cheap = hb + 2 * hh
            item = (cheap, r["_rid"], r)
            if len(heap) < budget:
                heapq.heappush(heap, item)
            elif cheap > heap[0][0]:
                heapq.heapreplace(heap, item)
        if len(rows) < batch_size:
            break
    heap.sort(key=lambda x: (-x[0], x[1]))
    return [it[2] for it in heap]


def retrieve(
    user: User,
    query: str,
    *,
    space_ids: list[str] | None = None,
    kinds: list[str] | None = None,
    top_k: int = 6,
    limit: int = 800,
) -> list[dict]:
    """返回按相关度降序的块列表，每项含 score(0~1) 与两路原始分。"""
    query = (query or "").strip()
    if not query:
        return []
    #: 候选预算与精排上限一致，保证召回的块全部进入精排（顺序由精排决定）
    budget = max(limit, 800)
    core = strip_fillers(query)
    extra = expansion_terms(core)
    #: 召回/打分用去掉问法的实词核心；问「强积金有哪些」时只按「强积金」找资料，
    #: 不让「有哪 / 哪些」把全库所有「有哪些」的讲义都召回来。
    s_core = search_core(core)
    candidate_ids = _candidate_ids(s_core, budget, extra)
    if candidate_ids is None:
        # FTS 不可用（DISABLE_FTS=1 / 索引缺失）：必须全库扫描，不能退化成 LIMIT 800
        # 只取最早插入的块 —— 那样语料一多，后面的资料就永远检索不到。
        docs = _scan_candidates(user, space_ids, kinds, _probe_terms(s_core, extra), budget)
    else:
        docs = _fetch(user, space_ids, kinds, budget, candidate_ids)

    qtokens = [t for t in tokenize(s_core) if t not in STOP_BIGRAMS]
    if not qtokens:
        return []
    # 目录型提问（如「AIA健康系列:AIA自願醫保尊耀計劃(AVPU)(附加契約)」）：
    # 文件夹路径已表明产品归属，直接把该目录全部块纳入候选，绕开 FTS 800 截断。
    folder = match_folders(s_core)
    if folder:
        folder_docs = _fetch(user, space_ids, kinds, FOLDER_CHUNK_LIMIT, doc_ids=sorted(folder.doc_ids))
        # 两阶段筛选：块数超过预算时先按文档均衡挑出短名单，再做重量级精排
        folder_docs = _cheap_shortlist(folder_docs, qtokens)
        known = {d["id"] for d in docs}
        docs = folder_docs + [d for d in docs if d["id"] not in known]
    if not docs:
        return []

    blobs = [normalize_for_match(d["text"] + " " + (d.get("heading") or "")) for d in docs]
    doc_tokens = _doc_tokens_for_bm25(qtokens, docs, blobs)
    bm25 = _bm25(qtokens, docs, doc_tokens=doc_tokens)
    qvec = embed_one(s_core)
    vec = [cosine(qvec, from_blob(d["embedding"])) for d in docs]
    qset = set(qtokens)
    exp_terms = [t for t in extra if t]

    scored = []
    for i, d in enumerate(docs):
        bm_abs = min(1.0, bm25[i] / BM_SCALE)
        vec_abs = min(1.0, max(0.0, vec[i]) / VEC_SCALE)
        blob = blobs[i]
        head = normalize_for_match(f"{d['title']} {d.get('heading') or ''}")
        title_hit = 1.0 if any(t in head for t in qset if len(t) > 1) else 0.0
        #: 口语→术语的加成只补给「确实讲到该术语」的块，不凭空抬分。
        #: 扩展词多的时候（如产品分类题同时带出险种词）按命中比例给分，命中的类别越多分越高。
        if exp_terms:
            n_expand = sum(1 for t in exp_terms if t in blob)
            expand_hit = min(1.0, n_expand / min(4, len(exp_terms))) if n_expand else 0.0
        else:
            expand_hit = 0.0
        rel = W_BM * bm_abs + W_VEC * vec_abs + W_TITLE * title_hit + W_EXPAND * expand_hit
        # 免责声明/「重要事项」段落几乎每份产品册都有，且塞满「保险产品」「产品类别」等词，
        # 不压一下会把真正的正文挤下去（新手问分类时只会看到一堆法律声明）。
        if is_boilerplate(blob):
            rel = max(0.0, rel - BOILER_PENALTY)
        folder_hit = bool(folder and d["doc_id"] in folder.doc_ids)
        if folder:
            # 精确目录内优先，目录外仍保留为补充，不直接丢弃
            rel = min(1.0, rel + PATH_BOOST) if folder_hit else rel * OUT_FOLDER_FACTOR
            if folder_hit and folder.alias_tokens:
                # 镜像目录按 md5 / 原件路径反查时，通用条款会在几十个产品目录重复；
                # 标题点名本产品的专属资料优先，通用条款压到补充区间。
                if any(tok in head for tok in folder.alias_tokens):
                    rel = 1.0
                else:
                    rel *= ALIAS_GENERIC_FACTOR

        coverage = len(qset & set(doc_tokens[i])) / len(qset) if qset else 0.0

        scored.append(
            {
                "chunk_id": d["id"],
                "seq": d.get("seq", 0),
                "doc_id": d["doc_id"],
                "space_id": d["space_id"],
                "space_name": d["space_name"],
                "space_kind": d["space_kind"],
                "title": d["title"],
                "heading": d["heading"],
                "text": d["text"],
                "version": d["version"],
                "freshness_at": d["freshness_at"],
                "tags": d["tags"],
                "score": round(rel, 4),
                "bm25": round(bm_abs, 4),
                "vector": round(vec_abs, 4),
                "coverage": round(coverage, 4),
                "expanded": bool(expand_hit),
                "folder_hit": folder_hit,
            }
        )

    if folder:
        qn = norm_path(s_core)
        # 目录内长保单契约常把每个块都刷到 1.0，若按入库顺序直接截断，
        # 同一篇旧契约会占满引用名额，同目录的小册子 / 助销配套永远出不来。
        # 先按「提问点名的文件类型」再按相关度排序，并对文档和子目录类型双重限额。
        scored.sort(key=lambda h: (
            2 if h.get("folder_hit") else 0,
            _subdir_relevance(h["title"], qn) if h.get("folder_hit") else 0,
            h["score"],
        ), reverse=True)
        per_doc: Counter = Counter()
        per_subdir: Counter = Counter()
        out: list[dict] = []
        for h in scored:
            if h.get("folder_hit"):
                sub = _subdir_key(h["title"])
                if per_doc[h["doc_id"]] >= FOLDER_PER_DOC or per_subdir[sub] >= FOLDER_PER_SUBDIR:
                    continue
                per_doc[h["doc_id"]] += 1
                per_subdir[sub] += 1
            out.append(h)
            if len(out) >= top_k:
                break
        return out
    scored.sort(key=lambda x: -x["score"])
    return scored[:top_k]


def dedupe(hits: list[dict], per_doc: int = 2) -> list[dict]:
    """同一文档最多保留 2 个块。

    引用编号按块给，同一份文档出现三次会让 [1][2][3] 指向同一页，
    用户点开发现「来源重复」，会怀疑系统在凑数。

    另外，同一段套话/问卷常被复制到几十份产品册里：不同 doc_id 但正文前 48 字
    完全相同的块也只留第一条，否则「保险产品有哪几类」会拿到 6 条一模一样的选项。
    """
    seen: dict[str, int] = {}
    seen_text: set[str] = set()
    out = []
    for h in hits:
        key = normalize_for_match(h["text"])[:48]
        if key in seen_text:
            continue
        n = seen.get(h["doc_id"], 0)
        if n >= per_doc:
            continue
        seen[h["doc_id"]] = n + 1
        seen_text.add(key)
        out.append(h)
    return out
