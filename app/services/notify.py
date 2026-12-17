"""Send KREUU's emails (sign-in codes, "KREUU joined" notices) and tell the team about sign-ups.

Email goes out through, in this order of preference:
- Resend's email API (RESEND_API_KEY), or Brevo's email API (BREVO_API_KEY). These use
  HTTPS, which works on Railway. Railway blocks SMTP (ports 25/465/587) on Free, Trial and
  Hobby plans, so plain mail-server sending silently fails there.
- Spacemail SMTP (SMTP_PASSWORD), for hosts that allow it.
The last error is remembered and shown on /health and the team site.
- A Google Sheet, through a tiny Apps Script web app (SHEETS_WEBHOOK_URL). See ADMIN.md.

Everything is also saved in the database and shown on the private /admin page.
"""
from __future__ import annotations

import json
import logging
import smtplib
import ssl
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.message import EmailMessage

from app.core.config import Settings

log = logging.getLogger("kreuu.notify")

TITLES = {
    "error": "Something broke (KREUU error alert)",
    "waitlist": "New waitlist sign-up",
    "partner": "New partnership request",
    "feedback": "New feedback / review",
    "setup": "New group set up KREUU",
    "user": "New account registered",
    "support": "Support request needs a human",
    "settings": "A group changed KREUU's settings",
    "connected": "KREUU joined a group",
    "setup_problem": "⚠️ Someone got stuck setting KREUU up",
}
SKIP_FIELDS = {"password", "password_hash"}


class Notifier:
    def __init__(self, settings: Settings):
        self.s = settings
        self.sent: list[dict] = []          # last events, handy for tests and /admin

    last_error: str = ""
    last_ok: float = 0.0

    @property
    def provider(self) -> str:
        if self.s.resend_api_key:
            return "resend"
        if self.s.brevo_api_key:
            return "brevo"
        if self.s.smtp_password and self.s.smtp_user:
            return "smtp"
        return ""

    @property
    def email_on(self) -> bool:
        return bool(self.provider and self.s.notify_email)

    def email_state(self) -> str:
        p = self.provider
        if not p:
            return "off"
        name = {"resend": "Resend API", "brevo": "Brevo API", "smtp": "SMTP"}[p]
        if self.last_error:
            return f"on ({name}), but the last email failed: {self.last_error}"
        return f"on ({name})" + (" · last email sent OK" if self.last_ok else "")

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
        msg["From"] = f"KREUU <{self.s.email_from}>"
        msg["To"] = self.s.notify_email
        if record.get("email") and "@" in str(record["email"]):
            msg["Reply-To"] = str(record["email"])
        lines = [f"{k.replace('_', ' ').title()}: {_text(v)}" for k, v in record.items() if k != "kind"]
        msg.set_content(TITLES.get(kind, kind) + "\n\n" + "\n".join(lines) +
                        f"\n\nSee everything at {self.s.public_base_url.rstrip('/')}/admin")
        self._send(msg)

    def mail_person(self, to: str, subject: str, body: str, background: bool = True) -> bool:
        """Email someone directly (sign-in code, "KREUU joined"). With background=False it waits
        and returns False if the email couldn't be sent, so the website can say so honestly."""
        if not self.email_on:
            return False

        def send() -> bool:
            try:
                msg = EmailMessage()
                msg["Subject"], msg["From"], msg["To"] = subject, f"KREUU <{self.s.email_from}>", to
                msg["Reply-To"] = self.s.notify_email
                msg.set_content(body)
                self._send(msg)
                return True
            except Exception as exc:
                log.warning("email to person failed: %s", exc)
                return False
        if background:
            threading.Thread(target=send, daemon=True).start()
            return True
        return send()

    def _send(self, msg: EmailMessage) -> None:
        """Deliver one email through whichever service is set up. Raises on failure."""
        try:
            p = self.provider
            if p == "resend":
                self._api("https://api.resend.com/emails", {"authorization": f"Bearer {self.s.resend_api_key}"}, {
                    "from": msg["From"], "to": [msg["To"]], "subject": msg["Subject"],
                    "text": msg.get_content(), **({"reply_to": msg["Reply-To"]} if msg["Reply-To"] else {})})
            elif p == "brevo":
                self._api("https://api.brevo.com/v3/smtp/email", {"api-key": self.s.brevo_api_key}, {
                    "sender": {"name": "KREUU", "email": self.s.email_from}, "to": [{"email": msg["To"]}],
                    "subject": msg["Subject"], "textContent": msg.get_content(),
                    **({"replyTo": {"email": msg["Reply-To"]}} if msg["Reply-To"] else {})})
            else:
                self._smtp_send(msg)
        except Exception as exc:
            self.last_error = _why(exc, self.provider)
            raise
        self.last_error, self.last_ok = "", time.time()

    @staticmethod
    def _api(url: str, headers: dict, payload: dict) -> None:
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                     headers={"content-type": "application/json", "accept": "application/json",
                                              "user-agent": "KREUU (https://kreuu.org)", **headers})
        with urllib.request.urlopen(req, timeout=20) as resp:
            resp.read(500)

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


def _why(exc: Exception, provider: str) -> str:
    """A short, safe explanation of a failed email (never includes keys or passwords)."""
    if isinstance(exc, urllib.error.HTTPError):
        try:
            detail = json.loads(exc.read().decode() or "{}")
            detail = detail.get("message") or detail.get("code") or ""
        except Exception:
            detail = ""
        hint = {401: "the API key is wrong", 403: "the sending address or domain isn't verified yet",
                422: "the sending address isn't verified yet", 429: "the daily sending limit was reached"}.get(exc.code, "")
        return f"{provider} said {exc.code}" + (f": {hint}" if hint else "") + (f" ({str(detail)[:120]})" if detail else "")
    if provider == "smtp" and isinstance(exc, (OSError, TimeoutError)):
        return ("can't reach the mail server. Railway blocks SMTP on Free/Hobby plans; "
                "set RESEND_API_KEY or BREVO_API_KEY instead")
    return f"{type(exc).__name__}: {str(exc)[:120]}"


def _text(v) -> str:
    if isinstance(v, (list, tuple)):
        return ", ".join(map(str, v))
    if isinstance(v, dict):
        return json.dumps(v, ensure_ascii=False)
    return str(v)
