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
import re
import time
import unicodedata

from app import config
from app.rag.zh import normalize_for_match

_KEEP_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff]+")
_CACHE_TTL = 60.0
_cache: tuple[float, tuple[int, int] | None, dict] = (0.0, None, {})


def norm_path(text: str) -> str:
    """与 app.rag.path_index.norm_path 保持同一规范化口径。"""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text)
    s = normalize_for_match(s)
    return _KEEP_RE.sub("", s.lower())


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
    _cache = (time.time(), sig, loaded)
    return loaded


def match_alias(qn: str) -> tuple[str, set[str]] | None:
    """按规范化提问匹配别名目录，返回 (最长命中前缀, doc_id 集合)。"""
    if len(qn) < 8:
        return None
    data = load()
    best_len = 0
    best_prefix = ""
    best_docs: set[str] = set()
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
            elif len(common) == best_len and common == best_prefix:
                best_docs.update(docs)
    return (best_prefix, best_docs) if best_len >= 12 else None


def doc_md5(doc_id: str) -> list[str]:
    return load().get("doc_md5", {}).get(doc_id, [])


def md5_pdf(md5: str) -> str:
    return load().get("md5_pdf", {}).get(md5, "")
