"""培训知识库导入：管理员权限、200MB 上限、压缩包（zip / tar.gz / gz / 嵌套 / 路径安全）。"""
from __future__ import annotations

import gzip
import io
import tarfile
import zipfile

from app.modules import kb as kb_mod


def _upload(client, headers, name: str, raw: bytes):
    return client.post(
        "/api/kb/upload", headers=headers, data={"tags": "培训", "kind": "training"},
        files={"file": (name, raw, "application/octet-stream")},
    )


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


def test_only_managers_can_upload(client, h_advisor, h_secretary, h_shenyan):
    raw = "# 测试\n不被允许的上传内容".encode()
    for h in (h_advisor, h_secretary, h_shenyan):
        r = _upload(client, h, "越权上传.md", raw)
        assert r.status_code == 403, r.text
    r = client.post("/api/kb/text", headers=h_advisor, json={"title": "x", "text": "越权文本"})
    assert r.status_code == 403


def test_admin_uploads_plain_text_file(client, h_admin, h_shenyan):
    raw = "# 第一课\n\n导入接口验证：冷静期是保单交付后的一段时间。\n".encode("utf-8")
    r = _upload(client, h_admin, "权限验证资料.md", raw)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["doc_id"] and body["chunks"] >= 1
    # 总经理（gm 带 kb.manage）也能看到新入库的文档
    docs = client.get("/api/kb/docs", headers=h_shenyan).json()["docs"]
    assert any(d["title"] == "权限验证资料" for d in docs)


def test_upload_rejects_unsupported_extension(client, h_admin):
    r = _upload(client, h_admin, "木马.exe", b"MZ\x90\x00")
    assert r.status_code == 400
    assert "不支持" in r.json()["detail"]


def test_upload_rejects_over_200mb(client, h_admin, monkeypatch):
    monkeypatch.setattr(kb_mod, "MAX_UPLOAD_BYTES", 1024)
    r = _upload(client, h_admin, "超限.txt", b"a" * 4096)
    assert r.status_code == 400
    assert "200MB" in r.json()["detail"]


def test_zip_archive_imports_supported_files_and_skips_others(client, h_admin, h_shenyan):
    inner_md = "# 新人第一课\n\n压缩包导入话术甲：保单冷静期二十一天，期间可无条件取消。\n"
    inner_txt = "压缩包导入话术乙：住院索赔需收据正本、诊断证明与出院小结。\n"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("课程/新人第一课.md", inner_md)
        z.writestr("notes/理赔流程.txt", inner_txt)
        z.writestr("图片/海报.png", b"\x89PNG\r\n\x1a\n")
        z.writestr("__MACOSX/._新人第一课.md", b"junk")
        z.writestr(".hidden.md", b"hidden")
        # 路径穿越：必须被拒绝且不能写到解压目录之外
        z.writestr("../escape.md", "# 逃逸\n不应落盘")
    r = _upload(client, h_admin, "新人资料包.zip", buf.getvalue())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["archive"] is True
    assert body["totals"]["extracted"] == 2
    assert body["totals"]["ingested"] == 2
    titles = {d["title"] for d in body["documents"]}
    assert titles == {"新人第一课", "理赔流程"}
    sources = {d["source_name"] for d in body["documents"]}
    assert "课程/新人第一课.md" in sources and "notes/理赔流程.txt" in sources
    skipped_names = {s["name"] for s in body["skipped"]}
    assert "图片/海报.png" in skipped_names
    assert any("escape.md" in s["name"] for s in body["skipped"])
    assert not (kb_mod.upload_dir() / "escape.md").exists()
    assert not (kb_mod.upload_dir().parent / "escape.md").exists()
    # 入库内容可被检索到
    docs = client.get("/api/kb/docs", headers=h_shenyan).json()["docs"]
    assert {"新人第一课", "理赔流程"} <= {d["title"] for d in docs}


def test_nested_archive_inside_zip_is_expanded(client, h_admin):
    inner = {"深层资料.md": "# 深层\n\n嵌套压缩包里的内容也能入库。\n".encode("utf-8")}
    tb = io.BytesIO()
    with tarfile.open(fileobj=tb, mode="w:gz") as t:
        for name, data in inner.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    outer = _zip_bytes({"外层说明.txt": "外层文件\n".encode("utf-8"), "子目录/打包.tar.gz": tb.getvalue()})
    r = _upload(client, h_admin, "嵌套测试包.zip", outer)
    assert r.status_code == 200, r.text
    body = r.json()
    titles = {d["title"] for d in body["documents"]}
    assert titles == {"外层说明", "深层资料"}


def test_gz_single_file_via_libarchive(client, h_admin):
    raw = gzip.compress("# 单文件压缩\n\n.gz 里的 Markdown 也能读出入库。\n".encode("utf-8"))
    r = _upload(client, h_admin, "单文件压缩.md.gz", raw)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["archive"] is True
    assert body["totals"]["ingested"] == 1


def test_corrupt_archive_returns_400(client, h_admin):
    r = _upload(client, h_admin, "坏包.zip", b"not a real zip file")
    assert r.status_code == 400
    assert "压缩包" in r.json()["detail"]


def test_imported_doc_can_be_archived(client, h_admin, h_shenyan):
    """移除文档不再因 FTS 删除触发器报 500。"""
    raw = "# 可移除\n\n这段话用于验证移除文档后列表与全文索引都正常。\n".encode("utf-8")
    r = _upload(client, h_admin, "待移除验证.md", raw)
    assert r.status_code == 200, r.text
    doc_id = r.json()["doc_id"]
    d = client.delete(f"/api/kb/docs/{doc_id}", headers=h_admin)
    assert d.status_code == 200, d.text
    docs = client.get("/api/kb/docs", headers=h_shenyan).json()["docs"]
    assert all(x["id"] != doc_id for x in docs)
