"""知识库目录响应缓存：命中、ETag/304、资料变化后立即失效。"""
from __future__ import annotations


def _upload(client, headers, name: str, raw: bytes):
    return client.post(
        "/api/kb/upload", headers=headers,
        data={"tags": "培训", "kind": "training"},
        files={"file": (name, raw, "application/octet-stream")},
    )


def test_docs_cache_etag_304_and_invalidation(client, h_admin, h_advisor):
    # 第一次：构建并缓存
    r1 = client.get("/api/kb/docs", headers=h_advisor)
    assert r1.status_code == 200, r1.text
    etag = r1.headers.get("etag")
    assert etag, "目录响应应带 ETag，方便客户端条件请求"
    assert "Accept-Encoding" in (r1.headers.get("vary") or "")
    # 第二次：命中缓存（ETag 不变）
    r2 = client.get("/api/kb/docs", headers=h_advisor)
    assert r2.status_code == 200
    assert r2.headers.get("etag") == etag
    # 条件请求：If-None-Match 命中时 304，不返回正文
    r3 = client.get("/api/kb/docs", headers={**h_advisor, "If-None-Match": etag})
    assert r3.status_code == 304
    assert not r3.content

    # 上传新资料后：架构缓存立即失效，下一次请求看到新文档且 ETag 变化
    up = _upload(client, h_admin, "缓存失效验证.md", "# 缓存\n\n这是一篇用于验证缓存失效的新资料。\n".encode("utf-8"))
    assert up.status_code == 200, up.text
    r4 = client.get("/api/kb/docs", headers=h_advisor)
    assert r4.status_code == 200
    assert r4.headers.get("etag") != etag
    assert any(d["title"] == "缓存失效验证" for d in r4.json()["docs"])


def test_docs_cache_separates_admin_and_advisor_payload(client, h_admin, h_advisor):
    admin_body = client.get("/api/kb/docs", headers=h_admin).json()
    adv_body = client.get("/api/kb/docs", headers=h_advisor).json()
    assert admin_body["can_manage"] is True
    assert adv_body["can_manage"] is False
    assert adv_body["gaps"] == []
    assert admin_body["docs"] and adv_body["docs"]
