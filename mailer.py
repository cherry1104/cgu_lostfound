"""SMTP 寄信模組（只用 Python 內建 smtplib）。

環境變數（請寫在 .env）：
    SMTP_HOST       例：smtp.gmail.com（未設定時不寄信，只寫入通知紀錄）
    SMTP_PORT       587（STARTTLS）或 465（SSL）
    SMTP_USER       登入帳號
    SMTP_PASSWORD   登入密碼／Gmail 應用程式密碼
    SMTP_FROM       寄件地址，未設定時使用 SMTP_USER
    SMTP_FROM_NAME  寄件人顯示名稱，預設 CGU LostFound+
    SMTP_SECURITY   starttls（預設）／ssl／none
    SMTP_TIMEOUT    連線逾時秒數，預設 15

    BREVO_API_KEY   選填。設定後改用 Brevo 的 HTTPS API 寄信（不走 SMTP port），
                    適合 Render 等擋 SMTP 的免費主機；寄件地址沿用 SMTP_FROM。
"""
import os
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path

from dotenv import load_dotenv

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env", interpolate=False)

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")


def is_valid_email(value):
    """判斷字串是否為合法 Email（只接受單一地址，避免標頭注入）。"""
    if not value or len(value) > 150:
        return False
    return bool(EMAIL_RE.fullmatch(value.strip()))


def smtp_configured():
    return bool(os.environ.get("SMTP_HOST", "").strip() or os.environ.get("BREVO_API_KEY", "").strip())


def _send_via_brevo(to, subject, body, sender, sender_name, timeout):
    import json
    import urllib.error
    import urllib.request
    payload = {"sender": {"name": sender_name, "email": sender}, "to": [{"email": to}],
               "subject": subject, "textContent": body}
    req = urllib.request.Request(
        "https://api.brevo.com/v3/smtp/email", data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"api-key": os.environ["BREVO_API_KEY"].strip(), "Content-Type": "application/json",
                 "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if 200 <= resp.status < 300:
                return True, "已寄出（Brevo）"
            return False, f"Brevo 回應 {resp.status}"
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        return False, f"Brevo 寄信失敗 HTTP {exc.code}: {detail}"
    except OSError as exc:
        return False, f"Brevo 連線失敗：{exc}"[:300]


def send_email(to, subject, body, html=None):
    """真正寄出一封信。

    回傳 (ok, info)：ok 為 True 代表 SMTP 伺服器已接受信件；
    info 為說明文字，失敗時是錯誤原因，會被記錄到 Notification 資料表。
    """
    to = (to or "").strip()
    if not is_valid_email(to):
        return False, "收件者不是合法 Email"

    host = os.environ.get("SMTP_HOST", "").strip()
    use_brevo = bool(os.environ.get("BREVO_API_KEY", "").strip())
    if not host and not use_brevo:
        return False, "尚未設定 SMTP_HOST 或 BREVO_API_KEY，未實際寄出"

    port = int(os.environ.get("SMTP_PORT", "587"))
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASSWORD", "")
    sender = os.environ.get("SMTP_FROM", "").strip() or user
    sender_name = os.environ.get("SMTP_FROM_NAME", "CGU LostFound+").strip()
    security = os.environ.get("SMTP_SECURITY", "starttls").strip().lower()
    timeout = float(os.environ.get("SMTP_TIMEOUT", "15"))

    if not is_valid_email(sender):
        return False, "SMTP_FROM／SMTP_USER 不是合法寄件地址"

    # 主旨與內文不可含換行注入
    subject = " ".join((subject or "CGU LostFound+ 通知").splitlines())

    if use_brevo:
        return _send_via_brevo(to, subject, body, sender, sender_name, timeout)

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((sender_name, sender))
    msg["To"] = to
    msg["Message-ID"] = make_msgid(domain=sender.split("@", 1)[1])
    msg.set_content(body, charset="utf-8")
    if html:
        msg.add_alternative(html, subtype="html", charset="utf-8")

    context = ssl.create_default_context()
    try:
        if security == "ssl":
            server = smtplib.SMTP_SSL(host, port, timeout=timeout, context=context)
        else:
            server = smtplib.SMTP(host, port, timeout=timeout)
        with server:
            server.ehlo()
            if security == "starttls":
                server.starttls(context=context)
                server.ehlo()
            if user and password:
                server.login(user, password)
            refused = server.send_message(msg)
        if refused:
            return False, f"收件者被拒絕：{', '.join(refused)}"
        return True, "已寄出"
    except smtplib.SMTPAuthenticationError:
        return False, "SMTP 帳號或密碼錯誤（Gmail 請使用應用程式密碼）"
    except (smtplib.SMTPException, OSError, ssl.SSLError) as exc:
        return False, f"寄信失敗：{type(exc).__name__}: {exc}"[:500]
