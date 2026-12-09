"""把演示环境里的一切真实姓名替换成化名。

为什么单独成脚本而不是改种子数据：素材（PDF / Markdown）里的讲师署名、
团队署名是写在文件内容里的，重新导入会把这些真名再带回来。这个脚本可以
在每次 `seed_all()` 之后重复执行，且幂等 —— 跑第二遍不会有任何变化。

用法：
    .venv/bin/python -m scripts.anonymize            # 改数据库
    .venv/bin/python -m scripts.anonymize --dry-run  # 只看会改什么
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config  # noqa: E402

# ---------------------------------------------------------------- 映射表

#: 员工：账号 → (新账号, 新姓名)
PEOPLE = {
    "admin": ("admin", "顾行"),
    "wangyan": ("shenyan", "沈砚"),
    "mishu": ("xuqing", "许清"),
    "zhangyu": ("zhouyu", "周予"),
    "liangchen": ("linche", "林澈"),
    "xiaoyu": ("jiangxiao", "江晓"),
}

#: 旧姓名 → 新姓名（正文里的称呼用这个）
NAME_MAP = [("陈默", "顾行"), ("王炎", "沈砚"), ("何静", "许清"),
            ("张宇", "周予"), ("梁辰", "林澈"), ("苏晓宇", "江晓")]

#: 旧账号 → 新账号（正文与审计里偶尔出现）
ACCOUNT_MAP = [(old, new) for old, (new, _) in PEOPLE.items() if old != new]

#: 团队 / 品牌署名
BRAND_MAP = [("UHOPE", "云舟"), ("uhope", "yunzhou")]

#: 公开课讲师署名 → 讲师代号
TRAINER_MAP = [("王凌雪", "讲师 D"), ("徐旭姿", "讲师 A"),
               ("ANNY", "讲师 A"), ("Anny", "讲师 A"), ("Hugo", "讲师 B"), ("Ruby", "讲师 C")]

#: PDF 讲义里出现的英文名、同事姓名、家族与荣誉榜署名。
#: 长串必须放前面（"Doral Wang" 要先于 "Doral" 命中）。
PII_MAP = [
    ("HUGO ZENG", "讲师 B"), ("Doral Wang", "讲师 D"), ("Teresa Wang", "讲师 E"),
    ("Olivia", "顾问 甲"), ("Kelly", "顾问 乙"), ("陶文玲", "顾问 乙"),
    ("Candice", "顾问 丙"), ("Sophia", "顾问 丁"), ("Kevin", "顾问 戊"),
    ("Ethan", "顾问 己"), ("Linger", "顾问 庚"), ("Shengwu", "顾问 辛"),
    ("Ashley", "顾问 壬"), ("賈思偉", "顾问 壬"), ("曾宇谷", ""), ("Doral", "讲师 D"),
    ("Teresa", "讲师 E"), ("Huang", ""), ("ZETO", "本部"), ("ACE王牌家族", "王牌团队"),
]

#: PDF 取文常把标题拆成单字母（"U HO P E" / "Z ETO"），要按字符间距还原
SPACED = [
    (r"U\s*H\s*O\s*P\s*E", "云舟"),
    (r"Z\s*E\s*T\s*O", "本部"),
]

#: 资料标题：逐个改写，避免机械替换后读起来别扭
TITLE_MAP = {
    "UHOPE MDRT衝刺營培訓-Anny-2026年10月21日PDF": "MDRT 冲刺营培训 · 讲师 A（2026-10-21）",
    "UHOPE MDRT衝刺營培訓-Hugo-2026年10月26日PDF": "MDRT 冲刺营培训 · 讲师 B（2026-10-26）",
    "UHOPE MDRT衝刺營培訓-Ruby-2026年9月28日PDF": "MDRT 冲刺营培训 · 讲师 C（2026-09-28）",
    "UHOPE MDRT衝刺營培訓-王凌雪-2026年10月5日PDF": "MDRT 冲刺营培训 · 讲师 D（2026-10-05）",
    "王炎培训方法与话术": "团队培训方法与话术",
    "最後一公里_UHOPE_20261130": "最后一公里 · 团队内训（2026-11-30）",
}

TENANT_OLD, TENANT_NEW = ("ten_uhope", "uhope", "UHOPE 保险团队"), ("ten_yunzhou", "yunzhou", "云舟保险团队")


def _sub(text: str | None) -> str | None:
    """把所有真名按映射替换掉；None 原样返回。"""
    if not text:
        return text
    for old, new in TITLE_MAP.items():
        text = text.replace(old, new)
    for pattern, new in SPACED:
        text = re.sub(pattern, new, text)
    for old, new in BRAND_MAP:
        text = text.replace(old, new)
    for old, new in TRAINER_MAP:
        text = text.replace(old, new)
    for old, new in PII_MAP:
        text = text.replace(old, new)
    for old, new in NAME_MAP:
        text = text.replace(old, new)
    for old, new in ACCOUNT_MAP:
        text = text.replace(old, new)
    return text


def anonymize_db(dry_run: bool = False) -> dict:
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    stats: dict[str, int] = {}

    def bump(key: str, n: int) -> None:
        if n:
            stats[key] = stats.get(key, 0) + n

    tables = [r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    )]

    # 1) 员工：账号、姓名、邮箱、简介
    emp_rows = conn.execute("SELECT id, account, name, email, mobile FROM employee").fetchall()
    for r in emp_rows:
        acc, name = PEOPLE.get(r["account"], (r["account"], _sub(r["name"])))
        email = r["email"]
        if email:
            email = _sub(email.replace(r["account"], acc))
        mobile = r["mobile"]
        if (acc, name, email, mobile) != (r["account"], r["name"], r["email"], r["mobile"]):
            if not dry_run:
                conn.execute(
                    "UPDATE employee SET account=?, name=?, email=?, mobile=? WHERE id=?",
                    (acc, name, email, mobile, r["id"]),
                )
            bump("employee", 1)

    # 2) 租户
    if conn.execute("SELECT 1 FROM tenant WHERE id=?", (TENANT_OLD[0],)).fetchone():
        if not dry_run:
            conn.execute("UPDATE tenant SET id=?, code=?, name=? WHERE id=?",
                         (TENANT_NEW[0], TENANT_NEW[1], TENANT_NEW[2], TENANT_OLD[0]))
            for t in tables:
                cols = [c[1] for c in conn.execute(f'PRAGMA table_info("{t}")')]
                if "tenant_id" in cols:
                    conn.execute(f'UPDATE "{t}" SET tenant_id=? WHERE tenant_id=?',
                                 (TENANT_NEW[0], TENANT_OLD[0]))
        bump("tenant", 1)

    # 3) 资料：标题与来源地址
    for r in conn.execute("SELECT id, title, source_uri FROM document").fetchall():
        new_title, new_uri = _sub(r["title"]), _sub(r["source_uri"])
        if (new_title, new_uri) != (r["title"], r["source_uri"]):
            if not dry_run:
                conn.execute("UPDATE document SET title=?, source_uri=? WHERE id=?",
                             (new_title, new_uri, r["id"]))
            bump("document", 1)

    # 4) 正文分块（引用会原样展示，必须一起改）
    for r in conn.execute("SELECT id, heading, text FROM chunk").fetchall():
        new_h, new_t = _sub(r["heading"]), _sub(r["text"])
        if (new_h, new_t) != (r["heading"], r["text"]):
            if not dry_run:
                conn.execute("UPDATE chunk SET heading=?, text=? WHERE id=?", (new_h, new_t, r["id"]))
            bump("chunk", 1)

    # 5) 说得出名字的地方：日程标题、审计里的操作人
    for t, cols in (("calendar_event", ("title", "note")), ("work_task", ("title", "note")),
                    ("audit_log", ("actor_name", "detail")),
                    ("intel_brief", ("title", "content_md")),
                    ("proposal", ("title", "client", "content_md"))):
        if t not in tables:
            continue
        have = [c[1] for c in conn.execute(f'PRAGMA table_info("{t}")')]
        cols = [c for c in cols if c in have]
        if not cols:
            continue
        for r in conn.execute(f'SELECT id, {", ".join(cols)} FROM "{t}"').fetchall():
            new = {c: _sub(r[c]) for c in cols}
            if any(new[c] != r[c] for c in cols):
                if not dry_run:
                    sets = ", ".join(f"{c}=?" for c in cols)
                    conn.execute(f'UPDATE "{t}" SET {sets} WHERE id=?',
                                 (*[new[c] for c in cols], r["id"]))
                bump(t, 1)

    # 6) 当前登录会话里的姓名缓存（如有）
    if "app_setting" in tables:
        for r in conn.execute("SELECT key, value FROM app_setting").fetchall():
            new = _sub(r["value"])
            if new != r["value"] and not dry_run:
                conn.execute("UPDATE app_setting SET value=? WHERE key=?", (new, r["key"]))
                bump("app_setting", 1)

    if dry_run:
        conn.rollback()
    else:
        conn.commit()
    conn.close()
    return stats


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    stats = anonymize_db(dry_run=args.dry_run)
    mode = "预演（未写入）" if args.dry_run else "已写入"
    print(f"[anonymize] {mode}：{stats or '无需改动'}")


if __name__ == "__main__":
    main()
