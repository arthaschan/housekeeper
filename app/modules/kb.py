"""培训知识库：检索问答的底层数据管理。

用户侧只有「问」；管理员侧多了「管」——上传、归档、看检索质量。
两边共用同一套 ACL：文档默认 tenant 可见，顾问自己上传的草稿是 private。
"""
from __future__ import annotations

import json
from pathlib import Path

from app.core.security import User, audit, redact_pii, require
from app.db import delete, insert, new_id, now_iso, q, q1, scalar
from app.modules.loader import read_text
from app.rag.ingest import delete_document, ingest_document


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


def add_file(user: User, *, filename: str, data: bytes, tags: list[str] | None = None,
             kind: str = "training", ip: str = "") -> dict:
    """上传即入库：先落盘到 corpus/上传/，再按后缀取文。"""
    require(user, "kb.manage")
    from app import config
    from app.modules.loader import SUPPORTED

    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED:
        raise ValueError(f"暂不支持 {suffix or '该格式'}，请上传 pdf / pptx / docx / md / txt")

    dest_dir = config.CORPUS_DIR / "上传"
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = filename.replace("/", "_").replace("\\", "_")
    path = dest_dir / safe_name
    path.write_bytes(data)

    text = read_text(path)
    if not text.strip():
        raise ValueError("文件里没有可提取的文字（可能是扫描件），请提供文字版或先做 OCR")

    sp = space_by_kind(user.tenant_id, kind)
    if not sp:
        raise ValueError("知识空间不存在")
    res = ingest_document(
        tenant_id=user.tenant_id, space_id=sp["id"], title=Path(filename).stem,
        content=text, source_type=suffix.lstrip("."), source_uri=str(path),
        tags=tags or [], uploaded_by=user.id,
    )
    audit(user, "kb.upload", resource_type="document", resource_id=res["doc_id"],
          detail={"file": filename, "chunks": res["chunks"], "deduped": res["deduped"]}, ip=ip)
    return res


def archive(user: User, doc_id: str, ip: str = "") -> None:
    require(user, "kb.manage")
    row = q1("SELECT * FROM document WHERE id = ? AND tenant_id = ?", (doc_id, user.tenant_id))
    if not row:
        raise ValueError("文档不存在")
    delete_document(doc_id)
    audit(user, "kb.archive", resource_type="document", resource_id=doc_id,
          detail={"title": row["title"]}, risk="medium", ip=ip)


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
