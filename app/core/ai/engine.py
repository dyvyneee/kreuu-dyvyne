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
from .types import Action, ActionItem, Decision, GroupSettings, Message, Reply, norm_key

log = logging.getLogger("kreuu.engine")
_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="kreuu")

FALLBACK = ("I couldn't reach my AI model just now, so I can't answer properly. "
            "Please try again in a minute.")

DECISION_HINT = re.compile(
    r"^\s*(?:@\w+[,:]?\s*)?decision\s*:|\b(we('ve| have)? (decided|agreed)|let'?s go with|final answer|"
    r"it'?s settled|that'?s settled|we('ll| will) go with|i agree|agreed|confirmed|deal[.!]?$|change of plan|"
    r"instead\b|moving it to|move (it|the \w+) to)", re.I)
# Agreement in a normal group chat rarely says "we've decided". These are the everyday signs that
# something may have just been settled; they only trigger a check, the AI decides what (if anything) was agreed.
AGREE = re.compile(
    r"\b(ok(ay)?|deal|agreed?|settled|fine by me|works for me|sounds good|let'?s (do|go with)|go with|it is|"
    r"done|confirm(ed)?|sure|bet|yes|yeah|yep|perfect|cool|we('ll| will)|moving|moved|chang(e|ed|ing)|instead|"
    r"final(ly|ise|ize)?|lock(ed)? (it )?in|no wahala|oya)\b|👍|✅|💯|👌|🤝", re.I)
PROPOSAL_HEAD = "📝 Sounds like the group agreed on"
# Only a clear answer counts. "yes, but let's wait" is not a yes; "no worries" is not a no.
_NUMS = r"(?:\s+(?P<sel>all|both|\d{1,2}(?:\s*(?:,|and|&)\s*\d{1,2})*))?"
YES_ONLY = re.compile(r"^(?:✅|👍|yes|yeah|yep|yup|yes please|correct|confirm(?:ed)?|save(?: it| them| all| both)?|"
                      r"that'?s right|all good|agreed)" + _NUMS + r"\s*[.!]*$", re.I)
NO_ONLY = re.compile(r"^(?:❌|👎|no(?! (?:problem|worries|wahala|stress|way|cap|be|need)\b)|nope|nah|wrong|that'?s wrong|"
                     r"not (?:true|right|correct)|drop)" + _NUMS + r"(?:\s*[.!,;:-]+.{0,120}|\s*)$", re.I)
CONFIRM_WIPE = re.compile(r"^confirm wipe[.!]?$", re.I)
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
        self._pending_wipes: dict[str, str] = {}          # group -> admin: wipe runs once the record copy is posted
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
            answer = self._answer_proposal(msg)       # saving by silence happens only in the background sweep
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
                reply = self._propose(msg, new, persona, announce=self._may_ask(settings, persona))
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
                                     words=140 if count < 200 else 240,
                                     record=self._record_lines(self.store.decisions(msg.group_key)))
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
        record = self.store.decisions(msg.group_key)
        # The record is the only source of truth: the summary may not call anything confirmed that isn't.
        reply.text = soften_unrecorded(reply.text, [d for d in record if d.confirmed])
        in_range = [d for d in record if start <= (d.agreed_ts or d.ts) <= end]
        if in_range:
            reply.text += "\n\n**Decisions in this period** (from the group's record)\n" + "\n".join(
                f"• {d.text}" + ("" if d.confirmed else " ⏳ proposed, waiting for ✅") for d in in_range)
        if not ok:
            reply.text += ("\n\n⚠️ I couldn't finish checking this stretch for new decisions, so the record may be "
                           "missing some. Ask me again in a minute.")
        if any(not d.confirmed for d in record):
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
        if not msg.is_direct and not msg.is_admin:
            return Reply("Only a server or group admin can link this group to a KREUU setup.", action,
                         persona=persona.key)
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
        confirmed = [d for d in ds if d.confirmed]
        note = "" if ok else ("\n\n(I couldn't finish checking the latest messages for new decisions, so the record "
                              "may be missing something. Ask again in a minute.)")
        if not ds:
            return Reply("Nothing is in the group's decision record yet. When you settle something, I'll "
                         f"suggest it for the record, or say “@{self.bot_name} decision: …”." + note,
                         action, persona=persona.key)
        topic = re.search(r"\b(?:about|on|for|regarding)\s+(.{3,})$", strip_mention(msg.text).rstrip(" ?.!"), re.I)
        if topic and len(ds) > 1 and not self._over_limit(msg, settings, 1):
            reply = self._generate(msg, Action.CHAT, persona, extra=(
                f"<decision_record>\n{_fence(self._record_lines(ds))}\n</decision_record>\nAnswer the question "
                "ONLY from the group's decision record above. Quote what was decided exactly as recorded. An item "
                "marked ‘waiting for ✅’ is NOT decided: call it proposed. If the record doesn't cover the topic, "
                "say so plainly. Never call anything decided, agreed or confirmed that isn't confirmed in the record."))
            reply.text = soften_unrecorded(reply.text, confirmed)
        elif not confirmed:
            reply = Reply("Nothing is confirmed in the group's record yet. Proposed, waiting for the group's ✅:\n"
                          + self._record_lines(ds, who=True), action, persona=persona.key)
        else:
            reply = Reply("The group's decision record:\n" + self._record_lines(ds, who=True), action,
                          persona=persona.key)
        reply.text += note
        if any(not d.confirmed for d in ds) and self._may_ask(settings, persona, called=True):
            self._attach_proposal(msg, reply, new, short=True)
        return reply

    @staticmethod
    def _record_lines(ds: list[Decision], who: bool = False) -> str:
        current = {d.id: i for i, d in enumerate(ds, 1)}
        out = []
        for i, d in enumerate(ds, 1):
            line = f"{i}. {d.text}"
            if who and d.confirmed and d.confirmed_by:
                line += f" (confirmed by {d.confirmed_by})" if d.confirm_kind != "silence" else " (nobody objected)"
            if not d.confirmed:
                line += " ⏳ waiting for ✅"
                if d.replaces_id in current:
                    line += f" (would replace {current[d.replaces_id]})"
            out.append(line)
        return "\n".join(out)

    # ============================================================ the decision record
    # Lifecycle (all of it in the database, with a history row for every step):
    #   noticed in chat -> proposed (pending; anything it would replace stays in force) -> shown to the group
    #   -> confirmed by a person (✅, "yes", or a reply to that exact proposal message)
    #      or, ONLY when two different people agreed in the chat, by 6 hours of silence after it was shown
    #   -> in force. A "no" rejects it (kept in history). One person's statement always needs someone's ✅.
    def _scan_due(self, msg: Message) -> bool:
        """Is it worth asking the AI whether something was just agreed? (cheap checks, no AI call)"""
        scan = self.store.decision_scan(msg.group_key)
        if msg.ts - scan["last_ts"] < 45 and not DECISION_HINT.search(msg.text):
            return False   # the background sweep picks up whatever this cooldown skips
        fresh = self.store.messages_after(msg.group_key, scan["last_ts"], scan["last_seq"], msg.ts, limit=SCAN_EVERY)
        if DECISION_HINT.search(msg.text):
            return len(fresh) >= 1
        if AGREE.search(msg.text):
            return len(fresh) >= 3
        return len(fresh) >= SCAN_EVERY

    def _scan_lock(self, key: str) -> threading.Lock:
        with self._locks_lock:
            return self._scan_locks.setdefault(key, threading.Lock())

    def _scan_decisions(self, msg: Message, settings: GroupSettings) -> tuple[list[Decision], bool]:
        """Read the chat since the (ts, seq) checkpoint and add newly agreed decisions as proposals.
        Returns (new proposals, ok). ok=False whenever the check did not cover every message (AI error, bad
        answer, allowance used up, or a backlog still left): the checkpoint only moves past what was read."""
        key = msg.group_key
        new: list[Decision] = []
        with self._scan_lock(key):          # one scan per group per process; the database blocks duplicates too
            for _ in range(3):              # a long backlog is read in batches, oldest first
                scan = self.store.decision_scan(key)
                after_ts = scan["last_ts"] or msg.ts - 7 * 86400
                fresh = self.store.messages_after(key, after_ts, scan["last_seq"], msg.ts, limit=SCAN_BATCH + 1)
                if not fresh:
                    return new, True
                if self._scan_allowance_used(msg, settings):
                    self.store.bump("scan_skipped")
                    return new, False
                batch = fresh[:SCAN_BATCH]
                found = self._extract_decisions(key, settings, [m for m, _ in batch])
                if found is None:
                    return new, False
                new += self._add_proposals(key, found)
                last_msg, last_seq = batch[-1]
                self.store.set_decision_scan(key, last_ts=last_msg.ts, last_seq=last_seq)   # only after success
                self.store.bump("scan_ok")
                if len(fresh) <= SCAN_BATCH:
                    return new, True
            return new, False             # more backlog than three batches: say so, the sweep continues it

    def _scan_allowance_used(self, msg: Message, settings: GroupSettings) -> bool:
        """Decision checks have their own daily allowance, so they never eat the group's replies.
        The check-and-count is one atomic database step, so two workers can't both take the last one."""
        return not self.store.take_usage(msg.group_key + "|scans", self._day(msg, settings), DAILY_SCANS)

    def _extract_decisions(self, key: str, settings: GroupSettings, batch: list[Message],
                           retry_note: str = "") -> list[dict] | None:
        if not batch:
            return []
        start = batch[0].ts
        before = [m for m in self.store.messages_between(key, start - 1800, start - 1, limit=60)][-40:]
        chat = [m for m in before + batch
                if not (m.is_bot and m.text.startswith((PROPOSAL_HEAD, "📝 Noted", "Saved to the group",
                                                        "Got it, that's not in the record")))]
        numbered: dict[int, Message] = {}        # line number -> message, for the evidence check
        lines = []
        for n, m in enumerate(chat, 1):
            numbered[n] = m
            lines.append(f"#{n} [{_stamp(m.ts, settings.timezone)}] {m.author_name}: {_fence(m.text[:1500])}")
        existing = self.store.decisions(key)
        record = "\n".join(f"{i}. {d.text}" + ("" if d.confirmed else " (proposed, waiting for the group's ✅)")
                           for i, d in enumerate(existing, 1)) or "(empty)"
        try:
            raw = self._complete(prompts.EXTRACT_DECISIONS + retry_note,
                                 f"<record>\n{_fence(record)}\n</record>\n<chat>\n" + "\n".join(lines) + "\n</chat>",
                                 1400, quick=True)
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
        out, bad_numbers = [], []
        for f in data["decisions"][:40]:
            if not isinstance(f, dict):
                continue
            text = str(f.get("decision") or "").strip()[:400]

            def pick(field_name: str) -> list[Message]:
                try:
                    return [numbered[int(n)] for n in (f.get(field_name) or []) if int(n) in numbered
                            and not numbered[int(n)].is_bot]
                except (TypeError, ValueError):
                    return []
            proposal, acceptance = pick("proposal"), pick("acceptance")
            if not proposal:                           # an older-style answer: [proposal, acceptance, ...]
                ev_lines = pick("evidence")
                first = (ev_lines[0].author_id or ev_lines[0].author_name) if ev_lines else ""
                proposal = [e for e in ev_lines if (e.author_id or e.author_name) == first]
                acceptance = [e for e in ev_lines if (e.author_id or e.author_name) != first]
            if not text or not proposal:
                self.store.bump("candidate_no_evidence")
                continue
            proposers = {e.author_id or e.author_name for e in proposal}
            # an acceptance only counts if a DIFFERENT person said it and it actually reads as agreement
            acceptance = [e for e in acceptance if (e.author_id or e.author_name) not in proposers
                          and (AGREE.search(e.text) or YES_ONLY.match(strip_mention(e.text).strip()))]
            evidence_text = " ".join(e.text for e in proposal + acceptance)
            if not _numbers_from(text, evidence_text):
                bad_numbers.append(text)
                self.store.bump("candidate_bad_number")    # a number, amount or currency nobody typed there
                log.info("decision with a number not in its evidence: %s", text[:80])
                continue
            try:
                n = int(f.get("replaces") or 0)
            except (TypeError, ValueError):
                n = 0
            ev = ([{"id": e.message_id, "author_id": e.author_id, "author": e.author_name, "role": "proposal"}
                   for e in proposal] +
                  [{"id": e.message_id, "author_id": e.author_id, "author": e.author_name, "role": "acceptance"}
                   for e in acceptance])
            out.append({"text": text, "evidence": ev, "consensus": bool(acceptance),
                        "people": list(dict.fromkeys(e.author_name for e in proposal + acceptance)),
                        "agreed_ts": max(e.ts for e in proposal + acceptance),
                        "replaces": existing[n - 1] if 1 <= n <= len(existing) else None})
        if bad_numbers and not retry_note:
            # Don't silently lose a real decision because the model mis-copied a number: ask once more, strictly.
            again = self._extract_decisions(key, settings, batch, retry_note=(
                "\n\nIMPORTANT: your last answer had decisions whose numbers or amounts were not typed in the "
                "lines you cited (" + "; ".join(t[:80] for t in bad_numbers[:3]) + "). Copy every number exactly "
                "from the proposal and acceptance lines."))
            if again is None:
                return None
            have = {norm_key(o["text"]) for o in out}
            out += [a for a in again if norm_key(a["text"]) not in have]
        return out

    def _add_proposals(self, key: str, found: list[dict]) -> list[Decision]:
        new = []
        for f in found:
            same = [d for d in self.store.decisions(key) if _same_decision(d.text, f["text"])]
            if same:
                # someone else just agreed to something already waiting: it becomes a two-person agreement
                if f["consensus"] and not same[0].confirmed and self.store.add_acceptance(
                        key, same[0].id, [e for e in f["evidence"] if e["role"] == "acceptance"]):
                    new.append(self.store.decision(key, same[0].id))   # upgraded (already shown, if it was)
                continue
            old: Decision | None = f["replaces"]
            target = old
            with self.store.tx():
                if old and not old.confirmed:
                    # a change to something still waiting: the newer version takes its place in the queue
                    self.store.reject_decision(key, old.id, reason="superseded")
                    target = self.store.decision(key, old.replaces_id) if old.replaces_id else None
                d = Decision(group_key=key, text=f["text"], decided_by=", ".join(f["people"])[:120],
                             source_message_id=f["evidence"][-1]["id"], evidence=json.dumps(f["evidence"])[:4000],
                             replaces=target.text if target else "", replaces_id=target.id if target else "",
                             confirmed=False, agreed_ts=f["agreed_ts"], consensus=f["consensus"])
                if self.store.add_decision(d):   # False = the same decision is already live (database-enforced)
                    new.append(d)
        return new

    def _proposal_text(self, shown: list[Decision], short: bool = False) -> str:
        lines = []
        for i, d in enumerate(shown, 1):
            line = f"{i}. {d.text}" + (f" (replaces: {d.replaces})" if d.replaces else "")
            if not d.consensus:
                line += " (one person said this; it needs someone's ✅)"
            lines.append(line)
        many = len(shown) > 1
        ask = "Reply ✅ or “yes” to save " + ("all of them, “yes 1” for one, or “no 2” to drop one"
                                             if many else "it, or “no” if that's wrong") + "."
        if any(d.consensus for d in shown):
            ask += (f" Items two of you already agreed on are saved if nobody objects within {PENDING_HOURS} hours."
                    if any(not d.consensus for d in shown) else
                    f" If nobody objects within {PENDING_HOURS} hours, I'll save {'them' if many else 'it'}.")
        return f"{PROPOSAL_HEAD}{' (not saved yet)' if short else ''}:\n" + "\n".join(lines) + "\n" + ask

    def _waiting(self, msg: Message, new: list[Decision]) -> list[Decision]:
        """Everything still waiting for the group's ✅ (older proposals first), so numbers always match."""
        ids = {d.id for d in new}
        return [d for d in self.store.decisions(msg.group_key) if not d.confirmed and d.id not in ids] + new

    def _attach_proposal(self, msg: Message, reply: Reply, new: list[Decision], short: bool = False) -> None:
        shown = self._waiting(msg, new)
        if not shown:
            return
        reply.text += "\n\n" + self._proposal_text(shown, short=short)
        reply.proposal_ids = [d.id for d in shown]

    @staticmethod
    def _may_ask(settings: GroupSettings, persona: Persona, called: bool = False) -> bool:
        """One place decides whether KREUU may post a proposal: when someone called it, or when the group
        allows unprompted suggestions."""
        return called or settings.suggest_decisions or settings.reply_mode != "mention" or persona.auto_logs_decisions

    def _propose(self, msg: Message, new: list[Decision], persona: Persona, announce: bool) -> Reply | None:
        if persona.auto_logs_decisions:   # the Scribe saves what two people agreed on; one person still needs a ✅
            agreed = [d for d in new if d.consensus]
            saved = self.store.confirm_decisions(msg.group_key, [d.id for d in agreed], kind="scribe",
                                                 actor_name="the Scribe") if agreed else []
            rest = [d for d in new if not d.consensus]
            if saved or rest:
                reply = Reply(("📝 Noted for the record:\n" + "\n".join(f"• {d.text}" for d in saved)) if saved else "",
                              Action.LOG_DECISION, persona=persona.key, saved_decisions=saved)
                if rest:
                    self._attach_proposal(msg, reply, [])
                    reply.text = reply.text.lstrip()
                return reply
            return None
        if not announce or not any(not d.shown_ts for d in new):
            return None    # stays "waiting for ✅", never saved by silence until the group has been shown it
        reply = Reply("", Action.LOG_DECISION, persona=persona.key)
        self._attach_proposal(msg, reply, new)
        reply.text = reply.text.lstrip()
        return reply if reply.proposal_ids else None

    def delivered(self, group_key: str, reply: Reply | None, message_ids: list | None = None,
                  complete: bool = True, ts: int | None = None) -> None:
        """Adapters call this once a reply has really been posted, with the platform ids of every part.
        Only a COMPLETE delivery starts the 6-hour clock or binds the proposal to those messages; a wipe
        happens only after the copy of the record was delivered."""
        if reply is None:
            return
        ts = ts or int(time.time())
        ids = [str(i) for i in (message_ids or []) if i]
        if reply.proposal_ids and complete:
            self.store.save_proposal_messages(group_key, ids or [f"local-{reply.proposal_ids[0]}"], reply.proposal_ids,
                                              ts)
            n = self.store.mark_shown(group_key, reply.proposal_ids, ts)
            self.store.bump("proposal_shown", n)
        elif reply.proposal_ids:
            self.store.bump("proposal_partial_delivery")
        if reply.after_delivery == "wipe":
            who = self._pending_wipes.pop(group_key, None)
            if who and complete:
                self._do_wipe(group_key, who)
            elif who:
                log.warning("wipe in %s not done: the record copy wasn't fully delivered", group_key)

    def _listed_for(self, msg: Message) -> list[Decision | None] | None:
        """The decisions a yes/no refers to, bound to the exact proposal message when we can see it."""
        key = msg.group_key
        if msg.reply_to_id:
            ids = self.store.proposal_for_message(key, msg.reply_to_id)
            if ids is not None:
                return [self.store.decision(key, i) for i in ids]
        if msg.reply_to_text and PROPOSAL_HEAD in msg.reply_to_text and msg.replies_to_bot:
            return self._proposal_in(msg.reply_to_text, key)     # older messages sent before ids were kept
        if msg.reply_to_text:
            return None                                          # replying to something else: not an answer
        recent = self.store.recent_messages(key, 3)
        right_after = len(recent) >= 2 and recent[-2].is_bot and PROPOSAL_HEAD in recent[-2].text
        if not (right_after or self.is_called(msg)):
            return None                                          # a stray "yes" in the chat is not an answer
        latest = self.store.latest_proposal(key, msg.ts - 30 * 60)
        if latest:
            return [self.store.decision(key, i) for i in latest[1]]
        return self._proposal_in(recent[-2].text, key) if right_after else None

    def _proposal_in(self, text: str, key: str) -> list[Decision | None]:
        """Legacy: the decisions listed in a proposal message's text, in its own numbering."""
        by_text = {d.text: d for d in self.store.decisions(key, include_inactive=True)
                   if d.active and (not d.confirmed or d.confirm_kind == "silence")}
        out = []
        text = (text or "").split(PROPOSAL_HEAD, 1)[-1]
        for line in text.splitlines():
            m = re.match(r"^\s*(\d{1,2})\.\s+(.+?)(?:\s+\(replaces: .*?\))?(?:\s+\(one person said.*\))?\s*$", line)
            if m:
                out.append(by_text.get(m.group(2).strip()))
        return out

    def _answer_proposal(self, msg: Message) -> Reply | None:
        """A clear “yes” / “✅” / “yes 2” / “no 1” in answer to KREUU's proposed decisions. Anything less clear
        ("yes, but let's wait") is left alone and read as normal chat."""
        bare = (strip_mention(msg.text) or msg.text).strip()
        yes, no = YES_ONLY.match(bare), NO_ONLY.match(bare)
        if not (yes or no):
            return None
        listed = self._listed_for(msg)
        if not listed or not any(listed):
            return None
        sel = (yes or no).group("sel") or ""                    # numbers ONLY from the selector, never the reason
        nums = [int(n) for n in re.findall(r"\d{1,2}", sel)]
        return self._apply_answer(msg.group_key, listed, nums, bool(yes), msg.author_id, msg.author_name,
                                  msg.message_id)

    def _apply_answer(self, key: str, listed: list[Decision | None], nums: list[int], yes: bool, author_id: str,
                      author: str, message_id: str = "") -> Reply | None:
        persona = self.store.get_settings(key).persona
        bad = [n for n in nums if not 1 <= n <= len(listed) or listed[n - 1] is None]
        if bad:
            return Reply(f"There's no item {bad[0]} in that list (it has {len(listed)}). Nothing was changed.",
                         Action.LOG_DECISION, persona=persona)
        picked = [listed[n - 1] for n in nums] if nums else [d for d in listed if d]
        if not yes:
            dropped = []
            for d in picked:
                fresh = self.store.decision(key, d.id)
                if not fresh or not fresh.active:
                    continue
                if not fresh.confirmed and self.store.reject_decision(key, d.id, author_id, author, message_id):
                    dropped.append(fresh)
                elif fresh.confirm_kind == "silence" and self.store.undo_silent_confirm(key, d.id, author_id, author,
                                                                                       message_id):
                    dropped.append(fresh)
            if not dropped:
                return None
            self.store.bump("proposal_rejected", len(dropped))
            kept = [d for d in dropped if d.replaces]
            note = ("\nThe earlier decision stays as it was: " + "; ".join(d.replaces for d in kept)) if kept else ""
            return Reply("Got it, that's not in the record:\n" + "\n".join(f"• {d.text}" for d in dropped) + note +
                         f"\nTell me what was actually agreed and I'll save it (“@{self.bot_name} decision: …”).",
                         Action.LOG_DECISION, persona=persona)
        saved = self.store.confirm_decisions(key, [d.id for d in picked], kind="person", actor_id=author_id,
                                             actor_name=author, message_id=message_id)
        if not saved:
            return None
        self.store.bump("proposal_confirmed", len(saved))
        return Reply(f"Saved to the group's record ✅ (confirmed by {author})\n"
                     + "\n".join(f"• {d.text}" + (f" (replaces: {d.replaces})" if d.replaces else "") for d in saved),
                     Action.LOG_DECISION, persona=persona, saved_decisions=saved)

    def react_to_proposal(self, group_key: str, author: str, proposal_text: str, yes: bool,
                          message_id: str = "", author_id: str = "") -> Reply | None:
        """A ✅ / ❌ reaction on a proposal message. Bound by the message's id; text only for old messages."""
        listed = None
        if message_id:
            ids = self.store.proposal_for_message(group_key, str(message_id))
            if ids is not None:
                listed = [self.store.decision(group_key, i) for i in ids]
        if listed is None and proposal_text and PROPOSAL_HEAD in proposal_text:
            listed = self._proposal_in(proposal_text, group_key)
        if not listed or not any(listed):
            return None
        return self._apply_answer(group_key, listed, [], yes, author_id, author)

    @staticmethod
    def _evidence_ids(d: Decision) -> set[str]:
        try:
            return {str(e.get("id")) for e in json.loads(d.evidence)}
        except (ValueError, TypeError, AttributeError):
            return set(filter(None, (d.evidence or "").split(",")))   # older rows

    def message_edited(self, group_key: str, message_id: str, text: str | None) -> None:
        """Someone edited (text) or deleted (None) a message. Memory follows it everywhere (search index and
        summaries too), and anything in the record that rested on it is reopened or withdrawn."""
        ts = (self.store.update_message_text(group_key, message_id, text) if text is not None
              else self.store.delete_message(group_key, message_id))
        if not ts:
            return
        touched = [d for d in self.store.decisions(group_key) if message_id in self._evidence_ids(d)]
        for d in touched:
            if not d.confirmed:
                self.store.reject_decision(group_key, d.id, reason="withdrawn")
            elif d.confirm_kind == "silence":     # nobody actually said yes: it has to be asked again
                self.store.unconfirm_silent(group_key, d.id, note=f"message {message_id} was edited or deleted")
        if touched or text is not None:
            scan = self.store.decision_scan(group_key)
            if scan["last_ts"] >= ts:
                self.store.set_decision_scan(group_key, last_ts=ts - 1, last_seq=2 ** 62)   # re-read from there
            self.store.bump("decision_reopened_after_edit", len(touched))

    def sweep_decisions(self, platform: str, now_ts: int | None = None) -> list[dict]:
        """Background work (every ~30s from each chat app), one group at a time so one failure never stops
        the rest: (1) save by silence what two people agreed on and the group saw 6+ hours ago, with a
        notice; (2) check quiet groups for new decisions; (3) re-post proposals that never reached the group."""
        now_ts = now_ts or int(time.time())
        out = []
        for key in self.store.groups_with_due_decisions(platform, now_ts - PENDING_HOURS * 3600):
            try:
                ids = self.store.due_for_silence(key, now_ts - PENDING_HOURS * 3600)
                saved = self.store.confirm_decisions(key, ids, kind="silence", actor_name="nobody objected",
                                                     ts=now_ts)
                target = self.store.decision_scan(key)["target"]
                if saved and target:
                    reply = Reply(f"📝 Saved to the record after {PENDING_HOURS} hours with no objection:\n"
                                  + "\n".join(f"• {d.text}" for d in saved)
                                  + "\nIf that's wrong, reply “no” to this message and I'll take it back.",
                                  Action.LOG_DECISION, persona=self.store.get_settings(key).persona,
                                  saved_decisions=saved, unprompted=True)
                    out.append({"group_key": key, "target": target, "reply": reply})
                self.store.bump("saved_by_silence", len(saved))
            except Exception:
                log.exception("saving by silence failed for %s", key)
                self.store.bump("sweep_failed")
        for key in self.store.groups_waiting_for_scan(platform, now_ts - 120):
            try:
                item = self._sweep_group(platform, key, now_ts)
            except Exception:
                log.exception("decision sweep failed for %s", key)
                self.store.bump("sweep_failed")
                continue
            if item:
                out.append(item)
        return out

    def _sweep_group(self, platform: str, key: str, now_ts: int) -> dict | None:
        settings = self.store.get_settings(key)
        if not settings.memory_enabled:
            return None
        self.store.expire_stale_proposals(key, now_ts - 7 * 86400)
        target = self.store.decision_scan(key)["target"]
        msg = Message(platform=platform, group_id=key.split(":", 1)[1], author_id="", author_name="",
                      text="", ts=now_ts, reply_target=target)
        self._scan_decisions(msg, settings)
        unshown = [d for d in self.store.decisions(key) if not d.confirmed and not d.shown_ts]
        persona = personas.get(settings.persona)
        if not unshown or not target or not self._may_ask(settings, persona):
            return None
        reply = self._propose(msg, unshown, persona, announce=True)
        if not reply:
            return None
        reply.unprompted = True
        self._remember_reply(msg, reply)
        return {"group_key": key, "target": target, "reply": reply}

    def _log_decision(self, msg: Message, action: Action, persona: Persona, quiet: bool = False) -> Reply:
        key = msg.group_key
        explicit = re.match(r"^\s*(?:@\w+[,:]?\s*)?decision\s*:\s*(.+)$", msg.text, re.I | re.S)
        if explicit:
            found = {"decision": explicit.group(1).strip(), "decided_by": msg.author_name, "replaces": ""}
        else:
            found = self._extract_json(prompts.EXTRACT_DECISION, msg) or {}
        text = str(found.get("decision") or "").strip()[:400]
        if not text:
            return Reply("I couldn't spot a clear decision. Tell me directly, e.g. "
                         f"“@{self.bot_name} decision: we launch on 11 Dec”.", action, persona=persona.key)
        same = [d for d in self.store.decisions(key) if _same_decision(d.text, text)]
        if same:
            pending = [d.id for d in same if not d.confirmed]
            if pending:
                saved = self.store.confirm_decisions(key, pending, kind="explicit", actor_id=msg.author_id,
                                                     actor_name=msg.author_name, message_id=msg.message_id)
                return Reply(f"Saved to the group's record ✅\n• {same[0].text}", action, persona=persona.key,
                             saved_decisions=saved)
            return Reply(f"That's already saved: “{same[0].text}”.", action, persona=persona.key)
        ev = json.dumps([{"id": msg.message_id, "author_id": msg.author_id, "author": msg.author_name,
                          "role": "proposal"}])
        # Does it change something already in the record? Only a clear match on the same subject counts, and a
        # change is never applied on one person's say-so: it's proposed, and the old version stays until ✅.
        old = _replaced(self.store.decisions(key), str(found.get("replaces") or ""), text)
        d = Decision(group_key=key, text=text, decided_by=(found.get("decided_by") or msg.author_name)[:120],
                     source_message_id=msg.message_id, evidence=ev, agreed_ts=msg.ts, consensus=False,
                     replaces=old.text if old else "", replaces_id=old.id if old else "",
                     confirmed=not old, confirm_kind="" if old else "explicit",
                     confirmer_id="" if old else msg.author_id, confirmed_by="" if old else msg.author_name,
                     confirmed_ts=0 if old else msg.ts, confirm_msg_id="" if old else msg.message_id)
        if not self.store.add_decision(d):
            return Reply(f"That's already saved: “{text}”.", action, persona=persona.key)
        if old:
            reply = Reply(f"That would change the record:\n• Now: {old.text}\n• New: {text}\n"
                          "The current version stays until someone else confirms the change.", action,
                          persona=persona.key)
            self._attach_proposal(msg, reply, [d], short=True)
            return reply
        head = "📝 Noted" if quiet else "Saved for this group ✅"
        return Reply(f"{head}\n• Decision: {d.text}", action, saved_decisions=[d], persona=persona.key)

    def _forget(self, msg: Message, action: Action, persona: Persona) -> Reply:
        key = msg.group_key
        body = strip_mention(msg.text)
        if re.search(r"\bwhat (do|did) you (have|know|keep|store|remember) (on|about) me\b", body, re.I):
            return self._what_i_have(msg, action, persona)
        if re.search(r"\bforget (about )?me\b|\b(delete|erase|remove) (all )?(of )?my (messages|data|stuff)\b",
                     body, re.I):
            n = self.store.forget_person(key, msg.author_id)
            self.store.bump("forget_me")
            return Reply(f"Done, {msg.author_name}. I deleted the {n} message{'s' if n != 1 else ''} of yours I had "
                         "for this group, and any summaries that included them. Decisions the group saved stay in "
                         "the record, because they belong to everyone; an admin can remove one with "
                         f"“@{self.bot_name} forget decision 2”. To stop me remembering this group at all, an admin "
                         "can turn memory off at kreuu.org.", action, persona=persona.key)
        if re.search(r"\b(undo|restore|bring (it |that )?back)\b", body, re.I):
            did = self._last_removed.pop(key, "")
            if not did or not self.store.restore_decision(key, did, msg.author_id, msg.author_name):
                return Reply("There's nothing recent to bring back.", action, persona=persona.key)
            return Reply(f"Back in the record: “{self.store.decision(key, did).text}”.", action, persona=persona.key)
        if re.search(r"\beverything|all (of )?(your )?memory|all decisions\b", body, re.I):
            return self._ask_to_wipe(msg, action, persona)
        ds = self.store.decisions(key)
        if not ds:
            return Reply("There's nothing saved to forget.", action, persona=persona.key)
        n = re.search(r"\b(?:decision|number|#)\s*(\d+)\b", body, re.I)
        if not n:
            return Reply(f"Which one? Say “@{self.bot_name} forget decision 2” (numbers as in "
                         f"“@{self.bot_name} what did we decide”). Nothing was changed.", action, persona=persona.key)
        if not 0 < int(n.group(1)) <= len(ds):
            return Reply(f"There's no decision {n.group(1)} (the record has {len(ds)}). Nothing was changed.",
                         action, persona=persona.key)
        target = ds[int(n.group(1)) - 1]
        self.store.remove_decision(key, target.id, msg.author_id, msg.author_name, msg.message_id)  # kept in history
        self._last_removed[key] = target.id
        log.info("decision removed in %s by %s", key, msg.author_name)
        return Reply(f"Removed from the record by {msg.author_name}: “{target.text}”.\n"
                     f"Say “@{self.bot_name} undo” to bring it back.", action, persona=persona.key)

    def _what_i_have(self, msg: Message, action: Action, persona: Persona) -> Reply:
        s = self.store.person_summary(msg.group_key, msg.author_id)
        tz = self.store.get_settings(msg.group_key).timezone
        if not s["messages"]:
            return Reply(f"I don't have any messages from you in this group, {msg.author_name}.", action,
                         persona=persona.key)
        return Reply(f"Here's what I keep about you in this group, {msg.author_name}:\n"
                     f"• {s['messages']} of your messages, from {_stamp(s['first'], tz)} to {_stamp(s['last'], tz)} "
                     f"(I keep chat for {self.memory.retention // 86400} days, then only short summaries)\n"
                     f"• your display name and chat id, so I know who said what\n"
                     f"• {s['decisions']} saved decision{'s' if s['decisions'] != 1 else ''} that cite something you said\n"
                     "Nothing from other groups, and nothing outside this chat.\n"
                     f"Say “@{self.bot_name} forget me” and I'll delete your messages here.", action, persona=persona.key)

    def _ask_to_wipe(self, msg: Message, action: Action, persona: Persona) -> Reply:
        """Wiping a group's memory affects everyone, so: admins only, an exact typed confirmation, a copy of the
        record delivered first, and a note of who did it."""
        key = msg.group_key
        if not msg.is_admin:
            return Reply("Only a server or group admin can wipe my memory for everyone. Ask an admin, or whoever "
                         "set me up can do it from “My groups” at kreuu.org.", action, persona=persona.key)
        n_dec, n_msg = len(self.store.decisions(key)), self.store.count_messages(key)
        self._wipes[key] = (msg.author_id, msg.ts)
        return Reply(f"⚠️ This permanently deletes everything I remember for this group: {n_msg} messages, "
                     f"{n_dec} decisions and every to-do and file. Nobody can undo it.\n"
                     f"To go ahead, send exactly “@{self.bot_name} confirm wipe” within 10 minutes. I'll post a "
                     "copy of the record first, then delete.", action, persona=persona.key)

    def _confirm_wipe(self, msg: Message, persona: Persona) -> Reply | None:
        key = msg.group_key
        asked = self._wipes.get(key)
        if not asked or not CONFIRM_WIPE.match(strip_mention(msg.text).strip()):
            return None
        if asked[0] != msg.author_id or msg.ts - asked[1] > 600 or not msg.is_admin:
            return Reply("That wipe request has expired or was made by someone else. An admin can ask again.",
                         Action.FORGET, persona=persona.key)
        self._wipes.pop(key, None)
        from app.services import progress
        record = progress.to_text(progress.build(self.store, key), self.bot_name)
        self._pending_wipes[key] = msg.author_name
        reply = Reply(f"Here's the record as it is now, so you keep a copy:\n\n{record}\n\n"
                      f"🗑️ Wiping my memory for this group now, as {msg.author_name} asked.",
                      Action.FORGET, persona=persona.key)
        reply.after_delivery = "wipe"       # deleted only once this copy has really been posted
        if self.inline_housekeeping:
            self.delivered(key, reply, ["local"], complete=True)
        return reply

    def _do_wipe(self, key: str, who: str) -> None:
        counts = self.store.wipe_memory(key)
        log.warning("memory wiped in %s by %s: %s", key, who, counts)
        self.store.bump("memory_wiped")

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


_CLAIM = re.compile(r"\b(confirmed|decided|agreed(?: on)?|settled|finali[sz]ed|locked(?: in)?|approved|"
                    r"moved to|changed to|is now|will be)\b", re.I)


def soften_unrecorded(text: str, confirmed: list) -> str:
    """Deterministic guard: a sentence that presents something as decided, but matches nothing confirmed in
    the record, is relabelled as discussed. The model can't contradict the record, however it phrases it."""
    out = []
    for line in (text or "").split("\n"):
        parts = re.split(r"(?<=[.!?])\s+", line)
        fixed = []
        for p in parts:
            if _CLAIM.search(p) and not any(_supports(d.text, p) for d in confirmed):
                p = _CLAIM.sub(lambda m: {"confirmed": "proposed", "decided": "discussed", "agreed": "suggested",
                                          "agreed on": "suggested", "settled": "discussed",
                                          "approved": "suggested", "moved to": "suggested moving to",
                                          "changed to": "suggested changing to", "is now": "may be",
                                          "will be": "may be"}.get(m.group(0).lower(), "discussed"), p)
                if "not in the record" not in p:
                    p = p.rstrip() + " (not confirmed in the record)"
            fixed.append(p)
        out.append(" ".join(fixed))
    return "\n".join(out)


def _supports(decision: str, sentence: str) -> bool:
    """A confirmed decision backs a sentence only if every number in the sentence is in the decision and
    they share real words."""
    nums = _numbers(sentence)
    if nums and not nums <= _numbers(decision):
        return False
    stop = {"the", "a", "an", "we", "is", "to", "of", "and", "on", "for", "it", "was", "be", "will", "group"}
    wa = set(re.findall(r"[a-z]{3,}", decision.lower())) - stop
    wb = set(re.findall(r"[a-z]{3,}", sentence.lower())) - stop - {m.lower() for m in _CLAIM.findall(sentence)}
    return bool(wa) and len(wa & wb) >= max(1, min(3, len(wa) // 2))


def _replaced(record: list, hint: str, new_text: str):
    """The confirmed decision a new one would change: the model's hint must clearly match ONE item on the
    same subject. Ambiguous = no replacement (the new decision is added, nothing is retired)."""
    if not hint.strip():
        return None
    stop = {"the", "a", "an", "we", "is", "to", "of", "and", "on", "for", "it", "will", "be"}
    def words(t: str) -> set:
        return set(re.findall(r"[a-z]{3,}", t.lower())) - stop
    hw, nw = words(hint), words(new_text)
    scored = []
    for d in record:
        if not d.confirmed:
            continue
        dw = words(d.text)
        if not dw:
            continue
        h = len(dw & hw) / len(dw | hw) if hw else 0
        if h >= 0.6 and dw & nw:
            scored.append((h, d))
    scored.sort(key=lambda x: -x[0])
    if len(scored) == 1 or (len(scored) > 1 and scored[0][0] - scored[1][0] >= 0.2):
        return scored[0][1]
    return None
