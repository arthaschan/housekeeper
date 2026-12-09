"""批量导入素材到指定知识空间。

用法：
    .venv/bin/python -m scripts.import_corpus --kind proposal --dir "/path/to/方案"
    .venv/bin/python -m scripts.import_corpus --kind training --dir corpus/培训知识库

为什么要留这个脚本：方案库和情报库的素材会持续增加，
从界面上传适合单篇，历史积累用脚本一次导入更省事；两者走同一条入库管线。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import init_db, is_seeded, q1  # noqa: E402
from app.modules.kb import space_by_kind  # noqa: E402
from app.modules.loader import read_text, scan  # noqa: E402
from app.rag.ingest import ingest_document  # noqa: E402

KIND_LABEL = {"training": "培训知识库", "proposal": "保险方案库", "intel": "金融情报素材"}
TAG_PRESET = {"training": ["培训"], "proposal": ["方案"], "intel": ["情报"]}


def main() -> int:
    ap = argparse.ArgumentParser(description="批量导入素材")
    ap.add_argument("--kind", required=True, choices=list(KIND_LABEL))
    ap.add_argument("--dir", required=True, help="素材目录（支持子目录）")
    ap.add_argument("--tenant", default="yunzhou")
    ap.add_argument("--tag", default="", help="附加标签，多个用逗号分隔")
    args = ap.parse_args()

    init_db()
    if not is_seeded():
        print("数据库还没初始化，请先启动一次服务（会自动写入种子数据）")
        return 1

    tenant = q1("SELECT id FROM tenant WHERE code = ?", (args.tenant,))
    if not tenant:
        print(f"团队不存在：{args.tenant}")
        return 1
    space = space_by_kind(tenant["id"], args.kind)
    if not space:
        print("知识空间不存在")
        return 1

    folder = Path(args.dir).expanduser()
    files = scan(folder)
    if not files:
        print(f"{folder} 下没有可导入的文件（pdf / pptx / docx / md / txt）")
        return 1

    tags = TAG_PRESET[args.kind] + [t.strip() for t in args.tag.split(",") if t.strip()]
    ok = empty = dup = 0
    chunks = 0
    for path in files:
        text = read_text(path)
        if not text.strip():
            empty += 1
            print(f"  跳过（无文字，可能为扫描件）：{path.name}")
            continue
        try:
            res = ingest_document(
                tenant_id=tenant["id"], space_id=space["id"], title=path.stem,
                content=text, source_type=path.suffix.lower().lstrip("."),
                source_uri=str(path), tags=tags, uploaded_by="cli",
            )
            if res["deduped"]:
                dup += 1
            else:
                ok += 1
                chunks += res["chunks"]
        except Exception as e:  # noqa: BLE001
            print(f"  失败：{path.name} — {e}")

    print(f"完成：新增 {ok} 篇 / {chunks} 段，重复 {dup} 篇，无文字 {empty} 篇 → {KIND_LABEL[args.kind]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
