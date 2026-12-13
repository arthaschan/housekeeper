"""回补保监局历史新闻稿。

为什么绕道归档
--------------
`ia.org.hk` 整站在 Cloudflare 的 JS 挑战后面（curl / curl_cffi / 无头 Chrome 都只拿到
`Just a moment...`），列表页又是服务端渲染的，没有可直连的数据接口。
所以官网这条路对程序是关着的。

但互联网档案馆（web.archive.org）存有大量新闻稿的归档副本。走这条路径：

- 不触碰官网、不绕过任何防护，拿的是当年真实发布过的页面；
- 因此可以入库，并在 payload 里留下快照地址作为可核查的证据。

边界要说清（这几条比功能本身重要）
--------------------------------
1. **覆盖不完整**：归档取决于当年有没有被抓过。实测 2018–2026 共 232 篇可用，
   缺口是客观存在，不是脚本漏抓。
2. **摘要可能缺失**：快照常被截断，抽不到正文就留空，绝不编一句话补上。
3. **落库通道是 `ia_hist`**（`transport=manual`），不参与每日定时采集——
   历史只有一个方向，不该每天重跑。

用法：
    .venv/bin/python -m scripts.backfill_ia_history --since 2024      # 回补 2024 年至今
    .venv/bin/python -m scripts.backfill_ia_history --all            # 全量（约 232 篇，几分钟）
    .venv/bin/python -m scripts.backfill_ia_history --dry-run        # 只统计不落库
"""
from __future__ import annotations

import argparse
import gzip
import html as html_mod
import re
import sys
import time
import urllib.error
import urllib.request
import zlib

from app.config import ROOT  # noqa: F401  确保 .env 已加载

CDX = ("http://web.archive.org/cdx/search/cdx"
       "?url=ia.org.hk/en/infocenter/press_releases*"
       "&output=text&fl=original,timestamp,statuscode&collapse=urlkey&limit=4000")

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

CHANNEL = "ia_hist"
SOURCE_NAME = "香港保监局 · 新闻稿（历史归档回补）"

_PR_PATH = re.compile(r"/press_releases/(\d{8})([^/]*)\.html$")
_TITLE = re.compile(r"<title>(.*?)</title>", re.S | re.I)
_PARA = re.compile(r"(?is)<p\b[^>]*>(.*?)</p>")
_SCRIPTS = re.compile(r"(?is)<(script|style|nav|header|footer)\b.*?</\1>")


def _fetch(url: str, *, timeout: int = 30, retries: int = 3) -> str:
    """取网页。

    归档服务器有时无视 `Accept-Encoding: identity` 照样回 gzip，而 urllib 不会自动解压——
    解不开就是一屏二进制，正则找不到标题，看起来像「页面没标题」，实际是编码问题。
    所以按魔数判断，不信任响应头。

    另外 archive.org 的 CDX 接口偶发 504，退避重试几次，别让一次抖动就得人工重跑。
    """
    last: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Encoding": "identity",
            })
            with urllib.request.urlopen(req, timeout=timeout) as r:
                charset = r.headers.get_content_charset() or "utf-8"
                raw = r.read()
                encoding = (r.headers.get("Content-Encoding") or "").lower()
            if raw[:2] == b"\x1f\x8b" or "gzip" in encoding:
                raw = gzip.decompress(raw)
            elif encoding == "deflate":
                raw = zlib.decompress(raw, -zlib.MAX_WBITS)
            return raw.decode(charset, "replace")
        except (urllib.error.URLError, OSError) as e:
            last = e
            if attempt < retries - 1:
                wait = 2 ** attempt
                print(f"    重试 {attempt + 1}/{retries - 1}（{e}），{wait}s 后再试…")
                time.sleep(wait)
    raise last  # type: ignore[misc]


def list_archived() -> list[tuple[str, str, str]]:
    """返回 [(公告日, 官方 URL, 快照时间戳)]，按日期倒序。"""
    text = _fetch(CDX, timeout=90)
    seen: dict[str, tuple[str, str, str]] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        original, stamp, code = parts[0], parts[1], parts[2]
        if code != "200":
            continue
        m = _PR_PATH.search(original)
        if not m:
            continue
        day, suffix = m.group(1), m.group(2)
        if not suffix or suffix == "_1":
            pass  # 同一天可能有第二篇（_1），URL 不同，都要保留
        # 统一成 https + www，和邮件通道抓到的链接保持同一形态，才能跨通道去重
        official = re.sub(r"^https?://(?:www\.)?ia\.org\.hk", "https://www.ia.org.hk", original)
        key = official
        if key not in seen:
            seen[key] = (f"{day[:4]}-{day[4:6]}-{day[6:]}", official, stamp)
    return sorted(seen.values(), key=lambda x: x[0], reverse=True)


def _clean(text: str) -> str:
    t = _SCRIPTS.sub(" ", text)
    t = re.sub(r"(?s)<[^>]+>", " ", t)
    t = html_mod.unescape(t)
    return re.sub(r"\s+", " ", t).strip()


def parse_snapshot(html: str) -> tuple[str, str]:
    """从归档页面抽 (标题, 摘要)。抽不到就返回空串，不猜。"""
    title = ""
    m = _TITLE.search(html)
    if m:
        title = _clean(m.group(1))
        # 原始标题形如「Insurance Authority - XXX」，前缀是站点名不是新闻标题
        title = re.sub(r"(?i)^(insurance\s+authority|保險業監管局|保险业监管局)\s*[-–—]\s*", "", title)

    paras = []
    for raw in _PARA.findall(html):
        s = _clean(raw)
        if len(s) >= 40:
            paras.append(s)
        if len(paras) >= 3:
            break
    summary = " ".join(paras)[:400].strip()
    return title, summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="回补保监局历史新闻稿（归档副本）")
    ap.add_argument("--since", default="", help="只回补该年份及以后，如 2024")
    ap.add_argument("--all", action="store_true", help="回补全部可用的归档条目")
    ap.add_argument("--limit", type=int, default=0, help="最多处理多少篇，0 为不限")
    ap.add_argument("--dry-run", action="store_true", help="只列出，不落库")
    ap.add_argument("--sleep", type=float, default=0.8, help="每次请求间隔秒数，默认 0.8")
    args = ap.parse_args(argv)

    print("正在查询互联网档案馆索引…")
    try:
        rows = list_archived()
    except (urllib.error.URLError, OSError) as e:
        print(f"[失败] 取不到归档索引：{e}")
        return 2

    if args.since:
        rows = [r for r in rows if r[0][:4] >= args.since]
    if args.limit:
        rows = rows[:args.limit]

    if not rows:
        print("[空] 这个范围内没有可用的归档条目。")
        return 1

    years = {}
    for d, _, _ in rows:
        years[d[:4]] = years.get(d[:4], 0) + 1
    print(f"可用条目 {len(rows)} 篇，年份分布：" +
          "、".join(f"{y}:{n}" for y, n in sorted(years.items(), reverse=True)))
    print("-" * 62)

    if args.dry_run:
        for d, url, _ in rows[:20]:
            print(f"  {d}  {url}")
        if len(rows) > 20:
            print(f"  …其余 {len(rows) - 20} 篇")
        return 0

    from app.db import init_db
    from app.intel.collect import ensure_channels, save_items

    init_db()
    tenant = "ten_yunzhou"
    ensure_channels(tenant)

    # 通道登记：transport=manual，ADAPTERS 里没有它，每日采集不会重复跑
    from app.db import insert, q1
    if not q1("SELECT id FROM intel_channel WHERE tenant_id = ? AND channel = ?", (tenant, CHANNEL)):
        from app.db import new_id
        insert("intel_channel", {
            "id": new_id("chn"), "tenant_id": tenant, "channel": CHANNEL,
            "source_name": SOURCE_NAME, "tier": 1, "transport": "manual",
            "endpoint": "web.archive.org CDX / ia.org.hk press_releases", "enabled": 1,
        })

    items: list[dict] = []
    miss_title = 0
    added_total = 0
    skipped_dup = 0
    flush_at = 15  # 边抓边存：232 篇要跑几分钟，中途断了不能前功尽弃

    def flush() -> int:
        """落库并清空缓冲。靠 dedupe_any_channel 保证重复执行幂等。"""
        nonlocal items, added_total, skipped_dup
        if not items:
            return 0
        n = save_items(tenant, CHANNEL, items, dedupe_any_channel=True)
        added_total += n
        skipped_dup += len(items) - n
        items = []
        return n

    for i, (day, official, stamp) in enumerate(rows, 1):
        snap = f"https://web.archive.org/web/{stamp}id_/{official}"
        try:
            # 单篇超时收紧：归档对个别条目会长时间无响应，
            # 30s×3 重试意味着拖满 90 秒，几百篇加起来就是几十分钟
            html = _fetch(snap, timeout=20, retries=2)
        except (urllib.error.URLError, OSError) as e:
            print(f"  [{i}/{len(rows)}] 跳过（快照取不到）：{day} {e}")
            time.sleep(args.sleep)
            continue

        title, summary = parse_snapshot(html)
        if not title:
            miss_title += 1
            print(f"  [{i}/{len(rows)}] 跳过（页面无标题）：{day}")
            time.sleep(args.sleep)
            continue

        items.append({
            "title": title, "url": official, "published_at": day, "summary": summary,
            "payload": {"transport": "archive", "archived_copy": snap,
                        "archive_timestamp": stamp, "language": "en"},
        })
        print(f"  [{i}/{len(rows)}] {day}  {title[:60]}")

        if len(items) >= flush_at:
            n = flush()
            print(f"      -- 已落库 {n} 篇（累计新增 {added_total}）")

        time.sleep(args.sleep)

    flush()
    print("-" * 62)
    print(f"[完成] 新入库 {added_total} 篇，重复跳过 {skipped_dup} 篇，"
          f"无标题跳过 {miss_title} 篇")
    return 0


if __name__ == "__main__":
    sys.exit(main())
