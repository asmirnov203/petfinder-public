import smtplib
import ssl
import threading
import time
from collections import deque
from email.message import EmailMessage

import requests

import config
import i18n


# Gmail (a free account) sends about 500 mails a day; past that it refuses every mail for about a day and may lock
# the account. The site stays under it: "a similar animal appeared" alerts (bulk) stop at MAIL_BULK_PER_DAY, so the
# rest of the budget is kept for mails someone is waiting for (their link, "contacts are open"); all mail stops at
# MAIL_PER_DAY. Counted in memory (a restart starts from zero, so the limits stay well below Gmail's).
_mail_sent: deque = deque()
_mail_lock = threading.Lock()
_alerted: dict[str, float] = {}


def _mail_budget(bulk: bool) -> tuple[bool, int]:
    """(may send, mails sent in the last 24 hours); counts the mail when it may be sent."""
    with _mail_lock:
        now = time.time()
        while _mail_sent and _mail_sent[0] < now - 86400:
            _mail_sent.popleft()
        if len(_mail_sent) >= (config.MAIL_BULK_PER_DAY if bulk else config.MAIL_PER_DAY):
            return False, len(_mail_sent)
        _mail_sent.append(now)
        return True, len(_mail_sent)


def admin_once(key: str, every: float = 3600, **kw):
    """admin(), but one alert of this kind per `every` seconds (a mail outage must not send one per mail)."""
    with _mail_lock:
        now = time.time()
        if now - _alerted.get(key, 0) < every:
            return
        _alerted[key] = now
    admin(key, **kw)


def send_email(to: str, subject: str, body: str, bulk: bool = False):
    """Fire-and-forget e-mail. Silently skipped when SMTP is not configured.
    bulk: a match alert, the first to be dropped near the daily limit (the person still sees it on their page)."""
    if not (config.SMTP_HOST and to):
        return
    ok, n = _mail_budget(bulk)
    if not ok:
        print(f"[email] daily limit: {'match alert' if bulk else 'mail'} not sent ({n} in 24 h)", flush=True)
        admin_once("adm_mail_bulk_off" if bulk else "adm_mail_off", every=6 * 3600, n=n)
        return

    def _send():
        try:
            msg = EmailMessage()
            msg["From"] = config.SMTP_FROM
            msg["To"] = to
            msg["Subject"] = subject
            msg.set_content(body)
            with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=20) as s:
                # with no context smtplib does NOT check the server's certificate: anyone on the way could read
                # the SMTP password and the private links in the mail
                s.starttls(context=ssl.create_default_context())
                if config.SMTP_USER:
                    s.login(config.SMTP_USER, config.SMTP_PASSWORD)
                s.send_message(msg)
        except Exception as e:  # no message text: it may hold the recipient's address
            print(f"[email] failed: {type(e).__name__} {getattr(e, 'smtp_code', '')}", flush=True)
            admin_once("adm_mail_failed")

    threading.Thread(target=_send, daemon=True).start()


def send_telegram(chat_id, text: str):
    """Fire-and-forget Telegram message. Silently skipped when the bot is not configured."""
    if not (config.TELEGRAM_BOT_TOKEN and chat_id):
        return

    def _send():
        try:
            requests.post(f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage",
                          json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True}, timeout=20)
        except Exception as e:
            print(f"[telegram] failed: {type(e).__name__}", flush=True)  # the error text holds the bot token

    threading.Thread(target=_send, daemon=True).start()


def tell(report, subject: str, body: str, bulk: bool = False, email: bool = True):
    """Reach the author of a report by every channel they gave: e-mail and/or Telegram.
    bulk: a match alert (see send_email); email=False: Telegram only."""
    if not report:
        return
    if email:
        send_email(report["contact_email"], subject, body, bulk=bulk)
    send_telegram(report["tg_chat_id"], f"{subject}\n\n{body}")


_admin_sent: deque = deque()
_admin_lock = threading.Lock()


def admin(key: str, **kw):
    """Alert the site's admins in Telegram (config.ADMIN_TG_CHAT_IDS) in config.ADMIN_LANG. Only what happened and
    report numbers, never message texts or contacts. At most ADMIN_ALERTS_PER_HOUR; the last one says so."""
    if not (config.TELEGRAM_BOT_TOKEN and config.ADMIN_TG_CHAT_IDS):
        return
    with _admin_lock:
        now = time.time()
        while _admin_sent and _admin_sent[0] < now - 3600:
            _admin_sent.popleft()
        if len(_admin_sent) > config.ADMIN_ALERTS_PER_HOUR:
            return
        _admin_sent.append(now)
        if len(_admin_sent) > config.ADMIN_ALERTS_PER_HOUR:
            key, kw = "adm_too_many", {}
    lang = config.ADMIN_LANG
    text = i18n.t(lang, key, **kw) + f"\n{config.BASE_URL}/admin"
    for chat_id in config.ADMIN_TG_CHAT_IDS:
        send_telegram(chat_id, text)
