"""Talk to KREUU as a whole group, right in your terminal. No Discord needed.

    python -m scripts.chat

Type messages as  Name: text   (e.g.  Amara: @KREUU catch me up)
/group <name>  switch group (memory is separate per group)    /quit  exit
/file <path> [message]  share a document or image (e.g. /file notes.pdf @KREUU summarise this)
Uses the real AI if ANTHROPIC_API_KEY or OPENAI_API_KEY is set in .env, otherwise demo mode.
"""
from __future__ import annotations

import re
import sys

from app.core.ai.types import Message
from app.core.container import get_container


def main() -> None:
    c = get_container()
    group = "demo-group"
    speaker = "You"
    print(f"KREUU terminal chat · AI: {c.engine.provider.name} · group: {group}")
    print("Write as  Name: message  ·  mention @KREUU to call it  ·  /group <name>  ·  /quit\n")
    while True:
        try:
            line = input(f"[{group}] {speaker}> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        if line in ("/quit", "/exit"):
            break
        if line.startswith("/group"):
            group = line.split(maxsplit=1)[1] if " " in line else group
            print(f"   switched to group: {group}")
            continue
        attachments = []
        if line.startswith("/file "):
            from pathlib import Path
            from app.core.ai.types import Attachment
            import mimetypes
            parts = line.split(maxsplit=2)
            path = Path(parts[1]).expanduser()
            if not path.exists():
                print("   file not found:", path)
                continue
            attachments = [Attachment(name=path.name, mime=mimetypes.guess_type(path.name)[0] or "",
                                      data=path.read_bytes())]
            line = parts[2] if len(parts) > 2 else f"{speaker}: shared {path.name}"
        m = re.match(r"^([A-Za-z][\w .'-]{0,30}):\s*(.+)$", line)
        if m:
            speaker, text = m.group(1).strip(), m.group(2)
        else:
            text = line
        reply = c.engine.receive(Message(platform="cli", group_id=group, author_id=speaker.lower(),
                                         author_name=speaker, text=text, attachments=attachments))
        if reply:
            print("\n🤖 KREUU: " + reply.text.replace("\n", "\n          ") + "\n")
    sys.exit(0)


if __name__ == "__main__":
    main()
