"""Verified KREUU accounts: sign up and sign in with a 6-digit code sent to your email.

- No passwords to forget or leak. Owning the inbox is what proves who you are.
- Codes work for 10 minutes, once, and 5 wrong tries cancel them. Only a hash is stored.
- Signing in gives a session token (30 days for people, 12 hours for the KREUU team).
  Only a hash of it is stored, so a copy of the database can't be used to sign in.
- The team's admin site uses the same codes, but only for emails listed in KREUU_ADMIN_EMAILS.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import time

from app.services.website import FormError

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[a-z]{2,24}$", re.I)
CODE_MINUTES = 10
CODE_TRIES = 5
USER_DAYS = 30
ADMIN_HOURS = 12


def _hash(value: str) -> str:
    return hashlib.sha256(("kreuu-account:" + value).encode()).hexdigest()


def clean_email(email: str) -> str:
    email = (email or "").strip().lower()
    if not EMAIL_RE.match(email):
        raise FormError("Enter a valid email address.")
    return email


class AccountService:
    def __init__(self, store, notifier=None, admin_emails: list[str] | None = None):
        self.store, self.notifier = store, notifier
        self.admin_emails = {e.strip().lower() for e in (admin_emails or []) if e.strip()}
        self._asks: dict[str, list[float]] = {}

    def is_admin_email(self, email: str) -> bool:
        return email.lower() in self.admin_emails

    # ------------------------------------------------------------------ codes
    def _throttle(self, email: str, visitor: str) -> None:
        now = time.time()
        for who in (email, "ip:" + visitor):
            recent = [t for t in self._asks.get(who, []) if now - t < 3600]
            if len(recent) >= 6:
                raise FormError("Too many codes asked for. Check your inbox (and spam), or try again in an hour.")
            self._asks[who] = recent + [now]

    def send_code(self, email: str, visitor: str = "", purpose: str = "user") -> dict:
        email = clean_email(email)
        if not (self.notifier and self.notifier.email_on):
            raise FormError("We can't send codes right now. Please try again later, or email hello@kreuu.org.")
        self._throttle(email, visitor)
        if purpose == "admin" and not self.is_admin_email(email):
            # Same answer as a real admin, so the admin site doesn't reveal who's on the team.
            return {"ok": True, "message": f"We've sent a 6-digit code to {email}."}
        code = f"{secrets.randbelow(10 ** 6):06d}"
        self.store.save_email_code(f"{purpose}:{email}", _hash(f"{purpose}:{email}:{code}"),
                                   int(time.time()) + CODE_MINUTES * 60)
        what = "the KREUU team site" if purpose == "admin" else "KREUU"
        sent = self.notifier.mail_person(
            email, f"{code} is your KREUU code",
            f"Your code for {what} is:\n\n    {code}\n\nIt works for {CODE_MINUTES} minutes and only once.\n\n"
            "Didn't ask for this? Ignore this email; nobody can get in without the code.\n\nKREUU · hello@kreuu.org",
            background=False)   # wait, so we can say honestly if it didn't go out
        if not sent:
            self.store.delete_email_code(f"{purpose}:{email}")
            raise FormError("We couldn't send your code just now. Please try again in a few minutes, "
                            "or email hello@kreuu.org.")
        return {"ok": True, "message": f"We've sent a 6-digit code to {email}."}

    def verify(self, email: str, code: str, purpose: str = "user") -> dict:
        email = clean_email(email)
        code = re.sub(r"\D", "", code or "")
        slot = f"{purpose}:{email}"
        rec = self.store.email_code(slot)
        wrong = FormError("That code isn't right. Check the latest email from KREUU, or ask for a new code.")
        if not rec or len(code) != 6:
            raise wrong
        if rec["expires_at"] < time.time():
            self.store.delete_email_code(slot)
            raise FormError("That code has expired. Ask for a new one.")
        if rec["attempts"] >= CODE_TRIES:
            self.store.delete_email_code(slot)
            raise FormError("Too many wrong tries. Ask for a new code.")
        if not secrets.compare_digest(rec["code_hash"], _hash(f"{slot}:{code}")):
            self.store.bump_code_attempts(slot)
            raise wrong
        self.store.delete_email_code(slot)
        if purpose == "admin":
            if not self.is_admin_email(email):
                raise wrong
            return self._session(email, "admin", ADMIN_HOURS * 3600)
        if self.store.touch_account(email) and self.notifier:
            self.notifier.event("user", {"email": email, "verified": "yes"})
        return self._session(email, "user", USER_DAYS * 86400)

    def _session(self, email: str, role: str, seconds: int) -> dict:
        token = secrets.token_urlsafe(32)
        self.store.add_session(_hash(token), email, role, int(time.time()) + seconds)
        return {"ok": True, "token": token, "email": email, "role": role, "expires_in": seconds}

    # ------------------------------------------------------------------ sessions
    def who(self, token: str, role: str = "user") -> dict | None:
        """The signed-in person for this token, or None. Admin tokens only work as admin."""
        if not token or len(token) < 20:
            return None
        s = self.store.session(_hash(token))
        if not s or s["role"] != role:
            return None
        if role == "admin" and not self.is_admin_email(s["email"]):
            return None   # removed from the team list: access ends straight away
        return s

    def sign_out(self, token: str) -> None:
        if token:
            self.store.end_session(_hash(token))
