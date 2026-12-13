"""模型注册表：两家供应商（DeepSeek / OpenAI），密钥由管理员在界面填写。

刻意不做「多模型路由」：团队的使用场景是低频高质量产出，
一个默认模型 + 本地兜底足够；把选择权留在界面上，比藏在代码里更可信。
"""
from __future__ import annotations

from app.db import insert, new_id, now_iso, q, q1

#: 价格为「每百万 token」，已按 1 USD≈7.2 CNY 折算，取高峰时段费率（偏保守）。
#: 官方按美元计费，这里是给团队看成本的近似值，不是账单。
DEFAULT_MODELS = [
    {
        "provider": "deepseek",
        "name": "DeepSeek · deepseek-flash",
        "model_id": "deepseek-flash",
        "base_url": "https://api.deepseek.com",
        "price_in": 2.2,       # $0.30 / 1M 输入（高峰，未命中缓存）
        "price_out": 8.6,      # $1.20 / 1M 输出（高峰）
        "note": "中文表达稳定，适合方案与简报；V4.1-Flash，1M 上下文",
    },
    {
        "provider": "deepseek",
        "name": "DeepSeek · deepseek-v4-pro",
        "model_id": "deepseek-v4-pro",
        "base_url": "https://api.deepseek.com",
        "price_in": 9.5,       # $1.32 / 1M 输入（高峰）
        "price_out": 28.5,     # $3.96 / 1M 输出（高峰）
        "note": "复杂条款对比与多步推理更准，成本约 flash 的 4 倍，按需启用",
    },
    {
        "provider": "gemini",
        "name": "Gemini · gemini-4-hydrogen",
        "model_id": "gemini-4-hydrogen",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "price_in": 10.8,      # $1.50 / 1M 输入
        "price_out": 54.0,     # $7.50 / 1M 输出（含思考）
        "note": "Google 高速档，长文档与英文资料理解强；成本约为 deepseek-flash 的 5 倍",
    },
    {
        "provider": "gemini",
        "name": "Gemini · gemini-4-neon",
        "model_id": "gemini-4-neon",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "price_in": 21.6,      # $3.00 / 1M 输入
        "price_out": 108.0,    # $15.00 / 1M 输出
        "note": "均衡旗舰档，多步推理与结构化输出更稳；成本较高，按需启用",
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


def sync_models() -> list[str]:
    """把 DEFAULT_MODELS 里新增的型号补进库，返回补了哪些。

    只在库为空时 seed 是不够的：`seed_models()` 第二次启动就什么都不做，
    后来加进代码的供应商（比如 Gemini）永远不会出现在界面上。
    这里按 model_id 比对，已有的一律不动——管理员改过的价格与密钥不能被覆盖。
    """
    have = {r["model_id"] for r in q("SELECT model_id FROM model_config")}
    added: list[str] = []
    for m in DEFAULT_MODELS:
        if m["model_id"] in have:
            continue
        insert(
            "model_config",
            {
                "id": new_id("mdl"),
                "provider": m["provider"],
                "name": m["name"],
                "model_id": m["model_id"],
                "base_url": m["base_url"],
                "api_key": "",
                "enabled": 0,
                "is_default": 0,
                "price_in": m["price_in"],
                "price_out": m["price_out"],
                "note": m["note"],
                "updated_at": now_iso(),
            },
        )
        added.append(m["model_id"])
    return added


def set_provider_key(provider: str, api_key: str) -> int:
    """一个供应商一把密钥：写到该供应商的所有型号上，返回改了行数。

    界面按供应商填一次就够了。密钥存在每一行，是为了让网关只依赖
    「这一行怎么调」而不必再往上查一层；代价是同一把密钥有多份副本，
    所以更换时必须一起改——这个方法就是那个「一起改」。
    """
    from app.db import update

    rows = q("SELECT id FROM model_config WHERE provider = ?", (provider,))
    for r in rows:
        update("model_config", {"id": r["id"]},
               {"api_key": api_key.strip(), "updated_at": now_iso()})
    return len(rows)


def provider_key_state() -> dict[str, dict]:
    """每个供应商的密钥状态：是否已配、掩码、可用型号数。给界面用。"""
    out: dict[str, dict] = {}
    for r in q("SELECT provider, api_key, enabled, model_id FROM model_config"):
        p = r["provider"]
        s = out.setdefault(p, {"has_key": False, "key_masked": "", "models": 0,
                               "enabled": 0, "any_key": ""})
        s["models"] += 1
        s["enabled"] += 1 if r["enabled"] else 0
        if r["api_key"] and not s["has_key"]:
            s["has_key"] = True
            s["key_masked"] = _mask(r["api_key"])
    return out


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
    """设为默认时一并启用。

    否则会出现「界面上显示默认是 A，实际调用却走本地引擎」——
    因为 active_model() 要求 is_default=1 **且** enabled=1，
    而 A 原本是停用状态。这种不一致不报错，只表现为「模型不生效」。
    """
    for r in q("SELECT id FROM model_config"):
        from app.db import update

        data: dict = {"updated_at": now_iso()}
        if r["id"] == model_id:
            data["is_default"] = 1
            data["enabled"] = 1
        else:
            data["is_default"] = 0
        update("model_config", {"id": r["id"]}, data)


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
