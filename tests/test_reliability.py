"""Production habits on free tools: request ids, error alerts that can't flood, AI backup, deep health."""
from app.core.ai.providers import FastFirstProvider, ProviderError
from app.core.reliability import ErrorAlerts


class Notes:
    def __init__(self):
        self.sent = []

    def event(self, kind, data, background=True):
        self.sent.append((kind, data))


def test_error_alerts_email_once_per_hour_per_kind():
    n = Notes()
    a = ErrorAlerts(n)
    for _ in range(5):
        a.report("/api/x", ValueError("boom"))
    a.report("/api/x", KeyError("other"))
    assert [k for k, _ in n.sent] == ["error", "error"] and "boom" in n.sent[0][1]["error"]


class Fake:
    def __init__(self, answer=None, fail=False):
        self.answer, self.fail, self.calls = answer, fail, 0
        self.model, self.name = "m", "fake"

    def complete(self, system, user, max_tokens=700, **kw):
        self.calls += 1
        if self.fail:
            raise ProviderError("quota", 429)
        return self.answer


def test_the_fast_model_backs_up_the_main_one():
    fast, main = Fake("from groq"), Fake(fail=True)
    p = FastFirstProvider(fast, main)
    assert p.complete("s", "u" * 30000, 500, quick=True) == "from groq"     # long/background job, main is down
    fast2, main2 = Fake(fail=True), Fake(fail=True)
    try:
        FastFirstProvider(fast2, main2).complete("s", "u", 100)
        raise AssertionError("should fail when both are down")
    except ProviderError:
        pass


def test_every_response_has_a_request_id_and_ready_check(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/r.db")
    monkeypatch.setenv("KREUU_AI_PROVIDER", "mock")
    from app.core import container
    container.get_container.cache_clear()
    import importlib
    import app.main
    importlib.reload(app.main)
    from fastapi.testclient import TestClient
    c = TestClient(app.main.app)
    r = c.get("/health/ready")
    assert r.status_code == 200 and r.json()["status"] == "ok" and len(r.headers["x-request-id"]) == 12
