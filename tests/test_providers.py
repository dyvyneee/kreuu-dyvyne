import io
import json
import urllib.error

import pytest

from app.core.ai import providers
from app.core.ai.providers import AnthropicProvider, OpenAICompatibleProvider, ProviderError


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def capture(monkeypatch, payload):
    seen = {}

    def fake_urlopen(req, timeout):
        seen["url"], seen["headers"], seen["body"] = req.full_url, dict(req.headers), json.loads(req.data)
        return FakeResp(json.dumps(payload).encode())

    monkeypatch.setattr(providers.urllib.request, "urlopen", fake_urlopen)
    return seen


def test_anthropic_request_shape(monkeypatch):
    seen = capture(monkeypatch, {"content": [{"type": "text", "text": "Hello group"}]})
    out = AnthropicProvider("sk-test", "claude-sonnet-5-5").complete("SYS", "USER", 300)
    assert out == "Hello group"
    assert seen["url"] == "https://api.anthropic.com/v1/messages"
    assert seen["headers"]["X-api-key"] == "sk-test" and seen["headers"]["Anthropic-version"] == "2023-06-01"
    assert seen["body"]["system"] == "SYS" and seen["body"]["messages"][0]["content"] == "USER"


def test_openai_request_shape(monkeypatch):
    seen = capture(monkeypatch, {"choices": [{"message": {"content": "Hi"}}]})
    out = OpenAICompatibleProvider("k", "gpt-4o-mini", "https://api.openai.com/v1/").complete("SYS", "USER")
    assert out == "Hi" and seen["url"] == "https://api.openai.com/v1/chat/completions"
    assert seen["body"]["messages"][0] == {"role": "system", "content": "SYS"}


def test_auth_errors_are_not_retried(monkeypatch):
    calls = []

    def boom(req, timeout):
        calls.append(1)
        raise urllib.error.HTTPError(req.full_url, 401, "unauthorized", {}, io.BytesIO(b'{"error":"bad key"}'))

    monkeypatch.setattr(providers.urllib.request, "urlopen", boom)
    with pytest.raises(ProviderError, match="401"):
        AnthropicProvider("bad", "m").complete("s", "u")
    assert len(calls) == 1


def test_missing_key_is_clear():
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        AnthropicProvider("", "m")


def test_falls_back_when_quota_is_used_up(monkeypatch):
    calls = []

    def fake(req, timeout):
        body = json.loads(req.data)
        calls.append(body["model"])
        if body["model"] == "main":
            raise urllib.error.HTTPError(req.full_url, 429, "quota", {},
                                         io.BytesIO(b'{"error":"GenerateRequestsPerDayPerProjectPerModel"}'))
        return FakeResp(json.dumps({"choices": [{"message": {"content": "from backup"}, "finish_reason": "stop"}]}).encode())

    monkeypatch.setattr(providers.urllib.request, "urlopen", fake)
    p = OpenAICompatibleProvider("k", "main", "https://x/v1", fallback_models=("backup",))
    assert p.complete("s", "u") == "from backup"
    assert p.complete("s", "u") == "from backup"
    assert calls == ["main", "backup", "backup"]  # main rests after its quota error, no wasted retries
