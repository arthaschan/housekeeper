"""定时采集：每天跑一次，把官方通道的新条目落库。

用法（本机 crontab 示例，香港时间每天 08:30 与 17:00 各一次）：

    30 8,17 * * * cd /path/to/wangyan-ai && .venv/bin/python -m scripts.collect_intel --days 1 >> logs/collect.log 2>&1

设计上只落库、不生成简报——生成简报要人决定「本期重点」，
自动生成的稿子没人看，等于没做。采集可以无人值守，编辑不能。
"""
from __future__ import annotations

import argparse
import sys

from app.db import init_db, q1
from app.intel.collect import collect


def main() -> int:
    ap = argparse.ArgumentParser(description="跑一遍情报采集通道")
    ap.add_argument("--days", type=int, default=1, help="回溯天数，默认 1（含当日）")
    ap.add_argument("--tenant", default="", help="团队 ID，默认取第一个租户")
    args = ap.parse_args()

    init_db()
    tenant = args.tenant or (q1("SELECT id FROM tenant LIMIT 1") or {}).get("id")
    if not tenant:
        print("没有找到租户，先启动一次服务完成初始化")
        return 1

    res = collect(tenant, days=args.days)
    w = res["window"]
    print(f"窗口 {w['from']} → {w['to']}")
    failed = 0
    for c in res["channels"]:
        if c["ok"]:
            print(f"  ✓ {c['source_name']}: 抓到 {c['fetched']} 条，新增 {c['added']}")
        else:
            failed += 1
            print(f"  ✗ {c['source_name']}: {c['error']}")
    print(f"完成：{len(res['channels']) - failed}/{len(res['channels'])} 条通道可用")
    # 缺口不算失败退出，否则定时任务会天天报错，人就不看了
    return 0


if __name__ == "__main__":
    sys.exit(main())
