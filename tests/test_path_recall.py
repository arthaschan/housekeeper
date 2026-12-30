"""文件夹路径归属识别与目录定向召回。

线上 AVPU 附加契约提问曾 Top40 命中 0：产品名被拆成 trigram 后与全库混排，
800 条 FTS 候选被「尊顯 / 尊裕 / 会议记录」等长文档占满。
文件夹路径本身已精确表达产品归属，本测试锁定「目录优先」行为。
"""
from __future__ import annotations

from app.core.security import load_user
from app.db import q1
from app.rag.ingest import delete_document, ingest_document
from app.rag.path_index import match_folders, norm_path, path_prefixes
from app.rag.search import retrieve, search_core, strip_fillers


def test_norm_path_ignores_punctuation_and_traditional():
    assert norm_path("AIA 健康系列：AIA自願醫保尊耀計劃(AVPU)(附加契約)") == \
           norm_path("[AIA_健康系列] AIA自願醫保尊耀計劃(AVPU)(附加契約)")


def test_path_prefixes_builds_hierarchy():
    title = "[AIA_健康系列] AIA自願醫保尊耀計劃(AVPU)(附加契約)__保單契約__(2024年4月) 附加契約.md"
    pres = path_prefixes(title)
    assert pres[0] == "aia健康系列aia自愿医保尊耀计划avpu附加契约"
    assert "保单契约" in pres[1]
    assert "aia自愿医保尊耀计划avpu附加契约" in pres


def test_folder_query_prioritizes_original_documents(client):
    user = load_user(q1("SELECT id FROM employee WHERE account='zhouyu'")["id"])
    sp = q1("SELECT id, tenant_id FROM knowledge_space WHERE kind='training'")
    q = "AIA健康系列:AIA自願醫保尊耀計劃(AVPU)(附加契約)"
    docs = []
    try:
        rider = ingest_document(
            tenant_id=sp["tenant_id"], space_id=sp["id"],
            title="[AIA_健康系列] AIA自願醫保尊耀計劃(AVPU)(附加契約)__保單契約__(2024年4月) 附加契約条款.md",
            content="本附加契約須附於主契約生效，保障條款以保單批註為準。",
        )
        docs.append(rider["doc_id"])
        rider2 = ingest_document(
            tenant_id=sp["tenant_id"], space_id=sp["id"],
            title="[AIA_健康系列] AIA自願醫保尊耀計劃(AVPU)(附加契約)__保單契約__(2024年4月) 自願醫保 - 人壽保單批註.md",
            content="人壽保單批註：附加契約保障生效日與主契約一致。",
        )
        docs.append(rider2["doc_id"])
        noisy = ingest_document(
            tenant_id=sp["tenant_id"], space_id=sp["id"],
            title="[产品与条款] 尊顯__產品資料冊__AIA自願醫保尊顯計劃",
            content=("自願醫保尊顯計劃 醫療 保障 附加契約 住院 手術 保障 " * 40)
                    + "AIA健康系列 AIA自願醫保尊耀計劃(AVPU)(附加契約)",
        )
        docs.append(noisy["doc_id"])
        base = ingest_document(
            tenant_id=sp["tenant_id"], space_id=sp["id"],
            title="[AIA_健康系列] AIA自願醫保尊耀計劃(AVPU)(基本計劃)__保單契約__(2024年4月) 保障表.md",
            content="基本計劃保障表：保障項目以本表所列為準。",
        )
        docs.append(base["doc_id"])

        m = match_folders(search_core(strip_fillers(q)))
        assert m is not None, "产品目录名应命中目录定向召回"
        assert "aia自愿医保尊耀计划avpu附加契约" in m.prefix
        assert rider["doc_id"] in m.doc_ids and rider2["doc_id"] in m.doc_ids
        assert noisy["doc_id"] not in m.doc_ids and base["doc_id"] not in m.doc_ids
        # 省略系列名的产品目录提问同样应命中整目录
        short = "AIA自願醫保尊耀計劃(AVPU)(附加契約)"
        m2 = match_folders(search_core(strip_fillers(short)))
        assert m2 is not None and rider["doc_id"] in m2.doc_ids and rider2["doc_id"] in m2.doc_ids
        # 省略系列名且带「基本信息」后缀同样命中整目录，且不串到基本计划
        with_info = "AIA自願醫保尊耀計劃(AVPU)(附加契約) 基本信息"
        m3 = match_folders(search_core(strip_fillers(with_info)))
        assert m3 is not None and rider["doc_id"] in m3.doc_ids and rider2["doc_id"] in m3.doc_ids
        assert base["doc_id"] not in m3.doc_ids
        # 泛泛提问不应触发目录模式
        assert match_folders("AIA 医疗险理赔需要什么文件") is None

        hits = retrieve(user, q, top_k=6)
        assert hits, "应返回该目录的原始文档"
        assert hits[0]["doc_id"] == rider["doc_id"], "目录内文档应排在长文档之前"
        assert hits[0].get("folder_hit") is True
    finally:
        for doc_id in docs:
            delete_document(doc_id)
