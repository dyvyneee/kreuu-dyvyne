"""17 Dec security sweep: zip bombs, private addresses and DNS rebinding."""
import io
import socket
import zipfile

import pytest

from app.core.tools import documents, web


def _docx(body: bytes, name="word/document.xml") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, body)
    return buf.getvalue()


def test_a_normal_word_file_still_reads():
    data = _docx(b"<w:p>Budget is 2000</w:p><w:p>Venue Hall B</w:p>")
    assert "Budget is 2000" in documents.extract_text("plan.docx", data)


def test_a_zip_bomb_is_refused_without_unpacking_it():
    bomb = _docx(b"<w:p>" + b"A" * (40 * 1024 * 1024) + b"</w:p>")      # 40 MB of one letter, a few KB packed
    assert len(bomb) < 200_000
    with pytest.raises(documents.DocumentError):
        documents.extract_text("bomb.docx", bomb)


def test_private_addresses_are_refused(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("169.254.169.254", 80))])
    with pytest.raises(web.WebError):
        web._check_host("http://metadata.example/")


def test_the_connection_uses_the_checked_address_not_a_second_lookup(monkeypatch):
    answers = iter([[(2, 1, 6, "", ("93.184.216.34", 80))], [(2, 1, 6, "", ("127.0.0.1", 80))]])
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: next(answers))
    web._check_host("http://rebind.example/")            # first answer: public, allowed
    conn = web._PinnedHTTP("rebind.example", 80, timeout=1)
    with pytest.raises(web.WebError):                     # second answer flips to localhost: refused at connect
        conn.connect()


def test_the_one_time_discord_clean_up_keeps_decisions_and_runs_once():
    from app.core.ai.types import Decision, Message
    from app.core.store.sql import SQLStore
    s = SQLStore("sqlite:///:memory:")
    s.add_message(Message(platform="discord", group_id="9", author_id="a", author_name="A", text="maybe private"))
    s.add_message(Message(platform="discord", group_id="9", channel_id="5", author_id="a", author_name="A", text="x"))
    s.add_decision(Decision(group_key="discord:9", text="Launch Friday"))
    assert s.purge_mixed_discord_memory() == 1
    assert not s.recent_messages("discord:9") and s.recent_messages("discord:9#5") and s.decisions("discord:9")
    s.add_message(Message(platform="discord", group_id="9", author_id="a", author_name="A", text="new"))
    assert s.purge_mixed_discord_memory() == 0 and s.recent_messages("discord:9")
