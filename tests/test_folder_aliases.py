"""文件夹层级别名索引：镜像目录定向召回与同内容 PDF 回退。"""
from __future__ import annotations

import json

from app.modules import pdf_link
from app.rag import folder_alias, path_index
from app.rag.search import search_core, strip_fillers


def _fake_alias_data():
    return {
        "version": 1,
        "dirs": [
            {
                "key": "aia健康系列爱伴航保险计划2aiavoys2",
                "prefixes": ["aia健康系列爱伴航保险计划2aiavoys2", "爱伴航保险计划2aiavoys2"],
                "display": "aia/AIA 健康系列/AIA 健康系列：「愛伴航」保險計劃2 (AIAV OYS2)",
                "root": "F", "pdf_count": 510, "md5_count": 383,
                "doc_ids": ["doc_mirror_1", "doc_mirror_2"],
                "tokens": ["oys2", "爱伴航"],
            },
            {
                "key": "aia健康系列简护危疾明珠保aiavscep",
                "prefixes": ["aia健康系列简护危疾明珠保aiavscep"],
                "display": "aia/AIA 健康系列/AIA 健康系列：簡護危疾明珠保 (AIAV SCEP)",
                "root": "F", "pdf_count": 282, "md5_count": 186,
                "doc_ids": ["doc_mirror_3"],
            },
        ],
        "doc_md5": {
            "doc_mirror_1": ["aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"],
            "doc_mirror_2": ["bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"],
            "doc_mirror_3": ["cccccccccccccccccccccccccccccccc"],
        },
        "md5_pdf": {
            "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa": "aia/危疾/「愛伴航」保險計劃2 (OYS2)/產品小冊子/a.pdf",
        },
    }


def test_norm_path_consistent_with_path_index():
    s = "AIA 健康系列：「愛伴航」保險計劃2 (AIAV OYS2)"
    assert folder_alias.norm_path(s) == path_index.norm_path(s)


def test_match_alias_finds_mirror_dir(monkeypatch):
    monkeypatch.setattr(folder_alias, "load", lambda: _fake_alias_data())
    got = folder_alias.match_alias(path_index.norm_path(
        "AIA 健康系列：「愛伴航」保險計劃2 (AIAV OYS2)"))
    assert got is not None
    assert got[0] == "aia健康系列爱伴航保险计划2aiavoys2"
    assert got[1] == {"doc_mirror_1", "doc_mirror_2"}
    assert got[2] == ["oys2", "爱伴航"]
    assert folder_alias.match_alias("AIA 医疗险理赔需要什么文件") is None
    assert folder_alias.doc_md5("doc_mirror_1") == ["aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"]
    assert folder_alias.md5_pdf("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa").endswith("a.pdf")


def test_match_folders_falls_back_to_alias(monkeypatch):
    monkeypatch.setattr(path_index, "_meta_rows", lambda: [])
    monkeypatch.setattr(folder_alias, "load", lambda: _fake_alias_data())
    q = "AIA 健康系列：「愛伴航」保險計劃2 (AIAV OYS2)"
    m = path_index.match_folders(search_core(strip_fillers(q)))
    assert m is not None
    assert m.doc_ids == {"doc_mirror_1", "doc_mirror_2"}
    assert m.length >= 12
    # 泛泛提问不因别名索引而误触发目录模式
    assert path_index.match_folders("AIA 医疗险理赔需要什么文件") is None


def test_title_hierarchy_takes_precedence_over_alias(monkeypatch):
    """已有精确目录标题时，不引入别名集合里的通用条款文档。"""
    monkeypatch.setattr(path_index, "_meta_rows", lambda: [
        {"id": "doc_exact_1", "title": "[AIA_健康系列] AIA自願醫保尊耀計劃(AVPU)(附加契約)__保單契約__條款", "source_uri": ""},
        {"id": "doc_exact_2", "title": "[AIA_健康系列] AIA自願醫保尊耀計劃(AVPU)(附加契約)__助銷配套__手冊", "source_uri": ""},
    ])
    fake = _fake_alias_data()
    fake["dirs"].append({
        "key": "aia健康系列aia自愿医保尊耀计划avpu附加契约",
        "prefixes": ["aia健康系列aia自愿医保尊耀计划avpu附加契约"],
        "display": "aia/AIA 健康系列/AIA自願醫保尊耀計劃(AVPU)(附加契約)",
        "root": "F", "pdf_count": 47, "md5_count": 36,
        "doc_ids": ["doc_unrelated_generic_memo"],
    })
    monkeypatch.setattr(folder_alias, "load", lambda: fake)
    m = path_index.match_folders(search_core(strip_fillers(
        "AIA健康系列:AIA自願醫保尊耀計劃(AVPU)(附加契約)")))
    assert m is not None
    assert m.doc_ids == {"doc_exact_1", "doc_exact_2"}
    assert "doc_unrelated_generic_memo" not in m.doc_ids


def test_legacy_mirror_qualifier_does_not_hijack_folder(monkeypatch):
    """旧镜像目录标题夹带限定词（[友扣稅]）时，不能把产品目录收窄到那 1 篇旧文档。"""
    rows = [{
        "id": "doc_legacy",
        "title": "[AIA_健康系列] [友扣稅] AIA自願醫保靈活計劃(AVFR) (附加契約)__產品資料冊 _ 通告__通告",
        "source_uri": "",
    }]
    rows += [{
        "id": f"doc_new_{i}",
        "title": "[AIA_健康系列] AIA自願醫保靈活計劃(AVFR) (附加契約)__保單契約__條款",
        "source_uri": "",
    } for i in range(5)]
    monkeypatch.setattr(path_index, "_meta_rows", lambda: rows)
    m = path_index.match_folders(search_core(strip_fillers(
        "AIA自願醫保靈活計劃(AVFR)(附加契約)")))
    assert m is not None
    assert {f"doc_new_{i}" for i in range(5)} <= m.doc_ids
    assert "doc_legacy" in m.doc_ids  # 同产品的旧目录文档仍属该产品


def test_pdf_link_falls_back_to_same_md5_original(monkeypatch, tmp_path):
    rel = "aia/危疾/「愛伴航」保險計劃2 (OYS2)/產品小冊子/a.pdf"
    target = tmp_path / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"%PDF-1.4\n")
    monkeypatch.setattr(pdf_link, "pdf_root", lambda: tmp_path)
    monkeypatch.setattr(pdf_link, "link_file", lambda: tmp_path / "no_links.json")
    monkeypatch.setattr(pdf_link, "_fallback_file", lambda: tmp_path / "no_fallback.json")
    monkeypatch.setattr(folder_alias, "load", lambda: _fake_alias_data())
    idx = pdf_link.PdfIndex(ttl=0)
    idx._refresh()
    got = idx.path_for("doc_mirror_1", "某镜像目录里的文件名")
    assert got == target
