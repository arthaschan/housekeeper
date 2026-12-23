"""培训知识库：检索问答的底层数据管理。

用户侧只有「问」；管理员侧多了「管」——上传、归档、看检索质量。
两边共用同一套 ACL：文档默认 tenant 可见，顾问自己上传的草稿是 private。
"""
from __future__ import annotations

import gzip as _gzip
import hashlib as _hashlib
import json
import re
import threading as _threading
import time as _time
from datetime import datetime, timedelta
from pathlib import Path

from app import config
from app.core.security import User, audit, redact_pii, require_admin
from app.db import delete, insert, new_id, now_iso, q, q1, scalar
from app.modules.loader import read_text
from app.rag.ingest import delete_document, ingest_document

#: 单文件上传上限：200MB（压缩包按上传文件体积计）
MAX_UPLOAD_BYTES = 200 * 1024 * 1024


def upload_dir() -> Path:
    d = config.CORPUS_DIR / "上传"
    d.mkdir(parents=True, exist_ok=True)
    return d


def space_by_kind(tenant_id: str, kind: str) -> dict | None:
    return q1("SELECT * FROM knowledge_space WHERE tenant_id = ? AND kind = ?", (tenant_id, kind))


#: 标题前缀形如 `[销售话术与异议] ...`，方括号里是业务分类，不是原始目录。
_TITLE_SERIES = re.compile(r"^\[([^\]]+)\]\s*(.*)$", re.S)

#: 原始目录被构建脚本用 `__` 扁平化进了文件名（见 scripts/build_insurance_kb.py out_path）。
#: 这里还原成目录路径，知识库页面才能按「原始文档分类」浏览。
AIA_FOLDER = "AIA 内部资料（按产品线）"
UPLOAD_FOLDER = "新增与上传资料"
#: 已按原始 PDF 路径改名的 AIA 文档打上这个标签，目录树据此挂在 AIA 根目录下分层展示。
AIA_TAG = "AIA产品库"


def doc_folder(row: dict) -> dict:
    """从标题还原这篇资料在原始网盘里的目录路径。

    - `[医疗] JP文件盘__旧资料__小组会议__2024年__4月__xx_cd6b45`
      → folder = ["JP文件盘", "旧资料", "小组会议", "2024年", "4月"]，name = "xx"
    - `[醫療] aia_01104c652f` → folder = ["AIA 内部资料（按产品线）", "醫療"]
    - `[危疾] 「多重安心」...__保單契約__(2013年12月) 基本計劃契約(標準)`（AIA 原始 PDF 目录）
      → folder = ["AIA 内部资料（按产品线）", "危疾", "「多重安心」...", "保單契約"]，name = "(2013年12月) 基本計劃契約(標準)"
    - 后台上传 / 手工录入 → folder = ["新增与上传资料"]

    只做展示分组，不改数据库；旧文档不需要重建。
    """
    title = (row.get("title") or "").strip()
    m = _TITLE_SERIES.match(title)
    series = (m.group(1) if m else "").strip()
    rest = (m.group(2) if m else title).strip()
    tags = row.get("tags") or []
    if isinstance(tags, str):
        try:
            tags = json.loads(tags)
        except ValueError:
            tags = [tags]
    is_aia = AIA_TAG in tags
    if rest.startswith("aia_"):
        folder = [AIA_FOLDER, series or "未分类"]
        name = rest
    elif "__" in rest:
        segs = [x.strip() for x in rest.split("__") if x.strip()]
        if is_aia:
            # 改回原始 PDF 路径后：挂在「AIA 内部资料（按产品线）› 系列」下继续按产品/文件类型分层
            folder = [AIA_FOLDER, series or "未分类"] + (segs[:-1] or [])
        else:
            folder = segs[:-1] or [UPLOAD_FOLDER]
        name = segs[-1] if segs else rest
    else:
        folder = [AIA_FOLDER, series or "未分类"] if is_aia else [UPLOAD_FOLDER]
        name = rest
    return {"series": series, "folder": folder, "name": name or title}


def list_documents(tenant_id: str, kind: str = "training") -> list[dict]:
    """资料目录列表：只返回目录页用到的字段（精简掉 source_uri 等大字段，配合 gzip 传输）。

    7000+ 篇资料时整包从 6.7MB 降到 ~5MB，gzip 后约 400KB。
    """
    rows = q(
        """SELECT d.id, d.title, d.source_type, d.chunk_count, d.tags, d.created_at
             FROM document d JOIN knowledge_space s ON s.id = d.space_id
            WHERE d.tenant_id = ? AND s.kind = ? AND d.status != 'archived'
            ORDER BY d.created_at DESC""",
        (tenant_id, kind),
    )
    out: list[dict] = []
    for r in rows:
        try:
            tags = json.loads(r.get("tags") or "[]")
        except ValueError:
            tags = []
        r["tags"] = tags
        meta = doc_folder(r)
        out.append({
            "id": r["id"],
            "title": r["title"],
            "source_type": r["source_type"],
            "chunk_count": r["chunk_count"],
            "tags": tags,
            "created_at": r["created_at"],
            "series": meta["series"],
            "folder_path": meta["folder"],
            "doc_name": meta["name"],
        })
    # has_pdf 只查缓存（True/False/None），不在这里做按标题的模糊匹配
    from app.modules.pdf_link import decorate as decorate_pdf
    decorate_pdf(out)
    return out


# ---------------- 目录响应缓存（并发性能） ----------------
# 实测（2026-12-23 线上压测）：每请求都要把 7466 篇资料重新做
# json.loads / doc_folder / 4MB 序列化 / gzip，单次约 0.5s，而且几乎全是
# 持有 GIL 的 Python/C 计算——多线程无法并行，10 个并发请求就要排 10 秒，
# 100 人混合访问时把线程池占满，连 5ms 的轻接口也被拖到 20 秒。
# 资料目录很少变化，因此按「数据指纹」缓存最终响应字节（原始 + gzip）：
# 指纹由文档表聚合（短缓存 1 秒）+ PDF 关联文件 mtime/size（实时）组成。
# 并发保护：同一 key 只允许一个线程重建（single-flight）；TTL 过期但指纹没变时
# 先用旧内容、后台线程刷新（stale-while-revalidate），避免过期瞬间全体重建。
_DOCS_TTL = 120.0      # 超过后触发后台刷新（旧内容照常返回）
_DOCS_MAX_STALE = 1800.0  # 后台刷新迟迟没完成时的兜底上限
_STATS_TTL = 300.0     # 资料变更时写操作会主动清空
_FP_TTL = 1.0          # 文档表聚合指纹的短缓存；PDF 文件变化实时检查
_CACHE_LOCK = _threading.Lock()
_DOCS_CACHE: dict[tuple[str, str, bool], dict] = {}
_STATS_CACHE: dict[str, tuple[float, dict]] = {}
_FP_CACHE: dict[tuple[str, str], tuple[float, tuple | None]] = {}
_BUILD_LOCKS: dict[tuple[str, str, bool], _threading.Lock] = {}
_BUILDING: set[tuple[str, str, bool]] = set()


def invalidate_docs_cache(tenant_id: str = "") -> None:
    """资料发生变化（上传/录入/归档、问答产生新缺口）后清空目录缓存。"""
    with _CACHE_LOCK:
        if tenant_id:
            for k in [k for k in _DOCS_CACHE if k[0] == tenant_id]:
                _DOCS_CACHE.pop(k, None)
            for k in [k for k in _FP_CACHE if k[0] == tenant_id]:
                _FP_CACHE.pop(k, None)
            _STATS_CACHE.pop(tenant_id, None)
        else:
            _DOCS_CACHE.clear()
            _FP_CACHE.clear()
            _STATS_CACHE.clear()


def _pdf_cache_sig() -> tuple:
    """PDF 关联/回退匹配文件变化会影响 has_pdf，实时检查（仅两次 stat）。"""
    from app.modules import pdf_link

    def sig(p: Path) -> tuple[int, int] | None:
        try:
            st = p.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    return (sig(pdf_link.link_file()), sig(pdf_link._fallback_file()))


def _docs_fingerprint(tenant_id: str, kind: str) -> tuple | None:
    """数据指纹：(文档表聚合, PDF 关联文件签名)。文档表部分短缓存 1 秒。"""
    key = (tenant_id, kind)
    now = _time.monotonic()
    with _CACHE_LOCK:
        hit = _FP_CACHE.get(key)
        if hit and now - hit[0] < _FP_TTL:
            return (hit[1], _pdf_cache_sig())
    sp = space_by_kind(tenant_id, kind)
    if not sp:
        return None
    r = q1(
        """SELECT COUNT(*) AS n, COALESCE(MAX(created_at), '') AS m,
                  COALESCE(SUM(LENGTH(title)), 0) AS tl,
                  COALESCE(SUM(CASE WHEN status = 'archived' THEN 1 ELSE 0 END), 0) AS ar,
                  COALESCE(SUM(chunk_count), 0) AS ck
             FROM document WHERE tenant_id = ? AND space_id = ?""",
        (tenant_id, sp["id"]),
    )
    db_fp = (r["n"], r["m"], r["tl"], r["ar"], r["ck"], sp["id"])
    with _CACHE_LOCK:
        _FP_CACHE[key] = (now, db_fp)
    return (db_fp, _pdf_cache_sig())


def _build_docs_bytes(user: User, kind: str) -> tuple[bytes, bytes, str]:
    manage = user.is_admin
    payload = {
        "docs": list_documents(user.tenant_id, kind),
        "stats": stats(user.tenant_id),
        "gaps": gap_questions(user.tenant_id) if manage else [],
        "can_manage": manage,
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    gz = _gzip.compress(raw, 5)
    etag = '"' + _hashlib.md5(raw).hexdigest()[:16] + '"'
    return raw, gz, etag


def _store_docs(key: tuple[str, str, bool], fp: tuple | None, user: User, kind: str) -> dict:
    raw, gz, etag = _build_docs_bytes(user, kind)
    ent = {"fp": fp, "raw": raw, "gz": gz, "etag": etag, "at": _time.monotonic()}
    with _CACHE_LOCK:
        _DOCS_CACHE[key] = ent
    return ent


def _bg_rebuild_docs(key: tuple[str, str, bool], user: User, kind: str) -> None:
    try:
        fp = _docs_fingerprint(user.tenant_id, kind)
        _store_docs(key, fp, user, kind)
    except Exception:  # noqa: BLE001  后台刷新失败保留旧缓存即可
        pass
    finally:
        with _CACHE_LOCK:
            _BUILDING.discard(key)


def _docs_resp(ent: dict, if_none_match: str) -> dict:
    return {
        "raw": ent["raw"],
        "gz": ent["gz"],
        "etag": ent["etag"],
        "not_modified": bool(if_none_match and ent["etag"] in if_none_match),
    }


def docs_bytes(user: User, kind: str = "training", *, accept_gzip: bool = False,
               if_none_match: str = "") -> dict:
    """返回 ``/api/kb/docs`` 的响应字节：{'raw','gz','etag','not_modified'}。"""
    del accept_gzip
    key = (user.tenant_id, kind, bool(user.is_admin))
    fp = _docs_fingerprint(user.tenant_id, kind)
    now = _time.monotonic()
    with _CACHE_LOCK:
        ent = _DOCS_CACHE.get(key)
        if ent and ent["fp"] == fp:
            if now - ent["at"] < _DOCS_TTL:
                return _docs_resp(ent, if_none_match)
            # 指纹没变、只是 TTL 到期：先用旧内容，至多一个后台线程去刷新
            if now - ent["at"] < _DOCS_MAX_STALE:
                if key not in _BUILDING:
                    _BUILDING.add(key)
                    _threading.Thread(target=_bg_rebuild_docs, args=(key, user, kind),
                                      name="kb-docs-refresh", daemon=True).start()
                return _docs_resp(ent, if_none_match)
        lock = _BUILD_LOCKS.setdefault(key, _threading.Lock())
    # 指纹变化或没有缓存：同一 key 只让一个线程重建，其余线程等它建好后直接用
    with lock:
        with _CACHE_LOCK:
            ent = _DOCS_CACHE.get(key)
            if ent and ent["fp"] == fp and _time.monotonic() - ent["at"] < _DOCS_MAX_STALE:
                return _docs_resp(ent, if_none_match)
        ent = _store_docs(key, fp, user, kind)
        return _docs_resp(ent, if_none_match)


def stats(tenant_id: str) -> dict:
    """知识库概况。chunk 表的 COUNT 是百万行级全表统计，单次上百毫秒且不随并发扩展，
    这里做短 TTL 缓存（资料变化时由写操作/问答清空）。"""
    now = _time.monotonic()
    with _CACHE_LOCK:
        hit = _STATS_CACHE.get(tenant_id)
        if hit and now - hit[0] < _STATS_TTL:
            return {k: dict(v) for k, v in hit[1].items()}
    out = {}
    for kind in ("training", "proposal", "intel"):
        sp = space_by_kind(tenant_id, kind)
        if not sp:
            out[kind] = {"docs": 0, "chunks": 0}
            continue
        out[kind] = {
            "docs": scalar(
                "SELECT COUNT(*) FROM document WHERE space_id = ? AND status != 'archived'",
                (sp["id"],), 0,
            ),
            "chunks": scalar("SELECT COUNT(*) FROM chunk WHERE space_id = ?", (sp["id"],), 0),
        }
    with _CACHE_LOCK:
        _STATS_CACHE[tenant_id] = (now, {k: dict(v) for k, v in out.items()})
    return out


def add_text(user: User, *, title: str, text: str, tags: list[str] | None = None,
             kind: str = "training", ip: str = "") -> dict:
    require_admin(user)
    sp = space_by_kind(user.tenant_id, kind)
    if not sp:
        raise ValueError("知识空间不存在")
    clean = redact_pii(text)
    res = ingest_document(
        tenant_id=user.tenant_id, space_id=sp["id"], title=title.strip() or "未命名资料",
        content=clean, source_type="manual", tags=tags or [], uploaded_by=user.id,
    )
    audit(user, "kb.ingest", resource_type="document", resource_id=res["doc_id"],
          detail={"title": title, "chunks": res["chunks"], "deduped": res["deduped"]}, ip=ip)
    invalidate_docs_cache(user.tenant_id)
    return res


def add_file(user: User, *, filename: str, data: bytes | None = None,
             tmp_path: Path | None = None, tags: list[str] | None = None,
             kind: str = "training", ip: str = "") -> dict:
    """上传即入库：落盘到 corpus/上传/，普通文件直接取文，压缩包展开后逐个入库。"""
    require_admin(user)
    from app.modules.archive_reader import archive_suffix, is_archive
    from app.modules.loader import SUPPORTED

    filename = filename or "上传文件"
    if is_archive(filename):
        suffix = archive_suffix(filename)
    else:
        suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED and not is_archive(filename):
        raise ValueError("暂不支持该格式，请上传 pdf / pptx / docx / md / txt，或 zip / rar / 7z / tar 等压缩包")

    dest_dir = upload_dir()
    safe_name = filename.replace("/", "_").replace("\\", "_")
    path = dest_dir / safe_name
    if tmp_path is not None:
        tmp_path.replace(path)
    elif data is not None:
        if len(data) > MAX_UPLOAD_BYTES:
            raise ValueError("文件超过 200MB，请拆分后再传")
        path.write_bytes(data)
    else:
        raise ValueError("缺少上传文件")

    if is_archive(filename):
        return _add_archive(user, filename=filename, path=path, safe_name=safe_name,
                            tags=tags, kind=kind, ip=ip)

    text = read_text(path)
    if not text.strip():
        raise ValueError("文件里没有可提取的文字（可能是扫描件），请提供文字版或先做 OCR")

    sp = space_by_kind(user.tenant_id, kind)
    if not sp:
        raise ValueError("知识空间不存在")
    res = ingest_document(
        tenant_id=user.tenant_id, space_id=sp["id"], title=Path(filename).stem,
        content=text, source_type=Path(filename).suffix.lower().lstrip("."),
        source_uri=str(path), tags=tags or [], uploaded_by=user.id,
    )
    audit(user, "kb.upload", resource_type="document", resource_id=res["doc_id"],
          detail={"file": filename, "chunks": res["chunks"], "deduped": res["deduped"]}, ip=ip)
    invalidate_docs_cache(user.tenant_id)
    return res


def _add_archive(user: User, *, filename: str, path: Path, safe_name: str,
                 tags: list[str] | None = None, kind: str = "training", ip: str = "") -> dict:
    """压缩包：展开到 corpus/上传/<包名>/，其中每个支持的文档各入库一篇。"""
    from app.modules.archive_reader import archive_stem, extract_archive
    from app.modules.loader import SUPPORTED

    sp = space_by_kind(user.tenant_id, kind)
    if not sp:
        raise ValueError("知识空间不存在")
    extract_dir = upload_dir() / archive_stem(safe_name)
    extracted, skipped, skipped_total = extract_archive(path, extract_dir, supported=SUPPORTED)
    if not extracted and not skipped:
        raise ValueError("压缩包里没有可导入的文件（支持 pdf / pptx / docx / md / txt）")

    documents: list[dict] = []
    for item in extracted:
        title = Path(item.rel).stem
        text = read_text(item.path)
        if not text.strip():
            skipped_total += 1
            if len(skipped) < 80:
                skipped.append({"name": item.rel, "reason": "没有可提取的文字（可能是扫描件）"})
            continue
        res = ingest_document(
            tenant_id=user.tenant_id, space_id=sp["id"], title=title,
            content=text, source_type=item.path.suffix.lower().lstrip("."),
            source_uri=str(item.path), tags=tags or [], uploaded_by=user.id,
        )
        documents.append({
            "doc_id": res["doc_id"], "title": title, "source_name": item.rel,
            "chunks": res["chunks"], "deduped": res["deduped"],
        })

    ingested = sum(1 for d in documents if not d["deduped"])
    deduped = len(documents) - ingested
    audit(user, "kb.upload_archive", resource_type="document",
          resource_id=documents[0]["doc_id"] if documents else "",
          detail={"file": filename, "extracted": len(extracted), "ingested": ingested,
                  "deduped": deduped, "skipped": skipped_total}, ip=ip)
    invalidate_docs_cache(user.tenant_id)
    return {
        "archive": True,
        "filename": filename,
        "documents": documents,
        "skipped": skipped,
        "totals": {
            "extracted": len(extracted), "ingested": ingested, "deduped": deduped,
            "skipped": skipped_total, "chunks": sum(d["chunks"] for d in documents),
        },
    }


def archive(user: User, doc_id: str, ip: str = "") -> None:
    require_admin(user)
    row = q1("SELECT * FROM document WHERE id = ? AND tenant_id = ?", (doc_id, user.tenant_id))
    if not row:
        raise ValueError("文档不存在")
    delete_document(doc_id)
    invalidate_docs_cache(user.tenant_id)
    audit(user, "kb.archive", resource_type="document", resource_id=doc_id,
          detail={"title": row["title"]}, risk="medium", ip=ip)


def gap_questions(tenant_id: str, *, days: int = 90, limit: int = 8) -> list[dict]:
    """内容缺口：最近被拒答/零命中的问题按次数汇总，给管理员补资料的依据。

    来源：answer() 的两种审计——检索不到任何块记 `kb.ask`（hit=0），
    命中但低于置信度阈值记 `ai.output.refused`。同一问题（去空白、小写）合并计数。
    """
    since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    rows = q(
        """SELECT action, detail, created_at FROM audit_log
            WHERE tenant_id = ? AND action IN ('ai.output.refused', 'kb.ask')
              AND created_at >= ? ORDER BY created_at DESC""",
        (tenant_id, since),
    )
    agg: dict[str, dict] = {}
    for row in rows:
        try:
            detail = json.loads(row.get("detail") or "{}")
        except ValueError:
            continue
        question = (detail.get("q") or "").strip()
        if not question:
            continue
        if row["action"] == "kb.ask" and detail.get("hit") != 0:
            continue
        key = " ".join(question.lower().split())
        item = agg.setdefault(key, {
            "q": question, "count": 0, "last": row["created_at"], "reason": "no_hit",
        })
        item["count"] += 1
        if row["action"] == "ai.output.refused" and item["reason"] == "no_hit":
            item["reason"] = "low_confidence"
    items = sorted(agg.values(), key=lambda x: (-x["count"], x["last"]), reverse=False)
    items.sort(key=lambda x: x["last"], reverse=True)
    items.sort(key=lambda x: x["count"], reverse=True)
    return items[:limit]


def doc_detail(tenant_id: str, doc_id: str) -> dict | None:
    row = q1(
        """SELECT d.*, s.name AS space_name FROM document d
             JOIN knowledge_space s ON s.id = d.space_id
            WHERE d.id = ? AND d.tenant_id = ?""",
        (doc_id, tenant_id),
    )
    if not row:
        return None
    chunks = q("SELECT seq, heading, text FROM chunk WHERE doc_id = ? ORDER BY seq", (doc_id,))
    row["chunks"] = chunks
    from app.modules.pdf_link import has_pdf
    row["pdf_available"] = has_pdf(doc_id, row.get("title") or "")
    return row
