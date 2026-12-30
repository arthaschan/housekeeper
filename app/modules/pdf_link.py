"""原始 PDF 与知识库文档的关联索引。

原始 PDF 由上传脚本按源目录结构放在 ``corpus/原始PDF/`` 下，
同时生成 ``data/pdf_links.json``：``{doc_id: "微盘资料/.../xxx.pdf"}``。
本模块负责：
- 安全解析相对路径（防止路径穿越）；
- 给 ``/api/kb/docs`` 列表的每篇文档标注 ``has_pdf``；
- 索引文件缺席时，按规范化文件名做一次回退匹配（便于未跑上传脚本的环境）。

性能设计（2026-12-23：线上 7466 篇资料 / 7000+ PDF 时列表接口要 4s+，响应体 6.7MB）：
1. 目录扫描结果做成不可变快照，按 TTL 复用；过期后由后台线程重建
   （stale-while-revalidate），请求线程不再为每个请求 os.walk 整个目录。
   ``pdf_links.json`` 被重建（mtime/size 变化）时同步重建一次，新关联立刻生效。
2. 按标题的模糊回退匹配只在「真正要定位某一篇」时做（点击打开 / 查看详情），
   结果写进 ``data/pdf_fallback.json`` 持久缓存；列表接口只查内存/磁盘缓存，
   每篇 O(1)。从未查过的文档 ``has_pdf`` 为 None，前端照样显示「打开 PDF」，
   点开时再按需查找。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import defaultdict
from pathlib import Path

from app import config
from app.rag.zh import to_simplified

PDF_DIR_NAME = "原始PDF"
LINK_FILE_NAME = "pdf_links.json"
FALLBACK_FILE_NAME = "pdf_fallback.json"

#: 目录扫描快照最长复用秒数；过期后由后台线程重建，当前请求继续用旧快照
_REFRESH_TTL = 120.0
#: 点击查找仍没命中、且快照比这更旧时，同步重扫一次再试（补齐别人手工拷进目录的新 PDF）
_FRESH_ON_MISS = 15.0

_HASH = re.compile(r"_([0-9a-f]{6,10})$", re.I)
_PUNCT = re.compile(r"[\s_\-—–·.,,、（）()\[\]【】「」『』:：;；!！?？'\"“”‘’/\\]+")
_TITLE_SERIES = re.compile(r"^\[([^\]]+)\]\s*(.*)$", re.S)


def pdf_root() -> Path:
    d = config.CORPUS_DIR / PDF_DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def link_file() -> Path:
    return config.DATA_DIR / LINK_FILE_NAME


def _fallback_file() -> Path:
    return config.DATA_DIR / FALLBACK_FILE_NAME


def _stat_sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def norm_name(text: str) -> str:
    """规范化文件名/标题末段：繁转简、去内容哈希后缀、去标点空白。"""
    s = to_simplified(text or "")
    s = _HASH.sub("", s)
    return _PUNCT.sub("", s).lower()


def _load_links() -> dict[str, str]:
    return _read_json(link_file())


class _Snap:
    """一次目录扫描的不可变结果；换快照是整体替换，读线程不会看到半成品。"""

    __slots__ = ("ok_links", "rel_set", "by_name", "links_sig", "at")

    ok_links: dict[str, str]
    rel_set: set[str]
    by_name: dict[str, list[Path]]
    links_sig: tuple[int, int] | None
    at: float


class PdfIndex:
    """PDF 关联索引：优先读 pdf_links.json，缺席时按文件名回退匹配。"""

    def __init__(self, *, ttl: float = _REFRESH_TTL) -> None:
        # FastAPI 的同步接口跑在线程池里，多个请求会同时用到这个单例：
        # 一边重建索引，一边在遍历，就会抛 "dictionary changed size during iteration"，
        # 导致 /api/kb/docs 返回 500（2026-12-23 线上实际踩到）。
        # 现在读的是不可变快照 + 可重入锁保护回退缓存。
        self._ttl = ttl
        self._lock = threading.RLock()
        self._build_lock = threading.Lock()
        self._snap: _Snap | None = None
        self._refreshing = False
        #: doc_id -> 相对路径（"" 表示查过但没找到）；内存为准，落盘到 pdf_fallback.json
        self._fallback: dict[str, str] = {}
        self._fb_sig: tuple[int, int] | None = None
        self._dirty = 0
        self._last_save = 0.0

    # ---------------- 目录快照 ----------------
    def _build(self) -> _Snap:
        """扫描 PDF 目录 + 读关联文件，返回新快照（不持锁，可放后台线程跑）。"""
        links = _load_links()
        root = pdf_root()
        by_name: dict[str, list[Path]] = defaultdict(list)
        rel_set: set[str] = set()
        for dirpath, _, names in os.walk(root):
            for n in names:
                if n.lower().endswith(".pdf"):
                    p = Path(dirpath) / n
                    rel = p.relative_to(root).as_posix()
                    rel_set.add(rel)
                    by_name[norm_name(p.stem)].append(p)
        # doc_id -> 相对路径，只保留文件确实存在的。用相对路径查表代替逐篇 resolve()。
        ok_links: dict[str, str] = {}
        for doc_id, rel in links.items():
            norm_rel = str(rel or "").replace("\\", "/").lstrip("./")
            if norm_rel in rel_set:
                ok_links[doc_id] = norm_rel
        snap = _Snap()
        snap.ok_links = ok_links
        snap.rel_set = rel_set
        snap.by_name = dict(by_name)
        snap.links_sig = _stat_sig(link_file())
        snap.at = time.monotonic()
        return snap

    def _refresh(self) -> None:
        """同步重建快照并替换（测试与显式刷新用）。"""
        with self._build_lock:
            snap = self._build()
            with self._lock:
                self._snap = snap

    def _ensure(self) -> _Snap:
        """取当前快照：首次或关联文件变化时同步重建；过期则触发后台重建（先用旧的）。"""
        self._reload_fallback_if_changed()
        sig = _stat_sig(link_file())
        with self._lock:
            snap = self._snap
        if snap is None or snap.links_sig != sig:
            # 首次加载 / pdf_links.json 被重建：同步重建，保证刚写入的关联立刻可见
            with self._build_lock:
                with self._lock:
                    snap = self._snap
                if snap is None or snap.links_sig != sig:
                    snap = self._build()
                    with self._lock:
                        self._snap = snap
            return snap
        if self._ttl > 0 and time.monotonic() - snap.at > self._ttl:
            self._kick_refresh()
        return snap

    def _kick_refresh(self) -> None:
        with self._lock:
            if self._refreshing:
                return
            self._refreshing = True
        threading.Thread(target=self._bg_refresh, name="pdf-index-refresh", daemon=True).start()

    def _bg_refresh(self) -> None:
        try:
            snap = self._build()
            with self._lock:
                self._snap = snap
        except Exception:  # 扫描失败不影响请求：保留旧快照并推迟重试
            with self._lock:
                if self._snap is not None:
                    self._snap.at = time.monotonic()
        finally:
            with self._lock:
                self._refreshing = False

    def _refresh_if_older(self, snap: _Snap, age: float) -> _Snap:
        """快照比 age 秒更旧时同步重扫一次；否则原样返回。"""
        with self._lock:
            cur = self._snap
        if cur is not None and cur is not snap and cur.at > snap.at:
            return cur
        base = cur or snap
        if time.monotonic() - base.at < age:
            return base
        with self._build_lock:
            with self._lock:
                cur = self._snap
            if cur is not None and time.monotonic() - cur.at < age:
                return cur
            fresh = self._build()
            with self._lock:
                self._snap = fresh
            return fresh

    # ---------------- 标题回退匹配缓存 ----------------
    def _reload_fallback_if_changed(self) -> None:
        """外部进程（如预热脚本）更新了缓存文件时重新读取。"""
        sig = _stat_sig(_fallback_file())
        if sig is None:
            return
        with self._lock:
            if sig != self._fb_sig and self._dirty == 0:
                self._fallback = _read_json(_fallback_file())
                self._fb_sig = sig

    def _fallback_set(self, doc_id: str, rel: str) -> None:
        now = time.monotonic()
        with self._lock:
            self._fallback[doc_id] = rel
            self._dirty += 1
            due = self._dirty >= 30 or (now - self._last_save) >= 3.0
        if due:
            self.save_fallback()

    def save_fallback(self) -> None:
        """把回退匹配缓存落盘（原子替换），下次重启/预热不用重算。"""
        with self._lock:
            data = dict(self._fallback)
            self._dirty = 0
            path = _fallback_file()
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(path.name + ".tmp")
                tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, path)
                self._fb_sig = _stat_sig(path)
                self._last_save = time.monotonic()
            except OSError:
                self._dirty = 1  # 写盘失败下次再试，内存命中不受影响

    def _match_title(self, snap: _Snap, title: str) -> Path | None:
        """按文档标题末段（去掉 [系列] 与 __ 目录前缀、内容哈希）回退匹配 PDF。"""
        root = pdf_root()
        m = _TITLE_SERIES.match(title)
        rest = (m.group(2) if m else title).strip()
        segs = [x.strip() for x in rest.split("__") if x.strip()]
        key = norm_name(segs[-1] if segs else rest)
        if not key:
            return None
        cands = snap.by_name.get(key, [])
        if not cands and len(key) >= 8:
            cands = [p for n, ps in snap.by_name.items()
                     for p in ps if len(n) >= 8 and (key in n or n in key)]
            if len(cands) > 1:
                dparts = {norm_name(x) for x in segs[:-1]}
                cands.sort(key=lambda p: -sum(
                    1 for part in p.relative_to(root).parts[:-1]
                    if norm_name(part) in dparts))
        return cands[0] if cands else None

    def path_for(self, doc_id: str, title: str = "", *, refresh: bool = True,
                 resolve: bool = True) -> Path | None:
        """返回 doc_id 对应的原始 PDF 绝对路径；找不到返回 None。

        - resolve=False：只查已有关联/缓存，不做按标题的模糊匹配（列表批量标注用，O(1)）。
        - resolve=True：没命中时按标题回退匹配一次，结果写入磁盘缓存（点击打开时用）。
        - refresh：兼容旧参数；刷新策略已由 TTL 与 pdf_links.json 变化检测统一管理。
        """
        del refresh
        snap = self._ensure()
        root = pdf_root()
        rel = snap.ok_links.get(doc_id)
        if rel:
            return root / rel
        with self._lock:
            known = doc_id in self._fallback
            cached = self._fallback.get(doc_id, "")
        if known and cached and cached in snap.rel_set:
            return root / cached
        if not resolve or not title:
            return None
        # 没缓存过，或上次没匹配到：按标题再找一次（单篇几毫秒，只在点开时发生）
        hit = self._match_title(snap, title)
        if hit is None:
            fresh = self._refresh_if_older(snap, _FRESH_ON_MISS)
            if fresh is not snap:
                hit = self._match_title(fresh, title)
        if hit is None:
            # 同内容原件回退：镜像目录的原件按 md5 去重后只传了一份代表路径
            from app.rag import folder_alias

            for md5 in folder_alias.doc_md5(doc_id):
                rel = folder_alias.md5_pdf(md5)
                if rel:
                    cand = root / rel
                    if cand.is_file():
                        hit = cand
                        break
        rel_out = hit.relative_to(root).as_posix() if hit else ""
        self._fallback_set(doc_id, rel_out)
        return hit

    def decorate(self, rows: list[dict], *, resolve: bool = False) -> None:
        """原地给文档列表加 ``has_pdf``。

        True=有原件；False=查过确实没有；None=尚未匹配过（列表不阻塞，点开时再找）。
        """
        snap = self._ensure()
        with self._lock:
            fb = dict(self._fallback)
        for r in rows:
            did = r["id"]
            if did in snap.ok_links:
                r["has_pdf"] = True
                continue
            if did in fb:
                rel = fb[did]
                r["has_pdf"] = bool(rel and rel in snap.rel_set)
                continue
            if resolve:
                r["has_pdf"] = self.path_for(did, r.get("title") or "", resolve=True) is not None
            else:
                r["has_pdf"] = None


_INDEX = PdfIndex()


def get_pdf(doc_id: str, title: str = "", *, resolve: bool = True) -> Path | None:
    return _INDEX.path_for(doc_id, title, resolve=resolve)


def has_pdf(doc_id: str, title: str = "", *, resolve: bool = True) -> bool:
    return get_pdf(doc_id, title, resolve=resolve) is not None


def decorate(rows: list[dict], *, resolve: bool = False) -> None:
    """原地给文档列表加 ``has_pdf`` 标记（批量只查缓存，不做模糊匹配）。"""
    _INDEX.decorate(rows, resolve=resolve)


def save_fallback() -> None:
    """落盘回退匹配缓存（预热脚本用）。"""
    _INDEX.save_fallback()
