"""模型注册表：两家供应商（DeepSeek / OpenAI），密钥由管理员在界面填写。

刻意不做「多模型路由」：王炎团队的使用场景是低频高质量产出，
一个默认模型 + 本地兜底足够；把选择权留在界面上，比藏在代码里更可信。
"""
from __future__ import annotations

from app.db import insert, new_id, now_iso, q, q1

DEFAULT_MODELS = [
    {
        "provider": "deepseek",
        "name": "DeepSeek · deepseek-chat",
        "model_id": "deepseek-chat",
        "base_url": "https://api.deepseek.com/v1",
        "price_in": 2.0,
        "price_out": 8.0,
        "note": "中文表达稳定，适合方案与简报；按量计费",
    },
    {
        "provider": "deepseek",
        "name": "DeepSeek · deepseek-reasoner",
        "model_id": "deepseek-reasoner",
        "base_url": "https://api.deepseek.com/v1",
        "price_in": 4.0,
        "price_out": 16.0,
        "note": "复杂条款对比与多步推理更快出结论，成本约为 chat 的 2 倍",
    },
    {
        "provider": "openai",
        "name": "ChatGPT · gpt-4o-mini",
        "model_id": "gpt-4o-mini",
        "base_url": "https://api.openai.com/v1",
        "price_in": 1.1,
        "price_out": 4.4,
        "note": "英文资料与结构化输出稳定；需可访问 OpenAI 的网络",
    },
    {
        "provider": "openai",
        "name": "ChatGPT · gpt-4o",
        "model_id": "gpt-4o",
        "base_url": "https://api.openai.com/v1",
        "price_in": 18.0,
        "price_out": 72.0,
        "note": "长文档改写质量最好，成本较高，建议只用于终稿润色",
    },
]


def seed_models() -> None:
    if q1("SELECT id FROM model_config LIMIT 1"):
        return
    for i, m in enumerate(DEFAULT_MODELS):
        insert(
            "model_config",
            {
                "id": new_id("mdl"),
                "provider": m["provider"],
                "name": m["name"],
                "model_id": m["model_id"],
                "base_url": m["base_url"],
                "api_key": "",
                "enabled": 1 if i == 0 else 0,
                "is_default": 1 if i == 0 else 0,
                "price_in": m["price_in"],
                "price_out": m["price_out"],
                "note": m["note"],
                "updated_at": now_iso(),
            },
        )


def _mask(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 8:
        return "••••"
    return f"{key[:4]}••••{key[-4:]}"


def list_models() -> list[dict]:
    rows = q("SELECT * FROM model_config ORDER BY provider, price_in")
    for r in rows:
        r["has_key"] = bool(r.get("api_key"))
        r["key_masked"] = _mask(r.get("api_key") or "")
        r.pop("api_key", None)
    return rows


def get_model(model_id: str) -> dict | None:
    return q1("SELECT * FROM model_config WHERE id = ?", (model_id,))


def active_model() -> dict | None:
    row = q1(
        "SELECT * FROM model_config WHERE is_default = 1 AND enabled = 1 LIMIT 1"
    )
    if row and row.get("api_key"):
        return row
    return None


def default_row() -> dict | None:
    return q1("SELECT * FROM model_config WHERE is_default = 1 LIMIT 1")


def set_default(model_id: str) -> None:
    for r in q("SELECT id FROM model_config"):
        from app.db import update

        update(
            "model_config",
            {"id": r["id"]},
            {"is_default": 1 if r["id"] == model_id else 0, "updated_at": now_iso()},
        )


def save_model(model_id: str, *, api_key: str | None = None, enabled: bool | None = None,
               model_name: str | None = None, base_url: str | None = None) -> None:
    from app.db import update

    data: dict = {"updated_at": now_iso()}
    if api_key is not None:
        data["api_key"] = api_key.strip()
    if enabled is not None:
        data["enabled"] = 1 if enabled else 0
    if model_name:
        data["model_id"] = model_name.strip()
    if base_url:
        data["base_url"] = base_url.strip()
    update("model_config", {"id": model_id}, data)


def provider_label(provider: str) -> str:
    return {"deepseek": "DeepSeek", "openai": "ChatGPT"}.get(provider, provider)
