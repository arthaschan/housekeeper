"""知识库目录改版：内容缺口汇总 + 工作台聊天技能分流。"""
from __future__ import annotations


def test_gap_questions_aggregate_refused_and_admin_only(client, h_admin, h_advisor, h_shenyan):
    q = "火星移民需要办理什么签证"
    for _ in range(2):
        r = client.post("/api/chat", headers=h_advisor, json={"question": q, "mode": "kb"})
        assert r.status_code == 200, r.text
        assert r.json().get("refused") is True

    body = client.get("/api/kb/docs", headers=h_admin).json()
    assert body["can_manage"] is True
    gap = next((g for g in body["gaps"] if g["q"] == q), None)
    assert gap is not None, body["gaps"]
    assert gap["count"] >= 2
    assert gap["reason"] == "no_hit"

    # 非管理员不返回缺口数据
    other = client.get("/api/kb/docs", headers=h_advisor).json()
    assert other["can_manage"] is False
    assert other["gaps"] == []

    # 总经理有 kb.manage，也能看到
    gm = client.get("/api/kb/docs", headers=h_shenyan).json()
    assert gm["can_manage"] is True
    assert any(g["q"] == q for g in gm["gaps"])


def test_chat_kb_mode_still_answers_with_citations(client, h_advisor):
    r = client.post("/api/chat", headers=h_advisor, json={
        "question": "医疗险理赔需要准备什么文件？", "mode": "kb",
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "kb"
    assert body["refused"] is False
    assert body["citations"]


def test_chat_schedule_mode_reads_events_and_tasks(client, h_advisor):
    r = client.post("/api/chat", headers=h_advisor, json={
        "question": "今天有什么安排", "mode": "auto",
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "schedule", body
    assert "今日日程" in body["answer"]
    assert "未完成待办" in body["answer"]
    assert any(l["href"] == "#/schedule" for l in body.get("links", []))


def test_chat_intel_mode_returns_today_brief_or_empty(client, h_shenyan):
    r = client.post("/api/chat", headers=h_shenyan, json={
        "question": "今天有什么情报", "mode": "auto",
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "intel", body
    assert body["status"] in ("ok", "empty")
    if body["status"] == "ok":
        assert body.get("brief_id")
        assert any(l["href"].startswith("#/intel") for l in body.get("links", []))
