"""The people's dashboard: change how KREUU behaves in your group after setting it up.

No passwords. Every setup gets a private manage link (a long random key). The website
keeps it in the browser, and anyone can have their links emailed to the address they
signed up with. Only that inbox can receive them, so only the person who set KREUU up
(or whoever they share the link with) can change their group's settings.

Keys are stored hashed, so a leaked database can't be used to change anyone's group.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import time
from dataclasses import replace
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.ai import personas
from app.core.store.sql import SQLStore
from app.services.website import FormError, settings_from_setup

REPLY_MODES = {"mention": "Only when mentioned",
               "smart": "Smart: joins in to help",
               "always": "To every message"}
LENGTHS = {"": "Personality default", "short": "Short", "medium": "Medium", "detailed": "Detailed"}
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[a-z]{2,24}$", re.I)


def key_hash(key: str) -> str:
    return hashlib.sha256(("kreuu-manage:" + (key or "")).encode()).hexdigest()


class ManageService:
    def __init__(self, store: SQLStore, website, notifier=None, daily_group_limit: int = 0,
                 removed_days: int = 30):
        self.store, self.website, self.notifier = store, website, notifier
        self.daily_group_limit = daily_group_limit
        self.removed_days = removed_days
        self._email_asks: dict[str, list[float]] = {}

    # ---------------------------------------------------------------- keys
    def new_key(self, setup_id: str) -> str:
        key = secrets.token_urlsafe(24)
        self.store.add_manage_key(key_hash(key), setup_id)
        return key

    def link(self, key: str) -> str:
        return f"{self.website.base}/#/dashboard?k={key}"

    def _setup(self, key: str) -> dict:
        sid = self.store.setup_for_key(key_hash(key)) if key and len(key) >= 20 else ""
        s = self.store.get_setup(sid) if sid else None
        if not s:
            raise FormError("That dashboard link isn't valid. Ask for a new one with your email below.")
        return s

    # ---------------------------------------------------------------- read
    def view(self, key: str) -> dict:
        s = self._setup(key)
        d = s["data"]
        connected = s["status"] == "connected" and bool(s["group_key"])
        g = self.store.get_settings(s["group_key"]) if connected else settings_from_setup("", d, s["id"])
        p = personas.get(g.persona)
        out = {
            "setup_id": s["id"], "app": s["platform"], "status": s["status"],
            "group_name": d.get("group_name", ""), "connected_to": d.get("connected_name", ""),
            "settings": {"persona": p.key, "reply_mode": g.reply_mode, "length": g.length or "",
                         "suggest_decisions": g.suggest_decisions, "challenge_ideas": g.challenge_ideas,
                         "memory_enabled": g.memory_enabled, "language": g.language or "",
                         "timezone": g.timezone or "Africa/Lagos", "notes": d.get("notes", "")},
            "persona": {"name": p.name, "emoji": p.emoji, "tagline": p.tagline},
            "reply_modes": REPLY_MODES, "lengths": LENGTHS,
            "add_url": self.website.links(s["id"], s["platform"]).get("app_url", ""),
        }
        if connected:
            day = time.strftime("%Y-%m-%d", time.gmtime())
            try:
                from datetime import datetime
                day = datetime.now(ZoneInfo(g.timezone or "Africa/Lagos")).strftime("%Y-%m-%d")
            except (ZoneInfoNotFoundError, ValueError):
                pass
            used, _ = self.store.usage(s["group_key"], day)
            out["stats"] = {"replies_today": used, "daily_limit": self.daily_group_limit,
                            "messages_remembered": self.store.count_messages(s["group_key"]),
                            "decisions": len(self.store.decisions(s["group_key"]))}
            removed = next((r for r in self.store.removed_groups() if r["group_key"] == s["group_key"]), None)
            if removed:
                out["status"] = "removed"
                out["delete_after"] = removed["delete_after"]
        return out

    # ---------------------------------------------------------------- change
    def update(self, key: str, changes: dict) -> dict:
        s = self._setup(key)
        if s["status"] == "deleted":
            raise FormError("This group's data was deleted after KREUU was removed. Set KREUU up again to start fresh.")
        c = changes or {}
        d = dict(s["data"])
        clean: dict = {}
        if "persona" in c:
            p = personas.PERSONAS.get(str(c["persona"]))
            if not p:
                raise FormError("Pick one of KREUU's personalities.")
            clean["persona"] = d["persona"] = p.key
        if "reply_mode" in c:
            if c["reply_mode"] not in REPLY_MODES:
                raise FormError("Choose when KREUU should reply.")
            clean["reply_mode"] = c["reply_mode"]
            d["speak"] = c["reply_mode"]
        if "length" in c:
            if c["length"] not in LENGTHS:
                raise FormError("Choose a reply length.")
            clean["length"] = c["length"]
        for flag in ("suggest_decisions", "challenge_ideas", "memory_enabled"):
            if flag in c:
                clean[flag] = bool(c[flag])
        if "memory_enabled" in c:
            d["memory"] = bool(c["memory_enabled"])
        if "language" in c:
            clean["language"] = re.sub(r"[^\w\s\-()]", "", str(c["language"]))[:30].strip()
        if "timezone" in c:
            tz = str(c["timezone"]).strip()[:60]
            try:
                ZoneInfo(tz)
            except (ZoneInfoNotFoundError, ValueError):
                raise FormError("That time zone isn't recognised. Try something like Africa/Lagos.") from None
            clean["timezone"] = tz
        if "notes" in c:
            d["notes"] = str(c["notes"]).strip()[:500]
        if "group_name" in c:
            name = str(c["group_name"]).strip()[:100]
            if not name:
                raise FormError("Give your group a name.")
            d["group_name"] = clean["group_name"] = name

        self.store.update_setup_data(s["id"], d)
        if s["status"] == "connected" and s["group_key"]:
            current = self.store.get_settings(s["group_key"])
            base_note = settings_from_setup(s["group_key"], d, s["id"]).custom_instructions
            notes = d.get("notes", "")
            clean["custom_instructions"] = (base_note + (" Notes from the group: " + notes if notes else "")).strip()
            self.store.save_settings(replace(current, **clean))
        if self.notifier:
            self.notifier.event("settings", {"email": d.get("email", ""), "group": d.get("group_name", ""),
                                             "changed": ", ".join(sorted(c.keys()))})
        return self.view(key)

    def forget(self, key: str) -> dict:
        """Clear KREUU's memory of the group (chat, files, decisions, tasks). Settings stay."""
        s = self._setup(key)
        if s["status"] != "connected" or not s["group_key"]:
            raise FormError("KREUU isn't in a group yet, so there's nothing to clear.")
        gk = s["group_key"]
        counts = {"messages": self.store.clear_messages(gk), "decisions": self.store.clear_decisions(gk),
                  "action_items": self.store.clear_action_items(gk)}
        return {"ok": True, "cleared": counts}

    # ---------------------------------------------------------------- email code sign-in
    CODE_MINUTES = 10
    CODE_TRIES = 5

    def _throttle(self, email: str, visitor: str) -> None:
        now = time.time()
        for who in (email, "ip:" + visitor):
            recent = [t for t in self._email_asks.get(who, []) if now - t < 3600]
            if len(recent) >= 5:
                raise FormError("Too many codes asked for. Check your inbox (and spam), or try again in an hour.")
            self._email_asks[who] = recent + [now]

    def send_code(self, email: str, visitor: str = "") -> dict:
        """Email a 6-digit sign-in code. Same answer whether or not the email has set KREUU up."""
        email = (email or "").strip().lower()
        if not EMAIL_RE.match(email):
            raise FormError("Enter the email you used when setting up KREUU.")
        if not (self.notifier and self.notifier.email_on):
            return {"ok": True, "email_off": True,
                    "message": "Sign-in codes aren't switched on yet. Email hello@kreuu.org and the team will help."}
        self._throttle(email, visitor)
        if self.store.setups_for_email(email):
            code = f"{secrets.randbelow(10**6):06d}"
            self.store.save_email_code(email, key_hash(email + ":" + code), int(time.time()) + self.CODE_MINUTES * 60)
            self.notifier.mail_person(
                email, f"{code} is your KREUU code",
                f"Your KREUU sign-in code is:\n\n    {code}\n\nIt works for {self.CODE_MINUTES} minutes. "
                "Type it on the KREUU website to manage your groups.\n\n"
                "Didn't ask for this? You can ignore this email; nobody can sign in without the code.\n\n"
                "KREUU · hello@kreuu.org")
        return {"ok": True, "message": "If that email has set up KREUU, we've sent it a 6-digit code."}

    def verify_code(self, email: str, code: str) -> dict:
        """Right code: hand back a private key for every group this email set up."""
        email = (email or "").strip().lower()
        code = re.sub(r"\D", "", code or "")
        rec = self.store.email_code(email)
        wrong = FormError("That code isn't right. Check the latest email from KREUU, or ask for a new code.")
        if not rec or len(code) != 6:
            raise wrong
        if rec["expires_at"] < time.time():
            self.store.delete_email_code(email)
            raise FormError("That code has expired. Ask for a new one.")
        if rec["attempts"] >= self.CODE_TRIES:
            self.store.delete_email_code(email)
            raise FormError("Too many wrong tries. Ask for a new code.")
        if not secrets.compare_digest(rec["code_hash"], key_hash(email + ":" + code)):
            self.store.bump_code_attempts(email)
            raise wrong
        self.store.delete_email_code(email)   # one use only
        keys = []
        for sid in self.store.setups_for_email(email)[:20]:
            s = self.store.get_setup(sid)
            if s and s["status"] != "deleted":
                keys.append(self.new_key(sid))
        return {"ok": True, "keys": keys}

    # ---------------------------------------------------------------- email links
    def email_links(self, email: str, visitor: str = "") -> dict:
        """Email fresh dashboard links for every group set up with this address.
        Always answers the same way, so nobody can use it to check who signed up."""
        email = (email or "").strip().lower()
        if not EMAIL_RE.match(email):
            raise FormError("Enter the email you used when setting up KREUU.")
        now = time.time()
        for who in (email, "ip:" + visitor):
            recent = [t for t in self._email_asks.get(who, []) if now - t < 3600]
            if len(recent) >= 3:
                raise FormError("We've already sent a few links. Check your inbox (and spam), or try again in an hour.")
            self._email_asks[who] = recent + [now]
        message = {"ok": True, "message": "If that email has set up KREUU, a link to your dashboard is on its way."}
        if not (self.notifier and self.notifier.email_on):
            message["email_off"] = True
            return message
        sids = self.store.setups_for_email(email)
        if sids:
            lines = []
            for sid in sids[:10]:
                s = self.store.get_setup(sid)
                if not s or s["status"] == "deleted":
                    continue
                name = s["data"].get("group_name") or "your group"
                lines.append(f"• {name} ({s['platform'].title()}): {self.link(self.new_key(sid))}")
            if lines:
                self.notifier.mail_person(
                    email, "Your KREUU dashboard",
                    "Hi!\n\nHere are your private links to change how KREUU behaves in your groups:\n\n"
                    + "\n".join(lines)
                    + "\n\nAnyone with a link can change that group's settings, so keep them to yourself."
                    "\n\nDidn't ask for this? You can ignore this email.\n\nKREUU · hello@kreuu.org")
        return message
