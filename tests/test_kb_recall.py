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
