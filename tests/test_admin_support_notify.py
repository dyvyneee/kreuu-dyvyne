import importlib
import json

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.services import notify as notify_mod
from app.services.notify import Notifier
from app.services.support import SupportService
from app.core.store.sql import SQLStore


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("KREUU_AI_PROVIDER", "mock")
    monkeypatch.setenv("KREUU_REQUIRE_VERIFIED_EMAIL", "0")  # this file tests other things
    monkeypatch.setenv("KREUU_JWT_SECRET", "x" * 40)
    monkeypatch.setenv("KREUU_ADMIN_KEY", "s3cret-admin")
    from app.core import container
    container.get_container.cache_clear()
    import app.main
    importlib.reload(app.main)
    return TestClient(app.main.app)


def test_admin_needs_password_and_lists_signups(client):
    client.post("/api/v1/waitlist", json={"email": "ada@x.co", "name": "Ada"})
    client.post("/api/v1/setups", json={"adult": True, "members_18": True, "email": "d@x.co", "app": "discord", "group_name": "Crew", "persona": "padi"})
    client.post("/api/v1/feedback", json={"message": "Loved the demo!", "rating": "5"})
    assert client.get("/api/v1/admin/summary").status_code == 401
    assert client.get("/api/v1/admin/summary", headers={"x-admin-key": "wrong"}).status_code == 401
    d = client.get("/api/v1/admin/summary", headers={"x-admin-key": "s3cret-admin"}).json()
    assert d["counts"]["waitlist"] == 1 and d["counts"]["setups"] == 1 and d["counts"]["feedback"] == 1
    assert d["waitlist"][0]["email"] == "ada@x.co" and d["groups"][0]["group_name"] == "Crew"
    csv = client.get("/api/v1/admin/export/waitlist.csv?key=s3cret-admin")
    assert csv.status_code == 200 and "ada@x.co" in csv.text and csv.headers["content-type"].startswith("text/csv")
    assert "Team sign-in" in client.get("/admin").text


def test_health_reports_storage_and_alerts(client):
    h = client.get("/health").json()
    assert h["email_alerts"] == "off" and h["sheet_alerts"] == "off" and "storage" in h


def test_support_answers_and_escalates(client):
    r = client.post("/api/v1/support", json={"messages": [{"role": "user", "content": "How do I add KREUU?"}]}).json()
    assert r["reply"] and r["escalate"] is False
    r = client.post("/api/v1/support", json={"email": "angry@x.co", "messages": [
        {"role": "user", "content": "I want to complain, the bot is not working in my group"}]}).json()
    assert r["escalate"] is True and "hello@kreuu.org" in r["reply"]
    d = client.get("/api/v1/admin/summary", headers={"x-admin-key": "s3cret-admin"}).json()
    assert d["counts"]["support"] == 1 and d["support"][0]["email"] == "angry@x.co"
    assert client.post("/api/v1/support", json={"messages": []}).status_code == 422


def test_support_tag_and_daily_limit():
    store = SQLStore("sqlite:///:memory:")
    svc = SupportService(lambda s, u, n: "[ESCALATE] So sorry about that.", store, None, daily_limit=2)
    r = svc.reply([{"role": "user", "content": "please delete my data"}], "1.2.3.4")
    assert r["escalate"] and "hello@kreuu.org" in r["reply"] and "[ESCALATE]" not in r["reply"]
    svc.reply([{"role": "user", "content": "hi"}], "1.2.3.4")
    assert "limit" in svc.reply([{"role": "user", "content": "hi again"}], "1.2.3.4")["reply"]


def test_email_and_sheet_notifications(monkeypatch):
    sent, posted = [], []

    class FakeSMTP:
        def __init__(self, host, port, context=None, timeout=None):
            sent.append((host, port))
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def login(self, u, p): sent.append(("login", u))
        def send_message(self, m): sent.append(("msg", m["To"], m["Subject"], m["Reply-To"], m.get_content()))

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n): return b"ok"

    monkeypatch.setattr(notify_mod.smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(notify_mod.urllib.request, "urlopen", lambda req, timeout: posted.append(json.loads(req.data)) or Resp())
    n = Notifier(Settings(smtp_password="pw", sheets_webhook_url="https://script.google.com/macros/s/x/exec"))
    n.event("waitlist", {"email": "ada@x.co", "name": "Ada", "password": "never"}, background=False)
    assert sent[0] == ("mail.spacemail.com", 465) and sent[1] == ("login", "hello@kreuu.org")
    msg = sent[2]
    assert msg[1] == "hello@kreuu.org" and "waitlist" in msg[2] and msg[3] == "ada@x.co" and "never" not in msg[4]
    assert posted[0]["kind"] == "waitlist" and posted[0]["email"] == "ada@x.co" and "password" not in posted[0]


def test_notifications_never_break_signups(monkeypatch):
    def boom(*a, **k):
        raise OSError("mail server down")
    monkeypatch.setattr(notify_mod.smtplib, "SMTP_SSL", boom)
    Notifier(Settings(smtp_password="pw")).event("waitlist", {"email": "a@b.co"}, background=False)  # no exception
