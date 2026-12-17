import pytest

from app.core.ai import personas
from app.core.ai.engine import KreuuEngine
from app.core.ai.providers import MockProvider
from app.core.ai.types import Action, GroupSettings, Message
from app.core.config import Settings
from app.core.store.sql import SQLStore
from app.services.website import WebsiteService

KEY = "discord:g1"


@pytest.fixture
def store():
    return SQLStore("sqlite:///:memory:")


@pytest.fixture
def engine(store):
    return KreuuEngine(store, MockProvider())


class Clock:
    t = 1_000_000


def say(engine, name, text, dt=30, **kw):
    Clock.t += dt
    return engine.receive(Message(platform="discord", group_id="g1", author_id=name.lower(), author_name=name,
                                  text=text, ts=Clock.t, **kw))


def test_catalogue_and_lookup():
    assert len(personas.PERSONAS) >= 7
    assert personas.get("warm").key == "hype"           # website value maps to a persona
    assert personas.get("nonsense").key == "guide"
    assert personas.find_in_text("please be the scribe").key == "scribe"


def test_switch_personality_in_chat(engine, store):
    r = say(engine, "Amara", "@KREUU personalities")
    assert "Researcher" in r.text and "Naija Padi" in r.text
    r = say(engine, "Amara", "@KREUU be the challenger")
    assert store.get_settings(KEY).persona == "challenger" and r.persona == "challenger"


def test_one_off_persona(engine, store):
    seen = {}

    class Spy(MockProvider):
        def complete(self, system, user, max_tokens=700):
            seen["system"] = system
            return "ok"

    eng = KreuuEngine(store, Spy())
    r = say(eng, "Amara", "@KREUU ask the researcher what our options are")
    assert r.persona == "researcher" and "Researcher" in seen["system"]
    assert store.get_settings(KEY).persona == "guide"   # default unchanged


def test_panel(engine):
    r = say(engine, "Amara", "@KREUU panel: should we launch on Discord first?")
    assert r.action == Action.PANEL
    assert "Researcher" in r.text and "Challenger" in r.text and "Verdict" in r.text


def test_mode_commands(engine, store):
    say(engine, "Amara", "@KREUU be quiet")
    assert store.get_settings(KEY).reply_mode == "mention"
    say(engine, "Amara", "@KREUU you can jump in when useful")
    assert store.get_settings(KEY).reply_mode == "smart"
    say(engine, "Amara", "@KREUU reply to everything")
    assert store.get_settings(KEY).reply_mode == "always"


def test_smart_mode_chimes_in_on_open_question(engine, store):
    store.save_settings(GroupSettings(group_key=KEY, reply_mode="smart", persona="padi"))  # talkative
    assert say(engine, "Amara", "morning guys") is None
    assert say(engine, "Bola", "lol") is None
    r = say(engine, "Chidi", "does anyone know how webhooks work?")
    assert r and r.unprompted and r.action == Action.CHIME_IN


def test_smart_mode_respects_cooldown_and_gap(engine, store):
    store.save_settings(GroupSettings(group_key=KEY, reply_mode="smart", persona="guide"))  # medium
    for n in ("A", "B", "C"):
        say(engine, n, "random chat here")
    assert say(engine, "D", "what is the deadline for the report?", dt=300)
    # right after speaking, it stays quiet even for another question
    assert say(engine, "E", "which tool should we use for slides?", dt=10) is None


def test_quiet_mode_never_chimes(engine, store):
    store.save_settings(GroupSettings(group_key=KEY, reply_mode="mention"))
    for i in range(6):
        assert say(engine, f"P{i}", "does anyone know what time the class starts?", dt=600) is None


def test_scribe_auto_logs_decisions(engine, store):
    store.save_settings(GroupSettings(group_key=KEY, reply_mode="smart", persona="scribe"))
    say(engine, "Tunde", "so Friday or Monday?")
    say(engine, "Chidi", "let's go with Friday for the demo")
    r = say(engine, "Tunde", "ok agreed")       # two people agreed: the Scribe saves it without asking
    assert r and r.saved_decisions and r.unprompted
    assert "Friday" in store.decisions(KEY)[0].text


def test_scribe_never_saves_one_persons_statement(engine, store):
    store.save_settings(GroupSettings(group_key=KEY, reply_mode="smart", persona="scribe"))
    r = say(engine, "Chidi", "we've decided, let's go with Friday for the demo")
    assert r and not r.saved_decisions and "needs someone's ✅" in r.text
    assert not store.decisions(KEY)[0].confirmed


def test_non_scribe_offers_once(engine, store):
    store.save_settings(GroupSettings(group_key=KEY, reply_mode="smart"))
    assert "Sounds like the group agreed on" in say(engine, "A", "we've agreed, Friday it is").text
    r = say(engine, "B", "yes")                           # a clear "yes" right after the proposal saves it
    assert "Saved to the group's record" in r.text and store.decisions(KEY)[0].confirmed


def test_duplicate_decisions_not_saved(engine, store):
    say(engine, "A", "@KREUU decision: launch on Friday")
    r = say(engine, "B", "@KREUU decision: launch on Friday")
    assert "already saved" in r.text and len(store.decisions(KEY)) == 1


def test_connect_code_in_chat(store):
    site = WebsiteService(store, Settings())
    eng = KreuuEngine(store, MockProvider(), on_connect=site.connect_group)
    sid = site.create_setup({"email": "a@b.co", "app": "discord", "group_name": "Crew", "persona": "coach"})["setup_id"]
    r = say(eng, "Bayo", f"@KREUU connect {sid}")                  # not an admin: can't take over the group
    assert "Only a server or group admin" in r.text and store.get_settings(KEY).persona != "coach"
    r = say(eng, "Amara", f"@KREUU connect {sid}", is_admin=True)
    assert "Connected" in r.text and store.get_settings(KEY).persona == "coach"
    r = say(eng, "Amara", "@KREUU connect deadbeef00", is_admin=True)
    assert "doesn't exist" in r.text
