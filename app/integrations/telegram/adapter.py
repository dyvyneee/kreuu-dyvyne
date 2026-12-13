"""KREUU on Telegram (webhook mode).

1. Create a bot with @BotFather, put the token in TELEGRAM_BOT_TOKEN.
2. In @BotFather: /setprivacy -> Disable, so KREUU can read group messages for context.
3. Set a random TELEGRAM_WEBHOOK_SECRET. The API registers its webhook on startup.
"""
from __future__ import annotations

import json
import logging
import re
import sys
import urllib.request

from app.core.ai.types import Attachment, Message, now

MAX_FILE = 20 * 1024 * 1024  # Telegram bots can download files up to 20 MB

log = logging.getLogger("kreuu.telegram")
API = "https://api.telegram.org/bot{token}/{method}"


def _call(token: str, method: str, payload: dict) -> dict:
    req = urllib.request.Request(API.format(token=token, method=method), data=json.dumps(payload).encode(),
                                 headers={"content-type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode())


def register_webhook(token: str, base_url: str, secret: str) -> dict:
    if not token or not secret:
        raise ValueError("Telegram bot token and webhook secret are required")
    if not base_url.startswith("https://"):
        raise ValueError("Telegram webhook requires a public HTTPS URL")
    url = f"{base_url.rstrip('/')}/webhooks/telegram/{secret}"
    return _call(token, "setWebhook", {"url": url, "allowed_updates": ["message", "my_chat_member"]})


def to_message(update: dict, bot_username: str = "", token: str = "") -> Message | None:
    m = update.get("message") or update.get("edited_message")
    if not m or not ("text" in m or "caption" in m or "document" in m or "photo" in m):
        return None
    chat, sender = m["chat"], m.get("from", {})
    text = m.get("text") or m.get("caption") or ""
    attachments = _attachments(m, token) if token else []
    if not text and not attachments:
        return None
    if bot_username:
        text = re.sub(rf"@{re.escape(bot_username)}\b", "@KREUU", text, flags=re.I)
    replied = m.get("reply_to_message") or {}
    reply_to = replied.get("from", {})
    return Message(
        platform="telegram", group_id=str(chat["id"]), author_id=str(sender.get("id", "")),
        author_name=sender.get("first_name") or sender.get("username") or "Someone",
        text=text, message_id=f"tg-{chat['id']}-{m['message_id']}", is_bot=bool(sender.get("is_bot")),
        replies_to_bot=bool(reply_to.get("is_bot")) and (not bot_username or reply_to.get("username") == bot_username),
        is_direct=chat.get("type") == "private", ts=int(m.get("date") or now()),
        attachments=attachments, reply_to_text=(replied.get("text") or replied.get("caption") or "")[:2000],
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
    return sent


START = re.compile(r"^/start(?:@\w+)?(?:\s+([a-f0-9]{8,16}))?\s*$", re.I)


def handle_update(update: dict, container) -> None:
    token = container.settings.telegram_bot_token
    if not token:
        return
    # KREUU was added to a group (without a setup code): say hello.
    member = update.get("my_chat_member")
    if member and member.get("new_chat_member", {}).get("status") in ("member", "administrator") \
            and member.get("old_chat_member", {}).get("status") in ("left", "kicked"):
        chat = member["chat"]
        _send(token, chat["id"], "Hi everyone 👋 I'm KREUU, your group's AI teammate. "
                                 "Mention @KREUU any time, or say “@KREUU help” to see what I can do.")
        return
    msg = to_message(update, container.settings.telegram_bot_username, token)
    if not msg:
        return
    m = START.match(msg.text.strip())
    if m:
        _handle_start(container, msg, m.group(1))
        return
    if msg.is_direct is False and not container.engine.is_called(msg) and msg.attachments and not msg.text:
        container.engine.receive(msg)  # remember shared files quietly
        return
    _call_safe(token, "sendChatAction", {"chat_id": int(msg.group_id), "action": "typing"}) \
        if container.engine.is_called(msg) else None
    reply = container.engine.receive(msg)
    if reply:
        _send(token, int(msg.group_id), _render(reply), reply_to=int(msg.message_id.rsplit("-", 1)[-1]))


def _handle_start(container, msg: Message, code: str | None) -> None:
    from app.core.ai import personas
    token = container.settings.telegram_bot_token
    if not code:
        _send(token, int(msg.group_id), "Hi! I'm KREUU 👋 Add me to a group and mention @KREUU. "
                                        "Set me up at kreuu.org for your own personality and settings.")
        return
    title = ((container.store.get_setup(code) or {}).get("data") or {}).get("group_name", "")
    try:
        s = container.website.connect_group(code, msg.group_key, title)
    except ValueError as exc:
        _send(token, int(msg.group_id), str(exc))
        return
    p = personas.get(s.persona)
    _send(token, int(msg.group_id), f"Connected ✅ Hi everyone, I'm KREUU {p.emoji} {p.name}: {p.tagline}.\n"
                                    "Mention @KREUU any time, or say “@KREUU help” to see what I can do.")


def _call_safe(token: str, method: str, payload: dict) -> None:
    try:
        _call(token, method, payload)
    except Exception:
        pass


def _render(reply) -> str:
    from app.core.ai import personas
    p = personas.get(reply.persona)
    head = f"{p.emoji} " if reply.persona != "guide" else ""
    return head + reply.text.replace("**", "")


def _send(token: str, chat_id: int, text: str, reply_to: int | None = None) -> None:
    for i in range(0, len(text), 4000):
        payload = {"chat_id": chat_id, "text": text[i:i + 4000]}
        if reply_to and i == 0:
            payload["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        try:
            _call(token, "sendMessage", payload)
        except Exception:
            log.exception("telegram send failed")
            break


if __name__ == "__main__":  # register webhook
    from app.core.container import get_container
    c = get_container()
    base = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else c.settings.public_base_url
    print(register_webhook(c.settings.telegram_bot_token, base, c.settings.telegram_webhook_secret))
