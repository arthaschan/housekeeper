"""给网盘导入的历史资料打可追溯标记，避免新人把旧费率/旧优惠当现行口径。

只改 document.tags 与 document.freshness_at，不动 chunk、不改语料、不删文档：
- tags 追加「历史资料」「年份:20XX」
- freshness_at 改为该年份的 1 月 1 日（原来一律是导入时间，看不出资料新旧）

年份推断优先级：AIA Memo 编号（A200951 → 2020）> 文件名里出现的最大年份。
只看 document.title（构建脚本写入的是原始文件名），不看 source_uri：派生语料的
文件名里拼了原目录层级，拿整条路径猜年份会把「测验题模板」这类无年份文件
按上级目录的 2020 误标成历史资料。
只有能推断出年份、且年份 ≤ HISTORICAL_BEFORE 的网盘导入文档才标记，避免误伤
仍在使用的产品册与流程指引。重复执行是幂等的。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.db import q, update  # noqa: E402

#: 当前 2026 年，2024 年及以前的推广/公告类资料视为历史资料
HISTORICAL_BEFORE = 2025
#: 允许年份后紧跟数字，才能识别 20200721小组会 / 20240820 JP区会 这类紧凑日期；
#: Memo 编号（A200951）优先匹配，不会把编号里的 "2009" 误当年份。
_YEAR = re.compile(r"(?<!\d)(20(?:1\d|2\d))")
_MEMO = re.compile(r"(?<![A-Z0-9])A(\d{2})\d{4}(?!\d)", re.I)
_IMPORTED = "网盘导入"


def infer_year(title: str, source_uri: str) -> int | None:
    text = f"{title} {source_uri}"
    m = _MEMO.search(text)
    if m:
        return 2000 + int(m.group(1))
    years = [int(y) for y in _YEAR.findall(text) if 2000 <= int(y) <= 2026]
    return max(years) if years else None


def main() -> int:
    ap = argparse.ArgumentParser(description="标记历史资料（幂等，不改动语料正文）")
    ap.add_argument("--apply", action="store_true", help="真正写库；默认只预演")
    ap.add_argument("--before", type=int, default=HISTORICAL_BEFORE,
                    help=f"年份 <= 该值视为历史资料（默认 {HISTORICAL_BEFORE}）")
    args = ap.parse_args()

    rows = q(
        "SELECT d.id, d.title, d.source_uri, d.tags, d.freshness_at "
        "  FROM document d JOIN knowledge_space s ON s.id = d.space_id "
        " WHERE s.kind = 'training'"
    )
    years: Counter = Counter()
    targets: list[tuple[str, list[str], str, str]] = []
    for r in rows:
        try:
            tags = json.loads(r["tags"] or "[]")
        except (ValueError, TypeError):
            tags = []
        if _IMPORTED not in tags or "历史资料" in tags:
            continue
        year = infer_year(r["title"] or "", "")
        if year is None or year >= args.before:
            continue
        new_tags = tags + ["历史资料", f"年份:{year}"]
        targets.append((r["id"], new_tags, f"{year}-01-01T00:00:00+08:00", r["title"]))
        years[year] += 1

    print(f"培训文档 {len(rows)} 篇；待标记历史资料 {len(targets)} 篇")
    print(f"年份分布：{dict(sorted(years.items()))}")
    print("样例：")
    for _, _, _, title in targets[:8]:
        print("  ", title[:90])
    if not args.apply:
        print("预演模式，未写库。加 --apply 生效。")
        return 0
    for doc_id, tags, freshness, _ in targets:
        update("document", {"id": doc_id}, {
            "tags": json.dumps(tags, ensure_ascii=False),
            "freshness_at": freshness,
        })
    print(f"已标记 {len(targets)} 篇；再执行一次不会产生重复标记。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
