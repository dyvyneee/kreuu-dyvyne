"""The KREUU team's private admin site: email-code sign-in for team emails only, its own address, actions."""
import importlib

import pytest
from fastapi.testclient import TestClient


def make_client(monkeypatch, tmp_path, **env):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("KREUU_AI_PROVIDER", "mock")
    monkeypatch.setenv("KREUU_JWT_SECRET", "x" * 40)
    monkeypatch.setenv("KREUU_ADMIN_EMAILS", "hello@kreuu.org, jp@kreuu.org")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    from app.core import container
    container.get_container.cache_clear()
    import app.main
    importlib.reload(app.main)
    c = container.get_container()
    box = []
    monkeypatch.setattr(type(c.notifier), "email_on", property(lambda self: True))
    monkeypatch.setattr(c.notifier, "mail_person", lambda to, subj, body, background=True: box.append((to, subj, body)) or True)
    monkeypatch.setattr(c.notifier, "_deliver", lambda *a, **k: None)
    return TestClient(app.main.app), c, box


def team_signin(client, box, email="jp@kreuu.org", host=None):
    kw = {"headers": {"host": host}} if host else {}
    client.post("/api/v1/admin/code", json={"email": email}, **kw)
    code = [m for m in box if m[0] == email][-1][1].split()[0]
    r = client.post("/api/v1/admin/verify", json={"email": email, "code": code}, **kw).json()
    return {"authorization": f"Bearer {r['token']}", **({"host": host} if host else {})}


def test_only_team_emails_get_in(monkeypatch, tmp_path):
    client, c, box = make_client(monkeypatch, tmp_path)
    a = client.post("/api/v1/admin/code", json={"email": "jp@kreuu.org"}).json()
    b = client.post("/api/v1/admin/code", json={"email": "stranger@x.co"}).json()
    assert a["message"].startswith("We've sent") and b["message"].startswith("We've sent")  # no hint who's on the team
    assert [m[0] for m in box] == ["jp@kreuu.org"]                                          # stranger got nothing
    assert client.get("/api/v1/admin/summary").status_code == 401
    h = team_signin(client, box)
    d = client.get("/api/v1/admin/summary", headers=h).json()
    assert d["me"] == "jp@kreuu.org" and "storage" in d["status"]
    # a normal user session is not a team session
    client.post("/api/v1/account/code", json={"email": "ada@x.co", "adult": True})
    code = [m for m in box if m[0] == "ada@x.co"][-1][1].split()[0]
    user = client.post("/api/v1/account/verify", json={"email": "ada@x.co", "code": code}).json()["token"]
    assert client.get("/api/v1/admin/summary", headers={"authorization": f"Bearer {user}"}).status_code == 401
    # removed from the team list: access ends at once
    c.accounts.admin_emails.discard("jp@kreuu.org")
    assert client.get("/api/v1/admin/summary", headers=h).status_code == 401


def test_team_site_lives_only_on_its_own_address(monkeypatch, tmp_path):
    client, c, box = make_client(monkeypatch, tmp_path, KREUU_ADMIN_HOST="admin.kreuu.org")
    assert "Team sign-in" in client.get("/", headers={"host": "admin.kreuu.org"}).text
    assert "Team sign-in" not in client.get("/", headers={"host": "kreuu.org"}).text
    r = client.get("/admin", headers={"host": "kreuu.org"}, follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "https://admin.kreuu.org/"
    assert client.post("/api/v1/admin/code", json={"email": "jp@kreuu.org"},
                       headers={"host": "kreuu.org"}).status_code == 404
    h = team_signin(client, box, host="admin.kreuu.org")
    assert client.get("/api/v1/admin/summary", headers=h).status_code == 200
    assert client.get("/api/v1/admin/summary", headers={**h, "host": "kreuu.org"}).status_code == 404


def test_team_actions_links_codes_complaints_and_audit(monkeypatch, tmp_path):
    client, c, box = make_client(monkeypatch, tmp_path)
    h = team_signin(client, box)
    client.post("/api/v1/account/code", json={"email": "ada@x.co", "adult": True})
    code = [m for m in box if m[0] == "ada@x.co"][-1][1].split()[0]
    user = {"authorization": "Bearer " + client.post("/api/v1/account/verify",
                                                     json={"email": "ada@x.co", "code": code}).json()["token"]}
    sid = client.post("/api/v1/setups", headers=user, json={"adult": True, "members_13": True, "app": "discord", "group_name": "Crew"}).json()["setup_id"]
    c.website.connect_group(sid, "discord:42", "Crew server", {"platform": "discord", "id": "9", "name": "sram"})
    c.support.store.add_signup("support", "ada@x.co", {"last_message": "KREUU isn't replying", "transcript": "..."})

    d = client.get("/api/v1/admin/summary", headers=h).json()
    g = d["groups"][0]
    assert (g["owner"], g["status"], g["installer"]["name"], g["group_key"]) == ("ada@x.co", "connected", "sram", "discord:42")
    assert d["accounts"][0]["email"] == "ada@x.co" and d["accounts"][0]["groups"] == 1
    assert d["counts"]["open_complaints"] == 1

    link = client.post("/api/v1/admin/action", headers=h, json={"action": "link", "setup_id": sid}).json()["link"]
    key = link.split("?k=")[1]
    assert client.post("/api/v1/manage/view", json={"key": key}).json()["groups"][0]["group_name"] == "Crew"

    assert client.post("/api/v1/admin/action", headers=h, json={"action": "send_code", "email": "ada@x.co"}).json()["ok"]
    cid = d["support"][0]["id"]
    client.post("/api/v1/admin/action", headers=h, json={"action": "resolve", "signup_id": cid, "note": "Fixed token"})
    d = client.get("/api/v1/admin/summary", headers=h).json()
    assert d["counts"]["open_complaints"] == 0 and d["support"][0]["data"]["resolved_by"] == "jp@kreuu.org"

    assert client.post("/api/v1/admin/action", headers=h, json={"action": "sign_out_user", "email": "ada@x.co"}).json()["ended"] == 1
    assert client.post("/api/v1/account/me", headers=user).status_code == 401
    client.post("/api/v1/admin/action", headers=h, json={"action": "delete_group", "group_key": "discord:42"})
    assert c.store.get_setup(sid)["status"] == "deleted"
    actions = [a["data"]["action"] for a in client.get("/api/v1/admin/summary", headers=h).json()["audit"]]
    assert {"signed in", "made dashboard link", "sent sign-in code", "resolved complaint",
            "signed out user", "deleted group data"} <= set(actions)
    assert client.post("/api/v1/admin/action", json={"action": "link", "setup_id": sid}).status_code == 401
