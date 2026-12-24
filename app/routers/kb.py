"""培训知识库：问答 + 资料管理。"""
from __future__ import annotations

from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.core.security import User, require, require_admin
from app.db import q1
from app.modules import kb as mod
from app.modules import pdf_link
from app.qa_gate import run_qa
from app.rag.answer import answer
from app.routers.deps import client_ip, current_user

router = APIRouter(prefix="/api/kb", tags=["kb"])


class AskIn(BaseModel):
    question: str


class TextIn(BaseModel):
    title: str
    text: str
    tags: list[str] = []
    kind: str = "training"


@router.post("/ask")
async def ask(body: AskIn, request: Request, user: User = Depends(current_user)):
    require(user, "kb.read")
    return await run_qa(answer, user, body.question, kinds=["training"],
                        ip=client_ip(request), source="kb.ask")


@router.get("/docs")
def docs(request: Request, kind: str = "training", user: User = Depends(current_user)):
    require(user, "kb.read")
    accept_gzip = "gzip" in (request.headers.get("accept-encoding") or "").lower()
    out = mod.docs_bytes(
        user, kind,
        accept_gzip=accept_gzip,
        if_none_match=request.headers.get("if-none-match") or "",
    )
    headers = {"ETag": out["etag"], "Vary": "Accept-Encoding", "Cache-Control": "private, no-cache"}
    if out["not_modified"]:
        return Response(status_code=304, headers=headers)
    if accept_gzip:
        headers["Content-Encoding"] = "gzip"
        return Response(content=out["gz"], media_type="application/json", headers=headers)
    return Response(content=out["raw"], media_type="application/json", headers=headers)


@router.get("/docs/{doc_id}")
def doc_detail(doc_id: str, user: User = Depends(current_user)):
    require(user, "kb.read")
    row = mod.doc_detail(user.tenant_id, doc_id)
    if not row:
        raise ValueError("文档不存在")
    return row


@router.get("/docs/{doc_id}/pdf")
def doc_pdf(doc_id: str, download: int = 0, user: User = Depends(current_user)):
    """打开/下载该文档对应的原始 PDF（需要先登录且有 kb.read 权限）。"""
    require(user, "kb.read")
    row = q1("SELECT title FROM document WHERE id = ? AND tenant_id = ?", (doc_id, user.tenant_id))
    if not row:
        raise HTTPException(status_code=404, detail="文档不存在")
    path = pdf_link.get_pdf(doc_id, row["title"] or "")
    if not path or not path.is_file():
        raise HTTPException(status_code=404, detail="这篇资料尚未关联原始 PDF")
    return FileResponse(
        path,
        media_type="application/pdf",
        filename=path.name,
        content_disposition_type="attachment" if download else "inline",
    )


@router.post("/text")
def add_text(body: TextIn, request: Request, user: User = Depends(current_user)):
    return mod.add_text(user, title=body.title, text=body.text, tags=body.tags,
                        kind=body.kind, ip=client_ip(request))


@router.post("/upload")
async def upload(request: Request, file: UploadFile = File(...), tags: str = Form(""),
                 kind: str = Form("training"), user: User = Depends(current_user)):
    # 只有系统管理员能导入资料（导入资料按产品约定只给 admin）
    require_admin(user)
    tmp = mod.upload_dir() / f".incoming-{uuid4().hex}"
    total = 0
    try:
        with open(tmp, "wb") as f:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > mod.MAX_UPLOAD_BYTES:
                    raise ValueError("文件超过 200MB，请拆分后再传")
                f.write(chunk)
        tag_list = [t.strip() for t in tags.split(",") if t.strip()]
        return await run_in_threadpool(
            mod.add_file, user, filename=file.filename or "上传文件", tmp_path=tmp,
            tags=tag_list, kind=kind, ip=client_ip(request),
        )
    finally:
        tmp.unlink(missing_ok=True)


@router.delete("/docs/{doc_id}")
def archive(doc_id: str, request: Request, user: User = Depends(current_user)):
    mod.archive(user, doc_id, ip=client_ip(request))
    return {"ok": True}
