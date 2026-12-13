"""Email notifications for KREUU website activity."""
from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage
from email.utils import parseaddr

from app.core.config import Settings

log = logging.getLogger("kreuu.notifications")


def notify_owner(settings: Settings, subject: str, details: str) -> bool:
    config = (settings.email_smtp_host, settings.email_smtp_username,
              settings.email_smtp_password, settings.email_from)
    if not all(config):
        log.warning("Email notification not sent: configure Resend SMTP variables in the host.")
        return False

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = settings.email_from
    message["To"] = settings.contact_email
    message.set_content(details)
    try:
        if settings.email_smtp_port == 465:
            with smtplib.SMTP_SSL(settings.email_smtp_host, settings.email_smtp_port, timeout=15) as smtp:
                smtp.login(settings.email_smtp_username, settings.email_smtp_password)
                smtp.send_message(message)
        else:
            with smtplib.SMTP(settings.email_smtp_host, settings.email_smtp_port, timeout=15) as smtp:
                smtp.starttls()
                smtp.login(settings.email_smtp_username, settings.email_smtp_password)
                smtp.send_message(message)
    except (OSError, smtplib.SMTPException) as exc:
        log.error("Email notification delivery failed (%s).", type(exc).__name__)
        return False
    return True
