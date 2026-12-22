"""编辑层：把英文标题、例行公告、无关新闻，变成一份能读的简报。

这一层最容易悄悄退化的地方有三个，所以各守一条：

1. 英文标题不能原样出现在正文里（读者要的是中文说明，不是公告标题）；
2. 例行发布不能占正文（票据投标、储备资产、债券派息）；
3. 与保险无关的政府新闻必须丢掉（政府新闻网会夹带大量非金融稿）。
"""
from __future__ import annotations

from app.intel import editor


def _item(title: str, *, channel: str = "hkma_api", source: str = "香港金管局 · 新闻稿",
          day: str = "2026-12-07", url: str = "https://example.gov.hk/a", summary: str = "",
          alt_zh: dict | None = None) -> dict:
    return {"title": title, "channel": channel, "source_name": source,
            "published_at": day, "url": url, "summary": summary,
            "alt_zh": alt_zh, "tier": 1}


def test_english_headline_becomes_a_chinese_sentence():
    it = _item("HKMA announces the introduction of Offshore Renminbi (RMB) "
               "7-day Liquidity Tender Facility")
    e = editor.write(it)
    assert e is not None
    assert "英文" not in e.text
    assert "离岸人民币" in e.text
    assert "12月7日" in e.text
    # 意义必须写清楚「这是银行间工具，不影响保单」
    assert "保单" in e.why


def test_routine_release_is_demoted():
    it = _item("Hong Kong's Latest Foreign Currency Reserve Assets Figures Released")
    e = editor.write(it)
    assert e is not None and e.routine is True

    groups, routine = editor.compose([it])
    assert groups == []          # 不进正文
    assert len(routine) == 1     # 但确实被采集到了，只是不占版面


def test_unrelated_government_news_is_dropped():
    it = _item("律政司副司長率法律界代表團出席跨境用工合規與爭議對接會",
               channel="info_gov", source="香港政府新闻网")
    assert editor.write(it) is None


def test_insurance_scam_alert_is_kept_and_actionable():
    it = _item("HKMA, SFC, IA and MPFA Urge Public to Guard Against Scams and Frauds")
    e = editor.write(it)
    assert e is not None and e.section == editor.SEC_REG
    assert "诈骗" in e.text
    assert "转给客户" in e.why


def test_ccpr_keeps_official_numbers_verbatim():
    it = _item("人民币中间价 · 2026-12-09", channel="ccpr", source="中国货币网",
               day="2026-12-09",
               summary="USD/CNY 6.7081（上调 19 基点）；HKD/CNY 0.85649（上调 5.2 基点）")
    e = editor.write(it)
    assert e is not None
    assert "6.7081" in e.text and "0.85649" in e.text
    assert "中间价口径" in e.why or "银行成交价" in e.why


def test_render_includes_source_links():
    it = _item("HKMA announces the introduction of Offshore Renminbi (RMB) "
               "7-day Liquidity Tender Facility",
               alt_zh={"url": "https://example.gov.hk/zh", "title": "金管局推出七天離岸人民幣安排"})
    line = editor.write(it).render()
    assert "[原文](https://example.gov.hk/a)" in line
    assert "[中文版](https://example.gov.hk/zh)" in line


def test_sections_are_ordered_by_what_a_team_lead_cares_about():
    items = [
        _item("AIA announces third quarter results", channel="ia_hist", source="友邦集团"),
        _item("HKMA announces the introduction of Offshore Renminbi (RMB) "
              "7-day Liquidity Tender Facility"),
        _item("HKMA, SFC, IA and MPFA Urge Public to Guard Against Scams and Frauds"),
    ]
    groups, _ = editor.compose(items)
    names = [g[0] for g in groups]
    assert names == [editor.SEC_REG, editor.SEC_FLOW, editor.SEC_CO]


# ---------------------------------------------------------------------------
# 模型稿的出口清洗
# ---------------------------------------------------------------------------
def test_model_draft_gets_its_self_invented_furniture_removed():
    """模型爱自己加「团队内部参考」、免责声明、[4] 编号引用，这些都不能进正文。"""
    from app.modules.intel import _clean_brief

    raw = (
        "# 港险与市场简报 · 2026年12月13日\n\n"
        "> 团队内部参考｜香港时间\n\n"
        "## 监管与合规\n\n"
        "- 金管局公布最终规则，维护银行体系稳健（[4]）。[原文](https://x.test/a)\n\n"
        "---\n\n"
        "本期无更新：票据投标未纳入正文。\n"
    )
    out = _clean_brief(raw, "2026-12-13")

    assert "团队内部参考" not in out
    assert "[4]" not in out
    assert "本期无更新" not in out
    assert "---" not in out
    assert "[原文](https://x.test/a)" in out        # 真链接必须留
    assert out.startswith("# 港险与市场简报 · 2026年12月13日")


def test_model_invented_title_is_replaced_with_the_house_title():
    """模型自己另起标题会让每天看起来像不同的刊物，统一换回。"""
    from app.modules.intel import _clean_brief

    out = _clean_brief("# 香港保险每日观察\n\n## 跨境资金\n\n内容。\n", "2026-12-13")
    assert out.startswith("# 港险与市场简报 · 2026年12月13日")
    assert "香港保险每日观察" not in out


def test_missing_title_is_added_back():
    from app.modules.intel import _clean_brief

    out = _clean_brief("## 跨境资金\n\n内容。\n", "2026-12-13")
    assert out.startswith("# 港险与市场简报 · 2026年12月13日")


def test_hibor_daily_figures_are_kept_verbatim_and_only_newest_in_brief():
    """HIBOR 与总结余每天一条：数字照抄金管局，正文只留最新一天。"""
    d12 = _item("香港银行同业拆息（HIBOR）与银行体系总结余 · 2026-12-12", channel="hkma_hibor",
                source="香港金管局", day="2026-12-12",
                summary="隔夜拆息 3.15%；1 个月拆息 3.76839%；贴现窗基本利率 4.5%；银行体系总结余 541.13 亿港元")
    d18 = _item("香港银行同业拆息（HIBOR）与银行体系总结余 · 2026-12-18", channel="hkma_hibor",
                source="香港金管局", day="2026-12-18",
                summary="隔夜拆息 3.57%；1 个月拆息 3.92214%；贴现窗基本利率 4.5%；银行体系总结余 556.46 亿港元")
    e = editor.write(d18)
    assert e is not None and e.section == editor.SEC_RATE
    assert "3.57%" in e.text and "556.46 亿港元" in e.text
    assert "保单" in e.why
    groups, _ = editor.compose([d12, d18])
    rate_entries = [x for _, es in groups for x in es if x.item.get("channel") == "hkma_hibor"]
    assert len(rate_entries) == 1
    assert "3.57%" in rate_entries[0].text


def test_aia_press_release_goes_to_company_section():
    it = _item("AIA reports new business results for the third quarter of 2026",
               channel="aia_news", source="友邦集团", day="2026-10-30",
               url="https://www.aia.com/en/media-centre/press-releases/2026/x")
    e = editor.write(it)
    assert e is not None and e.section == editor.SEC_CO
    assert "友邦集团" in e.text
    assert "新业务价值" in e.why


def test_hkma_hibor_and_aia_adapters_parse_official_payloads(monkeypatch):
    """采集适配器：金管局 JSON 与友邦官网卡片都能解析出窗口内条目。"""
    import json

    from app.intel import collect

    payload = {"result": {"records": [
        {"end_of_date": "2026-12-18", "hibor_overnight": 3.57, "hibor_fixing_1m": 3.92214,
         "disc_win_base_rate": 4.5, "closing_balance": 55646},
        {"end_of_date": "2026-11-01", "hibor_overnight": 2.0, "closing_balance": 100},
    ]}}
    monkeypatch.setattr(collect, "_get", lambda *a, **k: json.dumps(payload).encode())
    items = collect._hkma_hibor("2026-12-12", "2026-12-21")
    assert len(items) == 1 and items[0]["published_at"] == "2026-12-18"
    assert "3.57%" in items[0]["summary"] and "556.46 亿港元" in items[0]["summary"]

    html = (
        "<a class='cmp-promotioncard__link' href=\"/en/media-centre/press-releases/2026/aia-group-press-release-20261201\">"
        "<div class=\"cmp-promotioncard__content\"><div class=\"cmp-promotioncard__title\"><div>AIA update<div>more</div></div></div>"
        "<div class=\"cmp-promotioncard__text\"><div class=\"cmp-promotioncard__date\">1 December 2026</div></div></div></a>"
    ).encode()
    monkeypatch.setattr(collect, "_get", lambda *a, **k: html)
    aia = collect._aia_news("2026-11-25", "2026-12-21")
    assert len(aia) == 1
    assert aia[0]["published_at"] == "2026-12-01"
    assert aia[0]["url"].startswith("https://www.aia.com/en/media-centre/press-releases/2026/")
    assert "AIA update" in aia[0]["title"]


def test_daily_rates_are_collapsed_before_limit_so_event_items_survive(monkeypatch):
    """10 天窗口的中间价与 HIBOR 不能把金管局新闻稿挤出候选上限。"""
    from app.intel import compose

    rows = []
    for day in ("2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21"):
        rows.append({"title": f"人民币中间价 · {day}", "channel": "ccpr", "source_name": "中国货币网",
                     "published_at": day, "url": f"https://a/{day}", "tier": 1, "summary": ""})
        rows.append({"title": f"香港银行同业拆息（HIBOR）与银行体系总结余 · {day}", "channel": "hkma_hibor",
                     "source_name": "香港金管局", "published_at": day, "url": "https://b", "tier": 1, "summary": "x"})
    for i in range(5):
        rows.append({"title": f"Federal Reserve issues enforcement action {i}", "channel": "fed_rss",
                     "source_name": "美联储", "published_at": "2026-12-17", "url": f"https://c/{i}", "tier": 1, "summary": ""})
    rows.append({"title": "Statistics of Payment Cards Issued in Hong Kong for Third Quarter 2026",
                 "channel": "hkma_api", "source_name": "香港金管局", "published_at": "2026-12-18",
                 "url": "https://d", "tier": 1, "summary": ""})

    monkeypatch.setattr(compose, "q", lambda *a, **k: rows)
    picked = compose.select_items("t1", "2026-12-12", "2026-12-21", limit=8)
    titles = [p["title"] for p in picked]
    assert "人民币中间价 · 2026-12-21" in titles
    assert "香港银行同业拆息（HIBOR）与银行体系总结余 · 2026-12-21" in titles
    assert any("Payment Cards" in t for t in titles), titles
    # 每天都有的行情只留 1 条
    assert sum(1 for t in titles if t.startswith("人民币中间价")) == 1
    assert sum(1 for t in titles if t.startswith("香港银行同业拆息")) == 1


def test_latest_company_release_is_kept_even_outside_short_window(monkeypatch):
    """友邦公司稿低频：窗口外最近一条仍要进候选（日期照实），且只留最新一条。"""
    from app.intel import compose

    captured = {}

    def fake_q(sql, args):
        captured["args"] = args
        return [
            {"title": "AIA reports new business results for the third quarter of 2026",
             "channel": "aia_news", "source_name": "友邦集团", "published_at": "2026-10-30",
             "url": "https://aia/1", "tier": 1, "summary": ""},
            {"title": "AIA appoints new Regional Chief Executive", "channel": "aia_news",
             "source_name": "友邦集团", "published_at": "2026-10-23", "url": "https://aia/2",
             "tier": 1, "summary": ""},
            {"title": "人民币中间价 · 2026-12-21", "channel": "ccpr", "source_name": "中国货币网",
             "published_at": "2026-12-21", "url": "https://fx", "tier": 1, "summary": ""},
        ]

    monkeypatch.setattr(compose, "q", fake_q)
    picked = compose.select_items("t1", "2026-12-12", "2026-12-21", limit=5)
    # SQL 的公司稿下界确实放宽了约 80 天
    assert captured["args"][3] < "2026-10-01"
    aia = [p for p in picked if p["channel"] == "aia_news"]
    assert [p["published_at"] for p in aia] == ["2026-10-30"]


# ---------------------------------------------------------------------------
# 股市情报：美股 / 港股 / A股（腾讯自选股行情接口）
# ---------------------------------------------------------------------------
def _tx_line(code: str, name: str, price: float, prev: float, pct: float,
             ts: str = "2026-12-22 11:03:16") -> str:
    f = [""] * 40
    f[0], f[1], f[2], f[3], f[4] = "1", name, code, str(price), str(prev)
    f[30], f[31], f[32], f[33], f[34] = ts, "0", str(pct), "", ""
    return f'v_{code}="' + "~".join(f) + '";'


def test_tencent_quote_parser_reads_fields_and_skips_bad_lines():
    from app.intel import collect

    text = (
        _tx_line("sh000001", "上证指数", 3608.04, 3624.26, -0.45, "2026-12-22 11:18:15")
        +         _tx_line("sz399001", "深证成指", 10703.09, 10833.03, -1.20, "20261222111812")
        + 'v_bad="not-enough-fields";'
    )
    recs = collect._parse_tx_quotes(text, ["sh000001", "sz399001"])
    assert [r["code"] for r in recs] == ["sh000001", "sz399001"]
    assert recs[0]["price"] == 3608.04
    assert recs[0]["pct"] == -0.45
    assert recs[0]["time"] == "2026-12-22 11:18:15"
    # A 股时间戳是紧凑 14 位，也要归一成 ISO 形式
    assert recs[1]["time"] == "2026-12-22 11:18:12"


def test_stock_quote_items_become_their_own_sections():
    us = _item("美股三大指数行情 · 2026-12-22 05:43", channel="tx_us",
               source="腾讯自选股 · 美股指数行情（腾讯行情接口）",
               summary="道琼斯 49799.83（+0.45%）；纳斯达克 25017.28（+0.52%）")
    hk = _item("港股主要指数行情 · 2026-12-22 11:03", channel="tx_hk",
               source="腾讯自选股 · 港股指数行情（腾讯行情接口）",
               summary="恒生指数 22287.47（+0.33%）；恒生科技指数 3599.00（-1.20%）")
    cn = _item("A股主要指数行情 · 2026-12-22 11:18", channel="tx_cn",
               source="腾讯自选股 · A股指数行情（腾讯行情接口）",
               summary="上证指数 3608.04（-0.45%）；深证成指 10703.09（-1.20%）")
    e_us, e_hk, e_cn = editor.write(us), editor.write(hk), editor.write(cn)
    assert e_us.section == editor.SEC_US and "49799.83" in e_us.text and "保单" in e_us.why
    assert e_hk.section == editor.SEC_HK and "恒生指数" in e_hk.text
    assert e_cn.section == editor.SEC_CN and "上证指数" in e_cn.text
    assert "不构成" in e_us.why or "不构成" in e_cn.why

    groups, _ = editor.compose([cn, hk, us])
    assert [g[0] for g in groups] == [editor.SEC_US, editor.SEC_HK, editor.SEC_CN]


def test_daily_quotes_keep_only_the_newest_in_brief():
    old = _item("美股三大指数行情 · 2026-12-19 05:43", channel="tx_us", day="2026-12-19",
                source="腾讯自选股", summary="道琼斯 49000.00（-0.10%）")
    new = _item("美股三大指数行情 · 2026-12-22 05:43", channel="tx_us", day="2026-12-22",
                source="腾讯自选股", summary="道琼斯 49799.83（+0.45%）")
    groups, _ = editor.compose([old, new])
    body = groups[0][1]
    assert len(body) == 1 and "49799.83" in body[0].text
