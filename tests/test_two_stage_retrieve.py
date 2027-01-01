"""目录检索两阶段筛选与规范化等价性。

锁定三件事：
1. 逐段规范化再拼接的目录前缀与原「整条前缀规范化」完全等价（性能优化不能改语义）；
2. 阶段一短名单按文档均衡保留，长契约不会把小册子挤出精排；
3. 复用已规范化文本切词与重复 normalize + tokenize 结果一致。
"""
from __future__ import annotations

from app.rag import search as S
from app.rag.embed import tokenize, tokenize_normalized
from app.rag.path_index import norm_path, path_prefixes
from app.rag.zh import normalize_for_match


def test_path_prefixes_matches_normalize_whole_accumulation():
    titles = [
        "[AIA_健康系列] AIA自願醫保尊耀計劃(AVPU)(附加契約)__保單契約__(2024年4月) 附加契約.md",
        "[友扣稅]「愛伴航」保險計劃2 (AIAV OYS2)__附加契約__「樂無憂」住院惠益附加契約__通告.md",
        "[AIA_健康系列] AIA自願醫保靈活計劃(AVFR) (附加契約)__產品資料冊 _ 通告__保費調整.md",
    ]
    for title in titles:
        raw = title.strip()
        import re
        raw = S.re.sub(r"^\s*\[([^\]]+)\]\s*", r"\1__", raw)
        parts = [p.strip() for p in re.split(r"__+", raw) if p.strip()]
        expected = []
        acc = ""
        for p in parts[:6]:
            acc = f"{acc}__{p}" if acc else p
            n = norm_path(acc)
            if 8 <= len(n) <= 80:
                expected.append(n)
        if len(parts) >= 2:
            acc2 = ""
            for p in parts[1:6]:
                acc2 = f"{acc2}__{p}" if acc2 else p
                n = norm_path(acc2)
                if 8 <= len(n) <= 80 and n not in expected:
                    expected.append(n)
        assert path_prefixes(title) == expected


def test_tokenize_normalized_matches_tokenize():
    for text in ("AIA自願醫保尊耀計劃(AVPU)(附加契約) 保障條款", "唔係好嘅話，邊啲文件要交？", "OYS2 保費調整通告"):
        norm = normalize_for_match(text)
        assert tokenize_normalized(norm.lower()) == tokenize(text)
        assert tokenize_normalized("") == tokenize("") == []


def test_cheap_shortlist_keeps_every_document_and_caps_budget(monkeypatch):
    """合成 100 篇文档 × 10 块 = 1,000 块，预算 120：长契约不能挤掉其它文档。"""
    monkeypatch.setattr(S, "FOLDER_STAGE1_MAX", 120)
    monkeypatch.setattr(S, "FOLDER_STAGE1_PER_DOC", 3)
    docs = []
    for i in range(100):
        for seq in range(10):
            docs.append({
                "id": f"c_{i}_{seq}", "doc_id": f"d_{i}", "seq": seq,
                "title": f"[AIA_健康系列] AIA自願醫保尊耀計劃(AVPU)(附加契約)__保單契約__文件{i}.md",
                "heading": "",
                # 每篇第 0 块都命中提问词，其余块是不含产品名的长契约套话
                "text": ("AIA自願醫保尊耀計劃 AVPU 附加契約" if seq == 0 else "一般資料 索引頁 注意事項 " * 20),
            })
    hits = S._cheap_shortlist(docs, tokenize("AIA自願醫保尊耀計劃(AVPU)(附加契約)"))
    assert len(hits) == 120
    assert len({h["doc_id"] for h in hits}) >= 40, "短名单应覆盖尽量多的原始文档"
    # 命中最高的块（seq=0）应被每篇优先保留
    picked_zero = sum(1 for h in hits if h["seq"] == 0)
    assert picked_zero >= 40
