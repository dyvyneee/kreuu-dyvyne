"""Turn Discord events into KREUU Messages, and KREUU replies into Discord-sized chunks."""
from __future__ import annotations

import re

from app.core.ai.types import Attachment, Message

MAX_FILE = 15 * 1024 * 1024

DISCORD_LIMIT = 2000


async def to_message(message, bot_user, is_our_webhook=lambda _id: False) -> Message:
    """`message` is a discord.Message; kept untyped so this module imports without discord.py."""
    is_dm = getattr(message, "guild", None) is None
    replies_to_bot = False
    reply_to_text = ""
    ref = getattr(message, "reference", None)
    if ref is not None and getattr(ref, "resolved", None) is not None:
        resolved = ref.resolved
        reply_to_text = (getattr(resolved, "content", "") or "")[:2000]
        for a in getattr(resolved, "attachments", []) or []:
            reply_to_text += f" {a.url}"
        replies_to_bot = (getattr(getattr(resolved, "author", None), "id", None) == bot_user.id
                          or is_our_webhook(getattr(resolved, "webhook_id", None)))
    # Discord gives every bot a role with its name. People often pick that "@KREUU" role from the
    # list instead of the bot itself, so a mention of our role counts as calling KREUU.
    our_roles = [r for r in getattr(message, "role_mentions", []) or [] if _is_our_role(r, message, bot_user)]
    text = clean_text(message.content, bot_user.id, [r.id for r in our_roles])
    attachments = []
    for a in getattr(message, "attachments", []) or []:
        data = None
        if (a.size or 0) <= MAX_FILE:
            try:
                data = await a.read()
            except Exception:
                data = None
        attachments.append(Attachment(name=a.filename, mime=a.content_type or "", data=data, url=a.url,
                                      size=a.size or 0))
    mentioned = bot_user in (getattr(message, "mentions", []) or []) or bool(our_roles)
    called = mentioned or replies_to_bot
    if not attachments and called and ref is not None and getattr(ref, "resolved", None) is not None:
        # "@KREUU summarise this" as a reply to someone's file: read that file
        for a in getattr(ref.resolved, "attachments", []) or []:
            data = None
            if (a.size or 0) <= MAX_FILE:
                try:
                    data = await a.read()
                except Exception:
                    data = None
            attachments.append(Attachment(name=a.filename, mime=a.content_type or "", data=data, url=a.url,
                                          size=a.size or 0))
    return Message(
        platform="discord",
        group_id=str(message.channel.id) if is_dm else str(message.guild.id),
        channel_id="",  # one memory per server; set to str(message.channel.id) for per-channel memory
        author_id=str(message.author.id),
        author_name=getattr(message.author, "display_name", None) or message.author.name,
        text=text,
        message_id=str(message.id),
        is_bot=bool(message.author.bot),
        mentions_bot=mentioned,
        replies_to_bot=replies_to_bot,
        is_direct=is_dm,
        ts=int(message.created_at.timestamp()),
        attachments=attachments,
        reply_to_text=reply_to_text,
        reply_target=str(message.channel.id),
    )


def history_message(message, bot_user) -> Message | None:
    """A past Discord message, for reading channel history (no downloads, no mention flags)."""
    if getattr(message.author, "bot", False) and message.author.id != bot_user.id:
        return None
    text = clean_text(message.content, bot_user.id)
    if not text:
        return None
    return Message(platform="discord", group_id=str(message.guild.id) if message.guild else str(message.channel.id),
                   author_id="kreuu" if message.author.id == bot_user.id else str(message.author.id),
                   author_name=getattr(message.author, "display_name", None) or message.author.name,
                   text=text, message_id=str(message.id), is_bot=message.author.id == bot_user.id,
                   ts=int(message.created_at.timestamp()))


def _is_our_role(role, message, bot_user) -> bool:
    tags = getattr(role, "tags", None)
    if tags is not None and getattr(tags, "bot_id", None) == bot_user.id:
        return True
    me = getattr(getattr(message, "guild", None), "me", None)
    return bool(getattr(role, "managed", False) and me is not None and role in (getattr(me, "roles", []) or []))


def clean_text(content: str, bot_id: int, role_ids=()) -> str:
    """Turn the raw <@123> mention of the bot (or <@&456> of its role) into a readable @KREUU."""
    text = re.sub(rf"<@!?{bot_id}>", "@KREUU", content or "")
    for rid in role_ids:
        text = text.replace(f"<@&{rid}>", "@KREUU")
    return text.strip()


def chunk(text: str, limit: int = DISCORD_LIMIT) -> list[str]:
    """Split long replies on paragraph/line boundaries so nothing is cut mid-word."""
    text = text.strip() or "…"
    parts: list[str] = []
    while len(text) > limit:
        cut = max(text.rfind("\n\n", 0, limit), text.rfind("\n", 0, limit), text.rfind(" ", 0, limit))
        cut = cut if cut > limit // 2 else limit
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    parts.append(text)
    return parts
