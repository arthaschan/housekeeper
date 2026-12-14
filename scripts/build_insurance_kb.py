"""把团队网盘里的保险资料，构建成「新人培训知识库」的 RAG 语料。

与 scripts/import_corpus.py 的区别：那个脚本是「给一批文件，原样导入」；
这个脚本面向 D:/微盘资料 这种 1.9 万文件、简繁混杂、含个人信息的真实盘，
多了四件事：按新人学习路径分类、隐私与噪声排除、镜像文件去重、生成可迁移的
脱敏纯文本副本（不复制原始文件、不改动源盘任何一个字节）。

用法：
    python -m scripts.build_insurance_kb --dry-run                    # 只看分类结果
    python -m scripts.build_insurance_kb --max-files 200              # 先小批验证
    python -m scripts.build_insurance_kb --categories 牌照考试与入行,销售话术与异议
    python -m scripts.build_insurance_kb --max-files 0                # 全量（耗时较长）

产物：
    corpus/培训知识库/<分类>/<来源扁平名>.md  脱敏后的纯文本（知识库可迁移）
    data/workstation.db                       document + chunk + FTS 索引
    data/kb_build_report.json                逐文件构建报告，供复核与继续导入
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402
from app.core.security import redact_pii  # noqa: E402
from app.db import init_db, is_seeded, now_iso, rebuild_fts  # noqa: E402
from app.modules.kb import space_by_kind  # noqa: E402
from app.modules.loader import SUPPORTED  # noqa: E402
from app.rag.ingest import ingest_document  # noqa: E402
from app.seed import TENANT_ID, seed_all  # noqa: E402

logging.getLogger("pypdf").setLevel(logging.ERROR)

DEFAULT_ROOT = config._env("KB_SOURCE_ROOT", r"D:\微盘资料")

#: 新人学习路径 = 知识库的分类骨架。匹配分两轮：先目录，后文件名。
#: (分类, 目录/路径关键词, 文件名关键词)
CATEGORIES: list[tuple[str, list[str], list[str]]] = [
    ("牌照考试与入行", [
        "iiqe", "考試復習", "考试复习", "考試複習", "牌照", "保監局", "保监局",
        "新人需知", "新人入职", "新人入職", "新人培訓", "新人培训", "2026新人培训课件",
        "zeto新人培训系统", "考試", "考试", "emock", "visa", "會籍", "会籍", "cpd",
        "招聘参考", "aiA&保监入职指引", "入職与晋升", "入职与晋升", "ia账户", "ia賬戶",
    ], ["精讀攻略", "精读攻略", "模擬試題", "模拟试题", "試卷", "试卷", "入職", "入职", "牌照"]),
    ("产品与条款", [
        "产品资料册", "產品資料冊", "热销产品资料小册子", "产品资讯", "產品資訊",
        "财富盈活储蓄产品讲解", "產品研習", "产品研习", "一页精华", "一頁精華",
        "aia危疾產品培訓", "定期寿险销售团队培训", "醫療產品培訓", "医疗产品培训",
        "公司培训", "公司培訓", "培訓ppt", "培训ppt", "外部培训专题", "外部培訓專題",
    ], ["產品", "产品", "條款", "条款", "保障", "壽險", "寿险", "重疾", "危疾", "醫療", "医疗"]),
    ("核保与签单", [
        "核保", "投保注意事項", "投保注意事项", "签单流程", "簽單流程", "簽單全流程",
        "签单核保缴费理赔", "签单勾选", "mcv保互", "預先批核", "预先批核", "健康告知",
    ], ["核保", "投保", "簽單", "签单", "健康告知", "預先批核"]),
    ("缴费与保单服务", [
        "缴费", "繳費", "货币转换", "貨幣轉換", "pos客户售後服务", "pos客户售后服务",
        "pos客户服务", "售後服务", "售后服务", "續保", "续保", "保單服務", "保单服务",
        "銀行匯款", "银行汇款", "信用卡繳費", "信用卡缴费",
    ], ["繳費", "缴费", "匯款", "汇款", "續保", "续保", "货币转换"]),
    ("理赔", [
        "理赔", "理賠", "申请理赔", "申請理賠", "第三方服务平台", "第三方服務平台",
    ], ["理賠", "理赔", "索償", "索偿"]),
    ("销售话术与异议", [
        "业务销售锦囊", "業務銷售錦囊", "异议", "異議", "話術", "话术", "助销", "助銷",
        "港险保司对比", "港險保司對比", "高頻異議", "高频异议", "常見問題", "常见问题",
        "法商", "最后一公里", "最後一公里", "小組會議", "小组会议", "新星培訓", "新星培训",
        "助銷工具", "助销工具", "培訓方法", "培训方法", "李律分享ppt",
    ], ["异议", "異議", "話術", "话术", "锦囊", "錦囊", "对比", "對比", "常見問題"]),
    ("制度与报酬", [
        "mdrt", "奖赏制度", "獎賞制度", "佣金", "報酬", "报酬", "晋升", "晉升",
        "奖赏", "獎賞", "底薪", "花紅", "花红", "競賽", "竞赛", "会籍福利手册",
        "會籍福利手冊", "實施佣", "实施佣", "合約",
    ], ["佣金", "報酬", "报酬", "mdrt", "晉升", "晋升", "獎賞", "奖赏", "底薪"]),
    ("系统与工具", [
        "系统使用教程", "系統使用教程", "系统操作", "系統操作", "agency corner",
        "制作方案模版", "製作方案模版", "方案模版", "方案模板", "保单常用表格",
        "保單常用表格", "mpf表格", "系统更新", "系統更新", "公司合约模板", "公司合約模板",
        "注册公司方法", "註冊公司方法", "模板", "模版",
    ], ["教程", "指南", "指引", "流程", "模板", "模版", "表格", "使用"]),
    ("市场与优惠", [
        "季度优惠", "季度優惠", "优惠memo", "優惠memo", "往期优惠", "往期優惠",
        "金融环境", "金融環境", "金融市场", "金融市場", "投资移民", "投資移民",
        "香港金融市场环境", "峻宇", "aia vantage", "memo资讯", "memo資訊",
    ], ["優惠", "优惠", "金融環境", "金融环境", "移民", "memo"]),
    ("培训与会议", [
        "培训", "培訓", "會議記錄", "会议记录", "舊資料", "旧资料", "區會", "区会",
        "秘書培訓", "秘书培训", "王牌教育學院", "家族區會", "公司会", "公司會",
    ], ["培訓", "培训", "講義", "讲义", "课件", "會議", "会议"]),
]

#: 含真实姓名/客户信息/单据凭证的路径，一律不进知识库。
#: 「排除」是构建期的硬边界，宁可少收，也不能把个人信息喂给全团队可检索的 AI。
EXCLUDE_PATH = [
    "agent個人信息", "個人信息", "个人信息", "活動繳費憑證", "活动缴费凭证",
    "繳費憑證", "缴费凭证", "行政費", "行政费", "簽單表", "开板表", "開板表",
    "年目標", "年目标", "计划书", "區域統計各組同事信息表", "区域统计各组同事信息表",
    "報名考試", "报名考试", "身份證明", "身份证明", "合約模板/申請表",
    # 往期促销：过期费率/优惠被新人当成现行口径，是最危险的一类噪声
    "往期資料", "往期资料", "往期优惠", "往期優惠", "往期資料/往期優惠",
]
EXCLUDE_NAME = [
    "憑證", "凭证", "收據", "收据", "身份證", "身份证", "護照", "护照",
    "簽名樣本", "签名样本", "回執", "回执", "入數紙", "入数纸", "個人資料", "个人资料",
    # 保密协议 / 分组名单：含真名与签署信息，且对新人问答毫无价值
    "保密協議", "保密协议", "協議書", "协议书", "承諾書", "承诺书",
]

_SAFE = re.compile(r"[^\w\u3400-\u4dbf\u4e00-\u9fff]+")


def classify(rel: Path) -> str:
    s = "/".join(rel.parts).lower()
    name = rel.name.lower()
    for cat, dirs, _ in CATEGORIES:
        if any(d.lower() in s for d in dirs):
            return cat
    for cat, _, words in CATEGORIES:
        if any(w.lower() in name for w in words):
            return cat
    return "培训与会议"


def excluded(rel: Path) -> str:
    s = "/".join(rel.parts).lower()
    name = rel.name.lower()
    for kw in EXCLUDE_PATH:
        if kw.lower() in s:
            return f"路径排除:{kw}"
    for kw in EXCLUDE_NAME:
        if kw.lower() in name:
            return f"文件排除:{kw}"
    return ""


def out_path(cat: str, rel: Path) -> Path:
    flat = _SAFE.sub("_", "__".join(rel.with_suffix("").parts)).strip("_")[:110]
    suffix = hashlib.md5(str(rel).encode()).hexdigest()[:6]
    return config.CORPUS_DIR / "培训知识库" / cat / f"{flat}_{suffix}.md"


def load_report() -> dict:
    """读上一轮报告，用于断点续跑（大批量构建动辄十几分钟，中断后不该从头再来）。"""
    p = config.DATA_DIR / "kb_build_report.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            pass
    return {"items": []}


def collect(root: Path, *, max_mb: float, only: set[str], per_cat: int,
            max_files: int, resume: set[str]):
    """扫描源盘（只读），返回 (候选列表, 排除计数)。

    取件顺序按 CATEGORIES 轮转、类内按文件大小升序：
    先收各类的「小文件」（一页精华、指引、流程、话术卡），
    避免一次导入被某类的几百页大部头吃满配额。
    """
    skipped: Counter = Counter()
    seen_sig: set[tuple[str, int]] = set()
    groups: dict[str, list[tuple[Path, int]]] = {c: [] for c, _, _ in CATEGORIES}
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in SUPPORTED:
            continue
        rel = p.relative_to(root)
        why = excluded(rel)
        if why:
            skipped[why.split(":")[0]] += 1
            continue
        if str(rel) in resume:
            skipped["已入库"] += 1
            continue
        cat = classify(rel)
        if only and cat not in only:
            continue
        try:
            size = p.stat().st_size
        except OSError:
            continue
        if size > max_mb * 1024 * 1024:
            skipped["超大文件"] += 1
            continue
        sig = (rel.name.lower(), size)
        if sig in seen_sig:
            skipped["镜像重复"] += 1
            continue
        seen_sig.add(sig)
        groups[cat].append((p, size))

    for cat in groups:
        groups[cat].sort(key=lambda x: x[1])

    files: list[tuple[Path, str]] = []
    order = [c for c, _, _ in CATEGORIES if not only or c in only]
    pos = {c: 0 for c in order}
    while True:
        moved = False
        for cat in order:
            if max_files and len(files) >= max_files:
                return files, skipped
            if per_cat and pos[cat] >= per_cat:
                continue
            if pos[cat] >= len(groups[cat]):
                continue
            files.append((groups[cat][pos[cat]][0], cat))
            pos[cat] += 1
            moved = True
        if not moved:
            break
    return files, skipped


def extract(path: Path) -> str:
    from app.modules.loader import read_text

    return read_text(path)


def main() -> int:
    ap = argparse.ArgumentParser(description="构建香港保险新人培训 RAG 知识库")
    ap.add_argument("--root", default=DEFAULT_ROOT, help="源盘目录（只读）")
    ap.add_argument("--max-files", type=int, default=600, help="本次最多处理多少篇，0=不限")
    ap.add_argument("--per-cat", type=int, default=0, help="每个分类最多多少篇，0=不限")
    ap.add_argument("--max-mb", type=float, default=30.0, help="跳过超过该大小的单文件")
    ap.add_argument("--min-chars", type=int, default=120, help="提取文字少于该字数视为扫描件/噪声")
    ap.add_argument("--categories", default="", help="只构建指定分类，逗号分隔")
    ap.add_argument("--workers", type=int, default=6, help="并行提取线程数")
    ap.add_argument("--max-pages", type=int, default=120, help="单个 PDF 最多取多少页")
    ap.add_argument("--dry-run", action="store_true", help="只扫描分类，不提取、不写盘、不入库")
    ap.add_argument("--restart", action="store_true", help="忽略上次报告，从头重扫")
    args = ap.parse_args()

    from app.modules import loader

    loader.PDF_MAX_PAGES = args.max_pages
    root = Path(args.root)
    if not root.is_dir():
        print(f"源盘不存在或不可读：{root}")
        return 1
    only = {c.strip() for c in args.categories.split(",") if c.strip()}
    prev = {"items": []} if args.restart else load_report()
    resume = {
        x["path"] for x in prev.get("items", [])
        if x.get("status") in ("imported", "deduped")
    }

    files, skipped = collect(
        root, max_mb=args.max_mb, only=only, per_cat=args.per_cat,
        max_files=args.max_files, resume=resume,
    )
    cats = Counter(cat for _, cat in files)
    print(f"[kb] 源盘：{root}")
    print(f"[kb] 候选 {len(files)} 篇；跳过 {dict(skipped)}")
    print(f"[kb] 分类：{dict(cats)}")
    if args.dry_run:
        print("[kb] 预演模式，未写任何文件")
        return 0

    init_db()
    if not is_seeded():
        print("[kb] 数据库未初始化，先写入种子数据…")
        seed_all()
    space = space_by_kind(TENANT_ID, "training")
    if not space:
        print("培训知识库空间不存在")
        return 1

    report: dict = {
        "root": str(root),
        "generated_at": now_iso(),
        "params": vars(args),
        "totals": Counter(),
        "by_category": Counter(),
        "items": [],
    }
    def commit(path: Path, cat: str, text: str, secs: float) -> dict:
        """落盘 + 入库。正文只放脱敏后的原文，来源信息走 title / source_uri / 报告，
        否则「分类：…｜来源：…」会被抽取式回答当成资料里的一句话摘出来。"""
        rel = path.relative_to(root)
        item: dict = {"path": str(rel), "category": cat, "secs": round(secs, 2)}
        if len(text.strip()) < args.min_chars:
            item["status"] = "no_text"
            item["chars"] = len(text.strip())
            return item
        clean = redact_pii(text)
        title = f"[{cat}] {rel.stem}"[:120]
        dest = out_path(cat, rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(clean, encoding="utf-8")
        res = ingest_document(
            tenant_id=TENANT_ID,
            space_id=space["id"],
            title=title,
            content=clean,
            source_type="md",
            source_uri=str(dest),
            tags=["新手", cat, "网盘导入"],
            uploaded_by="kb-build",
        )
        item["status"] = "deduped" if res["deduped"] else "imported"
        item["chunks"] = res["chunks"]
        item["chars"] = len(clean)
        return item

    def write_report() -> None:
        """每批落一次报告：进程被中断也能从上次成功处续跑。"""
        merged = {x["path"]: x for x in prev.get("items", [])}
        for it in report["items"]:
            merged[it["path"]] = it
        final = {**report, "items": list(merged.values())}
        final["totals"] = dict(Counter(x["status"] for x in final["items"]))
        final["by_category"] = dict(Counter(
            x["category"] for x in final["items"] if x["status"] == "imported"
        ))
        (config.DATA_DIR / "kb_build_report.json").write_text(
            json.dumps(final, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return final

    done = 0
    batch_size = max(args.workers * 8, 24)
    for start in range(0, len(files), batch_size):
        batch = files[start : start + batch_size]
        results: dict[Path, tuple[str, float]] = {}
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {}
            for path, cat in batch:
                t0 = time.time()
                def job(p=path, t=t0):
                    return extract(p), time.time() - t
                futures[pool.submit(job)] = path
            for f in as_completed(futures):
                p = futures[f]
                try:
                    text, secs = f.result()
                except Exception:  # noqa: BLE001
                    text, secs = "", 0.0
                results[p] = (text, secs)
        for path, cat in batch:
            text, secs = results.get(path, ("", 0.0))
            item = commit(path, cat, text, secs)
            report["totals"][item["status"].split(":")[0]] += 1
            report["items"].append(item)
            if item["status"] == "imported":
                report["by_category"][cat] += 1
            done += 1
        write_report()
        print(f"[kb] 进度 {done}/{len(files)}，累计 {dict(report['totals'])}", flush=True)

    indexed = rebuild_fts()
    report["fts_rows"] = indexed
    final = write_report()
    print(f"[kb] 完成：{final['totals']}")
    print(f"[kb] 累计入库分类：{final['by_category']}")
    print(f"[kb] FTS 索引 {indexed} 行；逐文件报告：data/kb_build_report.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
