"""Ryo's load test (16 Dec): the decision record must fill itself from the chat, ask the group to
confirm, and never contradict a catch-up."""
from app.core.ai.engine import PENDING_HOURS, PROPOSAL_HEAD, KreuuEngine
from app.core.ai.providers import MockProvider
from app.core.ai.types import GroupSettings, Message
from app.core.store.sql import SQLStore

KEY = "discord:g1"
T0 = 1_800_000_000


def setup():
    store = SQLStore("sqlite:///:memory:")
    return store, KreuuEngine(store, MockProvider())


def say(engine, name, text, ts, **kw):
    return engine.receive(Message(platform="discord", group_id="g1", author_id=name.lower(), author_name=name,
                                  text=text, ts=ts, **kw))


def planning_chat(engine, t=T0):
    say(engine, "Ryo", "food for the event?", t)
    say(engine, "Ada", "let's go with jollof and drinks from Mama's kitchen", t + 60)
    say(engine, "Chidi", "fine by me 👍", t + 120)
    say(engine, "Ryo", "who presents?", t + 180)
    return say(engine, "Ada", "ok Ryo presents it is", t + 240)


def test_agreements_reach_the_record_without_anyone_saying_log_that():
    store, eng = setup()
    store.save_settings(GroupSettings(group_key=KEY))          # default: KREUU speaks only when tagged
    planning_chat(eng)
    ds = store.decisions(KEY)
    assert {d.text for d in ds} >= {"Jollof and drinks from Mama's kitchen", "Ryo presents"}
    assert not any(d.confirmed for d in ds)                     # spotted, waiting for the group's ✅
    # asking about it never says "no decisions" while KREUU knows some
    r = say(eng, "Ryo", "@KREUU what have we decided?", T0 + 300)
    assert "Jollof" in r.text and "waiting for ✅" in r.text and "No decisions" not in r.text


def test_group_confirms_drops_or_lets_it_save_itself():
    store, eng = setup()
    store.save_settings(GroupSettings(group_key=KEY, suggest_decisions=True))
    r = planning_chat(eng)
    assert r and r.text.startswith(PROPOSAL_HEAD) and r.unprompted
    proposal = r.text
    # "no 1" right after the proposal drops one; the rest keep waiting
    pending = [d for d in store.decisions(KEY) if not d.confirmed]
    r = say(eng, "Chidi", "no 1", T0 + 300)
    assert "not in the record" in r.text and len([d for d in store.decisions(KEY) if not d.confirmed]) == len(pending) - 1
    # replying "✅" to the proposal saves what's left
    r = say(eng, "Ada", "✅", T0 + 360, reply_to_text=proposal, replies_to_bot=True)   # a reply to THAT message
    assert "Saved to the group's record" in r.text
    assert all(d.confirmed for d in store.decisions(KEY))


def test_silence_counts_only_after_the_group_was_shown_the_proposal():
    store, eng = setup()
    store.save_settings(GroupSettings(group_key=KEY, suggest_decisions=True))
    r = planning_chat(eng)
    assert not any(d.confirmed for d in store.decisions(KEY))
    say(eng, "Ryo", "morning all", T0 + PENDING_HOURS * 3600 + 400)
    eng.sweep_decisions("discord", now_ts=T0 + PENDING_HOURS * 3600 + 410)
    assert not any(d.confirmed for d in store.decisions(KEY))     # never delivered: never saved by silence
    eng.delivered(KEY, r, ["m-1"], ts=T0 + 300)                    # the proposal reached the chat
    say(eng, "Ryo", "afternoon all", T0 + PENDING_HOURS * 3600 + 500)
    assert not any(d.confirmed for d in store.decisions(KEY))     # a chat message never saves anything
    eng.sweep_decisions("discord", now_ts=T0 + PENDING_HOURS * 3600 + 510)
    ds = {d.text: d for d in store.decisions(KEY)}
    jollof, ryo = ds["Jollof and drinks from Mama's kitchen"], ds["Ryo presents"]
    assert jollof.confirmed and jollof.confirm_kind == "silence"   # Ada proposed, Chidi agreed: silence saves it
    assert not ryo.confirmed                                       # one person's statement always needs a ✅


def test_catch_up_writes_what_it_reports():
    store, eng = setup()
    store.save_settings(GroupSettings(group_key=KEY, memory_enabled=True))
    say(eng, "Ada", "setup at 10:00", T0)
    say(eng, "Ada", "we'll do setup at 13:00 instead", T0 + 10)
    r = say(eng, "Bola", "@KREUU catch me up", T0 + 3600)
    assert "Setup at 13:00 instead" in r.text and PROPOSAL_HEAD in r.text
    assert any("13:00" in d.text for d in store.decisions(KEY))


def test_record_prompt_marks_unconfirmed_and_forbids_inventing_units():
    from app.core.ai import memory, prompts
    assert '"200" stays "200"' in prompts.EXTRACT_DECISIONS and '"200" stays "200"' in memory.RANGE_PROMPT
