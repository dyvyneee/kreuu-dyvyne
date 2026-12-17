"""KREUU settings, read from environment variables (see .env.example).

Kept dependency-free on purpose so the engine runs anywhere Python 3.11+ runs.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field


def _env(name: str, default: str = "") -> str:
    value = os.environ.get(name, default).strip()
    return default if "PASTE_" in value.upper() else value   # left-over guide placeholders count as empty


def _public_url() -> str:
    """Our own https address: set explicitly, or detected on Railway/Render."""
    url = _env("KREUU_PUBLIC_BASE_URL")
    if url:
        return url if url.startswith("http") else "https://" + url
    for var in ("RAILWAY_PUBLIC_DOMAIN", "RENDER_EXTERNAL_HOSTNAME"):
        if os.environ.get(var):
            return "https://" + os.environ[var]
    return os.environ.get("RENDER_EXTERNAL_URL", "") or "http://localhost:8000"


def fix_url(value: str) -> str:
    """Forgive the usual copy-paste slips in an address: quotes, spaces, a lost "h" ("ttps://"),
    a missing scheme or colon. Returns "" if it still isn't a web address."""
    v = (value or "").strip().strip("\"'<> ").strip()
    if not v:
        return ""
    v = re.sub(r"^(?:h?t?t?ps?|https?)(:?//|:/|:)", lambda m: "http://" if m.group(0).lower().startswith("http:")
               else "https://", v, flags=re.I)
    if not re.match(r"https?://", v, re.I):
        v = "https://" + v.lstrip("/")
    return v if re.fullmatch(r"https?://[A-Za-z0-9.-]+(:\d+)?(/\S*)?", v) else ""


def _redirect_uri() -> str:
    """Discord's 'come back to KREUU' address. A typo here silently breaks every Discord setup,
    so fix slips, and fall back to our own callback if the value is unusable."""
    raw = _env("DISCORD_REDIRECT_URI")
    if not raw:
        return ""
    return fix_url(raw) or _public_url().rstrip("/") + "/api/v1/discord/callback"


def _load_dotenv(path: str = ".env") -> None:
    """Tiny .env loader so nobody has to install python-dotenv."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass(frozen=True)
class Settings:
    # AI provider: "anthropic" (Claude), "openai" (any OpenAI-compatible API) or "mock" (offline)
    ai_provider: str = "mock"
    ai_model: str = "claude-sonnet-5-5"
    anthropic_api_key: str = ""
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    ai_timeout_seconds: float = 30.0
    ai_max_output_tokens: int = 2048
    ai_fallback_models: tuple[str, ...] = ()   # tried in order when the main model is out of quota
    groq_api_key: str = ""                     # optional: fast first answers from OpenAI's gpt-oss on Groq (free plan)
    groq_model: str = "openai/gpt-oss-120b"

    # Storage: sqlite:///path.db (default) or postgresql://user:pass@host/db
    database_url: str = "sqlite:///kreuu.db"

    # Auth
    jwt_secret: str = "change-me"
    jwt_ttl_minutes: int = 60 * 24 * 7

    # Website / CORS
    cors_origins: tuple[str, ...] = ()   # empty = only our own addresses (see main.py)
    legacy_accounts: bool = False       # the old unverified password accounts (/auth/*, /assistant/*)
    contact_email: str = "hello@kreuu.org"
    public_base_url: str = "http://localhost:8000"

    # Admin + notifications (sign-ups, waitlist, support escalations)
    admin_key: str = ""                 # emergency password for the team site (code sign-in is preferred)
    admin_emails: tuple = ("hello@kreuu.org",)  # who can sign in to the team site with an email code
    admin_host: str = ""                # e.g. admin.kreuu.org: the team site lives only on this address
    require_verified_email: bool = True # setting KREUU up needs a verified email (6-digit code)
    smtp_host: str = "mail.spacemail.com"
    smtp_port: int = 465
    smtp_user: str = "hello@kreuu.org"
    smtp_password: str = ""             # set in Railway; email alerts are off without it
    notify_email: str = "hello@kreuu.org"
    email_from: str = "hello@kreuu.org" # the address emails come from (must be verified with the email service)
    resend_api_key: str = ""            # Resend email API (works on Railway, which blocks SMTP)
    brevo_api_key: str = ""             # or Brevo email API
    sheets_webhook_url: str = ""        # Google Apps Script web-app URL (see ADMIN.md)

    # Limits
    daily_group_limit: int = 80         # AI replies per group per day (0 = unlimited)
    support_daily_limit: int = 30       # support-chat messages per visitor per day
    spam_user_per_min: int = 6          # requests one person can send KREUU per minute
    spam_group_per_min: int = 20        # requests a whole group can send per minute
    removed_group_days: int = 30        # delete a group's data this long after KREUU is removed
    reader_url: str = "https://r.jina.ai/"  # full-page reader fallback for links ("" = off)

    # Discord
    discord_bot_token: str = ""
    discord_client_id: str = ""
    discord_client_secret: str = ""   # lets the callback verify which server KREUU joined
    discord_redirect_uri: str = ""  # e.g. https://api.kreuu.org/api/v1/discord/callback
    discord_permissions: str = "277562379328"  # read/send, history, threads, embeds, files, webhooks

    # Telegram
    telegram_bot_token: str = ""
    telegram_webhook_secret: str = ""
    telegram_bot_username: str = ""   # without the @, e.g. KreuuBot

    # Engine behaviour
    bot_name: str = "KREUU"
    context_messages: int = 80          # recent messages shown word for word
    context_char_budget: int = 24000
    retention_days: int = 90            # raw messages kept this long; digests keep the gist after
    web_search: str = ""                # "" = free sources (Google News RSS + Wikipedia) | "gemini" (needs billing)
    live_web: bool = True               # look things up when a question is about current events
    doc_chars: int = 60000              # how much of a long document goes into one answer
    extra: dict = field(default_factory=dict)


def load_settings() -> Settings:
    _load_dotenv()
    provider = _env("KREUU_AI_PROVIDER", "")
    if not provider:
        provider = "anthropic" if _env("ANTHROPIC_API_KEY") else ("openai" if _env("OPENAI_API_KEY") else "mock")
    origins = tuple(o.strip() for o in _env("KREUU_CORS_ORIGINS", "").split(",") if o.strip() and o.strip() != "*")
    return Settings(
        ai_provider=provider,
        ai_model=_env("KREUU_AI_MODEL", "claude-sonnet-5-5" if provider == "anthropic" else "gpt-4o-mini"),
        anthropic_api_key=_env("ANTHROPIC_API_KEY"),
        openai_api_key=_env("OPENAI_API_KEY"),
        openai_base_url=_env("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        ai_timeout_seconds=float(_env("KREUU_AI_TIMEOUT", "30")),
        groq_api_key=_env("GROQ_API_KEY"),
        groq_model=_env("KREUU_GROQ_MODEL", "openai/gpt-oss-120b"),
        ai_max_output_tokens=int(_env("KREUU_AI_MAX_TOKENS", "2048")),
        ai_fallback_models=tuple(m.strip() for m in _env("KREUU_AI_FALLBACK_MODELS").split(",") if m.strip()),
        database_url=_env("DATABASE_URL", "sqlite:///kreuu.db"),
        jwt_secret=_env("KREUU_JWT_SECRET", "change-me"),
        jwt_ttl_minutes=int(_env("KREUU_JWT_TTL_MINUTES", str(60 * 24 * 7))),
        cors_origins=origins,
        legacy_accounts=_env("KREUU_LEGACY_ACCOUNTS", "") in ("1", "true", "yes"),
        contact_email=_env("KREUU_CONTACT_EMAIL", "hello@kreuu.org"),
        admin_key=_env("KREUU_ADMIN_KEY"),
        admin_emails=tuple(e.strip().lower() for e in _env("KREUU_ADMIN_EMAILS", "hello@kreuu.org").split(",")
                           if e.strip()),
        admin_host=_env("KREUU_ADMIN_HOST").lower().removeprefix("https://").removeprefix("http://").strip("/"),
        require_verified_email=_env("KREUU_REQUIRE_VERIFIED_EMAIL", "1") not in ("0", "false", "no", "off"),
        smtp_host=_env("SMTP_HOST", "mail.spacemail.com"),
        smtp_port=int(_env("SMTP_PORT", "465")),
        smtp_user=_env("SMTP_USER", "hello@kreuu.org"),
        smtp_password=_env("SMTP_PASSWORD"),
        notify_email=_env("KREUU_NOTIFY_EMAIL", "hello@kreuu.org"),
        email_from=_env("KREUU_EMAIL_FROM", _env("SMTP_USER", "hello@kreuu.org")),
        resend_api_key=_env("RESEND_API_KEY"),
        brevo_api_key=_env("BREVO_API_KEY"),
        sheets_webhook_url=_env("SHEETS_WEBHOOK_URL"),
        daily_group_limit=int(_env("KREUU_DAILY_GROUP_LIMIT", "80")),
        support_daily_limit=int(_env("KREUU_SUPPORT_DAILY_LIMIT", "30")),
        spam_user_per_min=int(_env("KREUU_SPAM_USER_PER_MIN", "6")),
        spam_group_per_min=int(_env("KREUU_SPAM_GROUP_PER_MIN", "20")),
        removed_group_days=int(_env("KREUU_REMOVED_GROUP_DAYS", "30")),
        reader_url=_env("KREUU_READER_URL", "https://r.jina.ai/"),
        public_base_url=_public_url(),
        discord_bot_token=_env("DISCORD_BOT_TOKEN"),
        discord_client_id=_env("DISCORD_CLIENT_ID"),
        discord_client_secret=_env("DISCORD_CLIENT_SECRET"),
        discord_redirect_uri=_redirect_uri(),
        discord_permissions=_env("DISCORD_PERMISSIONS", "277562379328"),
        telegram_bot_token=re.sub(r"^bot(?=\d)", "", _env("TELEGRAM_BOT_TOKEN").strip("\"' ")),  # forgive quotes / "bot" prefix
        telegram_webhook_secret=_env("TELEGRAM_WEBHOOK_SECRET"),
        telegram_bot_username=_env("TELEGRAM_BOT_USERNAME").lstrip("@"),
        bot_name=_env("KREUU_BOT_NAME", "KREUU"),
        context_messages=int(_env("KREUU_CONTEXT_MESSAGES", "80")),
        context_char_budget=int(_env("KREUU_CONTEXT_CHARS", "24000")),
        retention_days=int(_env("KREUU_RETENTION_DAYS", "90")),
        web_search=_env("KREUU_WEB_SEARCH", "").lower(),
        live_web=_env("KREUU_LIVE_WEB", "1") not in ("0", "false", "no"),
        doc_chars=int(_env("KREUU_DOC_CHARS", "60000")),
    )
