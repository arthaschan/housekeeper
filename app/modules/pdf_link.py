"""原始 PDF 与知识库文档的关联索引。

原始 PDF 由上传脚本按源目录结构放在 ``corpus/原始PDF/`` 下，
同时生成 ``data/pdf_links.json``：``{doc_id: "微盘资料/.../xxx.pdf"}``。
本模块负责：
- 安全解析相对路径（防止路径穿越）；
- 给 ``/api/kb/docs`` 列表的每篇文档标注 ``has_pdf``；
- 索引文件缺席时，按规范化文件名做一次回退匹配（便于未跑上传脚本的环境）。
"""
from __future__ import annotations

import json
import os
import re
import threading
from collections import defaultdict
from pathlib import Path

from app import config
from app.rag.zh import to_simplified

PDF_DIR_NAME = "原始PDF"
LINK_FILE_NAME = "pdf_links.json"

_HASH = re.compile(r"_([0-9a-f]{6,10})$", re.I)
_PUNCT = re.compile(r"[\s_\-—–·.,,、（）()\[\]【】「」『』:：;；!！?？'\"“”‘’/\\]+")
_TITLE_SERIES = re.compile(r"^\[([^\]]+)\]\s*(.*)$", re.S)


def pdf_root() -> Path:
    d = config.CORPUS_DIR / PDF_DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def link_file() -> Path:
    return config.DATA_DIR / LINK_FILE_NAME


def norm_name(text: str) -> str:
    """规范化文件名/标题末段：繁转简、去内容哈希后缀、去标点空白。"""
    s = to_simplified(text or "")
    s = _HASH.sub("", s)
    return _PUNCT.sub("", s).lower()


def _load_links() -> dict[str, str]:
    path = link_file()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


class PdfIndex:
    """PDF 关联索引：优先读 pdf_links.json，缺席时按文件名回退匹配。"""

    def __init__(self) -> None:
        # FastAPI 的同步接口跑在线程池里，多个请求会同时用到这个单例：
        # 一边 _refresh() 在 clear()/重建 _by_name，一边 path_for() 在遍历
        # _by_name.items()，就会抛 "dictionary changed size during iteration"，
        # 导致 /api/kb/docs 返回 500（2026-12-23 线上实际踩到）。用可重入锁串行化。
        self._lock = threading.RLock()
        self._links: dict[str, str] = {}
        self._ok_links: dict[str, str] = {}
        self._rel_set: set[str] = set()
        self._by_name: dict[str, list[Path]] = defaultdict(list)
        self._existing: set[Path] = set()
        self._fallback: dict[str, str] = {}

    def _refresh(self) -> None:
        """重建文件表。

        不能只靠根目录 mtime 判断是否需要刷新：往已存在的深层子目录新增 PDF
        不会改变根目录 mtime，会导致上传后列表一直看不到新文件。整棵目录只有
        几千个文件时 os.walk 只需几十毫秒，批量接口一次查询只扫一遍。
        """
        with self._lock:
            self._links = _load_links()
            root = pdf_root()
            self._by_name.clear()
            self._existing.clear()
            self._rel_set.clear()
            for dirpath, _, names in os.walk(root):
                for n in names:
                    if n.lower().endswith(".pdf"):
                        p = Path(dirpath) / n
                        rel = p.relative_to(root).as_posix()
                        self._rel_set.add(rel)
                        self._by_name[norm_name(p.stem)].append(p)
                        self._existing.add(p)
            # doc_id -> 相对路径，只保留文件确实存在的。用相对路径查表代替逐篇 resolve()，
            # 7000+ 篇文档的列表接口能省掉数千次系统调用。
            self._ok_links = {}
            for doc_id, rel in self._links.items():
                norm_rel = str(rel or "").replace("\\", "/").lstrip("./")
                if norm_rel in self._rel_set:
                    self._ok_links[doc_id] = norm_rel
            # 命中缓存保留（下次刷新用 _rel_set 校验文件还在）；未命中的清掉，便于新文件出现后被匹配
            self._fallback = {k: v for k, v in self._fallback.items() if v}

    def path_for(self, doc_id: str, title: str = "", *, refresh: bool = True) -> Path | None:
        """返回 doc_id 对应的原始 PDF 绝对路径；找不到返回 None。"""
        with self._lock:
            if refresh:
                self._refresh()
            root = pdf_root()
            rel = self._ok_links.get(doc_id)
            if rel:
                return root / rel
            # 回退：按文档标题末段（去掉 [系列] 与 __ 目录前缀、内容哈希）匹配
            if title:
                cached = self._fallback.get(doc_id) or ""
                if cached and cached in self._rel_set:
                    return root / cached
                m = _TITLE_SERIES.match(title)
                rest = (m.group(2) if m else title).strip()
                segs = [x.strip() for x in rest.split("__") if x.strip()]
                key = norm_name(segs[-1] if segs else rest)
                cands = self._by_name.get(key, [])
                if not cands and len(key) >= 8:
                    cands = [p for n, ps in list(self._by_name.items())
                             for p in ps if len(n) >= 8 and (key in n or n in key)]
                    if len(cands) > 1:
                        dparts = {norm_name(x) for x in segs[:-1]}
                        cands.sort(key=lambda p: -sum(
                            1 for part in p.relative_to(root).parts[:-1]
                            if norm_name(part) in dparts))
                hit = cands[0] if cands else None
                self._fallback[doc_id] = hit.relative_to(root).as_posix() if hit else ""
                return hit
            return None


_INDEX = PdfIndex()


def get_pdf(doc_id: str, title: str = "") -> Path | None:
    return _INDEX.path_for(doc_id, title)


def has_pdf(doc_id: str, title: str = "") -> bool:
    return get_pdf(doc_id, title) is not None


def decorate(rows: list[dict]) -> None:
    """原地给文档列表加 ``has_pdf`` 标记（一次刷新，批量 O(N) 查表）。"""
    with _INDEX._lock:
        _INDEX._refresh()
        for r in rows:
            r["has_pdf"] = _INDEX.path_for(r["id"], r.get("title") or "", refresh=False) is not None
