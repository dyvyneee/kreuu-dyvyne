import importlib

import pytest
from fastapi.testclient import TestClient

from app.core.container import STATUS
from app.integrations.telegram import adapter


def upd(uid, text="", chat_id=-100, kind="message", **extra):
    m = {"message_id": uid, "date": 1765600000, "chat": {"id": chat_id, "type": "supergroup", "title": "Crew"},
         "from": {"id": 7, "first_name": "Ada"}, **({"text": text} if text else {}), **extra}
    return {"update_id": uid, kind: m}


def test_commands_and_mentions_become_kreuu_requests():
    assert adapter.to_message(upd(1, "/help@kreuu_bot"), "kreuu_bot").text == "@KREUU help"
    assert adapter.to_message(upd(2, "/news"), "kreuu_bot").text.startswith("@KREUU what's happening in the world")
    assert adapter.to_message(upd(3, "/recap last 30 days"), "kreuu_bot").text == "@KREUU recap this week last 30 days"
    assert adapter.to_message(upd(4, "/help@other_bot"), "kreuu_bot").text == "/help@other_bot"
    assert adapter.to_message(upd(5, "hey @Kreuu_Bot what's up"), "kreuu_bot").text == "hey @KREUU what's up"


def test_edits_are_ignored():
    assert adapter.to_message(upd(6, "@kreuu_bot hi", kind="edited_message"), "kreuu_bot") is None


def test_duplicate_updates_are_dropped():
    assert adapter.accept_update({"update_id": 999001}) and not adapter.accept_update({"update_id": 999001})


def test_join_announcement_says_it_is_a_bot():
    text = adapter.join_announcement("Crew")
    assert "a bot has joined Crew" in text and "hello@kreuu.org" in text and "be quiet" in text


def test_bootstrap_registers_webhook_and_commands(monkeypatch):
    calls = []

    def fake_call(token, method, payload):
        calls.append((method, payload))
        if method == "getMe":
            return {"ok": True, "result": {"username": "kreuu_bot", "can_read_all_group_messages": False}}
        return {"ok": True}
    monkeypatch.setattr(adapter, "_call", fake_call)

    class C:
        class settings:
            telegram_bot_token = "123:ABC"
            telegram_webhook_secret = ""
            public_base_url = "https://kreuu.org"
    adapter.bootstrap(C)
    hook = dict(calls)["setWebhook"]
    secret = adapter.webhook_secret("123:ABC")
    assert hook["url"] == f"https://kreuu.org/webhooks/telegram/{secret}" and hook["secret_token"] == secret
    assert "my_chat_member" in hook["allowed_updates"] and "setMyCommands" in dict(calls)
    assert STATUS["telegram_username"] == "kreuu_bot" and "privacy mode ON" in STATUS["telegram"]


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("KREUU_AI_PROVIDER", "mock")
    monkeypatch.setenv("KREUU_REQUIRE_VERIFIED_EMAIL", "0")  # this file tests other things
    monkeypatch.setenv("KREUU_JWT_SECRET", "x" * 40)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:ABC")
    from app.core import container
    container.get_container.cache_clear()
    sent = []
    monkeypatch.setattr(adapter, "_call", lambda t, m, p: sent.append((m, p)) or {"ok": True, "result": {"username": "kreuu_bot"}})
    import app.main
    importlib.reload(app.main)
    with TestClient(app.main.app) as c:
        c.sent = sent
        yield c


def test_webhook_secret_and_reply(client):
    secret = adapter.webhook_secret("123:ABC")
    assert client.post("/webhooks/telegram/wrong", json={}).status_code == 404
    r = client.post(f"/webhooks/telegram/{secret}", json=upd(50, "@kreuu_bot help"),
                    headers={"x-telegram-bot-api-secret-token": secret})
    assert r.json() == {"ok": True}
    import time
    for _ in range(50):
        if any(m == "sendMessage" for m, _ in client.sent):
            break
        time.sleep(0.05)
    texts = [p["text"] for m, p in client.sent if m == "sendMessage"]
    assert texts and "KREUU" in texts[-1]
    client.post(f"/webhooks/telegram/{secret}", json={"update_id": 51, "my_chat_member": {
        "chat": {"id": -100, "type": "group", "title": "Crew"}, "old_chat_member": {"status": "left"},
        "new_chat_member": {"status": "member"}}})
    for _ in range(50):
        if any("a bot has joined" in p.get("text", "") for m, p in client.sent):
            break
        time.sleep(0.05)
    assert any("a bot has joined Crew" in p.get("text", "") for m, p in client.sent)



def test_register_webhook_uses_public_url_and_expected_updates(monkeypatch):
    calls = []
    monkeypatch.setattr(adapter, "_call", lambda *args: calls.append(args) or {"ok": True})

    result = adapter.register_webhook("bot-token", "https://api.example.com/", "random-secret")

    assert result == {"ok": True}
    assert calls == [("bot-token", "setWebhook", {
        "url": "https://api.example.com/webhooks/telegram/random-secret",
        "secret_token": "random-secret",
        "allowed_updates": ["message", "my_chat_member"],
    })]


@pytest.mark.parametrize(
    ("token", "base_url", "secret", "error"),
    [
        ("", "https://api.example.com", "secret", "token and webhook secret"),
        ("token", "https://api.example.com", "", "token and webhook secret"),
        ("token", "http://localhost:8000", "secret", "public HTTPS URL"),
    ],
)
def test_register_webhook_rejects_missing_credentials_or_insecure_url(token, base_url, secret, error):
    with pytest.raises(ValueError, match=error):
        adapter.register_webhook(token, base_url, secret)
