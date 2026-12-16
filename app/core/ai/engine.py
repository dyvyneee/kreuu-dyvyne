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
import time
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
# Only a clear answer counts. "yes, but let's wait" is not a yes; "no worries" is not a no.
_NUMS = r"(?:\s+(?:all|both|\d{1,2}(?:\s*(?:,|and|&)\s*\d{1,2})*))?"
YES_ONLY = re.compile(r"^(?:✅|👍|yes|yeah|yep|yup|yes please|correct|confirm(?:ed)?|save(?: it| them| all| both)?|"
                      r"that'?s right|all good|agreed)" + _NUMS + r"\s*[.!]*$", re.I)
NO_ONLY = re.compile(r"^(?:❌|👎|no(?! (?:problem|worries|wahala|stress|way|cap|be|need)\b)|nope|nah|wrong|that'?s wrong|"
                     r"not (?:true|right|correct)|drop)" + _NUMS + r"(?:\s*[.!,;:-]+.{0,120}|\s*)$", re.I)
SCAN_BATCH = 200           # messages per decision check (a long backlog is read in several batches)
DAILY_SCANS = 60           # decision checks per group per day, separate from the group's reply allowance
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
        self._scan_locks: dict[str, threading.Lock] = {}
        self._locks_lock = threading.Lock()
        self._budget_lock = threading.Lock()
        self._wipes: dict[str, tuple[str, int]] = {}       # group -> (admin who asked, when): wipe awaiting confirm
        self._last_removed: dict[str, str] = {}           # group -> decision id, for "@KREUU undo"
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
            if msg.reply_target:
                self.store.set_decision_scan(msg.group_key, target=msg.reply_target)
            answer = self._answer_proposal(msg)       # read an objection BEFORE anything is saved by silence
            self.store.confirm_decisions(msg.group_key, older_than=msg.ts - PENDING_HOURS * 3600)
            if answer:
                self._remember_reply(msg, answer)
                return answer
        started = time.monotonic()
        called = self.is_called(msg)
        reply = self.respond(msg) if called else self.chime_in(msg, settings)
        if reply is not None and called:
            self.store.bump(f"reply_{msg.platform}", ms=int((time.monotonic() - started) * 1000))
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
        if re.search(r"\bconfirm wipe\b", msg.text, re.I):
            done = self._confirm_wipe(msg, personas.get(self.store.get_settings(msg.group_key).persona))
            if done:
                return done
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
            new, _ = self._scan_decisions(msg, settings)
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
        with self._budget_lock:     # check-and-count in one step, so two requests can't both squeeze in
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
        source = " ".join(m.text for m in self.store.messages_between(msg.group_key, start, end, limit=20000))
        text = _fix_units(text, source)
        reply = Reply(f"**{head}** · {count} messages\n{text}", action, persona=persona.key)
        if not s.memory_enabled:
            return reply
        # The record is the single source of truth for decisions: the catch-up shows the record, it doesn't
        # come up with its own list, so the two can never disagree.
        ok = True
        try:
            new, ok = scan.result(timeout=20) if scan else self._scan_decisions(msg, s)
        except Exception:
            log.exception("catch-up decision check failed")
            self.store.bump("scan_failed")
            new, ok = [], False
        in_range = [d for d in self.store.decisions(msg.group_key) if start <= d.ts <= msg.ts]
        if in_range:
            reply.text += "\n\n**Decisions in this period** (from the group's record)\n" + "\n".join(
                f"• {d.text}" + ("" if d.confirmed else " ⏳ waiting for ✅") for d in in_range)
        if not ok:
            reply.text += ("\n\n⚠️ I couldn't finish checking this stretch for new decisions, so the record may be "
                           "missing some. Ask me again in a minute.")
        if new:
            self._attach_proposal(msg, reply, new, short=True)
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
            s = self.on_connect(code.group(0), msg.group_key.split("#", 1)[0], "",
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
        new, ok = self._scan_decisions(msg, settings) if settings.memory_enabled else ([], True)
        ds = self.store.decisions(msg.group_key)
        if not ds:
            note = "" if ok else " (I couldn't finish checking the latest messages just now, so ask me again in a minute.)"
            return Reply("I don't see anything the group has agreed on yet. When you settle something, I'll "
                         f"suggest it for the record, or you can say “@{self.bot_name} log that”." + note,
                         action, persona=persona.key)
        topic = re.search(r"\b(?:about|on|for|regarding)\s+(.{3,})$", strip_mention(msg.text).rstrip(" ?.!"), re.I)
        if topic and len(ds) > 1 and not self._over_limit(msg, settings, 1):
            reply = self._generate(msg, Action.CHAT, persona, extra=(
                f"<decision_record>\n{_fence(self._record_lines(ds))}\n</decision_record>\nAnswer the question "
                "from the group's decision record above. Quote what was decided exactly as recorded, say if an item "
                "is still waiting for the group's ✅, and if the record doesn't cover the topic, say so plainly."))
        else:
            reply = Reply("Decisions for this group:\n" + self._record_lines(ds, who=True), action, persona=persona.key)
        if not ok:
            reply.text += "\n\n(I couldn't finish checking the latest messages for new decisions. Ask again in a minute.)"
        if new:
            self._attach_proposal(msg, reply, new, short=True)
        return reply

    @staticmethod
    def _record_lines(ds: list[Decision], who: bool = False) -> str:
        current = {d.id: i for i, d in enumerate(ds, 1)}
        out = []
        for i, d in enumerate(ds, 1):
            line = f"{i}. {d.text}" + (f" ({d.decided_by})" if who and d.decided_by else "")
            if not d.confirmed:
                line += " ⏳ waiting for ✅"
                if d.replaces_id in current:
                    line += f" (would replace {current[d.replaces_id]})"
            out.append(line)
        return "\n".join(out)

    # ============================================================ the decision record
    # Lifecycle: spotted in chat -> proposed (pending, the old version still in force) -> shown to the group ->
    # confirmed by a person, or by 6 hours of silence after it was shown -> in force. Rejected proposals are
    # deleted and leave the record exactly as it was. Every change keeps who and which messages.
    def _scan_due(self, msg: Message) -> bool:
        """Is it worth asking the AI whether something was just agreed? (cheap checks, no AI call)"""
        last = self.store.decision_scan(msg.group_key)["last_ts"]
        if msg.ts - last < 45:
            return False   # the background sweep picks up whatever this cooldown skips
        fresh = self.store.messages_between(msg.group_key, last + 1, msg.ts, limit=200, include_bot=False)
        if DECISION_HINT.search(msg.text):
            return len(fresh) >= 1
        if AGREE.search(msg.text):
            return len(fresh) >= 3
        return len(fresh) >= SCAN_EVERY

    def _scan_lock(self, key: str) -> threading.Lock:
        with self._locks_lock:
            return self._scan_locks.setdefault(key, threading.Lock())

    def _scan_decisions(self, msg: Message, settings: GroupSettings) -> tuple[list[Decision], bool]:
        """Read the chat since the last check and add newly agreed decisions as proposals.
        Returns (new proposals, ok). ok=False means the check didn't complete (AI error, bad answer, or the
        daily scan allowance is used up): the checkpoint stays put, so those messages are read again later."""
        key = msg.group_key
        new: list[Decision] = []
        with self._scan_lock(key):          # one scan per group at a time: no duplicates from overlapping scans
            for _ in range(3):              # a long backlog is read in batches, oldest first
                last = self.store.decision_scan(key)["last_ts"] or msg.ts - 7 * 86400
                fresh = self.store.messages_between(key, last + 1, msg.ts, limit=5000, include_bot=False)
                if not fresh:
                    return new, True
                if self._scan_allowance_used(msg, settings):
                    self.store.bump("scan_skipped")
                    return new, False
                batch = fresh[:SCAN_BATCH]
                upto = batch[-1].ts
                found = self._extract_decisions(key, settings, batch[0].ts, upto)
                if found is None:
                    return new, False
                new += self._add_proposals(key, found, msg.ts)
                self.store.set_decision_scan(key, last_ts=upto)   # only after a clean, complete result
                self.store.bump("scan_ok")
                if len(fresh) <= SCAN_BATCH:
                    return new, True
            return new, True

    def _scan_allowance_used(self, msg: Message, settings: GroupSettings) -> bool:
        """Decision checks have their own daily allowance, so they never eat the group's 80 replies."""
        day = self._day(msg, settings)
        with self._budget_lock:
            used, _ = self.store.usage(msg.group_key + "|scans", day)
            if used >= DAILY_SCANS:
                return True
            self.store.add_usage(msg.group_key + "|scans", day, 1)
        return False

    def _extract_decisions(self, key: str, settings: GroupSettings, start: int, upto: int) -> list[dict] | None:
        chat = [m for m in self.store.messages_between(key, start - 1800, upto, limit=5000)
                if not (m.is_bot and m.text.startswith((PROPOSAL_HEAD, "📝 Noted", "Saved to the group")))]
        chat = chat[-(SCAN_BATCH + 60):]
        numbered: dict[int, Message] = {}        # line number -> message, for the evidence check
        lines = []
        for n, m in enumerate(chat, 1):
            numbered[n] = m
            lines.append(f"#{n} [{_stamp(m.ts, settings.timezone)}] {m.author_name}: {_fence(m.text[:1500])}")
        existing = self.store.decisions(key)
        record = "\n".join(f"{i}. {d.text}" + ("" if d.confirmed else " (proposed, not yet confirmed)")
                           for i, d in enumerate(existing, 1)) or "(empty)"
        try:
            raw = self._complete(prompts.EXTRACT_DECISIONS,
                                 f"<record>\n{_fence(record)}\n</record>\n<chat>\n" + "\n".join(lines) + "\n</chat>",
                                 900, quick=True)
        except ProviderError as exc:
            log.warning("decision scan failed: %s", exc)
            self.store.bump("scan_failed")
            return None
        m = re.search(r"\{.*\}", raw or "", re.S)
        try:
            data = json.loads(m.group(0)) if m else None
        except json.JSONDecodeError:
            data = None
        if not isinstance(data, dict) or not isinstance(data.get("decisions"), list):
            log.warning("decision scan: unreadable answer, will retry these messages")
            self.store.bump("scan_malformed")
            return None
        source = " ".join(x.text for x in chat)
        out = []
        for f in data["decisions"][:15]:
            if not isinstance(f, dict):
                continue
            text = str(f.get("decision") or "").strip()[:400]
            try:
                ev = [numbered[int(n)] for n in (f.get("evidence") or []) if int(n) in numbered]
            except (TypeError, ValueError):
                ev = []
            ev = [e for e in ev if not e.is_bot]
            people = list(dict.fromkeys(e.author_name for e in ev))
            if not text or not ev:
                self.store.bump("candidate_no_evidence")
                continue
            if len(people) < 2 and not any(DECISION_HINT.search(e.text) for e in ev):
                self.store.bump("candidate_one_person")    # nobody else accepted it
                continue
            if not _numbers_from(text, source):
                self.store.bump("candidate_bad_number")    # a number, amount or currency nobody typed
                log.info("dropped a decision with a number not in the chat: %s", text[:80])
                continue
            try:
                n = int(f.get("replaces") or 0)
            except (TypeError, ValueError):
                n = 0
            out.append({"text": text, "people": people, "evidence": [e.message_id for e in ev],
                        "replaces": existing[n - 1] if 1 <= n <= len(existing) and existing[n - 1].confirmed else None})
        return out

    def _add_proposals(self, key: str, found: list[dict], ts: int) -> list[Decision]:
        new = []
        for f in found:
            if any(_same_decision(d.text, f["text"]) for d in self.store.decisions(key)):
                continue
            old = f["replaces"]
            d = Decision(group_key=key, text=f["text"], decided_by=", ".join(f["people"])[:120],
                         source_message_id=f["evidence"][-1], evidence=",".join(f["evidence"])[:500],
                         replaces=old.text if old else "", replaces_id=old.id if old else "",
                         confirmed=False, ts=ts)
            self.store.add_decision(d)     # the old version stays in force until this one is confirmed
            new.append(d)
        return new

    def _proposal_text(self, shown: list[Decision], short: bool = False) -> str:
        lines = [f"{i}. {d.text}" + (f" (replaces: {d.replaces})" if d.replaces else "")
                 for i, d in enumerate(shown, 1)]
        many = len(shown) > 1
        ask = ("Reply ✅ or “yes” to save " + ("all of them, “yes 1” for one, or “no 2” to drop one"
                                                   if many else "it, or “no” if that's wrong")
               + f". If nobody objects within {PENDING_HOURS} hours, I'll save {'them' if many else 'it'}.")
        return f"{PROPOSAL_HEAD}{' (adding to the record)' if short else ''}:\n" + "\n".join(lines) + "\n" + ask

    def _waiting(self, msg: Message, new: list[Decision]) -> list[Decision]:
        """Everything still waiting for the group's ✅ (older proposals first), so numbers always match."""
        ids = {d.id for d in new}
        return [d for d in self.store.decisions(msg.group_key) if not d.confirmed and d.id not in ids] + new

    def _attach_proposal(self, msg: Message, reply: Reply, new: list[Decision], short: bool = False) -> None:
        shown = self._waiting(msg, new)
        reply.text += "\n\n" + self._proposal_text(shown, short=short)
        reply.proposal_ids = [d.id for d in shown]
        self.store.set_decision_scan(msg.group_key, proposal=json.dumps(reply.proposal_ids), proposal_ts=msg.ts,
                                     target=msg.reply_target or "")

    def _propose(self, msg: Message, new: list[Decision], persona: Persona, announce: bool) -> Reply | None:
        if persona.auto_logs_decisions:   # the Scribe keeps the record without asking
            self.store.confirm_decisions(msg.group_key, ids=[d.id for d in new], by="the Scribe")
            return Reply("📝 Noted for the record:\n" + "\n".join(f"• {d.text}" for d in new), Action.LOG_DECISION,
                         persona=persona.key, saved_decisions=new)
        if not announce:
            return None    # stays "waiting for ✅"; it's only saved by silence once the group has been shown it
        reply = Reply("", Action.LOG_DECISION, persona=persona.key, saved_decisions=new)
        self._attach_proposal(msg, reply, new)
        reply.text = reply.text.lstrip()
        return reply

    def delivered(self, group_key: str, reply: Reply | None, ts: int | None = None) -> None:
        """Adapters call this once a reply has really been posted. The 6-hour clock for any proposal in it
        starts here, so a proposal that never reached the group can never be saved by 'silence'."""
        if reply is not None and reply.proposal_ids:
            self.store.mark_shown(group_key, reply.proposal_ids, ts or int(time.time()))
            self.store.bump("proposal_shown", len(reply.proposal_ids))

    def _proposal_in(self, text: str, key: str) -> list[Decision]:
        """The decisions listed in a proposal message, in its own numbering (for replies to older proposals)."""
        by_text = {d.text: d for d in self.store.decisions(key, include_inactive=True)
                   if not d.confirmed or d.confirmed_by == "silence"}
        out = []
        text = (text or "").split(PROPOSAL_HEAD, 1)[-1]      # only the proposal's own list, not anything above it
        for line in text.splitlines():
            m = re.match(r"^\s*(\d{1,2})\.\s+(.+?)(?:\s+\(replaces: .*\))?\s*$", line)
            if m:
                out.append(by_text.get(m.group(2).strip()))
        return out

    def _answer_proposal(self, msg: Message) -> Reply | None:
        """A clear “yes” / “✅” / “yes 2” / “no 1” in answer to KREUU's proposed decisions. Anything less clear
        ("yes, but let's wait") is left alone and read as normal chat."""
        key = msg.group_key
        bare = (strip_mention(msg.text) or msg.text).strip()
        yes, no = YES_ONLY.match(bare), NO_ONLY.match(bare)
        if not (yes or no):
            return None
        replying = PROPOSAL_HEAD in (msg.reply_to_text or "")
        if replying:
            listed = self._proposal_in(msg.reply_to_text, key)     # bound to THAT message's list and numbers
        else:
            scan = self.store.decision_scan(key)
            if not scan["proposal"] or msg.ts - scan["proposal_ts"] > 24 * 3600:
                return None
            recent = self.store.recent_messages(key, 3)
            right_after = len(recent) >= 2 and recent[-2].is_bot and PROPOSAL_HEAD in recent[-2].text
            if not (right_after or self.is_called(msg)):
                return None
            try:
                listed = [self.store.decision(key, i) for i in json.loads(scan["proposal"])]
            except json.JSONDecodeError:
                return None
        if not any(listed):
            return None
        nums = [int(n) for n in re.findall(r"\b(\d{1,2})\b", (yes or no).group(0))]
        bad = [n for n in nums if not 1 <= n <= len(listed) or listed[n - 1] is None]
        if bad:
            return Reply(f"There's no item {bad[0]} in that list (it has {len(listed)}). Nothing was changed.",
                         Action.LOG_DECISION, persona=self.store.get_settings(key).persona)
        picked = [listed[n - 1] for n in nums] if nums else [d for d in listed if d]
        persona = self.store.get_settings(key).persona
        if no:
            dropped = []
            for d in picked:
                if not d.confirmed and self.store.drop_decision(key, d.id):
                    dropped.append(d)
                elif d.confirmed_by == "silence" and self.store.undo_silent_confirm(key, d.id):
                    dropped.append(d)
            if not dropped:
                return None
            self.store.bump("proposal_rejected", len(dropped))
            kept = [d for d in dropped if d.replaces]
            note = ("\nThe earlier decision stays as it was: " + "; ".join(d.replaces for d in kept)) if kept else ""
            return Reply("Got it, that's not in the record:\n" + "\n".join(f"• {d.text}" for d in dropped) + note +
                         f"\nTell me what was actually agreed and I'll save it (“@{self.bot_name} decision: …”).",
                         Action.LOG_DECISION, persona=persona)
        saved = self.store.confirm_decisions(key, ids=[d.id for d in picked if not d.confirmed], by=msg.author_name)
        if not saved:
            return None
        self.store.bump("proposal_confirmed", len(saved))
        return Reply(f"Saved to the group's record ✅ (confirmed by {msg.author_name})\n"
                     + "\n".join(f"• {d.text}" + (f" (replaces: {d.replaces})" if d.replaces else "") for d in saved),
                     Action.LOG_DECISION, persona=persona, saved_decisions=saved)

    def react_to_proposal(self, group_key: str, author: str, proposal_text: str, yes: bool) -> Reply | None:
        """A ✅ / ❌ reaction on a proposal message (Discord)."""
        msg = Message(platform=group_key.split(":", 1)[0], group_id="", author_id="", author_name=author,
                      text="✅" if yes else "no", reply_to_text=proposal_text, replies_to_bot=True)
        msg_key = group_key
        listed = self._proposal_in(proposal_text, msg_key)
        if not any(listed):
            return None
        if yes:
            saved = self.store.confirm_decisions(msg_key, ids=[d.id for d in listed if d and not d.confirmed],
                                                 by=author)
            if not saved:
                return None
            self.store.bump("proposal_confirmed", len(saved))
            return Reply(f"Saved to the group's record ✅ (confirmed by {author})\n"
                         + "\n".join(f"• {d.text}" for d in saved), Action.LOG_DECISION,
                         persona=self.store.get_settings(msg_key).persona, saved_decisions=saved)
        dropped = [d for d in listed if d and (self.store.drop_decision(msg_key, d.id)
                                               or self.store.undo_silent_confirm(msg_key, d.id))]
        if not dropped:
            return None
        return Reply("Got it, that's not in the record:\n" + "\n".join(f"• {d.text}" for d in dropped),
                     Action.LOG_DECISION, persona=self.store.get_settings(msg_key).persona)

    def message_edited(self, group_key: str, message_id: str, text: str | None) -> None:
        """Someone edited (text) or deleted (None) a message. Memory follows, and any proposal that rested on
        it is withdrawn and the chat re-read, so KREUU never keeps an interpretation the author took back."""
        ts = (self.store.update_message_text(group_key, message_id, text) if text is not None
              else self.store.delete_message(group_key, message_id))
        if not ts:
            return
        touched = [d for d in self.store.decisions(group_key)
                   if not d.confirmed and message_id in d.evidence.split(",")]
        for d in touched:
            self.store.drop_decision(group_key, d.id)
        if touched:
            last = self.store.decision_scan(group_key)["last_ts"]
            self.store.set_decision_scan(group_key, last_ts=min(last, ts - 1))
            self.store.bump("proposal_withdrawn_after_edit", len(touched))

    def sweep_decisions(self, platform: str, now_ts: int | None = None) -> list[dict]:
        """Background check (every ~30s from the adapters): groups that went quiet with unchecked chat get
        scanned, so a short burst of agreement inside the cooldown is never missed."""
        now_ts = now_ts or int(time.time())
        out = []
        for key in self.store.groups_waiting_for_scan(now_ts - 120):
            if not key.startswith(platform + ":"):
                continue
            target = self.store.decision_scan(key)["target"]
            settings = self.store.get_settings(key)
            if not settings.memory_enabled:
                continue
            msg = Message(platform=platform, group_id=key.split(":", 1)[1], author_id="", author_name="",
                          text="", ts=now_ts, reply_target=target)
            try:
                new, _ = self._scan_decisions(msg, settings)
            except Exception:
                log.exception("decision sweep failed for %s", key)
                continue
            if not new or not target:
                continue
            persona = personas.get(settings.persona)
            reply = self._propose(msg, new, persona, announce=settings.suggest_decisions
                                  or settings.reply_mode != "mention" or persona.auto_logs_decisions)
            if reply:
                reply.unprompted = True
                self._remember_reply(msg, reply)
                out.append({"group_key": key, "target": target, "reply": reply})
        return out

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
        same = [d for d in self.store.decisions(key) if _same_decision(d.text, text)]
        if same:
            if any(not d.confirmed for d in same):
                self.store.confirm_decisions(key, ids=[d.id for d in same if not d.confirmed], by=msg.author_name)
                return Reply(f"Saved to the group's record ✅\n• {same[0].text}", action, persona=persona.key,
                             saved_decisions=same)
            return Reply(f"That's already saved: “{text}”.", action, persona=persona.key)
        replaced, replaced_id = "", ""
        if found.get("replaces"):   # a person asked for this change explicitly, so it takes effect now
            for d in self.store.decisions(key):
                if d.confirmed and _similar(d.text, found["replaces"]):
                    self.store.deactivate_decision(key, d.id)
                    replaced, replaced_id = d.text, d.id
        decision = Decision(group_key=key, text=text[:400], decided_by=(found.get("decided_by") or "")[:120],
                            source_message_id=msg.message_id, replaces=replaced, replaces_id=replaced_id,
                            confirmed_by=msg.author_name, evidence=msg.message_id)
        self.store.add_decision(decision)
        extra = f"\n(This replaces: {replaced})" if replaced else ""
        head = "📝 Noted" if quiet else "Saved for this group ✅"
        return Reply(f"{head}\n• Decision: {decision.text}{extra}", action, saved_decisions=[decision],
                     persona=persona.key)

    def _forget(self, msg: Message, action: Action, persona: Persona) -> Reply:
        key = msg.group_key
        body = strip_mention(msg.text)
        if re.search(r"\b(undo|restore|bring (it |that )?back)\b", body, re.I):
            did = self._last_removed.pop(key, "")
            d = self.store.decision(key, did) if did else None
            if not d:
                return Reply("There's nothing recent to bring back.", action, persona=persona.key)
            self.store._exec("UPDATE decisions SET active=1 WHERE group_key=? AND id=?", (key, d.id))
            return Reply(f"Back in the record: “{d.text}”.", action, persona=persona.key)
        if re.search(r"\beverything|all (of )?(your )?memory|all decisions\b", body, re.I):
            return self._ask_to_wipe(msg, action, persona)
        ds = self.store.decisions(key)
        if not ds:
            return Reply("There's nothing saved to forget.", action, persona=persona.key)
        n = re.search(r"\b(?:decision|number|#)\s*(\d+)\b", body, re.I)
        if n and not 0 < int(n.group(1)) <= len(ds):
            return Reply(f"There's no decision {n.group(1)} (the record has {len(ds)}). Nothing was changed.",
                         action, persona=persona.key)
        target = ds[int(n.group(1)) - 1] if n else ds[-1]
        self.store.deactivate_decision(key, target.id)        # kept in the history, not deleted
        self._last_removed[key] = target.id
        log.info("decision removed in %s by %s: %s", key, msg.author_name, target.text[:80])
        return Reply(f"Removed from the record by {msg.author_name}: “{target.text}”.\n"
                     f"Say “@{self.bot_name} undo” to bring it back.", action, persona=persona.key)

    def _ask_to_wipe(self, msg: Message, action: Action, persona: Persona) -> Reply:
        """Wiping a group's memory affects everyone, so: admins only, typed confirmation, a copy of the record
        first, and a note of who did it."""
        key = msg.group_key
        if not msg.is_admin:
            return Reply("Only a server or group admin can wipe my memory for everyone. Ask an admin, or whoever "
                         "set me up can do it from “My groups” at kreuu.org.", action, persona=persona.key)
        n_dec, n_msg = len(self.store.decisions(key)), self.store.count_messages(key)
        self._wipes[key] = (msg.author_id, msg.ts)
        return Reply(f"⚠️ This permanently deletes everything I remember for this group: {n_msg} messages, "
                     f"{n_dec} decisions and every to-do and file. Nobody can undo it.\n"
                     f"To go ahead, reply “@{self.bot_name} confirm wipe” within 10 minutes.", action,
                     persona=persona.key)

    def _confirm_wipe(self, msg: Message, persona: Persona) -> Reply | None:
        key = msg.group_key
        asked = self._wipes.get(key)
        if not asked or not re.search(r"\bconfirm wipe\b", msg.text, re.I):
            return None
        if asked[0] != msg.author_id or msg.ts - asked[1] > 600 or not msg.is_admin:
            return Reply("That wipe request has expired or was made by someone else. An admin can ask again.",
                         Action.FORGET, persona=persona.key)
        self._wipes.pop(key, None)
        from app.services import progress
        record = progress.to_text(progress.build(self.store, key), self.bot_name)   # a last copy, in the chat
        d = self.store.clear_decisions(key)
        a = self.store.clear_action_items(key)
        m = self.store.clear_messages(key)
        log.warning("memory wiped in %s by %s (%s decisions, %s messages)", key, msg.author_name, d, m)
        self.store.bump("memory_wiped")
        return Reply(f"Done. {msg.author_name} wiped my memory for this group ({d} decisions, {a} to-dos, "
                     f"{m} messages). Here's the record as it was, in case you need it:\n\n{record}",
                     Action.FORGET, persona=persona.key)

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


_NUM = re.compile(r"(\d+(?:[.,:]\d+)*)")
_MONEY = re.compile(r"[$€£₦¥]|\b(?:usd|ngn|naira|dollars?|euros?|pounds?|k)\b", re.I)


def _fix_units(text: str, source: str) -> str:
    """Remove a currency symbol the model put in front of a number when nobody in the chat used it."""
    for sym in "$€£₦¥":
        if sym not in source:
            text = re.sub(re.escape(sym) + r"(?=\s?\d)", "", text)
    return text


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in _NUM.findall(text or "")}


def _same_decision(a: str, b: str) -> bool:
    """Same decision only if nearly every word matches AND every number matches: "budget 200" vs "budget 2000"
    and "venue is Hall A" vs "venue is Hall B" are different decisions, however similar the sentences."""
    stop = {"the", "a", "an", "we", "our", "is", "are", "will", "be", "to", "of", "and", "that", "it", "this"}
    wa = set(re.findall(r"\w+", a.lower())) - stop
    wb = set(re.findall(r"\w+", b.lower())) - stop
    if not (wa and wb) or _numbers(a) != _numbers(b):
        return False
    diff = wa ^ wb
    # identical apart from small words; or one longer word apart in a long sentence ("finalise"/"finalize")
    return not diff or (len(diff) <= 1 and all(len(w) > 3 for w in diff)
                        and len(wa & wb) / max(len(wa), len(wb)) >= 0.8)


def _numbers_from(text: str, source: str) -> bool:
    """Every number and money unit in `text` was actually typed in `source`."""
    src_nums = _numbers(source)
    if not _numbers(text) <= src_nums:
        return False
    for unit in {u.lower() for u in _MONEY.findall(text)}:
        if unit not in source.lower():
            return False
    return True


def _similar(a: str, b: str) -> bool:
    wa, wb = set(re.findall(r"\w+", a.lower())), set(re.findall(r"\w+", b.lower()))
    return bool(wa and wb) and len(wa & wb) / min(len(wa), len(wb)) >= 0.6
