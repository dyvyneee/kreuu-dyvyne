"""Model providers. KREUU is model-agnostic: anything that turns a prompt into text.

- AnthropicProvider: Claude through the Messages API.
- OpenAICompatibleProvider: OpenAI, and any API that copies its format
  (Gemini's OpenAI endpoint, Groq, Together, OpenRouter, a local Ollama...).
- MockProvider: offline, deterministic. Used for tests, demos and CI.

Uses only the standard library (urllib) so there is nothing extra to install.
"""
from __future__ import annotations

import base64
import json
import re
import time
import urllib.error
import urllib.request
from typing import Protocol

from app.core.config import Settings


class ProviderError(RuntimeError):
    """The model could not produce an answer (network, auth, quota, timeout)."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class LLMProvider(Protocol):
    name: str

    def complete(self, system: str, user: str, max_tokens: int = 700) -> str: ...


def _post_json(url: str, payload: dict, headers: dict, timeout: float, retries: int = 2) -> dict:
    body = json.dumps(payload).encode()
    last: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"content-type": "application/json", **headers})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:600]
            last = ProviderError(f"HTTP {exc.code}: {detail[:300]}", exc.code)
            if exc.code not in (408, 429, 500, 502, 503, 504, 529) or "PerDay" in detail or "per day" in detail:
                break  # auth errors and daily quotas won't fix themselves by waiting
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = ProviderError(f"network error: {exc}", 0)
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    raise last or ProviderError("unknown provider error")


class AnthropicProvider:
    name = "anthropic"
    supports_images = True

    def __init__(self, api_key: str, model: str, timeout: float = 45.0,
                 base_url: str = "https://api.anthropic.com/v1"):
        if not api_key:
            raise ValueError("ANTHROPIC_API_KEY is missing")
        self.api_key, self.model, self.timeout, self.base_url = api_key, model, timeout, base_url

    def complete(self, system: str, user: str, max_tokens: int = 700,
                 images: list[tuple[str, bytes]] | None = None) -> str:
        content: list | str = user
        if images:
            content = [{"type": "image", "source": {"type": "base64", "media_type": mime,
                                                      "data": base64.b64encode(data).decode()}}
                       for mime, data in images[:5]] + [{"type": "text", "text": user}]
        data = _post_json(
            f"{self.base_url}/messages",
            {"model": self.model, "max_tokens": max_tokens, "system": system,
             "messages": [{"role": "user", "content": content}]},
            {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"},
            self.timeout,
        )
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        if not text.strip():
            raise ProviderError("empty response from Claude")
        return text.strip()


class OpenAICompatibleProvider:
    """OpenAI's chat format. Also Gemini (base URL .../v1beta/openai/), Groq, OpenRouter...

    "Thinking" models (e.g. Gemini 4) spend part of max_tokens on hidden reasoning. So:
    quick tasks (JSON extraction, the chime-in check) switch thinking off, normal replies get
    a larger budget, and an answer cut off by thinking is retried once with thinking off.
    """
    name = "openai"
    supports_quick = True
    supports_images = True

    def __init__(self, api_key: str, model: str, base_url: str, timeout: float = 45.0,
                 fallback_models: tuple[str, ...] = ()):
        if not api_key:
            raise ValueError("OPENAI_API_KEY is missing")
        self.api_key, self.model, self.timeout = api_key, model, timeout
        self.models = [model, *[m for m in fallback_models if m and m != model]]
        self._resting: dict[str, float] = {}   # model -> time it can be tried again
        self._no_effort: set[str] = set()       # models that reject reasoning_effort
        self.base_url = base_url.rstrip("/")
        self.is_gemini = "generativelanguage.googleapis.com" in self.base_url
        if self.is_gemini:
            self.name = "gemini"

    def complete(self, system: str, user: str, max_tokens: int = 700, quick: bool = False,
                 images: list[tuple[str, bytes]] | None = None) -> str:
        budget = max_tokens if quick or not self.is_gemini else max(max_tokens * 3, 2400)
        content: list | str = user
        if images:
            content = [{"type": "text", "text": user}] + [
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}}
                for mime, data in images[:5]]
        text, finish = self._call(system, content, budget, no_thinking=quick and self.is_gemini)
        if not text and finish == "length" and self.is_gemini:
            text, finish = self._call(system, content, max_tokens, no_thinking=True)
        if not text:
            raise ProviderError(f"empty response from model (finish: {finish})")
        return text

    def _call(self, system: str, user, max_tokens: int, no_thinking: bool) -> tuple[str, str]:
        """Try the main model, then each fallback. A model that hits its quota or is
        overloaded rests (1h for quota, 2 min for overload) so we don't keep hitting it."""
        last: ProviderError | None = None
        for model in self.models:
            if self._resting.get(model, 0) > time.time():
                continue
            try:
                return self._call_model(model, system, user, max_tokens, no_thinking)
            except ProviderError as exc:
                last = exc
                if exc.status == 429:
                    self._resting[model] = time.time() + 3600
                elif exc.status in (500, 502, 503, 504, 529) or exc.status == 0:
                    self._resting[model] = time.time() + 120
                else:
                    raise
        raise last or ProviderError("all models are resting after quota/overload errors", 429)

    def _call_model(self, model: str, system: str, user, max_tokens: int,
                    no_thinking: bool) -> tuple[str, str]:
        payload = {"model": model, "max_tokens": max_tokens,
                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if no_thinking and model not in self._no_effort:
            payload["reasoning_effort"] = "none"
        try:
            data = _post_json(f"{self.base_url}/chat/completions", payload,
                              {"authorization": f"Bearer {self.api_key}"}, self.timeout)
        except ProviderError as exc:
            if exc.status != 400 or "reasoning_effort" not in payload:
                raise
            self._no_effort.add(model)          # this model can't turn thinking off: retry without
            payload.pop("reasoning_effort")
            data = _post_json(f"{self.base_url}/chat/completions", payload,
                              {"authorization": f"Bearer {self.api_key}"}, self.timeout)
        try:
            choice = data["choices"][0]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError(f"unexpected response shape: {str(data)[:200]}") from exc
        return (choice.get("message", {}).get("content") or "").strip(), choice.get("finish_reason", "")


class MockProvider:
    """Offline stand-in. Returns believable, deterministic answers so the whole
    product (bot, API, website) can be demoed and tested without an API key."""
    name = "mock"

    def complete(self, system: str, user: str, max_tokens: int = 700) -> str:
        latest = _latest_line(user)
        if '"decision"' in system:
            return json.dumps(_mock_decision(user))
        if '"items"' in system:
            return json.dumps({"items": _mock_actions(user)})
        if '"speak"' in system:
            return json.dumps({"speak": True, "reason": "demo"})
        if "Panel task:" in system:
            role = system.split("Your personality right now:", 1)[-1].split(".", 1)[0].strip()
            return f"(demo {role}) my take on “{latest[:80]}”."
        task = system.rsplit("Your task now:", 1)[-1].lower()
        speakers = sorted(set([n for n, _ in _transcript(user)]) - {"KREUU"})
        who = ", ".join(speakers[:4]) or "everyone"
        if "nobody called you" in task:
            return f"(demo) Quick thought on “{latest[:100]}”: here's one useful angle you might be missing."
        if "summarise" in task:
            return f"(demo) Quick catch-up: {who} have been discussing this. Latest point: “{latest[:120]}”."
        if "challenge" in task:
            return ("(demo) Three things to pressure-test: 1) who pays for it, 2) why they'd switch from "
                    "what they use today, 3) whether you can reach them cheaply. Test each with 5 real users.")
        if "brainstorm" in task:
            return "(demo) Ideas: 1) start with one community, 2) a weekly recap, 3) a referral loop, 4) a free tier for students, 5) a public demo night."
        if "action items" in task:
            return "(demo) Action items: " + ("; ".join(f"{i['task']} — {i['owner'] or 'unassigned'}" for i in _mock_actions(user)) or "none agreed yet.")
        return f"(demo) Got it, {who}. You asked: “{latest[:140]}”. Connect an AI key to get real answers."


def _latest_line(user: str) -> str:
    m = re.search(r"Latest message to you[^:]*:\s*(.+)", user)
    return (m.group(1) if m else user.strip().splitlines()[-1]).strip()


def _transcript(user: str) -> list[tuple[str, str]]:
    return [(n, t) for n, t in re.findall(r"^([A-Z][\w .'-]{0,30}):\s*(.+)$", user, re.M)
            if not n.startswith(("Latest message", "Conversation"))]


def _mock_decision(user: str) -> dict:
    lines = [(n, t) for n, t in _transcript(user) if n != "KREUU" and "@kreuu" not in t.lower()]
    latest = re.search(r"Latest message to you from ([^:(]+?)\s*(?:\([^)]*\))?:\s*(.+)", user)
    if latest:
        lines.append((latest.group(1).strip(), latest.group(2).strip()))
    for name, text in reversed(lines):
        m = re.search(r"(?:let'?s|we(?:'ll| will)|decided to|agreed to|go with)\s+(.+)", text, re.I)
        if m:
            d = m.group(1).strip().rstrip(".")
            return {"decision": d[:1].upper() + d[1:], "decided_by": name, "replaces": ""}
    return {"decision": ""}


def _mock_actions(user: str) -> list[dict]:
    items = []
    for name, text in _transcript(user):
        m = re.search(r"\bI(?:'ll| will)\s+(.+?)(?:\s+by\s+(\w+))?[.!]?$", text, re.I)
        if m and name != "KREUU":
            items.append({"task": m.group(1).strip(), "owner": name, "due": m.group(2) or ""})
    return items


def build_provider(settings: Settings) -> LLMProvider:
    if settings.ai_provider == "anthropic":
        return AnthropicProvider(settings.anthropic_api_key, settings.ai_model, settings.ai_timeout_seconds)
    if settings.ai_provider == "openai":
        return OpenAICompatibleProvider(settings.openai_api_key, settings.ai_model,
                                        settings.openai_base_url, settings.ai_timeout_seconds,
                                        settings.ai_fallback_models)
    return MockProvider()
