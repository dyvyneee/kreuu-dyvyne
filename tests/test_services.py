import time
from urllib.parse import parse_qs, urlparse

import pytest

from app.core.config import Settings
from app.core.store.sql import SQLStore
from app.integrations.discord.normalise import chunk, clean_text
from app.integrations.telegram.adapter import to_message
from app.services.auth import AuthError, AuthService, hash_password, verify_password
from app.services.website import FormError, WebsiteService


@pytest.fixture
def store():
    return SQLStore("sqlite:///:memory:")


def site(store, **kw):
    return WebsiteService(store, Settings(**kw))


def owner(store, email="d@x.co", name="Dyvyne"):
    existing = store.user_by_email(email)
    uid = existing["id"] if existing else store.create_user(email, name, "hash")
    return {"id": uid, "email": email, "name": name}


# ------------------------------------------------------------------ website
def test_waitlist_dedupes_and_validates(store):
    s = site(store)
    assert s.waitlist({"email": "Ada@Example.com", "name": "Ada", "consent": True}) == {"ok": True}
    s.waitlist({"email": "ada@example.com"})
    assert len(store.signups("waitlist")) == 1
    with pytest.raises(FormError):
        s.waitlist({"email": "not-an-email"})


def test_partner_and_feedback(store):
    s = site(store)
    s.partner({"name": "Tolu", "email": "t@x.co", "organisation": "Hub", "message": "We'd love to pilot KREUU"})
    s.feedback({"message": "Add WhatsApp please"})
    assert store.signups("partner")[0]["data"]["organisation"] == "Hub"
    assert store.signups("feedback")[0]["email"] == "anonymous"
    with pytest.raises(FormError):
        s.partner({"name": "Tolu", "email": "t@x.co", "message": "hi"})


def test_owner_email_notification_uses_configured_smtp(monkeypatch):
    from app.services import notifications

    sent = []

    class FakeSMTP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def login(self, username, password):
            assert username == "resend" and password == "smtp-secret"

        def send_message(self, message):
            sent.append(message)

    monkeypatch.setattr(notifications.smtplib, "SMTP_SSL", FakeSMTP)
    settings = Settings(email_smtp_host="smtp.resend.com", email_smtp_port=465,
                        email_smtp_username="resend", email_smtp_password="smtp-secret",
                        email_from="KREUU <hello@example.com>", contact_email="owner@example.com")

    assert notifications.notify_owner(settings, "New suggestion", "Please add reminders.")
    assert sent[0]["To"] == "owner@example.com"
    assert sent[0]["Subject"] == "New suggestion"
    assert "Please add reminders." in sent[0].get_content()


def test_owner_email_notification_reports_missing_smtp_configuration(caplog):
    from app.services.notifications import notify_owner

    assert not notify_owner(Settings(), "New signup", "Ada signed up")
    assert "configure Resend SMTP" in caplog.text


SETUP = {"name": "Dyvyne", "email": "d@x.co", "app": "discord", "group_name": "Final year crew",
         "group_type": "study", "persona": "challenger", "speak": "decisions",
         "helps": ["summarise", "decisions"], "memory": True}


def test_setup_creates_branded_and_app_links(store):
    s = site(store, discord_client_id="123456789", telegram_bot_username="KreuuBot",
             discord_redirect_uri="https://api.kreuu.org/api/v1/discord/callback",
             public_base_url="https://api.kreuu.org")
    out = s.create_setup(SETUP, owner(store))
    sid = out["setup_id"]
    assert out["link"] == out["connect_url"] == f"https://api.kreuu.org/connect/{sid}"
    q = parse_qs(urlparse(out["discord_url"]).query)
    assert q["client_id"] == ["123456789"] and q["state"] == [sid] and "bot" in q["scope"][0]
    assert q["redirect_uri"] == ["https://api.kreuu.org/api/v1/discord/callback"]
    assert out["telegram_url"] == f"https://t.me/KreuuBot?startgroup={sid}"
    assert out["app_url"] == out["discord_url"]


def test_setup_view_hides_email(store):
    s = site(store)
    view = s.setup_view(s.create_setup(SETUP, owner(store))["setup_id"])
    assert "email" not in str(view) and view["persona"]["key"] == "challenger"
    assert view["group_name"] == "Final year crew" and view["status"] == "pending"


def test_setup_callback_applies_settings(store):
    s = site(store, discord_client_id="1")
    sid = s.create_setup(SETUP, owner(store))["setup_id"]
    settings = s.complete_discord_setup(sid, "112233445566778899")
    saved = store.get_settings("discord:112233445566778899")
    assert saved.persona == "challenger" and saved.suggest_decisions and saved.memory_enabled
    assert saved.group_name == "Final year crew" and saved.reply_mode == "mention"
    assert store.get_setup(sid)["status"] == "connected"
    assert settings.setup_id == sid


def test_code_cannot_hijack_another_group(store):
    s = site(store)
    sid = s.create_setup(SETUP, owner(store))["setup_id"]
    s.connect_group(sid, "discord:111111")
    s.connect_group(sid, "discord:111111")          # same group again is fine
    with pytest.raises(FormError, match="already connected"):
        s.connect_group(sid, "telegram:-555")


def test_group_can_only_be_claimed_once_and_is_listed_for_its_account(store):
    s = site(store)
    first_owner = owner(store, "one@example.com", "One")
    second_owner = owner(store, "two@example.com", "Two")
    first = s.create_setup(SETUP, first_owner)["setup_id"]
    second = s.create_setup(SETUP, second_owner)["setup_id"]

    s.connect_group(first, "discord:1122334455", "Crew")
    with pytest.raises(FormError, match="already connected"):
        s.connect_group(second, "discord:1122334455", "Crew")

    assert [g["setup_id"] for g in store.groups_for_user(first_owner["id"])] == [first]
    assert store.groups_for_user(second_owner["id"]) == []


def test_setup_rejects_bad_input(store):
    s = site(store)
    with pytest.raises(FormError):
        s.create_setup({**SETUP, "app": "whatsapp"}, owner(store))
    assert s.create_setup({**SETUP, "app": "telegram"}, owner(store))["setup_id"]
    with pytest.raises(FormError):
        s.complete_discord_setup("nope", "112233445566778899")
    sid = s.create_setup(SETUP, owner(store))["setup_id"]
    with pytest.raises(FormError):
        s.complete_discord_setup(sid, "abc")


def test_expired_setup(store, monkeypatch):
    s = site(store)
    sid = s.create_setup(SETUP, owner(store))["setup_id"]
    import app.services.website as w
    monkeypatch.setattr(w.time, "time", lambda: 10**11)
    with pytest.raises(FormError, match="expired"):
        s.setup_view(sid)


def test_unconfigured_apps_are_marked(store):
    out = site(store, public_base_url="https://kreuu.org").create_setup(SETUP, owner(store))
    assert out["discord_url"].endswith("#discord-not-configured")
    assert out["telegram_url"].endswith("#telegram-not-configured")


# ------------------------------------------------------------------ auth
def test_password_hashing():
    h = hash_password("Secret123")
    assert verify_password("Secret123", h) and not verify_password("secret123", h)
    assert "Secret123" not in h


def test_register_login_token(store):
    auth = AuthService(store, "test-secret")
    session = auth.register("ada@x.co", "Secret123", "Ada")
    assert session["user"]["email"] == "ada@x.co"
    assert auth.user_from_token(session["access_token"])["name"] == "Ada"
    assert auth.login("ADA@x.co", "Secret123")["user"]["id"] == session["user"]["id"]
    with pytest.raises(AuthError):
        auth.register("ada@x.co", "Secret123")
    with pytest.raises(AuthError):
        auth.login("ada@x.co", "wrong-pass1")
    with pytest.raises(AuthError):
        auth.register("bad", "Secret123")
    with pytest.raises(AuthError):
        auth.register("b@x.co", "short")


def test_expired_and_forged_tokens(store):
    auth = AuthService(store, "s1", ttl_minutes=-1)
    token = auth.register("e@x.co", "Secret123")["access_token"]
    with pytest.raises(AuthError, match="expired"):
        auth.user_from_token(token)
    other = AuthService(store, "different-secret")
    with pytest.raises(AuthError):
        other.user_from_token(AuthService(store, "s1").login("e@x.co", "Secret123")["access_token"])


def test_preferences_merge(store):
    uid = store.create_user("p@x.co", "P", "x")
    store.update_preferences(uid, {"purposes": ["research"]})
    assert store.update_preferences(uid, {"onboarding_complete": True}) == {
        "purposes": ["research"], "onboarding_complete": True}


# ------------------------------------------------------------------ adapters
def test_discord_helpers():
    assert clean_text("<@42> catch me up", 42) == "@KREUU catch me up"
    parts = chunk("word " * 1000, 2000)
    assert all(len(p) <= 2000 for p in parts) and "".join(parts).replace(" ", "") == "word" * 1000


def test_telegram_normalise():
    update = {"message": {"message_id": 7, "date": int(time.time()), "text": "@KreuuBot catch me up",
                          "chat": {"id": -100, "type": "group"}, "from": {"id": 5, "first_name": "Ada"}}}
    m = to_message(update, "KreuuBot")
    assert m.text == "@KREUU catch me up" and m.group_key == "telegram:-100" and m.author_name == "Ada"
    assert to_message({"message": {"message_id": 1, "chat": {"id": 1}, "photo": []}}) is None


def test_placeholders_and_railway_address_are_handled(monkeypatch):
    from app.core.config import load_settings
    monkeypatch.setenv("KREUU_PUBLIC_BASE_URL", "https://PASTE_YOUR_RAILWAY_ADDRESS")
    monkeypatch.setenv("DISCORD_CLIENT_ID", "PASTE_APPLICATION_ID")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "kreuu-dyvyne-production.up.railway.app")
    s = load_settings()
    assert s.public_base_url == "https://kreuu-dyvyne-production.up.railway.app"
    assert s.discord_client_id == ""


def test_invite_uses_bot_application_id(store):
    from app.core.container import STATUS
    STATUS["discord_app_id"] = "1234567890"
    try:
        link = site(store).create_setup(SETUP, owner(store))["discord_url"]
        assert "client_id=1234567890" in link
    finally:
        STATUS.pop("discord_app_id", None)
