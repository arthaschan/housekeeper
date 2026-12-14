"""文件取文：pdf / pptx / docx / md / txt。

不引入重型解析库：PDF 优先交给系统自带的 pdftotext（macOS 与多数 Linux 都有），
Windows 上没有它时退回纯 Python 的 pypdf；Office 文件本质是 zip + XML，
用标准库就能取出全部文字。取出的文本按页加 Markdown 标题，检索引用能直接
显示「第几页」，方便新人回看原文。
取不出文字（扫描件）时明确返回空串，让上层提示「需要 OCR」，而不是假装成功。
"""
from __future__ import annotations

import re
import shutil
import subprocess
import zipfile
from pathlib import Path

SUPPORTED = {".pdf", ".pptx", ".docx", ".md", ".txt", ".markdown"}

#: 单篇 PDF 最多取多少页：超长产品册/条款汇编防止上传接口被拖死。
#: 批量构建知识库时由 scripts/build_insurance_kb.py 按文件大小另行筛。
PDF_MAX_PAGES = 200

_XML_TEXT = re.compile(r"<a:t>(.*?)</a:t>|<w:t[^>]*>(.*?)</w:t>", re.S)
_XML_PARA = re.compile(r"</a:p>|</w:p>")


def _unescape(s: str) -> str:
    return (
        s.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
        .replace("&apos;", "'").replace("&amp;", "&")
    )


def _pdf_text(path: Path) -> str:
    exe = shutil.which("pdftotext")
    if exe:
        try:
            out = subprocess.run(
                [exe, "-enc", "UTF-8", str(path), "-"],
                capture_output=True, timeout=90, check=False,
            )
            text = out.stdout.decode("utf-8", errors="ignore")
            if text.strip():
                return text
        except Exception:  # noqa: BLE001
            pass
    return _pymupdf_text(path) or _pypdf_text(path)


def _pymupdf_text(path: Path) -> str:
    """首选 PyMuPDF：比 pypdf 快、繁体与表格文字还原更好。

    页码写成 Markdown 一级标题，入库后 split_sections 会把它放进 chunk.heading，
    引用就能显示「《资料名》 · 第 12 页」。
    """
    try:
        import pymupdf
    except ImportError:
        try:
            import fitz as pymupdf  # type: ignore[no-redef]
        except ImportError:
            return ""
    doc = None
    try:
        doc = pymupdf.open(str(path))
        parts: list[str] = []
        for i in range(min(len(doc), PDF_MAX_PAGES)):
            try:
                text = (doc[i].get_text() or "").strip()
            except Exception:  # noqa: BLE001
                text = ""
            if text:
                parts.append(f"# 第 {i + 1} 页\n{text}")
        return "\n\n".join(parts)
    except Exception:  # noqa: BLE001
        return ""
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:  # noqa: BLE001
                pass


def _pypdf_text(path: Path) -> str:
    """没装 PyMuPDF 时的纯 Python 兜底。"""
    try:
        from pypdf import PdfReader
    except ImportError:
        return ""
    try:
        reader = PdfReader(str(path))
        parts: list[str] = []
        for i, page in enumerate(reader.pages[:PDF_MAX_PAGES], 1):
            try:
                text = (page.extract_text() or "").strip()
            except Exception:  # noqa: BLE001
                text = ""
            if text:
                parts.append(f"# 第 {i} 页\n{text}")
        return "\n\n".join(parts)
    except Exception:  # noqa: BLE001
        return ""


def _office_text(path: Path) -> str:
    """pptx / docx：解 zip 取 XML 里的文字，按段落换行。"""
    try:
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.endswith(".xml") and (
                n.startswith("ppt/slides/slide") or n.startswith("word/document")
            )]
            names.sort(key=lambda n: (len(n), n))
            parts: list[str] = []
            for n in names:
                xml = z.read(n).decode("utf-8", errors="ignore")
                # 段落结束补换行，避免所有文字粘成一行
                xml = _XML_PARA.sub("\n", xml)
                pieces = [a or b for a, b in _XML_TEXT.findall(xml)]
                if pieces:
                    parts.append("\n".join(_unescape(p) for p in pieces))
            return "\n\n".join(parts)
    except Exception:  # noqa: BLE001
        return ""


def read_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return _pdf_text(path)
    if suffix in (".pptx", ".docx"):
        return _office_text(path)
    if suffix in (".md", ".txt", ".markdown"):
        for enc in ("utf-8", "utf-8-sig", "big5", "gb18030"):
            try:
                return path.read_text(encoding=enc)
            except UnicodeDecodeError:
                continue
        return path.read_text(encoding="utf-8", errors="ignore")
    return ""


def scan(folder: Path) -> list[Path]:
    if not folder.exists():
        return []
    return sorted(
        p for p in folder.rglob("*")
        if p.is_file() and p.suffix.lower() in SUPPORTED and not p.name.startswith(".")
    )
