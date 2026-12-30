"""文件夹层级别名索引：让镜像目录也能定向召回同内容文档与原件。

产线按正文去重后，同一份 PDF 的多个磁盘副本只在首次出现的目录下有
``document.title`` 层级。``data/folder_aliases.json`` 由
``scripts/build_folder_aliases.py`` 从两个源盘构建，记录每个磁盘目录
对应的内容指纹（md5）与已入库 ``doc_id``、以及服务器上已上传的同内容原件路径。

本模块只做数据加载与查询，不写库、不扫盘；索引文件缺席时全部查询返回空，
系统行为与改造前完全一致。
"""
from __future__ import annotations

import json
import time

from app import config
from app.rag.path_index import norm_path

_CACHE_TTL = 60.0
_cache: tuple[float, tuple[int, int] | None, dict] = (0.0, None, {})


def invalidate() -> None:
    global _cache
    _cache = (0.0, None, {})


def load() -> dict:
    global _cache
    p = config.DATA_DIR / "folder_aliases.json"
    try:
        st = p.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    ts, old_sig, cached = _cache
    if cached and sig == old_sig and time.time() - ts < _CACHE_TTL:
        return cached
    try:
        loaded = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(loaded, dict):
        return {}
    # 索引可能由未装繁简转换包的机器生成（保留繁体）；按当前运行环境口径
    # 重新归一化目录前缀，保证服务器（简体）与本机都能命中。
    for d in loaded.get("dirs", []):
        normalized = []
        for pref in d.get("prefixes", []):
            n = norm_path(pref)
            if n and n not in normalized:
                normalized.append(n)
        d["prefixes"] = normalized
        d["tokens"] = [t for t in (norm_path(x) for x in d.get("tokens") or []) if t]
    _cache = (time.time(), sig, loaded)
    return loaded


def match_alias(qn: str) -> tuple[str, set[str], list[str]] | None:
    """按规范化提问匹配别名目录，返回 (最长命中前缀, doc_id 集合, 产品区分词)。"""
    if len(qn) < 8:
        return None
    data = load()
    best_len = 0
    best_prefix = ""
    best_docs: set[str] = set()
    best_tokens: list[str] = []
    for d in data.get("dirs", []):
        docs = d.get("doc_ids") or []
        if not docs:
            continue
        for pref in d.get("prefixes", []):
            if pref in qn:
                common = pref
            elif qn in pref and len(qn) >= 12:
                common = pref[: pref.find(qn) + len(qn)]
            else:
                continue
            if len(common) > best_len:
                best_len, best_prefix = len(common), common
                best_docs = set(docs)
                best_tokens = list(d.get("tokens") or [])
            elif len(common) == best_len and common == best_prefix:
                best_docs.update(docs)
                for t in d.get("tokens") or []:
                    if t not in best_tokens:
                        best_tokens.append(t)
    return (best_prefix, best_docs, best_tokens) if best_len >= 12 else None


def doc_md5(doc_id: str) -> list[str]:
    return load().get("doc_md5", {}).get(doc_id, [])


def md5_pdf(md5: str) -> str:
    return load().get("md5_pdf", {}).get(md5, "")
