"""把 AIA 文档从 `aia_<hash>` 改回原始 PDF 的目录/文件名（可回滚）。

背景：AIA 产品库（约 3000 篇）入库时文件名被压成了内容哈希 `aia_xxxx.md`，
标题只剩 `[系列] aia_xxxx`，知识库列表与引用弹窗都看不出是什么资料。
本脚本按改名计划（JSON，由原始 PDF 目录 / 缓存元数据匹配生成）做两件事：

1. 语料 md 文件改名为原始路径（`产品__文件类型__文件名.md`，与知识库其它资料一致）；
2. 数据库 `document.title` / `source_uri` 同步，并给文档打上 `AIA产品库` 标签，
   页面据此按「AIA 内部资料（按产品线）› 系列 › 产品 › 文件类型」逐层展示。

用法：
    python -m scripts.rename_aia_docs --plan data/aia_rename_plan.json
    python -m scripts.rename_aia_docs --plan data/aia_rename_plan.json --apply
    python -m scripts.rename_aia_docs --plan ... --apply --rollback-log data/aia_rename_log.json
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config  # noqa: E402
from app.modules.kb import AIA_TAG  # noqa: E402


def _connect(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    return conn


def _tags(raw) -> list[str]:
    try:
        tags = json.loads(raw or "[]")
    except ValueError:
        tags = []
    return tags if isinstance(tags, list) else []


def _backup(db: Path, tag: str) -> Path:
    dest = db.parent / "backups" / f"{db.stem}-{tag}.db"
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(db))
    out = sqlite3.connect(str(dest))
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    return dest


def main() -> int:
    ap = argparse.ArgumentParser(description="AIA 文档改回原始 PDF 文件名")
    ap.add_argument("--plan", required=True, help="改名计划 JSON")
    ap.add_argument("--db", default=str(Path(config.DATA_DIR) / "workstation.db"))
    ap.add_argument("--apply", action="store_true", help="真正执行；默认只预演")
    ap.add_argument("--backup", action="store_true", help="执行前备份数据库")
    ap.add_argument("--rollback-log", default="", help="记录改名前后信息，便于回滚")
    args = ap.parse_args()

    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    items = plan if isinstance(plan, list) else plan.get("items") or []
    db = Path(args.db)
    print(f"[rename] 计划 {len(items)} 条；数据库 {db}")
    if not db.exists():
        print(f"[rename] 数据库不存在：{db}")
        return 1

    conn = _connect(db)
    stats: Counter = Counter()
    todo: list[dict] = []
    for it in items:
        row = conn.execute(
            "SELECT id, title, source_uri, tags FROM document WHERE id = ?",
            (it["id"],),
        ).fetchone()
        if not row:
            stats["文档不存在"] += 1
            continue
        old_path = Path(row["source_uri"] or it.get("old_uri") or "")
        new_path = old_path.parent / it["new_md_name"]
        if not old_path.exists():
            stats["旧文件缺失"] += 1
            continue
        if new_path.exists() and new_path != old_path:
            stats["目标已存在"] += 1
            continue
        tags = _tags(row["tags"])
        new_tags = tags if AIA_TAG in tags else tags + [AIA_TAG]
        todo.append({
            "id": it["id"],
            "old_title": row["title"],
            "new_title": it["new_title"],
            "old_uri": str(old_path),
            "new_uri": str(new_path),
            "tags": new_tags,
        })
        stats["待改名"] += 1

    print(f"[rename] 检查结果：{dict(stats)}")
    for x in todo[:5]:
        print(f"  [示例] {x['old_title'][:60]} → {x['new_title'][:80]}")
        print(f"         {Path(x['old_uri']).name} → {Path(x['new_uri']).name}")
    if not args.apply:
        print("[rename] 预演模式，未改动任何文件与数据库。加 --apply 执行。")
        return 0

    if args.backup:
        t0 = time.time()
        dest = _backup(db, time.strftime("rename-%Y%m%d-%H%M%S"))
        print(f"[rename] 数据库已备份：{dest}（{round(time.time() - t0, 1)} 秒）")

    done: list[dict] = []
    failed: list[dict] = []
    for x in todo:
        old_p, new_p = Path(x["old_uri"]), Path(x["new_uri"])
        try:
            if old_p != new_p:
                old_p.rename(new_p)
            cur = conn.execute(
                "UPDATE document SET title = ?, source_uri = ?, tags = ? WHERE id = ?",
                (x["new_title"], str(new_p), json.dumps(x["tags"], ensure_ascii=False), x["id"]),
            )
            if cur.rowcount != 1:
                raise RuntimeError(f"更新行数 {cur.rowcount}")
            done.append(x)
        except Exception as e:  # noqa: BLE001
            stats["失败"] += 1
            failed.append({"id": x["id"], "error": str(e), "old_uri": x["old_uri"]})
            print(f"[rename] 失败 {x['id']}: {e}")
    conn.commit()
    conn.close()
    print(f"[rename] 完成：成功 {len(done)}，失败 {len(failed)}")

    if args.rollback_log:
        log = {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "db": str(db),
            "done": done,
            "failed": failed,
        }
        Path(args.rollback_log).write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[rename] 回滚日志：{args.rollback_log}")
    return 0 if not failed else 2


if __name__ == "__main__":
    raise SystemExit(main())
