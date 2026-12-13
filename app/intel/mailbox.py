"""保监局邮件通道：官网整站在 Cloudflare 的 JS 挑战后面，程序拿不到页面。

为什么走邮件
------------
`ia.org.hk` 对 curl、curl_cffi、无头浏览器一律返回 `Just a moment...`（HTTP 403）。
这是托管型 JS 挑战，不是 TLS 指纹问题——换 UA、换客户端都过不去。
绕它的代价是养一个真实浏览器集群，且随时可能因规则升级失效。

但保监局自己提供订阅服务（`ia.org.hk/en/subscribe.php`），勾选「Press Releases」
后每条新闻稿都会推一封邮件到指定邮箱。**这是官方主动提供的通道**，
比抓网页更稳定，也不涉及任何对抗。

为什么单独一个模块
------------------
邮件解析比 HTTP 脏得多：MIME 多层嵌套、base64 / quoted-printable、
标题 RFC 2047 编码、中英文双版本、页眉页脚噪音。
把这些细节隔离在这里，`collect.py` 只面对「给我一批 item」的干净接口。

设计约束
--------
1. **只读**：`SELECT` 一律带 `readonly=True`，不标记已读、不移动、不删除。
   用户的邮箱不能被程序改动。
2. **凭证不进代码**：全部从环境变量取，缺失时抛 `MailUnavailable` 说明怎么补。
3. **失败要分型**：没配凭证 / 密码类型不对 / 认证失败 / 邮件服务器不可达，
   四种情况的处置完全不同，不能糊成一句「采集失败」。
"""
from __future__ import annotations

import html as html_mod
import imaplib
import os
import re
from email import policy
from email.header import decode_header, make_header
from email.parser import BytesParser
from email.utils import parsedate_to_datetime

#: 邮件是低频通道，1 天的窗口会漏掉整周。回补 60 天，首次接入也能把历史捞回来。
BACKFILL_DAYS = 60

#: 单次最多处理多少封，避免首次全量回补时把接口拖到超时
MAX_MAILS = 80

#: Gmail 归档后邮件不在 INBOX 里，补一个兜底文件夹
FALLBACK_FOLDERS = ("[Gmail]/All Mail", "[Gmail]/所有郵件", "[Gmail]/所有邮件")


class MailUnavailable(RuntimeError):
    """邮件通道不可用。文案会原样显示在界面的通道健康度里，所以要写成可执行的下一步。"""


# ------------------------------------------------------------------ 配置
def conf() -> dict:
    """每次调用都重新读环境变量，方便测试用 monkeypatch 覆盖。"""
    return {
        "host": (os.getenv("INTEL_MAIL_HOST") or "imap.gmail.com").strip(),
        "port": int((os.getenv("INTEL_MAIL_PORT") or "993").strip() or 993),
        "user": (os.getenv("INTEL_MAIL_USER") or "").strip(),
        "password": (os.getenv("INTEL_MAIL_PASS") or "").strip(),
        "folder": (os.getenv("INTEL_MAIL_FOLDER") or "INBOX").strip(),
        "sender": (os.getenv("INTEL_MAIL_SENDER") or "ia.org.hk").strip(),
    }


# ------------------------------------------------------------------ 解析
_SCRIPT_STYLE = re.compile(r"(?is)<(script|style)\b.*?</\1>")
_BLOCK_BREAK = re.compile(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</h[1-6]>")
_ANY_TAG = re.compile(r"(?s)<[^>]+>")
_MULTI_SPACE = re.compile(r"[ \t\u00a0]+")
_MULTI_NEWLINE = re.compile(r"\n\s*\n+")

#: 新闻稿详情页：/en/infocenter/press_releases/20261208.html（英文站 en，中文站 tc）
_PR_LINK = re.compile(
    r"https?://(?:www\.)?ia\.org\.hk/(?:en|tc)/infocenter/press_releases/(\d{8})\.html",
    re.I,
)

#: 邮件页脚噪音，抽摘要时要丢掉
_NOISE_LINE = re.compile(
    r"(?i)unsubscribe|privacy\s*policy|私隱政策|隐私政策|copyright|all rights reserved"
    r"|版權所有|版权所有|電郵地址|email address|如不欲|若您不想|this email was sent"
    r"|please do not reply|請勿回覆|自动发送|自動發送"
)


def _decode(value: str) -> str:
    """还原 RFC 2047 编码的标题（=?utf-8?B?...?=）。"""
    try:
        return str(make_header(decode_header(value or ""))).strip()
    except Exception:
        return (value or "").strip()


def _texts(msg) -> tuple[str, str]:
    """取出 (HTML 正文, 纯文本正文)，多段拼接。"""
    html_parts: list[str] = []
    text_parts: list[str] = []
    for part in msg.walk():
        if part.get_content_maintype() == "multipart":
            continue
        ctype = part.get_content_type()
        if ctype not in ("text/html", "text/plain"):
            continue
        try:
            content = part.get_content()
        except (KeyError, LookupError):
            # 缺 charset 声明时 get_content() 会抛，退回手工解码
            raw = part.get_payload(decode=True) or b""
            content = raw.decode(part.get_content_charset() or "utf-8", "replace")
        if not isinstance(content, str):
            content = str(content)
        (html_parts if ctype == "text/html" else text_parts).append(content)
    return "".join(html_parts), "".join(text_parts)


def to_plain(html: str) -> str:
    t = _SCRIPT_STYLE.sub(" ", html or "")
    t = _BLOCK_BREAK.sub("\n", t)
    t = _ANY_TAG.sub(" ", t)
    t = html_mod.unescape(t)
    t = _MULTI_SPACE.sub(" ", t)
    t = _MULTI_NEWLINE.sub("\n", t)
    return t.strip()


def _summary(plain: str, limit: int = 400) -> str:
    """抽正文，丢掉页脚与过短的导航行。"""
    kept = []
    for line in (plain or "").split("\n"):
        s = line.strip()
        if len(s) < 8:
            continue
        if _NOISE_LINE.search(s):
            continue
        kept.append(s)
    return re.sub(r"\s+", " ", " ".join(kept))[:limit].strip()


def parse_message(raw: bytes) -> dict | None:
    """把一封原始邮件变成一条 intel_item 候选。解析不出标题就返回 None。"""
    import hashlib

    msg = BytesParser(policy=policy.default).parsebytes(raw)
    subject = _decode(msg.get("Subject") or "")
    if not subject:
        return None

    html_body, text_body = _texts(msg)
    plain = to_plain(html_body) if html_body.strip() else (text_body or "").strip()
    haystack = f"{html_body}\n{text_body}"

    # 公告日优先取链接里的日期（那是官网发布日），比邮件发送日准
    published = ""
    url = ""
    m = _PR_LINK.search(haystack)
    if m:
        stamp = m.group(1)
        published = f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:]}"
        url = m.group(0)

    mail_date = ""
    try:
        dt = parsedate_to_datetime(msg.get("Date"))
        if dt:
            mail_date = dt.date().isoformat()
    except (TypeError, ValueError):
        mail_date = ""
    published = published or mail_date

    if not url:
        # 没有详情页链接（例如「统计数字已更新」这类通知）——
        # 用主题哈希做锚点，保证同一条通知重复抓到时 URL 稳定、不会重复入库
        anchor = hashlib.sha256(subject.encode("utf-8")).hexdigest()[:10]
        url = (f"https://www.ia.org.hk/en/infocenter/press_releases.html#mail-{anchor}")

    message_id = (msg.get("Message-ID") or "").strip()
    return {
        "title": subject[:400],
        "url": url,
        "published_at": published,
        "summary": _summary(plain),
        "payload": {
            "transport": "email",
            "message_id": message_id,
            "from": _decode(msg.get("From") or ""),
            "date": (msg.get("Date") or "").strip(),
            "subject": subject,
            "press_release_link": m.group(0) if m else "",
        },
    }


# ------------------------------------------------------------------ 取信
def _since(day_to: str, backfill_days: int) -> str:
    from datetime import date, timedelta

    start = date.fromisoformat(day_to) - timedelta(days=max(backfill_days, 1))
    # IMAP 只认 dd-Mon-YYYY，且月份必须是英文缩写，不能用 strftime("%b")（受 locale 影响）
    months = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
              "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    return f"{start.day:02d}-{months[start.month - 1]}-{start.year}"


def _search(box: imaplib.IMAP4_SSL, folder: str, sender: str, since: str) -> list[bytes]:
    try:
        st, _ = box.select(folder, readonly=True)
    except imaplib.IMAP4.error:
        return []
    if st != "OK":
        return []
    # 参数分开传，imaplib 负责拼接；FROM 的值要带引号才能按域匹配
    st, data = box.search(None, "FROM", f'"{sender}"', "SINCE", since)
    if st != "OK" or not data or not data[0]:
        return []
    return data[0].split()


def fetch_ia_mail(day_to: str, *, backfill_days: int = BACKFILL_DAYS) -> list[dict]:
    """拉取 from:<sender> 的邮件并解析。失败抛 MailUnavailable，文案直接给下一步动作。"""
    c = conf()
    if not c["user"] or not c["password"]:
        raise MailUnavailable(
            "未配置邮箱凭证：在 .env 填 INTEL_MAIL_USER 与 INTEL_MAIL_PASS 后重启。"
            "INTEL_MAIL_PASS 需为 Google「应用专用密码」（16 位），不是账号登录密码"
        )

    try:
        box = imaplib.IMAP4_SSL(c["host"], c["port"], timeout=25)
    except OSError as e:
        raise MailUnavailable(f"连不上邮件服务器 {c['host']}:{c['port']}：{e}") from e

    try:
        try:
            box.login(c["user"], c["password"])
        except imaplib.IMAP4.error as e:
            detail = str(e)
            if "APPLICATION-SPECIFIC" in detail.upper():
                raise MailUnavailable(
                    "Gmail 拒绝登录：需要「应用专用密码」（16 位）。"
                    "账号登录密码不能用于 IMAP，请在 myaccount.google.com/apppasswords 生成后填入 INTEL_MAIL_PASS"
                ) from e
            raise MailUnavailable(f"邮箱认证失败：{detail[:180]}") from e

        since = _since(day_to, backfill_days)
        folders = [c["folder"]] + [f for f in FALLBACK_FOLDERS if f != c["folder"]]
        nums: list[bytes] = []
        used_folder = c["folder"]
        for folder in folders:
            nums = _search(box, folder, c["sender"], since)
            if nums:
                used_folder = folder
                break

        if not nums:
            raise MailUnavailable(
                f"邮箱（{c['user']}）内没有来自 {c['sender']} 的邮件。"
                "请先到 ia.org.hk/en/subscribe.php 勾选 Press Releases 完成订阅，"
                "并点击确认邮件里的链接（验证码需人工填写，程序无法代填）"
            )

        out: list[dict] = []
        for num in nums[-MAX_MAILS:]:
            st, payload = box.fetch(num, "(RFC822)")
            if st != "OK" or not payload or not isinstance(payload[0], tuple):
                continue
            item = parse_message(payload[0][1])
            if not item:
                continue
            # SINCE 只精确到日，且无法限制上界，这里按公告日再收一次口
            if item["published_at"] and item["published_at"] > day_to:
                continue
            item["payload"]["folder"] = used_folder
            out.append(item)
        return out
    finally:
        try:
            box.logout()
        except Exception:
            pass
