import importlib
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("KREUU_AI_PROVIDER", "mock")
    monkeypatch.setenv("DISCORD_CLIENT_ID", "4242")
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", "KreuuBot")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("KREUU_JWT_SECRET", "x" * 40)
    monkeypatch.setenv("KREUU_PUBLIC_BASE_URL", "https://api.kreuu.org")
    from app.core import container
    container.get_container.cache_clear()
    import app.main
    importlib.reload(app.main)
    return TestClient(app.main.app)


SETUP = {"name": "D", "email": "d@x.co", "app": "discord", "group_name": "Crew", "persona": "warm",
         "speak": "smart", "helps": ["summarise"], "memory": True}


def test_health(client):
    assert client.get("/health").json()["status"] == "ok"


def test_telegram_webhook_is_registered_on_startup(client, monkeypatch):
    from app.integrations.telegram import adapter
    import app.main

    settings = app.main.container.settings
    app.main.container.settings = replace(
        settings,
        telegram_bot_token="bot-token",
        telegram_webhook_secret="webhook-secret",
        public_base_url="https://api.kreuu.org",
    )
    calls = []
    monkeypatch.setattr(adapter, "register_webhook", lambda *args: calls.append(args) or {"ok": True})

    with client:
        pass

    assert calls == [("bot-token", "https://api.kreuu.org", "webhook-secret")]


def test_website_forms(client):
    assert client.post("/api/v1/waitlist", json={"email": "a@b.co", "consent": True}).status_code == 201
    r = client.post("/api/v1/waitlist", json={"email": "nope"})
    assert r.status_code == 422 and r.json() == {"error": "Enter a valid email address."}
    assert client.post("/api/v1/feedback", json={"message": "Add WhatsApp!"}).status_code == 201
    assert client.post("/api/v1/partners", json={"name": "T", "email": "t@x.co",
                                                  "message": "Let's pilot this together"}).status_code == 201


def test_setup_connect_page_go_and_callback(client):
    assert client.post("/api/v1/setups", json=SETUP).status_code == 401
    session = client.post("/auth/register", json={
        "name": "Ada", "email": "ada@example.com", "password": "Secret123",
    }).json()
    headers = {"Authorization": "Bearer " + session["access_token"]}
    out = client.post("/api/v1/setups", json=SETUP, headers=headers).json()
    sid = out["setup_id"]
    assert out["link"] == f"https://api.kreuu.org/connect/{sid}"
    page = client.get(f"/connect/{sid}")
    assert page.status_code == 200 and "Crew" in page.text and "Hype" in page.text and "/go/" in page.text
    go = client.get(f"/go/{sid}/discord", follow_redirects=False)
    assert go.status_code == 302 and go.headers["location"].startswith("https://discord.com/oauth2/authorize")
    tg = client.get(f"/go/{sid}/telegram", follow_redirects=False)
    assert tg.headers["location"] == f"https://t.me/KreuuBot?startgroup={sid}"
    assert client.get(f"/api/v1/setups/{sid}").json()["status"] == "pending"
    cb = client.get(f"/api/v1/discord/callback?state={sid}&guild_id=998877665544", follow_redirects=False)
    assert cb.status_code == 303 and cb.headers["location"] == f"/connect/{sid}?connected=1"
    assert client.get(f"/api/v1/setups/{sid}").json()["status"] == "connected"
    groups = client.get("/me/groups", headers=headers).json()["items"]
    assert len(groups) == 1 and groups[0]["group_key"] == "discord:998877665544"
    assert client.get("/groups/discord:998877665544/decisions", headers=headers).status_code == 200
    assert client.get("/connect/doesnotexist").status_code == 404


def test_group_history_is_private_to_the_account(client):
    session = client.post("/auth/register", json={
        "name": "Ada", "email": "ada@example.com", "password": "Secret123",
    }).json()
    other = client.post("/auth/register", json={
        "name": "Bea", "email": "bea@example.com", "password": "Secret123",
    }).json()
    headers = {"Authorization": "Bearer " + session["access_token"]}
    other_headers = {"Authorization": "Bearer " + other["access_token"]}
    setup = client.post("/api/v1/setups", json=SETUP, headers=headers).json()
    client.get(f"/api/v1/discord/callback?state={setup['setup_id']}&guild_id=998877665544")

    assert client.get("/me/groups", headers=other_headers).json()["items"] == []
    assert client.get("/groups/discord:998877665544/decisions", headers=other_headers).status_code == 404


def test_password_reset_does_not_claim_to_send_an_email(client):
    response = client.post("/auth/forgot-password", json={"email": "ada@example.com"})
    assert response.status_code == 501
    assert "not available yet" in response.json()["error"]


def test_avatars_and_personas(client):
    items = client.get("/api/v1/personas").json()["items"]
    assert {i["key"] for i in items} >= {"guide", "challenger", "scribe", "padi"}
    img = client.get("/static/avatars/padi.png")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    assert client.get("/static/avatars/../config.py").status_code == 404


def test_dashboard_flow(client):
    r = client.post("/auth/register", json={"email": "u@x.co", "password": "Secret123", "name": "Ada"})
    assert r.status_code == 201
    h = {"Authorization": "Bearer " + r.json()["access_token"]}
    assert client.get("/me", headers=h).json()["name"] == "Ada"
    assert client.patch("/me/preferences", headers=h, json={"purposes": ["research"], "evil": 1}).json() == {
        "purposes": ["research"]}
    a = client.post("/assistant/requests", headers=h, json={"task_type": "brainstorm", "prompt": "Names for a tutoring app"})
    assert a.status_code == 201 and a.json()["response"]
    assert len(client.get("/assistant/requests", headers=h).json()["items"]) == 1
    assert client.get("/me").status_code == 401
    assert client.get("/me", headers={"Authorization": "Bearer junk"}).json()["error"]


def test_cors_for_website(client):
    r = client.options("/api/v1/waitlist", headers={"Origin": "https://kreuu.org",
                                                    "Access-Control-Request-Method": "POST"})
    assert r.status_code == 200 and r.headers.get("access-control-allow-origin")


def test_homepage_is_the_connected_website(client):
    r = client.get("/")
    assert r.status_code == 200 and "KREUU" in r.text and "API_BASE: location.origin," in r.text and "startForm" in r.text
    assert client.get("/health").json()["discord_bot"] == "off"


def test_terms_and_privacy_addresses(client):
    assert client.get("/terms", follow_redirects=False).headers["location"] == "/#/terms"
    assert client.get("/privacy", follow_redirects=False).headers["location"] == "/#/privacy"
