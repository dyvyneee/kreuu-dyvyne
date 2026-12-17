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


def key_hash(key: str) -> str:
    return hashlib.sha256(("kreuu-manage:" + (key or "")).encode()).hexdigest()


class ManageService:
    def __init__(self, store: SQLStore, website, notifier=None, daily_group_limit: int = 0,
                 removed_days: int = 30):
        self.store, self.website, self.notifier = store, website, notifier
        self.daily_group_limit = daily_group_limit
        self.removed_days = removed_days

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
    # ---------------------------------------------------------------- signed-in owners
    def groups_for(self, email: str) -> list[dict]:
        out = []
        for sid in self.store.setups_for_email(email):
            s = self.store.get_setup(sid)
            if s and s["status"] not in ("replaced",):
                out.append(self.view_setup(s))
        return out

    def owned(self, email: str, setup_id: str) -> dict:
        s = self.store.get_setup((setup_id or "").lower())
        if not s or s["data"].get("email", "").lower() != (email or "").lower():
            raise FormError("That group isn't on your account.")
        return s

    def view(self, key: str) -> dict:
        return self.view_setup(self._setup(key))

    def view_setup(self, s: dict) -> dict:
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
            "connect_code": s["id"], "installer": d.get("installer") or None,
            "connected_at": d.get("connected_at", 0), "created_at": s["created_at"],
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
        return self.update_setup(self._setup(key), changes)

    def update_setup(self, s: dict, changes: dict) -> dict:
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
        return self.view_setup(self.store.get_setup(s["id"]))

    def forget(self, key: str, confirm: str = "") -> dict:
        return self.forget_setup(self._setup(key), confirm)

    def forget_setup(self, s: dict, confirm: str = "") -> dict:
        """Clear KREUU's memory of the group and its private channels (chat, files, decisions, tasks). Settings
        stay. Needs the word CLEAR typed, and hands back a copy of the record made just before."""
        if s["status"] != "connected" or not s["group_key"]:
            raise FormError("KREUU isn't in a group yet, so there's nothing to clear.")
        if (confirm or "").strip().upper() != "CLEAR":
            raise FormError("Type CLEAR to confirm. This deletes everything KREUU remembers about the group.")
        from app.services import progress
        gk = s["group_key"]
        record = progress.to_markdown(progress.build(self.store, gk, s["data"].get("group_name", "")))
        counts = self.store.wipe_memory(gk)
        self.store.bump("memory_wiped_dashboard")
        return {"ok": True, "cleared": counts, "record": record}

    # ---------------------------------------------------------------- decisions & progress
    def share_url(self, group_key: str) -> str:
        token = self.store.share_token(group_key) if group_key else ""
        return f"{self.website.base}/p/{token}" if token else ""

    def progress_setup(self, s: dict) -> dict:
        from app.services import progress
        if s["status"] not in ("connected",) or not s["group_key"]:
            return {"ready": False, "message": "Add KREUU to your group first. Decisions and to-dos appear here as the group saves them."}
        name = s["data"].get("connected_name") or s["data"].get("group_name", "")
        p = progress.build(self.store, s["group_key"], name)
        return {"ready": True, **p, "markdown": progress.to_markdown(p), "share_url": self.share_url(s["group_key"])}

    def share_setup(self, s: dict, on: bool) -> dict:
        """Switch the read-only page on (a fresh unguessable link) or off (the old link stops working)."""
        if s["status"] != "connected" or not s["group_key"]:
            raise FormError("Add KREUU to your group first.")
        self.store.set_share_token(s["group_key"], secrets.token_urlsafe(18) if on else "")
        return {"ok": True, "share_url": self.share_url(s["group_key"])}

