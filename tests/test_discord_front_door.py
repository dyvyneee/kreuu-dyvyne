"""Ryo's report (15 Dec): a self-serve Discord setup must work end to end."""
import asyncio
import importlib
from types import SimpleNamespace as NS
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.integrations.discord.normalise import clean_text, to_message


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setenv("KREUU_AI_PROVIDER", "mock")
    monkeypatch.setenv("KREUU_JWT_SECRET", "x" * 40)
    from app.core import container
    container.get_container.cache_clear()
    import app.main
    importlib.reload(app.main)
    return TestClient(app.main.app)


BOT = NS(id=1111, name="KREUU")


def _msg(content, roles=(), mentions=()):
    me = NS(roles=[r for r in roles if r.managed])
    guild = NS(id=999, me=me)
    return NS(guild=guild, channel=NS(id=5), author=NS(id=2, bot=False, display_name="Ryo", name="ryo"),
              content=content, id=77, reference=None, attachments=[], mentions=list(mentions),
              role_mentions=list(roles), created_at=datetime.now(timezone.utc), webhook_id=None)


def test_mentioning_kreuus_role_counts_as_calling_kreuu():
    role = NS(id=4242, managed=True, tags=NS(bot_id=1111))
    m = asyncio.run(to_message(_msg("<@&4242> connect 3fa9c2d81b7e", roles=[role]), BOT))
    assert m.mentions_bot and m.text == "@KREUU connect 3fa9c2d81b7e"
    # someone else's role is not KREUU
    other = NS(id=5, managed=False, tags=None)
    m = asyncio.run(to_message(_msg("<@&5> help", roles=[other]), BOT))
    assert not m.mentions_bot
    # the bot itself still works
    m = asyncio.run(to_message(_msg("<@1111> help", mentions=[BOT]), BOT))
    assert m.mentions_bot and m.text == "@KREUU help"
    assert clean_text("<@!1111> hi", 1111) == "@KREUU hi"


def test_a_typo_in_the_redirect_setting_cannot_break_setup(monkeypatch):
    from app.core import config
    monkeypatch.setenv("DISCORD_REDIRECT_URI", "ttps://kreuu.org/api/v1/discord/callback")
    monkeypatch.setenv("KREUU_PUBLIC_BASE_URL", "https://kreuu.org")
    s = config.load_settings()
    assert s.discord_redirect_uri == "https://kreuu.org/api/v1/discord/callback"
    monkeypatch.setenv("DISCORD_REDIRECT_URI", "not a url at all")
    s = config.load_settings()
    assert s.discord_redirect_uri == "https://kreuu.org/api/v1/discord/callback"


def test_install_link_uses_the_fixed_https_address(client, monkeypatch):
    from app.core.container import get_container
    c = get_container()
    import dataclasses
    monkeypatch.setattr(c.website, "settings", dataclasses.replace(
        c.settings, discord_client_id="123", discord_redirect_uri="https://kreuu.org/api/v1/discord/callback"))
    link = c.website.discord_install_link("3fa9c2d81b7e")
    assert "redirect_uri=https%3A%2F%2Fkreuu.org%2Fapi%2Fv1%2Fdiscord%2Fcallback" in link


def test_callback_errors_are_escaped_and_point_to_the_connect_command(client):
    r = client.get("/api/v1/discord/callback?error=<script>alert(1)</script>")
    assert "<script>alert(1)" not in r.text
    r = client.get("/api/v1/discord/callback?state=3fa9c2d81b7e&guild_id=abc")
    assert "@KREUU connect 3fa9c2d81b7e" in r.text
