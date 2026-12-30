"""对补录批次中无文字层的扫描件做 OCR，补建独立文档与 PDF 关联。

背景：Top8 产品目录补录时，334 个纯扫描件因无文字层被跳过；原件已上传到
服务器 `corpus/原始PDF/<pdf_rel>`，但没有文档条目、也没有写进 `pdf_links.json`。
本脚本在服务器上直接读已上传原件，用 RapidOCR 识别并写脱敏 md（沿用
`supplement_folder.py` 的标题层级与「來源目錄」首行，保证 content_hash 独立），
再增量入库、回填 doc_id、合并 pdf_links、刷新 PDF 索引。无需再传 PDF。

隐私边界：复用 `scripts.ocr_scans.risk_of()`（隐私/高风险排除）与
`ocr_specific_redact()`（TO/FROM/COPY、Mr./Ms.、中文署名脱敏）。

用法（服务器，RapidOCR 仅服务器已安装）：:

    .venv/bin/python -m scripts.ocr_supplement_scans \
        --report data/_supplement_batch.json --workers 4 --apply --sync
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.ocr_scans import ocr_pdf, ocr_specific_redact, risk_of  # noqa: E402
from scripts.supplement_folder import safe_title  # noqa: E402


def title_head_by_dir(docs: list[dict]) -> dict[str, str]:
    """按 PDF 所在目录取同批已补录文档的产品标题头（`[系列] 产品名`）。"""
    out: dict[str, str] = {}
    for d in docs:
        key = d["pdf_rel"].rsplit("/", 1)[0]
        head = d["title"].split("__")[0]
        if key not in out or len(head) > len(out[key]):
            out[key] = head
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="扫描件 OCR 补录并关联已上传原件")
    ap.add_argument("--report", default="data/_supplement_batch.json", help="补录批次报告")
    ap.add_argument("--out", default="data/_ocr_supplement.json", help="OCR 结果报告")
    ap.add_argument("--base", default="/opt/housekeeper", help="服务器部署根目录")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--min-chars", type=int, default=60)
    ap.add_argument("--max-pages", type=int, default=60)
    ap.add_argument("--dpi-scale", type=float, default=2.0)
    ap.add_argument("--ocr-config", default="", help="RapidOCR 自定义 config.yaml（如限制 ONNX 线程数）")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--apply", action="store_true", help="真正写盘/入库；默认只预演")
    ap.add_argument("--sync", action="store_true", help="OCR 后增量入库、合并 pdf_links、刷新索引")
    args = ap.parse_args()

    base = Path(args.base)
    rp = Path(args.report)
    if not rp.is_absolute():
        rp = base / rp
    rep = json.loads(rp.read_text(encoding="utf-8"))
    cat = rep["category"]
    heads = title_head_by_dir(rep["docs"])
    pdf_root = base / "corpus" / "原始PDF"
    outdir = base / "corpus" / "培训知识库" / cat

    stats: Counter[str] = Counter()
    todos: list[dict] = []
    for x in rep.get("skipped", []):
        pdf_rel = x["pdf_rel"]
        if not pdf_rel.lower().endswith(".pdf"):
            stats["非PDF跳过"] += 1
            continue
        risk = risk_of(Path(pdf_rel))
        if risk != "ok":
            stats["隐私/高风险排除"] += 1
            continue
        pdf = pdf_root / pdf_rel
        if not pdf.is_file():
            stats["服务器原件缺失"] += 1
            continue
        dir_key = pdf_rel.rsplit("/", 1)[0]
        head = heads.get(dir_key, "")
        if not head:
            stats["无对应产品标题"] += 1
            continue
        sub_title = "__".join(Path(x["src_rel"]).parent.as_posix().split("/"))
        title = safe_title(f"{head}__{sub_title}__{Path(pdf_rel).stem}")
        item = dict(x)
        item.update({"_pdf": str(pdf), "title": title, "md_path": str(outdir / f"{title}.md")})
        todos.append(item)
        stats["待OCR"] += 1
    if args.limit:
        todos = todos[: args.limit]
    print(f"[ocr] 待处理 {len(todos)}；统计 {dict(stats)}", flush=True)
    if not args.apply:
        for x in todos[:10]:
            print("  ", x["title"][:110])
        return 0

    outdir.mkdir(parents=True, exist_ok=True)
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        print("[ocr] 未安装 rapidocr-onnxruntime")
        return 1

    # RapidOCR 内部有状态：每线程一个实例，不跨线程共享
    ocrs: dict[int, object] = {}
    def get_ocr():
        tid = threading.get_ident()
        if tid not in ocrs:
            ocrs[tid] = RapidOCR(config_path=args.ocr_config or None)
        return ocrs[tid]

    docs: list[dict] = []
    failed: list[dict] = []
    t0 = time.time()
    batch_size = max(args.workers * 3, 6)
    for start in range(0, len(todos), batch_size):
        batch = todos[start : start + batch_size]
        results: dict[str, tuple[str, int]] = {}
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {}
            for x in batch:
                def job(item=x):
                    txt, npages = ocr_pdf(Path(item["_pdf"]), get_ocr(),
                                          max_pages=args.max_pages,
                                          dpi_scale=args.dpi_scale, enough=40)
                    return ocr_specific_redact(txt), npages
                futs[pool.submit(job)] = x["pdf_rel"]
            for f in as_completed(futs):
                key = futs[f]
                try:
                    results[key] = f.result()
                except Exception as e:  # noqa: BLE001
                    print(f"[ocr] 失败 {key[-60:]}: {str(e)[:120]}", flush=True)
                    results[key] = ("", 0)
        for x in batch:
            txt, npages = results.get(x["pdf_rel"], ("", 0))
            if len(txt.strip()) < args.min_chars:
                failed.append({"pdf_rel": x["pdf_rel"], "title": x["title"],
                               "chars": len(txt.strip()), "ocr_pages": npages})
                continue
            body = f"# 來源目錄：{x['pdf_rel']}\n\n{txt.strip()}"
            Path(x["md_path"]).write_text(body, encoding="utf-8")
            docs.append({
                "doc_id": "",
                "title": x["title"],
                "md_rel": f"corpus/培训知识库/{cat}/{x['title']}.md",
                "pdf_rel": x["pdf_rel"],
                "src_rel": x["src_rel"],
                "chars": len(txt.strip()),
                "ocr_pages": npages,
            })
        print(f"[ocr] {min(start + batch_size, len(todos))}/{len(todos)} | "
              f"成文 {len(docs)} | 失败 {len(failed)} | {time.time()-t0:.0f}s", flush=True)

    out = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "category": cat,
        "stats": dict(stats),
        "docs": docs,
        "failed": failed,
    }
    op = Path(args.out)
    if not op.is_absolute():
        op = base / op
    op.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[ocr] 写出 {len(docs)} 篇 md，失败 {len(failed)} → {op}", flush=True)

    if args.sync and docs:
        print("[ocr] 服务器增量入库…", flush=True)
        subprocess.run([sys.executable, "-m", "scripts.import_corpus",
                        "--kind", "training", "--dir", f"corpus/培训知识库/{cat}"],
                       cwd=str(base), check=True)
        db = sqlite3.connect(base / "data" / "workstation.db")
        by_title = {t: i for i, t in db.execute("SELECT id, title FROM document")}
        db.close()
        for d in docs:
            d["doc_id"] = by_title.get(d["title"], "")
        op.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[ocr] 文档 ID 匹配 {sum(1 for d in docs if d['doc_id'])}/{len(docs)}", flush=True)

        lp = base / "data" / "pdf_links.json"
        links = json.loads(lp.read_text(encoding="utf-8"))
        before = len(links)
        for d in docs:
            if d["doc_id"]:
                links[d["doc_id"]] = d["pdf_rel"]
        if len(links) != before:
            bak = lp.with_suffix(".json.pre_ocr")
            if not bak.exists():
                bak.write_bytes(lp.read_bytes())
            lp.write_text(json.dumps(links, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[ocr] pdf_links.json {before} → {len(links)} 条", flush=True)

        print("[ocr] 刷新服务器 PDF 索引…", flush=True)
        subprocess.run([sys.executable, "-m", "scripts.warm_pdf_index"],
                       cwd=str(base), check=True)
        op.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
