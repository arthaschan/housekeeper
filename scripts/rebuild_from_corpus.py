"""从脱敏后的 md 语料重建培训知识库（数据库丢失 / 迁移服务器时用）。

场景：代码进 Git，客户语料（corpus/）与数据库（data/）分开传。
在新机器拿到 corpus 后跑本脚本，即可从 md 重建出可检索的文档与 FTS 索引，
不需要原始网盘、不需要 OCR、不需要重新脱敏（md 已是脱敏纯文本）。

与 scripts/import_corpus.py 的区别：那个脚本是「原样导入一批文件」；
本脚本是「按培训库口径重建」——还原分类标题、写入「网盘导入」标记、
按文件名里的年份/Memo 编号补历史资料标记，且重复执行不会重复入库。

用法：
    python -m scripts.rebuild_from_corpus            # 预演：只扫描，不写库
    python -m scripts.rebuild_from_corpus --apply    # 真正重建（幂等，可重复跑）
    python -m scripts.rebuild_from_corpus --dir /path/to/培训知识库 --apply

产物：data/workstation.db 中 training 空间的文档 + FTS 索引。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config  # noqa: E402
from app.db import (  # noqa: E402
    init_db, is_seeded, q1, rebuild_fts, scalar, update,
)
from app.modules.kb import space_by_kind  # noqa: E402
from app.modules.loader import read_text  # noqa: E402
from app.rag.ingest import ingest_document  # noqa: E402
from app.seed import TENANT_ID, seed_all  # noqa: E402
from scripts.mark_historical_docs import HISTORICAL_BEFORE, infer_year  # noqa: E402


def rebuild(corpus_dir: Path, *, apply: bool, before: int) -> dict:
    """遍历语料目录，按分类与年份规范化入库。返回统计。"""
    files = sorted(corpus_dir.rglob("*.md")) if corpus_dir.is_dir() else []
    stats: Counter = Counter()
    samples: list[str] = []

    if not apply:
        for p in files:
            year = infer_year(p.stem, "")
            stats["历史资料" if (year and year < before) else "现行资料"] += 1
            if len(samples) < 5:
                suffix = f" 年份:{year}" if year else ""
                samples.append(f"[{p.parent.name}] {p.stem[:60]}{suffix}")
        return {"files": len(files), "stats": dict(stats), "samples": samples}

    init_db()
    if not is_seeded():
        print("[rebuild] 数据库未初始化，先写入种子数据…")
        seed_all()
    space = space_by_kind(TENANT_ID, "training")
    if not space:
        raise RuntimeError("培训知识库空间不存在（种子数据不完整）")

    for p in files:
        cat = p.parent.name or "培训与会议"
        text = read_text(p)
        if not text.strip():
            stats["空文件跳过"] += 1
            continue
        year = infer_year(p.stem, "")
        historical = bool(year and year < before)
        tags = ["新手", cat, "网盘导入"]
        freshness = None
        if historical:
            tags += ["历史资料", f"年份:{year}"]
            freshness = f"{year}-01-01T00:00:00+08:00"
        title = f"[{cat}] {p.stem}"[:120]
        res = ingest_document(
            tenant_id=TENANT_ID,
            space_id=space["id"],
            title=title,
            content=text,
            source_type="md",
            source_uri=str(p),
            tags=tags,
            uploaded_by="kb-rebuild",
            freshness_at=freshness,
        )
        if res["deduped"]:
            # seed 或上一轮已按旧口径导入：只修正元数据，不重复建块。
            # 这样本脚本对「空库重建」与「修已有库」两种场景都成立。
            update("document", {"id": res["doc_id"]}, {
                "title": title,
                "tags": json.dumps(tags, ensure_ascii=False),
                "uploaded_by": "kb-rebuild",
                **({"freshness_at": freshness} if historical else {}),
            })
            stats["规范化"] += 1
        else:
            stats["新入库"] += 1
            stats["检索块"] += res["chunks"]

    stats["FTS索引"] = rebuild_fts()
    stats["语料文件"] = len(files)
    stats["培训文档总数"] = scalar(
        "SELECT COUNT(*) FROM document WHERE space_id = ?", (space["id"],), default=0
    )
    return {"files": len(files), "stats": dict(stats), "samples": []}


def main() -> int:
    ap = argparse.ArgumentParser(description="从脱敏 md 重建培训知识库（幂等）")
    ap.add_argument("--dir", default=str(config.CORPUS_DIR / "培训知识库"),
                    help="语料目录（默认 corpus/培训知识库）")
    ap.add_argument("--before", type=int, default=HISTORICAL_BEFORE,
                    help=f"年份小于该值视为历史资料（默认 {HISTORICAL_BEFORE}）")
    ap.add_argument("--apply", action="store_true", help="真正写库；默认只预演")
    args = ap.parse_args()

    corpus_dir = Path(args.dir).expanduser()
    print(f"[rebuild] 语料目录：{corpus_dir}")
    out = rebuild(corpus_dir, apply=args.apply, before=args.before)
    if not args.apply:
        print(f"[rebuild] 预演：{out['files']} 篇 md（{out['stats']}）")
        for s in out["samples"]:
            print("  ", s)
        print("[rebuild] 未写库。加 --apply 生效。")
        return 0
    print(f"[rebuild] 完成：{out['stats']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
