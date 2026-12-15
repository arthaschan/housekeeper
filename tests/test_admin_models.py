"""管理台的模型与密钥：供应商分组、默认模型、密钥只写不读。

这些测试守的是「界面点完之后系统到底怎么想」，不是界面本身：
密钥是否真的写到该供应商的每个型号、默认模型是否真的会被调用、
新供应商是否会自动出现在列表里。
"""
from __future__ import annotations

from app.llm import registry


def test_sync_models_adds_missing_provider_models_idempotently(client):
    """升级后新供应商要自动出现；重复调用不能加重复行，也不能动已改过的价格。"""
    before = {r["model_id"] for r in registry.list_models()}
    assert registry.sync_models() == []            # 已经同步过，第二次应该什么都不做
    after = {r["model_id"] for r in registry.list_models()}
    assert before == after

    # 删掉一个型号，再同步应该只补回它
    row = next(r for r in registry.list_models() if r["model_id"] == "gemini-4-neon")
    from app.db import q1
    from app.db import update
    update("model_config", {"id": row["id"]}, {"model_id": "gemini-4-neon-gone"})

    added = registry.sync_models()
    assert added == ["gemini-4-neon"]
    ids = {r["model_id"] for r in registry.list_models()}
    assert "gemini-4-neon" in ids and "gemini-4-neon-gone" in ids


def test_provider_key_writes_to_every_model_of_that_provider(client, h_admin):
    """一把密钥覆盖该供应商标下所有型号，别的供应商不受影响。"""
    r = client.put("/api/models/providers/deepseek/key", headers=h_admin,
                   json={"api_key": "sk-test-deepseek-0001"})
    assert r.status_code == 200
    assert r.json()["models"] >= 2

    models = registry.list_models()
    ds = [m for m in models if m["provider"] == "deepseek"]
    gm = [m for m in models if m["provider"] == "gemini"]
    assert ds and all(m["has_key"] for m in ds)
    assert gm and not any(m["has_key"] for m in gm)

    # 接口不回传明文，只回掩码
    assert all("sk-test-deepseek-0001" != m.get("key_masked") for m in ds)


def test_provider_key_rejects_empty_and_unknown(client, h_admin):
    assert client.put("/api/models/providers/deepseek/key", headers=h_admin,
                      json={"api_key": "   "}).status_code == 400
    assert client.put("/api/models/providers/kimi/key", headers=h_admin,
                      json={"api_key": "x"}).status_code == 400


def test_setting_default_also_enables_it(client, h_admin):
    """设为默认必须同时启用。

    否则 active_model() 会返回 None（它要求 enabled=1），表现为
    「界面上默认是 v4-pro，实际却走本地引擎」，而且不报任何错。
    """
    client.put("/api/models/providers/deepseek/key", headers=h_admin,
               json={"api_key": "sk-test-deepseek-0002"})   # 先有密钥，才允许设为默认
    models = registry.list_models()
    target = next(m for m in models if m["model_id"] == "deepseek-v4-pro")
    assert target["enabled"] == 0                  # 前置：它原本是停用的

    r = client.post(f"/api/models/{target['id']}/default", headers=h_admin)
    assert r.status_code == 200

    row = registry.active_model()
    assert row is not None, "设为默认后应能真正被选中"
    assert row["model_id"] == "deepseek-v4-pro"


def test_keyless_model_cannot_be_made_default(client, h_admin):
    """没有密钥却成了默认，界面会显示它是默认，实际却走本地引擎——必须拦住。"""
    models = registry.list_models()
    target = next(m for m in models if m["model_id"] == "gemini-4-neon")
    assert not target["has_key"]

    r = client.post(f"/api/models/{target['id']}/default", headers=h_admin)
    assert r.status_code == 400
    assert "密钥" in r.json()["detail"]


def test_models_endpoint_groups_by_provider(client, h_admin):
    d = client.get("/api/models", headers=h_admin).json()
    providers = {m["provider"] for m in d["models"]}
    assert {"deepseek", "gemini"} <= providers
    assert d["provider_labels"]["gemini"] == "Gemini"
    assert "deepseek" in d["providers"]            # 供应商级密钥状态供界面显示


def test_old_models_are_upgraded_in_place(client):
    """老库里的下线型号（gpt-4o-mini 等）升级时原地改写为新型号，配置不丢。"""
    from app.db import delete, insert, now_iso, q, q1, update

    luna = q1("SELECT * FROM model_config WHERE model_id = 'gpt-6-luna'")
    assert luna is not None
    # 把这一行改回旧型号，模拟升级前的数据库
    update("model_config", {"id": luna["id"]}, {"model_id": "gpt-4o-mini", "name": "ChatGPT · gpt-4o-mini",
                                                 "price_in": 1.1, "price_out": 4.4})
    added = registry.sync_models()
    assert "gpt-6-luna" not in added          # 原地升级，不是新增
    rows = q("SELECT * FROM model_config WHERE id = ?", (luna["id"],))
    assert rows and rows[0]["model_id"] == "gpt-6-luna"
    assert rows[0]["name"] == "ChatGPT · gpt-6-luna"
    assert rows[0]["price_in"] == 0.72
    assert not q("SELECT id FROM model_config WHERE model_id = 'gpt-4o-mini'")
    ids = {r["model_id"] for r in registry.list_models()}
    assert {"gemini-4-carbon", "gemini-4-neon", "gpt-6-luna", "gpt-6.3-astra"} <= ids
