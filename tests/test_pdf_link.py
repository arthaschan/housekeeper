"""知识库原文 PDF：关联索引、列表标注与鉴权打开。"""
from __future__ import annotations

import json

from app import config
from app.modules.pdf_link import norm_name


def test_open_linked_original_pdf_and_list_marker(client, h_admin, h_advisor):
    docs = client.get("/api/kb/docs", headers=h_admin).json()["docs"]
    assert docs
    doc = docs[0]
    rel = "微盘资料/培训/样例原件.pdf"
    pdf = config.CORPUS_DIR / "原始PDF" / rel
    pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf.write_bytes(b"%PDF-1.4\n% test fixture\n%%EOF\n")
    (config.DATA_DIR / "pdf_links.json").write_text(
        json.dumps({doc["id"]: rel}, ensure_ascii=False), encoding="utf-8"
    )

    # 列表标注 has_pdf；详情也带 pdf_available
    listed = client.get("/api/kb/docs", headers=h_advisor).json()["docs"]
    assert next(d for d in listed if d["id"] == doc["id"])["has_pdf"] is True
    detail = client.get(f"/api/kb/docs/{doc['id']}", headers=h_advisor).json()
    assert detail["pdf_available"] is True

    # 登录用户可直接打开 PDF（inline）
    r = client.get(f"/api/kb/docs/{doc['id']}/pdf", headers=h_advisor)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/pdf")
    assert r.content.startswith(b"%PDF-1.4")
    assert "inline" in r.headers.get("content-disposition", "")

    # 下载模式
    r2 = client.get(f"/api/kb/docs/{doc['id']}/pdf?download=1", headers=h_advisor)
    assert r2.status_code == 200
    assert "attachment" in r2.headers.get("content-disposition", "")

    # 未登录不能打开
    assert client.get(f"/api/kb/docs/{doc['id']}/pdf").status_code in (401, 403)

    # 未关联 PDF 的文档返回 404
    other = next(d for d in docs if d["id"] != doc["id"])
    assert client.get(f"/api/kb/docs/{other['id']}/pdf", headers=h_advisor).status_code == 404


def test_norm_name_strips_hash_and_converts_traditional():
    assert norm_name("至尊明珠醫療計劃5 (CEOP5)_cd6b45") == norm_name("至尊明珠医疗计划5(CEOP5)")
    assert norm_name("2023年7月 (繁體中文)(香港)") == "2023年7月繁体中文香港"


# ---------------------------------------------------------------------------
# 并发安全：线上 2026-12-23 出现过 PdfIndex 遍历 _by_name 时被另一线程 _refresh()
# clear() 触发 "dictionary changed size during iteration"，导致 /api/kb/docs 500。
# ---------------------------------------------------------------------------
def test_pdf_index_is_safe_under_concurrent_refresh():
    from concurrent.futures import ThreadPoolExecutor

    from app.modules import pdf_link

    root = pdf_link.pdf_root()
    # 造一批名字相近的 PDF，让 path_for 走到「遍历 _by_name.items()」的回退分支
    for i in range(40):
        d = root / "并发测试" / f"dir{i % 3}"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"测试产品资料汇编第{i}册.pdf").write_bytes(b"%PDF-1.4\n")

    idx = pdf_link.PdfIndex()
    idx._refresh()

    def worker(n: int) -> None:
        for _ in range(15):
            idx._refresh()
            idx.path_for(f"doc_{n}", "[系列]__测试产品资料汇编第%02d册" % (n % 40))

    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(worker, i) for i in range(8)]
        for f in futs:
            f.result()  # 有并发竞态时会抛 RuntimeError

    # 共享单例上的批量标注也要在多线程下稳定
    rows = [{"id": f"d{i}", "title": f"[系列]__测试产品资料汇编第{i:02d}册"} for i in range(20)]

    def deco(_: int) -> None:
        for _ in range(5):
            batch = [dict(r) for r in rows]
            pdf_link.decorate(batch)
            assert all("has_pdf" in r for r in batch)

    with ThreadPoolExecutor(max_workers=6) as pool:
        for f in [pool.submit(deco, i) for i in range(6)]:
            f.result()


# ---------------------------------------------------------------------------
# 性能：列表只查缓存、不逐篇做模糊匹配；点开时才回退查找并持久缓存。
# ---------------------------------------------------------------------------
def test_fallback_match_is_lazy_cached_and_persisted():
    from app.modules import pdf_link

    root = pdf_link.pdf_root()
    d = root / "懒查找测试"
    d.mkdir(parents=True, exist_ok=True)
    (d / "某产品说明文件ABC.pdf").write_bytes(b"%PDF-1.4\n")
    title = "[系列]__目录A__某产品说明文件ABC_ab12cd"

    idx = pdf_link.PdfIndex()
    rows = [{"id": "doc_lazy_hit", "title": title}]
    idx.decorate(rows)
    assert rows[0]["has_pdf"] is None, "列表批量标注不该做模糊匹配（未查过为 None）"

    # 点开时才按标题回退查找，并写入磁盘缓存
    p = idx.path_for("doc_lazy_hit", title)
    assert p is not None and p.name == "某产品说明文件ABC.pdf"
    idx.save_fallback()
    cache = json.loads((config.DATA_DIR / "pdf_fallback.json").read_text(encoding="utf-8"))
    assert cache["doc_lazy_hit"].endswith("某产品说明文件ABC.pdf")

    # 新实例（模拟重启）读到磁盘缓存：列表直接为 True，无需再匹配
    idx2 = pdf_link.PdfIndex()
    rows2 = [{"id": "doc_lazy_hit", "title": title}]
    idx2.decorate(rows2)
    assert rows2[0]["has_pdf"] is True

    # 查过但没找到：缓存空串，列表为 False
    miss_title = "[系列]__根本不存在_abcdef"
    rows3 = [{"id": "doc_lazy_miss", "title": miss_title}]
    idx2.decorate(rows3)
    assert rows3[0]["has_pdf"] is None
    assert idx2.path_for("doc_lazy_miss", miss_title) is None
    idx2.save_fallback()
    rows4 = [{"id": "doc_lazy_miss", "title": miss_title}]
    idx2.decorate(rows4)
    assert rows4[0]["has_pdf"] is False


def test_pdf_index_reuses_snapshot_within_ttl():
    from app.modules import pdf_link

    idx = pdf_link.PdfIndex(ttl=60)
    rows = [{"id": "doc_ttl", "title": ""}]
    idx.decorate(rows)
    snap0 = idx._snap
    assert snap0 is not None
    idx.decorate([{"id": "doc_ttl", "title": ""}])
    assert idx._snap is snap0, "TTL 内应复用目录快照，不重复全目录扫描"


# ---------------------------------------------------------------------------
# 性能：列表只查缓存、不逐篇做模糊匹配；点开时才回退查找并持久缓存。
# ---------------------------------------------------------------------------
def test_fallback_match_is_lazy_cached_and_persisted():
    from app.modules import pdf_link

    root = pdf_link.pdf_root()
    d = root / "懒查找测试"
    d.mkdir(parents=True, exist_ok=True)
    (d / "某产品说明文件ABC.pdf").write_bytes(b"%PDF-1.4\n")
    title = "[系列]__目录A__某产品说明文件ABC_ab12cd"

    idx = pdf_link.PdfIndex()
    rows = [{"id": "doc_lazy_hit", "title": title}]
    idx.decorate(rows)
    assert rows[0]["has_pdf"] is None, "列表批量标注不该做模糊匹配（未查过为 None）"

    # 点开时才按标题回退查找，并写入磁盘缓存
    p = idx.path_for("doc_lazy_hit", title)
    assert p is not None and p.name == "某产品说明文件ABC.pdf"
    idx.save_fallback()
    cache = json.loads((config.DATA_DIR / "pdf_fallback.json").read_text(encoding="utf-8"))
    assert cache["doc_lazy_hit"].endswith("某产品说明文件ABC.pdf")

    # 新实例（模拟重启）读到磁盘缓存：列表直接为 True，无需再匹配
    idx2 = pdf_link.PdfIndex()
    rows2 = [{"id": "doc_lazy_hit", "title": title}]
    idx2.decorate(rows2)
    assert rows2[0]["has_pdf"] is True

    # 查过但没找到：缓存空串，列表为 False
    miss_title = "[系列]__根本不存在_abcdef"
    rows3 = [{"id": "doc_lazy_miss", "title": miss_title}]
    idx2.decorate(rows3)
    assert rows3[0]["has_pdf"] is None
    assert idx2.path_for("doc_lazy_miss", miss_title) is None
    idx2.save_fallback()
    rows4 = [{"id": "doc_lazy_miss", "title": miss_title}]
    idx2.decorate(rows4)
    assert rows4[0]["has_pdf"] is False


def test_pdf_index_reuses_snapshot_within_ttl():
    from app.modules import pdf_link

    idx = pdf_link.PdfIndex(ttl=60)
    rows = [{"id": "doc_ttl", "title": ""}]
    idx.decorate(rows)
    snap0 = idx._snap
    assert snap0 is not None
    idx.decorate([{"id": "doc_ttl", "title": ""}])
    assert idx._snap is snap0, "TTL 内应复用目录快照，不重复全目录扫描"
