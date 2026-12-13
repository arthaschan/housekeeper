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
