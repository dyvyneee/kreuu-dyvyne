"""Ryo's live retest on 17 Dec 2026 (reviews/kreuu-live-retest-20261217.md), replayed message for message.

He was the only human in the channel. What went wrong live:
  1. "Decision: …" and "I agree … Confirmed." never produced a proposal (one person = rejected).
  2. "@KREUU what did we decide?" said nothing was agreed, while…
  3. "@KREUU catch-up" wrote "Confirmed: $2,000 … March 14", contradicting the record.
  4. "Change of plan: move … to March 21" was reported as already changed.
"""
import json
import re

from app.core.ai.engine import PROPOSAL_HEAD, KreuuEngine, soften_unrecorded
from app.core.ai.providers import MockProvider
from app.core.ai.types import Decision, GroupSettings, Message
from app.core.store.sql import SQLStore

KEY = "discord:g1"
T0 = 1_800_000_000
LINES = [
    "Decision: the spring workshop budget is 2000 dollars, and the date is March 14.",
    "I agree — budget 2000 dollars, March 14. Confirmed.",
]


class LikeTheLiveModel(MockProvider):
    """Answers the way the real model did live: it finds the decision, and its catch-up prose overclaims."""

    def complete(self, system, user, max_tokens=700, **kw):
        if '"decisions": [' in system:
            lines = {t: int(n) for n, t in re.findall(r"^#(\d+) \[[^\]]*\] [^:]+: (.+)$", user, re.M)}
            record = user.split("<chat>")[0]
            out = []
            if LINES[0] in lines and "March 14" not in record:
                out.append({"decision": "Spring workshop budget is 2000 dollars, date March 14",
                            "proposal": [lines[LINES[0]]], "acceptance": [lines.get(LINES[1], 0)], "replaces": 0})
            move = "Change of plan: move the spring workshop to March 21 instead."
            if move in lines and "March 21" not in record:
                n = next((i for i, ln in enumerate(record.splitlines(), 0) if "March 14" in ln), 0)
                out.append({"decision": "Spring workshop moved to March 21",
                            "proposal": [lines[move]], "acceptance": [], "replaces": n})
            return json.dumps({"decisions": out})
        if "<decision_record>" in user:
            if "March 21" in user:
                return "The workshop was moved to March 21. The budget is confirmed at $2,000."
            return "Confirmed: the spring workshop budget is $2,000 and the date is March 14."
        return super().complete(system, user, max_tokens)


def say(eng, text, ts, **kw):
    return eng.receive(Message(platform="discord", group_id="g1", author_id="ryo", author_name="Ryo",
                               text=text, ts=ts, **kw))


def test_ryos_live_conversation_now_gives_one_consistent_answer():
    store = SQLStore("sqlite:///:memory:")
    eng = KreuuEngine(store, LikeTheLiveModel())
    store.save_settings(GroupSettings(group_key=KEY, reply_mode="mention"))
    say(eng, LINES[0], T0)
    say(eng, LINES[1], T0 + 60)

    # 1 + 2: it's proposed (not "nothing agreed"), clearly as one person's statement that needs a ✅
    r = say(eng, "@KREUU what did we decide?", T0 + 120)
    assert "Nothing is confirmed" in r.text and "2000 dollars" in r.text and "waiting for ✅" in r.text
    assert PROPOSAL_HEAD in r.text and "needs someone's ✅" in r.text
    d = store.decisions(KEY)[0]
    assert not d.confirmed and not d.consensus        # Ryo agreeing with himself is not two people
    eng.delivered(KEY, r, ["live-1"], ts=T0 + 121)

    # 3: the catch-up may not call it confirmed, and the $ the model added is removed
    r = say(eng, "@KREUU catch-up", T0 + 180)
    assert "Confirmed:" not in r.text and "$" not in r.text
    assert "not confirmed in the record" in r.text and "waiting for ✅" in r.text

    # 4: the change replaces the waiting proposal; nothing claims the date already moved
    say(eng, "Change of plan: move the spring workshop to March 21 instead.", T0 + 240)
    r = say(eng, "@KREUU catch-up", T0 + 300)
    live = store.decisions(KEY)
    assert [x.text for x in live] == ["Spring workshop moved to March 21"] and not live[0].confirmed
    assert "was moved to March 21" not in r.text and "not confirmed in the record" in r.text
    old = [x for x in store.decisions(KEY, include_inactive=True) if "March 14" in x.text][0]
    assert old.retired_reason == "superseded"

    # silence never saves one person's statement, however long it waits
    eng.delivered(KEY, r, ["live-2"], ts=T0 + 301)
    store.set_decision_scan(KEY, target="chan")
    eng.sweep_decisions("discord", now_ts=T0 + 3 * 86400)
    assert not store.decisions(KEY)[0].confirmed

    # a ✅ on that exact message saves it, and the record and catch-up then agree
    r = eng.react_to_proposal(KEY, "Ada", "", True, message_id="live-2", author_id="ada")
    assert r and "Saved to the group's record" in r.text and store.decisions(KEY)[0].confirmed


def test_a_confirmed_decision_is_left_alone_by_the_guard():
    d = Decision(group_key=KEY, text="Spring workshop budget is 2000 dollars, date March 14", confirmed=True)
    assert soften_unrecorded("Confirmed: the spring workshop budget is 2000 dollars.", [d]).startswith("Confirmed")
    assert "not confirmed" in soften_unrecorded("Confirmed: the budget is 3000 dollars.", [d])


def test_yes_no_numbers_come_only_from_the_selector_not_the_explanation():
    store = SQLStore("sqlite:///:memory:")
    eng = KreuuEngine(store, MockProvider())
    a = Decision(group_key=KEY, text="Venue is Hall B", confirmed=False)
    b = Decision(group_key=KEY, text="Budget is 2000", confirmed=False)
    store.add_decision(a), store.add_decision(b)
    store.save_proposal_messages(KEY, ["p1"], [a.id, b.id], T0)
    r = eng.receive(Message(platform="discord", group_id="g1", author_id="c", author_name="Chidi",
                            text="no, we said 3 not 2", ts=T0 + 5, reply_to_id="p1", replies_to_bot=True))
    # "no" with no selector rejects the whole list; the 3 and 2 in the reason are not item numbers
    assert r and "There's no item" not in r.text and store.decisions(KEY) == []


def test_a_reply_to_some_other_message_is_not_an_answer():
    store = SQLStore("sqlite:///:memory:")
    eng = KreuuEngine(store, MockProvider())
    a = Decision(group_key=KEY, text="Venue is Hall B", confirmed=False)
    store.add_decision(a)
    store.save_proposal_messages(KEY, ["p1"], [a.id], T0)
    eng.receive(Message(platform="discord", group_id="g1", author_id="c", author_name="Chidi", text="yes",
                        ts=T0 + 5, reply_to_id="some-photo", reply_to_text="look at this"))
    assert not store.decisions(KEY)[0].confirmed


def test_the_same_decision_cannot_be_live_twice():
    store = SQLStore("sqlite:///:memory:")
    assert store.add_decision(Decision(group_key=KEY, text="Launch on Friday"))
    assert not store.add_decision(Decision(group_key=KEY, text="launch on friday."))
    assert len(store.decisions(KEY)) == 1


def test_a_failed_change_leaves_the_record_exactly_as_it_was():
    store = SQLStore("sqlite:///:memory:")
    old = Decision(group_key=KEY, text="Venue is Hall A")
    store.add_decision(old)
    new = Decision(group_key=KEY, text="Venue is Hall B", confirmed=False, replaces_id=old.id)
    store.add_decision(new)
    real = store.decision_event

    def boom(*a, **k):
        if a[2] == "replaced":
            raise RuntimeError("database went away")
        return real(*a, **k)
    store.decision_event = boom
    try:
        store.confirm_decisions(KEY, [new.id])
    except RuntimeError:
        pass
    store.decision_event = real
    ds = {d.text: d for d in store.decisions(KEY)}
    assert ds["Venue is Hall A"].active and not ds["Venue is Hall B"].confirmed   # all or nothing


def test_edits_reach_search_and_summaries():
    store = SQLStore("sqlite:///:memory:")
    eng = KreuuEngine(store, MockProvider())
    eng.receive(Message(platform="discord", group_id="g1", author_id="a", author_name="Ada",
                        text="the secret word is pineapple", ts=T0, message_id="m1"))
    store.add_digest(KEY, T0 - 10, T0 + 10, 1, "Ada said the secret word is pineapple")
    eng.message_edited(KEY, "m1", "never mind")
    assert not store.search_messages(KEY, "pineapple") and store.digests(KEY) == []
    eng.message_edited(KEY, "m1", None)
    assert not store.search_messages(KEY, "never mind") and store.recent_messages(KEY) == []


def test_wiping_and_deleting_a_server_also_covers_its_private_channels():
    store = SQLStore("sqlite:///:memory:")
    for key in ("discord:9", "discord:9#private", "discord:90"):
        store.add_message(Message(platform="discord", group_id=key.split(":")[1].split("#")[0],
                                  channel_id=key.split("#")[1] if "#" in key else "", author_id="a",
                                  author_name="A", text="hello there", ts=T0))
        store.add_decision(Decision(group_key=key, text="Launch Friday"))
    store.purge_group("discord:9")
    assert not store.recent_messages("discord:9") and not store.recent_messages("discord:9#private")
    assert store.recent_messages("discord:90") and store.decisions("discord:90")   # another server: untouched


def test_a_wipe_only_happens_after_the_copy_of_the_record_was_delivered():
    store = SQLStore("sqlite:///:memory:")
    eng = KreuuEngine(store, MockProvider())
    eng.inline_housekeeping = False          # like production: the chat app confirms delivery
    m = dict(platform="discord", group_id="g1", author_id="a", author_name="Amara", is_admin=True)
    eng.receive(Message(text="@KREUU decision: launch on Friday", ts=T0, **m))
    eng.receive(Message(text="@KREUU forget everything", ts=T0 + 10, **m))
    r = eng.receive(Message(text="@KREUU confirm wipe", ts=T0 + 20, **m))
    assert "launch on Friday" in r.text and store.decisions(KEY)           # copy first, nothing deleted yet
    eng.delivered(KEY, r, ["x"], complete=False)                            # the post failed half way
    assert store.decisions(KEY)
    eng._pending_wipes[KEY] = "Amara"
    eng.delivered(KEY, r, ["x", "y"], complete=True)
    assert store.decisions(KEY) == [] and store.recent_messages(KEY) == []


def test_the_scan_allowance_cannot_be_overspent():
    store = SQLStore("sqlite:///:memory:")
    assert all(store.take_usage("g|scans", "d", 3) for _ in range(3))
    assert not store.take_usage("g|scans", "d", 3)


def test_anyone_can_see_and_delete_what_kreuu_keeps_about_them():
    store = SQLStore("sqlite:///:memory:")
    eng = KreuuEngine(store, MockProvider())
    m = dict(platform="discord", group_id="g1")
    eng.receive(Message(author_id="ada", author_name="Ada", text="my number is 0803 not for sharing", ts=T0, **m))
    eng.receive(Message(author_id="bo", author_name="Bola", text="hello all", ts=T0 + 70, **m))
    r = eng.receive(Message(author_id="ada", author_name="Ada", text="@KREUU what do you have on me?", ts=T0 + 140, **m))
    assert "2 of your messages" in r.text and "Bola" not in r.text and "0803" not in r.text
    r = eng.receive(Message(author_id="ada", author_name="Ada", text="@KREUU forget me", ts=T0 + 210, **m))
    assert "deleted" in r.text
    left = store.recent_messages(KEY, 20)
    assert all(x.author_id != "ada" for x in left if not x.is_bot) and any(x.author_name == "Bola" for x in left)
    assert not store.search_messages(KEY, "0803")


def test_age_rules_on_the_website(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/a.db")
    monkeypatch.setenv("KREUU_AI_PROVIDER", "mock")
    monkeypatch.setenv("KREUU_REQUIRE_VERIFIED_EMAIL", "0")
    from app.core import container
    container.get_container.cache_clear()
    import importlib
    import app.main
    importlib.reload(app.main)
    from fastapi.testclient import TestClient
    c = TestClient(app.main.app)
    r = c.post("/api/v1/account/code", json={"email": "kid@x.co"})
    assert r.status_code == 422 and "18" in r.json()["error"]
    base = {"email": "d@x.co", "app": "discord", "group_name": "Crew"}
    assert c.post("/api/v1/setups", json=base).status_code == 422
    assert c.post("/api/v1/setups", json={**base, "adult": True}).status_code == 422          # every member must be 18+ too
    out = c.post("/api/v1/setups", json={**base, "adult": True, "members_18": True})
    assert out.status_code == 201
    data = container.get_container().store.get_setup(out.json()["setup_id"])["data"]
    assert data["adult_confirmed_at"] and data["members_18_confirmed_at"]
