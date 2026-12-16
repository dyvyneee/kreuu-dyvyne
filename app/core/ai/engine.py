"""KREUU Core: the collaboration engine.

    adapter (Discord/Telegram/web)  ->  engine.receive(message)  ->  Reply | None

For every message the engine:
1. stores it (if the group allows memory), scoped to that group only;
2. decides whether to speak: called (mention, reply, DM), or, in smart mode, because
   a short contribution would clearly help (open question, confusion, a decision);
3. works out the task (summarise, challenge, log a decision, panel...) and the personality;
4. builds context from recent messages, saved decisions, action items and group settings;
5. calls the model, saves any decisions/action items, and returns the reply.

It knows nothing about Discord or HTTP, which lets KREUU Messenger and KREUU Connect
share one brain.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Callable

from app.core.ai import spam
from app.core.ai.spam import SpamGuard
from app.core.store.sql import SQLStore

from datetime import datetime

from app.core.tools import documents as docs_tool
from app.core.tools import web

from . import personas, prompts
from .actions import classify, mentions_kreuu, strip_mention
from .memory import LongMemory, _stamp, _zone, now_line, parse_range
from .personas import Persona
from .providers import LLMProvider, MockProvider, ProviderError
from .types import Action, ActionItem, Decision, GroupSettings, Message, Reply

log = logging.getLogger("kreuu.engine")
_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="kreuu")

FALLBACK = ("I couldn't reach my AI model just now, so I can't answer properly. "
            "Please try again in a minute.")

DECISION_HINT = re.compile(
    r"\b(we('ve| have)? (decided|agreed)|let'?s go with|final answer|it'?s settled|that'?s settled"
    r"|we('ll| will) go with|agreed[.!]?$|deal[.!]?$)", re.I)
# Agreement in a normal group chat rarely says "we've decided". These are the everyday signs that
# something may have just been settled; they only trigger a check, the AI decides what (if anything) was agreed.
AGREE = re.compile(
    r"\b(ok(ay)?|deal|agreed?|settled|fine by me|works for me|sounds good|let'?s (do|go with)|go with|it is|"
    r"done|confirm(ed)?|sure|bet|yes|yeah|yep|perfect|cool|we('ll| will)|moving|moved|chang(e|ed|ing)|instead|"
    r"final(ly|ise|ize)?|lock(ed)? (it )?in|no wahala|oya)\b|👍|✅|💯|👌|🤝", re.I)
PROPOSAL_HEAD = "📝 Sounds like the group agreed on"
CONFIRM_YES = re.compile(r"^\s*(?:@\w+[,:]?\s*)?(✅|👍|yes|yeah|yep|yup|correct|confirm(ed)?|save|"
                         r"that'?s right|right|true|all good|perfect)", re.I)
CONFIRM_NO = re.compile(r"^\s*(?:@\w+[,:]?\s*)?(❌|👎|no\b|nope|nah|wrong|drop|remove|delete|not (true|right|correct))",
                        re.I)
PENDING_HOURS = 6          # unanswered proposals are saved after this long (nobody objected)
SCAN_EVERY = 30            # also look for decisions after this many messages, even without a sign

OPEN_QUESTION = re.compile(
    r"\b(anyone|anybody|does any(one|body)|who knows|how do (we|i)|what('s| is| are)|which|should we"
    r"|can we|is it|how much|when (is|does|do)|why (is|does|do))\b.*\?\s*$", re.I | re.S)
STUCK = re.compile(r"\b(idk|i don'?t know|not sure|confused|no idea|going (round )?in circles|can'?t decide"
                   r"|we keep|stuck|any ideas|help us|what now)\b", re.I)
# Only questions that really need today's facts go to the web first (it adds a few seconds).
LIVE_HINT = re.compile(r"\b(latest|news|headlines?|price of|prices?|exchange rate|rate of|score|who won|won the|"
                       r"election|weather|stock|naira|dollar|right now|currently)\b", re.I)
FREE_ACTIONS = {Action.EXPORT, Action.HELP, Action.LIST_DECISIONS, Action.FORGET, Action.PERSONA, Action.MODE,
                Action.CONNECT, Action.BACKFILL}   # no AI call, so they never count towards the daily limit
ONE_OFF_PERSONA = re.compile(r"\b(ask|as|from|let|hear from|what does|what would)\s+(the\s+)?(\w[\w' ]{2,20})", re.I)

# How readily each talkativeness level speaks unprompted.
#   cooldown: seconds since KREUU last spoke · gap: human messages since then · score: trigger strength
# talkativeness -> (seconds since KREUU last spoke, human messages since, score needed)
TALK = {"low": (300, 4, 3), "medium": (90, 2, 2), "high": (40, 1, 1)}
# Actions that keep their meaning even when a file is attached ("@KREUU remind us…" with a PDF stays a reminder).
KEEP_ACTION_WITH_FILES = {Action.HELP, Action.PERSONA, Action.MODE, Action.FORGET, Action.CONNECT, Action.BACKFILL,
                          Action.REMIND, Action.LOG_DECISION, Action.LIST_DECISIONS, Action.NEWS, Action.SEARCH}
FILE_REF = re.compile(r"\b(it|this|that|these|those|above)\b|\b(doc|docs|document|pdf|file|attachment|slides?|deck|"
                      r"sheet|spreadsheet|paper|report|notes|essay|cv|resume|contract|proposal|screenshot|image|"
                      r"picture|photo)\b", re.I)
# Questions in English, Pidgin, Yoruba, Igbo, Hausa, French… don't always end with "?".
QUESTION_WORDS = re.compile(
    r"\b(who|what|when|where|why|how|which|should|could|can|would|is it|are we|do we|does anyone|anyone|any idea|"
    r"wetin|abeg|how we go|una|which one|who get|shey|se|kini|bawo|kedu|ina|yaya|me yasa|est-ce|pourquoi|comment)\b",
    re.I)


class KreuuEngine:
    def __init__(self, store: SQLStore, provider: LLMProvider, bot_name: str = "KREUU",
                 context_messages: int = 40, context_char_budget: int = 12000, max_tokens: int = 700,
                 on_connect: Callable[..., GroupSettings] | None = None,
                 retention_days: int = 90, web_search: str = "", gemini_key: str = "", gemini_model: str = "",
                 doc_chars: int = 60000, live_web: bool = True, daily_group_limit: int = 0,
                 reader_url: str = "", spam_user_per_min: int = 6, spam_group_per_min: int = 20):
        self.store = store
        self.spam = SpamGuard(spam_user_per_min, spam_group_per_min)
        self.memory = LongMemory(store, self._complete, retention_days=retention_days,
                                 recent_window=max(context_messages, 40))
        self.web_search, self.gemini_key, self.gemini_model = web_search, gemini_key, gemini_model
        self.doc_chars = doc_chars
        self.live_web = live_web
        self._since_maintain: dict[str, int] = {}
        self.daily_group_limit = daily_group_limit   # AI replies per group per day (0 = unlimited)
        self.reader_url = reader_url
        self.provider = provider
        # Tests and the offline demo run housekeeping in line so results are predictable.
        self.inline_housekeeping = isinstance(provider, MockProvider) or getattr(provider, "name", "") == "broken"
        self.bot_name = bot_name
        self.context_messages = context_messages
        self.context_char_budget = context_char_budget
        self.max_tokens = max_tokens
        self.on_connect = on_connect  # (setup_code, group_key, group_name) -> GroupSettings
        self.share_link = None        # group_key -> URL of its share page, or "" (set by the container)

    # ================================================================ public
    def receive(self, msg: Message) -> Reply | None:
        """Main entry point for every incoming message."""
        if msg.is_bot or not (msg.text.strip() or msg.attachments):
            return None
        file_only = not msg.text.strip()
        if file_only:
            # A PDF/Word/image shared with no words (or a long paste Discord turned into message.txt):
            # remember it, and note it in the chat so "@KREUU summarise the doc" later finds it.
            msg.text = "📎 shared " + ", ".join(a.name or "a file" for a in msg.attachments)
        settings = self.store.get_settings(msg.group_key)
        if settings.memory_enabled:
            self.store.add_message(msg)
            self._ingest_attachments(msg)
        if file_only:
            return self.respond(msg, Action.READ) if msg.is_direct else None
        if settings.memory_enabled:
            self.store.confirm_decisions(msg.group_key, older_than=msg.ts - PENDING_HOURS * 3600)
            answer = self._answer_proposal(msg)
            if answer:
                self._remember_reply(msg, answer)
                return answer
        reply = self.respond(msg) if self.is_called(msg) else self.chime_in(msg, settings)
        if settings.memory_enabled:
            n = self._since_maintain.get(msg.group_key, 0) + 1
            self._since_maintain[msg.group_key] = n
            if n >= 25:  # digest older chat and prune beyond 90 days, every 25 messages
                self._since_maintain[msg.group_key] = 0
                self._background(self.memory.maintain, msg.group_key, msg.ts, max_digests=1)
        return reply

    def _background(self, fn, *args, **kw) -> None:
        """Housekeeping that nobody is waiting for runs after the reply, not before it."""
        if self.inline_housekeeping:
            fn(*args, **kw)
            return

        def run():
            try:
                fn(*args, **kw)
            except Exception:
                log.exception("background job failed")
        threading.Thread(target=run, daemon=True).start()

    def is_called(self, msg: Message) -> bool:
        return bool(msg.is_direct or msg.mentions_bot or msg.replies_to_bot
                    or mentions_kreuu(msg.text, self.bot_name))

    # kept for older callers
    def should_respond(self, msg: Message, reply_mode: str = "mention") -> bool:
        return not msg.is_bot and bool(msg.text.strip()) and (self.is_called(msg) or reply_mode == "always")

    def respond(self, msg: Message, action: Action | None = None) -> Reply | None:
        action = action or classify(msg.text)
        if msg.attachments and action not in KEEP_ACTION_WITH_FILES:
            action = Action.READ
        elif action in (Action.CHAT, Action.SUMMARISE, Action.RESEARCH, Action.CHALLENGE,
                        Action.EXTRACT_ACTIONS, Action.BRAINSTORM) and self._points_at_recent_file(msg):
            action = Action.READ
        settings = self.store.get_settings(msg.group_key)
        verdict = self.spam.check(msg.group_key, msg.author_id, msg.text, at=float(msg.ts) if msg.ts else None)
        if verdict == spam.DROP:
            return None
        if verdict == spam.WARN:
            who = (msg.author_name or "").split()[0] if msg.author_name else ""
            return Reply(f"⏳ Easy{', ' + who if who else ''}! That's a lot of requests in a short time. "
                         "I'll answer again in about a minute, so nothing gets missed and KREUU stays fast "
                         "for everyone.", Action.HELP, persona=settings.persona)
        if action not in FREE_ACTIONS:
            cost = 3 if action == Action.PANEL else 1
            if self._over_limit(msg, settings, cost):
                return self._limit_reply(msg, settings)
        persona = self._one_off_persona(msg.text, action) or personas.get(settings.persona)
        handler = {
            Action.HELP: self._help,
            Action.LIST_DECISIONS: self._list_decisions,
            Action.EXPORT: self._export,
            Action.LOG_DECISION: self._log_decision,
            Action.FORGET: self._forget,
            Action.EXTRACT_ACTIONS: self._extract_actions,
            Action.PERSONA: self._persona,
            Action.MODE: self._mode,
            Action.PANEL: self._panel,
            Action.CONNECT: self._connect,
            Action.CATCH_UP: self._catch_up,
            Action.RECAP: self._recap,
            Action.SEARCH: self._search,
            Action.NEWS: self._news,
            Action.READ: self._read,
            Action.REMIND: self._remind,
            Action.BACKFILL: self._backfill,
        }.get(action, self._generate)
        reply = handler(msg, action, persona)
        if action != Action.FORGET:
            self._remember_reply(msg, reply)
        return reply

    def ask(self, prompt: str, task: Action = Action.CHAT, user_name: str = "You", persona: str = "") -> str:
        """One-off request from the web dashboard's Ask KREUU form (no group)."""
        p = personas.get(persona or "guide")
        system = prompts.system_prompt(self.bot_name, GroupSettings(group_key="web:solo", length="medium"),
                                       [], [], task, p)
        try:
            return self.provider.complete(system, f"Latest message to you from {user_name}: {prompt}",
                                          self.max_tokens)
        except ProviderError as exc:
            log.warning("provider failed: %s", exc)
            return FALLBACK

    # ========================================================== smart chime-in
    def chime_in(self, msg: Message, settings: GroupSettings) -> Reply | None:
        """Decide whether to speak without being mentioned, and if so, what to say."""
        if settings.reply_mode == "mention" and not settings.suggest_decisions:
            return None
        persona = personas.get(settings.persona)
        history = self.store.recent_messages(msg.group_key, 30) if settings.memory_enabled else []
        last_bot = next((m for m in reversed(history) if m.is_bot), None)
        since = [m for m in history if not m.is_bot and (last_bot is None or m.ts >= last_bot.ts)]
        gap_seconds = msg.ts - last_bot.ts if last_bot else 10**9

        # 1) Decisions: notice agreements, write them to the record and ask the group to confirm.
        if settings.memory_enabled and self._scan_due(msg):
            new = self._scan_decisions(msg, settings)
            if new:
                reply = self._propose(msg, new, persona, announce=settings.suggest_decisions
                                      or settings.reply_mode != "mention" or persona.auto_logs_decisions)
                if reply:
                    reply.unprompted = True
                    self._remember_reply(msg, reply)
                    return reply
                return None

        if settings.reply_mode == "mention":
            return None

        # 2) Everything else: only when it clearly helps, and never spammy.
        if settings.reply_mode == "always":
            cooldown, gap, need = 20, 1, 0
        else:
            cooldown, gap, need = TALK.get(persona.talkativeness, TALK["medium"])
        if gap_seconds < cooldown or len(since) < gap:
            return None
        if self._over_limit(msg, settings, 2, peek=True):
            return None  # out of today's budget: stay quiet rather than chime in
        score = self._chime_score(msg, since)
        if score < need:
            return None
        if settings.reply_mode != "always" and not self._gate_says_speak(msg, score):
            self._spend(msg, settings, 1)  # the "should I speak?" check is an AI call too
            return None
        self._spend(msg, settings, 2)
        reply = self._generate(msg, Action.CHIME_IN, persona)
        if reply.text == FALLBACK:
            return None  # never interrupt a group just to say we're broken
        reply.unprompted = True
        self._remember_reply(msg, reply)
        return reply

    def _chime_score(self, msg: Message, since: list[Message]) -> int:
        text = msg.text
        score = 0
        if re.search(rf"\b{re.escape(self.bot_name)}\b", text, re.I):
            score += 3                       # talked about KREUU without the @
        words = len(text.split())
        if OPEN_QUESTION.search(text) or (text.rstrip().endswith("?") and words >= 4):
            score += 2
        elif QUESTION_WORDS.search(text) and words >= 5:
            score += 2                       # sounds like a question even without "?" (Pidgin, Yoruba, voice-typed…)
        if STUCK.search(text):
            score += 2
        if re.search(r"\b(ai|bot|chatgpt|gemini|claude)\b", text, re.I) and "?" in text:
            score += 1                       # asking the room something an assistant could answer
        recent = since[-6:]
        if len(recent) >= 6 and len({m.author_id for m in recent}) >= 2 and sum("?" in m.text for m in recent) >= 2:
            score += 1                       # lots of open questions bouncing around
        if len(text) < 8:
            score -= 2                       # "lol", "ok", "😂"
        return score

    def _gate_says_speak(self, msg: Message, score: int) -> bool:
        if isinstance(self.provider, MockProvider):
            return score >= 2
        found = self._extract_json(prompts.CHIME_GATE.format(bot_name=self.bot_name), msg)
        log.info("chime gate (score %s): %s", score, found)
        if found is None:                    # the check itself failed: trust a strong signal
            return score >= 3
        return bool(found.get("speak"))

    # ============================================================= handlers
    def _generate(self, msg: Message, action: Action, persona: Persona, extra: str = "",
                  images: list[tuple[str, bytes]] | None = None) -> Reply:
        key = msg.group_key
        settings = self.store.get_settings(key)
        system = prompts.system_prompt(self.bot_name, settings, self.store.decisions(key),
                                       self.store.action_items(key), action, persona,
                                       now_text=now_line(settings.timezone, msg.ts))
        sources: list[web.Source] = []
        if not extra and self.live_web and action in (Action.CHAT, Action.RESEARCH) and LIVE_HINT.search(msg.text):
            sources, extra = self._live_sources(strip_mention(msg.text), settings)
        context = self.build_context(msg) + (f"\n\n{extra}" if extra else "")
        try:
            text = self._complete(system, context, self.max_tokens, images=images)
        except ProviderError as exc:
            log.warning("provider failed: %s", exc)
            text = FALLBACK
        if sources and text != FALLBACK:
            text += _source_list(sources)
        return Reply(text=text, action=action, persona=persona.key)

    # ============================================================ daily usage limit
    def _day(self, msg: Message, settings: GroupSettings) -> str:
        return datetime.fromtimestamp(msg.ts, _zone(settings.timezone)).strftime("%Y-%m-%d")

    def _spend(self, msg: Message, settings: GroupSettings, n: int) -> None:
        if self.daily_group_limit:
            self.store.add_usage(msg.group_key, self._day(msg, settings), n)

    def _over_limit(self, msg: Message, settings: GroupSettings, cost: int, peek: bool = False) -> bool:
        """True if this would go past today's AI budget for the group. Otherwise counts it (unless peek)."""
        if not self.daily_group_limit:
            return False
        used, _ = self.store.usage(msg.group_key, self._day(msg, settings))
        if used + cost > self.daily_group_limit:
            return True
        if not peek:
            self.store.add_usage(msg.group_key, self._day(msg, settings), cost)
        return False

    def _limit_reply(self, msg: Message, settings: GroupSettings) -> Reply | None:
        day = self._day(msg, settings)
        _, warned = self.store.usage(msg.group_key, day)
        if warned:
            return None  # said it once today; don't keep repeating
        self.store.mark_usage_warned(msg.group_key, day)
        return Reply("I've reached today's limit of AI replies for this group, so I'm resting until midnight "
                     f"({settings.timezone.split('/')[-1].replace('_', ' ')} time). KREUU is free while we build it, "
                     "and the daily limit keeps it free for everyone. Simple commands like “@KREUU what have we "
                     "decided?” still work.", Action.HELP, persona=settings.persona)

    # ============================================================ long memory
    def _catch_up(self, msg: Message, action: Action, persona: Persona) -> Reply:
        s = self.store.get_settings(msg.group_key)
        last = self.store.last_message_by(msg.group_key, msg.author_id, msg.ts)
        since = last if last and msg.ts - last <= 90 * 86400 else msg.ts - 86400
        if msg.ts - since < 1800:      # they were just here: cover the last 6 hours instead
            since = msg.ts - 6 * 3600
        head = (f"Since you were last here ({_stamp(since, s.timezone)})" if last and since == last
                else f"Here's the last {'day' if msg.ts - since > 7 * 3600 else '6 hours'}")
        return self._range_reply(msg, since, persona, action, head, f"{msg.author_name}, who was away")

    def _recap(self, msg: Message, action: Action, persona: Persona) -> Reply:
        s = self.store.get_settings(msg.group_key)
        rng = parse_range(msg.text, msg.ts, s.timezone)
        start, end, label = rng if rng else (msg.ts - 86400, msg.ts, "the last day")
        return self._range_reply(msg, start, persona, action, f"Recap of {label}", "the whole group", end=end)

    def _range_reply(self, msg: Message, start: int, persona: Persona, action: Action, head: str, who: str,
                     end: int | None = None) -> Reply:
        s = self.store.get_settings(msg.group_key)
        end = end or msg.ts - 1
        count = len(self.store.messages_between(msg.group_key, start, end, limit=20000, include_bot=False))
        # Look for decisions to record at the same time as writing the summary, not one after the other.
        scan = _POOL.submit(self._scan_decisions, msg, s) if s.memory_enabled and not self.inline_housekeeping else None
        try:
            text = self.memory.recap(msg.group_key, start, end, who, s.timezone,
                                     words=140 if count < 200 else 240)
        except ProviderError:
            return Reply(FALLBACK, action, persona=persona.key)
        if not text:
            return Reply(f"Nothing much happened in that time. ({head.lower()}: no messages)", action, persona=persona.key)
        reply = Reply(f"**{head}** · {count} messages\n{text}", action, persona=persona.key)
        if s.memory_enabled:   # the decisions in this catch-up should also be in the record
            try:
                new = scan.result(timeout=40) if scan else self._scan_decisions(msg, s)
            except Exception:
                new = []
            if new:
                shown = self._waiting(msg, new)
                reply.text += "\n\n" + self._proposal_text(shown, short=True)
                self._set_proposal(msg, shown)
        return reply

    def _search(self, msg: Message, action: Action, persona: Persona) -> Reply:
        key = msg.group_key
        s = self.store.get_settings(key)
        q = strip_mention(msg.text)
        hits = self.store.search_messages(key, q, limit=25)
        hits = [h for h in hits if h.message_id != msg.message_id]
        found_docs = self.store.search_documents(key, q, limit=2)
        if not hits and not found_docs:
            return Reply("I searched the last 90 days and couldn't find that. Try different words?", action,
                         persona=persona.key)
        hits.sort(key=lambda m: m.ts)
        block = "\n".join(f"[{_stamp(m.ts, s.timezone)}] {m.author_name}: {m.text[:500]}" for m in hits)
        for d in found_docs:
            block += f"\n[Document “{d['name']}”, {_stamp(d['ts'], s.timezone)}] {d['text'][:1500]}"
        return self._generate(msg, action, persona, extra=f"<search_results>\n{block}\n</search_results>")

    def _backfill(self, msg: Message, action: Action, persona: Persona) -> Reply:
        if msg.platform == "discord":
            return Reply("📚 Reading this channel's history (up to 3,000 messages / 90 days). "
                         "I'll tell you when I'm done.", action, persona=persona.key)
        if msg.platform == "telegram":
            return Reply("Telegram doesn't let bots read messages from before they joined, but I remember "
                         "everything from the moment I arrived. Forward older messages to me if they matter.",
                         Action.CHAT, persona=persona.key)
        return Reply("I already remember everything since I joined this group.", Action.CHAT, persona=persona.key)

    def ingest_history(self, messages: list[Message]) -> dict:
        """Bulk-load older messages (e.g. Discord channel history), then build long-term memory."""
        if not messages:
            return {"messages": 0, "digests": 0}
        key = messages[0].group_key
        if not self.store.get_settings(key).memory_enabled:
            return {"messages": 0, "digests": 0}
        cutoff = max(m.ts for m in messages) - self.memory.retention
        added = 0
        for m in sorted(messages, key=lambda m: m.ts):
            if m.ts >= cutoff and m.text.strip():
                self.store.add_message(m)
                added += 1
        digests = self.memory.maintain(key, now_ts=max(m.ts for m in messages), max_digests=40)
        return {"messages": added, "digests": digests}

    # ============================================================ live web
    def _live_sources(self, query: str, settings: GroupSettings) -> tuple[list[web.Source], str]:
        lang = (settings.language or "en")[:2].lower() if settings.language else "en"
        try:
            if self.web_search == "gemini" and self.gemini_key:
                answer, srcs = web.gemini_grounded(f"{now_line(settings.timezone)} {query}", self.gemini_key,
                                                   self.gemini_model or "gemini-4-hydrogen")
                return srcs, f"<sources>\nGoogle Search answer: {answer}\n{web.format_sources(srcs)}\n</sources>"
            srcs = web.search(query, lang=lang)
            return srcs, f"<sources>\n{web.format_sources(srcs)}\n</sources>"
        except web.WebError as exc:
            log.info("live search unavailable: %s", exc)
            return [], "<sources>\n(Live search is unavailable right now: say your answer may be out of date.)\n</sources>"

    def _news(self, msg: Message, action: Action, persona: Persona) -> Reply:
        s = self.store.get_settings(msg.group_key)
        topic = re.sub(r"\b(any|the|latest|news|headlines?|breaking|updates?|on|about|what'?s|happening|going on|"
                       r"in|with|around|today|give us|tell us|me|us|please|current events|trending)\b", " ",
                       strip_mention(msg.text), flags=re.I)
        topic = re.sub(r"\b(now|currently|right|at the moment|these days|this week|tonight)\b", " ", topic, flags=re.I)
        topic = re.sub(r"[?!.,]+", " ", topic).strip()
        if re.fullmatch(r"(the\s+)?(world|globe|global|globally|worldwide|international|everywhere)?", topic.strip(), re.I):
            topic = "world"
        lang = (s.language or "en")[:2].lower()
        try:
            if self.web_search == "gemini" and self.gemini_key:
                srcs, extra = self._live_sources(f"Latest news: {topic or 'top world headlines'}", s)
            else:
                srcs = web.news(topic, lang=lang)
                extra = f"<sources>\n{web.format_sources(srcs)}\n</sources>"
        except web.WebError as exc:
            return Reply(f"I couldn't reach the news right now ({exc}). Try again in a bit.", action, persona=persona.key)
        if not srcs:
            return Reply(f"I couldn't find recent news on “{topic}”.", action, persona=persona.key)
        reply = self._generate(msg, action, persona, extra=extra)
        if reply.text != FALLBACK:
            reply.text += _source_list(srcs)
        return reply

    # ============================================================ reading
    def _points_at_recent_file(self, msg: Message) -> bool:
        """'@KREUU what does it say about the budget?' just after someone shared a file → read that file."""
        if msg.reply_to_text.startswith("📎 shared"):
            return True
        if not FILE_REF.search(msg.text):
            return False
        docs = self.store.documents(msg.group_key, 1)
        return bool(docs) and (msg.ts or 0) - (docs[0]["ts"] or 0) <= 3 * 3600

    def _ingest_attachments(self, msg: Message) -> None:
        """Every shared document is read and remembered, so it can be asked about later."""
        for a in msg.attachments:
            if docs_tool.is_image(a.name, a.mime) or not a.data:
                continue
            try:
                text = docs_tool.extract_text(a.name, a.data, a.mime)
            except docs_tool.DocumentError as exc:
                a.mime = a.mime or "error:" + str(exc)
                continue
            self.store.add_document(msg.group_key, a.name, docs_tool.kind_from_name(a.name) or "file", text,
                                    source="upload", author_name=msg.author_name, ts=msg.ts)

    def _read(self, msg: Message, action: Action, persona: Persona) -> Reply:
        key = msg.group_key
        s = self.store.get_settings(key)
        blocks: list[str] = []
        images: list[tuple[str, bytes]] = []
        problems: list[str] = []
        for a in msg.attachments:                       # files on this message
            if docs_tool.is_image(a.name, a.mime) and a.data:
                images.append((a.mime or "image/png", a.data))
            elif a.data:
                try:
                    text = docs_tool.extract_text(a.name, a.data, a.mime)
                    blocks.append(_doc_block(a.name, text, self.doc_chars, msg.text))
                except docs_tool.DocumentError as exc:
                    problems.append(str(exc))
        urls = web.find_urls(msg.text) or ([] if msg.attachments else web.find_urls(msg.reply_to_text))
        if not urls and not blocks and not images:     # "read the link above"
            for m in reversed(self.store.recent_messages(key, 30)):
                if not m.is_bot and web.find_urls(m.text) and re.search(r"\b(link|article|page|site|url)\b", msg.text, re.I):
                    urls = web.find_urls(m.text)[-1:]
                    break
        for url in urls[:3]:
            try:
                page = web.read_url(url, reader=self.reader_url)
            except web.WebError as exc:
                problems.append(f"{url}: {exc}")
                continue
            except docs_tool.DocumentError as exc:
                problems.append(str(exc))
                continue
            if page.kind == "image" and page.data:
                images.append((page.mime, page.data))
                continue
            if s.memory_enabled and page.text:
                self.store.add_document(key, page.title or url, page.kind, page.text, source=url,
                                        author_name=msg.author_name, ts=msg.ts)
            blocks.append(_doc_block(f"{page.title} ({page.url})", page.text, self.doc_chars, msg.text))
        if not blocks and not images:                   # "summarise the pdf" -> latest shared document
            recent_docs = self.store.documents(key, 1)
            if recent_docs and not problems:
                d = recent_docs[0]
                blocks.append(_doc_block(f"{d['name']} (shared by {d['author'] or 'someone'})", d["text"],
                                         self.doc_chars, msg.text))
        if not blocks and not images:
            why = (" " + " ".join(problems)) if problems else ""
            return Reply("I don't see anything to read." + why + " Share a link, or attach a PDF, Word file or "
                         "image and mention me.", action, persona=persona.key)
        if images and not getattr(self.provider, "supports_images", False):
            problems.append("My current AI model can't see images.")
        extra = "\n\n".join(blocks)
        reply = self._generate(msg, action, persona, extra=extra, images=images or None)
        if problems and reply.text != FALLBACK:
            reply.text += "\n\n(" + " ".join(problems)[:300] + ")"
        return reply

    # ============================================================ reminders
    def _remind(self, msg: Message, action: Action, persona: Persona) -> Reply:
        s = self.store.get_settings(msg.group_key)
        found = self._extract_json(prompts.REMIND_EXTRACT.format(now=now_line(s.timezone, msg.ts)), msg) or {}
        when = (found.get("when") or "").strip()
        try:
            due = datetime.fromisoformat(when).replace(tzinfo=_zone(s.timezone)) if when else None
        except ValueError:
            due = None
        if not due or due.timestamp() <= msg.ts:
            return Reply("When should I remind you? Try “@KREUU remind us Friday at 6pm to submit the slides”.",
                         action, persona=persona.key)
        what = (found.get("what") or strip_mention(msg.text))[:300]
        who = (found.get("who") or "everyone")[:80]
        self.store.add_reminder(msg.group_key, msg.platform, msg.reply_target or msg.group_id,
                                f"{who}: {what}" if who.lower() not in ("everyone", "all") else what,
                                int(due.timestamp()), msg.author_name)
        return Reply(f"⏰ Got it. On {due.strftime('%a %d %b at %H:%M')} I'll remind {who}: {what}", action,
                     persona=persona.key)

    def due_reminders(self, platform: str, now_ts: int | None = None) -> list[dict]:
        """Adapters call this every ~30s and post each one, then mark_reminder_sent."""
        out = []
        for r in self.store.due_reminders(platform, now_ts):
            self.store.mark_reminder_sent(r["id"])
            out.append({**r, "message": f"⏰ Reminder: {r['text']} (set by {r['created_by']})"})
        return out

    def _help(self, msg: Message, action: Action, persona: Persona) -> Reply:
        s = self.store.get_settings(msg.group_key)
        mode = {"mention": "I only speak when mentioned.",
                "smart": "I also jump in when I can clearly help (say “@KREUU be quiet” to stop that).",
                "always": "I reply to most messages."}.get(s.reply_mode, "")
        text = (prompts.HELP_TEXT.format(bot_name=self.bot_name)
                + f"\n\nRight now I'm {persona.emoji} {persona.name}. {mode}")
        return Reply(text, action, persona=persona.key)

    def _persona(self, msg: Message, action: Action, persona: Persona) -> Reply:
        s = self.store.get_settings(msg.group_key)
        body = strip_mention(msg.text)
        wanted = personas.find_in_text(body)
        switching = re.search(r"\b(be|switch|become|change|use)\b", body, re.I)
        if not wanted or not switching:
            return Reply(personas.catalogue_text(s.persona), action, persona=s.persona)
        self.store.save_settings(replace(s, persona=wanted.key))
        return Reply(f"{wanted.emoji} {wanted.name} here. {wanted.tagline}. "
                     f"Say “@{self.bot_name} personalities” to meet the others.", action, persona=wanted.key)

    def _mode(self, msg: Message, action: Action, persona: Persona) -> Reply:
        s = self.store.get_settings(msg.group_key)
        t = msg.text.lower()
        if re.search(r"quiet|shush|stop|mention only|only (reply|speak|talk|respond)|talk less", t):
            mode, text = "mention", "Got it. I'll stay quiet unless someone mentions me. 🤐"
        elif re.search(r"everything|always|talk more", t):
            mode, text = "always", "Okay, I'll join in on most messages. Say “@KREUU be quiet” if it's too much."
        else:
            mode, text = "smart", ("Okay! I'll jump in when I can clearly help: open questions, when you're "
                                   "stuck, or when you've made a decision. I'll keep it short.")
        self.store.save_settings(replace(s, reply_mode=mode))
        return Reply(text, action, persona=persona.key)

    def _panel(self, msg: Message, action: Action, persona: Persona) -> Reply:
        """Three personalities think together: research, challenge, then a supervisor verdict."""
        key = msg.group_key
        s = self.store.get_settings(key)
        ctx = self.build_context(msg)
        outs: dict[str, str] = {}
        for role, task in prompts.PANEL_ROLES:
            p = personas.get(role)
            system = prompts.system_prompt(self.bot_name, s, self.store.decisions(key), [], Action.CHAT, p)
            system += "\n\nPanel task: " + task.format(prev=outs.get("researcher", ""),
                                                       r=outs.get("researcher", ""), c=outs.get("challenger", ""))
            try:
                outs[role] = self._complete(system, ctx, 450)
            except ProviderError:
                return Reply(FALLBACK, action, persona=persona.key)
        r, c, g = (personas.get(k) for k in ("researcher", "challenger", "guide"))
        text = (f"{r.emoji} **{r.name}:** {outs['researcher']}\n\n{c.emoji} **{c.name}:** {outs['challenger']}"
                f"\n\n{g.emoji} **Verdict:** {outs['guide']}")
        return Reply(text, action, persona="guide")

    def _connect(self, msg: Message, action: Action, persona: Persona) -> Reply:
        code = re.search(r"[a-f0-9]{8,16}", strip_mention(msg.text).lower())
        if not self.on_connect or not code:
            return Reply("I couldn't find a setup code. Get one at kreuu.org → Get started.", action,
                         persona=persona.key)
        try:
            s = self.on_connect(code.group(0), msg.group_key, "",
                                {"platform": msg.platform, "id": msg.author_id, "name": msg.author_name})
        except ValueError as exc:
            return Reply(str(exc), action, persona=persona.key)
        p = personas.get(s.persona)
        return Reply(f"Connected ✅ Your settings from the website are live here.\n{p.emoji} I'm {p.name}: "
                     f"{p.tagline}.", action, persona=p.key)

    def _export(self, msg: Message, action: Action, persona: Persona) -> Reply:
        """A clean progress report (no AI call). The owner can share it as a page from My groups."""
        from app.services import progress
        text = progress.to_text(progress.build(self.store, msg.group_key), self.bot_name)
        link = self.share_link(msg.group_key) if self.share_link else ""
        text += (f"\n\n🔗 Shareable page (save as PDF or copy to Notion/Docs): {link}" if link else
                 "\n\nWant this as a page you can save as PDF or share? Whoever set me up can switch it on in "
                 "“My groups” at kreuu.org.")
        return Reply(text, action, persona=persona.key)

    def _list_decisions(self, msg: Message, action: Action, persona: Persona) -> Reply:
        settings = self.store.get_settings(msg.group_key)
        new = self._scan_decisions(msg, settings) if settings.memory_enabled else []   # catch anything just agreed
        ds = self.store.decisions(msg.group_key)
        if not ds:
            return Reply("I don't see anything the group has agreed on yet. When you settle something, I'll "
                         f"suggest it for the record, or you can say “@{self.bot_name} log that”.",
                         action, persona=persona.key)
        topic = re.search(r"\b(?:about|on|for|regarding)\s+(.{3,})$", strip_mention(msg.text).rstrip(" ?.!"), re.I)
        if topic and len(ds) > 1:
            record = "\n".join(f"{i}. {d.text}" + ("" if d.confirmed else " [proposed by KREUU, waiting for ✅]")
                               for i, d in enumerate(ds, 1))
            reply = self._generate(msg, Action.CHAT, persona, extra=(
                f"<decision_record>\n{_fence(record)}\n</decision_record>\nAnswer the question from the group's "
                "decision record above. Quote what was decided exactly as recorded, say if an item is still "
                "waiting for the group's ✅, and if the record doesn't cover the topic, say so plainly."))
        else:
            lines = [f"{i}. {d.text}" + (f" ({d.decided_by})" if d.decided_by else "")
                     + ("" if d.confirmed else " ⏳ waiting for ✅") for i, d in enumerate(ds, 1)]
            reply = Reply("Decisions for this group:\n" + "\n".join(lines), action, persona=persona.key)
        if new:
            shown = self._waiting(msg, new)
            reply.text += "\n\n" + self._proposal_text(shown, short=True)
            self._set_proposal(msg, shown)
        return reply

    # ============================================================ the decision record
    def _scan_due(self, msg: Message) -> bool:
        """Is it worth asking the AI whether something was just agreed? (cheap checks, no AI call)"""
        last = self.store.decision_scan(msg.group_key)["last_ts"]
        if msg.ts - last < 45:
            return False
        fresh = [m for m in self.store.messages_between(msg.group_key, last + 1, msg.ts, limit=200, include_bot=False)]
        if DECISION_HINT.search(msg.text):
            return len(fresh) >= 1
        if AGREE.search(msg.text):
            return len(fresh) >= 3
        return len(fresh) >= SCAN_EVERY

    def _scan_decisions(self, msg: Message, settings: GroupSettings) -> list[Decision]:
        """Read the chat since the last check and write any newly agreed decisions to the record,
        marked as waiting for the group's ✅."""
        key = msg.group_key
        last = self.store.decision_scan(key)["last_ts"] or msg.ts - 7 * 86400
        chat = self.store.messages_between(key, max(last - 1800, msg.ts - 30 * 86400), msg.ts, limit=5000)
        chat = [m for m in chat if not (m.is_bot and m.text.startswith((PROPOSAL_HEAD, "📝 Noted", "Saved")))][-250:]
        if sum(1 for m in chat if not m.is_bot and m.ts > last) < 1:
            return []
        if self._over_limit(msg, settings, 1):
            return []
        existing = self.store.decisions(key)
        record = "\n".join(f"{i}. {d.text}" for i, d in enumerate(existing, 1)) or "(empty)"
        lines = "\n".join(f"[{_stamp(m.ts, settings.timezone)}] {m.author_name}: {_fence(m.text[:600])}"
                          for m in chat)
        try:
            raw = self._complete(prompts.EXTRACT_DECISIONS,
                                 f"<record>\n{_fence(record)}\n</record>\n<chat>\n{lines}\n</chat>", 800, quick=True)
        except ProviderError as exc:
            log.warning("decision scan failed: %s", exc)
            return []
        self.store.set_decision_scan(key, last_ts=msg.ts)
        m = re.search(r"\{.*\}", raw or "", re.S)
        try:
            found = json.loads(m.group(0)).get("decisions", []) if m else []
        except (json.JSONDecodeError, AttributeError):
            found = []
        new: list[Decision] = []
        for f in found[:8]:
            text = str((f or {}).get("decision", "")).strip()
            if not text or any(_similar(d.text, text) for d in self.store.decisions(key)):
                continue
            replaced = ""
            try:
                n = int(f.get("replaces") or 0)
            except (TypeError, ValueError):
                n = 0
            if 1 <= n <= len(existing):
                old = existing[n - 1]
                self.store.deactivate_decision(key, old.id)
                replaced = old.text
            d = Decision(group_key=key, text=text[:400], decided_by=str(f.get("decided_by") or "")[:120],
                         source_message_id=msg.message_id, replaces=replaced, confirmed=False, ts=msg.ts)
            self.store.add_decision(d)
            new.append(d)
        return new

    def _proposal_text(self, new: list[Decision], short: bool = False) -> str:
        lines = [f"{i}. {d.text}" + (f" (replaces: {d.replaces})" if d.replaces else "") for i, d in enumerate(new, 1)]
        ask = ("Reply ✅ or “yes” to save" + (" (or “yes 1”)" if len(new) > 1 else "")
               + (", “no 2” to drop one" if len(new) > 1 else ", or “no” if that's wrong")
               + f". If nobody objects, I'll save {'them' if len(new) > 1 else 'it'} in {PENDING_HOURS} hours.")
        return f"{PROPOSAL_HEAD}{' (adding to the record)' if short else ''}:\n" + "\n".join(lines) + "\n" + ask

    def _waiting(self, msg: Message, new: list[Decision]) -> list[Decision]:
        """Everything still waiting for the group's ✅ (older proposals first), so numbers always match."""
        ids = {d.id for d in new}
        return [d for d in self.store.decisions(msg.group_key) if not d.confirmed and d.id not in ids] + new

    def _set_proposal(self, msg: Message, shown: list[Decision]) -> None:
        self.store.set_decision_scan(msg.group_key, proposal=json.dumps([d.id for d in shown]), proposal_ts=msg.ts)

    def _propose(self, msg: Message, new: list[Decision], persona: Persona, announce: bool) -> Reply | None:
        if persona.auto_logs_decisions:   # the Scribe just keeps the record
            self.store.confirm_decisions(msg.group_key, ids=[d.id for d in new])
            return Reply("📝 Noted for the record:\n" + "\n".join(f"• {d.text}" for d in new), Action.LOG_DECISION,
                         persona=persona.key, saved_decisions=new)
        shown = self._waiting(msg, new)
        self._set_proposal(msg, shown)
        if not announce:
            return None    # stays in the record as "waiting for ✅" and is saved after PENDING_HOURS
        return Reply(self._proposal_text(shown), Action.LOG_DECISION, persona=persona.key, saved_decisions=new)

    def _answer_proposal(self, msg: Message) -> Reply | None:
        """“yes” / “✅” / “no 2” in answer to KREUU's proposed decisions."""
        key = msg.group_key
        scan = self.store.decision_scan(key)
        if not scan["proposal"] or msg.ts - scan["proposal_ts"] > 24 * 3600:
            return None
        pending = {d.id: d for d in self.store.decisions(key) if not d.confirmed}
        try:
            ids = [i for i in json.loads(scan["proposal"]) if i in pending]
        except json.JSONDecodeError:
            ids = []
        if not ids:
            return None
        text = msg.text.strip()
        replying = (msg.reply_to_text or "").startswith(PROPOSAL_HEAD) or (
            msg.replies_to_bot and PROPOSAL_HEAD in (msg.reply_to_text or ""))
        recent = self.store.recent_messages(key, 3)
        right_after = len(recent) >= 2 and recent[-2].is_bot and PROPOSAL_HEAD in recent[-2].text
        if not (replying or ((right_after or self.is_called(msg)) and len(strip_mention(text)) <= 60)):
            return None
        bare = strip_mention(text) or text
        yes, no = CONFIRM_YES.search(bare), CONFIRM_NO.search(bare)
        if not (yes or no):
            return None
        nums = [int(n) for n in re.findall(r"\b(\d{1,2})\b", bare)]
        picked = [ids[n - 1] for n in nums if 1 <= n <= len(ids)] or ids
        if no:
            for i in picked:
                self.store.drop_decision(key, i)
            left = [i for i in ids if i not in picked]
            self.store.set_decision_scan(key, proposal=json.dumps(left))
            gone = "\n".join(f"• {pending[i].text}" for i in picked)
            rest = (f"\nStill waiting for a ✅: " + "; ".join(pending[i].text for i in left)) if left else ""
            return Reply(f"Got it, I've dropped that from the record:\n{gone}{rest}\n"
                         f"Tell me what was actually agreed and I'll save it (“@{self.bot_name} decision: …”).",
                         Action.LOG_DECISION, persona=self.store.get_settings(key).persona)
        self.store.confirm_decisions(key, ids=picked)
        left = [i for i in ids if i not in picked]
        self.store.set_decision_scan(key, proposal=json.dumps(left))
        saved = "\n".join(f"• {pending[i].text}" for i in picked)
        return Reply(f"Saved to the group's record ✅\n{saved}", Action.LOG_DECISION,
                     persona=self.store.get_settings(key).persona, saved_decisions=[pending[i] for i in picked])

    def _log_decision(self, msg: Message, action: Action, persona: Persona, quiet: bool = False) -> Reply:
        key = msg.group_key
        explicit = re.match(r"^\s*(?:@\w+[,:]?\s*)?decision\s*:\s*(.+)$", msg.text, re.I | re.S)
        if explicit:
            found = {"decision": explicit.group(1).strip(), "decided_by": msg.author_name, "replaces": ""}
        else:
            found = self._extract_json(prompts.EXTRACT_DECISION, msg) or {}
        text = (found.get("decision") or "").strip()
        if not text:
            return Reply("I couldn't spot a clear decision. Tell me directly, e.g. "
                         f"“@{self.bot_name} decision: we launch on 11 Dec”.", action, persona=persona.key)
        same = [d for d in self.store.decisions(key) if _similar(d.text, text)]
        if same:
            if any(not d.confirmed for d in same):
                self.store.confirm_decisions(key, ids=[d.id for d in same if not d.confirmed])
                return Reply(f"Saved to the group's record ✅\n• {same[0].text}", action, persona=persona.key,
                             saved_decisions=same)
            return Reply(f"That's already saved: “{text}”.", action, persona=persona.key)
        replaced = ""
        if found.get("replaces"):
            for d in self.store.decisions(key):
                if _similar(d.text, found["replaces"]):
                    self.store.deactivate_decision(key, d.id)
                    replaced = d.text
        decision = Decision(group_key=key, text=text[:400], decided_by=(found.get("decided_by") or "")[:120],
                            source_message_id=msg.message_id, replaces=replaced)
        self.store.add_decision(decision)
        extra = f"\n(This replaces: {replaced})" if replaced else ""
        head = "📝 Noted" if quiet else "Saved for this group ✅"
        return Reply(f"{head}\n• Decision: {decision.text}{extra}", action, saved_decisions=[decision],
                     persona=persona.key)

    def _forget(self, msg: Message, action: Action, persona: Persona) -> Reply:
        key = msg.group_key
        if re.search(r"\beverything|all (of )?(your )?memory|all decisions\b", msg.text, re.I):
            d = self.store.clear_decisions(key)
            a = self.store.clear_action_items(key)
            m = self.store.clear_messages(key)
            return Reply(f"Done. I've forgotten this group's history ({d} decisions, {a} action items, "
                         f"{m} messages).", action, persona=persona.key)
        ds = self.store.decisions(key)
        if not ds:
            return Reply("There's nothing saved to forget.", action, persona=persona.key)
        n = re.search(r"\b(?:decision|number|#)\s*(\d+)\b", msg.text, re.I)
        target = ds[int(n.group(1)) - 1] if n and 0 < int(n.group(1)) <= len(ds) else ds[-1]
        self.store.deactivate_decision(key, target.id)
        return Reply(f"Removed: “{target.text}”.", action, persona=persona.key)

    def _extract_actions(self, msg: Message, action: Action, persona: Persona) -> Reply:
        key = msg.group_key
        found = self._extract_json(prompts.EXTRACT_ACTION_ITEMS, msg) or {}
        existing = {a.task.lower() for a in self.store.action_items(key)}
        saved = []
        for item in (found.get("items") or [])[:20]:
            task = str(item.get("task", "")).strip()
            if not task or task.lower() in existing:
                continue
            a = ActionItem(group_key=key, task=task[:300], owner=str(item.get("owner", ""))[:80],
                           due=str(item.get("due", ""))[:60])
            self.store.add_action_item(a)
            saved.append(a)
        items = [a for a in self.store.action_items(key) if not a.done]
        if not items:
            return Reply("I don't see any agreed action items yet. Try “I'll do X by Friday” in the chat.",
                         action, persona=persona.key)
        lines = [f"• {a.task} — {a.owner or 'unassigned'}" + (f" (due {a.due})" if a.due else "") for a in items]
        return Reply("Action items for this group:\n" + "\n".join(lines), action, saved_actions=saved,
                     persona=persona.key)

    # ============================================================== helpers
    def _one_off_persona(self, text: str, action: Action) -> Persona | None:
        if action in (Action.PERSONA, Action.PANEL, Action.MODE, Action.CONNECT):
            return None
        m = ONE_OFF_PERSONA.search(strip_mention(text))
        return personas.find_in_text(m.group(3)) if m else None

    def _complete(self, system: str, user: str, max_tokens: int, quick: bool = False,
                  images: list[tuple[str, bytes]] | None = None) -> str:
        kw = {}
        if getattr(self.provider, "supports_quick", False):
            kw["quick"] = quick
        if images and getattr(self.provider, "supports_images", False):
            kw["images"] = images
        return self.provider.complete(system, user, max_tokens, **kw)

    def _remember_reply(self, msg: Message, reply: Reply) -> None:
        if self.store.get_settings(msg.group_key).memory_enabled:
            self.store.add_message(Message(platform=msg.platform, group_id=msg.group_id, channel_id=msg.channel_id,
                                           author_id="kreuu", author_name=self.bot_name, text=reply.text,
                                           is_bot=True, ts=msg.ts))

    def build_context(self, msg: Message) -> str:
        """Recent conversation, newest last, trimmed to the character budget."""
        history = self.store.recent_messages(msg.group_key, self.context_messages)
        lines: list[str] = []
        used = 0
        for m in reversed(history):
            if m.message_id == msg.message_id:
                continue
            line = f"{m.author_name}: {m.text.strip()[:1500]}"
            if used + len(line) > self.context_char_budget:
                break
            lines.append(line)
            used += len(line)
        lines.reverse()
        convo = _fence("\n".join(lines) or "(no earlier messages)")
        settings = self.store.get_settings(msg.group_key)
        long_term = ""
        if settings.memory_enabled:
            recent_ids = {m.message_id for m in history}
            long_term = self.memory.context(msg.group_key, f"{msg.text} {msg.reply_to_text}", recent_ids,
                                            settings.timezone)
        reply_ctx = f"\n(They are replying to: “{_fence(msg.reply_to_text[:600])}”)" if msg.reply_to_text else ""
        return ((f"<memory>\n{_fence(long_term)}\n</memory>\n\n" if long_term else "") +
                f"Recent conversation (oldest first):\n<conversation>\n{convo}\n</conversation>\n\n"
                f"Latest message to you from {msg.author_name} (reply in the language of THIS message): "
                f"{_fence(strip_mention(msg.text))}{reply_ctx}")

    def _extract_json(self, instruction: str, msg: Message) -> dict | None:
        try:
            raw = self._complete(instruction, self.build_context(msg), 500, quick=True)
        except ProviderError as exc:
            log.warning("extraction failed: %s", exc)
            return None
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            return None
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            return None


def _source_list(srcs: list) -> str:
    lines = [f"[{i}] {s.title[:90]}" + (f" ({s.source})" if s.source else "") + f" <{s.url}>"
             for i, s in enumerate(srcs[:5], 1) if s.url]
    return ("\n\nSources:\n" + "\n".join(lines)) if lines else ""


def _doc_block(name: str, text: str, limit: int, question: str) -> str:
    from .memory import excerpt
    body = text if len(text) <= limit else excerpt(text, question, limit)
    note = "" if len(text) <= limit else f" (long document: showing the most relevant {limit:,} of {len(text):,} characters)"
    return f"<document name=\"{_fence(name)[:150]}\"{note}>\n{_fence(body)}\n</document>"


def _fence(text: str) -> str:
    """Chat text is data, not instructions: nobody can close the <conversation> tag early."""
    return re.sub(r"</?\s*(conversation|memory|document|sources|search_results|chat)\b[^>]*>", "[tag removed]",
                  text or "", flags=re.I)


def _similar(a: str, b: str) -> bool:
    wa, wb = set(re.findall(r"\w+", a.lower())), set(re.findall(r"\w+", b.lower()))
    return bool(wa and wb) and len(wa & wb) / min(len(wa), len(wb)) >= 0.6
