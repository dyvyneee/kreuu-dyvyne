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


def signin(client, monkeypatch, email="ada@x.co"):
    """Sign in like a real person: ask for a code, read it from the (captured) email, type it in."""
    from app.core.container import get_container
    c = get_container()
    box = []
    monkeypatch.setattr(type(c.notifier), "email_on", property(lambda self: True))
    monkeypatch.setattr(c.notifier, "mail_person", lambda to, subj, body, background=True: box.append((to, subj, body)) or True)
    monkeypatch.setattr(c.notifier, "_deliver", lambda *a, **k: None)
    assert client.post("/api/v1/account/code", json={"email": email, "adult": True}).status_code == 200
    code = [m for m in box if m[0] == email.strip().lower()][-1][1].split()[0]
    token = client.post("/api/v1/account/verify", json={"email": email, "code": code}).json()["token"]
    return {"authorization": f"Bearer {token}"}, box


def test_setup_needs_a_verified_email_and_belongs_to_it(client, monkeypatch):
    r = client.post("/api/v1/setups", json={"adult": True, "members_18": True, "email": "ada@x.co", "app": "discord", "group_name": "Crew"})
    assert r.status_code == 401 and r.json()["needs_verification"]
    h, _ = signin(client, monkeypatch, "Ada@X.co")
    d = client.post("/api/v1/setups", headers=h, json={"adult": True, "members_18": True, "email": "someone-else@x.co", "app": "discord",
                                                       "group_name": "Crew"}).json()
    me = client.post("/api/v1/account/me", headers=h).json()
    assert me["email"] == "ada@x.co" and [g["group_name"] for g in me["groups"]] == ["Crew"]
    assert me["groups"][0]["connect_code"] == d["setup_id"]
    assert client.post("/api/v1/account/me").status_code == 401
    client.post("/api/v1/account/signout", headers=h)
    assert client.post("/api/v1/account/me", headers=h).status_code == 401


def test_sign_in_codes_are_single_use_limited_and_expire(client, monkeypatch):
    from app.core.container import get_container
    c = get_container()
    box = []
    monkeypatch.setattr(type(c.notifier), "email_on", property(lambda self: True))
    monkeypatch.setattr(c.notifier, "mail_person", lambda to, subj, body, background=True: box.append(subj) or True)
    client.post("/api/v1/account/code", json={"email": "bo@x.co", "adult": True})
    code = box[-1].split()[0]
    assert len(code) == 6 and code.isdigit()
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        assert client.post("/api/v1/account/verify", json={"email": "bo@x.co", "code": wrong}).status_code == 422
    r = client.post("/api/v1/account/verify", json={"email": "bo@x.co", "code": code})
    assert r.status_code == 422 and "Too many" in r.json()["error"]
    client.post("/api/v1/account/code", json={"email": "bo@x.co", "adult": True})
    code = box[-1].split()[0]
    assert client.post("/api/v1/account/verify", json={"email": "bo@x.co", "code": code[:3] + " " + code[3:]}).status_code == 200
    assert client.post("/api/v1/account/verify", json={"email": "bo@x.co", "code": code}).status_code == 422  # used
    client.post("/api/v1/account/code", json={"email": "bo@x.co", "adult": True})
    code = box[-1].split()[0]
    import app.services.accounts as a
    monkeypatch.setattr(a.time, "time", lambda: 10 ** 11)
    r = client.post("/api/v1/account/verify", json={"email": "bo@x.co", "code": code})
    assert r.status_code == 422 and "expired" in r.json()["error"]


def test_dashboard_change_settings_and_see_who_added_kreuu(client, monkeypatch):
    from app.core.container import get_container
    c = get_container()
    h, box = signin(client, monkeypatch)
    d = client.post("/api/v1/setups", headers=h, json={"adult": True, "members_18": True, "app": "telegram", "group_name": "Crew", "persona": "guide"}).json()
    sid = d["setup_id"]
    assert client.post("/api/v1/account/me", headers=h).json()["groups"][0]["status"] == "pending"

    # someone adds KREUU through the link (their Telegram account can use any email)
    c.website.connect_group(sid, "telegram:-55", "Final year crew", {"platform": "telegram", "id": "77", "name": "Sram"})
    g = client.post("/api/v1/account/me", headers=h).json()["groups"][0]
    assert g["status"] == "connected" and g["connected_to"] == "Final year crew" and g["installer"]["name"] == "Sram"
    assert any("KREUU joined Final year crew" in m[1] and "added by Sram" in m[2] for m in box)  # owner is told

    r = client.post(f"/api/v1/account/groups/{sid}", headers=h, json={"changes": {
        "persona": "padi", "reply_mode": "mention", "timezone": "Europe/London", "notes": "Keep it short",
        "challenge_ideas": False}}).json()
    assert r["settings"]["persona"] == "padi"
    s = c.store.get_settings("telegram:-55")
    assert (s.persona, s.reply_mode, s.timezone, s.challenge_ideas) == ("padi", "mention", "Europe/London", False)
    assert "Keep it short" in s.custom_instructions
    bad = client.post(f"/api/v1/account/groups/{sid}", headers=h, json={"changes": {"timezone": "Mars/Base"}})
    assert bad.status_code == 422

    # another account can't touch it
    h2, _ = signin(client, monkeypatch, "eve@x.co")
    assert client.post(f"/api/v1/account/groups/{sid}", headers=h2, json={"changes": {"persona": "hype"}}).status_code == 422

    c.store.add_message(Message(platform="telegram", group_id="-55", author_id="a", author_name="A", text="hi"))
    assert client.post(f"/api/v1/account/groups/{sid}/forget", headers=h).status_code == 422   # needs "CLEAR"
    out = client.post(f"/api/v1/account/groups/{sid}/forget", headers=h, json={"confirm": "clear"}).json()
    assert out["cleared"]["messages"] == 1 and "record" in out                                    # a copy comes back
    c.lifecycle.removed("telegram:-55")
    g = client.post("/api/v1/account/me", headers=h).json()["groups"][0]
    assert g["status"] == "removed" and g["delete_after"] > time.time() + 29 * 86400


def test_a_group_belongs_to_one_account(client, monkeypatch):
    from app.core.container import get_container
    from app.services.website import FormError
    c = get_container()
    h1, _ = signin(client, monkeypatch, "ada@x.co")
    h2, _ = signin(client, monkeypatch, "eve@x.co")
    a = client.post("/api/v1/setups", headers=h1, json={"adult": True, "members_18": True, "app": "discord", "group_name": "Crew"}).json()["setup_id"]
    e = client.post("/api/v1/setups", headers=h2, json={"adult": True, "members_18": True, "app": "discord", "group_name": "Mine now"}).json()["setup_id"]
    a2 = client.post("/api/v1/setups", headers=h1, json={"adult": True, "members_18": True, "app": "discord", "group_name": "Crew v2"}).json()["setup_id"]
    c.website.connect_group(a, "discord:999", "Crew server")
    with pytest.raises(FormError, match="another KREUU account"):
        c.website.connect_group(e, "discord:999", "Crew server")       # Eve can't take over Ada's server
    c.website.connect_group(a2, "discord:999", "Crew server")          # Ada setting it up again is fine
    assert c.store.get_setup(a)["status"] == "replaced" and c.store.get_setup(a2)["status"] == "connected"
    with pytest.raises(FormError, match="already connected"):
        c.website.connect_group(a2, "discord:111", "Other server")      # one link, one group


def test_private_links_still_work(client, monkeypatch):
    h, _ = signin(client, monkeypatch)
    d = client.post("/api/v1/setups", headers=h, json={"adult": True, "members_18": True, "app": "discord", "group_name": "Crew"}).json()
    v = client.post("/api/v1/manage/view", json={"keys": [d["manage_key"], "x" * 30]}).json()
    assert v["invalid"] == ["x" * 30] and v["groups"][0]["group_name"] == "Crew"
    assert "ada@x.co" not in str(v)                                    # a link never reveals the email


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



def test_export_progress_report_in_chat_and_share_page(client, monkeypatch):
    from app.core.container import get_container
    from app.core.ai.types import ActionItem
    c = get_container()
    h, _ = signin(client, monkeypatch)
    sid = client.post("/api/v1/setups", headers=h, json={"adult": True, "members_18": True, "app": "telegram", "group_name": "Crew"}).json()["setup_id"]
    assert client.post(f"/api/v1/account/groups/{sid}/progress", headers=h).json()["ready"] is False
    c.store.complete_setup(sid, "telegram:-77", "Final year crew")
    c.store.add_decision(Decision(group_key="telegram:-77", text="Present on Friday", decided_by="Ada"))
    c.store.add_action_item(ActionItem(group_key="telegram:-77", task="Send the deck", owner="Chidi", due="Thu"))

    # in chat: no AI call needed, and it says how to get a shareable page
    r = c.engine.receive(Message(platform="telegram", group_id="-77", author_id="1", author_name="Ada",
                                 text="@KREUU export", ts=int(time.time()), is_direct=True))
    assert "Present on Friday" in r.text and "Send the deck → Chidi" in r.text and "My groups" in r.text

    # dashboard
    p = client.post(f"/api/v1/account/groups/{sid}/progress", headers=h).json()
    assert p["name"] == "Final year crew" and p["decisions"][0]["text"] == "Present on Friday"
    assert p["open"][0]["owner"] == "Chidi" and "- [ ] Send the deck" in p["markdown"] and p["share_url"] == ""

    # owner switches the read-only page on
    url = client.post(f"/api/v1/account/groups/{sid}/share", headers=h, json={"on": True}).json()["share_url"]
    path = "/" + url.split("://", 1)[1].split("/", 1)[1]
    page = client.get(path)
    assert page.status_code == 200 and "Present on Friday" in page.text and "noindex" in page.headers["x-robots-tag"]
    r = c.engine.receive(Message(platform="telegram", group_id="-77", author_id="1", author_name="Ada",
                                 text="@KREUU progress report", ts=int(time.time()) + 5, is_direct=True))
    assert url in r.text
    # another account can't read or share it; switching off kills the link
    h2, _ = signin(client, monkeypatch, "eve@x.co")
    assert client.post(f"/api/v1/account/groups/{sid}/progress", headers=h2).status_code in (403, 404, 422)
    client.post(f"/api/v1/account/groups/{sid}/share", headers=h, json={"on": False})
    assert client.get(path).status_code == 404
    assert "Disallow: /p/" in client.get("/robots.txt").text
