"""Everything the KREUU website calls: waitlist, partners, feedback and the
"get your link" setup flow. Matches the contract at the top of the website's
script (window.KREUU_CONFIG).

The link flow
-------------
POST /api/v1/setups  ->  {setup_id, link, connect_url, discord_url, telegram_url, code}

* link / connect_url : a branded KREUU page (kreuu.org/connect/<id>) with the group's
  personality, "Add to Discord" / "Add to Telegram" buttons, a QR code for phones and a
  live status that turns green the moment KREUU joins.
* discord_url        : Discord's "Add to server" screen, carrying the setup id as OAuth `state`.
                       Discord sends the user back to /api/v1/discord/callback, where we
                       verify the server (with the client secret) and apply the settings.
* telegram_url       : t.me/<bot>?startgroup=<id>. Telegram asks which group to add KREUU to,
                       then sends "/start <id>" in that group, which applies the settings.
* code               : fallback. Typing "@KREUU connect <code>" in any group links it.
"""
from __future__ import annotations

import logging

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from app.core.ai import personas
from app.core.ai.types import GroupSettings
from app.core.config import Settings
from app.core.store.sql import SQLStore

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SETUP_TTL_SECONDS = 14 * 24 * 3600
APPS = ("discord", "telegram")

log = logging.getLogger("kreuu.website")


class FormError(ValueError):
    pass


def _clean(value, limit: int = 300) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _email(data: dict, required: bool = True) -> str:
    email = _clean(data.get("email"), 200).lower()
    if required and not EMAIL_RE.match(email):
        raise FormError("Enter a valid email address.")
    if email and not EMAIL_RE.match(email):
        raise FormError("That email address doesn't look right.")
    return email


class WebsiteService:
    def __init__(self, store: SQLStore, settings: Settings, notifier=None):
        self.store, self.settings, self.notifier = store, settings, notifier

    def _tell(self, kind: str, data: dict) -> None:
        if self.notifier:
            self.notifier.event(kind, data)

    @property
    def base(self) -> str:
        return self.settings.public_base_url.rstrip("/")

    # --- forms ---------------------------------------------------------------
    def waitlist(self, data: dict) -> dict:
        email = _email(data)
        if data.get("consent") is False:
            raise FormError("Please agree to the privacy policy to join.")
        if not self.store.signup_exists("waitlist", email):
            info = {"name": _clean(data.get("name"), 80), "role": _clean(data.get("role"), 80),
                    "app": _clean(data.get("app"), 40), "source": _clean(data.get("source"), 40)}
            self.store.add_signup("waitlist", email, info)
            self._tell("waitlist", {"email": email, **info})
        return {"ok": True}

    def partner(self, data: dict) -> dict:
        email = _email(data)
        if not _clean(data.get("name")):
            raise FormError("Tell us your name.")
        message = _clean(data.get("message"), 2000)
        if len(message) < 10:
            raise FormError("Tell us a little about how you'd like to work with us.")
        info = {"name": _clean(data.get("name"), 80), "organisation": _clean(data.get("organisation"), 120),
                "message": message}
        self.store.add_signup("partner", email, info)
        self._tell("partner", {"email": email, **info})
        return {"ok": True}

    def feedback(self, data: dict) -> dict:
        message = _clean(data.get("message"), 3000)
        if len(message) < 5:
            raise FormError("Write your suggestion before sending.")
        email = _email(data, required=False)
        info = {"name": _clean(data.get("name"), 80), "message": message,
                "rating": _clean(data.get("rating"), 10), "topic": _clean(data.get("topic"), 60)}
        self.store.add_signup("feedback", email or "anonymous", info)
        self._tell("feedback", {"email": email or "anonymous", **info})
        return {"ok": True}

    # --- setup -> links ------------------------------------------------------
    def create_setup(self, data: dict) -> dict:
        email = _email(data)
        app = _clean(data.get("app"), 20).lower() or "discord"
        if app not in APPS:
            raise FormError("KREUU works on Discord and Telegram right now. More apps are coming soon.")
        group = _clean(data.get("group_name"), 100)
        if not group:
            raise FormError("Give your group a name.")
        helps = [h for h in (data.get("helps") or []) if isinstance(h, str)][:10]
        persona = personas.get(_clean(data.get("persona"), 30) or "guide").key
        clean = {"name": _clean(data.get("name"), 80), "email": email, "group_name": group,
                 "group_type": _clean(data.get("group_type"), 40), "persona": persona,
                 "speak": _clean(data.get("speak"), 30) or "smart", "helps": helps,
                 "memory": data.get("memory") is not False, "app": app}
        if data.get("adult") is True:            # what the person confirmed, and when (kept as a record)
            clean["adult_confirmed_at"] = int(time.time())
        if data.get("members_18") is True:
            clean["members_18_confirmed_at"] = int(time.time())
        setup_id = self.store.create_setup(clean, platform=app)
        self._tell("setup", {"email": email, "group": group, "app": app, "personality": clean["persona"],
                             "name": clean["name"], "setup_code": setup_id})
        out = self.links(setup_id, app)
        manage = getattr(self, "manage", None)
        if manage:  # private link to the group's dashboard, kept by the browser
            key = manage.new_key(setup_id)
            out.update(manage_key=key, manage_url=manage.link(key))
        return out

    def links(self, setup_id: str, app: str = "discord") -> dict:
        connect = f"{self.base}/connect/{setup_id}"
        out = {"setup_id": setup_id, "code": setup_id, "connect_url": connect, "link": connect,
               "discord_url": self.discord_install_link(setup_id), "telegram_url": self.telegram_link(setup_id)}
        out["app_url"] = out["telegram_url"] if app == "telegram" else out["discord_url"]
        return out

    def discord_install_link(self, setup_id: str) -> str:
        """Discord's 'Add to server' screen. `state` carries the setup id."""
        from app.core.container import STATUS
        client_id = self.settings.discord_client_id or STATUS.get("discord_app_id", "")
        if not client_id:
            return f"{self.base}/connect/{setup_id}#discord-not-configured"
        params = {"client_id": client_id, "scope": "bot applications.commands",
                  "permissions": self.settings.discord_permissions, "state": setup_id}
        if self.settings.discord_redirect_uri:
            # Send people back to KREUU after "Authorise", so the website knows which server it joined.
            # "identify" lets Discord tell us who added it (their Discord name, never their password or email).
            params.update(redirect_uri=self.settings.discord_redirect_uri, response_type="code",
                          scope="bot applications.commands identify" if self.settings.discord_client_secret
                          else "bot applications.commands")
        return "https://discord.com/oauth2/authorize?" + urllib.parse.urlencode(params)

    def telegram_link(self, setup_id: str) -> str:
        """Opens Telegram's 'choose a group' screen and adds KREUU with this setup."""
        from app.core.container import STATUS
        bot = self.settings.telegram_bot_username or STATUS.get("telegram_username", "")
        if not bot:
            return f"{self.base}/connect/{setup_id}#telegram-not-configured"
        return f"https://t.me/{bot}?startgroup={setup_id}"

    def setup_view(self, setup_id: str) -> dict:
        """Public, safe summary for the connect page (no email)."""
        s = self._live_setup(setup_id)
        d = s["data"]
        p = personas.get(d.get("persona"))
        return {"setup_id": setup_id, "status": s["status"], "platform": s["platform"],
                "group_name": d.get("group_name", ""), "connected_to": d.get("connected_name", ""),
                "persona": {"key": p.key, "name": p.name, "emoji": p.emoji, "tagline": p.tagline,
                            "colour": list(p.colour)},
                "speak": d.get("speak", "smart"), "memory": d.get("memory", True),
                "open_url": (f"https://discord.com/channels/{s['group_key'].split(':', 1)[1]}"
                             if s["group_key"].startswith("discord:") else ""),
                **{k: v for k, v in self.links(setup_id, s["platform"]).items() if k.endswith("_url")}}

    def _live_setup(self, setup_id: str) -> dict:
        s = self.store.get_setup((setup_id or "").lower())
        if not s:
            raise FormError("That setup link or code doesn't exist. Get a new one at kreuu.org.")
        if s["status"] == "pending" and time.time() - s["created_at"] > SETUP_TTL_SECONDS:
            raise FormError("That setup link has expired. Get a fresh one at kreuu.org.")
        return s

    def connect_group(self, setup_id: str, group_key: str, group_name: str = "",
                      installer: dict | None = None) -> GroupSettings:
        """Apply a website setup to a real group (Discord server or Telegram chat).

        Security: a setup link works for one group only, and a group belongs to one KREUU
        account. If another account already manages this group, the link is refused, so
        nobody can take over someone else's group by adding KREUU again with their own link."""
        setup_id = (setup_id or "").lower()
        s = self._live_setup(setup_id)
        if s["status"] == "connected" and s["group_key"] and s["group_key"] != group_key:
            raise FormError("That code is already connected to another group. Get a new one at kreuu.org.")
        owner = s["data"].get("email", "").lower()
        for other in self.store.connected_setups_for_group(group_key):
            if other["id"] == setup_id:
                continue
            if other["data"].get("email", "").lower() != owner:
                raise FormError("This group is already managed by another KREUU account. Ask them to make "
                                "changes from their dashboard, or email hello@kreuu.org if that's a mistake.")
            self.store.set_setup_status(other["id"], "replaced")   # same person set it up again: newest wins
        first_time = s["status"] != "connected"
        settings = settings_from_setup(group_key, s["data"], setup_id)
        self.store.save_settings(settings)
        self.store.complete_setup(setup_id, group_key, connected_name=group_name)
        data = (self.store.get_setup(setup_id) or s)["data"]
        if installer:
            data["installer"] = {k: str(v)[:80] for k, v in installer.items() if v}
        data.setdefault("connected_at", int(time.time()))
        self.store.update_setup_data(setup_id, data)
        from app.core.container import STATUS
        STATUS.pop("discord_pending_hint", None)
        if first_time:
            self._tell_connected(data, s["platform"], group_name or data.get("group_name", ""))
        return settings

    def _tell_connected(self, data: dict, platform: str, name: str) -> None:
        """Email the owner that KREUU really joined, and who added it."""
        app = "Telegram" if platform == "telegram" else "Discord"
        who = (data.get("installer") or {}).get("name", "")
        self._tell("connected", {"email": data.get("email", ""), "group": name, "app": app, "added_by": who or "unknown"})
        if self.notifier and data.get("email"):
            self.notifier.mail_person(
                data["email"], f"KREUU joined {name} on {app} ✅",
                f"Good news: KREUU is now in {name} on {app}"
                + (f", added by {who}" if who else "") + ".\n\n"
                "Mention @KREUU in the group to try it. You can change its personality and settings any time at "
                f"{self.base}/#/dashboard\n\n"
                "Didn't add KREUU to this group? Remove it from the group and email hello@kreuu.org.\n\nKREUU")

    def complete_discord_setup(self, setup_id: str, guild_id: str = "", code: str = "") -> GroupSettings:
        """Discord redirect after 'Add to server'. With a client secret we ask Discord which
        server it really was and who added it, instead of trusting the URL."""
        guild_name, installer = "", None
        if not (code and self.settings.discord_client_secret):
            # Without the code exchange, the server id in the address could be anyone's: never trust it.
            raise FormError("KREUU joined, but this link can't prove which server it was. A server admin can finish "
                            "by typing “@KREUU connect” and your setup code in any channel.")
        if code and self.settings.discord_client_secret:
            token = self._exchange_discord_code(code)
            guild = token.get("guild") or {}
            guild_id, guild_name = str(guild.get("id", "")), guild.get("name", "")
            user = self._discord_me(token.get("access_token", ""))
            if user.get("id"):
                installer = {"platform": "discord", "id": user["id"],
                             "name": user.get("global_name") or user.get("username", "")}
        if not re.fullmatch(r"\d{5,25}", guild_id or ""):
            raise FormError("Discord didn't say which server KREUU joined. Try the link again.")
        return self.connect_group(setup_id, f"discord:{guild_id}", guild_name, installer)

    def _discord_me(self, access_token: str) -> dict:
        """The Discord account that clicked 'Authorise' (Discord has already checked they can add bots)."""
        if not access_token:
            return {}
        req = urllib.request.Request("https://discord.com/api/v10/users/@me",
                                     headers={"authorization": f"Bearer {access_token}",
                                              "user-agent": "KREUU (https://kreuu.org, 0.2)"})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode())
        except (urllib.error.URLError, json.JSONDecodeError):
            return {}

    def _exchange_discord_code(self, code: str) -> dict:
        body = urllib.parse.urlencode({
            "client_id": self.settings.discord_client_id, "client_secret": self.settings.discord_client_secret,
            "grant_type": "authorization_code", "code": code,
            "redirect_uri": self.settings.discord_redirect_uri}).encode()
        req = urllib.request.Request("https://discord.com/api/v10/oauth2/token", data=body, method="POST",
                                     headers={"content-type": "application/x-www-form-urlencoded",
                                              "user-agent": "KREUU (https://kreuu.org, 0.2)"})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode()[:300]
            except Exception:
                pass
            log.warning("Discord code exchange failed (%s): %s · redirect_uri=%s", exc.code, detail,
                        self.settings.discord_redirect_uri)
            raise FormError("We couldn't confirm your server with Discord.") from exc
        except (urllib.error.URLError, json.JSONDecodeError) as exc:
            raise FormError("We couldn't reach Discord to confirm your server.") from exc
        return data


def settings_from_setup(group_key: str, data: dict, setup_id: str = "") -> GroupSettings:
    persona = personas.get(data.get("persona") or "guide")
    helps = set(data.get("helps") or [])
    speak = data.get("speak") or "smart"
    return GroupSettings(
        group_key=group_key,
        persona=persona.key,
        reply_mode={"mention": "mention", "decisions": "mention", "always": "always"}.get(speak, "smart"),
        suggest_decisions=speak in ("decisions", "smart") or "decisions" in helps,
        memory_enabled=data.get("memory", True) is not False,
        challenge_ideas=persona.challenges or "challenge" in helps,
        group_name=data.get("group_name", ""),
        custom_instructions=(f"This group is a {data.get('group_type') or 'group'}. "
                             + ("They mostly want help with: " + ", ".join(sorted(helps)) + "." if helps else "")),
        setup_id=setup_id,
    )
