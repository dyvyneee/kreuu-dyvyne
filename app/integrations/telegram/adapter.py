"""KREUU on Telegram (webhook mode).

Setup is automatic: put the token from @BotFather in TELEGRAM_BOT_TOKEN and deploy. On every
start, `bootstrap()` asks Telegram for the bot's username, registers the webhook at
<public url>/webhooks/telegram/<secret> (protected by Telegram's secret-token header), and
publishes the /commands menu. No manual steps.

Recommended in @BotFather: /setprivacy -> Disable, so KREUU can read group messages for
memory and smart mode. With privacy on it only sees mentions, replies and commands
(KREUU reports this on /health).
"""
from __future__ import annotations

import hashlib
import html
import json
import logging
import re
import sys
import threading
import urllib.request
from collections import OrderedDict

from app.core.ai.types import Attachment, Message, now  # noqa: F401

MAX_FILE = 20 * 1024 * 1024  # Telegram bots can download files up to 20 MB

log = logging.getLogger("kreuu.telegram")
API = "https://api.telegram.org/bot{token}/{method}"


def _call(token: str, method: str, payload: dict) -> dict:
    req = urllib.request.Request(API.format(token=token, method=method), data=json.dumps(payload).encode(),
                                 headers={"content-type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode())


# The same commands as KREUU's Discord slash commands, shown in Telegram's "/" menu.
COMMANDS = [("help", "What KREUU can do"), ("catchup", "What did I miss?"), ("summary", "Summarise the recent chat"),
            ("recap", "Recap a period, e.g. /recap last 30 days"), ("decisions", "What have we decided?"), ("export", "Progress report: decisions + to-dos"),
            ("actions", "Action items and who's doing what"), ("search", "Search 90 days, e.g. /search budget"),
            ("news", "Live news, e.g. /news Nigeria tech"), ("remind", "e.g. /remind us Friday 6pm to submit"),
            ("panel", "Several personalities weigh in on a question"),
            ("personality", "Switch personality, e.g. /personality padi"), ("quiet", "Only reply when mentioned"),
            ("smart", "Jump in when useful"), ("connect", "Link this group to your kreuu.org setup")]
# command -> (text without extra words, text with extra words). "{}" is where the extra words go.
COMMAND_TEXT = {"help": ("help", None), "catchup": ("catch me up", None), "summary": ("summarise the chat", None),
                "recap": ("recap this week", "recap {}"), "decisions": ("what have we decided?", None), "export": ("export", None),
                "actions": ("action items", None), "search": (None, "when did we talk about {}"),
                "news": ("what's happening in the world now?", "latest news on {}"),
                "remind": (None, "remind {}"), "panel": (None, "panel: {}"),
                "personality": ("personalities", "be the {}"), "quiet": ("be quiet", None),
                "smart": ("you can jump in when useful", None), "connect": (None, "connect {}")}
# What to say when a command needs more words and got none.
USAGE = {"search": "Add what to look for, e.g. /search budget", "remind": "Say who, when and what, e.g. /remind us Friday at 6pm to submit the report",
         "panel": "Add your question, e.g. /panel should we launch on Friday?", "connect": "Add your setup code from kreuu.org, e.g. /connect 1a2b3c4d5e6f"}
CMD = re.compile(r"^/([a-z_]+)(?:@(\w+))?(?:\s+(.*))?$", re.I | re.S)


def webhook_secret(token: str, configured: str = "") -> str:
    """Stable secret for the webhook URL and header: configured, or derived from the bot token."""
    return configured or hashlib.sha256(("kreuu-telegram:" + token).encode()).hexdigest()[:40]


def to_message(update: dict, bot_username: str = "", token: str = "") -> Message | None:
    m = update.get("message")  # edited messages are ignored, so an edit never triggers a second reply
    if not m or not ("text" in m or "caption" in m or "document" in m or "photo" in m):
        return None
    chat, sender = m["chat"], m.get("from", {})
    text = m.get("text") or m.get("caption") or ""
    attachments = _attachments(m, token) if token else []
    if not text and not attachments:
        return None
    cmd = CMD.match(text.strip())
    if cmd and cmd.group(1).lower() != "start" and (not cmd.group(2) or not bot_username
                                                    or cmd.group(2).lower() == bot_username.lower()):
        name, extra = cmd.group(1).lower(), (cmd.group(3) or "").strip()
        plain, with_extra = COMMAND_TEXT.get(name, (name.replace("_", " "), None))
        if extra:
            text = "@KREUU " + (with_extra.format(extra) if with_extra else f"{plain} {extra}")
        else:
            text = "@KREUU " + (plain or name)
    if bot_username:
        text = re.sub(rf"@{re.escape(bot_username)}\b", "@KREUU", text, flags=re.I)
    replied = m.get("reply_to_message") or {}
    reply_to = replied.get("from", {})
    reply_text = (replied.get("text") or replied.get("caption") or "")[:2000]
    if ("document" in replied or "photo" in replied) and not attachments and token \
            and re.search(r"@KREUU\b", text, re.I):
        # "@KREUU summarise this" as a reply to a file: read that file
        attachments = _attachments(replied, token)
        reply_text = reply_text or "📎 shared " + ", ".join(a.name for a in attachments)
    return Message(
        platform="telegram", group_id=str(chat["id"]), author_id=str(sender.get("id", "")),
        author_name=sender.get("first_name") or sender.get("username") or "Someone",
        text=text, message_id=f"tg-{chat['id']}-{m['message_id']}", is_bot=bool(sender.get("is_bot")),
        replies_to_bot=bool(reply_to.get("is_bot")) and (not bot_username or reply_to.get("username") == bot_username),
        is_direct=chat.get("type") == "private", ts=int(m.get("date") or now()),
        attachments=attachments, reply_to_text=reply_text,
        reply_to_id=str(replied.get("message_id") or "") if replied else "",
        reply_target=str(chat["id"]),
    )


def _attachments(m: dict, token: str) -> list[Attachment]:
    files = []
    if "document" in m:
        d = m["document"]
        files.append((d["file_id"], d.get("file_name") or "file", d.get("mime_type", ""), d.get("file_size", 0)))
    if m.get("photo"):
        p = m["photo"][-1]  # largest size
        files.append((p["file_id"], "photo.jpg", "image/jpeg", p.get("file_size", 0)))
    out = []
    for file_id, name, mime, size in files:
        data = None
        if size <= MAX_FILE:
            try:
                info = _call(token, "getFile", {"file_id": file_id})["result"]
                with urllib.request.urlopen(f"https://api.telegram.org/file/bot{token}/{info['file_path']}",
                                            timeout=30) as resp:
                    data = resp.read(MAX_FILE + 1)[:MAX_FILE]
            except Exception:
                log.exception("telegram file download failed")
        out.append(Attachment(name=name, mime=mime, data=data, size=size))
    return out


def send_due_reminders(container) -> int:
    """Called every ~30s by the API process (see app/main.py)."""
    token = container.settings.telegram_bot_token
    sent = 0
    for r in container.engine.due_reminders("telegram"):
        _send(token, int(r["target"]), r["message"])
        sent += 1
    try:
        swept = container.engine.sweep_decisions("telegram")
    except Exception:
        log.exception("decision sweep")
        swept = []
    for s in swept:   # saves by silence, quiet groups' checks, proposals that never reached the chat
        try:
            ids, complete = _send_all(token, int(s["target"]), _render(s["reply"]), rich=True)
            container.engine.delivered(s["group_key"], s["reply"], ids, complete)
        except Exception:
            log.exception("posting a sweep result failed for %s", s.get("group_key"))
    return sent


# ------------------------------------------------------------------ automatic setup

def register_webhook(token: str, base_url: str, secret: str) -> dict:
    """Point Telegram at /webhooks/telegram/<secret>; Telegram also sends the secret as a header."""
    if not token or not secret:
        raise ValueError("Telegram bot token and webhook secret are required")
    if not base_url.startswith("https://"):
        raise ValueError("Telegram webhook requires a public HTTPS URL")
    url = f"{base_url.rstrip('/')}/webhooks/telegram/{secret}"
    return _call(token, "setWebhook", {"url": url, "secret_token": secret,
                                       "allowed_updates": ["message", "edited_message", "my_chat_member",
                                                           "message_reaction"]})

def bootstrap(container) -> dict:
    """Run at startup: learn our username, register the webhook, publish commands. Safe to repeat."""
    from app.core.container import STATUS
    s = container.settings
    token = s.telegram_bot_token
    if not token:
        STATUS["telegram"] = "off"
        return {}
    try:
        me = _call(token, "getMe", {}).get("result") or {}
    except Exception as exc:
        if "401" in str(exc) or "404" in str(exc):
            STATUS["telegram"] = ("error: Telegram says the bot token is wrong (401). In @BotFather: /mybots → your bot → "
                                  "API Token, copy it with the copy button, and paste it into TELEGRAM_BOT_TOKEN in Railway "
                                  "(the whole thing, like 1234567890:AAH…, no spaces or quotes)")
        else:
            STATUS["telegram"] = f"error: can't reach Telegram right now ({str(exc)[:80]}). It retries on the next restart"
        return {}
    STATUS["telegram_username"] = me.get("username", "")
    reads_all = bool(me.get("can_read_all_group_messages"))
    base = s.public_base_url.rstrip("/")
    hook = "not registered (needs an https public address)"
    if base.startswith("https://"):
        try:
            ok = register_webhook(token, base, webhook_secret(token, s.telegram_webhook_secret)).get("ok")
            hook = "registered" if ok else "Telegram refused the webhook"
        except Exception as exc:
            hook = f"failed ({str(exc)[:80]})"
        _call_safe(token, "setMyCommands", {"commands": [{"command": c, "description": d} for c, d in COMMANDS]})
    STATUS["telegram"] = (f"online as @{me.get('username')} · webhook {hook} · " +
                          ("reads group messages" if reads_all else
                           "privacy mode ON: only sees mentions/replies/commands (turn off in @BotFather → /setprivacy)"))
    return me


_seen_updates: "OrderedDict[int, bool]" = OrderedDict()
_seen_lock = threading.Lock()


def accept_update(update: dict) -> bool:
    """False if we've already handled this update (Telegram retries when we're slow)."""
    uid = update.get("update_id")
    if uid is None:
        return True
    with _seen_lock:
        if uid in _seen_updates:
            return False
        _seen_updates[uid] = True
        while len(_seen_updates) > 2000:
            _seen_updates.popitem(last=False)
    return True


START = re.compile(r"^/start(?:@\w+)?(?:\s+([a-f0-9]{8,16}))?\s*$", re.I)


def handle_update(update: dict, container) -> None:
    token = container.settings.telegram_bot_token
    if not token:
        return
    # KREUU was added to a group: always announce that a bot has joined.
    member = update.get("my_chat_member")
    if member:
        chat = member.get("chat") or {}
        new = member.get("new_chat_member", {}).get("status")
        old = member.get("old_chat_member", {}).get("status")
        if chat.get("type") == "private":
            return
        group_key = f"telegram:{chat.get('id')}"
        if new in ("left", "kicked"):
            # Removed: everything about this group is deleted in 30 days unless KREUU is added back.
            container.lifecycle.removed(group_key, chat.get("title", ""))
        elif new in ("member", "administrator", "restricted"):
            container.lifecycle.returned(group_key)
            if old in ("left", "kicked", None):
                _send(token, chat["id"], join_announcement(chat.get("title", "")))
        return
    edited = update.get("edited_message")
    if edited and edited.get("chat"):           # memory follows edits; proposals resting on them are withdrawn
        chat = edited["chat"]
        container.engine.message_edited(f"telegram:{chat['id']}", f"tg-{chat['id']}-{edited.get('message_id')}",
                                        edited.get("text") or edited.get("caption") or "")
        return
    reaction = update.get("message_reaction")   # ✅ / ❌ on a proposal (Telegram sends these when KREUU is an admin)
    if reaction and reaction.get("chat"):
        chat_id = reaction["chat"]["id"]
        emojis = {r.get("emoji") for r in reaction.get("new_reaction") or [] if r.get("type") == "emoji"}
        user = reaction.get("user") or {}
        if emojis & {"👍", "👎", "✅", "❌"} and not user.get("is_bot"):
            name = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x) or "someone"
            # Bound by message id, stored in the database (any part of a long proposal, survives restarts).
            r = container.engine.react_to_proposal(f"telegram:{chat_id}", name, "", bool(emojis & {"👍", "✅"}),
                                                   str(reaction.get("message_id")), str(user.get("id", "")))
            if r:
                _send(token, chat_id, _render(r), rich=True)
        return
    from app.core.container import STATUS
    username = container.settings.telegram_bot_username or STATUS.get("telegram_username", "")
    raw = (update.get("message") or {}).get("text", "")
    bare = CMD.match(raw.strip())
    if bare and bare.group(1).lower() in USAGE and not (bare.group(3) or "").strip() \
            and (not bare.group(2) or not username or bare.group(2).lower() == username.lower()):
        _send(token, update["message"]["chat"]["id"], USAGE[bare.group(1).lower()])   # e.g. "/search" on its own
        return
    msg = to_message(update, username, token)
    if not msg:
        return
    m = START.match(msg.text.strip())
    if m:
        if m.group(1) and not msg.is_direct:
            msg.is_admin = _is_group_admin(token, int(msg.group_id), msg.author_id)
        _handle_start(container, msg, m.group(1))
        return
    if msg.is_direct is False and not container.engine.is_called(msg) and msg.attachments and not msg.text:
        container.engine.receive(msg)  # remember shared files quietly
        return
    chat_id, mid = int(msg.group_id), int(msg.message_id.rsplit("-", 1)[-1])
    if not msg.is_direct and re.search(r"\b(forget|wipe|delete|erase|clear|connect)\b", msg.text, re.I):
        msg.is_admin = _is_group_admin(token, chat_id, msg.author_id)   # wiping or linking a group: admins only
    elif msg.is_direct:
        msg.is_admin = True
    stop = None
    if container.engine.is_called(msg):
        # Show life straight away, like a person would: 👀 on their message, then "typing…" until we answer.
        if not msg.is_direct:
            _call_safe(token, "setMessageReaction", {"chat_id": chat_id, "message_id": mid,
                                                     "reaction": [{"type": "emoji", "emoji": "👀"}]})
        stop = _keep_typing(token, chat_id)
    try:
        reply = container.engine.receive(msg)
    finally:
        if stop:
            stop.set()
    if reply:
        ids, complete = _send_all(token, chat_id, _render(reply), reply_to=mid, rich=True)
        if ids:
            container.engine.delivered(msg.group_key, reply, ids, complete)


def _handle_start(container, msg: Message, code: str | None) -> None:
    from app.core.ai import personas
    token = container.settings.telegram_bot_token
    if not code:
        _send(token, int(msg.group_id), "Hi! I'm KREUU 👋 Add me to a group and mention @KREUU. "
                                        "Set me up at kreuu.org for your own personality and settings.")
        return
    if not msg.is_direct and not msg.is_admin:
        _send(token, int(msg.group_id), "Only a group admin can link this group to a KREUU setup. Ask an admin to "
                                        "send the /start link from your kreuu.org dashboard.")
        return
    title = ((container.store.get_setup(code) or {}).get("data") or {}).get("group_name", "")
    try:
        s = container.website.connect_group(code, msg.group_key, title,
                                            {"platform": "telegram", "id": msg.author_id, "name": msg.author_name})
    except ValueError as exc:
        _send(token, int(msg.group_id), str(exc))
        return
    p = personas.get(s.persona)
    _send(token, int(msg.group_id), f"Connected ✅ Hi everyone, I'm KREUU {p.emoji} {p.name}: {p.tagline}.\n"
                                    "Mention @KREUU any time, or say “@KREUU help” to see what I can do.")


def join_announcement(group: str = "") -> str:
    return ("🤖 Heads up, everyone: a bot has joined" + (f" {group}" if group else " this group") + ". I'm KREUU, an AI "
            "teammate. I can read messages in this group so I can catch people up, save decisions and answer when "
            "you mention @KREUU. I only remember things inside this group.\n\n"
            "Try: @KREUU help · @KREUU catch me up · @KREUU be quiet (I'll only reply when mentioned).\n"
            "KREUU is for adults (18+). Admins can remove me any time. Questions: hello@kreuu.org")


def _call_safe(token: str, method: str, payload: dict) -> None:
    try:
        _call(token, method, payload)
    except Exception:
        pass


def _keep_typing(token: str, chat_id: int) -> threading.Event:
    """Telegram's "typing…" lasts 5 seconds; keep it on while KREUU thinks (max ~2 minutes)."""
    stop = threading.Event()

    def loop():
        for _ in range(30):
            _call_safe(token, "sendChatAction", {"chat_id": chat_id, "action": "typing"})
            if stop.wait(4.5):
                return
    threading.Thread(target=loop, daemon=True).start()
    return stop


def _render(reply) -> str:
    from app.core.ai import personas
    p = personas.get(reply.persona)
    head = f"{p.emoji} " if reply.persona != "guide" else ""
    return head + reply.text


def to_html(md: str) -> str:
    """The AI writes Markdown; Telegram shows a small set of HTML. Bold, italics, code, links,
    headings and bullets come through properly instead of as raw ** and #."""
    out, code = [], False
    for line in md.split("\n"):
        if line.strip().startswith("```"):
            out.append("</code></pre>" if code else "<pre><code>")
            code = not code
            continue
        if code:
            out.append(html.escape(line))
            continue
        t = html.escape(line)
        t = re.sub(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", r"<b>\1</b>", t)
        t = re.sub(r"^(\s*)[-*+]\s+", r"\1• ", t)
        t = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", t)
        t = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: f"<b>{m.group(1) or m.group(2)}</b>", t)
        t = re.sub(r"(?<![\w*])\*(?!\s)([^*\n]+?)\*(?![\w*])|(?<!\w)_(?!\s)([^_\n]+?)_(?!\w)",
                   lambda m: f"<i>{m.group(1) or m.group(2)}</i>", t)
        t = re.sub(r"~~(.+?)~~", r"<s>\1</s>", t)
        t = re.sub(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)", r'<a href="\2">\1</a>', t)
        out.append(t)
    if code:
        out.append("</code></pre>")
    return "\n".join(out)


def _pieces(text: str, limit: int = 3800) -> list[str]:
    """Split on paragraph or line breaks so formatting is never cut in half."""
    parts = []
    while len(text) > limit:
        cut = max(text.rfind("\n\n", 0, limit), text.rfind("\n", 0, limit))
        cut = cut if cut > limit // 2 else limit
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return parts + [text] if text else parts


def _is_group_admin(token: str, chat_id: int, user_id: str) -> bool:
    try:
        status = (_call(token, "getChatMember", {"chat_id": chat_id, "user_id": int(user_id)})
                  .get("result") or {}).get("status")
        return status in ("creator", "administrator")
    except Exception:
        return False


def _send_all(token: str, chat_id: int, text: str, reply_to: int | None = None,
              rich: bool = False) -> tuple[list[str], bool]:
    """Send every piece. Returns (ids of what was delivered, whether ALL pieces were)."""
    ids = _send(token, chat_id, text, reply_to=reply_to, rich=rich)
    return [str(i) for i in ids if i], len([i for i in ids if i]) == len(_pieces(text))


def _send(token: str, chat_id: int, text: str, reply_to: int | None = None, rich: bool = False) -> list[int]:
    """Send a message (in pieces if long). Returns the Telegram ids of what was delivered."""
    sent: list[int] = []
    for i, part in enumerate(_pieces(text)):
        payload = {"chat_id": chat_id, "text": part, "link_preview_options": {"is_disabled": True}}
        if rich:
            payload.update(text=to_html(part), parse_mode="HTML")
        if reply_to and i == 0:
            payload["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        try:
            sent.append(((_call(token, "sendMessage", payload) or {}).get("result") or {}).get("message_id", 0))
        except Exception:
            if not rich:
                log.exception("telegram send failed")
                break
            try:   # formatting Telegram didn't accept: send the same words as plain text
                payload.pop("parse_mode", None)
                payload["text"] = part.replace("**", "")
                sent.append(((_call(token, "sendMessage", payload) or {}).get("result") or {}).get("message_id", 0))
            except Exception:
                log.exception("telegram send failed")
                break
    return sent


if __name__ == "__main__":  # manual re-run of the automatic setup
    from app.core.container import get_container
    print(bootstrap(get_container()))
