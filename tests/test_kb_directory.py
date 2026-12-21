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

    # 总经理不是系统管理员：看不到导入区，也拿不到缺口数据
    gm = client.get("/api/kb/docs", headers=h_shenyan).json()
    assert gm["can_manage"] is False
    assert gm["gaps"] == []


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


def test_doc_folder_restores_original_network_drive_path():
    """知识库目录要按原始网盘文件夹浏览：标题里扁平化的 __ 路径需要还原。"""
    from app.modules.kb import AIA_FOLDER, UPLOAD_FOLDER, doc_folder

    meta = doc_folder({
        "title": "[医疗] JP文件盘__旧资料__小组会议__主题分享__2024年__4月__4月30日__签单案例分享_PeterLiu_cd6b45"
    })
    assert meta["series"] == "医疗"
    assert meta["folder"] == ["JP文件盘", "旧资料", "小组会议", "主题分享", "2024年", "4月", "4月30日"]
    assert meta["name"].startswith("签单案例分享")

    aia = doc_folder({"title": "[醫療] aia_01104c652f"})
    assert aia["folder"] == [AIA_FOLDER, "醫療"]

    up = doc_folder({"title": "MDRT 冲刺营培训 · 讲师 A（2026-10-21）"})
    assert up["folder"] == [UPLOAD_FOLDER]


def test_kb_docs_api_carries_folder_path_for_directory_browsing(client, h_admin):
    """资料目录接口必须返回 folder_path / doc_name，前端才能逐层展示原始文件夹。"""
    r = client.get("/api/kb/docs", headers=h_admin)
    assert r.status_code == 200, r.text
    docs = r.json()["docs"]
    assert docs
    for d in docs:
        assert isinstance(d.get("folder_path"), list) and d["folder_path"]
        assert d.get("doc_name")
        assert all(isinstance(x, str) and x for x in d["folder_path"])


def test_aia_docs_renamed_to_original_pdf_path_nest_under_product_folders():
    """改回原始 PDF 路径的 AIA 文档：挂在 AIA 根目录 › 系列 › 产品 › 文件类型 下，文件名就是 PDF 文件名。"""
    from app.modules.kb import AIA_FOLDER, AIA_TAG, doc_folder

    row = {
        "title": "[危疾] 「多重安心」危疾保險計劃2 (MCP2) (只適用於香港)__保單契約__(2013年12月) 基本計劃契約(標準)",
        "tags": [AIA_TAG, "危疾"],
    }
    meta = doc_folder(row)
    assert meta["folder"] == [AIA_FOLDER, "危疾", "「多重安心」危疾保險計劃2 (MCP2) (只適用於香港)", "保單契約"]
    assert meta["name"] == "(2013年12月) 基本計劃契約(標準)"


def test_aia_doc_without_folder_path_stays_directly_under_series():
    """没有原始目录（自动命名）的 AIA 文档直接挂在系列下。"""
    from app.modules.kb import AIA_FOLDER, AIA_TAG, doc_folder

    meta = doc_folder({"title": "[危疾] 自願醫保尊裕計劃 - 保障表 (HKD16,000)", "tags": [AIA_TAG]})
    assert meta["folder"] == [AIA_FOLDER, "危疾"]
    assert meta["name"] == "自願醫保尊裕計劃 - 保障表 (HKD16,000)"
