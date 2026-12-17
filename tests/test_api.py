import importlib
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("KREUU_AI_PROVIDER", "mock")
    monkeypatch.setenv("KREUU_REQUIRE_VERIFIED_EMAIL", "0")  # this file tests other things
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


SETUP = {"adult": True, "members_13": True, "name": "D", "email": "d@x.co", "app": "discord", "group_name": "Crew", "persona": "warm",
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
    monkeypatch.setattr(adapter, "_call", lambda *args: {"ok": True, "result": {"username": "kreuu_bot"}})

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
    out = client.post("/api/v1/setups", json=SETUP).json()
    sid = out["setup_id"]
    assert out["link"] == f"https://api.kreuu.org/connect/{sid}"
    page = client.get(f"/connect/{sid}")
    assert page.status_code == 200 and "Crew" in page.text and "Hype" in page.text and "/go/" in page.text
    go = client.get(f"/go/{sid}/discord", follow_redirects=False)
    assert go.status_code == 302 and go.headers["location"].startswith("https://discord.com/oauth2/authorize")
    tg = client.get(f"/go/{sid}/telegram", follow_redirects=False)
    assert tg.headers["location"] == f"https://t.me/KreuuBot?startgroup={sid}"
    assert client.get(f"/api/v1/setups/{sid}").json()["status"] == "pending"
    # a server id typed into the address proves nothing: without Discord's code exchange it's refused
    cb = client.get(f"/api/v1/discord/callback?state={sid}&guild_id=998877665544", follow_redirects=False)
    assert cb.status_code == 200 and "prove which server" in cb.text and f"@KREUU connect {sid}" in cb.text
    assert client.get(f"/api/v1/setups/{sid}").json()["status"] == "pending"
    assert client.get("/connect/doesnotexist").status_code == 404


def test_avatars_and_personas(client):
    items = client.get("/api/v1/personas").json()["items"]
    assert {i["key"] for i in items} >= {"guide", "challenger", "scribe", "padi"}
    img = client.get("/static/avatars/padi.png")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    assert client.get("/static/avatars/../config.py").status_code == 404


def test_old_password_accounts_are_retired_by_default(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t2.db")
    monkeypatch.setenv("KREUU_AI_PROVIDER", "mock")
    monkeypatch.setenv("KREUU_JWT_SECRET", "x" * 40)
    monkeypatch.setenv("KREUU_PUBLIC_BASE_URL", "https://api.kreuu.org")
    from app.core import container as cont
    cont.get_container.cache_clear() if hasattr(cont.get_container, "cache_clear") else None
    import importlib
    import app.main as main
    importlib.reload(main)
    from fastapi.testclient import TestClient
    c = TestClient(main.app)
    r = c.post("/auth/register", json={"email": "u@x.co", "password": "Secret123", "name": "Ada"})
    assert r.status_code == 410                                  # no unverified accounts, no unlimited AI
    assert c.post("/assistant/requests", json={"prompt": "hi"}).status_code == 410
    page = c.get("/privacy")
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert page.headers["x-content-type-options"] == "nosniff" and "max-age" in page.headers["strict-transport-security"]
    assert c.get("/vendor/fonts.css").status_code == 200 and c.get("/vendor/../config.py").status_code == 404
    assert "cdn.jsdelivr" not in c.get("/").text and "cdnjs" not in c.get("/").text
    cors = c.options("/api/v1/support", headers={"origin": "https://evil.example", "access-control-request-method": "POST"})
    assert cors.headers.get("access-control-allow-origin") != "https://evil.example"


def test_visitor_address_cannot_be_faked():
    from starlette.requests import Request
    from app.api.routes import client_ip
    req = Request({"type": "http", "headers": [(b"x-forwarded-for", b"6.6.6.6, 203.0.113.9"),
                                               (b"cf-connecting-ip", b"7.7.7.7")], "client": ("10.0.0.1", 1)})
    assert client_ip(req) == "203.0.113.9"                      # the entry Railway added, not what was typed


def test_dashboard_flow(client, monkeypatch):
    import dataclasses
    from app.core.container import get_container
    c = get_container()
    object.__setattr__(c, "settings", dataclasses.replace(c.settings, legacy_accounts=True))   # KREUU_LEGACY_ACCOUNTS=1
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


def test_icons_previews_and_seo_files(client):
    html = client.get("/").text
    for tag in ('property="og:image" content="https://kreuu.org/og.png"', 'name="twitter:card"', 'rel="icon"',
                'application/ld+json', 'rel="canonical"'):
        assert tag in html
    for name, kind in (("og.png", "image/png"), ("favicon.ico", "image/x-icon"), ("apple-touch-icon.png", "image/png"),
                       ("icon-512.png", "image/png")):
        r = client.get(f"/{name}")
        assert r.status_code == 200 and r.headers["content-type"].startswith(kind) and len(r.content) > 500
    robots = client.get("/robots.txt").text
    assert "Disallow: /admin" in robots and "Sitemap:" in robots
    assert "<urlset" in client.get("/sitemap.xml").text
    assert client.get("/site.webmanifest").json()["name"] == "KREUU"
    assert client.get("/nope.png").status_code == 404
    assert client.get("/health").json()["status"] == "ok"          # real routes still win
