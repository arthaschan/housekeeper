"""粤语 / 繁体中文提问：检索归一、回答语言、工作台分流。"""
from __future__ import annotations

from app.rag.embed import tokenize
from app.rag.zh import detect_locale, has_cantonese, normalize_for_match


def test_normalize_cantonese_to_written_chinese():
    assert normalize_for_match("客戶話驚鎖太久，個仔要買樓，點回應？") == "客户说怕锁太久，孩子要房贷，怎么回应？"
    assert normalize_for_match("醫療保險理賠要準備咩文件？") == "医疗保险理赔要准备什么文件？"
    assert normalize_for_match("係唔係要買保險？") == "是不是要买保险？"
    # 简体字写的粤语同样能归一
    assert normalize_for_match("新人入职之后 MPF 账户点样设立？") == "新人入职之后 MPF 账户怎样设立？"
    # 保护词不能被单字规则误伤
    assert normalize_for_match("系統設置同關係") == "系统设置同关系"
    assert "讲义" in normalize_for_match("課程講義有講點樣申請理賠")


def test_tokenize_aligns_simplified_and_traditional():
    assert tokenize("客戶說怕鎖太久") == tokenize("客户说怕锁太久")
    assert tokenize("醫療保險理賠") == tokenize("医疗保险理赔")


def test_detect_locale():
    assert detect_locale("医疗险理赔需要准备什么文件？") == "zh-hans"
    assert detect_locale("醫療保險理賠需要準備什麼文件？") == "zh-hant"
    assert detect_locale("客戶話驚鎖太久，個仔要買樓，點回應？") == "yue"
    assert has_cantonese("今日有咩安排？") is True
    assert has_cantonese("今天有什么安排？") is False


def _ask(client, h, q, mode="kb"):
    r = client.post("/api/chat", headers=h, json={"question": q, "mode": mode})
    assert r.status_code == 200, r.text
    return r.json()


def test_cantonese_question_answers_in_traditional_cantonese(client, h_advisor):
    body = _ask(client, h_advisor, "客戶話驚鎖太久，個仔要買樓，點回應？")
    assert body["refused"] is False
    assert body["locale"] == "yue"
    assert body["citations"]
    assert "資料" in body["answer"] and "资料" not in body["answer"]


def test_traditional_and_simplified_queries_hit_same_material(client, h_advisor):
    trad = _ask(client, h_advisor, "醫療保險理賠需要準備什麼文件？")
    simp = _ask(client, h_advisor, "医疗险理赔需要准备什么文件？")
    assert trad["refused"] is False and simp["refused"] is False
    assert trad["locale"] == "zh-hant"
    assert simp["locale"] == "zh-hans"
    assert trad["citations"][0]["doc_id"] == simp["citations"][0]["doc_id"]
    assert "資料" in trad["answer"]


def test_cantonese_schedule_and_intel_are_routed(client, h_advisor):
    s = _ask(client, h_advisor, "今日有咩安排？", mode="auto")
    assert s["mode"] == "schedule"
    assert s["locale"] == "yue"
    assert "今日日程" in s["answer"] and "未完成" in s["answer"]

    i = _ask(client, h_advisor, "今日有咩情報簡報？", mode="auto")
    assert i["mode"] == "intel"
    assert i["locale"] == "yue"
    # 固定模板也按繁体输出
    assert "情报" not in i["answer"]


def test_ui_traditional_forces_traditional_answer_for_simplified_question(client, h_advisor):
    """界面切到繁體后，简体提问也按繁体作答；不传 locale 时维持按提问语言判定。"""
    r = client.post("/api/chat", headers=h_advisor,
                    json={"question": "医疗险理赔需要准备什么文件？", "mode": "kb", "locale": "zh-hant"})
    body = r.json()
    assert body["locale"] == "zh-hant"
    assert "資料" in body["answer"] and "资料" not in body["answer"]
    # 粤语提问不受界面语种影响
    y = client.post("/api/chat", headers=h_advisor,
                    json={"question": "今日有咩安排？", "mode": "auto", "locale": "zh-hant"}).json()
    assert y["locale"] == "yue"
