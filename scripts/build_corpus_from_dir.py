"""从指定源目录批量提取文本，生成脱敏 md 语料（只落盘，不写数据库）。

用途：新增一批线下资料时（如 F:\\...\\aia），先在本地把 PDF / Office 提取成
脱敏纯文本，上传到服务器后统一用 rebuild_from_corpus.py 重建知识库。
这样 100GB+ 的原始文件不需要上传服务器，只传文本语料。

设计要点：
- 只读源目录，不移动 / 重命名 / 删除任何原始文件。
- 镜像去重：同名同大小只取一份（同一份产品资料常在多个产品目录重复）。
- 内容去重：与已有语料及本次已写入的正文做 md5 去重。
- 复用既有隐私黑名单与 redact_pii（手机号 / 身份证 / 邮箱）。
- 扫描件（提取字数不足）单独记为 no_text，不做 OCR，后续可交 ocr_scans.py。
- 断点续跑：每批写独立报告，重跑自动跳过已成功项。

用法：
    python -m scripts.build_corpus_from_dir --root "F:\\...\\aia" --dry-run
    python -m scripts.build_corpus_from_dir --root "F:\\...\\aia" --apply
"""
from __future__ import annotations

import argparse
import hashlib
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
from app.core.security import redact_pii  # noqa: E402
from app.modules.loader import SUPPORTED, read_text  # noqa: E402
from scripts.build_insurance_kb import excluded  # noqa: E402
from scripts.ocr_scans import (  # noqa: E402
    OCR_HIGH_RISK, _CN_PERSON, _EN_PERSON, _EN_TITLE_PERSON,
)


#: 署名行里跟在这些词后面的多为部门/公司/职位，不是人名，不脱敏。
_EN_ORG = re.compile(
    r"^(AIA|All|Heads|Department|Dept|BPs|Call|Centre|Agency|Business|Product|"
    r"Finance|Human|Legal|Compliance|Information|Technology|Marketing|Sales|"
    r"Internal|Hong|Kong|有限|公司|部門)", re.I,
)


def redact_full(text: str) -> str:
    """通用脱敏 + 署名人名脱敏（在 OCR 补录口径上修正两处顺序问题）。

    新增资料来自 AIA 内部 Memo，TO/FROM/COPY 块与 Mr./Ms. 署名含真实员工姓名。
    两点改进：先脱称谓姓名再脱署名行，避免 "Copy: Mr. X" 先被署名规则切成半截；
    署名值若为机构/部门名（AIA International 等）则跳过，不误伤正文。
    """
    text = _EN_TITLE_PERSON.sub(lambda m: f"{m.group(1)}. [姓名已脱敏]", text)
    def _mask_person(m: re.Match) -> str:
        return f"{m.group(1)}{m.group(2)}{m.group(3)}" if _EN_ORG.match(m.group(3).strip()) \
            else f"{m.group(1)}{m.group(2)}[姓名已脱敏]"

    text = _EN_PERSON.sub(_mask_person, text)
    # 署名行同名并列：From: Toby Wong, Andrew Tang / Copy: Mr. X, Mr. Y
    # 首名已由上条盖住；这里盖住逗号/斜杠后的其余英文姓名。
    text = re.sub(
        r"([,;/]\s*)([A-Z][a-z]+\s+[A-Z][a-z]+)(?=\s*(?:[,;/]|$|\n))",
        lambda m: f"{m.group(1)}[姓名已脱敏]", text,
    )
    text = _CN_PERSON.sub(lambda m: f"{m.group(1)}[姓名已脱敏]", text)
    return redact_pii(text)

_SAFE = re.compile(r"[^\w\u3400-\u4dbf\u4e00-\u9fff]+")
DEFAULT_REPORT = config.DATA_DIR / "aia_extract_report.json"


def _category(path: Path, base: Path) -> str:
    """用源目录顶层名作为分类，贴合资料本身的组织方式。"""
    try:
        top = path.relative_to(base).parts[0]
    except (ValueError, IndexError):
        top = "培训与会议"
    if top.endswith(".md") or top.endswith(".pdf"):
        top = "培训与会议"
    cat = _SAFE.sub("_", top).strip("_")[:40]
    return cat or "培训与会议"


def _out_path(cat: str, digest: str) -> Path:
    return config.CORPUS_DIR / "培训知识库" / cat / f"aia_{digest[:10]}.md"


def load_report(path: Path) -> dict:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            pass
    return {"items": []}


def existing_hashes() -> set[str]:
    """扫描现有语料正文 hash，避免重复入库。"""
    out: set[str] = set()
    for p in (config.CORPUS_DIR / "培训知识库").rglob("*.md"):
        try:
            out.add(hashlib.md5(p.read_text(encoding="utf-8").strip().encode()).hexdigest())
        except OSError:
            continue
    return out


def collect(bases: list[Path], *, max_mb: float, resume: set[str]) -> tuple[list, Counter]:
    skipped: Counter = Counter()
    seen_sig: set[tuple[str, int]] = set()
    files: list[tuple[Path, str, Path]] = []
    for base in bases:
        for p in sorted(base.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in SUPPORTED:
                continue
            if p.name.startswith("."):
                continue
            try:
                rel = p.relative_to(base)
            except ValueError:
                continue
            # 根目录散落的日志/清单不算资料，只在子目录里找
            if len(rel.parts) < 2:
                skipped["根目录散落文件"] += 1
                continue
            # 缓存 / 下载中间目录整dir跳过
            if any(part.startswith("_") for part in rel.parts[:-1]):
                skipped["缓存目录"] += 1
                continue
            why = excluded(rel)
            if why:
                skipped[why.split(":")[0]] += 1
                continue
            # 高风险文件名（理赔个案/医生名单/签名证明等）整篇排除，与 OCR 补录一致
            if any(k.lower() in str(rel).lower() for k in OCR_HIGH_RISK):
                skipped["高风险排除"] += 1
                continue
            key = f"{base.name}/{rel}"
            if key in resume:
                skipped["已提取"] += 1
                continue
            try:
                size = p.stat().st_size
            except OSError:
                continue
            if size > max_mb * 1024 * 1024:
                skipped["超大文件"] += 1
                continue
            sig = (p.name.lower(), size)
            if sig in seen_sig:
                skipped["镜像重复"] += 1
                continue
            seen_sig.add(sig)
            files.append((p, _category(p, base), base))
    return files, skipped


def main() -> int:
    ap = argparse.ArgumentParser(description="源目录 → 脱敏 md 语料（不写数据库）")
    ap.add_argument("--root", required=True, help="源目录，多个用逗号分隔")
    ap.add_argument("--apply", action="store_true", help="真正写盘；默认只预演")
    ap.add_argument("--dry-run", action="store_true", help="只扫描，不写盘（默认行为）")
    ap.add_argument("--max-mb", type=float, default=20.0, help="单文件上限 MB")
    ap.add_argument("--max-pages", type=int, default=60, help="PDF 最多取多少页")
    ap.add_argument("--min-chars", type=int, default=120, help="少于该字数视为扫描件")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--report", default=str(DEFAULT_REPORT), help="报告路径")
    ap.add_argument("--limit", type=int, default=0, help="本次最多处理多少篇，0=不限")
    args = ap.parse_args()

    bases = [Path(x.strip()) for x in args.root.split(",") if x.strip()]
    for b in bases:
        if not b.is_dir():
            print(f"源目录不存在：{b}")
            return 1

    from app.modules import loader
    loader.PDF_MAX_PAGES = args.max_pages

    report_path = Path(args.report)
    prev = load_report(report_path)
    # resume 以磁盘上实际存在的语料为准：报告条目可能被清理过，不能只信状态字段，
    # 否则「删了 md 但报告还在」会让大量文件被误判为已处理而漏掉。
    written_paths: set[str] = set()
    for it in prev.get("items", []):
        if it.get("status") != "written" or not it.get("out"):
            continue
        try:
            if (ROOT / it["out"]).exists():
                written_paths.add(it["path"])
        except (TypeError, ValueError):
            continue
    resume = written_paths | {x["path"] for x in prev.get("items", [])
                              if x.get("status") == "deduped"}
    files, skipped = collect(bases, max_mb=args.max_mb, resume=resume)
    if args.limit:
        files = files[: args.limit]
    cats = Counter(c for _, c, _ in files)
    print(f"[aia] 源目录：{[str(b) for b in bases]}")
    print(f"[aia] 候选 {len(files)} 篇；跳过 {dict(skipped)}")
    print(f"[aia] 分类分布：{dict(cats.most_common(20))}")
    if not args.apply:
        print("[aia] 预演模式，未写任何文件。加 --apply 生效。")
        return 0

    report: dict = {
        "roots": [str(b) for b in bases],
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "params": vars(args),
        "items": [],
    }
    known = existing_hashes()
    print(f"[aia] 现有语料 hash {len(known)} 条，开始提取…")

    def write_report() -> None:
        merged = {x["path"]: x for x in prev.get("items", [])}
        for it in report["items"]:
            merged[it["path"]] = it
        final = {**report, "items": list(merged.values()),
                 "totals": dict(Counter(x["status"] for x in merged.values()))}
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(final, ensure_ascii=False, indent=2), encoding="utf-8")
        return final

    done = 0
    batch_size = max(args.workers * 6, 16)
    for start in range(0, len(files), batch_size):
        batch = files[start : start + batch_size]
        results: dict[str, str] = {}
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {}
            for p, cat, base in batch:
                futs[pool.submit(read_text, p)] = (p, cat, base)
            for f in as_completed(futs):
                p, cat, base = futs[f]
                try:
                    results[str(p)] = f.result() or ""
                except Exception:  # noqa: BLE001
                    results[str(p)] = ""
        for p, cat, base in batch:
            rel = p.relative_to(base)
            key = f"{base.name}/{rel}"
            text = results.get(str(p), "")
            item: dict = {"path": key, "category": cat}
            if len(text.strip()) < args.min_chars:
                item.update(status="no_text", chars=len(text.strip()))
            else:
                clean = redact_full(text)
                digest = hashlib.md5(clean.strip().encode()).hexdigest()
                if digest in known:
                    item.update(status="deduped", chars=len(clean))
                else:
                    dest = _out_path(cat, digest)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text(clean, encoding="utf-8")
                    known.add(digest)
                    item.update(status="written", chars=len(clean),
                                out=str(dest.relative_to(ROOT)))
            report["items"].append(item)
            done += 1
        write_report()
        print(f"[aia] 进度 {done}/{len(files)}", flush=True)

    final = write_report()
    print(f"[aia] 完成：{final['totals']}")
    print(f"[aia] 报告：{report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
