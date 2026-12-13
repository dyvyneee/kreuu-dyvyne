"""Tell the KREUU team about new sign-ups, waitlist joins, feedback and support escalations.

Two channels, both optional and both run in the background so a slow mail server
never slows down the website:
- Email to hello@kreuu.org through Spacemail SMTP (mail.spacemail.com:465, SSL).
  Needs SMTP_PASSWORD in Railway; without it, email is simply skipped.
- A Google Sheet, through a tiny Apps Script web app (SHEETS_WEBHOOK_URL). See ADMIN.md.

Everything is also saved in the database and shown on the private /admin page.
"""
from __future__ import annotations

import json
import logging
import smtplib
import ssl
import threading
import urllib.request
from datetime import datetime, timezone
from email.message import EmailMessage

from app.core.config import Settings

log = logging.getLogger("kreuu.notify")

TITLES = {
    "waitlist": "New waitlist sign-up",
    "partner": "New partnership request",
    "feedback": "New feedback / review",
    "setup": "New group set up KREUU",
    "user": "New account registered",
    "support": "Support request needs a human",
    "settings": "A group changed KREUU's settings",
    "connected": "KREUU joined a group",
}
SKIP_FIELDS = {"password", "password_hash"}


class Notifier:
    def __init__(self, settings: Settings):
        self.s = settings
        self.sent: list[dict] = []          # last events, handy for tests and /admin

    @property
    def email_on(self) -> bool:
        return bool(self.s.smtp_password and self.s.smtp_user and self.s.notify_email)

    @property
    def sheet_on(self) -> bool:
        return self.s.sheets_webhook_url.startswith("https://")

    def event(self, kind: str, data: dict, background: bool = True) -> None:
        clean = {k: v for k, v in data.items() if k not in SKIP_FIELDS}
        record = {"kind": kind, "at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), **clean}
        self.sent = (self.sent + [record])[-50:]
        if not (self.email_on or self.sheet_on):
            return
        if background:
            threading.Thread(target=self._deliver, args=(kind, record), daemon=True).start()
        else:
            self._deliver(kind, record)

    def _deliver(self, kind: str, record: dict) -> None:
        if self.email_on:
            try:
                self._email(kind, record)
            except Exception as exc:  # never break sign-ups because email failed
                log.warning("email notification failed: %s", exc)
        if self.sheet_on:
            try:
                self._sheet(record)
            except Exception as exc:
                log.warning("sheet notification failed: %s", exc)

    def _email(self, kind: str, record: dict) -> None:
        msg = EmailMessage()
        msg["Subject"] = f"[KREUU] {TITLES.get(kind, kind)}"
        msg["From"] = f"KREUU <{self.s.smtp_user}>"
        msg["To"] = self.s.notify_email
        if record.get("email") and "@" in str(record["email"]):
            msg["Reply-To"] = str(record["email"])
        lines = [f"{k.replace('_', ' ').title()}: {_text(v)}" for k, v in record.items() if k != "kind"]
        msg.set_content(TITLES.get(kind, kind) + "\n\n" + "\n".join(lines) +
                        f"\n\nSee everything at {self.s.public_base_url.rstrip('/')}/admin")
        self._smtp_send(msg)

    def mail_person(self, to: str, subject: str, body: str, background: bool = True) -> bool:
        """Email someone directly (e.g. their private dashboard link). False if email isn't set up."""
        if not self.email_on:
            return False

        def send():
            try:
                msg = EmailMessage()
                msg["Subject"], msg["From"], msg["To"] = subject, f"KREUU <{self.s.smtp_user}>", to
                msg["Reply-To"] = self.s.notify_email
                msg.set_content(body)
                self._smtp_send(msg)
            except Exception as exc:
                log.warning("email to person failed: %s", exc)
        threading.Thread(target=send, daemon=True).start() if background else send()
        return True

    def _smtp_send(self, msg: EmailMessage) -> None:
        ctx = ssl.create_default_context()
        if self.s.smtp_port == 465:
            with smtplib.SMTP_SSL(self.s.smtp_host, self.s.smtp_port, context=ctx, timeout=20) as smtp:
                smtp.login(self.s.smtp_user, self.s.smtp_password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(self.s.smtp_host, self.s.smtp_port, timeout=20) as smtp:
                smtp.starttls(context=ctx)
                smtp.login(self.s.smtp_user, self.s.smtp_password)
                smtp.send_message(msg)

    def _sheet(self, record: dict) -> None:
        body = json.dumps({k: _text(v) for k, v in record.items()}).encode()
        req = urllib.request.Request(self.s.sheets_webhook_url, data=body, method="POST",
                                     headers={"content-type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            resp.read(200)


def _text(v) -> str:
    if isinstance(v, (list, tuple)):
        return ", ".join(map(str, v))
    if isinstance(v, dict):
        return json.dumps(v, ensure_ascii=False)
    return str(v)
