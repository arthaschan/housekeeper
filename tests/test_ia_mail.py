"""保监局邮件通道的单元测试。

这里不连真实邮箱——外部状态（订阅有没有生效、邮件有没有被归档）
不是代码能保证的。测试只守三件代码该负责的事：

1. 一封真实形态的邮件能解析出公告日、标题、详情链接；
2. 凭证缺失 / 密码类型不对时，报错要给出可执行的下一步，而不是「采集失败」；
3. 同一篇新闻稿经网页通道和邮件通道各来一次，库里只留一条。
"""
from __future__ import annotations

from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import format_datetime

import pytest

from app.intel import mailbox
from app.intel.mailbox import MailUnavailable, parse_message


def _make_mail(*, subject: str, html: str, date: str = "2026-12-08T10:00:00+08:00") -> bytes:
    """造一封和真实推送同构的邮件：multipart/alternative + base64 编码的中文。"""
    from datetime import datetime

    msg = MIMEMultipart("alternative")
    msg["Subject"] = Header(subject, "utf-8").encode()
    msg["From"] = "Insurance Authority <enquiry@ia.org.hk>"
    msg["To"] = "arthas0506@gmail.com"
    msg["Message-ID"] = "<probe-20261208@ia.org.hk>"
    msg["Date"] = format_datetime(datetime.fromisoformat(date))
    msg.attach(MIMEText(html, "html", "utf-8"))
    return msg.as_bytes()


BODY = """
<html><body>
<div>You are receiving this email because you subscribed to our updates.</div>
<h1>Insurance Authority publishes report of a thematic study on mental health</h1>
<p>The Insurance Authority today published a report of a thematic study examining
the protection gap in mental health related insurance products in Hong Kong.</p>
<p><a href="https://www.ia.org.hk/en/infocenter/press_releases/20261208.html">
Read the press release</a></p>
<hr><p>If you do not wish to receive this email, please unsubscribe here.</p>
</body></html>
"""


def test_parse_extracts_date_title_and_link():
    raw = _make_mail(subject="IA publishes mental health study", html=BODY)
    item = parse_message(raw)

    assert item is not None
    assert item["title"] == "IA publishes mental health study"
    # 公告日取链接里的日期，而不是邮件发送日（两者可能差一天）
    assert item["published_at"] == "2026-12-08"
    assert item["url"] == "https://www.ia.org.hk/en/infocenter/press_releases/20261208.html"
    # 摘要里不该留页脚噪音
    assert "unsubscribe" not in item["summary"].lower()
    assert "mental health" in item["summary"].lower()


def test_parse_without_link_uses_stable_anchor():
    """「统计数字已更新」这类通知没有详情页链接，URL 也必须稳定，否则每抓一次就多一条。"""
    html = "<html><body><p>Provisional statistics for the first half of 2026 have been released.</p></body></html>"
    raw = _make_mail(subject="Statistics updated", html=html)

    first = parse_message(raw)
    second = parse_message(raw)

    assert first["url"] == second["url"]
    assert "#mail-" in first["url"]
    # 没有链接里的日期，退回邮件发送日
    assert first["published_at"] == "2026-12-08"


def test_parse_returns_none_without_subject():
    msg = MIMEMultipart("alternative")
    msg["From"] = "enquiry@ia.org.hk"
    msg.attach(MIMEText("<p>no subject</p>", "html", "utf-8"))
    assert parse_message(msg.as_bytes()) is None


def test_missing_credentials_explains_next_step(monkeypatch):
    monkeypatch.delenv("INTEL_MAIL_USER", raising=False)
    monkeypatch.delenv("INTEL_MAIL_PASS", raising=False)

    with pytest.raises(MailUnavailable) as err:
        mailbox.fetch_ia_mail("2026-12-09")

    # 报错必须指出该改哪个变量，而不是只说「失败」
    assert "INTEL_MAIL_PASS" in str(err.value)
    assert "应用专用密码" in str(err.value)


def test_account_password_is_reported_as_wrong_password_type(monkeypatch):
    """用账号登录密码连 Gmail 会被拒，这种情况要单独说明，别让人以为是密码记错了。"""
    import imaplib

    class FakeBox:
        """只模拟「Gmail 要求应用专用密码」这一种响应，不产生真实网络调用。"""

        def __init__(self, *args, **kwargs):
            pass

        def login(self, user, password):
            raise imaplib.IMAP4.error(
                b"[ALERT] Application-specific password required: "
                b"https://support.google.com/accounts/answer/185833 (Failure)"
            )

        def logout(self):
            pass

    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeBox)
    monkeypatch.setenv("INTEL_MAIL_USER", "arthas0506@gmail.com")
    monkeypatch.setenv("INTEL_MAIL_PASS", "T59ogSVK")

    with pytest.raises(MailUnavailable) as err:
        mailbox.fetch_ia_mail("2026-12-09")

    detail = str(err.value)
    assert "应用专用密码" in detail
    assert "myaccount.google.com/apppasswords" in detail


def test_same_url_from_two_channels_is_stored_once(client):
    """网页通道先拿到，邮件通道再拿到同一篇，库里只能有一条。"""
    from app.db import insert, new_id, now_iso, q1
    from app.intel.collect import ensure_channels, save_items

    tenant = "ten_yunzhou"
    ensure_channels(tenant)

    url = "https://www.ia.org.hk/en/infocenter/press_releases/20261208.html"
    insert("intel_item", {
        "id": new_id("itm"), "tenant_id": tenant, "channel": "ia_site", "tier": 1,
        "source_name": "香港保监局 · 新闻稿（官网）", "title": "同一篇新闻稿",
        "url": url, "published_at": "2026-12-08", "fetched_at": now_iso(),
        "summary": "网页版摘要", "payload": "{}", "content_hash": "web-hash", "status": "new",
    })

    # 邮件版标题和摘要都不同，按哈希去重会漏；靠跨通道 URL 去重拦住
    added = save_items(tenant, "ia_mail", [{
        "title": "同一篇新闻稿（邮件推送）", "url": url, "published_at": "2026-12-08",
        "summary": "邮件版摘要，带页眉页脚", "payload": {},
    }], dedupe_any_channel=True)

    assert added == 0
    assert q1("SELECT COUNT(*) AS c FROM intel_item WHERE tenant_id = ? AND url = ?",
              (tenant, url))["c"] == 1
