"""情报采集：只认官方通道，抓不到也要留下证据。

设计原则（和「让大模型上网搜一遍」的区别）
------------------------------------------
1. **通道固定**：每个来源一条 adapter，端点是写死的官方 API / RSS，不靠模型临场决定去搜什么。
   同样的问题跑两次，结果集一样，可复现。
2. **结构化落库**：标题、链接、公告日、摘要、原始字段全部入 `intel_item`，
   不是一坨 Markdown。这样才能去重、能判断「这条是不是新的」。
3. **抓不到就记缺口**：`intel_channel.last_error` 必须落库。
   保监局整站在 Cloudflare 后面，程序访问一律 403——这个事实本身要显示在界面上，
   而不是悄悄少一个板块。
4. **不编**：采集不到事实时，简报里就写「本期无新增」，绝不生成看起来像新闻的句子。
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta

from app.db import insert, new_id, now_iso, q, q1, today, update

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
)
TIMEOUT = 15

#: 通道登记：channel, 名称, 层级, 传输方式, 端点
CHANNELS = [
    ("hkma_api", "香港金管局 · 新闻稿（官方 API）", 1, "api",
     "https://api.hkma.gov.hk/public/press-releases"),
    ("fed_rss", "美联储 · 新闻稿（RSS）", 1, "rss",
     "https://www.federalreserve.gov/feeds/press_all.xml"),
    ("ccpr", "中国货币网 · 人民币中间价（JSON）", 1, "api",
     "https://www.chinamoney.com.cn/r/cms/www/chinamoney/data/fx/ccpr.json"),
    ("info_gov", "香港政府新闻公报（RSS）", 2, "rss",
     "https://www.info.gov.hk/gia/rss/general_zh.xml"),
    ("ia_site", "香港保监局 · 新闻稿（官网）", 1, "html",
     "https://www.ia.org.hk/en/infocenter/press_releases.html"),
    ("ia_mail", "香港保监局 · 新闻稿（官方邮件订阅）", 1, "email",
     "imap.gmail.com / INBOX / FROM ia.org.hk"),
    ("hkma_hibor", "香港金管局 · 银行同业拆息与总结余（官方 API）", 1, "api",
     "https://api.hkma.gov.hk/public/market-data-and-statistics/daily-monetary-statistics/daily-figures-interbank-liquidity"),
    ("aia_news", "友邦集团 · 公司新闻稿（官网）", 1, "html",
     "https://www.aia.com/en/media-centre/press-releases"),
    ("tx_us", "腾讯自选股 · 美股指数行情（腾讯行情接口）", 1, "api",
     "https://qt.gtimg.cn/q=usDJI,usIXIC,usINX"),
    ("tx_hk", "腾讯自选股 · 港股指数行情（腾讯行情接口）", 1, "api",
     "https://qt.gtimg.cn/q=hkHSI,hkHSTECH,hkHSCEI"),
    ("tx_cn", "腾讯自选股 · A股指数行情（腾讯行情接口）", 1, "api",
     "https://qt.gtimg.cn/q=sh000001,sz399001,sz399006,sh000300"),
]

#: 股市行情通道：腾讯自选股 app 的行情底稿（腾讯行情接口 qt.gtimg.cn）。
#: 每个市场每天一条快照，盘中重复采集只刷新当天那一条，不堆历史重复项。
TX_QUOTE_MARKETS = {
    "tx_us": {
        "label": "美股三大指数",
        "url": "https://gu.qq.com/usDJI/gp",
        "symbols": [("usDJI", "道琼斯"), ("usIXIC", "纳斯达克"), ("usINX", "标普500")],
    },
    "tx_hk": {
        "label": "港股主要指数",
        "url": "https://gu.qq.com/hkHSI/gp",
        "symbols": [("hkHSI", "恒生指数"), ("hkHSTECH", "恒生科技指数"),
                    ("hkHSCEI", "国企指数")],
    },
    "tx_cn": {
        "label": "A股主要指数",
        "url": "https://gu.qq.com/sh000001/gp",
        "symbols": [("sh000001", "上证指数"), ("sz399001", "深证成指"),
                    ("sz399006", "创业板指"), ("sh000300", "沪深300")],
    },
}

INFO_GOV_KEYWORDS = ("保險", "保险", "金管局", "金融管理局", "外匯", "外汇",
                     "利率", "港元", "人民幣", "人民币", "跨境",
                     "保監局", "保监局", "積金局", "积金局", "強積金", "强积金",
                     "保險業", "保险业", "證監會", "证监会")


class ChannelBlocked(RuntimeError):
    """通道被拦截或不可用——要原样告诉用户，不要降级成「今天没新闻」。"""


def _get(url: str, *, accept_json: bool = False) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "application/json,text/html;q=0.9,*/*;q=0.8" if accept_json else
                      "text/html,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9,zh-HK;q=0.8",
            "Accept-Encoding": "gzip",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            return raw
    except urllib.error.HTTPError as e:
        if e.code in (403, 401, 429):
            raise ChannelBlocked(f"HTTP {e.code}：站点拒绝程序访问（WAF / 人机校验）") from e
        raise ChannelBlocked(f"HTTP {e.code}") from e
    except urllib.error.URLError as e:
        raise ChannelBlocked(f"网络不可达：{e.reason}") from e


def _hash(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:32]


# ------------------------------------------------------------------ adapters
def _hkma_api(day_from: str, day_to: str) -> list[dict]:
    url = (f"https://api.hkma.gov.hk/public/press-releases?lang=en"
           f"&from={day_from}&to={day_to}&pagesize=100")
    data = json.loads(_get(url, accept_json=True))
    out = []
    for r in (data.get("result") or {}).get("records") or []:
        title = (r.get("title") or "").strip()
        link = (r.get("link") or "").strip()
        if not title or not link:
            continue
        out.append({
            "title": title, "url": link, "published_at": r.get("date") or "",
            "summary": "", "payload": r,
        })
    return out


def _fed_rss(day_from: str, day_to: str) -> list[dict]:
    raw = _get("https://www.federalreserve.gov/feeds/press_all.xml")
    root = ET.fromstring(raw)
    out = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        desc = re.sub(r"<[^>]+>", " ", item.findtext("description") or "")
        desc = re.sub(r"\s+", " ", desc).strip()
        if not title or not link:
            continue
        iso = ""
        try:
            iso = datetime.strptime(pub[:16].strip(), "%a, %d %b %Y").date().isoformat()
        except ValueError:
            pass
        if iso and not (day_from <= iso <= day_to):
            continue
        out.append({
            "title": title, "url": link, "published_at": iso,
            "summary": desc[:400], "payload": {"pubDate": pub},
        })
    return out


def _ccpr(day_from: str, day_to: str) -> list[dict]:
    """中间价：官方定盘价，一个 JSON 拿全，比从网页上抄数字可靠。"""
    data = json.loads(_get(
        "https://www.chinamoney.com.cn/r/cms/www/chinamoney/data/fx/ccpr.json",
        accept_json=True,
    ))
    recs = data.get("records") or []
    want = {"USD/CNY", "HKD/CNY", "EUR/CNY", "JPY/CNY", "GBP/CNY"}
    picked = [r for r in recs if r.get("vrtEName") in want]
    if not picked:
        return []
    shown = data.get("head", {}).get("showDateForCn") or today() if isinstance(data.get("head"), dict) else today()
    bits = []
    for r in picked:
        bp = r.get("bpDouble")
        arrow = "" if bp in (None, "", 0) else ("（上调 %g 基点）" % bp if bp > 0 else "（下调 %g 基点）" % abs(bp))
        bits.append(f"{r.get('vrtEName')} {r.get('price')}{arrow}")
    summary = "；".join(bits)
    return [{
        "title": f"人民币中间价 · {shown}",
        "url": "https://www.chinamoney.com.cn/chinese/bkccpr/",
        "published_at": str(shown)[:10] if re.match(r"\d{4}-\d{2}-\d{2}", str(shown)) else today(),
        "summary": summary,
        "payload": {"head": data.get("head"), "records": picked},
    }]


def _info_gov_rss(day_from: str, day_to: str) -> list[dict]:
    raw = _get("https://www.info.gov.hk/gia/rss/general_zh.xml")
    root = ET.fromstring(raw)
    out = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        if not title or not link:
            continue
        if not any(k in title for k in INFO_GOV_KEYWORDS):
            continue
        iso = ""
        m = re.search(r"(\d{2}) (\w{3}) (\d{4})", pub)
        if m:
            try:
                iso = datetime.strptime(" ".join(m.groups()), "%d %b %Y").date().isoformat()
            except ValueError:
                iso = ""
        if iso and not (day_from <= iso <= day_to):
            continue
        out.append({
            "title": title, "url": link, "published_at": iso,
            "summary": "", "payload": {"pubDate": pub},
        })
    return out


def _hkma_hibor(day_from: str, day_to: str) -> list[dict]:
    """香港银行同业拆息（HIBOR）与银行体系总结余。

    金管局每日公布：隔夜与 1 个月 HIBOR 定盘价、贴现窗基本利率、银行体系总结余。
    这是「利率」板块每天都有的一条硬数据，不依赖媒体转载，也不靠模型猜。
    """
    url = ("https://api.hkma.gov.hk/public/market-data-and-statistics/"
           "daily-monetary-statistics/daily-figures-interbank-liquidity?lang=en")
    data = json.loads(_get(url, accept_json=True))
    recs = (data.get("result") or {}).get("records") or []
    out = []
    for r in recs:
        d = str(r.get("end_of_date") or "")[:10]
        if not re.match(r"\d{4}-\d{2}-\d{2}", d) or not (day_from <= d <= day_to):
            continue
        bits: list[str] = []
        for key, label in (("hibor_overnight", "隔夜拆息"),
                           ("hibor_fixing_1m", "1 个月拆息"),
                           ("disc_win_base_rate", "贴现窗基本利率")):
            v = r.get(key)
            if isinstance(v, (int, float)):
                bits.append(f"{label} {v:g}%")
        bal = r.get("closing_balance")  # 单位：百万港元
        if isinstance(bal, (int, float)):
            bits.append(f"银行体系总结余 {bal / 100:,.2f} 亿港元")
        if not bits:
            continue
        out.append({
            "title": f"香港银行同业拆息（HIBOR）与银行体系总结余 · {d}",
            "url": url.split("?")[0],
            "published_at": d,
            "summary": "；".join(bits),
            "payload": {k: r.get(k) for k in (
                "end_of_date", "hibor_overnight", "hibor_fixing_1m",
                "disc_win_base_rate", "closing_balance")},
        })
    return out


def _aia_news(day_from: str, day_to: str) -> list[dict]:
    """友邦集团官网新闻稿列表（公司公告 / 业绩 / 人事）。"""
    html = _get("https://www.aia.com/en/media-centre/press-releases").decode("utf-8", "ignore")
    link_re = re.compile(
        r"cmp-promotioncard__link'\s+href=\"(/en/media-centre/press-releases/\d{4}/[^\"]+)\"")
    out, seen = [], set()
    for m in link_re.finditer(html):
        href = m.group(1)
        if href in seen:
            continue
        seen.add(href)
        tail = html[m.end(): m.end() + 4000]
        tb = re.search(r"cmp-promotioncard__title\">(.*?)</div>\s*<div class=\"cmp-promotioncard__text",
                       tail, re.S)
        dm = re.search(r"cmp-promotioncard__date\">\s*([^<]+?)\s*</div>", tail)
        if not tb or not dm:
            continue
        title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", tb.group(1))).strip()
        if not title:
            continue
        try:
            iso = datetime.strptime(dm.group(1).strip(), "%d %B %Y").date().isoformat()
        except ValueError:
            continue
        if not (day_from <= iso <= day_to):
            continue
        out.append({
            "title": title, "url": "https://www.aia.com" + href,
            "published_at": iso, "summary": "", "payload": {"href": href},
        })
    return out


def _parse_tx_quotes(text: str, wanted: list[str]) -> list[dict]:
    """解析腾讯行情接口（qt.gtimg.cn）的 GBK 文本。

    每条形如 `v_sh000001="1~上证指数~000001~3608.04~3624.26~...";`，
    用 `~` 分隔。字段位置：1 名称、2 代码、3 现价/收盘、4 昨收、5 开盘、
    30 报价时间（北京时间）、31 涨跌额、32 涨跌幅（%）、33 最高、34 最低。
    字段缺失或不是数字的条目直接跳过，绝不猜数字。
    """
    out: list[dict] = []
    for m in re.finditer(r'v_([A-Za-z0-9._]+)="([^"]*)"', text or ""):
        code, body = m.group(1), m.group(2)
        if wanted and code not in wanted:
            continue
        f = body.split("~")
        if len(f) < 35:
            continue
        try:
            price = float(f[3])
        except ValueError:
            continue
        raw_ts = (f[30] or "").strip().replace("/", "-")
        compact = re.match(r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})$", raw_ts)
        if compact:  # A 股把时间写成 20261222112042，港股/美股带分隔符
            g = compact.groups()
            raw_ts = f"{g[0]}-{g[1]}-{g[2]} {g[3]}:{g[4]}:{g[5]}"
        if not re.match(r"\d{4}-\d{2}-\d{2}", raw_ts):
            continue
        try:
            prev = float(f[4]) if f[4] else 0.0
            change = float(f[31]) if f[31] else 0.0
            pct = float(f[32]) if f[32] else 0.0
        except ValueError:
            prev, change, pct = 0.0, 0.0, 0.0
        if not pct and prev:
            pct = (price - prev) / prev * 100
        out.append({
            "code": code,
            "name": (f[1] or code).strip(),
            "price": price,
            "prev_close": prev,
            "change": change,
            "pct": round(pct, 2),
            "high": f[33].strip() if len(f) > 33 else "",
            "low": f[34].strip() if len(f) > 34 else "",
            "time": raw_ts[:19],
        })
    return out


def _tx_quotes(channel: str) -> list[dict]:
    """腾讯自选股（腾讯行情接口）的指数快照：每个市场一条。"""
    meta = TX_QUOTE_MARKETS[channel]
    wanted = [s for s, _ in meta["symbols"]]
    raw = _get("https://qt.gtimg.cn/q=" + ",".join(wanted))
    recs = _parse_tx_quotes(raw.decode("gbk", "ignore"), wanted)
    if not recs:
        raise ChannelBlocked("腾讯行情接口未返回有效报价")
    names = dict(meta["symbols"])
    ordered = []
    for code in wanted:
        for r in recs:
            if r["code"] == code:
                r["name"] = r.get("name") or names[code]
                ordered.append(r)
    recs = ordered or recs
    latest = max(recs, key=lambda r: r["time"])
    day, hhmm = latest["time"][:10], latest["time"][11:16]
    bits = []
    for r in recs:
        pct = r["pct"]
        if pct > 0:
            move = f"+{pct:.2f}%"
        elif pct < 0:
            move = f"{pct:.2f}%"
        else:
            move = "持平"
        bits.append(f"{r['name']} {r['price']:.2f}（{move}）")
    return [{
        "title": f"{meta['label']}行情 · {day} {hhmm}",
        "url": meta["url"],
        "published_at": day,
        "summary": "；".join(bits),
        "payload": {"source": "qt.gtimg.cn", "quote_time": latest["time"], "quotes": recs},
    }]


def _ia_site(day_from: str, day_to: str) -> list[dict]:
    """保监局：目前程序访问被 Cloudflare 拦，如实抛错，交由界面显示缺口。"""
    _get("https://www.ia.org.hk/en/infocenter/press_releases.html")
    # 万一将来放开，按日期后缀解析
    raise ChannelBlocked("可达但未解析（保监局页面结构变更，需补解析规则）")


def _ia_mail(day_from: str, day_to: str) -> list[dict]:
    """保监局邮件订阅：官网过不去，走官方主动推送的邮件。

    `day_from` 故意不用——邮件是低频通道，1 天窗口会漏掉整周，
    回补窗口由 `mailbox.BACKFILL_DAYS` 自己掌握。
    """
    from app.intel.mailbox import MailUnavailable, fetch_ia_mail

    try:
        return fetch_ia_mail(day_to)
    except MailUnavailable as e:
        # 统一成 ChannelBlocked，让台账把「缺凭证 / 没订阅」当成缺口记录下来
        raise ChannelBlocked(str(e)) from e


ADAPTERS = {
    "hkma_api": _hkma_api,
    "fed_rss": _fed_rss,
    "ccpr": _ccpr,
    "info_gov": _info_gov_rss,
    "ia_site": _ia_site,
    "ia_mail": _ia_mail,
    "hkma_hibor": _hkma_hibor,
    "aia_news": _aia_news,
    "tx_us": lambda day_from, day_to: _tx_quotes("tx_us"),
    "tx_hk": lambda day_from, day_to: _tx_quotes("tx_hk"),
    "tx_cn": lambda day_from, day_to: _tx_quotes("tx_cn"),
}


# ------------------------------------------------------------------ 台账
def ensure_channels(tenant_id: str) -> None:
    for channel, name, tier, transport, endpoint in CHANNELS:
        if q1("SELECT id FROM intel_channel WHERE tenant_id = ? AND channel = ?",
              (tenant_id, channel)):
            continue
        insert("intel_channel", {
            "id": new_id("chn"), "tenant_id": tenant_id, "channel": channel,
            "source_name": name, "tier": tier, "transport": transport,
            "endpoint": endpoint, "enabled": 1,
        })


def list_channels(tenant_id: str) -> list[dict]:
    ensure_channels(tenant_id)
    return q("SELECT * FROM intel_channel WHERE tenant_id = ? ORDER BY tier, channel",
             (tenant_id,))


def save_items(tenant_id: str, channel: str, items: list[dict], *,
               dedupe_any_channel: bool = False, refresh_same_day: bool = False) -> int:
    """按 (url, 内容哈希) 去重写入；返回真正新增的条数。

    `dedupe_any_channel`：只要库里有同 URL 的条目就跳过，不分通道。
    给邮件通道用——同一篇新闻稿网页通道和邮件通道都会抓到，
    URL 相同但摘要文字不同（邮件含页眉页脚），只按哈希去重会重复入库。
    其余通道不能开：中间价那条 URL 是固定页面、靠标题日期区分，开了会天天丢数据。

    `refresh_same_day`：同通道、同 URL、同一天已有快照时，用最新报价覆盖它
    （行情盘中每次采集都会变，不覆盖会在同一天堆出多条重复行情）。
    """
    src = q1("SELECT source_name, tier FROM intel_channel WHERE tenant_id = ? AND channel = ?",
             (tenant_id, channel)) or {}
    added = 0
    for it in items:
        h = _hash(it["title"], it.get("summary") or "")
        if refresh_same_day:
            old = q1(
                """SELECT id, content_hash FROM intel_item
                    WHERE tenant_id = ? AND channel = ? AND url = ? AND published_at = ?""",
                (tenant_id, channel, it["url"], it.get("published_at") or ""),
            )
            if old:
                if old["content_hash"] != h:
                    update("intel_item", {"id": old["id"]}, {
                        "title": it["title"][:400],
                        "summary": (it.get("summary") or "")[:1200],
                        "payload": json.dumps(it.get("payload") or {}, ensure_ascii=False)[:8000],
                        "content_hash": h, "fetched_at": now_iso(), "status": "new",
                    })
                continue
        if dedupe_any_channel and q1(
                "SELECT id FROM intel_item WHERE tenant_id = ? AND url = ?",
                (tenant_id, it["url"])):
            continue
        if q1("""SELECT id FROM intel_item WHERE tenant_id = ? AND url = ? AND content_hash = ?""",
              (tenant_id, it["url"], h)):
            continue
        insert("intel_item", {
            "id": new_id("itm"), "tenant_id": tenant_id, "channel": channel,
            "tier": int(src.get("tier") or 1), "source_name": src.get("source_name") or channel,
            "title": it["title"][:400], "url": it["url"],
            "published_at": it.get("published_at") or "",
            "fetched_at": now_iso(), "summary": (it.get("summary") or "")[:1200],
            "payload": json.dumps(it.get("payload") or {}, ensure_ascii=False)[:8000],
            "content_hash": h, "status": "new",
        })
        added += 1
    return added


def collect(tenant_id: str, *, days: int = 1) -> dict:
    """跑一遍所有通道。返回每条通道的结果，失败也返回。"""
    ensure_channels(tenant_id)
    day_to = today()
    day_from = (date.fromisoformat(day_to) - timedelta(days=max(days, 0))).isoformat()
    results = []
    for ch in list_channels(tenant_id):
        if not ch["enabled"]:
            continue
        fn = ADAPTERS.get(ch["channel"])
        if fn is None:
            continue
        row = {"channel": ch["channel"], "source_name": ch["source_name"],
               "tier": ch["tier"], "transport": ch["transport"]}
        try:
            # 公司稿（aia_news）低频：按 90 天回补入库，否则 10 天窗口里永远抓不到；
            # 简报侧 compose 只取最新一条。
            arg_from = (date.fromisoformat(day_to) - timedelta(days=max(days, 90))).isoformat() \
                if ch["channel"] == "aia_news" else day_from
            items = fn(arg_from, day_to)
            added = save_items(tenant_id, ch["channel"], items,
                               dedupe_any_channel=(ch["channel"] == "ia_mail"),
                               refresh_same_day=ch["channel"] in TX_QUOTE_MARKETS)
            update("intel_channel", {"id": ch["id"]}, {
                "last_run_at": now_iso(), "last_ok_at": now_iso(),
                "last_error": "", "item_count": int(ch["item_count"] or 0) + added,
            })
            row.update({"ok": True, "fetched": len(items), "added": added})
        except ChannelBlocked as e:
            update("intel_channel", {"id": ch["id"]},
                   {"last_run_at": now_iso(), "last_error": str(e)})
            row.update({"ok": False, "fetched": 0, "added": 0, "error": str(e)})
        except Exception as e:  # 解析失败也要落库，否则下次还是同一个坑
            update("intel_channel", {"id": ch["id"]},
                   {"last_run_at": now_iso(), "last_error": f"{type(e).__name__}: {e}"})
            row.update({"ok": False, "fetched": 0, "added": 0,
                        "error": f"{type(e).__name__}: {e}"})
        results.append(row)
    return {"window": {"from": day_from, "to": day_to}, "channels": results}


def list_items(tenant_id: str, *, on_date: str = "", limit: int = 60) -> list[dict]:
    if on_date:
        return q("""SELECT * FROM intel_item WHERE tenant_id = ? AND published_at >= ?
                     ORDER BY tier, published_at DESC, fetched_at DESC LIMIT ?""",
                 (tenant_id, on_date, limit))
    return q("""SELECT * FROM intel_item WHERE tenant_id = ?
                 ORDER BY published_at DESC, fetched_at DESC LIMIT ?""",
             (tenant_id, limit))
