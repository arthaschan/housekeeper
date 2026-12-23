"""扫描原始 PDF 目录，去重并生成与知识库文档的关联索引 + 上传清单。

不连接服务器、不含任何凭证；服务器导出的文档清单由调用方提供（JSON 数组，
至少含 id / title 字段）。生成的两个文件：
- ``pdf_links.json``：``{doc_id: "微盘资料/.../x.pdf"}``，程序运行时用；
- ``pdf_manifest.json``：唯一 PDF 清单（相对路径 / 大小 / MD5 / 来源目录），
  供上传脚本做断点续传与校验。

用法：
    python -m scripts.build_pdf_links \\
        --root "D:/微盘资料" --root "F:/2024.02.21数据中心案例&词汇/aia" \\
        --docs .workbuddy/_server_docs.json \\
        --out-links data/pdf_links.json --out-manifest data/pdf_manifest.json
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.rag.zh import to_simplified  # noqa: E402

_HASH = re.compile(r"_([0-9a-f]{6,10})$", re.I)
_PUNCT = re.compile(r"[\s_\-—–·.,,、（）()\[\]【】「」『』:：;；!！?？'\"“”‘’/\\]+")
_TITLE_SERIES = re.compile(r"^\[([^\]]+)\]\s*(.*)$", re.S)
_DATE_ONLY = re.compile(r"^\d{4}年\d{1,2}月.*$")


def norm_name(text: str) -> str:
    """规范化文件名/标题末段：繁转简、去内容哈希后缀、去标点空白。"""
    s = to_simplified(text or "")
    s = _HASH.sub("", s)
    return _PUNCT.sub("", s).lower()


def grams(s: str, n: int = 3) -> set[str]:
    if len(s) < n:
        return {s} if s else set()
    return {s[i:i + n] for i in range(len(s) - n + 1)}


def fingerprint(path: Path, size: int) -> str:
    """快速内容指纹：大小 + 首尾各 128KB 的 MD5。

    同体积 PDF 全量读盘在网盘/机械盘上极慢（29 GiB 需二十多分钟）；
    首尾块 + 大小对 PDF 去重已足够可靠，且可在上传阶段再做全量校验。
    """
    h = hashlib.md5()
    h.update(str(size).encode("ascii"))
    sample = 128 * 1024
    with path.open("rb") as f:
        h.update(f.read(sample))
        if size > sample * 2:
            f.seek(-sample, os.SEEK_END)
            h.update(f.read(sample))
        elif size > sample:
            f.seek(sample)
            h.update(f.read(size - sample))
    return h.hexdigest()


def collect(roots: list[Path]) -> tuple[list[dict], dict]:
    """扫描全部 PDF 并按内容 MD5 去重，返回唯一文件清单和统计。"""
    t0 = time.time()
    all_files: list[tuple[Path, Path, int]] = []
    for root in roots:
        if not root.exists():
            print(f"[scan] 目录不存在，跳过：{root}", flush=True)
            continue
        for dp, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if d not in ("__pycache__", ".cache", "$RECYCLE.BIN")]
            for n in names:
                if not n.lower().endswith(".pdf"):
                    continue
                p = Path(dp) / n
                try:
                    all_files.append((root, p, p.stat().st_size))
                except OSError:
                    pass
    total = len(all_files)
    total_bytes = sum(s for _, _, s in all_files)
    print(f"[scan] {total} 个 PDF / {total_bytes/1024**3:.2f} GiB，耗时 {time.time()-t0:.1f}s", flush=True)

    by_size: dict[int, list[tuple[Path, Path, int]]] = defaultdict(list)
    for item in all_files:
        by_size[item[2]].append(item)

    unique: dict[str, tuple[Path, Path, int]] = {}
    for size, group in by_size.items():
        if len(group) == 1:
            root, p, _ = group[0]
            unique[f"size:{size}:{p.name}"] = (root, p, size)
            continue
        for root, p, _ in group:
            try:
                h = fingerprint(p, size)
            except OSError:
                h = f"err:{root.name}/{p}"
            if h not in unique:
                unique[h] = (root, p, size)

    items: list[dict] = []
    for h, (root, p, size) in unique.items():
        rel = f"{root.name}/{p.relative_to(root).as_posix()}"
        items.append({
            "rel": rel,
            "size": size,
            "md5": "" if h.startswith("size:") else h,
            "root": root.name,
            "stem_norm": norm_name(p.stem),
            "path_norm": norm_name(rel),
            "parts_norm": [norm_name(x) for x in p.relative_to(root).parts[:-1]],
        })
    # 稳定排序，便于断点续传清单一致
    items.sort(key=lambda x: x["rel"])
    stats = {
        "total_files": total,
        "total_bytes": total_bytes,
        "unique_files": len(items),
        "unique_bytes": sum(x["size"] for x in items),
        "elapsed_sec": round(time.time() - t0, 1),
    }
    print(f"[dedup] 唯一 {len(items)} 个 / {stats['unique_bytes']/1024**3:.2f} GiB", flush=True)
    return items, stats


def build_index(items: list[dict]) -> tuple[dict[str, list[int]], dict[str, list[int]]]:
    by_stem: dict[str, list[int]] = defaultdict(list)
    inv: dict[str, list[int]] = defaultdict(list)
    for i, it in enumerate(items):
        by_stem[it["stem_norm"]].append(i)
        for g in grams(it["stem_norm"]):
            inv[g].append(i)
    return by_stem, inv


def match_docs(docs: list[dict], items: list[dict]) -> dict[str, str]:
    """把知识库文档逐篇关联到一个原始 PDF（保守匹配，宁缺勿错）。"""
    by_stem, inv = build_index(items)
    links: dict[str, str] = {}
    stats: Counter = Counter()
    t0 = time.time()

    for d in docs:
        doc_id = d.get("id")
        title = d.get("title") or ""
        if not doc_id:
            continue
        m = _TITLE_SERIES.match(title)
        rest = (m.group(2) if m else title).strip()
        segs = [x.strip() for x in rest.split("__") if x.strip()]
        last = segs[-1] if segs else rest
        key = norm_name(last)
        if not key or _DATE_ONLY.match(last):
            stats["跳过泛化标题"] += 1
            continue

        hit: int | None = None
        if key in by_stem:
            cands = by_stem[key]
            hit = _disambiguate(cands, segs[:-1], items)
            stats["精确匹配"] += 1
        elif len(key) >= 10:
            cands = [i for n, idx in by_stem.items() for i in idx
                     if len(n) >= 10 and (key in n or n in key)]
            if cands:
                hit = _disambiguate(cands, segs[:-1], items)
                stats["包含匹配"] += 1
        if hit is None and len(key) >= 12:
            cnt: Counter = Counter()
            for g in grams(key):
                for i in inv.get(g, ()):
                    cnt[i] += 1
            best_ratio, best_i = 0.0, None
            for i, _ in cnt.most_common(30):
                r = difflib.SequenceMatcher(None, key, items[i]["stem_norm"]).ratio()
                if r > best_ratio:
                    best_ratio, best_i = r, i
            if best_ratio >= 0.90:
                hit = best_i
                stats["相似匹配"] += 1
        if hit is not None:
            links[doc_id] = items[hit]["rel"]
        else:
            stats["无对应PDF"] += 1

    print(f"[match] {len(docs)} 篇文档 → {len(links)} 条关联，耗时 {time.time()-t0:.1f}s", flush=True)
    print(f"[match] {dict(stats)}", flush=True)
    return links


def _disambiguate(cands: list[int], dir_segs: list[str], items: list[dict]) -> int:
    if len(cands) == 1:
        return cands[0]
    parts = {norm_name(x) for x in dir_segs}
    return max(cands, key=lambda i: (
        sum(1 for p in items[i]["parts_norm"] if p and p in parts),
        -len(items[i]["rel"]),
    ))


def main() -> int:
    ap = argparse.ArgumentParser(description="生成原始 PDF 去重清单与知识库关联索引")
    ap.add_argument("--root", action="append", required=True, help="原始 PDF 根目录，可重复指定")
    ap.add_argument("--docs", required=True, help="服务器导出的文档清单 JSON")
    ap.add_argument("--out-links", default="data/pdf_links.json")
    ap.add_argument("--out-manifest", default="data/pdf_manifest.json")
    args = ap.parse_args()

    items, stats = collect([Path(x) for x in args.root])
    docs = json.loads(Path(args.docs).read_text(encoding="utf-8"))
    links = match_docs(docs, items)

    out_links = Path(args.out_links)
    out_links.parent.mkdir(parents=True, exist_ok=True)
    out_links.write_text(json.dumps(links, ensure_ascii=False, indent=1), encoding="utf-8")
    manifest = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "stats": stats,
        "items": [{k: v for k, v in x.items() if k != "stem_norm" and k != "path_norm" and k != "parts_norm"}
                  for x in items],
    }
    out_manifest = Path(args.out_manifest)
    out_manifest.parent.mkdir(parents=True, exist_ok=True)
    out_manifest.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    print(f"[done] 关联索引 {out_links}；上传清单 {out_manifest}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
