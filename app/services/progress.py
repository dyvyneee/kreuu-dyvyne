"""A group's decisions and action items as a clean progress report: in chat, in "My groups",
and as an optional read-only page the group's owner can share or save as PDF."""
from __future__ import annotations

import html
import time
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _day(ts: int, tz: str = "Africa/Lagos") -> str:
    try:
        return datetime.fromtimestamp(ts, ZoneInfo(tz or "Africa/Lagos")).strftime("%-d %b %Y")
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return time.strftime("%d %b %Y", time.gmtime(ts))


def build(store, group_key: str, name: str = "") -> dict:
    """Everything the report shows, as plain data (also what the dashboard receives)."""
    s = store.get_settings(group_key)
    tz = s.timezone or "Africa/Lagos"
    store.confirm_decisions(group_key, older_than=int(time.time()) - 6 * 3600)   # nobody objected: saved
    all_d = store.decisions(group_key, include_inactive=True)
    active = [d for d in all_d if d.active]
    replaced = [d for d in all_d if not d.active]
    items = store.action_items(group_key)
    return {
        "name": name or s.group_name or "Your group",
        "updated": _day(int(time.time()), tz),
        "decisions": [{"text": d.text, "by": d.decided_by, "day": _day(d.ts, tz), "pending": not d.confirmed}
                      for d in reversed(active)],
        "replaced": [{"text": d.text, "by": d.decided_by, "day": _day(d.ts, tz)} for d in reversed(replaced)],
        "open": [{"task": a.task, "owner": a.owner, "due": a.due} for a in items if not a.done],
        "done": [{"task": a.task, "owner": a.owner} for a in items if a.done],
    }


def to_text(p: dict, bot_name: str = "KREUU") -> str:
    """The chat version: short enough for a phone, complete enough to paste into a doc."""
    out = [f"📋 Progress report · {p['name']} · {p['updated']}", ""]
    out.append(f"✅ Decisions ({len(p['decisions'])})")
    out += [f"{i}. {d['text']}" + (f" ({d['by']}, {d['day']})" if d['by'] else f" ({d['day']})")
            + (" ⏳ waiting for ✅" if d.get("pending") else "") for i, d in enumerate(p["decisions"], 1)] or [f"None yet. Agree on something and say “@{bot_name} log that”."]
    out += ["", f"📝 To do ({len(p['open'])})"]
    out += [f"• {a['task']}" + (f" → {a['owner']}" if a['owner'] else "") + (f" (due {a['due']})" if a['due'] else "")
            for a in p["open"]] or [f"Nothing open. Ask “@{bot_name} action items” after a planning chat."]
    if p["done"]:
        out += ["", f"✔️ Done ({len(p['done'])})"] + [f"• {a['task']}" for a in p["done"][:10]]
    if p["replaced"]:
        out += ["", "↩️ Changed decisions"] + [f"• {d['text']}" for d in p["replaced"][:5]]
    return "\n".join(out)


def to_markdown(p: dict) -> str:
    md = [f"# {p['name']}: decisions & progress", f"_Updated {p['updated']} · made with KREUU_", "", "## Decisions"]
    md += [f"{i}. **{d['text']}**" + (f" (by {d['by']}, {d['day']})" if d['by'] else f" ({d['day']})")
           + (" (waiting for the group's ✅)" if d.get("pending") else "") for i, d in enumerate(p["decisions"], 1)] or ["No decisions saved yet."]
    md += ["", "## To do"] + ([f"- [ ] {a['task']}" + (f" (owner: {a['owner']})" if a['owner'] else "")
                               + (f" (due {a['due']})" if a['due'] else "") for a in p["open"]] or ["Nothing open."])
    if p["done"]:
        md += ["", "## Done"] + [f"- [x] {a['task']}" for a in p["done"]]
    if p["replaced"]:
        md += ["", "## Changed decisions"] + [f"- ~~{d['text']}~~ ({d['day']})" for d in p["replaced"]]
    return "\n".join(md) + "\n"


def to_page(p: dict) -> str:
    """The read-only share page: clean, printable (Save as PDF), not indexed by search engines."""
    e = html.escape
    dec = "".join(f"<li><b>{e(d['text'])}</b><span>{e(d['by'] + ' · ' if d['by'] else '')}{e(d['day'])}"
                  f"{' · waiting for the group’s ✅' if d.get('pending') else ''}</span></li>"
                  for d in p["decisions"]) or "<li class='none'>No decisions saved yet.</li>"
    todo = "".join(f"<li><i></i><b>{e(a['task'])}</b><span>{e(a['owner'])}{e(' · due ' + a['due'] if a['due'] else '')}</span></li>"
                   for a in p["open"]) or "<li class='none'>Nothing open.</li>"
    done = "".join(f"<li class='done'><i>✓</i><b>{e(a['task'])}</b><span>{e(a['owner'])}</span></li>" for a in p["done"])
    old = "".join(f"<li><s>{e(d['text'])}</s><span>{e(d['day'])}</span></li>" for d in p["replaced"])
    md = e(to_markdown(p))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow"><title>{e(p['name'])}: decisions &amp; progress · KREUU</title>
<link rel="icon" href="/favicon.ico"><link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource-variable/unbounded/index.css">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@fontsource-variable/geist/index.css">
<style>*{{box-sizing:border-box}}body{{margin:0;background:#F4FBEA;color:#17162F;font:16px/1.55 'Geist Variable',system-ui,sans-serif}}
main{{max-width:760px;margin:0 auto;padding:40px 20px 80px}}h1{{font:600 clamp(1.6rem,5vw,2.4rem)/1.1 'Unbounded Variable',sans-serif;letter-spacing:-.03em;margin:0 0 6px}}
.meta{{color:#5E6656;margin:0 0 26px}}section{{background:#fff;border-radius:20px;padding:22px 24px;margin:0 0 16px;box-shadow:0 0 0 1px #E3EBD8}}
h2{{font:600 1.05rem 'Unbounded Variable',sans-serif;margin:0 0 12px}}ol,ul{{margin:0;padding-left:20px}}li{{margin:0 0 10px}}li span{{display:block;color:#6B7462;font-size:.88rem}}
ul.todo{{list-style:none;padding:0}}ul.todo li{{display:grid;grid-template-columns:22px 1fr;column-gap:8px}}ul.todo li span{{grid-column:2}}
ul.todo i{{width:16px;height:16px;border:2px solid #9DB58A;border-radius:5px;margin-top:4px;font-style:normal;font-size:12px;line-height:12px;text-align:center}}
.done b{{color:#6B7462;text-decoration:line-through}}.done i{{background:#2F5D24;border-color:#2F5D24;color:#fff}}.none{{color:#6B7462;list-style:none}}
s{{color:#8A8F80}}.bar{{display:flex;gap:10px;flex-wrap:wrap;margin:0 0 22px}}button,a.b{{font:600 .92rem 'Geist Variable';border:0;border-radius:11px;padding:10px 16px;cursor:pointer;background:#17162F;color:#C8F270;text-decoration:none}}
button.l{{background:#fff;color:#17162F;box-shadow:0 0 0 1px #D7E3C6}}footer{{color:#6B7462;font-size:.88rem;margin-top:26px}}footer a{{color:#2F5D24}}
@media print{{.bar,footer a.b{{display:none}}body{{background:#fff}}section{{box-shadow:none;border:1px solid #ddd}}}}</style></head>
<body><main><h1>{e(p['name'])}</h1><p class="meta">Decisions &amp; progress · updated {e(p['updated'])}</p>
<div class="bar"><button onclick="print()">Save as PDF / print</button><button class="l" id="cp">Copy for Notion or Google Docs</button></div>
<section><h2>Decisions ({len(p['decisions'])})</h2><ol>{dec}</ol></section>
<section><h2>To do ({len(p['open'])})</h2><ul class="todo">{todo}</ul></section>
{f"<section><h2>Done ({len(p['done'])})</h2><ul class='todo'>{done}</ul></section>" if done else ""}
{f"<section><h2>Changed decisions</h2><ul>{old}</ul></section>" if old else ""}
<footer>Kept by <b>KREUU</b>, the AI teammate for your group chat. <a href="/">Add KREUU to your group</a></footer></main>
<textarea id="md" hidden>{md}</textarea>
<script>document.getElementById('cp').onclick=async e=>{{const t=document.getElementById('md').value;try{{await navigator.clipboard.writeText(t);e.target.textContent='Copied ✓'}}catch(_){{e.target.textContent='Select & copy failed'}}}};</script>
</body></html>"""
