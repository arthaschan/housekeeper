"""历史回补脚本的解析测试。

回补的数据来自互联网档案馆的快照，页面结构跨 2018–2026 年并不统一，
所以这里只守两件容易出错的事：

1. 标题前缀（站点名）必须剥掉，否则简报里每一条都以「Insurance Authority -」开头；
2. 摘要抽不到就留空，不能把导航文字当成正文。
"""
from __future__ import annotations

from scripts.backfill_ia_history import _PR_PATH, parse_snapshot

PAGE = """
<html><head>
<title> Insurance Authority - Insurance Authority publishes report on mental health </title>
</head><body>
<header><p>This is navigation text that is definitely long enough to pass a length filter.</p></header>
<div id="content">
  <p>The Insurance Authority (IA) today published a report of a thematic study
     on mental health and insurance in Hong Kong.</p>
  <p>The study identifies protection gaps and sets out recommendations for the industry.</p>
</div>
<footer><p>Copyright notice and other trailing material goes here.</p></footer>
</body></html>
"""


def test_title_prefix_is_stripped():
    title, summary = parse_snapshot(PAGE)
    assert title == "Insurance Authority publishes report on mental health"
    assert not title.lower().startswith("insurance authority -")
    assert "mental health" in summary


def test_chinese_title_prefix_is_stripped():
    page = "<html><head><title>保險業監管局 - 保監局公布2026年上半年臨時統計數字</title></head><body></body></html>"
    title, _ = parse_snapshot(page)
    assert title == "保監局公布2026年上半年臨時統計數字"


def test_missing_title_returns_empty_not_guess():
    title, summary = parse_snapshot("<html><body><p>no head section here at all</p></body></html>")
    assert title == ""
    assert summary == ""


def test_short_paragraphs_are_not_treated_as_body():
    """只有一个短句的页面不该产出摘要——那是导航或版权行，不是正文。"""
    page = "<html><head><title>T</title></head><body><p>Short.</p></body></html>"
    _, summary = parse_snapshot(page)
    assert summary == ""


def test_press_release_path_requires_date_suffix():
    assert _PR_PATH.search("https://www.ia.org.hk/en/infocenter/press_releases/20261208.html")
    # 同一天的第二篇带 _1 后缀，也要认
    assert _PR_PATH.search("https://www.ia.org.hk/en/infocenter/press_releases/20251110_1.html")
    # 列表页、PDF、图片都不是新闻稿
    assert not _PR_PATH.search("https://www.ia.org.hk/en/infocenter/press_releases.html")
    assert not _PR_PATH.search(
        "https://www.ia.org.hk/en/infocenter/press_releases/files/Summary_on_2022_1Q.pdf")
