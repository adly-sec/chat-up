"""Email & Google Apps Script relay notification helpers."""
import json
import logging
import os
import smtplib
import ssl
import threading
import urllib.request
from email.message import EmailMessage

log = logging.getLogger("att.notify")


def send_email(c: dict, subject: str, body: str) -> bool:
    """Send plain-text email via Brevo API or Gmail SMTP. Never logs credentials."""
    to = c.get("supervisor_emails", [])
    if not to:
        return False
    try:
        if os.environ.get("BREVO_API_KEY"):
            payload = {
                "sender": {"email": c["sender_email"], "name": "Attendance"},
                "to": [{"email": e} for e in to],
                "subject": subject,
                "textContent": body,
            }
            req = urllib.request.Request(
                "https://api.brevo.com/v3/smtp/email",
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "api-key": os.environ["BREVO_API_KEY"],
                    "content-type": "application/json",
                },
            )
            urllib.request.urlopen(req, timeout=15).read()
            return True

        pw = os.environ.get("GMAIL_APP_PASSWORD")
        if not pw:
            log.warning("no email credentials configured")
            return False

        msg = EmailMessage()
        msg["From"] = c["sender_email"]
        msg["To"] = ", ".join(to)
        msg["Subject"] = subject
        msg.set_content(body)
        pw = pw.replace(" ", "")

        last = None
        for mode in ("ssl465", "tls587"):
            try:
                if mode == "ssl465":
                    smtp = smtplib.SMTP_SSL(
                        "smtp.gmail.com", 465, timeout=15, context=ssl.create_default_context()
                    )
                else:
                    smtp = smtplib.SMTP("smtp.gmail.com", 587, timeout=15)
                    smtp.ehlo()
                    smtp.starttls(context=ssl.create_default_context())
                    smtp.ehlo()
                try:
                    smtp.login(c["sender_email"], pw)
                    smtp.send_message(msg)
                finally:
                    try:
                        smtp.quit()
                    except Exception:
                        pass
                return True
            except Exception as exc:
                last = exc
                detail = str(exc)[:120] if "Authentication" in type(exc).__name__ else ""
                log.warning("smtp %s failed: %s %s", mode, type(exc).__name__, detail)
        if last:
            raise last
        return False
    except Exception as exc:
        log.warning("email failed: %s", type(exc).__name__)
        return False


def send_event(c: dict, name: str, kind: str, t: str, date: str, dist, acc, subject: str, body: str) -> bool:
    """Send structured event to Google Apps Script relay or fall back to direct email."""
    if os.environ.get("APPS_SCRIPT_URL"):
        try:
            payload = {
                "key": os.environ.get("APPS_SCRIPT_KEY", ""),
                "event": {
                    "name": name,
                    "status": kind,
                    "time": t,
                    "date": date,
                    "dist_m": dist,
                    "acc_m": acc,
                },
            }
            req = urllib.request.Request(
                os.environ["APPS_SCRIPT_URL"],
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "text/plain;charset=utf-8"},
            )
            out = urllib.request.urlopen(req, timeout=25).read().decode("utf-8", "ignore").strip()
            return out == "ok"
        except Exception as exc:
            log.warning("relay failed: %s", type(exc).__name__)
            return False
    return send_email(c, subject, body)


def has_notification_channel(c: dict) -> bool:
    """Check whether any email/relay notification channel is configured."""
    if os.environ.get("APPS_SCRIPT_URL"):
        return True
    if c.get("supervisor_emails") and (os.environ.get("BREVO_API_KEY") or os.environ.get("GMAIL_APP_PASSWORD")):
        return True
    return False


def dispatch_event(
    c: dict,
    *,
    record_id: str,
    on_result,
    name: str,
    kind: str,
    t: str,
    date: str,
    dist,
    acc,
    subject: str,
    body: str,
) -> tuple[bool, bool]:
    """Dispatch notification asynchronously by default (or synchronously if ATT_SYNC_EMAIL=1).

    Returns (sent_now, queued_async).
    """
    if not has_notification_channel(c):
        return False, False

    default_sync = "1" if os.environ.get("VERCEL") else "0"
    sync_mode = os.environ.get("ATT_SYNC_EMAIL", default_sync) == "1"
    if sync_mode:
        ok = send_event(c, name, kind, t, date, dist, acc, subject, body)
        on_result(record_id, ok)
        return ok, False

    def _worker():
        ok = send_event(c, name, kind, t, date, dist, acc, subject, body)
        try:
            on_result(record_id, ok)
        except Exception as exc:
            log.warning("emailed status update failed: %s", type(exc).__name__)

    threading.Thread(target=_worker, name=f"notify-{record_id[:8]}", daemon=True).start()
    return False, True
