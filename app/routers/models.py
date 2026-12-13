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


class ProviderKey(BaseModel):
    api_key: str


@router.get("")
def list_models(user=Depends(current_user)):
    require(user, "admin.all")
    default = registry.default_row()
    return {
        "models": registry.list_models(),
        "default_id": default["id"] if default else "",
        "providers": registry.provider_key_state(),
        "local_only": config.LOCAL_ONLY,
        "provider_labels": {
            "deepseek": "DeepSeek", "gemini": "Gemini", "openai": "ChatGPT",
        },
    }


@router.put("/providers/{provider}/key")
def set_provider_key(provider: str, body: ProviderKey, request: Request,
                     user=Depends(current_user)):
    """一个供应商填一次密钥，写到它名下所有型号上。

    界面按供应商组织，管理员不该为了同一把密钥在两个型号输入框里各粘一遍。
    """
    require(user, "admin.all")
    if provider not in {"deepseek", "gemini", "openai"}:
        raise HTTPException(status_code=400, detail="不认识的供应商")
    key = (body.api_key or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="密钥不能为空")
    n = registry.set_provider_key(provider, key)
    if not n:
        raise HTTPException(status_code=404, detail="这个供应商下还没有型号")
    audit(user, "admin.model.key", resource_type="model_provider", resource_id=provider,
          detail={"rows": n, "key_set": True, "key_tail": key[-4:]},
          risk="high", ip=client_ip(request))
    return {"ok": True, "provider": provider, "models": n}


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
    row = registry.get_model(model_id)
    if not row:
        raise HTTPException(status_code=404, detail="模型不存在")
    if not row.get("api_key"):
        # 允许设为默认会让界面显示「默认是它」而实际静默走本地引擎
        raise HTTPException(status_code=400,
                            detail="这个型号还没有密钥：先填该供应商的密钥，再设为默认")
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
