import pytest

from app.integrations.telegram import adapter


def test_register_webhook_uses_public_url_and_expected_updates(monkeypatch):
    calls = []
    monkeypatch.setattr(adapter, "_call", lambda *args: calls.append(args) or {"ok": True})

    result = adapter.register_webhook("bot-token", "https://api.example.com/", "random-secret")

    assert result == {"ok": True}
    assert calls == [("bot-token", "setWebhook", {
        "url": "https://api.example.com/webhooks/telegram/random-secret",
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
