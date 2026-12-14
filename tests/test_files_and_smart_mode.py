"""Files shared without text are read; smart mode joins in on real questions (any language); answers aren't capped."""
from app.core.ai.engine import KreuuEngine
from app.core.ai.providers import MockProvider
from app.core.ai.types import Attachment, Message, GroupSettings
from app.core.store.sql import SQLStore
from tests.test_long_memory_and_tools import Spy

T = 1_800_000_000
PDF_TEXT = b"Budget plan: we will spend 50,000 naira on printing. Deadline is 20 December."


def m(name, text, ts, **kw):
    return Message(platform="telegram", group_id="g", author_id=name.lower(), author_name=name, text=text, ts=ts, **kw)


def doc(name="plan.txt", data=PDF_TEXT, mime="text/plain"):
    return Attachment(name=name, mime=mime, data=data, size=len(data))


def engine(spy=None):
    return KreuuEngine(SQLStore("sqlite:///:memory:"), spy or Spy())


def test_file_shared_with_no_text_is_remembered_then_read_when_asked():
    spy = Spy()
    eng = engine(spy)
    assert eng.receive(m("Ada", "", T, attachments=[doc()])) is None          # stays quiet in the group
    assert eng.store.documents("telegram:g", 1)[0]["name"] == "plan.txt"     # but remembers it
    assert "📎 shared plan.txt" in eng.store.recent_messages("telegram:g", 5)[-1].text
    r = eng.receive(m("Bola", "@KREUU what does it say about the budget?", T + 60))
    assert r and r.action.value == "read" and "50,000 naira" in spy.calls[-1]["user"]


def test_discord_long_paste_becomes_message_txt_and_is_read():
    spy = Spy()
    eng = engine(spy)
    r = eng.receive(m("Ada", "@KREUU summarise", T, attachments=[doc("message.txt", mime="text/plain; charset=utf-8")]))
    assert r.action.value == "read" and "Deadline is 20 December" in spy.calls[-1]["user"]


def test_any_question_with_a_file_reads_the_file():
    spy = Spy()
    eng = engine(spy)
    r = eng.receive(m("Ada", "@KREUU is the deadline realistic?", T, attachments=[doc()]))
    assert r.action.value == "read" and "printing" in spy.calls[-1]["user"]
    r = eng.receive(m("Ada", "@KREUU remind us Friday at 6pm to print", T + 5, attachments=[doc()]))
    assert r.action.value == "remind"                                        # commands keep their meaning


def test_reply_to_a_shared_file_reads_it():
    spy = Spy()
    eng = engine(spy)
    eng.receive(m("Ada", "", T, attachments=[doc()]))
    r = eng.receive(m("Bola", "@KREUU explain", T + 30, reply_to_text="📎 shared plan.txt"))
    assert r.action.value == "read" and "printing" in spy.calls[-1]["user"]


def test_direct_message_with_only_a_file_gets_a_summary():
    eng = engine()
    r = eng.receive(Message(platform="telegram", group_id="dm1", author_id="a", author_name="Ada", text="",
                            ts=T, is_direct=True, attachments=[doc()]))
    assert r and r.action.value == "read"


def test_telegram_reply_to_document_passes_the_file(monkeypatch):
    from app.integrations.telegram import adapter
    monkeypatch.setattr(adapter, "_attachments", lambda m, token: [doc("brief.pdf", mime="application/pdf")]
                        if "document" in m else [])
    upd = {"update_id": 1, "message": {"message_id": 9, "date": T, "chat": {"id": -5, "type": "group"},
           "from": {"id": 1, "first_name": "Ada"}, "text": "@kreuu_bot summarise this",
           "reply_to_message": {"message_id": 8, "from": {"id": 2, "first_name": "Bola"},
                                "document": {"file_id": "x", "file_name": "brief.pdf"}}}}
    msg = adapter.to_message(upd, "kreuu_bot", token="t")
    assert [a.name for a in msg.attachments] == ["brief.pdf"] and msg.reply_to_text.startswith("📎 shared")


def smart(eng, key="telegram:g"):
    eng.store.save_settings(GroupSettings(group_key=key, reply_mode="smart"))


def test_smart_mode_answers_unanswered_questions_in_pidgin_and_english():
    eng = engine(MockProvider())
    smart(eng)
    eng.receive(m("Ada", "guys we need to plan the launch", T))
    eng.receive(m("Bola", "yes oh", T + 10))
    r = eng.receive(m("Chidi", "abeg how we go take share the budget for the launch", T + 20))
    assert r and r.unprompted                                                 # Pidgin, no "?"
    eng.receive(m("Ada", "ok", T + 200)); eng.receive(m("Bola", "nice", T + 210))
    r = eng.receive(m("Dami", "What time does the venue open on Friday?", T + 230))
    assert r and r.unprompted


def test_smart_mode_stays_quiet_for_small_talk():
    eng = engine(MockProvider())
    smart(eng)
    for i, t in enumerate(["hello everyone", "lol 😂", "good morning", "ok nice"]):
        assert eng.receive(m("Ada" if i % 2 else "Bola", t, T + i * 200)) is None


def test_answers_are_not_capped_short():
    from app.core.config import load_settings
    from app.core.ai import prompts
    assert load_settings().ai_max_output_tokens >= 2048
    assert "give the complete answer" in prompts.BASE_PERSONA and "write and fix code" in prompts.BASE_PERSONA
