"""People's dashboard, spam guard, and automatic deletion after KREUU is removed."""
import importlib
import time

import pytest
from fastapi.testclient import TestClient

from app.core.ai import spam
from app.core.ai.spam import SpamGuard
from app.core.ai.types import Decision, Message
from app.core.store.sql import SQLStore
from app.services.lifecycle import GroupLifecycle


# ------------------------------------------------------------------ spam guard
def test_spam_guard_limits_people_groups_and_duplicates():
    g = SpamGuard(user_per_min=3, group_per_min=5)
    t = 1000.0
    assert [g.check("tg:1", "ada", f"q{i}", t + i) for i in range(3)] == [spam.OK] * 3
    assert g.check("tg:1", "ada", "q3", t + 3) == spam.WARN          # 4th in a minute: warned once
    assert g.check("tg:1", "ada", "q4", t + 4) == spam.DROP          # then silent
    assert g.check("tg:1", "ada", "q5", t + 61) == spam.OK           # a minute later: fine again
    assert g.check("tg:1", "bo", "same", t + 70) == spam.OK
    assert g.check("tg:1", "bo", "  SAME ", t + 75) == spam.DROP     # same request again straight away
    assert g.check("tg:2", "bo", "same", t + 75) == spam.OK          # other groups unaffected


def test_spam_guard_group_wide_limit():
    g = SpamGuard(user_per_min=10, group_per_min=3)
    assert [g.check("d:1", f"u{i}", "hi", 50 + i) for i in range(3)] == [spam.OK] * 3
    assert g.check("d:1", "u9", "hi", 54) == spam.WARN
    assert g.check("d:1", "u8", "hi", 55) == spam.DROP


def test_engine_stays_quiet_when_flooded(tmp_path):
    from tests.test_long_memory_and_tools import Spy
    from app.core.ai.engine import KreuuEngine
    eng = KreuuEngine(SQLStore(f"sqlite:///{tmp_path}/s.db"), Spy(), spam_user_per_min=2)
    m = lambda text, ts: Message(platform="telegram", group_id="7", author_id="u1", author_name="Ada Obi",
                                 text=text, ts=ts)
    assert eng.receive(m("@KREUU one?", 100)) and eng.receive(m("@KREUU two?", 101))
    warn = eng.receive(m("@KREUU three?", 102))
    assert warn and "Easy, Ada" in warn.text
    assert eng.receive(m("@KREUU four?", 103)) is None


# ------------------------------------------------------------------ removal and deletion
def test_removed_group_is_deleted_after_30_days_unless_readded(tmp_path):
    store = SQLStore(f"sqlite:///{tmp_path}/l.db")
    life = GroupLifecycle(store, retention_days=90, removed_days=30)
    now = int(time.time())
    for key in ("telegram:1", "telegram:2"):
        store.add_message(Message(platform="telegram", group_id=key[9:], author_id="a", author_name="A",
                                  text="our plan", ts=now))
        store.add_decision(Decision(group_key=key, text="Ship Friday"))
    life.removed("telegram:1")
    life.removed("telegram:2")
    life.returned("telegram:2")                                         # added back: deletion cancelled
    assert life.sweep(now + 29 * 86400)["purged"] == []                 # not yet
    assert life.sweep(now + 31 * 86400)["purged"] == ["telegram:1"]
    assert store.count_messages("telegram:1") == 0 and store.decisions("telegram:1") == []
    assert store.count_messages("telegram:2") == 1 and store.removed_groups() == []


def test_sweep_trims_chat_older_than_90_days_in_quiet_groups(tmp_path):
    store = SQLStore(f"sqlite:///{tmp_path}/r.db")
    now = int(time.time())
    store.add_message(Message(platform="telegram", group_id="9", author_id="a", author_name="A", text="old",
                              ts=now - 100 * 86400))
    store.add_message(Message(platform="telegram", group_id="9", author_id="a", author_name="A", text="new", ts=now))
    assert GroupLifecycle(store).sweep(now)["pruned_messages"] == 1
    assert [m.text for m in store.recent_messages("telegram:9")] == ["new"]


# ------------------------------------------------------------------ dashboard API
@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("KREUU_AI_PROVIDER", "mock")
    monkeypatch.setenv("KREUU_JWT_SECRET", "x" * 40)
    from app.core import container
    container.get_container.cache_clear()
    import app.main
    importlib.reload(app.main)
    return TestClient(app.main.app)


def test_dashboard_view_update_and_forget(client):
    from app.core.container import get_container
    c = get_container()
    d = client.post("/api/v1/setups", json={"email": "ada@x.co", "app": "telegram", "group_name": "Crew",
                                            "persona": "guide"}).json()
    key = d["manage_key"]
    assert d["manage_url"].endswith("/#/dashboard?k=" + key) and len(key) >= 20
    v = client.post("/api/v1/manage/view", json={"keys": [key, "x" * 30]}).json()
    assert v["invalid"] == ["x" * 30] and v["groups"][0]["status"] == "pending"
    assert "email" not in str(v["groups"][0])                              # never shows the email back

    c.website.connect_group(d["setup_id"], "telegram:-55", "Final year crew")
    r = client.post("/api/v1/manage/update", json={"key": key, "changes": {
        "persona": "padi", "reply_mode": "mention", "timezone": "Europe/London", "notes": "Keep it short",
        "challenge_ideas": False}}).json()
    assert r["status"] == "connected" and r["connected_to"] == "Final year crew"
    s = c.store.get_settings("telegram:-55")
    assert (s.persona, s.reply_mode, s.timezone, s.challenge_ideas) == ("padi", "mention", "Europe/London", False)
    assert "Keep it short" in s.custom_instructions
    bad = client.post("/api/v1/manage/update", json={"key": key, "changes": {"timezone": "Mars/Base"}})
    assert bad.status_code == 422 and "time zone" in bad.json()["error"]
    assert client.post("/api/v1/manage/update", json={"key": "nope" * 6, "changes": {}}).status_code == 422

    c.store.add_message(Message(platform="telegram", group_id="-55", author_id="a", author_name="A", text="hi"))
    assert client.post("/api/v1/manage/forget", json={"key": key}).json()["cleared"]["messages"] == 1

    c.lifecycle.removed("telegram:-55")
    v = client.post("/api/v1/manage/view", json={"key": key}).json()["groups"][0]
    assert v["status"] == "removed" and v["delete_after"] > time.time() + 29 * 86400


def test_email_links_without_leaking_who_signed_up(client, monkeypatch):
    from app.core.container import get_container
    c = get_container()
    client.post("/api/v1/setups", json={"email": "ada@x.co", "app": "discord", "group_name": "Crew"})
    sent = []
    monkeypatch.setattr(type(c.notifier), "email_on", property(lambda self: True))
    monkeypatch.setattr(c.notifier, "mail_person", lambda to, subj, body, background=True: sent.append((to, body)))
    a = client.post("/api/v1/manage/email", json={"email": "ada@x.co"}).json()
    b = client.post("/api/v1/manage/email", json={"email": "nobody@x.co"}).json()
    assert a == b                                                          # same answer either way
    assert len(sent) == 1 and sent[0][0] == "ada@x.co" and "/#/dashboard?k=" in sent[0][1]
    link_key = sent[0][1].split("?k=")[1].split()[0]
    assert client.post("/api/v1/manage/view", json={"key": link_key}).json()["groups"][0]["group_name"] == "Crew"
    for _ in range(3):
        client.post("/api/v1/manage/email", json={"email": "ada@x.co"})
    assert client.post("/api/v1/manage/email", json={"email": "ada@x.co"}).status_code == 422  # rate limited


def test_telegram_removal_schedules_deletion(client, monkeypatch):
    from app.core.container import get_container
    from app.integrations.telegram import adapter
    c = get_container()
    monkeypatch.setattr(adapter, "_send", lambda *a, **k: None)
    object.__setattr__(c.settings, "telegram_bot_token", "123:abc") if hasattr(c.settings, "__dataclass_fields__") else None
    left = {"update_id": 1, "my_chat_member": {"chat": {"id": -77, "type": "group", "title": "Crew"},
            "old_chat_member": {"status": "member"}, "new_chat_member": {"status": "kicked"}}}
    adapter.handle_update(left, c)
    assert [r["group_key"] for r in c.store.removed_groups()] == ["telegram:-77"]
    back = {"update_id": 2, "my_chat_member": {"chat": {"id": -77, "type": "group", "title": "Crew"},
            "old_chat_member": {"status": "left"}, "new_chat_member": {"status": "member"}}}
    adapter.handle_update(back, c)
    assert c.store.removed_groups() == []


def test_sign_in_with_a_six_digit_email_code(client, monkeypatch):
    from app.core.container import get_container
    c = get_container()
    client.post("/api/v1/setups", json={"email": "Ada@X.co", "app": "discord", "group_name": "Crew"})
    client.post("/api/v1/setups", json={"email": "ada@x.co", "app": "telegram", "group_name": "Family"})
    sent = []
    monkeypatch.setattr(type(c.notifier), "email_on", property(lambda self: True))
    monkeypatch.setattr(c.notifier, "mail_person", lambda to, subj, body, background=True: sent.append((to, subj)))
    a = client.post("/api/v1/manage/code", json={"email": "ada@x.co"}).json()
    b = client.post("/api/v1/manage/code", json={"email": "ghost@x.co"}).json()
    assert a == b and len(sent) == 1                                   # nothing reveals who signed up
    code = sent[0][1].split()[0]
    assert len(code) == 6 and code.isdigit()
    wrong = "000000" if code != "000000" else "111111"
    assert client.post("/api/v1/manage/verify", json={"email": "ada@x.co", "code": wrong}).status_code == 422
    ok = client.post("/api/v1/manage/verify", json={"email": " ADA@x.co", "code": code[:3] + " " + code[3:]}).json()
    assert len(ok["keys"]) == 2
    names = {g["group_name"] for g in client.post("/api/v1/manage/view", json={"keys": ok["keys"]}).json()["groups"]}
    assert names == {"Crew", "Family"}
    assert client.post("/api/v1/manage/verify", json={"email": "ada@x.co", "code": code}).status_code == 422  # one use


def test_code_locks_after_five_wrong_tries_and_expires(client, monkeypatch):
    from app.core.container import get_container
    c = get_container()
    client.post("/api/v1/setups", json={"email": "bo@x.co", "app": "discord", "group_name": "Crew"})
    sent = []
    monkeypatch.setattr(type(c.notifier), "email_on", property(lambda self: True))
    monkeypatch.setattr(c.notifier, "mail_person", lambda to, subj, body, background=True: sent.append(subj))
    client.post("/api/v1/manage/code", json={"email": "bo@x.co"})
    code = sent[-1].split()[0]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        client.post("/api/v1/manage/verify", json={"email": "bo@x.co", "code": wrong})
    r = client.post("/api/v1/manage/verify", json={"email": "bo@x.co", "code": code})
    assert r.status_code == 422 and "Too many" in r.json()["error"]
    client.post("/api/v1/manage/code", json={"email": "bo@x.co"})
    code = sent[-1].split()[0]
    import app.services.manage as m
    monkeypatch.setattr(m.time, "time", lambda: 10**11)
    r = client.post("/api/v1/manage/verify", json={"email": "bo@x.co", "code": code})
    assert r.status_code == 422 and "expired" in r.json()["error"]
