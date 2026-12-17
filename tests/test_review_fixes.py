"""Ryo's code review (16 Dec 2026): each test recreates one of his failure scenarios."""
import json
import threading
import time

from app.core.ai.engine import PENDING_HOURS, PROPOSAL_HEAD, KreuuEngine, _fix_units, _same_decision
from app.core.ai.providers import MockProvider
from app.core.ai.types import Decision, GroupSettings, Message
from app.core.store.sql import SQLStore

KEY = "discord:g1"
T0 = 1_800_000_000


class Scripted(MockProvider):
    """Answers decision checks with whatever the test says; everything else like the normal test AI."""
    def __init__(self, answers=None, delay=0.0):
        self.answers, self.delay, self.scans = list(answers or []), delay, 0

    def complete(self, system, user, max_tokens=700, **kw):
        if '"decisions": [' in system:
            self.scans += 1
            time.sleep(self.delay)
            a = self.answers.pop(0) if self.answers else {"decisions": []}
            if isinstance(a, str):
                return a
            import re
            lines = {t: int(n) for n, t in re.findall(r"^#(\d+) \[[^\]]*\] [^:]+: (.+)$", user, re.M)}
            for d in a["decisions"]:   # "evidence" may name lines by their text
                d["evidence"] = [lines.get(e, 0) if isinstance(e, str) else e for e in d.get("evidence", [])]
            return json.dumps(a)
        return super().complete(system, user, max_tokens)


def setup(provider=None, **settings):
    store = SQLStore("sqlite:///:memory:")
    eng = KreuuEngine(store, provider or MockProvider())
    store.save_settings(GroupSettings(group_key=KEY, **settings))
    return store, eng


def say(eng, name, text, ts, **kw):
    return eng.receive(Message(platform="discord", group_id="g1", author_id=name.lower(), author_name=name,
                               text=text, ts=ts, **kw))


def chat(eng, lines, t=T0):
    for i, (name, text) in enumerate(lines):
        say(eng, name, text, t + i * 10)


# ---------------------------------------------------------------- the record's lifecycle
def test_rejecting_a_replacement_keeps_the_confirmed_decision():
    p = Scripted([{"decisions": [{"decision": "Venue is Hall B", "evidence": [1, 2], "replaces": 1}]}])
    store, eng = setup(p, suggest_decisions=True)
    hall_a = Decision(group_key=KEY, text="Venue is Hall A", confirmed=True, ts=T0 - 100)
    store.add_decision(hall_a)
    chat(eng, [("Ada", "what about Hall B instead?"), ("Bola", "hmm maybe")])
    r = eng.receive(Message(platform="discord", group_id="g1", author_id="c", author_name="Chidi",
                            text="@KREUU what have we decided?", ts=T0 + 100))
    texts = [d.text for d in store.decisions(KEY)]
    assert "Venue is Hall A" in texts and "Venue is Hall B" in texts      # A stays in force while B is proposed
    assert "would replace 1" in r.text
    say(eng, "Ada", "no", T0 + 200, reply_to_text=r.text, replies_to_bot=True)
    assert [d.text for d in store.decisions(KEY)] == ["Venue is Hall A"]  # rejected: the record is as it was


def test_confirming_a_replacement_retires_the_old_one_in_the_same_step():
    p = Scripted([{"decisions": [{"decision": "Venue is Hall B", "evidence": [1, 2], "replaces": 1}]}])
    store, eng = setup(p, suggest_decisions=True)
    store.add_decision(Decision(group_key=KEY, text="Venue is Hall A", confirmed=True, ts=T0 - 100))
    chat(eng, [("Ada", "let's move to Hall B"), ("Bola", "agreed 👍")])
    r = say(eng, "Chidi", "@KREUU what have we decided?", T0 + 100)
    say(eng, "Ada", "yes", T0 + 200, reply_to_text=r.text, replies_to_bot=True)
    ds = store.decisions(KEY)
    assert [d.text for d in ds] == ["Venue is Hall B"] and ds[0].confirmed_by == "Ada"
    old = [d for d in store.decisions(KEY, include_inactive=True) if d.text == "Venue is Hall A"][0]
    assert not old.active and ds[0].replaces_id == old.id                 # history keeps both, linked


def test_unclear_or_wrong_answers_never_confirm():
    store, eng = setup(suggest_decisions=True)
    r = None
    for i, (n, t) in enumerate([("Ada", "let's go with jollof"), ("Bola", "fine by me 👍")]):
        r = say(eng, n, t, T0 + i * 60) or r
    assert r and PROPOSAL_HEAD in r.text
    assert say(eng, "Chidi", "yes, but let's wait for Tolu", T0 + 200) is None or \
        not any(d.confirmed for d in store.decisions(KEY))
    r2 = say(eng, "Chidi", "yes 7", T0 + 210, reply_to_text=r.text, replies_to_bot=True)
    assert "no item 7" in r2.text and not any(d.confirmed for d in store.decisions(KEY))
    say(eng, "Dayo", "no worries", T0 + 220)
    assert store.decisions(KEY)                                          # "no worries" isn't a rejection


def test_a_reply_to_an_older_proposal_uses_that_messages_own_numbers():
    p = Scripted([{"decisions": [{"decision": "Food is jollof", "evidence": [1, 2]}]},
                  {"decisions": [{"decision": "Ryo presents", "evidence": ["Ryo presents?", "ok deal, I'll present"]}]}])
    store, eng = setup(p, suggest_decisions=True)
    chat(eng, [("Ada", "jollof for food?"), ("Bola", "fine by me 👍")])
    first = say(eng, "Ryo", "@KREUU what have we decided?", T0 + 100)
    chat(eng, [("Ada", "Ryo presents?"), ("Ryo", "ok deal, I'll present")], T0 + 200)
    say(eng, "Bola", "@KREUU what have we decided?", T0 + 300)           # a new list: 1 food, 2 presenter
    say(eng, "Chidi", "yes 1", T0 + 400, reply_to_text=first.text, replies_to_bot=True)
    ds = {d.text: d.confirmed for d in store.decisions(KEY)}
    assert ds == {"Food is jollof": True, "Ryo presents": False}


def test_an_objection_is_read_before_anything_is_saved_by_silence():
    store, eng = setup(suggest_decisions=True)
    r = None
    for i, (n, t) in enumerate([("Ada", "let's go with jollof"), ("Bola", "fine by me 👍")]):
        r = say(eng, n, t, T0 + i * 60) or r
    eng.delivered(KEY, r, ts=T0 + 120)
    # the first message the next morning, past the 6 hours, is an objection to that proposal
    say(eng, "Chidi", "No, that's wrong, we never agreed", T0 + PENDING_HOURS * 3600 + 999,
        reply_to_text=r.text, replies_to_bot=True)
    assert store.decisions(KEY) == []


def test_a_late_no_undoes_a_silent_save():
    store, eng = setup(suggest_decisions=True)
    r = None
    for i, (n, t) in enumerate([("Ada", "let's go with jollof"), ("Bola", "fine by me 👍")]):
        r = say(eng, n, t, T0 + i * 60) or r
    eng.delivered(KEY, r, ["p1"], ts=T0 + 120)          # shown as one person's line: "needs someone's ✅"
    store.set_decision_scan(KEY, target="chan")
    swept = eng.sweep_decisions("discord", now_ts=T0 + 400)   # the sweep reads Bola's "fine by me"
    assert store.decisions(KEY)[0].consensus and not store.decisions(KEY)[0].confirmed
    again = swept[0]["reply"]                                  # shown again, now with the 6-hour notice
    assert "6 hours" in again.text
    eng.delivered(KEY, again, ["p2"], ts=T0 + 410)
    assert not eng.sweep_decisions("discord", now_ts=T0 + 3600) and not store.decisions(KEY)[0].confirmed
    notices = eng.sweep_decisions("discord", now_ts=T0 + 410 + PENDING_HOURS * 3600 + 5)
    assert store.decisions(KEY)[0].confirm_kind == "silence" and "no objection" in notices[0]["reply"].text
    say(eng, "Chidi", "no", T0 + PENDING_HOURS * 3600 + 2000, reply_to_id="p2", replies_to_bot=True)
    assert store.decisions(KEY) == []
    # it's kept in the history, with who said no
    hist = store.decision_history(KEY)
    assert ("rejected_late", "Chidi") in [(h["kind"], h["actor_name"]) for h in hist]


# ---------------------------------------------------------------- the scanner
def test_a_bad_ai_answer_leaves_the_messages_to_be_read_again():
    p = Scripted(["sorry, I can't help with that", {"decisions": [{"decision": "Food is jollof", "evidence": [1, 2]}]}])
    store, eng = setup(p)
    chat(eng, [("Ada", "jollof?"), ("Bola", "ok yes jollof")])
    r = say(eng, "Chidi", "@KREUU what have we decided?", T0 + 100)
    assert store.decisions(KEY) == [] and "couldn't finish checking" in r.text
    assert store.decision_scan(KEY)["last_ts"] == 0                         # checkpoint did not move
    say(eng, "Chidi", "@KREUU what have we decided?", T0 + 200)
    assert [d.text for d in store.decisions(KEY)] == ["Food is jollof"]   # read again, found


def test_two_scans_at_once_save_one_decision():
    p = Scripted([{"decisions": [{"decision": "Food is jollof", "evidence": [1, 2]}]}] * 2, delay=0.2)
    store, eng = setup(p)
    chat(eng, [("Ada", "jollof?"), ("Bola", "ok yes jollof")])
    msg = Message(platform="discord", group_id="g1", author_id="x", author_name="X", text="", ts=T0 + 100)
    s = store.get_settings(KEY)
    threads = [threading.Thread(target=eng._scan_decisions, args=(msg, s)) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(store.decisions(KEY)) == 1


def test_one_person_is_not_an_agreement_and_evidence_is_kept():
    p = Scripted([{"decisions": [{"decision": "Deadline is Friday", "evidence": [1]},
                                 {"decision": "Food is jollof", "evidence": [2, 3]}]}])
    store, eng = setup(p)
    chat(eng, [("Ada", "deadline friday lol"), ("Ada", "jollof?"), ("Bola", "yes jollof")])
    say(eng, "Chidi", "@KREUU what have we decided?", T0 + 100)
    ds = {d.text: d for d in store.decisions(KEY)}
    # one person's line is still proposed (Ryo's live test), but it can never be saved by silence
    assert not ds["Deadline is Friday"].consensus and not ds["Deadline is Friday"].confirmed
    food = ds["Food is jollof"]
    assert food.consensus and food.decided_by == "Ada, Bola"
    assert [(e["author"], e["role"]) for e in json.loads(food.evidence)] == [("Ada", "proposal"), ("Bola", "acceptance")]


def test_numbers_nobody_typed_are_never_recorded_and_changed_amounts_are_new_decisions():
    p = Scripted([{"decisions": [{"decision": "Budget is $200", "evidence": [1, 2]},
                                 {"decision": "Budget is 2000", "evidence": [1, 2]}]}])
    store, eng = setup(p)
    chat(eng, [("Ada", "budget 2000?"), ("Bola", "ok 2000 works")])
    say(eng, "Chidi", "@KREUU what have we decided?", T0 + 100)
    assert [d.text for d in store.decisions(KEY)] == ["Budget is 2000"]   # "$200" was never typed
    assert not _same_decision("Budget approved at 200", "Budget approved at 2000")
    assert _same_decision("Budget approved at 2000", "the budget approved at 2000")
    assert _fix_units("They agreed on $200 for drinks", "drinks 200 ok") == "They agreed on 200 for drinks"


def test_an_edited_message_withdraws_the_proposal_built_on_it():
    store, eng = setup(suggest_decisions=True)
    for i, (n, t) in enumerate([("Ada", "let's go with jollof"), ("Bola", "fine by me 👍")]):
        say(eng, n, t, T0 + i * 60, message_id=f"m{i}")
    assert store.decisions(KEY)
    eng.message_edited(KEY, "m0", "jollof? not sure actually")
    assert store.decisions(KEY) == []
    assert store.recent_messages(KEY, 5)[0].text == "jollof? not sure actually"


def test_catch_up_shows_the_record_and_says_when_the_check_failed():
    p = Scripted(["garbage"])
    store, eng = setup(p)
    store.add_decision(Decision(group_key=KEY, text="Setup at 13:00", confirmed=True, ts=T0 + 5))
    chat(eng, [("Ada", "setup at 13:00 then"), ("Bola", "ok")])
    r = say(eng, "Chidi", "@KREUU catch me up", T0 + 3600)
    assert "Decisions in this period" in r.text and "Setup at 13:00" in r.text
    assert "couldn't finish checking" in r.text


def test_decision_checks_have_their_own_allowance():
    store, eng = setup(MockProvider())
    eng.daily_group_limit = 3
    from app.core.ai import engine as E
    for i in range(E.DAILY_SCANS + 2):
        store.add_usage(KEY + "|scans", eng._day(Message(platform="discord", group_id="g1", author_id="a",
                                                         author_name="A", text="", ts=T0), store.get_settings(KEY)), 1)
    chat(eng, [("Ada", "let's go with jollof"), ("Bola", "fine by me 👍")])
    r = say(eng, "Chidi", "@KREUU what have we decided?", T0 + 100)
    assert "couldn't finish checking" in r.text                           # said plainly, not "no decisions"
    used, _ = store.usage(KEY, eng._day(Message(platform="discord", group_id="g1", author_id="a", author_name="A",
                                                text="", ts=T0), store.get_settings(KEY)))
    assert used == 0                                                        # the reply allowance wasn't touched


# ---------------------------------------------------------------- privacy and access
def test_private_discord_channels_keep_their_own_memory():
    from types import SimpleNamespace as NS
    from app.integrations.discord.normalise import private_channel_id
    everyone = NS()
    public = NS(id=1, guild=NS(default_role=everyone), permissions_for=lambda r: NS(view_channel=True))
    private = NS(id=2, guild=NS(default_role=everyone), permissions_for=lambda r: NS(view_channel=False))
    thread = NS(id=3, guild=public.guild, parent=private)
    assert private_channel_id(public) == "" and private_channel_id(private) == "2" and private_channel_id(thread) == "2"
    store, eng = setup(MockProvider())
    eng.receive(Message(platform="discord", group_id="g1", channel_id="2", author_id="a", author_name="Ada",
                        text="@KREUU decision: budget is 5000", ts=T0))
    assert store.decisions(KEY) == [] and store.decisions(KEY + "#2")
    assert store.get_settings(KEY + "#2").persona == store.get_settings(KEY).persona   # same settings


def test_another_account_cannot_read_a_groups_record(monkeypatch, tmp_path):
    import importlib
    from fastapi.testclient import TestClient
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("KREUU_AI_PROVIDER", "mock")
    monkeypatch.setenv("KREUU_JWT_SECRET", "x" * 40)
    from app.core import container
    container.get_container.cache_clear()
    import app.main
    importlib.reload(app.main)
    client = TestClient(app.main.app)
    c = container.get_container()
    c.store.add_decision(Decision(group_key="telegram:-5", text="secret plan"))
    # the old password accounts never proved their email: they get nothing
    tok = client.post("/auth/register", json={"email": "owner@x.co", "password": "Passw0rd!long"}).json()
    tok = tok.get("access_token") or tok.get("token") or ""
    r = client.get("/groups/telegram:-5/decisions", headers={"authorization": f"Bearer {tok}"})
    assert r.status_code == 404 and "secret plan" not in r.text
    assert client.get("/groups/telegram:-5/action-items").status_code == 404
