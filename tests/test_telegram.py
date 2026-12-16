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
    assert adapter.to_message(upd(3, "/recap last 30 days"), "kreuu_bot").text == "@KREUU recap last 30 days"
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
        "new_chat_member": {"status": "member"}}}, headers={"x-telegram-bot-api-secret-token": secret})
    # the secret address alone is not enough: Telegram's secret header must match too
    assert client.post(f"/webhooks/telegram/{secret}", json={"update_id": 52}).status_code == 404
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
        "allowed_updates": ["message", "edited_message", "my_chat_member", "message_reaction"],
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


def test_telegram_commands_match_discord():
    from app.core.ai.actions import classify
    from app.core.ai.types import Action
    def act(text):
        m = adapter.to_message(upd(1, text), "kreuu_bot")
        return classify(m.text.replace("@KREUU ", "", 1))
    assert act("/search budget") == Action.SEARCH
    assert act("/remind us Friday at 6pm to submit the report") == Action.REMIND
    assert act("/panel should we launch on Friday?") == Action.PANEL
    assert act("/personality padi") == Action.PERSONA
    assert act("/recap last 30 days") == Action.RECAP
    assert act("/news Nigeria tech") == Action.NEWS
    assert act("/connect 1a2b3c4d5e6f") == Action.CONNECT
    assert act("/summary") == Action.SUMMARISE
    assert act("/decisions@kreuu_bot") == Action.LIST_DECISIONS
    assert adapter.to_message(upd(2, "/search@other_bot budget"), "kreuu_bot").text == "/search@other_bot budget"
    names = [c for c, _ in adapter.COMMANDS]
    assert {"search", "remind", "panel", "summary", "connect"} <= set(names) and all(len(d) <= 256 for _, d in adapter.COMMANDS)


def test_bare_command_gets_an_example(monkeypatch):
    sent = []
    monkeypatch.setattr(adapter, "_send", lambda token, chat, text, **k: sent.append(text))
    class C:  # minimal container
        class settings:
            telegram_bot_token, telegram_bot_username = "123:abc", "kreuu_bot"
    adapter.handle_update(upd(3, "/search"), C)
    assert sent and "/search budget" in sent[0]


def test_bad_token_message_explains_the_fix(monkeypatch):
    from app.core.container import STATUS
    def boom(token, method, payload):
        raise Exception("HTTP Error 401: Unauthorized")
    monkeypatch.setattr(adapter, "_call", boom)
    class C:
        class settings:
            telegram_bot_token, telegram_webhook_secret, public_base_url = "bad", "", "https://kreuu.org"
    adapter.bootstrap(C)
    assert "token is wrong" in STATUS["telegram"] and "BotFather" in STATUS["telegram"]


def test_telegram_shows_life_and_real_formatting(client):
    """Tagging KREUU on Telegram: 👀 straight away, typing…, then a formatted (not raw **) reply."""
    import time
    secret = adapter.webhook_secret("123:ABC")
    client.post(f"/webhooks/telegram/{secret}", json=upd(60, "@kreuu_bot help"),
                headers={"x-telegram-bot-api-secret-token": secret})
    for _ in range(60):
        if any(m == "sendMessage" for m, _ in client.sent):
            break
        time.sleep(0.05)
    methods = [m for m, _ in client.sent]
    assert "setMessageReaction" in methods and "sendChatAction" in methods
    reply = [p for m, p in client.sent if m == "sendMessage"][-1]
    assert reply["parse_mode"] == "HTML" and "reply_parameters" in reply


def test_markdown_becomes_telegram_html_safely():
    out = adapter.to_html("## Plan\n**Ada** does it, *Chidi* helps\n- 2 < 3 & `code`\n[site](https://kreuu.org)")
    assert out == ('<b>Plan</b>\n<b>Ada</b> does it, <i>Chidi</i> helps\n• 2 &lt; 3 &amp; <code>code</code>\n'
                   '<a href="https://kreuu.org">site</a>')
    assert adapter.to_html("snake_case_name and 2*3*4") == "snake_case_name and 2*3*4"
    assert adapter.to_html("<script>x</script>") == "&lt;script&gt;x&lt;/script&gt;"


def test_naija_padi_is_english_first_and_kreuu_avoids_stock_lines():
    from app.core.ai import personas, prompts
    padi = personas.get("padi").instructions if hasattr(personas.get("padi"), "instructions") else str(personas.get("padi"))
    assert "polished, natural English" in padi and "At most ONE" in padi and "abeg" not in padi.lower()
    assert "Great\n  question" in prompts.BASE_PERSONA or "Great question" in prompts.BASE_PERSONA.replace("\n  ", " ")
    assert "too\n  generic" in prompts.BASE_PERSONA or "too generic" in prompts.BASE_PERSONA.replace("\n  ", " ")
