"""保监局邮件通道探针：先看清邮箱里有什么，再决定要不要落库。

为什么单独一个脚本
------------------
邮件通道的失败点全在「外部状态」上：凭证对不对、订阅有没有生效、
邮件是不是被归档了。这些都要人自己去 Google 账号和保监局网站处理，
不能靠跑一次采集就猜出来。所以先给一个只读的探视工具：

    .venv/bin/python -m scripts.ia_mail_probe            # 只看，不落库
    .venv/bin/python -m scripts.ia_mail_probe --save     # 看并落库
    .venv/bin/python -m scripts.ia_mail_probe --days 365 --save   # 回补一年

它做的事比正式采集多一件：把「为什么一封都没拿到」讲清楚。
"""
from __future__ import annotations

import argparse
import sys

from app.config import ROOT  # noqa: F401  确保 .env 已加载
from app.intel.mailbox import MailUnavailable, conf, fetch_ia_mail


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="保监局邮件通道探针（只读）")
    ap.add_argument("--days", type=int, default=60, help="回补天数，默认 60")
    ap.add_argument("--save", action="store_true", help="解析结果写入数据库")
    args = ap.parse_args(argv)

    c = conf()
    print(f"邮箱     : {c['user'] or '(未配置)'}")
    print(f"服务器   : {c['host']}:{c['port']}")
    print(f"发件人域 : {c['sender']}")
    print(f"密码     : {'已配置（%d 位）' % len(c['password']) if c['password'] else '(未配置)'}")
    print("-" * 58)

    from app.db import today

    try:
        items = fetch_ia_mail(today(), backfill_days=args.days)
    except MailUnavailable as e:
        print(f"[失败] {e}")
        return 2

    if not items:
        print("[空] 连上了，但这个时间窗内没有来自该发件人的邮件。")
        return 1

    items.sort(key=lambda x: (x.get("published_at") or ""), reverse=True)
    print(f"[成功] 解析到 {len(items)} 条，按公告日倒序：\n")
    for it in items:
        print(f"  {it['published_at'] or '日期未知'}  {it['title'][:70]}")
        print(f"      {it['url']}")
        if it.get("summary"):
            print(f"      摘要: {it['summary'][:80]}")
        print()

    if args.save:
        from app.db import init_db
        from app.intel.collect import ensure_channels, save_items

        init_db()
        tenant = "ten_yunzhou"
        ensure_channels(tenant)
        added = save_items(tenant, "ia_mail", items, dedupe_any_channel=True)
        print(f"[落库] 新增 {added} 条（重复的已跳过）")

    return 0


if __name__ == "__main__":
    sys.exit(main())
