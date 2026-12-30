"""构建「文件夹层级 → 已入库文档 / 服务器原件」别名索引。

背景：知识库产线按正文内容去重，一份 PDF 同时存在于多个产品/大类文件夹时，
document.title 只编码了首次出现的目录；其余目录在知识库中没有对应文档，
按文件夹名提问会退回全库 FTS 混排。

本脚本只读两个源盘，按 (文件名, 大小) 从 pdf_manifest.json 反查 md5
（未命中的可选用 --hash-missing 实算），建立：
- data/folder_aliases.json：
  - dirs[]：每个磁盘目录的规范化前缀、展示路径、PDF 数、对应已入库 doc_id 集合；
  - doc_md5：doc_id → 该文档内容对应的 md5 列表（供 PDF 打开回退）；
  - md5_pdf：md5 → 服务器上已上传的同内容原件相对路径。

不新增文档、不上传文件、不修改既有 pdf_links.json 与数据库。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config  # noqa: E402
from app.rag.path_index import norm_path  # noqa: E402

DEFAULT_ROOTS = [
    ("F", r"F:\2024.02.21数据中心案例&词汇\aia"),
    ("D", r"D:\微盘资料"),
]


def md5_of(p: Path) -> str:
    h = hashlib.md5()
    with p.open("rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


_GENERIC = ("aia", "aiav", "健康系列", "友扣稅", "基本計劃", "附加契約",
            "只適用於香港", "只適用於澳門", "澳門版本", "系列")


def product_tokens(product_name: str) -> list[str]:
    """从产品目录名提取能区分产品的代号与中文专名。"""
    import unicodedata

    tokens: list[str] = []
    # 「愛伴航」「睿選明珠」这类引号专名是最稳定的产品区分词
    raw = unicodedata.normalize("NFKC", product_name)
    for m in re.findall(r"[「『\"]([^」』\"]{2,12})[」』\"]", raw):
        t = norm_path(m)
        if len(t) >= 2 and t not in tokens:
            tokens.append(t)
    n = norm_path(product_name)
    for m in re.finditer(r"[a-z]+\d+[a-z0-9]*", n):
        tok = m.group(0)
        for pre in ("aiav", "aia"):
            if tok.startswith(pre) and len(tok) > len(pre) + 1:
                tok = tok[len(pre):]
                break
        if tok not in {"aia", "aiav"} and len(tok) >= 2 and tok not in tokens:
            tokens.append(tok)
    # 无引号产品的中文连续段去通用前后缀
    for seg in re.findall(r"[\u4e00-\u9fff]{3,}", n):
        s = seg
        for g in _GENERIC:
            s = s.replace(norm_path(g), "")
        if len(s) >= 3 and s not in tokens:
            tokens.append(s)
    return tokens


def title_relevant(title: str, tokens: list[str]) -> bool:
    n = norm_path(title)
    return any(t in n for t in tokens)


def build_maps(manifest: list[dict], links: dict[str, str], exact_items: list[dict],
               titles: dict[str, str] | None = None):
    """返回 (sig_md5, md5_pdf, doc_md5, md5_docs, sig_docs, rel_docs)。

    md5_pdf 只收录确实已上传（出现在 pdf_links / exact_links 中）的代表路径，
    保证打开回退时文件在服务器上一定存在。
    """
    sig_md5: dict[tuple[str, int], str] = {}
    md5_pdf: dict[str, str] = {}
    md5_docs: dict[str, set[str]] = defaultdict(set)
    doc_md5: dict[str, set[str]] = defaultdict(set)
    sig_docs: dict[tuple[str, int], set[str]] = defaultdict(set)
    rel_docs: dict[str, set[str]] = defaultdict(set)

    rel_to_md5: dict[str, str] = {}
    rel_to_sig: dict[str, tuple[str, int]] = {}
    for it in manifest:
        rel = str(it["rel"]).replace("\\", "/").lstrip("./")
        sig = (Path(rel).name.lower(), int(it["size"]))
        sig_md5.setdefault(sig, it["md5"])
        rel_to_md5[rel.lower()] = it["md5"]
        rel_to_sig[rel.lower()] = sig

    for doc_id, rel in links.items():
        rel = str(rel or "").replace("\\", "/").lstrip("./").lower()
        if not rel:
            continue
        rel_docs[rel].add(doc_id)
        sig = rel_to_sig.get(rel)
        if sig:
            sig_docs[sig].add(doc_id)
        md5 = rel_to_md5.get(rel)
        if md5 and (titles is None or doc_id in titles):
            md5_docs[md5].add(doc_id)
            doc_md5[doc_id].add(md5)
    for it in exact_items:
        doc_id = it.get("doc_id")
        rel = str(it.get("pdf_rel") or "").replace("\\", "/").lstrip("./").lower()
        if not doc_id or not rel:
            continue
        rel_docs[rel].add(doc_id)
        sig = rel_to_sig.get(rel)
        if sig:
            sig_docs[sig].add(doc_id)
        md5 = rel_to_md5.get(rel)
        if md5:
            md5_docs[md5].add(doc_id)
            doc_md5[doc_id].add(md5)

    # 已上传原件路径 -> md5（只取 rel 确实出现在 links / exact 中者）
    server_rels = set(rel_docs) | {
        str(it.get("pdf_rel") or "").replace("\\", "/").lstrip("./").lower()
        for it in exact_items if it.get("pdf_rel")
    }
    for it in manifest:
        rel = str(it["rel"]).replace("\\", "/").lstrip("./")
        if rel.lower() in server_rels:
            md5_pdf.setdefault(it["md5"], rel)

    return sig_md5, md5_pdf, doc_md5, md5_docs, sig_docs, rel_docs


def dir_prefixes(parts: list[str], *, include_aia: bool = True) -> list[str]:
    """目录链的累积规范化前缀；同时产出省略顶层大类的产品级前缀。"""
    if include_aia and parts and parts[0].lower() == "aia":
        parts = parts[1:]
    out: list[str] = []
    acc = ""
    for p in parts[:4]:
        acc = f"{acc}/{p}" if acc else p
        n = norm_path(acc)
        if 8 <= len(n) <= 80 and n not in out:
            out.append(n)
    if len(parts) >= 2:
        acc2 = ""
        for p in parts[1:4]:
            acc2 = f"{acc2}/{p}" if acc2 else p
            n = norm_path(acc2)
            if 8 <= len(n) <= 80 and n not in out:
                out.append(n)
    return out


def build_aliases(roots: list[tuple[str, str]], *, sig_md5: dict, md5_pdf: dict,
                  doc_md5: dict, md5_docs: dict, sig_docs: dict, rel_docs: dict,
                  titles: dict[str, str], hash_missing: bool = False):
    """扫描磁盘目录，产出 dirs 列表与统计。"""
    dirs: dict[str, dict] = {}
    stats = defaultdict(int)
    for tag, root_s in roots:
        root = Path(root_s)
        stats["roots"] += 1
        if not root.is_dir():
            stats["missing_roots"] += 1
            continue
        for dp, dn, fn in os.walk(root):
            pdfs = [f for f in fn if f.lower().endswith(".pdf")]
            if not pdfs:
                continue
            rel_dir = pathlib.Path(dp).relative_to(root).as_posix()
            parts = rel_dir.split("/") if rel_dir != "." else []
            prefixes = dir_prefixes(parts, include_aia=(tag == "F"))
            if not prefixes:
                continue
            # 目录归属以「大类/产品」为主键（F: parts[:2] 且含 aia 前缀；D: parts[:2]）
            if tag == "F":
                key_parts = (["aia"] + parts[:2]) if parts else ["aia"]
            else:
                key_parts = parts[:2]
            key = norm_path("/".join(key_parts))
            if len(key) < 8:
                continue
            display = f"aia/{'/'.join(parts[:2])}" if tag == "F" else "/".join(key_parts)
            g = dirs.setdefault(key, {
                "key": key, "prefixes": prefixes, "display": display,
                "root": tag, "pdf_count": 0, "sig_hit": 0, "hashed": 0,
                "md5s": set(), "exact_docs": set(), "cand_md5s": set(),
            })
            for p in prefixes:
                if p not in g["prefixes"]:
                    g["prefixes"].append(p)
            rel_base = ("aia/" if tag == "F" else "微盘资料/") + rel_dir
            for f in pdfs:
                p = Path(dp) / f
                try:
                    sz = p.stat().st_size
                except OSError:
                    stats["stat_error"] += 1
                    continue
                g["pdf_count"] += 1
                stats["pdfs"] += 1
                sig = (f.lower(), sz)
                md5 = sig_md5.get(sig)
                if md5:
                    g["sig_hit"] += 1
                    stats["sig_hit"] += 1
                elif hash_missing:
                    try:
                        md5 = md5_of(p)
                        g["hashed"] += 1
                        stats["hashed"] += 1
                    except OSError:
                        stats["hash_error"] += 1
                        md5 = None
                # 精确路径 / 同名同大小直连优先；否则留到按产品相关性过滤的 md5 候选
                disk_rel = f"{rel_base}/{f}".replace("\\", "/").lstrip("./").lower()
                direct = rel_docs.get(disk_rel) or sig_docs.get(sig)
                if direct:
                    g["exact_docs"].update(direct)
                    stats["exact_docs"] += 1
                elif md5:
                    g["cand_md5s"].add(md5)
                if md5:
                    g["md5s"].add(md5)
                    if md5 in md5_pdf:
                        stats["md5_on_server"] += 1

    out_dirs = []
    for g in dirs.values():
        tokens = product_tokens(g["display"].split("/")[-1])
        cand = {
            did for md5 in g["cand_md5s"] for did in md5_docs.get(md5, ())
            if title_relevant(titles.get(did, ""), tokens)
        }
        doc_ids = g["exact_docs"] | cand
        out_dirs.append({
            "key": g["key"], "prefixes": g["prefixes"], "display": g["display"],
            "root": g["root"], "pdf_count": g["pdf_count"],
            "md5_count": len(g["md5s"]), "doc_ids": sorted(doc_ids),
            "tokens": tokens,
        })
    out_dirs.sort(key=lambda r: -r["pdf_count"])
    return out_dirs, dict(stats)


def main() -> int:
    ap = argparse.ArgumentParser(description="构建文件夹层级别名索引")
    ap.add_argument("--apply", action="store_true", help="写出 data/folder_aliases.json")
    ap.add_argument("--hash-missing", action="store_true", help="对签名未命中文件实算 md5")
    ap.add_argument("--out", default=str(config.DATA_DIR / "folder_aliases.json"))
    ap.add_argument("--docs", default=str(config.DATA_DIR / "server_docs_snapshot.json"),
                    help="服务器文档清单快照（用于按产品名过滤通用条款）")
    args = ap.parse_args()

    d = config.DATA_DIR
    man = json.loads((d / "pdf_manifest.json").read_text(encoding="utf-8"))["items"]
    links = json.loads((d / "pdf_links.json").read_text(encoding="utf-8"))
    exact = json.loads((d / "pdf_exact_links.json").read_text(encoding="utf-8"))["items"]
    docs_raw = json.loads(Path(args.docs).read_text(encoding="utf-8"))
    doc_rows = docs_raw["docs"] if isinstance(docs_raw, dict) else docs_raw
    titles = {x["id"]: x.get("title", "") for x in doc_rows}
    sig_md5, md5_pdf, doc_md5, md5_docs, sig_docs, rel_docs = build_maps(
        man, links, exact, titles=titles)
    print(f"[alias] manifest {len(man)} | links {len(links)} | titles {len(titles)} "
          f"| md5_pdf {len(md5_pdf)} | md5_docs {len(md5_docs)} | doc_md5 {len(doc_md5)}", flush=True)

    dirs, stats = build_aliases(DEFAULT_ROOTS, sig_md5=sig_md5, md5_pdf=md5_pdf,
                                doc_md5=doc_md5, md5_docs=md5_docs,
                                sig_docs=sig_docs, rel_docs=rel_docs, titles=titles,
                                hash_missing=args.hash_missing)
    stats["dirs"] = len(dirs)
    stats["dirs_with_docs"] = sum(1 for r in dirs if r["doc_ids"])
    print("[alias] stats:", stats, flush=True)
    if not args.apply:
        print("[alias] 预演模式，未写文件。加 --apply 生效。")
        return 0

    payload = {
        "version": 1,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "dirs": dirs,
        "doc_md5": {k: sorted(v) for k, v in doc_md5.items()},
        "md5_pdf": md5_pdf,
        "stats": stats,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, out)
    print(f"[alias] 写出 {out} ({round(out.stat().st_size / 1048576, 2)} MiB)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
