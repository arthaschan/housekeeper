"""模型与密钥管理（仅管理员）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app import config
from app.core.security import audit, require
from app.llm import gateway, registry
from app.routers.deps import client_ip, current_user

router = APIRouter(prefix="/api/models", tags=["models"])


class ModelPatch(BaseModel):
    api_key: str | None = None
    enabled: bool | None = None
    model_id: str | None = None
    base_url: str | None = None


@router.get("")
def list_models(user=Depends(current_user)):
    require(user, "admin.all")
    default = registry.default_row()
    return {
        "models": registry.list_models(),
        "default_id": default["id"] if default else "",
        "local_only": config.LOCAL_ONLY,
        "provider_labels": {"deepseek": "DeepSeek", "openai": "ChatGPT"},
    }


@router.put("/{model_id}")
def patch_model(model_id: str, body: ModelPatch, request: Request, user=Depends(current_user)):
    require(user, "admin.all")
    row = registry.get_model(model_id)
    if not row:
        raise HTTPException(status_code=404, detail="模型不存在")
    registry.save_model(
        model_id,
        api_key=body.api_key,
        enabled=body.enabled,
        model_name=body.model_id,
        base_url=body.base_url,
    )
    audit(user, "admin.model.update", resource_type="model", resource_id=model_id,
          detail={
            "key_set": bool(body.api_key),
            "enabled": body.enabled,
            "model_id": body.model_id,
        },
          risk="high", ip=client_ip(request))
    return {"ok": True}


@router.post("/{model_id}/default")
def make_default(model_id: str, request: Request, user=Depends(current_user)):
    require(user, "admin.all")
    if not registry.get_model(model_id):
        raise HTTPException(status_code=404, detail="模型不存在")
    registry.set_default(model_id)
    audit(user, "admin.model.default", resource_type="model", resource_id=model_id,
          risk="high", ip=client_ip(request))
    return {"ok": True}


@router.post("/{model_id}/test")
def test_model(model_id: str, user=Depends(current_user)):
    require(user, "admin.all")
    row = registry.get_model(model_id)
    if not row:
        raise HTTPException(status_code=404, detail="模型不存在")
    if not row.get("api_key"):
        raise HTTPException(status_code=400, detail="这个模型还没填密钥")
    res = gateway.chat(
        "connectivity",
        [
            {"role": "system", "content": "只回答两个字：正常"},
            {"role": "user", "content": "连通性测试"},
        ],
        max_tokens=16,
        tenant_id=user.tenant_id,
        employee_id=user.id,
        source="admin.test",
        mock=lambda: "",
    )
    if res.status != "ok":
        return {"ok": False, "status": res.status, "error": res.error, "model": res.model}
    return {"ok": True, "status": res.status, "model": res.model,
            "latency_ms": res.latency_ms, "reply": res.text[:40]}
