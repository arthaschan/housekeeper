"""用「提取报告 → md 语料 → content_hash → 文档 ID」建立精确的 PDF 关联，
并输出所有未关联 PDF 的互斥分类明细，供后续处理决策。

背景：按标题模糊匹配只能关联 5,289 条，其中大量 `2025年2月.pdf` 这类泛名文件
被保守跳过；但提取报告里保存了源 PDF 到生成 md 的精确映射，而 md 内容哈希与
服务器 document.content_hash 一一对应，可无损反查。

用法::

    python -m scripts.build_exact_pdf_links --docs .workbuddy/_server_docs_full.json --apply
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config  # noqa: E402
from app.core.security import redact_pii  # noqa: E402
from scripts.build_insurance_kb import excluded, out_path  # noqa: E402
from scripts.build_pdf_links import norm_name  # noqa: E402
from scripts.ocr_scans import OCR_HIGH_RISK  # noqa: E402

AIA_REPORT = ROOT / "data/aia_extract_report.json"
KB_REPORT = ROOT / "data/kb_build_report.json"
MANIFEST = ROOT / "data/pdf_manifest.json"
LINKS = ROOT / "data/pdf_links.json"


def md_hash(text: str) -> str:
    return hashlib.sha256(redact_pii(text).encode("utf-8")).hexdigest()[:32]


def norm_rel(s: str) -> str:
    return s.replace("\\", "/").lstrip("/")


def resolve_manifest_rel(src_rel: str, by_exact: dict[str, dict],
                         by_stem_size: dict[tuple[str, int], dict]) -> str | None:
    """把提取报告里的源路径映射到去重清单里的 rel。"""
    r = norm_rel(src_rel)
    if r in by_exact:
        return r
    p = Path(r)
    key = (norm_name(p.stem), p.stat().st_size) if p.is_file() else None
    if key and key in by_stem_size:
        return by_stem_size[key]["rel"]
    # 盘掉线时 stat 可能失败：只按规范化文件名找唯一候选
    cands = [v["rel"] for k, v in by_stem_size.items() if k[0] == norm_name(p.stem)]
    return cands[0] if len(cands) == 1 else None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--docs", required=True, help="服务器文档清单 JSON（含 content_hash）")
    ap.add_argument("--manifest", default=str(MANIFEST))
    ap.add_argument("--links", default=str(LINKS))
    ap.add_argument("--out-exact", default=str(ROOT / "data/pdf_exact_links.json"))
    ap.add_argument("--out-merged", default=str(ROOT / "data/pdf_links_merged.json"))
    ap.add_argument("--out-report", default=str(ROOT / "data/pdf_unlinked_report.json"))
    ap.add_argument("--server-files", default="", help="服务器 PDF 清单（每行 '<rel> <size>'）；可选")
    ap.add_argument("--apply", action="store_true", help="写输出文件；默认只预演统计")
    args = ap.parse_args()

    docs = json.loads(Path(args.docs).read_text(encoding="utf-8"))
    h2doc = {d["content_hash"]: d for d in docs if d.get("content_hash")}
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    items = manifest["items"]
    by_exact = {x["rel"]: x for x in items}
    by_stem_size = {(norm_name(Path(x["rel"]).stem), x["size"]): x for x in items}
    size_by_rel = {x["rel"]: x["size"] for x in items}
    current_links = json.loads(Path(args.links).read_text(encoding="utf-8")) if Path(args.links).exists() else {}

    # 1) 扫描本地语料 md → content_hash → doc_id
    md_to_doc: dict[str, dict] = {}
    for p in (config.CORPUS_DIR / "培训知识库").rglob("*.md"):
        try:
            h = md_hash(p.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        doc = h2doc.get(h)
        if doc:
            md_to_doc[p.relative_to(ROOT).as_posix()] = doc
    print(f"[exact] 本地 md 命中服务器文档：{len(md_to_doc)}", flush=True)

    # 2) 从两份提取报告还原「源 PDF → md → doc_id」
    exact: dict[str, dict] = {}
    report_missing_md: Counter = Counter()
    report_missing_manifest: Counter = Counter()

    aia = json.loads(AIA_REPORT.read_text(encoding="utf-8"))
    for it in aia["items"]:
        if it.get("status") != "written":
            continue
        out = norm_rel(it.get("out") or "")
        doc = md_to_doc.get(out)
        if not doc:
            report_missing_md["aia"] += 1
            continue
        rel = resolve_manifest_rel(it["path"], by_exact, by_stem_size)
        if not rel:
            report_missing_manifest["aia"] += 1
            continue
        exact[doc["id"]] = {
            "doc_id": doc["id"], "title": doc.get("title", ""),
            "pdf_rel": rel, "md_rel": out, "source": "aia_extract_report",
            "status": "written", "size": size_by_rel.get(rel, 0),
        }

    kb = json.loads(KB_REPORT.read_text(encoding="utf-8"))
    for it in kb["items"]:
        if it.get("status") != "imported":
            continue
        rel_src = norm_rel(it["path"])
        cat = it.get("category") or "培训与会议"
        out_path_local = out_path(cat, Path(rel_src)).relative_to(ROOT).as_posix()
        doc = md_to_doc.get(out_path_local)
        if not doc:
            report_missing_md["kb"] += 1
            continue
        rel = resolve_manifest_rel("微盘资料/" + rel_src, by_exact, by_stem_size)
        if not rel:
            report_missing_manifest["kb"] += 1
            continue
        exact[doc["id"]] = {
            "doc_id": doc["id"], "title": doc.get("title", ""),
            "pdf_rel": rel, "md_rel": out_path_local, "source": "kb_build_report",
            "status": "imported", "size": size_by_rel.get(rel, 0),
        }

    print(f"[exact] 精确映射 {len(exact)} 条；"
          f"md未命中 {dict(report_missing_md)}；清单未命中 {dict(report_missing_manifest)}", flush=True)

    merged = dict(current_links)
    for doc_id, e in exact.items():
        merged[doc_id] = e["pdf_rel"]
    newly_linked = sum(1 for d, e in exact.items() if current_links.get(d) != e["pdf_rel"])
    new_pdfs = {e["pdf_rel"] for d, e in exact.items() if current_links.get(d) != e["pdf_rel"]}
    old_pdfs = set(current_links.values())
    added_unique = new_pdfs - old_pdfs
    print(f"[exact] 合并后 {len(merged)} 条关联；新增关联 {newly_linked} 条，"
          f"新增唯一 PDF {len(added_unique)} 个 / "
          f"{sum(size_by_rel.get(r, 0) for r in added_unique)/1024**3:.2f} GiB", flush=True)

    # 3) 未关联 PDF 互斥分类明细
    linked_rels = set(merged.values())
    unlinked = [x for x in items if x["rel"] not in linked_rels]
    aia_rep = {norm_rel(x["path"]): x for x in aia["items"]}
    kb_rep = {norm_rel(x["path"]): x for x in kb["items"]}

    srv_files: dict[str, int] = {}
    if args.server_files and Path(args.server_files).exists():
        for line in Path(args.server_files).read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.rsplit(" ", 1)
            if len(parts) == 2:
                try:
                    srv_files[parts[0]] = int(parts[1])
                except ValueError:
                    pass

    categories: dict[str, list[dict]] = defaultdict(list)
    for x in unlinked:
        root, sub = x["rel"].split("/", 1)
        rep = aia_rep if root == "aia" else kb_rep
        st = rep.get(sub, {}).get("status", "")
        why = excluded(Path(sub))
        if why:
            cat, reason = "1_隐私与时效规则排除", why
        elif st in ("written", "imported"):
            cat, reason = "2_已提取文字但未建立PDF关联（本次精确映射仍未命中）", f"提取状态={st}"
        elif st == "deduped":
            cat, reason = "3_文字内容重复已合并", "提取状态=deduped，内容已并入另一篇语料"
        elif st in ("no_text", "ocr_failed"):
            cat, reason = "4_纯扫描件未OCR或OCR失败", f"提取状态={st}，无文字语料"
        elif any(k.lower() in sub.lower() for k in OCR_HIGH_RISK):
            cat, reason = "5_高风险内容跳过", "命中 OCR 高风险关键词（理赔个案/医生名单/签名凭证等）"
        elif x["size"] > (20 if root == "aia" else 30) * 1024 ** 2:
            cat, reason = "6_超过提取体积上限", "超过构建时的 max_mb 限制"
        else:
            cat, reason = "7_未进入语料提取", (
                "辅助/中间目录或提取期文件不可读" if "_" in sub.split("/")[0]
                else "未在提取报告中（未在分类目录内、或提取期源盘不可读）"
            )
        categories[cat].append({
            "pdf_rel": x["rel"], "size": x["size"], "root": root,
            "reason": reason, "extract_status": st,
            "on_server": srv_files.get(x["rel"]) == x["size"] if srv_files else None,
        })

    summary = {
        c: {"count": len(v), "bytes": sum(i["size"] for i in v)}
        for c, v in sorted(categories.items())
    }
    print(f"[exact] 合并后未关联 PDF {len(unlinked)} 个：", flush=True)
    for c, s in summary.items():
        print(f"  {s['count']:5d}  {s['bytes']/1024**3:.2f} GiB  {c}", flush=True)

    if args.apply:
        Path(args.out_exact).write_text(
            json.dumps({"generated_at": datetime.now().isoformat(timespec="seconds"),
                        "count": len(exact), "items": list(exact.values())},
                       ensure_ascii=False, indent=1), encoding="utf-8")
        Path(args.out_merged).write_text(
            json.dumps(merged, ensure_ascii=False, indent=1), encoding="utf-8")
        report = {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "summary": {
                "源目录PDF总数": 32130,
                "内容去重唯一PDF": len(items),
                "原模糊匹配关联唯一PDF": len(old_pdfs),
                "精确映射新增关联": newly_linked,
                "精确映射新增唯一PDF": len(added_unique),
                "合并后关联文档": len(merged),
                "合并后关联唯一PDF": len(linked_rels),
                "最终未关联唯一PDF": len(unlinked),
            },
            "categories": {c: {"count": len(v), "bytes": sum(i["size"] for i in v),
                               "items": v} for c, v in sorted(categories.items())},
            "notes": [
                "未关联不等于知识库用不上：类别 2 是文字已入库但缺原件关联；类别 3 是重复内容；类别 4 可通过 OCR 补录。",
                "类别 1 是按隐私/时效规则刻意排除，不建议上传或入库。",
                "on_server 字段仅在提供 --server-files 时填写。",
            ],
        }
        Path(args.out_report).write_text(
            json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[exact] 已写出 {args.out_exact} / {args.out_merged} / {args.out_report}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
