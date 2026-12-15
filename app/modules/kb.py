"""培训知识库：检索问答的底层数据管理。

用户侧只有「问」；管理员侧多了「管」——上传、归档、看检索质量。
两边共用同一套 ACL：文档默认 tenant 可见，顾问自己上传的草稿是 private。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from app import config
from app.core.security import User, audit, redact_pii, require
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


def list_documents(tenant_id: str, kind: str = "training") -> list[dict]:
    rows = q(
        """SELECT d.id, d.title, d.source_type, d.source_uri, d.status, d.chunk_count,
                  d.version, d.freshness_at, d.tags, d.created_at, d.uploaded_by,
                  s.name AS space_name, s.kind AS space_kind
             FROM document d JOIN knowledge_space s ON s.id = d.space_id
            WHERE d.tenant_id = ? AND s.kind = ? AND d.status != 'archived'
            ORDER BY d.created_at DESC""",
        (tenant_id, kind),
    )
    for r in rows:
        try:
            r["tags"] = json.loads(r.get("tags") or "[]")
        except ValueError:
            r["tags"] = []
    return rows


def stats(tenant_id: str) -> dict:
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
    return out


def add_text(user: User, *, title: str, text: str, tags: list[str] | None = None,
             kind: str = "training", ip: str = "") -> dict:
    require(user, "kb.manage")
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
    return res


def add_file(user: User, *, filename: str, data: bytes | None = None,
             tmp_path: Path | None = None, tags: list[str] | None = None,
             kind: str = "training", ip: str = "") -> dict:
    """上传即入库：落盘到 corpus/上传/，普通文件直接取文，压缩包展开后逐个入库。"""
    require(user, "kb.manage")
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
    require(user, "kb.manage")
    row = q1("SELECT * FROM document WHERE id = ? AND tenant_id = ?", (doc_id, user.tenant_id))
    if not row:
        raise ValueError("文档不存在")
    delete_document(doc_id)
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
    return row
