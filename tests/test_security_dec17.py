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
