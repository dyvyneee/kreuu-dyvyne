"""Builds the shared objects once. The API server and the Discord bot both use this,
so they share one engine, one database and one set of settings."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from app.core.ai.engine import KreuuEngine
from app.core.ai.providers import build_provider
from app.core.config import Settings, load_settings
from app.core.store.sql import SQLStore
from app.services.auth import AuthService
from app.services.notify import Notifier
from app.services.support import SupportService
from app.services.website import WebsiteService


STATUS: dict[str, str] = {"discord": "off"}   # live status shown on /health


@dataclass
class Container:
    settings: Settings
    store: SQLStore
    engine: KreuuEngine
    auth: AuthService
    website: WebsiteService
    notifier: Notifier
    support: SupportService
    lifecycle: "GroupLifecycle"
    manage: "ManageService"
    accounts: "AccountService"


def build(settings: Settings | None = None) -> Container:
    settings = settings or load_settings()
    store = SQLStore(settings.database_url)
    engine = KreuuEngine(store, build_provider(settings), bot_name=settings.bot_name,
                         context_messages=settings.context_messages,
                         context_char_budget=settings.context_char_budget,
                         max_tokens=settings.ai_max_output_tokens,
                         retention_days=settings.retention_days, web_search=settings.web_search,
                         gemini_key=settings.openai_api_key if "generativelanguage" in settings.openai_base_url else "",
                         gemini_model=settings.ai_model, doc_chars=settings.doc_chars, live_web=settings.live_web,
                         daily_group_limit=settings.daily_group_limit, reader_url=settings.reader_url,
                         spam_user_per_min=settings.spam_user_per_min,
                         spam_group_per_min=settings.spam_group_per_min)
    notifier = Notifier(settings)
    website = WebsiteService(store, settings, notifier)
    engine.on_connect = website.connect_group   # "@KREUU connect <code>" in any group
    auth = AuthService(store, settings.jwt_secret, settings.jwt_ttl_minutes, notifier)
    support = SupportService(lambda system, user, n: engine._complete(system, user, n), store, notifier,
                             settings.contact_email, settings.support_daily_limit)
    from app.services.lifecycle import GroupLifecycle
    lifecycle = GroupLifecycle(store, settings.retention_days, settings.removed_group_days, notifier)
    from app.services.manage import ManageService
    manage = ManageService(store, website, notifier, settings.daily_group_limit, settings.removed_group_days)
    website.manage = manage
    engine.share_link = manage.share_url
    from app.services.accounts import AccountService
    accounts = AccountService(store, notifier, list(settings.admin_emails))
    return Container(settings, store, engine, auth, website, notifier, support, lifecycle, manage, accounts)


@lru_cache(maxsize=1)
def get_container() -> Container:
    return build()
