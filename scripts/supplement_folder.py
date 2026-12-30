"""按原始目录层级补录一批资料（脱敏 md + 路径标题 + PDF 映射清单）。

背景：F 盘 `aia/友扣稅/AIA 健康系列：AIA自願醫保尊耀計劃(AVPU)(附加契約)` 的
原始 PDF 在历史提取中被镜像正文去重，导致知识库只有 2 篇「保單契約」文档，
目录定向检索无法带出 5 类子目录的产品基本信息，PDF 原件也未关联到该目录。

本脚本只读源目录，不移动/重命名/删除任何原件；产出：
- `corpus/培训知识库/<category>/<title>.md`：脱敏正文，首行标注原始目录来源
  （保证 content_hash 与镜像文档可区分，不覆盖现有 7,466 篇文档与标题）；
- `data/<report>`：标题 ↔ md ↔ 原始 PDF 路径的完整映射，供增量入库、PDF
  精确关联与验收留档。md 文件名即 document.title（`__` 表达目录层级），
  因此 `scripts/import_corpus.py` 入库后无需再跑改名计划，`path_index.py`
  可直接解析出产品目录前缀。

用法::

    python -m scripts.supplement_folder --src "<源目录>" \
        --rel-prefix "aia/友扣稅/..." \
        --title-prefix "[AIA_健康系列]" \
        --product "AIA自願醫保尊耀計劃(AVPU)(附加契約)" \
        --category "AIA_AVPU附加契約" \
        --report data/avpu_supplement.json --dry-run
    python -m scripts.supplement_folder ... --apply --workers 4
"""
from __future__ import annotations

import argparse
import hashlib
import html.parser
import json
import re
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config  # noqa: E402
from app.modules import loader  # noqa: E402
from scripts.build_corpus_from_dir import redact_full  # noqa: E402


class _TextExtractor(html.parser.HTMLParser):
    """极简 HTML 正文提取，用于目录里的产品内容.html。"""

    _SKIP = {"script", "style"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs) -> None:
        if tag in self._SKIP:
            self._skip += 1

    def handle_endtag(self, tag) -> None:
        if tag in self._SKIP and self._skip:
            self._skip -= 1
        if tag in {"p", "div", "li", "tr", "br", "h1", "h2", "h3"}:
            self.parts.append("\n")

    def handle_data(self, data) -> None:
        if not self._skip:
            self.parts.append(data)

    def text(self) -> str:
        s = "".join(self.parts)
        s = re.sub(r"[ \t]+", " ", s)
        s = re.sub(r"\n{3,}", "\n\n", s)
        return s.strip()


def read_html(path: Path) -> str:
    p = _TextExtractor()
    p.feed(path.read_text(encoding="utf-8", errors="replace"))
    return p.text()


def mirror_md_index() -> dict[tuple[str, int], str]:
    """同名同大小镜像代表 → 已写出的 md 路径（扫描件兜底用）。"""
    manifest = config.DATA_DIR / "pdf_manifest.json"
    report = config.DATA_DIR / "aia_extract_report.json"
    if not manifest.exists() or not report.exists():
        return {}
    items = json.loads(manifest.read_text(encoding="utf-8")).get("items", [])
    rep = {x["path"]: x for x in json.loads(report.read_text(encoding="utf-8")).get("items", [])}
    out: dict[tuple[str, int], str] = {}
    for it in items:
        sig = (Path(it["rel"]).name.lower(), it["size"])
        if sig in out:
            continue
        for key, row in rep.items():
            if key.replace("\\", "/").endswith("/" + it["rel"]) and row.get("status") == "written" and row.get("out"):
                out[sig] = row["out"]
                break
    return out


def safe_title(title: str, max_bytes: int = 200) -> str:
    """限制标题 UTF-8 字节长度，避免 ext4/NTFS 的 255 字节文件名上限。"""
    if len((title + ".md").encode("utf-8")) <= max_bytes:
        return title
    suffix = "_" + hashlib.sha1(title.encode("utf-8")).hexdigest()[:8]
    budget = max_bytes - len((suffix + ".md").encode("utf-8"))
    b = title.encode("utf-8")[:budget]
    while True:
        try:
            return b.decode("utf-8") + suffix
        except UnicodeDecodeError:
            b = b[:-1]


def collect(src: Path) -> list[tuple[Path, str, str]]:
    """返回 [(路径, 相对子目录, 原文件名)]，只取至少一层子目录的 PDF / HTML。

    子目录保留完整层级（`附加契約/AIA自願醫保尊耀計劃`），不再只取第一层：
    部分产品的「附加契約」下还有二层子目录（30 个附加契约产品），若只取第一层，
    标题会丢掉真实归属、`pdf_rel` 与磁盘路径不符。
    """
    out: list[tuple[Path, str, str]] = []
    for p in sorted(src.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in {".pdf", ".html"}:
            continue
        if p.name.startswith("."):
            continue
        rel = p.relative_to(src)
        if len(rel.parts) < 2:
            continue
        out.append((p, rel.parent.as_posix(), p.name))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="按原始目录层级补录脱敏 md 与 PDF 映射")
    ap.add_argument("--src", required=True, help="原始目录（只读）")
    ap.add_argument("--rel-prefix", required=True, help="原始 PDF 在服务器上的相对目录前缀")
    ap.add_argument("--title-prefix", default="[AIA_健康系列]", help="标题系列前缀")
    ap.add_argument("--product", required=True, help="产品目录名（标题第二层）")
    ap.add_argument("--category", required=True, help="输出语料分类目录名")
    ap.add_argument("--report", required=True, help="映射报告 JSON 路径")
    ap.add_argument("--min-chars", type=int, default=120)
    ap.add_argument("--max-pages", type=int, default=60)
    ap.add_argument("--max-mb", type=float, default=20.0)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--apply", action="store_true", help="真正写盘；默认只预演")
    ap.add_argument("--dry-run", action="store_true", help="只扫描，不写盘（默认行为）")
    args = ap.parse_args()

    src = Path(args.src)
    if not src.is_dir():
        print(f"源目录不存在：{src}")
        return 1
    loader.PDF_MAX_PAGES = args.max_pages
    files = collect(src)
    print(f"[supplement] 源目录 {src}；候选 {len(files)} 个文件（PDF/HTML）")
    if not args.apply:
        print("[supplement] 预演模式，未写任何文件。加 --apply 生效。")
        return 0

    mirrors = mirror_md_index()
    outdir = config.CORPUS_DIR / "培训知识库" / args.category
    outdir.mkdir(parents=True, exist_ok=True)
    results: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(read_html if p.suffix.lower() == ".html" else loader.read_text, p): p
                for p, _, _ in files}
        for f in as_completed(futs):
            p = futs[f]
            try:
                results[str(p)] = f.result() or ""
            except Exception:  # noqa: BLE001
                results[str(p)] = ""

    docs: list[dict] = []
    skipped: list[dict] = []
    sub_counter: Counter[str] = Counter()
    for p, sub, name in files:
        stem = p.stem
        # `__` 表达目录层级：产品__第一层__第二层__文件名
        sub_title = "__".join(sub.split("/"))
        title = safe_title(f"{args.title_prefix} {args.product}__{sub_title}__{stem}")
        pdf_rel = f"{args.rel_prefix.strip('/')}/{sub}/{name}"
        txt = results.get(str(p), "")
        mirror = ""
        if len(txt.strip()) < args.min_chars and p.suffix.lower() == ".pdf":
            cand = mirrors.get((name.lower(), p.stat().st_size), "")
            if cand and (ROOT / cand).is_file():
                txt = (ROOT / cand).read_text(encoding="utf-8")
                mirror = cand
        src_rel = p.relative_to(src).as_posix()
        if len(txt.strip()) < args.min_chars:
            skipped.append({"pdf_rel": pdf_rel, "src_rel": src_rel,
                            "reason": "无文字层/未OCR", "chars": len(txt.strip())})
            continue
        clean = redact_full(txt)
        header = f"# 來源目錄：{pdf_rel}\n\n"
        body = header + clean.strip()
        md_path = outdir / f"{title}.md"
        md_path.write_text(body, encoding="utf-8")
        digest = hashlib.sha256(body.encode()).hexdigest()[:32]
        sub_counter[sub_title] += 1
        docs.append({
            "doc_id": "",
            "title": title,
            "md_rel": str(md_path.relative_to(ROOT)).replace("\\", "/"),
            "pdf_rel": pdf_rel,
            "src_rel": src_rel,
            "pdf_size": p.stat().st_size,
            "source": p.suffix.lower().lstrip("."),
            "chars": len(clean),
            "content_hash": digest,
            "mirror_md": mirror,
        })

    report = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "src": str(src),
        "rel_prefix": args.rel_prefix.strip("/"),
        "category": args.category,
        "docs": docs,
        "skipped": skipped,
        "subdirs": dict(sub_counter),
    }
    rp = Path(args.report)
    rp.parent.mkdir(parents=True, exist_ok=True)
    rp.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[supplement] 写出 {len(docs)} 篇 md；跳过 {len(skipped)} ；子目录 {report['subdirs']}")
    print(f"[supplement] 报告 {rp}")
    for x in skipped:
        print("  SKIP", x["pdf_rel"], x["reason"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
