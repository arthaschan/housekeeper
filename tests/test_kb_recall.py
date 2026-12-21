"""知识库全量召回：FTS 降级扫描、文本去重、产品分类总览题。

背景（线上踩过的坑）：生产库为绕开旧版 FTS 删除问题设了 DISABLE_FTS=1，
检索降级成 `LIMIT 800` 取最早插入的 800 个块 —— 7466 篇资料里只有前 800 块
（恰好是旧的演示资料 + AIA 健康系列）能被看到，用户问「保险产品有哪几类」
只答出健康类。这里锁住修复后的行为。
"""
from __future__ import annotations

from app.db import q1
from app.core.security import load_user
from app.rag.answer import (
    classification_evidence,
    is_taxonomy_query,
    product_catalog,
)
from app.rag.ingest import delete_document, ingest_document
from app.rag.search import (
    _probe_terms,
    _scan_candidates,
    dedupe,
    expansion_terms,
    is_boilerplate,
    strip_fillers,
)


def _user():
    return load_user(q1("SELECT id FROM employee WHERE account='zhouyu'")["id"])


def _training_space():
    return q1("SELECT id, tenant_id FROM knowledge_space WHERE kind='training'")


def test_strip_fillers_and_taxonomy_expansion():
    core = strip_fillers("我是保险新手，请告诉我保险产品有哪几类")
    assert core == "保险产品有哪几类"
    # 没带开场白的原样返回
    assert strip_fillers("医疗险理赔需要什么文件") == "医疗险理赔需要什么文件"
    extra = expansion_terms(core)
    assert "产品类别" in extra and "重疾" in extra and "储蓄" in extra
    assert is_taxonomy_query("我是保险新手，请告诉我保险产品有哪几类") is True
    assert is_taxonomy_query("AIA 有哪些储蓄产品") is False
    assert is_taxonomy_query("重疾险和医疗险有什么区别") is False


def test_scan_candidates_scans_beyond_budget(client):
    """没有 FTS 时候选必须来自全库，不能只扫前 budget 个块。"""
    user = _user()
    sp = _training_space()
    docs = []
    try:
        # 前 12 篇都只命中一次
        for i in range(12):
            res = ingest_document(
                tenant_id=sp["tenant_id"], space_id=sp["id"],
                title=f"召回测试早期 {i}", content=f"赞比亚潜艇保险说明第{i}号。",
                tags=["召回测试"],
            )
            docs.append(res["doc_id"])
        # 最后一篇多次命中：如果扫描只取前 N 行/前 N 个命中，它不会出现
        last = ingest_document(
            tenant_id=sp["tenant_id"], space_id=sp["id"],
            title="召回测试最后一篇",
            content="赞比亚潜艇保险 赞比亚潜艇保险 赞比亚潜艇保险 赞比亚潜艇保险 赞比亚潜艇保险 赞比亚潜艇保险",
            tags=["召回测试"],
        )
        docs.append(last["doc_id"])

        probes = _probe_terms("赞比亚潜艇保险", [])
        got = _scan_candidates(user, [sp["id"]], ["training"], probes, budget=3, batch_size=2)
        assert len(got) == 3
        assert any(r["doc_id"] == last["doc_id"] for r in got), "全库扫描应能找到最后入库的块"
        assert all(isinstance(r["text"], str) for r in got)
    finally:
        for doc_id in docs:
            delete_document(doc_id)


def test_dedupe_collapses_identical_text_across_docs():
    same = "2. 您考虑以哪类型的保险产品来迎合您上述的目标？ A 纯保险产品 B 有储蓄成份的保险产品"
    hits = [
        {"doc_id": f"doc{i}", "chunk_id": f"c{i}", "text": same}
        for i in range(5)
    ] + [
        {"doc_id": "docx", "chunk_id": "cx", "text": "产品类别 例子 意外 危疾 医疗 人寿 储蓄"},
    ]
    out = dedupe(hits)
    assert [h["chunk_id"] for h in out] == ["c0", "cx"]


def test_boilerplate_and_classification_evidence():
    boiler = "此文件只在香港及澳门使用，不应视作内容提及的任何保险产品之邀请、建议或要约。"
    assert is_boilerplate(boiler) is True
    assert is_boilerplate("产品类别 例子 意外 危疾  INVEST") is False

    hits = [
        {"doc_id": "b", "chunk_id": "cb", "title": "声明", "heading": "",
         "text": boiler + " 意外 危疾 医疗 人寿 储蓄 产品类别"},
        {"doc_id": "m", "chunk_id": "cm", "title": "产品资料库分类通告", "heading": "第 1 页",
         "text": "「产品资料库」产品分类及计划类别重整：AIA Vitality 健康程式改为 AIA 健康系列；"
                 "人寿改为定期寿险；储蓄改为终身寿险及储蓄寿险；危疾产品添至终身寿险及储蓄寿险。"},
    ]
    ev = classification_evidence(hits)
    assert [h["chunk_id"] for h in ev] == ["cm"]


def test_product_catalog_reads_series_tags_and_answer_injects_it(client, monkeypatch):
    user = _user()
    sp = _training_space()
    docs = []
    try:
        for tag in ("危疾", "醫療"):
            for i in range(2):
                res = ingest_document(
                    tenant_id=sp["tenant_id"], space_id=sp["id"],
                    title=f"目录测试 {tag} {i}",
                    content=f"目录测试资料：{tag} 产品介绍第 {i} 份。",
                    tags=[tag, "网盘导入", "年份:2020"],
                )
                docs.append(res["doc_id"])
        catalog = product_catalog(user, [sp["id"]])
        assert "危疾：2 篇" in catalog and "醫療：2 篇" in catalog
        assert "网盘导入" not in catalog and "年份:2020" not in catalog

        captured = {}

        class _Res:
            text = "资料中的说明 [1]"
            model = "mock"
            status = "ok"
            cost_cny = 0.0

        def fake_chat(task, messages, **kw):
            captured["system"] = messages[0]["content"]
            captured["user"] = messages[1]["content"]
            return _Res()

        monkeypatch.setattr("app.rag.answer.gateway.chat", fake_chat)
        from app.rag.answer import answer
        res = answer(user, "保险产品分类 医疗险理赔需要准备什么文件？", kinds=["training"])
        assert captured, "问题应进入大模型调用"
        assert "【知识库产品目录】" in captured["user"]
        assert "危疾：2 篇" in captured["user"]
        assert "知识库产品目录" in captured["system"]
        assert res["citations"]
    finally:
        for doc_id in docs:
            delete_document(doc_id)


def test_search_core_strips_question_words_and_mpf_expansion():
    """问法（有哪些/什么/怎么）只应剥离，不应把全库含「有哪些」的讲义顶上来。"""
    from app.rag.search import search_core

    assert search_core(strip_fillers("强积金有哪些")) == "强积金"
    assert search_core("强积金基金有哪些") == "强积金基金"
    assert search_core("保险产品有哪几类") == "保险产品"
    assert search_core("重疾险和医疗险有什么区别") == "重疾险和医疗险"
    assert search_core("AIA 有哪些储蓄产品") == "AIA 储蓄产品"
    assert search_core("強積金有邊啲基金") == "強積金 基金"
    # 强积金问题不套用保险产品分类扩展（否则会把医疗/人寿资料拉进来）
    extra = expansion_terms("强积金产品有哪些")
    assert "强积金" in extra and "成分基金" in extra and "mpf" in extra
    assert "险种" not in extra and "人寿" not in extra
    # 保险产品分类题仍保留险种扩展
    tax_extra = expansion_terms("保险产品有哪几类")
    assert "产品类别" in tax_extra and "重疾" in tax_extra


def test_mpf_list_query_and_evidence():
    from app.rag.answer import is_mpf_list_query, mpf_evidence

    assert is_mpf_list_query("强积金有哪些") is True
    assert is_mpf_list_query("强积金基金有哪些") is True
    assert is_mpf_list_query("MPF 有哪些計劃") is True
    assert is_mpf_list_query("强积金供款怎样计算") is False

    boiler = "此文件只在香港及澳门使用，不应视作内容提及的任何保险产品之邀请或建议或要约。"
    overview = {
        "doc_id": "d1", "chunk_id": "c1", "title": "主要计划资料文件", "heading": "第 1 页",
        "text": "受托人：友邦(信托)有限公司 友邦强积金优选计划 成分基金数目：21个 本主要计划资料文件",
    }
    fundlist = {
        "doc_id": "d2", "chunk_id": "c2", "title": "友邦强积金优选计划 成员资料册", "heading": "第 3 页",
        "text": "股票基金 • 美洲基金 • 亚欧基金 • 中港基金 • 全球基金；固定入息基金 • 亚洲债券基金 • 环球债券基金 • 强积金保守基金 • 保证组合",
    }
    noisy = {
        "doc_id": "d3", "chunk_id": "c3", "title": "MDRT 冲刺营培训", "heading": "4.客户可能会有哪些疑虑",
        "text": "解决疑虑 客户可能会有哪些疑虑 强积金 友邦强积金优选计划 成分基金数目：21个",
    }
    boiler_hit = {
        "doc_id": "d4", "chunk_id": "c4", "title": "产品册声明", "heading": "",
        "text": boiler + " 美洲基金 亚欧基金 中港基金 全球基金 亚洲债券基金 环球债券基金 强积金保守基金 保证组合 增长组合 均衡组合",
    }
    ev = mpf_evidence([noisy, boiler_hit, fundlist, overview])
    assert [h["chunk_id"] for h in ev] == ["c1", "c2"]


def test_mpf_list_answer_prepends_evidence_and_prompt(client, monkeypatch):
    from app.rag.answer import answer

    hits = [
        {
            "doc_id": "d1", "chunk_id": "c1", "space_id": "s", "space_name": "培训知识库",
            "space_kind": "training", "title": "[强积金] aia_8e5f4bea44", "heading": "第 1 页",
            "text": "友邦强积金优选计划 成分基金数目：21个 本主要计划资料文件",
            "version": 1, "freshness_at": "", "tags": "[]",
            "score": 0.9, "bm25": 0.8, "vector": 0.9, "coverage": 0.8, "expanded": False,
        },
        {
            "doc_id": "d2", "chunk_id": "c2", "space_id": "s", "space_name": "培训知识库",
            "space_kind": "training", "title": "[强积金] aia_cb539760a0", "heading": "第 3 页",
            "text": "友邦强积金优选计划：美洲基金、亚欧基金、中港基金、全球基金、亚洲债券基金、环球债券基金、强积金保守基金、保证组合、增长组合、均衡组合、核心累积基金、65岁后基金",
            "version": 1, "freshness_at": "", "tags": "[]",
            "score": 0.8, "bm25": 0.7, "vector": 0.8, "coverage": 0.7, "expanded": False,
        },
        {
            "doc_id": "d3", "chunk_id": "c3", "space_id": "s", "space_name": "培训知识库",
            "space_kind": "training", "title": "MDRT 冲刺营培训", "heading": "4.客户可能会有哪些疑虑",
            "text": "解决疑虑 客户可能会有哪些疑虑 强积金 友邦强积金优选计划 成分基金数目：21个",
            "version": 1, "freshness_at": "", "tags": "[]",
            "score": 0.95, "bm25": 0.9, "vector": 0.9, "coverage": 0.9, "expanded": False,
        },
    ]
    captured = {}

    class _Res:
        text = "强积金计划为友邦强积金优选计划，共 21 个成分基金 [1][2]。"
        model = "mock"
        status = "ok"
        cost_cny = 0.0

    def fake_retrieve(user, question, **kw):
        return list(hits)

    def fake_chat(task, messages, **kw):
        captured["system"] = messages[0]["content"]
        captured["user"] = messages[1]["content"]
        return _Res()

    monkeypatch.setattr("app.rag.answer.retrieve", fake_retrieve)
    monkeypatch.setattr("app.rag.answer.gateway.chat", fake_chat)
    res = answer(_user(), "强积金有哪些", kinds=["training"])
    assert captured, "强积金总览题应进入大模型调用"
    assert "强积金有哪些" in captured["system"]
    assert "第一部分" not in captured["system"]
    # 证据块被提到最前：第一段是计划总览，第二段是基金名单（不是噪声最多的 MDRT）
    first_ctx = captured["user"].split("[2]")[0]
    assert "成分基金数目" in first_ctx
    second_part = captured["user"].split("[2]")[1].split("[3]")[0]
    assert "美洲基金" in second_part
    assert "MDRT" not in captured["user"].split("[1]")[0]
    assert res["citations"] and res["citations"][0]["title"].endswith("aia_8e5f4bea44")


def test_citations_carry_chunk_id_and_seq_for_source_view(client, monkeypatch):
    """引用要带上块编号与段序号，前端才能点开定位到对应的原文片段。"""
    from app.rag.answer import answer

    hit = {
        "doc_id": "d7", "chunk_id": "c7", "seq": 42, "space_id": "s",
        "space_name": "培训知识库", "space_kind": "training",
        "title": "[理赔] 住院赔偿申请", "heading": "第 3 页",
        "text": "住院赔偿申请书（第一部份）与医疗收据正本。",
        "version": 1, "freshness_at": "", "tags": "[]",
        "score": 0.9, "bm25": 0.8, "vector": 0.9, "coverage": 0.8, "expanded": False,
    }

    class _Res:
        text = "需要住院赔偿申请书和医疗收据正本 [1]。"
        model = "mock"
        status = "ok"
        cost_cny = 0.0

    monkeypatch.setattr("app.rag.answer.retrieve", lambda *a, **k: [hit])
    monkeypatch.setattr("app.rag.answer.gateway.chat", lambda *a, **k: _Res())
    res = answer(_user(), "住院理赔要什么文件", kinds=["training"])
    c = res["citations"][0]
    assert c["doc_id"] == "d7"
    assert c["chunk_id"] == "c7"
    assert c["seq"] == 42


def test_mpf_focus_drops_other_product_lines_without_blocking_comparisons():
    """强积金问题只用强积金资料；跨产品对比不过滤；过滤后为空要退回。"""
    from app.rag.answer import _mpf_focus

    hits = [
        {"title": "[强积金] aia_x", "text": "友邦强积金优选计划", "tags": "[]"},
        {"title": "[投资相连计划] aia_y", "text": "產品小冊子 PTA999229.1214", "tags": "[]"},
    ]
    kept = _mpf_focus(hits, "请带出强积金的产品小册子")
    assert [h["title"] for h in kept] == ["[强积金] aia_x"]
    assert len(_mpf_focus(hits, "强积金和投资相连有什么区别")) == 2
    assert len(_mpf_focus([hits[1]], "强积金有哪些")) == 1
