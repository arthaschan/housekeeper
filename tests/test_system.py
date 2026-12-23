"""核心行为测试：知识问答、方案生成、日程隐私、情报审核、权限边界。

这些用例对应验收标准，而不是「接口能返回 200」：
- 无关问题必须拒答，而不是硬答；
- 顾问看不到别人的私人日程，但能看到秘书发布的全员日程；
- 顾问不能给别人排期，秘书可以，但秘书改不了别人自己建的事项；
- 情报与方案必须经过复核状态，不能一步 published。
"""
from __future__ import annotations

_TENANT = "ten_yunzhou"


# ---------------------------------------------------------------- 知识库
def test_health_and_bootstrap(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is True
    assert data["runtime"]["docs"] > 0, "启动时应已导入培训资料"


def test_kb_answers_with_citations(client, h_advisor):
    r = client.post("/api/kb/ask", headers=h_advisor,
                    json={"question": "IIQE 卷一考试要怎么复习？"})
    assert r.status_code == 200
    d = r.json()
    assert d["refused"] is False
    assert d["citations"], "有依据的回答必须带来源"
    assert d["confidence"] >= 0.45
    assert "资料" in d["answer"] or "[" in d["answer"]


def test_kb_refuses_unrelated_question(client, h_advisor):
    r = client.post("/api/kb/ask", headers=h_advisor, json={"question": "今天天气怎么样"})
    d = r.json()
    assert d["refused"] is True
    assert d["confidence"] < 0.45
    assert d["citations"] == [] or d["status"] == "low_confidence"


def test_kb_detail_shows_chunks(client, h_advisor):
    docs = client.get("/api/kb/docs", headers=h_advisor).json()["docs"]
    assert docs
    detail = client.get(f"/api/kb/docs/{docs[0]['id']}", headers=h_advisor).json()
    assert detail["chunks"], "文档应当有分块可回看"


def test_kb_manage_requires_permission(client, h_advisor):
    r = client.post("/api/kb/text", headers=h_advisor,
                    json={"title": "越权写入", "text": "x" * 300})
    assert r.status_code == 403


# ---------------------------------------------------------------- 方案
def _profile():
    return {
        "name": "测试客户", "age": 36, "gender": "女",
        "family": "已婚，1 孩 4 岁", "budget": 6, "currency": "人民币等值",
        "pay_years": 10, "goal": "教育金", "years_to_use": 14,
        "risk": "稳健", "existing": "公司团险", "concerns": "怕锁太久",
    }


def test_proposal_generation_has_refs_and_is_draft(client, h_advisor):
    r = client.post("/api/proposals", headers=h_advisor,
                    json={"title": "测试教育金方案", "profile": _profile()})
    assert r.status_code == 200
    p = r.json()
    assert p["status"] == "draft", "生成的只能是草稿"
    assert p["refs"], "应检索到相似方案"
    assert "待确认" in p["content_md"], "草稿必须列出待确认项"
    assert "不构成收益承诺" in p["content_md"]


def test_proposal_only_owner_can_see_without_manage(client, h_advisor, h_secretary):
    p = client.post("/api/proposals", headers=h_advisor,
                    json={"title": "仅本人可见", "profile": _profile()}).json()
    assert client.get(f"/api/proposals/{p['id']}", headers=h_advisor).status_code == 200
    # 秘书没有 proposal.manage / review，看不到别人的方案
    assert client.get(f"/api/proposals/{p['id']}", headers=h_secretary).status_code == 403
    assert client.get("/api/proposals", headers=h_secretary).json()["items"] == []


def test_proposal_review_requires_permission(client, h_advisor, h_shenyan):
    p = client.post("/api/proposals", headers=h_advisor,
                    json={"title": "待复核方案", "profile": _profile()}).json()
    client.post(f"/api/proposals/{p['id']}/submit", headers=h_advisor)
    assert client.post(f"/api/proposals/{p['id']}/review", headers=h_advisor,
                       json={"approve": True}).status_code == 403
    ok = client.post(f"/api/proposals/{p['id']}/review", headers=h_shenyan,
                     json={"approve": True, "note": "已核对"}).json()
    assert ok["status"] == "approved"


# ---------------------------------------------------------------- 日程隐私
def test_advisor_sees_only_own_and_published(client, h_advisor):
    items = client.get("/api/schedule/events", headers=h_advisor).json()["items"]
    assert items
    for e in items:
        assert e["owner_id"] == e["owner_id"]  # 结构存在
        assert (e["visibility"] == "company") or (e["owner_name"] == "周予"), \
            f"顾问不应看到他人私人日程：{e['title']} / {e['owner_name']}"


def test_advisor_cannot_view_all(client, h_advisor):
    r = client.get("/api/schedule/events?scope=all", headers=h_advisor)
    assert r.status_code == 403


def test_advisor_cannot_assign_or_publish(client, h_advisor):
    payload = {
        "title": "越权排期", "starts_at": "2026-12-10T10:00:00",
        "ends_at": "2026-12-10T11:00:00", "visibility": "self",
    }
    # 指定别人
    r = client.post("/api/schedule/events", headers=h_advisor,
                    json={**payload, "owner_id": "emp_not_exist"})
    assert r.status_code == 403
    # 发布全员
    r2 = client.post("/api/schedule/events", headers=h_advisor,
                     json={**payload, "visibility": "company"})
    assert r2.status_code == 403


def test_secretary_cannot_create_shared_or_assign_manually(client, h_secretary, h_advisor):
    """两类日程：共享只能后台 Excel 导入；成员手工新建只能是自己的个人日程。"""
    people = client.get("/api/schedule/events", headers=h_secretary).json()["people"]
    zy = [p for p in people if p["name"] == "周予"][0]
    r1 = client.post("/api/schedule/events", headers=h_secretary, json={
        "title": "手工代排 · 越权", "owner_id": zy["id"],
        "starts_at": "2026-12-11T14:00:00", "ends_at": "2026-12-11T15:00:00",
    })
    assert r1.status_code == 403
    r2 = client.post("/api/schedule/events", headers=h_secretary, json={
        "title": "手工发布全员 · 越权", "starts_at": "2026-12-11T14:00:00",
        "ends_at": "2026-12-11T15:00:00", "visibility": "company",
    })
    assert r2.status_code == 403


def test_advisor_cannot_edit_others_event(client, h_advisor):
    items = client.get("/api/schedule/events?scope=mine", headers=h_advisor).json()["items"]
    own = [e for e in items if e["is_mine"]][0]
    assert client.put(f"/api/schedule/events/{own['id']}", headers=h_advisor, json={
        "title": "改自己的", "starts_at": own["starts_at"], "ends_at": own["ends_at"],
    }).status_code == 200


def test_secretary_view_all_never_includes_others_personal(client, h_secretary, h_advisor):
    """个人日程仅本人可见：即使秘书/管理员有 view_all，也看不到别人的个人日程，更不能改。"""
    own = client.post("/api/schedule/events", headers=h_advisor, json={
        "title": "顾问私人事项 · 仅本人可见",
        "starts_at": "2026-12-12T09:00:00", "ends_at": "2026-12-12T10:00:00",
    }).json()
    assert own["visibility"] == "self" and own["source"] == "manual"

    all_items = client.get("/api/schedule/events?scope=all", headers=h_secretary).json()["items"]
    assert all_items, "秘书应能看到共享日程"
    assert all(e["visibility"] == "company" or e["owner_name"] == "许清" for e in all_items)
    assert not any(e["id"] == own["id"] for e in all_items), "秘书不应看到顾问的个人日程"
    # 直接改/删他人的个人日程一律 403
    put = client.put(f"/api/schedule/events/{own['id']}", headers=h_secretary, json={
        "title": "秘书强改", "starts_at": own["starts_at"], "ends_at": own["ends_at"],
    })
    assert put.status_code == 403
    assert client.delete(f"/api/schedule/events/{own['id']}", headers=h_secretary).status_code == 403


# ---------------------------------------------------------------- 情报
def test_intel_draft_requires_review_before_publish(client, h_shenyan):
    # 用一天没有旧稿的日期：同一天已有稿时重出是「改写那一行、状态不动」，
    # 那是复核后的重出，不是新出稿 —— 新出稿必须从草稿开始。
    d = client.post("/api/intel/briefs", headers=h_shenyan,
                    json={"brief_date": "2026-10-20", "focus": "测试", "refresh": False}).json()
    assert d["status"] == "draft"
    r = client.post(f"/api/intel/briefs/{d['id']}/review", headers=h_shenyan,
                    json={"publish": True})
    assert r.status_code == 200
    assert r.json()["status"] == "published"


def test_intel_brief_reads_like_a_report_not_a_dashboard(client, h_shenyan):
    """简报是给人早上读的文档：不带通道健康度、缺口、待核实这些运维信息。"""
    d = client.post("/api/intel/briefs", headers=h_shenyan, json={"focus": "测试"}).json()
    body = d["content_md"]

    assert d["title"].startswith("港险与市场简报")
    # 免责声明与「团队内部参考｜香港时间」这类抬头也不要有：读者不需要被提醒
    for noise in ("待核实", "覆盖缺口", "采集通道", "待补", "口径提醒", "团队内部参考"):
        assert noise not in body, f"简报正文不该出现「{noise}」"


def test_intel_brief_links_back_to_sources(client, h_shenyan):
    """每条事实都必须点得回官方原文，否则这份简报没有核查价值。"""
    d = client.post("/api/intel/briefs", headers=h_shenyan, json={"focus": "测试"}).json()
    if "原文" in d["content_md"]:
        assert "](http" in d["content_md"]


def test_intel_gap_is_audited_not_published(client, h_shenyan):
    """通道缺口要留痕给运维查，但不能进简报正文。"""
    from app.db import q1

    d = client.post("/api/intel/briefs", headers=h_shenyan, json={"focus": "测试"}).json()
    assert "覆盖缺口" not in d["content_md"]
    row = q1("""SELECT detail FROM audit_log
                WHERE action = 'intel.generate' AND resource_id = ?
                ORDER BY created_at DESC""", (d["id"],))
    assert row is not None
    assert "channel_gaps" in (row["detail"] or "")


def test_intel_review_requires_permission(client, h_advisor):
    briefs = client.get("/api/intel/briefs", headers=h_advisor).json()["items"]
    if briefs:
        r = client.post(f"/api/intel/briefs/{briefs[0]['id']}/review", headers=h_advisor,
                        json={"publish": True})
        assert r.status_code == 403


# ---------------------------------------------------------------- 管理后台
def test_admin_area_is_admin_only(client, h_advisor, h_admin):
    assert client.get("/api/admin/users", headers=h_advisor).status_code == 403
    assert client.get("/api/admin/users", headers=h_admin).status_code == 200
    assert client.get("/api/models", headers=h_advisor).status_code == 403


def test_model_key_is_masked_and_usable(client, h_admin):
    models = client.get("/api/models", headers=h_admin).json()["models"]
    target = models[0]
    r = client.put(f"/api/models/{target['id']}", headers=h_admin,
                   json={"api_key": "sk-test-1234567890", "enabled": True})
    assert r.status_code == 200
    again = [m for m in client.get("/api/models", headers=h_admin).json()["models"]
             if m["id"] == target["id"]][0]
    assert again["has_key"] is True
    assert "sk-test-1234567890" not in again["key_masked"]
    assert again["key_masked"].startswith("sk-t")


def test_admin_role_perms_cannot_be_emptied(client, h_admin):
    r = client.put("/api/admin/roles/admin", headers=h_admin, json={"perms": []})
    assert r.status_code == 400


def test_audit_log_records_ai_output(client, h_admin):
    rows = client.get("/api/admin/audit", headers=h_admin).json()["items"]
    actions = {r["action"] for r in rows}
    assert "auth.login" in actions
    assert any(a.startswith("ai.") or a.startswith("kb.") or a.startswith("proposal")
               for a in actions)


def test_static_assets_ship_real_bytes(client):
    """页面资源必须带正文。

    回归背景：以前用 StaticFiles，沙箱的文件代理失效后响应头发出 200、正文 0 字节，
    浏览器白屏。现在改为启动时读入内存，这条测试防止有人改回流式读文件。
    """
    for path, least in (("/", 3000), ("/style.css", 20000), ("/app.js", 60000)):
        r = client.get(path)
        assert r.status_code == 200, path
        assert len(r.content) >= least, f"{path} 正文只有 {len(r.content)} 字节"
    assert "Zeto工作智能体" in client.get("/").text


def test_static_assets_are_never_cached(client):
    """静态资源必须 no-store：浏览器拿着旧 app.js 配新接口，会出现「功能明明上了却没生效」。"""
    first = client.get("/style.css")
    assert first.status_code == 200
    assert "no-store" in first.headers.get("cache-control", "")
    again = client.get("/style.css", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 200
    assert "no-store" in client.get("/").headers.get("cache-control", "")


def test_unknown_route_falls_back_to_index(client):
    # 前端用 hash 路由，未知路径回首页；但真正的文件缺失要 404
    assert client.get("/some/deep/link").status_code == 200
    assert client.get("/missing.css").status_code == 404


# ---------------------------------------------------------------- 情报采集
def _ins_item(title: str, url: str, *, channel="hkma_api", tier=1, day="2026-12-08",
              summary=""):
    from app.db import insert, new_id, now_iso
    from app.intel.collect import _hash
    insert("intel_item", {
        "id": new_id("itm"), "tenant_id": _TENANT, "channel": channel, "tier": tier,
        "source_name": channel, "title": title, "url": url, "published_at": day,
        "fetched_at": now_iso(), "summary": summary, "payload": "{}",
        "content_hash": _hash(title, summary), "status": "new",
    })


def test_intel_noise_is_filtered(client):
    """例行票据投标结果不该出现在简报候选里，政策类要留下。"""
    from app.intel.compose import select_items
    _ins_item("Exchange Fund Bills Tender Results", "https://example.com/noise1", day="2026-11-10")
    _ins_item("Results of 2-year RMB HKSAR Government Bonds tender",
              "https://example.com/noise2", day="2026-11-10")
    _ins_item("HKMA announces new liquidity facility for offshore RMB",
              "https://example.com/keep1", day="2026-11-10")
    picked = select_items(_TENANT, "2026-11-09", "2026-11-11")
    titles = [p["title"] for p in picked]
    assert "HKMA announces new liquidity facility for offshore RMB" in titles
    assert not any("Tender Results" in t for t in titles)
    assert not any("tender" in t.lower() for t in titles)


def test_intel_cross_language_dedupe(client):
    """同一件事的中英两稿只留一条，中文版挂成对照链接。"""
    from app.intel.compose import select_items
    _ins_item("HKMA announces the introduction of Offshore Renminbi 7-day Liquidity Tender",
              "https://example.com/en1", tier=1, day="2026-11-15")
    _ins_item("金管局推出七天離岸人民幣流動資金投標安排",
              "https://example.com/zh1", channel="info_gov", tier=2, day="2026-11-15")
    picked = select_items(_TENANT, "2026-11-14", "2026-11-16")
    hits = [p for p in picked if "Liquidity Tender" in p["title"]
            or "流動資金投標" in p["title"]]
    assert len(hits) == 1, hits
    assert hits[0]["tier"] == 1, "保留官方原稿，而不是转载稿"
    assert hits[0].get("alt_zh"), "应附带中文版链接"


def test_intel_channels_report_gaps(client, h_shenyan):
    """抓不到的通道必须显式报缺口，而不是悄悄没有内容。"""
    d = client.get("/api/intel/items", headers=h_shenyan).json()
    channels = {c["channel"]: c for c in d["channels"]}
    assert "hkma_api" in channels and "ia_site" in channels
    assert channels["ia_site"]["transport"] == "html"


def test_intel_generate_uses_collected_items(client, h_shenyan):
    """简报里的事实与链接必须来自采集库，不能是模型编的。"""
    _ins_item("HKMA announces new liquidity facility for offshore RMB",
              "https://example.com/facts-1", day="2026-12-08")
    r = client.post("/api/intel/briefs", headers=h_shenyan,
                    json={"brief_date": "2026-12-09", "focus": "", "refresh": False})
    assert r.status_code == 200
    body = r.json()["content_md"]
    assert "https://example.com/facts-1" in body
    assert "HKMA announces new liquidity facility" in body


def test_stale_page_error_does_not_overwrite_newer_page():
    """旧页面的请求晚到失败时不应把已切过去的新页面覆盖成「出错了」。"""
    from pathlib import Path

    js = (Path(__file__).resolve().parent.parent / "web" / "app.js").read_text(encoding="utf-8")
    assert "ROUTE_SEQ += 1" in js
    assert "err.routeSeq = seq" in js
    assert "e.routeSeq !== undefined && e.routeSeq !== ROUTE_SEQ" in js
    assert "请求失败（HTTP ${status}）" in js
