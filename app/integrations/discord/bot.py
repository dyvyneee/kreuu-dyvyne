"""KREUU on Discord.  Run:  python -m app.integrations.discord.bot

Setup in the Discord Developer Portal (https://discord.com/developers/applications):
1. New Application -> Bot -> Reset Token -> put it in DISCORD_BOT_TOKEN.
2. Bot -> Privileged Gateway Intents -> turn ON "Message Content Intent".
3. OAuth2 -> copy Client ID and Client Secret into DISCORD_CLIENT_ID / DISCORD_CLIENT_SECRET.
4. OAuth2 -> Redirects -> add https://<your-api>/api/v1/discord/callback, and put the same
   URL in DISCORD_REDIRECT_URI. The website's "Add to Discord" link then sets everything up.

Each personality speaks with its own name and avatar (via a channel webhook, if KREUU has
"Manage Webhooks"); otherwise KREUU replies normally with the personality's emoji.
Slash commands: /kreuu-help, /personality, /mode, /summary, /catchup, /recap, /search, /news,
/remind, /read-history, /decisions, /panel, /connect.
"""
from __future__ import annotations

import asyncio
import logging
import time

try:
    import discord
    from discord import app_commands
except ImportError as exc:  # pragma: no cover
    raise SystemExit("Install the Discord library first:  pip install discord.py") from exc

from app.core.ai import personas
from app.core.ai.types import Action, Message, Reply
from app.core.container import Container, get_container
from app.core.reliability import alerts_for
from app.core.ai.engine import PROPOSAL_HEAD
from app.integrations.discord.normalise import chunk, history_message, is_admin, private_channel_id, to_message

log = logging.getLogger("kreuu.discord")
WEBHOOK_NAME = "KREUU"


class KreuuBot(discord.Client):
    def __init__(self, container: Container):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents,
                         allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True))
        self.c = container
        self.tree = app_commands.CommandTree(self)
        self._hooks: dict[int, discord.Webhook | None] = {}
        register_commands(self)

    async def setup_hook(self) -> None:
        await self.tree.sync()
        self.loop.create_task(self._reminder_loop())

    async def _reminder_loop(self) -> None:
        await self.wait_until_ready()
        while not self.is_closed():
            try:
                for r in await asyncio.to_thread(self.c.engine.due_reminders, "discord"):
                    channel = self.get_channel(int(r["target"])) if r["target"].isdigit() else None
                    if channel:
                        await channel.send(r["message"])
            except Exception:
                log.exception("reminder loop")
            try:   # saves by silence, quiet groups' decision checks, proposals that never reached the chat
                swept = await asyncio.to_thread(self.c.engine.sweep_decisions, "discord")
            except Exception:
                log.exception("decision sweep")
                swept = []
            for s in swept:          # one group's failure never stops the others
                try:
                    channel = self.get_channel(int(s["target"])) if s["target"].isdigit() else None
                    if channel is None:
                        continue
                    ids, complete = [], True
                    for part in chunk(s["reply"].text):
                        try:
                            ids.append(str((await channel.send(part)).id))
                        except discord.HTTPException:
                            complete = False
                            break
                    await asyncio.to_thread(self.c.engine.delivered, s["group_key"], s["reply"], ids, complete)
                except Exception:
                    log.exception("posting a sweep result failed for %s", s.get("group_key"))
            await asyncio.sleep(30)

    async def read_history(self, channel, days: int = 90, limit: int = 3000) -> dict:
        """Read up to `limit` messages / `days` days of a channel into long memory."""
        after = discord.utils.utcnow() - __import__("datetime").timedelta(days=days)
        msgs = []
        async for m in channel.history(limit=limit, after=after, oldest_first=True):
            hm = history_message(m, self.user)
            if hm:
                msgs.append(hm)
        return await asyncio.to_thread(self.c.engine.ingest_history, msgs)

    async def on_ready(self):
        from app.core.container import STATUS
        STATUS["discord"] = f"online as {self.user} in {len(self.guilds)} server(s)"
        if self.application_id:
            STATUS["discord_app_id"] = str(self.application_id)  # used for invite links
        log.info("KREUU online as %s in %d servers (AI: %s)", self.user, len(self.guilds), self.c.engine.provider.name)
        await self.change_presence(activity=discord.Activity(type=discord.ActivityType.listening, name="@KREUU"))
        # Catch up on servers that removed KREUU while it was offline (and ones that re-added it).
        try:
            here = {f"discord:{g.id}" for g in self.guilds}
            scheduled = {r["group_key"] for r in self.c.store.removed_groups()}
            servers = {s["group_key"] for s in self.c.store.setups(2000)
                       if s.get("status") == "connected" and str(s.get("group_key", "")).startswith("discord:")}
            for key in servers:  # only servers connected through the website (never private chats)
                if "#" not in key:
                    if key in here:
                        self.c.lifecycle.returned(key) if key in scheduled else None
                    elif key not in scheduled:
                        self.c.lifecycle.removed(key)
        except Exception:
            log.exception("removed-server catch-up")

    async def on_guild_remove(self, guild: discord.Guild):
        """Removed from a server: its data is deleted in 30 days unless KREUU is added back."""
        from app.core.container import STATUS
        STATUS["discord"] = f"online as {self.user} in {len(self.guilds)} server(s)"
        self.c.lifecycle.removed(f"discord:{guild.id}", guild.name)

    async def on_guild_join(self, guild: discord.Guild):
        from app.core.container import STATUS
        STATUS["discord"] = f"online as {self.user} in {len(self.guilds)} server(s)"
        self.c.lifecycle.returned(f"discord:{guild.id}")
        channel = guild.system_channel or next(
            (ch for ch in guild.text_channels if ch.permissions_for(guild.me).send_messages), None)
        if not channel:
            return
        s = self.c.store.get_settings(f"discord:{guild.id}")
        p = personas.get(s.persona)
        embed = discord.Embed(
            title=f"🤖 Heads up, {guild.name}: a bot has joined",
            description=(f"I'm **KREUU**, an AI teammate, and I'm a bot, not a person. I can read messages in the channels "
                         "I can see, so I can catch people up, save decisions and answer when you mention **@KREUU**. "
                         "I only remember things inside this server.\n\n"
                         f"Right now I'm **{p.emoji} {p.name}**: {p.tagline}.\n"
                         "• **@KREUU help** to see what I can do\n• **@KREUU catch me up** for a summary\n"
                         "• **@KREUU be quiet** and I'll only reply when mentioned\n• **/personality** to change my vibe\n\n"
                         "KREUU is for adults (18+). Admins can remove me any time. Questions: hello@kreuu.org"),
            colour=discord.Colour.from_str(p.colour[1]))
        embed.set_thumbnail(url=self.avatar_url(p.key))
        embed.set_footer(text="KREUU is free while in development · kreuu.org")
        await asyncio.sleep(4)   # give the website's "Authorise" redirect a moment to link this server first
        if not self.c.store.connected_setups_for_group(f"discord:{guild.id}"):
            embed.add_field(name="Set KREUU up on the website?",
                            value="Link this server to your dashboard: type **@KREUU connect** and your setup code "
                                  "(it's in your KREUU dashboard under *My groups*).", inline=False)
        await channel.send(content="🤖 **A bot has joined this server.**", embed=embed)

    async def on_message(self, message: discord.Message):
        if message.author.bot or message.webhook_id or self.user is None:
            return
        msg = await to_message(message, self.user, self._is_our_webhook)
        called = self.c.engine.is_called(msg)
        try:
            if called:
                async with message.channel.typing():
                    reply = await asyncio.to_thread(self.c.engine.receive, msg)
            else:
                reply = await asyncio.to_thread(self.c.engine.receive, msg)
        except Exception as exc:
            log.exception("engine error")
            alerts_for(self.c.notifier).report("discord message", exc)
            if called:
                await message.reply("Sorry, something went wrong on my side. Try again in a moment.",
                                    mention_author=False)
            return
        if reply:
            ids, complete = await self.send_reply(message, reply)
            if ids:
                await asyncio.to_thread(self.c.engine.delivered, msg.group_key, reply, ids, complete)
            if reply.action == Action.BACKFILL:
                started = time.time()
                async with message.channel.typing():
                    result = await self.read_history(message.channel)
                await message.channel.send(
                    f"📚 Done. I read {result['messages']:,} messages from the last 90 days and wrote "
                    f"{result['digests']} memory notes in {int(time.time() - started)}s. "
                    "Ask me anything about them, e.g. “@KREUU when did we talk about the budget?”")

    # ---------------------------------------------------------------- reactions, edits, deletions
    def _key(self, channel, guild_id) -> str:
        if guild_id is None:
            return f"discord:{getattr(channel, 'id', '')}"
        private = private_channel_id(channel) if channel is not None else ""
        return f"discord:{guild_id}" + (f"#{private}" if private else "")

    async def on_raw_reaction_add(self, payload) -> None:
        """✅ / 👍 on a proposal saves it; ❌ / 👎 drops it, same as replying "yes" or "no"."""
        emoji = str(payload.emoji)
        if self.user is None or payload.user_id == self.user.id or emoji not in ("✅", "👍", "❌", "👎"):
            return
        member = payload.member
        if member is not None and member.bot:
            return
        channel = self.get_channel(payload.channel_id)
        if channel is None:
            return
        try:
            message = await channel.fetch_message(payload.message_id)
        except discord.HTTPException:
            return
        ours = message.author.id == self.user.id or self._is_our_webhook(message.webhook_id)
        if not ours:
            return
        name = getattr(member, "display_name", None) or "someone"
        # Bound by the message id (any part of a long proposal works); the text is only for older messages.
        reply = await asyncio.to_thread(self.c.engine.react_to_proposal, self._key(channel, payload.guild_id), name,
                                        message.content if PROPOSAL_HEAD in message.content else "",
                                        emoji in ("✅", "👍"), str(payload.message_id), str(payload.user_id))
        if reply:
            for part in chunk(reply.text):
                await channel.send(part)

    async def on_raw_message_edit(self, payload) -> None:
        content = (payload.data or {}).get("content")
        channel = self.get_channel(payload.channel_id)
        if content is None or channel is None:
            return
        await asyncio.to_thread(self.c.engine.message_edited, self._key(channel, payload.guild_id),
                                str(payload.message_id), content)

    async def on_raw_message_delete(self, payload) -> None:
        channel = self.get_channel(payload.channel_id)
        if channel is not None:
            await asyncio.to_thread(self.c.engine.message_edited, self._key(channel, payload.guild_id),
                                    str(payload.message_id), None)

    # ---------------------------------------------------------------- output
    def avatar_url(self, key: str) -> str:
        return f"{self.c.settings.public_base_url.rstrip('/')}/static/avatars/{key}.png"

    def _is_our_webhook(self, webhook_id: int | None) -> bool:
        return bool(webhook_id) and any(h and h.id == webhook_id for h in self._hooks.values())

    async def _webhook(self, channel) -> discord.Webhook | None:
        if not isinstance(channel, discord.TextChannel):
            return None
        if channel.id in self._hooks:
            return self._hooks[channel.id]
        hook = None
        if channel.permissions_for(channel.guild.me).manage_webhooks:
            try:
                hook = next((h for h in await channel.webhooks() if h.name == WEBHOOK_NAME and h.token), None)
                hook = hook or await channel.create_webhook(name=WEBHOOK_NAME, reason="KREUU personalities")
            except discord.HTTPException:
                hook = None
        self._hooks[channel.id] = hook
        return hook

    async def send_reply(self, message: discord.Message, reply: Reply) -> tuple[list[str], bool]:
        """Post a reply. Returns (ids of the messages posted, whether every part was posted)."""
        ids: list[str] = []
        p = personas.get(reply.persona)
        parts = chunk(reply.text)
        public_avatars = self.c.settings.public_base_url.startswith("https://")
        hook = await self._webhook(message.channel) if public_avatars else None
        if hook and reply.action != Action.PANEL:
            first = parts[0]
            if not reply.unprompted:
                first = f"{message.author.mention} {first}"
            try:
                for i, part in enumerate(parts):
                    sent = await hook.send(first if i == 0 else part, username=p.display,
                                           avatar_url=self.avatar_url(p.key), wait=True,
                                           allowed_mentions=discord.AllowedMentions(users=[message.author]))
                    ids.append(str(sent.id))
                return ids, True
            except discord.HTTPException:
                self._hooks[message.channel.id] = None  # fall back below
                if ids:
                    return ids, False
        head = f"{p.emoji} " if p.key != "guide" and reply.action != Action.PANEL else ""
        try:
            if reply.unprompted:
                ids.append(str((await message.channel.send(head + parts[0])).id))
            else:
                try:
                    ids.append(str((await message.reply(head + parts[0], mention_author=False)).id))
                except discord.HTTPException:   # e.g. no "Read Message History" here: send it plainly
                    ids.append(str((await message.channel.send(
                        f"{message.author.mention} {head}{parts[0]}",
                        allowed_mentions=discord.AllowedMentions(users=[message.author]))).id))
            for part in parts[1:]:
                ids.append(str((await message.channel.send(part)).id))
            return ids, True
        except discord.Forbidden:
            log.warning("no permission to speak in #%s (%s)", getattr(message.channel, "name", "?"),
                        getattr(message.guild, "name", "DM"))
            try:   # tell the person privately instead of staying silent
                await message.author.send(
                    f"I can't post in #{getattr(message.channel, 'name', 'that channel')}: I don't have permission to "
                    "send messages there. A server admin can fix it in the channel's settings → Permissions → KREUU. "
                    "Here's my reply:\n\n" + parts[0][:1700])
            except discord.HTTPException:
                pass
            return ids, False
        except discord.HTTPException:
            log.warning("a reply was only partly posted (%d parts)", len(ids))
            return ids, False


def register_commands(bot: KreuuBot) -> None:
    tree = bot.tree
    choices = [app_commands.Choice(name=f"{p.emoji} {p.name}: {p.tagline}"[:100], value=p.key)
               for p in personas.PERSONAS.values()]

    def as_message(inter: discord.Interaction, text: str) -> Message:
        guild = inter.guild
        return Message(platform="discord", group_id=str(guild.id if guild else inter.channel_id),
                       channel_id=private_channel_id(inter.channel) if guild and inter.channel else "",
                       is_admin=guild is None or is_admin(inter.user),
                       author_id=str(inter.user.id), author_name=inter.user.display_name,
                       text=f"@KREUU {text}", message_id=str(inter.id), mentions_bot=True, is_direct=guild is None,
                       reply_target=str(inter.channel_id))

    async def run(inter: discord.Interaction, text: str, ephemeral: bool = False):
        await inter.response.defer(thinking=True, ephemeral=ephemeral)
        m = as_message(inter, text)
        reply = await asyncio.to_thread(bot.c.engine.receive, m)
        p = personas.get(reply.persona if reply else "guide")
        ids, complete = [], True
        for i, part in enumerate(chunk(reply.text if reply else "…")):
            try:
                sent = await inter.followup.send((f"{p.emoji} " if i == 0 and p.key != "guide" else "") + part,
                                                 ephemeral=ephemeral, wait=True)
                ids.append(str(sent.id))
            except discord.HTTPException:
                complete = False
                break
        if reply and not ephemeral:
            await asyncio.to_thread(bot.c.engine.delivered, m.group_key, reply, ids, complete)

    @tree.command(name="kreuu-help", description="What KREUU can do")
    async def help_cmd(inter: discord.Interaction):
        await run(inter, "help", ephemeral=True)

    @tree.command(name="personality", description="Change KREUU's personality for this server")
    @app_commands.choices(personality=choices)
    async def personality(inter: discord.Interaction, personality: app_commands.Choice[str]):
        await run(inter, f"be the {personality.value}")

    @tree.command(name="mode", description="When should KREUU speak?")
    @app_commands.choices(mode=[
        app_commands.Choice(name="Only when mentioned", value="be quiet, only reply when mentioned"),
        app_commands.Choice(name="Jump in when useful (smart)", value="you can jump in when useful"),
        app_commands.Choice(name="Reply to most messages", value="reply to everything")])
    async def mode(inter: discord.Interaction, mode: app_commands.Choice[str]):
        await run(inter, mode.value)

    @tree.command(name="summary", description="Catch up on the conversation")
    async def summary(inter: discord.Interaction):
        await run(inter, "catch me up")

    @tree.command(name="decisions", description="Show this server's saved decisions")
    async def decisions(inter: discord.Interaction):
        await run(inter, "what have we decided?")

    @tree.command(name="export", description="Progress report: decisions and to-dos, ready to share")
    async def export(inter: discord.Interaction):
        await run(inter, "export")

    @tree.command(name="panel", description="Researcher, Challenger and Guide weigh in together")
    async def panel(inter: discord.Interaction, question: str):
        await run(inter, f"panel: {question}")

    @tree.command(name="catchup", description="What did I miss since I was last here?")
    async def catchup(inter: discord.Interaction):
        await run(inter, "catch me up", ephemeral=True)

    @tree.command(name="recap", description="Recap a time period, e.g. this week or last 30 days")
    @app_commands.choices(period=[app_commands.Choice(name=n, value=n) for n in
                                  ("today", "yesterday", "this week", "last 30 days", "last 90 days")])
    async def recap(inter: discord.Interaction, period: app_commands.Choice[str]):
        await run(inter, f"recap {period.value}")

    @tree.command(name="search", description="Search the last 90 days of this server")
    async def search(inter: discord.Interaction, what: str):
        await run(inter, f"when did we talk about {what}")

    @tree.command(name="news", description="Live news on any topic")
    async def news_cmd(inter: discord.Interaction, topic: str = ""):
        await run(inter, f"latest news on {topic}" if topic else "news headlines")

    @tree.command(name="remind", description="Set a reminder for this channel")
    async def remind(inter: discord.Interaction, what_and_when: str):
        await run(inter, f"remind us {what_and_when}")

    @tree.command(name="read-history", description="Let KREUU read this channel's last 90 days (up to 3,000 messages)")
    async def read_hist(inter: discord.Interaction):
        await inter.response.defer(thinking=True)
        result = await bot.read_history(inter.channel)
        await inter.followup.send(f"📚 Done. I read {result['messages']:,} messages and wrote "
                                  f"{result['digests']} memory notes.")

    @tree.command(name="connect", description="Link this server to your setup from kreuu.org")
    async def connect(inter: discord.Interaction, code: str):
        await run(inter, f"connect {code.strip()}", ephemeral=True)


def main() -> None:
    c = get_container()
    if not c.settings.discord_bot_token:
        raise SystemExit("Set DISCORD_BOT_TOKEN in .env first (see the README).")
    KreuuBot(c).run(c.settings.discord_bot_token, log_handler=None)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    main()
