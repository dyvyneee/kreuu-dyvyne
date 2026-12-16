"""16 Dec: faster replies, and the free GPT model (gpt-oss on Groq) first with the main model as backup."""
import time

from app.core.ai import providers
from app.core.ai.providers import FastFirstProvider, OpenAICompatibleProvider, ProviderError
from app.core.config import Settings


class Fake:
    def __init__(self, name, fail=None):
        self.name, self.fail, self.calls, self.model = name, fail, [], "openai/gpt-oss-120b"
        self.supports_quick = self.supports_images = True

    def complete(self, system, user, max_tokens=700, **kw):
        self.calls.append(kw)
        if self.fail:
            raise self.fail
        return f"{self.name} answer"


def test_fast_model_answers_chat_and_main_model_takes_the_rest():
    fast, main = Fake("gpt"), Fake("gemini")
    p = FastFirstProvider(fast, main)
    assert p.complete("sys", "short question", 700) == "gpt answer"
    assert p.complete("sys", "classify", 100, quick=True) == "gemini answer"          # background jobs
    assert p.complete("sys", "look", 700, images=[("image/png", b"x")]) == "gemini answer"  # pictures
    assert p.complete("sys", "x" * 40000, 700) == "gemini answer"                    # long catch-ups
    assert "gpt-oss-120b (Groq) first" in p.name


def test_backup_takes_over_when_the_free_allowance_runs_out():
    fast, main = Fake("gpt", ProviderError("HTTP 429: tokens per day (TPD)", 429)), Fake("gemini")
    assert FastFirstProvider(fast, main).complete("sys", "hi") == "gemini answer"


def test_groq_is_only_used_when_its_key_is_set():
    base = dict(ai_provider="openai", openai_api_key="k", ai_model="gemini-x",
                openai_base_url="https://generativelanguage.googleapis.com/v1beta/openai")
    assert isinstance(providers.build_provider(Settings(**base)), OpenAICompatibleProvider)
    assert isinstance(providers.build_provider(Settings(**base, groq_api_key="g")), FastFirstProvider)


def test_a_busy_minute_benches_a_model_for_a_minute_not_an_hour(monkeypatch):
    p = OpenAICompatibleProvider("k", "best", "https://x/v1", fallback_models=("backup",))
    calls = []

    def fake(model, *a, **k):
        calls.append(model)
        if model == "best":
            raise ProviderError("HTTP 429: Resource exhausted, try again in a minute", 429)
        return "ok", "stop"
    monkeypatch.setattr(p, "_call_model", fake)
    assert p.complete("s", "u") == "ok"
    assert p._resting["best"] - time.time() <= 61
    p._resting.clear()

    def daily(model, *a, **k):
        if model == "best":
            raise ProviderError("HTTP 429: quota exceeded PerDay", 429)
        return "ok", "stop"
    monkeypatch.setattr(p, "_call_model", daily)
    p.complete("s", "u")
    assert p._resting["best"] - time.time() > 3000


def test_rate_limits_are_not_waited_out_in_place(monkeypatch):
    tries = []

    class R:
        def __init__(self, *a, **k): pass

    def urlopen(req, timeout=0):
        tries.append(1)
        import urllib.error, io
        raise urllib.error.HTTPError("u", 429, "busy", {}, io.BytesIO(b"rate limit"))
    monkeypatch.setattr(providers.urllib.request, "urlopen", urlopen)
    t = time.time()
    try:
        providers._post_json("https://x", {}, {}, 5)
    except ProviderError as e:
        assert e.status == 429
    assert len(tries) == 1 and time.time() - t < 0.5
