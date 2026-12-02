"""培训知识库：问答 + 资料管理。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from pydantic import BaseModel

from app.core.security import User, require
from app.modules import kb as mod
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
    return {"docs": mod.list_documents(user.tenant_id, kind), "stats": mod.stats(user.tenant_id)}


@router.get("/docs/{doc_id}")
def doc_detail(doc_id: str, user: User = Depends(current_user)):
    require(user, "kb.read")
    row = mod.doc_detail(user.tenant_id, doc_id)
    if not row:
        raise ValueError("文档不存在")
    return row


@router.post("/text")
def add_text(body: TextIn, request: Request, user: User = Depends(current_user)):
    return mod.add_text(user, title=body.title, text=body.text, tags=body.tags,
                        kind=body.kind, ip=client_ip(request))


@router.post("/upload")
async def upload(request: Request, file: UploadFile = File(...), tags: str = Form(""),
                 kind: str = Form("training"), user: User = Depends(current_user)):
    data = await file.read()
    if len(data) > 40 * 1024 * 1024:
        raise ValueError("文件超过 40MB，请拆分后再传")
    tag_list = [t.strip() for t in tags.split(",") if t.strip()]
    return mod.add_file(user, filename=file.filename or "上传文件", data=data,
                        tags=tag_list, kind=kind, ip=client_ip(request))


@router.delete("/docs/{doc_id}")
def archive(doc_id: str, request: Request, user: User = Depends(current_user)):
    mod.archive(user, doc_id, ip=client_ip(request))
    return {"ok": True}
