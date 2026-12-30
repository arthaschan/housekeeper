"""批量按原始目录层级补录多个产品目录（复用 supplement_folder.py）。

用法::

    python -m scripts.supplement_batch --plan data/supplement_plan.json \
        --out data/supplement_batch.json --workers 4

计划文件为 JSON 列表，每项：
    {"src": "F:/.../<产品目录>", "rel_prefix": "aia/<大类>/<产品目录>",
     "title_prefix": "[AIA_健康系列]", "product": "<产品名>",
     "category": "AIA_目录补录"}

所有条目必须共用同一个 category，便于 sync_supplement.py 一次性增量入库。
每条 doc / skipped 会写入 src_abs 指向真实源 PDF，供多源批量上传。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    ap = argparse.ArgumentParser(description="批量补录多个目录的脱敏语料与 PDF 映射")
    ap.add_argument("--plan", required=True, help="补录计划 JSON")
    ap.add_argument("--out", default="data/supplement_batch.json")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--min-chars", type=int, default=120)
    ap.add_argument("--max-pages", type=int, default=60)
    ap.add_argument("--max-mb", type=float, default=20.0)
    args = ap.parse_args()

    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    if isinstance(plan, dict):
        plan = plan["items"]
    categories = {x["category"] for x in plan}
    if len(categories) != 1:
        raise ValueError("批量补录要求所有条目使用同一个 category")

    docs: list[dict] = []
    skipped: list[dict] = []
    for i, item in enumerate(plan, 1):
        sub_report = ROOT / "data" / f"_supplement_item_{i}.json"
        cmd = [
            sys.executable, "-m", "scripts.supplement_folder",
            "--src", str(item["src"]),
            "--rel-prefix", item["rel_prefix"],
            "--title-prefix", item.get("title_prefix", "[AIA_健康系列]"),
            "--product", item["product"],
            "--category", item["category"],
            "--report", str(sub_report),
            "--min-chars", str(args.min_chars),
            "--max-pages", str(args.max_pages),
            "--max-mb", str(args.max_mb),
            "--workers", str(args.workers),
            "--apply",
        ]
        print(f"[batch] {i}/{len(plan)} {item['product'][:70]}", flush=True)
        subprocess.run(cmd, cwd=str(ROOT), check=True)
        rep = json.loads(sub_report.read_text(encoding="utf-8"))
        src = Path(rep["src"])
        for d in rep["docs"]:
            d["src_abs"] = str(src / d["src_rel"])
        for x in rep.get("skipped", []):
            x["src_abs"] = str(src / x["src_rel"])
        docs.extend(rep["docs"])
        skipped.extend(rep.get("skipped", []))
        print(f"[batch]   docs={len(rep['docs'])} skipped={len(rep.get('skipped', []))}", flush=True)

    merged = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "src": plan[0]["src"],
        "rel_prefix": plan[0]["rel_prefix"],
        "category": plan[0]["category"],
        "batch_size": len(plan),
        "docs": docs,
        "skipped": skipped,
    }
    out = Path(args.out)
    if not out.is_absolute():
        out = ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[batch] 合计 docs={len(docs)} skipped={len(skipped)} → {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
