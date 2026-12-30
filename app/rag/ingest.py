"""文档入库管线：归一化 → 去重 → 脱敏 → 语义分块 → 向量化。

分块策略（沿用「AI 大总管」的做法）：
- 先按标题层级切「节」，再在节内按段落聚合，避免把一条条款拆到两个块里。
- 块大小 240–520 字，重叠 80 字。中文 1 字≈1 token。
- 块内保留 heading 路径，回答时可显示「出自哪一节」。
"""
from __future__ import annotations

import hashlib
import json
import re

from app.core.security import redact_pii
from app.db import delete, insert_many, new_id, now_iso, q1, tx
from app.rag.embed import embed_texts, to_blob, tokenize
from app.rag.path_index import invalidate as invalidate_path_index

MAX_CHARS = 520
MIN_CHARS = 200
OVERLAP = 80

_HEADING_RE = re.compile(r"^\s*(#{1,6})\s+(.+?)\s*$")
_NUM_HEADING_RE = re.compile(r"^\s*(第[一二三四五六七八九十百]+[章节条]|[一二三四五六七八九十]+、|\d+[.、]\s*)\S")


def split_sections(text: str) -> list[tuple[str, str]]:
    """返回 [(heading, body)]。支持 Markdown 标题与中文「第X条 / 一、」式标题。"""
    lines = text.replace("\r\n", "\n").split("\n")
    sections: list[tuple[str, list[str]]] = []
    cur_head = ""
    buf: list[str] = []

    for line in lines:
        m = _HEADING_RE.match(line)
        if m:
            if buf and any(s.strip() for s in buf):
                sections.append((cur_head, buf))
            cur_head = m.group(2).strip()
            buf = []
            continue
        if _NUM_HEADING_RE.match(line) and len(line.strip()) < 40:
            if buf and any(s.strip() for s in buf):
                sections.append((cur_head, buf))
            cur_head = line.strip()
            buf = []
            continue
        buf.append(line)

    if buf and any(s.strip() for s in buf):
        sections.append((cur_head, buf))
    if not sections:
        sections = [("", lines)]
    return [(h, "\n".join(b).strip()) for h, b in sections if "\n".join(b).strip()]


def chunk_text(text: str) -> list[dict]:
    """把长文本切成带标题上下文的块。"""
    chunks: list[dict] = []
    for heading, body in split_sections(text):
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
        if not paragraphs:
            paragraphs = [body]

        buf = ""
        for p in paragraphs:
            if len(buf) + len(p) + 1 <= MAX_CHARS:
                buf = f"{buf}\n{p}".strip()
                continue
            if buf:
                chunks.append({"heading": heading, "text": buf})
            while len(p) > MAX_CHARS:
                chunks.append({"heading": heading, "text": p[:MAX_CHARS]})
                p = p[MAX_CHARS - OVERLAP :]
            buf = p
        if buf:
            chunks.append({"heading": heading, "text": buf})

    merged: list[dict] = []
    for c in chunks:
        if merged and len(c["text"]) < MIN_CHARS and merged[-1]["heading"] == c["heading"]:
            merged[-1]["text"] += "\n" + c["text"]
        else:
            merged.append(c)
    return [c for c in merged if c["text"].strip()]


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def ingest_document(
    *,
    tenant_id: str,
    space_id: str,
    title: str,
    content: str,
    source_type: str = "text",
    source_uri: str = "",
    acl_scope: str = "tenant",
    acl_owner_id: str = "",
    tags: list[str] | None = None,
    uploaded_by: str = "",
    version: int = 1,
    freshness_at: str | None = None,
    status: str = "indexed",
) -> dict:
    """入库一篇文档。返回 {doc_id, chunks, deduped}。

    去重按 (space_id, content_hash)：同一篇重复导入不会产生第二份向量，
    但会更新 version —— 版本号是「知识是否过期」判断的依据。
    """
    clean = redact_pii(content or "")
    if not clean.strip():
        raise ValueError("文档内容为空")

    chash = content_hash(clean)
    dup = q1("SELECT id FROM document WHERE space_id = ? AND content_hash = ?", (space_id, chash))
    if dup:
        return {"doc_id": dup["id"], "chunks": 0, "deduped": True}

    doc_id = new_id("doc")
    pieces = chunk_text(clean)
    now = now_iso()

    doc_row = {
        "id": doc_id,
        "tenant_id": tenant_id,
        "space_id": space_id,
        "title": title,
        "source_type": source_type,
        "source_uri": source_uri,
        "acl_scope": acl_scope,
        "acl_owner_id": acl_owner_id or None,
        "version": version,
        "status": status,
        "freshness_at": freshness_at or now,
        "content_hash": chash,
        "chunk_count": len(pieces),
        "tags": json.dumps(tags or [], ensure_ascii=False),
        "uploaded_by": uploaded_by,
        "created_at": now,
        "updated_at": now,
    }

    vectors = embed_texts(
        [f"{c['heading']}\n{c['text']}" if c["heading"] else c["text"] for c in pieces]
    )
    chunk_rows = [
        {
            "id": new_id("chk"),
            "tenant_id": tenant_id,
            "doc_id": doc_id,
            "space_id": space_id,
            "seq": i,
            "heading": piece["heading"],
            "text": piece["text"],
            "token_len": len(tokenize(piece["text"])),
            "embedding": to_blob(vec),
            "acl_scope": acl_scope,
            "acl_dept_id": None,
            "acl_owner_id": acl_owner_id or None,
            "created_at": now,
        }
        for i, (piece, vec) in enumerate(zip(pieces, vectors))
    ]

    # document 与全部 chunk 必须在一个事务里：否则中途失败会留下「有文档没有块」
    # 的空壳，而 content_hash 已存在，下次导入会被去重跳过，永远补不回来。
    # 批量 executemany 也把逐块的 WAL 提交从 N 次降到 1 次。
    with tx() as c:
        cols = ", ".join(doc_row)
        marks = ", ".join(["?"] * len(doc_row))
        c.execute(f"INSERT INTO document ({cols}) VALUES ({marks})", tuple(doc_row.values()))
        if chunk_rows:
            ccols = ", ".join(chunk_rows[0])
            cmarks = ", ".join(["?"] * len(chunk_rows[0]))
            c.executemany(
                f"INSERT INTO chunk ({ccols}) VALUES ({cmarks})",
                [tuple(r.values()) for r in chunk_rows],
            )
    invalidate_path_index()
    return {"doc_id": doc_id, "chunks": len(pieces), "deduped": False}


def delete_document(doc_id: str) -> None:
    delete("chunk", {"doc_id": doc_id})
    delete("document", {"id": doc_id})
    invalidate_path_index()
