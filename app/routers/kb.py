"""培训知识库：问答 + 资料管理。"""
from __future__ import annotations

from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.core.security import User, require, require_admin
from app.db import q1
from app.modules import kb as mod
from app.modules import pdf_link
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
def ask(body: AskIn, request: Request, user: User = Depends(current_user)):
    require(user, "kb.read")
    return answer(user, body.question, kinds=["training"], ip=client_ip(request), source="kb.ask")


@router.get("/docs")
def docs(kind: str = "training", user: User = Depends(current_user)):
    require(user, "kb.read")
    manage = user.is_admin
    return {
        "docs": mod.list_documents(user.tenant_id, kind),
        "stats": mod.stats(user.tenant_id),
        "gaps": mod.gap_questions(user.tenant_id) if manage else [],
        "can_manage": manage,
    }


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
