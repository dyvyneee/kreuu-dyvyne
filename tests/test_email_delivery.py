"""Email goes through an HTTPS email API (Railway blocks SMTP), and failures are reported honestly."""
import io
import json
import urllib.error
from dataclasses import replace

import pytest

from app.core.config import load_settings
from app.services import notify as notify_mod
from app.services.notify import Notifier


def settings(**kw):
    base = {"smtp_password": "", "resend_api_key": "", "brevo_api_key": "", "email_from": "hello@kreuu.org"}
    return replace(load_settings(), **{**base, **kw})


class Capture:
    def __init__(self, fail=None):
        self.calls, self.fail = [], fail

    def __call__(self, req, timeout=0):
        self.calls.append((req.full_url, dict(req.header_items()), json.loads(req.data)))
        if self.fail:
            raise self.fail
        return io.BytesIO(b'{"id":"1"}')


def test_resend_api_sends_from_hello(monkeypatch):
    cap = Capture()
    monkeypatch.setattr(notify_mod.urllib.request, "urlopen", cap)
    n = Notifier(settings(resend_api_key="re_test"))
    assert n.provider == "resend" and n.email_on
    assert n.mail_person("ada@x.co", "123456 is your KREUU code", "code", background=False)
    url, headers, body = cap.calls[0]
    assert url == "https://api.resend.com/emails" and headers["Authorization"] == "Bearer re_test"
    assert body["from"] == "KREUU <hello@kreuu.org>" and body["to"] == ["ada@x.co"] and body["text"].strip() == "code"
    assert "last email sent OK" in n.email_state()


def test_brevo_api_payload(monkeypatch):
    cap = Capture()
    monkeypatch.setattr(notify_mod.urllib.request, "urlopen", cap)
    n = Notifier(settings(brevo_api_key="xkeysib-test"))
    assert n.mail_person("ada@x.co", "Hi", "body", background=False)
    url, headers, body = cap.calls[0]
    assert url == "https://api.brevo.com/v3/smtp/email" and headers["Api-key"] == "xkeysib-test"
    assert body["sender"] == {"name": "KREUU", "email": "hello@kreuu.org"} and body["to"] == [{"email": "ada@x.co"}]


def test_failures_are_explained_and_codes_say_so(monkeypatch):
    err = urllib.error.HTTPError("https://api.resend.com/emails", 403, "Forbidden", {},
                                 io.BytesIO(b'{"message":"The kreuu.org domain is not verified"}'))
    monkeypatch.setattr(notify_mod.urllib.request, "urlopen", Capture(fail=err))
    n = Notifier(settings(resend_api_key="re_test"))
    assert n.mail_person("ada@x.co", "Hi", "body", background=False) is False
    assert "403" in n.email_state() and "not verified" in n.email_state() and "re_test" not in n.email_state()

    from app.core.store.sql import SQLStore
    from app.services.accounts import AccountService
    from app.services.website import FormError
    acc = AccountService(SQLStore("sqlite:///:memory:"), n)
    with pytest.raises(FormError, match="couldn't send your code"):
        acc.send_code("ada@x.co")


def test_smtp_blocked_by_host_gets_a_clear_hint(monkeypatch):
    def blocked(*a, **k):
        raise OSError(101, "Network is unreachable")
    monkeypatch.setattr(notify_mod.smtplib, "SMTP_SSL", blocked)
    n = Notifier(settings(smtp_password="pw"))
    assert n.provider == "smtp" and n.mail_person("ada@x.co", "Hi", "x", background=False) is False
    assert "Railway blocks SMTP" in n.email_state() and "RESEND_API_KEY" in n.email_state()
