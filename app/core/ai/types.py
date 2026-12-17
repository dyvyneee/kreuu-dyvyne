"""Platform-neutral data shapes used across KREUU Core.

Every adapter (Discord, Telegram, Slack, KREUU Messenger, the web dashboard)
turns its own events into these shapes, so the engine never needs to know
which app a message came from.
"""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum


def new_id() -> str:
    return uuid.uuid4().hex


def now() -> int:
    return int(time.time())


class Action(str, Enum):
    CHAT = "chat"
    SUMMARISE = "summarise"
    RESEARCH = "research"
    BRAINSTORM = "brainstorm"
    CHALLENGE = "challenge"
    EXTRACT_ACTIONS = "extract_actions"
    LOG_DECISION = "log_decision"
    LIST_DECISIONS = "list_decisions"
    FORGET = "forget"
    HELP = "help"
    PERSONA = "persona"          # list or switch personalities
    MODE = "mode"                # when KREUU speaks: mention | smart | always
    PANEL = "panel"              # researcher + challenger + guide, then a verdict
    CONNECT = "connect"          # link this group to a website setup code
    CHIME_IN = "chime_in"        # spoke up without being mentioned
    CATCH_UP = "catch_up"        # personal "what did I miss" since you were last here
    RECAP = "recap"              # summary of a time range: today, this week, last 30 days...
    SEARCH = "search"            # "when did we talk about X?" across 90 days of history
    NEWS = "news"                # live news and updates
    READ = "read"                # read a link or a document
    REMIND = "remind"            # "remind us Friday at 6pm to submit"
    BACKFILL = "backfill"
    EXPORT = "export"            # progress report: decisions + action items        # read the group's older history (Discord)


@dataclass
class Attachment:
    """A file or image shared in the chat. Adapters fill `data` (bytes) or a `url` to download."""
    name: str
    mime: str = ""
    data: bytes | None = None
    url: str = ""
    size: int = 0


@dataclass
class Message:
    """One chat message, normalised."""
    platform: str            # "discord", "telegram", "web", "cli"
    group_id: str            # server/channel/chat id on that platform
    author_id: str
    author_name: str
    text: str
    message_id: str = field(default_factory=new_id)
    channel_id: str = ""     # optional sub-channel inside a group
    is_bot: bool = False
    mentions_bot: bool = False
    replies_to_bot: bool = False
    is_direct: bool = False  # 1:1 chat with KREUU
    is_admin: bool = False   # server/group admin (may wipe the group's memory)
    ts: int = field(default_factory=now)
    attachments: list[Attachment] = field(default_factory=list)
    reply_to_text: str = ""  # text of the message this one replies to ("read this ↑")
    reply_to_id: str = ""    # platform id of the message this one replies to
    reply_target: str = ""   # where to post later (e.g. Discord channel id) for reminders

    @property
    def group_key(self) -> str:
        """Isolation key: memory never crosses this boundary."""
        sub = f"#{self.channel_id}" if self.channel_id else ""
        return f"{self.platform}:{self.group_id}{sub}"


@dataclass
class Decision:
    group_key: str
    text: str
    decided_by: str = ""
    source_message_id: str = ""
    replaces: str = ""
    id: str = field(default_factory=new_id)
    ts: int = field(default_factory=now)
    active: bool = True
    confirmed: bool = True      # False = KREUU spotted it and is waiting for the group's ✅
    replaces_id: str = ""       # the decision this one changes; that one stays in force until this is confirmed
    confirmed_by: str = ""      # who confirmed it ("silence" = nobody objected after it was shown)
    shown_ts: int = 0           # when the group was actually shown the proposal (0 = never)
    evidence: str = ""          # JSON list: [{"id", "author_id", "author", "role": "proposal"|"acceptance"}]
    agreed_ts: int = 0          # when the agreement happened in the chat (not when KREUU noticed it)
    consensus: bool = True      # two different people agreed: only then may silence save it
    confirm_kind: str = ""      # person | silence | scribe | explicit
    confirmer_id: str = ""
    confirmed_ts: int = 0
    confirm_msg_id: str = ""
    retired_by: str = ""
    retired_reason: str = ""    # replaced | superseded | rejected | rejected_late | removed | expired


@dataclass
class ActionItem:
    group_key: str
    task: str
    owner: str = ""
    due: str = ""
    done: bool = False
    id: str = field(default_factory=new_id)
    ts: int = field(default_factory=now)


@dataclass
class GroupSettings:
    """How KREUU behaves in one group. Set from the website's setup flow."""
    group_key: str
    persona: str = "guide"            # see personas.py
    tone: str = ""                    # optional override: friendly | professional | playful | blunt
    length: str = ""                  # optional override: short | medium | detailed ("" = persona default)
    reply_mode: str = "smart"         # mention (only when called) | smart (joins in when useful) | always
    group_name: str = ""
    timezone: str = "Africa/Lagos"     # for reminders and "today"
    language: str = ""                 # "" = reply in whatever language people use
    suggest_decisions: bool = False   # offer to log decisions it notices
    memory_enabled: bool = True
    challenge_ideas: bool = True      # allowed to push back on weak ideas
    custom_instructions: str = ""
    setup_id: str = ""


@dataclass
class Reply:
    text: str
    action: Action
    saved_decisions: list[Decision] = field(default_factory=list)
    saved_actions: list[ActionItem] = field(default_factory=list)
    persona: str = "guide"
    unprompted: bool = False
    proposal_ids: list[str] = field(default_factory=list)   # decisions this message asks the group to confirm
    after_delivery: str = ""   # "wipe": delete the group's memory only once this message was really posted


def norm_key(text: str) -> str:
    """Comparable form of a decision: lowercase words, no punctuation or filler. Same key = same decision."""
    words = re.findall(r"[a-z0-9$€£₦]+", (text or "").lower())
    return " ".join(w for w in words if w not in {"the", "a", "an", "is", "will", "be", "we", "to", "of", "and"})[:200]
