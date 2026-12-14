"""把知识库构建时取不出文字的扫描件，用 OCR 补录进培训知识库。

背景：build_insurance_kb.py 对取文字少于 min_chars 的文件记 status=no_text，
其中既有真正的图片扫描件（整页是图），也有少量文字+大图片的混合件。
本脚本只处理这批 no_text，不动源盘、不动已入库文档、不重跑全量构建。

隐私硬边界（沿用构建脚本「宁可少收」的原则）：
- 高风险路径（理赔案例、医生名单、缴费/门票证明、合约签名等）直接跳过，
  因为 OCR 出来的真实姓名与客户信息，现有 redact_pii 只脱手机号/身份证/邮箱，
  盖不住人名，入库会把 PII 暴露给全团队可检索的 AI。
- OCR 文本再做一层专有脱敏：英文人名（TO/FROM/COPY 署名行）、中文姓名署名、
  Memo 编号里的联系人，之后才交给 ingest_document 的通用脱敏。

幂等：按 path 更新报告状态；imported / ocr_skipped 的条目重跑会跳过。
用 --apply 才真正写库，默认只预演。

用法：
    python -m scripts.ocr_scans                          # 预演：列出将处理/跳过什么
    python -m scripts.ocr_scans --apply --workers 4      # 真正 OCR 入库
    python -m scripts.ocr_scans --apply --limit 20       # 先跑 20 篇验证
    python -m scripts.ocr_scans --apply --include-high   # 连高风险一起 OCR（谨慎）
"""
from __future__ import annotations

import argparse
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
from app.db import init_db, is_seeded, rebuild_fts  # noqa: E402
from app.modules.kb import space_by_kind  # noqa: E402
from app.modules.loader import _office_text, read_text  # noqa: E402
from app.rag.ingest import ingest_document  # noqa: E402
from app.seed import TENANT_ID, seed_all  # noqa: E402
from scripts.build_insurance_kb import DEFAULT_ROOT, classify, excluded, out_path  # noqa: E402

REPORT = config.DATA_DIR / "kb_build_report.json"

#: 与 build_insurance_kb 的隐私边界同源，再加 OCR 专属的高风险关键词。
#: 这些资料 OCR 后含真实姓名/客户信息，且不具新人培训价值，一律不入库。
OCR_HIGH_RISK = [
    # 客户理赔个案：含被保险人姓名、诊断、赔付金额
    "理賠案例", "理赔案例", "賠償個案", "赔偿个案", "理賠例子", "理赔例子",
    "理賠結算", "理赔结算", "理賠報告", "理赔报告", "索償", "索偿", "claims",
    # 合作医生/专家名单：含真实姓名与联系方式
    "醫生名單", "医生名单", "醫生", "医生", "物理治療", "專科醫生",
    # 缴费/费用/门票凭证：含个人与金额
    "繳費證明", "缴费证明", "繳費憑證", "缴费凭证", "門票", "门票", "費用證明", "费用证明",
    # 合约/担保/协议/样本：含签字与个人资料
    "合約", "合约", "guarantee", "協議", "协议", "承諾書", "承诺书", "SAMPLE", "sample",
    # 内部个人信息类文件名
    "身份", "護照", "护照", "簽名", "签名", "个人信息", "個人信息",
]

#: OCR 文本专有脱敏：英文署名行里的真实人名。
#: 典型来自 AIA 内部 Memo 的 "TO / COPY / FROM" 块，人名夹在职位之间。
_EN_PERSON = re.compile(
    r"\b(TO|FROM|COPY|CC|VIA)(\s*[:：\-—]?\s*)"
    r"([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,3})",
    re.I,
)
#: 称谓 + 姓名：Mr. Alwin Lam / Ms. Jane Chan / Dr. Yung 等。
#: Memo 头部的人名常以 Mr./Ms. 开头并跨行列出，需单独盖住。
_EN_TITLE_PERSON = re.compile(
    r"\b(Mr|Ms|Mrs|Dr|Prof)\.?\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})"
)
#: 中文署名：常见于「讲师：XXX」「报告人：XXX」「姓名：XXX」
_CN_PERSON = re.compile(
    r"((?:講師|讲师|報告人|报告人|主講|主讲|製作者|制作者|負責人|负责人|姓名|簽署人|签署人)"
    r"[:：\s]*)([\u4e00-\u9fff]{2,4})(?=[\s，,。；;（(]|$)"
)


def risk_of(rel: Path) -> str:
    if excluded(rel):
        return "excluded"
    s = str(rel).lower()
    if any(k.lower() in s for k in OCR_HIGH_RISK):
        return "high"
    return "ok"


def load_report() -> dict:
    if REPORT.exists():
        try:
            return json.loads(REPORT.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            pass
    return {"items": []}


def write_report(rep: dict) -> None:
    """按 path 合并回原报告，保持其余字段与顺序不变。"""
    merged = {x["path"]: x for x in rep.get("items", [])}
    for it in rep["_new_items"]:
        merged[it["path"]] = it
    final = dict(rep)
    items = list(merged.values())
    final["items"] = items
    final["totals"] = dict(Counter(x.get("status", "?") for x in items))
    final["by_category"] = dict(Counter(
        x.get("category") for x in items if x.get("status") == "imported"
    ))
    final.pop("_new_items", None)
    REPORT.write_text(json.dumps(final, ensure_ascii=False, indent=2), encoding="utf-8")


def ocr_specific_redact(text: str) -> str:
    """OCR 专有脱敏：盖住署名人名，再叠加通用脱敏。"""
    text = _EN_PERSON.sub(lambda m: f"{m.group(1)}{m.group(2)}[姓名已脱敏]", text)
    text = _EN_TITLE_PERSON.sub(lambda m: f"{m.group(1)}. [姓名已脱敏]", text)
    text = _CN_PERSON.sub(lambda m: f"{m.group(1)}[姓名已脱敏]", text)
    return redact_pii(text)


def ocr_pdf(path: Path, ocr, *, max_pages: int, dpi_scale: float,
            enough: int) -> tuple[str, int]:
    """对 PDF 逐页取文字：原生文字够多就直接用，否则 OCR 补全并取更长者。

    返回 (文本, OCR页数)。enough 是「单页原生文字够用」的字数阈值；取小一点，
    让 60~100 字的半扫描页也走 OCR——实测这类页 OCR 常能补出成倍文字。
    """
    import numpy as np
    import pymupdf

    doc = None
    parts: list[str] = []
    ocred = 0
    try:
        doc = pymupdf.open(str(path))
        for i in range(min(len(doc), max_pages)):
            page = doc[i]
            native = (page.get_text() or "").strip()
            if len(native) >= enough:
                parts.append(f"# 第 {i + 1} 页\n{native}")
                continue
            pix = page.get_pixmap(matrix=pymupdf.Matrix(dpi_scale, dpi_scale),
                                  colorspace=pymupdf.csRGB)
            img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
                pix.height, pix.width, pix.n
            )
            result, _ = ocr(img)
            lines = [r[1] for r in result] if result else []
            ocred += 1
            ocr_text = "\n".join(lines)
            # 原生文字与 OCR 取更长者：纯图片页原生为空直接用 OCR；
            # 半扫描页 OCR 常比零碎原生文字完整。
            best = ocr_text if len(ocr_text) > len(native) else native
            if best:
                tag = "页（OCR）" if len(ocr_text) > len(native) else "页"
                parts.append(f"# 第 {i + 1} {tag}\n{best}")
        return "\n\n".join(parts), ocred
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:  # noqa: BLE001
                pass


def ocr_office(path: Path, ocr, *, dpi_scale: float) -> str:
    """pptx/docx：先从 zip 取原生文字；不足时把内嵌图片逐张 OCR。"""
    import io
    import zipfile

    import numpy as np
    from PIL import Image

    native = _office_text(path).strip()
    texts = [native] if native else []
    try:
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist()
                     if "/media/" in n and n.lower().endswith(
                         (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"))]
            for n in names:
                try:
                    im = Image.open(io.BytesIO(z.read(n))).convert("RGB")
                    img = np.asarray(im)
                    result, _ = ocr(img)
                    lines = [r[1] for r in result] if result else []
                    if lines:
                        texts.append("\n".join(lines))
                except Exception:  # noqa: BLE001
                    continue
    except Exception:  # noqa: BLE001
        pass
    return "\n\n".join(texts).strip()


def infer_year(title: str) -> int | None:
    from scripts.mark_historical_docs import infer_year as iy
    return iy(title, "")


def main() -> int:
    ap = argparse.ArgumentParser(description="扫描件 OCR 补录（幂等，默认预演）")
    ap.add_argument("--root", default=DEFAULT_ROOT, help="源盘目录（只读）")
    ap.add_argument("--apply", action="store_true", help="真正 OCR 并写库；默认只预演")
    ap.add_argument("--limit", type=int, default=0, help="本次最多处理多少篇，0=不限")
    ap.add_argument("--workers", type=int, default=4, help="OCR 并行线程数（每线程独立 OCR 实例）")
    ap.add_argument("--max-pages", type=int, default=60, help="单个 PDF 最多 OCR 多少页")
    ap.add_argument("--max-mb", type=float, default=8.0,
                    help="跳过超过该大小的单文件（默认 8MB；大文件逐页 OCR 极慢，单独处理）")
    ap.add_argument("--dpi-scale", type=float, default=2.0, help="渲染放大倍数，越大越清晰越慢")
    ap.add_argument("--min-chars", type=int, default=120, help="OCR 后少于该字数视为失败")
    ap.add_argument("--native-enough", type=int, default=200,
                    help="单页原生文字达到该字数就不做 OCR（默认 200，半扫描页也会走 OCR）")
    ap.add_argument("--include-high", action="store_true", help="连高风险资料一起 OCR（谨慎）")
    args = ap.parse_args()

    root = Path(args.root)
    if not root.is_dir():
        print(f"源盘不存在或不可读：{root}")
        return 1

    rep = load_report()
    todos: list[dict] = []
    stats: Counter = Counter()
    for it in rep.get("items", []):
        if it.get("status") != "no_text":
            continue
        rel = Path(it["path"])
        p = root / rel
        if not p.exists():
            stats["源盘缺失"] += 1
            continue
        r = risk_of(rel)
        if r == "excluded":
            stats["隐私规则排除"] += 1
            continue
        if r == "high" and not args.include_high:
            stats["高风险跳过"] += 1
            continue
        if p.stat().st_size > args.max_mb * 1024 * 1024:
            stats["超大文件跳过"] += 1
            continue
        it["_risk"] = r
        it["_abs"] = str(p)
        todos.append(it)

    if args.limit:
        todos = todos[: args.limit]
    print(f"[ocr] 待处理 {len(todos)} 篇；跳过统计 {dict(stats)}")
    by_cat = Counter(x.get("category") for x in todos)
    print(f"[ocr] 分类：{dict(by_cat)}")
    if not args.apply:
        print("[ocr] 预演模式，未写任何文件。样本：")
        for x in todos[:20]:
            print(f"  [{x.get('category')}] {x['_risk']} {x['path'][:90]}")
        return 0

    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        print("未安装 rapidocr-onnxruntime，请先 pip install rapidocr-onnxruntime")
        return 1

    init_db()
    if not is_seeded():
        print("[ocr] 数据库未初始化，先写入种子数据…")
        seed_all()
    space = space_by_kind(TENANT_ID, "training")
    if not space:
        print("培训知识库空间不存在")
        return 1

    # 每线程一个 OCR 实例：RapidOCR 内部有状态，线程间共享不稳。
    ocrs: dict[int, object] = {}
    def get_ocr() -> object:
        import threading
        tid = threading.get_ident()
        if tid not in ocrs:
            ocrs[tid] = RapidOCR()
        return ocrs[tid]

    rep["_new_items"] = []
    done = 0
    t_start = time.time()
    batch_size = max(args.workers * 4, 8)
    for start in range(0, len(todos), batch_size):
        batch = todos[start : start + batch_size]
        results: dict[str, tuple[str, int, float]] = {}
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {}
            for it in batch:
                def job(item=it):
                    t0 = time.time()
                    p = Path(item["_abs"])
                    ocr = get_ocr()
                    if p.suffix.lower() == ".pdf":
                        txt, n = ocr_pdf(p, ocr, max_pages=args.max_pages,
                                         dpi_scale=args.dpi_scale,
                                         enough=args.native_enough)
                    elif p.suffix.lower() in (".pptx", ".docx"):
                        txt, n = ocr_office(p, ocr, dpi_scale=args.dpi_scale), 0
                    else:
                        txt, n = read_text(p), 0
                    return txt, n, time.time() - t0
                futs[pool.submit(job)] = it["path"]
            for f in as_completed(futs):
                key = futs[f]
                try:
                    results[key] = f.result()
                except Exception as exc:  # noqa: BLE001
                    print(f"[ocr] 提取失败 {key}: {exc}")
                    results[key] = ("", 0, 0.0)

        for it in batch:
            path = it["path"]
            text, npages, secs = results.get(path, ("", 0, 0.0))
            new_item = {k: v for k, v in it.items() if not k.startswith("_")}
            if len(text.strip()) < args.min_chars:
                new_item["status"] = "ocr_failed"
                new_item["chars"] = len(text.strip())
                new_item["ocr_pages"] = npages
                new_item["risk"] = it["_risk"]
                rep["_new_items"].append(new_item)
                done += 1
                continue
            clean = ocr_specific_redact(text)
            rel = Path(path)
            cat = it.get("category") or classify(rel)
            title = f"[{cat}] {rel.stem}"[:120]
            dest = out_path(cat, rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(clean, encoding="utf-8")
            tags = ["新手", cat, "网盘导入", "OCR"]
            year = infer_year(title)
            if year is not None and year <= 2024:
                tags += ["历史资料", f"年份:{year}"]
                freshness = f"{year}-01-01T00:00:00+08:00"
            else:
                freshness = None
            res = ingest_document(
                tenant_id=TENANT_ID, space_id=space["id"], title=title,
                content=clean, source_type="md", source_uri=str(dest),
                tags=tags, uploaded_by="ocr-scan", freshness_at=freshness,
            )
            new_item["status"] = "imported" if not res["deduped"] else "deduped"
            new_item["chunks"] = res["chunks"]
            new_item["chars"] = len(clean)
            new_item["ocr_pages"] = npages
            new_item["risk"] = it["_risk"]
            if year is not None and year <= 2024:
                new_item["historical_year"] = year
            rep["_new_items"].append(new_item)
            done += 1

        write_report(rep)
        elapsed = time.time() - t_start
        print(f"[ocr] 进度 {done}/{len(todos)}，用时 {elapsed:.0f}s，"
              f"累计 {dict(Counter(x['status'] for x in rep['_new_items']))}", flush=True)

    indexed = rebuild_fts()
    rep["fts_rows"] = indexed
    write_report(rep)
    final = Counter(x["status"] for x in rep["_new_items"])
    print(f"[ocr] 完成：{dict(final)}；FTS 索引 {indexed} 行")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
