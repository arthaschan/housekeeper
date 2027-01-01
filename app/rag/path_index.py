"""文件夹路径归属识别：让「产品名 → 原始目录」成为精确的召回信号。

背景：AIA 产品库按原始目录拍平入库，document.title 形如
    [AIA_健康系列] AIA自願醫保尊耀計劃(AVPU)(附加契約)__保單契約__(2024年4月) 附加契約_xxx.md
其中 `__` 之前的层级已经精确表达了「系列 › 产品 › 文件类型」的关系。
但我们此前把产品名拆成 FTS trigram，与全库 43 万块正文混排：
「健康 / 医疗 / 附加契約 / 保障」等高频词先占满 800 条召回预算，
含 AVPU 的专属块反而进不了候选（实测 84 块只进 3 块，Top40 命中 0）。

本模块从 title 解析累积目录前缀，识别提问中给出的完整产品目录，
返回该目录下全部 doc_id，供 retrieve() 做「目录定向召回 + 目录内优先」。
不依赖重建索引，也不改动入库格式。
"""
from __future__ import annotations

import re
import time
import unicodedata
from dataclasses import dataclass, field

from app.db import q
from app.rag.zh import normalize_for_match

_META_TTL = 60.0
_meta_cache: tuple[float, list[dict]] = (0.0, [])
#: 前缀表缓存与 _meta_rows() 返回的列表对象绑定：同一份元数据命中缓存，
#: 测试中替换 _meta_rows() 时不会串用旧库的前缀表。
_prefix_cache: tuple[list[dict] | None, dict[str, set[str]]] = (None, {})

# 路径比对只保留字母/数字/汉字，抹平 `_` `:` `：` `[` `]` `(` `)` 空格等排版差异
_KEEP_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff]+")
_LEAD_BRACKET_RE = re.compile(r"^\s*\[([^\]]+)\]\s*")
# 目录型提问的实体信号：产品代号（AVPU / CEOP5 / AVSWR …）或产品/条款类词
_ENTITY_RE = re.compile(
    r"[a-z]{2,6}\d*|计划|計劃|保险|保險|医疗|醫療|危疾|储蓄|儲蓄|寿险|壽險|契约|契約|保单|保單",
    re.IGNORECASE,
)


def norm_path(text: str) -> str:
    """路径规范化：NFKC → 繁简/粤语统一 → 去标点空白 → 小写。"""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text)
    s = normalize_for_match(s)
    return _KEEP_RE.sub("", s.lower())


def path_prefixes(title: str, source_uri: str = "") -> list[str]:
    """返回一篇文档的累积目录前缀（规范化后），从系列到产品逐层加长。

    `[AIA_健康系列] AIA自願醫保尊耀計劃(AVPU)(附加契約)__保單契約__(...) 文件名`
    → ['aia健康系列', 'aia健康系列aia自愿医保尊耀计划avpu附加契约',
       'aia健康系列aia自愿医保尊耀计划avpu附加契约保单契约...']（过长的末段自动丢弃）
    """
    raw = (title or "").strip()
    raw = _LEAD_BRACKET_RE.sub(r"\1__", raw)
    parts = [p.strip() for p in re.split(r"__+", raw) if p.strip()]
    if not parts and source_uri:
        # 极少见：标题为空，退回路径中的父目录名
        parts = [p.strip() for p in re.split(r"[/\\]", source_uri)[-2:-1] if p.strip()]
    # 逐段规范化后直接拼接：分隔符 `__` 会被 norm_path 的标点清理抹掉，
    # 且替换规则不跨 `__` 生效，因此与「先拼接整条前缀再规范化」完全等价
    # （全库 9,345 篇标题逐一比对 0 差异），但把 O(层数×长串) 的
    # OpenCC + 200 条粤语规则降为 O(段数×短串)，实测 5.15s → 0.64s。
    norms = [norm_path(p) for p in parts[:6]]
    prefixes: list[str] = []
    acc = ""
    for n in norms:
        acc += n
        if 8 <= len(acc) <= 80:
            prefixes.append(acc)
    # 同时产出「省略系列名」的产品级前缀：兼容「产品名 + 基本信息」这类
    # 省略了 [AIA_健康系列] 又带问法后缀的输入（否则整段路径既不包含提问、
    # 也不被提问包含，目录定向召回会漏掉）。
    if len(norms) >= 2:
        acc2 = ""
        for n in norms[1:6]:
            acc2 += n
            if 8 <= len(acc2) <= 80 and acc2 not in prefixes:
                prefixes.append(acc2)
    return prefixes


def _prefix_map() -> dict[str, set[str]]:
    """文档 id → 全部目录前缀；与 _meta_rows 共用同一份列表对象，避免每次提问重算全库。"""
    global _prefix_cache
    rows = _meta_rows()
    src, pmap = _prefix_cache
    if src is rows:
        return pmap
    pmap = {r["id"]: set(path_prefixes(r["title"], r["source_uri"])) for r in rows}
    _prefix_cache = (rows, pmap)
    return pmap


def _meta_rows() -> list[dict]:
    global _meta_cache
    ts, rows = _meta_cache
    if rows and time.time() - ts < _META_TTL:
        return rows
    rows = q("SELECT id, title, source_uri FROM document WHERE status != 'archived'")
    _meta_cache = (time.time(), rows)
    return rows


def invalidate() -> None:
    """导入/改名后主动失效缓存（不调用也会在 60 秒后自动过期）。"""
    global _meta_cache, _prefix_cache
    _meta_cache = (0.0, [])
    _prefix_cache = (None, {})


@dataclass
class FolderMatch:
    doc_ids: set[str]
    prefix: str
    length: int
    #: 别名目录兜底时的产品区分词，供检索层把产品专属资料排在通用条款之前
    alias_tokens: list[str] = field(default_factory=list)


def match_folders(query: str) -> FolderMatch | None:
    """判断提问是否点名了某个具体产品目录；命中则返回该目录下全部 doc_id。

    匹配规则（长前缀优先，严格避免「医疗」「保障」这类通用词误触发）：
    - 累积路径前缀完整出现在提问中（如 `aia健康系列aia自愿医保尊耀计划avpu附加契约`）；
    - 或提问本身就是一个具体产品名/目录名，被路径前缀包含（覆盖长度 ≥ 12）。
    """
    qn = norm_path(query)
    if len(qn) < 8:
        return None

    best_len = 0
    best_prefix = ""
    exact_p, exact_len = "", 0   # 提问完整包含目录前缀（最可信）
    part_p, part_len = "", 0     # 提问只是路径前缀的一段（截到提问末尾）
    doc_prefixes = _prefix_map()
    for pres in doc_prefixes.values():
        for p in pres:
            # 路径段出现在提问里：取整段；提问本身是产品名、被更长路径包含：
            # 截到提问覆盖的最后一字为止，既不含后半段具体文件名（避免收窄成单篇），
            # 也保留提问之前的系列前缀（兼容用户省略系列名的问法）。
            if p in qn:
                if len(p) >= 12 and len(p) > exact_len:
                    exact_p, exact_len = p, len(p)
            elif qn in p and len(qn) >= 12:
                common = p[: p.find(qn) + len(qn)]
                if len(common) > part_len:
                    part_p, part_len = common, len(common)
    # 优先用「提问完整包含目录前缀」的匹配：同名产品的旧镜像目录标题里可能夹带
    # 限定词（如 [友扣稅]），按最长部分匹配会把目录收窄到 1 篇旧文档；
    # 完整包含的匹配不会被这种夹带带偏。没有时才退回截断后的部分匹配。
    best_prefix, best_len = (exact_p, exact_len) if exact_len else (part_p, part_len)

    # 至少 12 个规范字，且包含产品代号或产品/条款实体词，避免泛泛提问走目录模式
    if best_len < 12 or not _ENTITY_RE.search(best_prefix):
        # 真实目录标题完全没有归属时，才启用镜像目录别名兜底；
        # 已存在精确目录标题的产品不引入别名集合，避免通用条款文档混入。
        from app.rag import folder_alias  # 延迟导入，避免加载开销影响无别名环境

        alias = folder_alias.match_alias(qn)
        if alias and len(alias[0]) >= 12 and _ENTITY_RE.search(alias[0]):
            return (FolderMatch(doc_ids=alias[1], prefix=alias[0],
                                length=len(alias[0]), alias_tokens=alias[2])
                    if alias[1] else None)
        return None
    doc_ids = {
        did for did, pres in doc_prefixes.items()
        if any(best_prefix in p for p in pres)
    }
    return FolderMatch(doc_ids=doc_ids, prefix=best_prefix, length=best_len) if doc_ids else None
