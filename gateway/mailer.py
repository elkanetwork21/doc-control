"""Notifikasi email lewat SMTP yang bisa diatur IT dari halaman administrator.

Pengiriman email selalu bersifat best-effort: kalau SMTP belum diatur atau
server menolak, alur permintaan/token tetap berjalan. Notifikasi dikirim di
thread terpisah supaya request HTTP tidak menunggu server SMTP.
"""
import smtplib
import ssl
import threading
from email.message import EmailMessage

SECURITY_MODES = ("starttls", "ssl", "none")
DEFAULT_PORT = 587


def _recipients(value):
    """Terima string/list, pisahkan dengan koma atau titik koma."""
    if isinstance(value, str):
        value = [value]
    out = []
    for item in value or []:
        for part in str(item).replace(";", ",").split(","):
            part = part.strip()
            if part:
                out.append(part)
    return out


def is_configured(settings):
    return bool((settings or {}).get("smtp_host", "").strip())


def send_email(settings, recipients, subject, body):
    """Kirim satu email. Return False bila SMTP belum diatur."""
    to = _recipients(recipients)
    if not to or not is_configured(settings):
        return False
    host = settings["smtp_host"].strip()
    try:
        port = int(settings.get("smtp_port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        port = DEFAULT_PORT
    security = (settings.get("smtp_security") or "starttls").strip().lower()
    if security not in SECURITY_MODES:
        security = "starttls"
    username = (settings.get("smtp_username") or "").strip()
    password = settings.get("smtp_password") or ""
    sender = (settings.get("smtp_from") or "").strip() or username \
        or "editgateway@localhost"

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = ", ".join(to)
    message.set_content(body)

    timeout = 20
    if security == "ssl":
        client = smtplib.SMTP_SSL(host, port, timeout=timeout,
                                  context=ssl.create_default_context())
    else:
        client = smtplib.SMTP(host, port, timeout=timeout)
    try:
        if security == "starttls":
            client.ehlo()
            client.starttls(context=ssl.create_default_context())
            client.ehlo()
        if username:
            client.login(username, password)
        client.send_message(message, to_addrs=to)
    finally:
        try:
            client.quit()
        except Exception:
            pass
    return True


def send_async(settings, recipients, subject, body, logger=print):
    """Kirim email di background; kegagalan dicatat dan tidak dilempar."""
    def worker():
        try:
            send_email(settings, recipients, subject, body)
        except Exception as exc:  # SMTP down / kredensial salah, dst.
            try:
                logger(f"[email] gagal mengirim '{subject}': {exc}")
            except Exception:
                pass

    thread = threading.Thread(target=worker, name="email-sender", daemon=True)
    thread.start()
