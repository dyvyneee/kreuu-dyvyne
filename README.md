# KREUU

*Dyvyne's own build of KREUU: an AI teammate that lives in your group chat.*

**Putting it online? Read [DEPLOY.md](DEPLOY.md). It needs no coding.**

The first working version of **KREUU Core**: the AI teammate that lives in a group chat.
Mention `@KREUU` in Discord and it answers using what the group has said. It also
summarises, challenges ideas, saves decisions and tracks who is doing what.
Each group's memory stays inside that group. Creating a live setup link requires a KREUU account;
connected groups are saved to that account, and a platform group can only be claimed once.

One engine powers every surface: the Discord bot, the Telegram adapter, the
website's setup flow and the dashboard's *Ask KREUU* form. That is the KREUU
architecture: **Core** (the brain), **Connect** (Discord/Telegram/Slack) and later
**Messenger** all call the same `KreuuEngine`.

```
Discord / Telegram / Website / Dashboard
              │  (adapters turn events into a Message)
              ▼
        KreuuEngine.receive(message)
   ┌──────────┼───────────────────────────────┐
   │ store message (group-scoped)             │
   │ should KREUU speak? (mention/reply/DM)   │
   │ what task? (summarise, challenge, log…)  │
   │ context = recent chat + decisions + setup│
   │ model call (Claude / OpenAI / demo)      │
   │ save decisions & action items            │
   └──────────┼───────────────────────────────┘
              ▼
            Reply
```

## A brain built for group chats

| Ability | How it works | Inspired by |
|---|---|---|
| **Long memory: 3,000+ messages, 90 days** | Recent chat word for word, dated *memory notes* that condense older chat (≈250 messages each), and full-text search (BM25) that recalls the exact older messages a question needs. Raw messages older than 90 days are deleted; their notes stay. | Slack AI recaps and search answers |
| **Personal catch-up** | “@KREUU what did I miss?” summarises only what happened since *you* last spoke. | Meta AI “summarise unread” in WhatsApp groups |
| **Recaps of any period** | “recap this week / last 30 days / since Monday”. Thousands of messages are summarised in chunks, then combined. | Slack AI channel recaps |
| **Search the past** | “when did we talk about pricing?”, “who suggested the purple logo?”, answered with dates and names. | Slack AI search |
| **Live news and current facts** | “latest news on the naira”: a briefing with numbered sources. Questions about today, prices, scores or elections trigger a live lookup automatically. Free sources (Google News, BBC, Wikipedia), or Google Search through Gemini when billing is on (`KREUU_WEB_SEARCH=gemini`), or Tavily (`TAVILY_API_KEY`). | Meta AI and ChatGPT search |
| **Reads links** | Paste a link and mention KREUU, or reply to a message that has one. Articles, PDFs and Word files online. Private-network links are refused. | ChatGPT group chats |
| **Reads documents** | PDF, Word, PowerPoint, Excel, CSV and text, shared on Discord or Telegram. Every shared file is remembered, so “what was the deadline in that proposal?” works days later. | Copilot, Poe file bots |
| **Sees images** | Photos, screenshots and notices, read by the AI model's vision. | Meta AI, ChatGPT |
| **Speaks your language** | Always replies in the language of the message that called it: English, Pidgin, Yoruba, Igbo, Hausa, French, Arabic… and translates on request. | Meta AI multilingual |
| **Reminders** | “remind us Thursday 8pm to rehearse”. KREUU posts it in the channel on time. | Slack /remind |
| **Reads old history (Discord)** | “@KREUU read our old messages” or `/read-history` loads the last 90 days (up to 3,000 messages) into memory. Telegram doesn't let bots read history from before they joined. | — |

## Personalities

| | Personality | Vibe | Speaks up unprompted |
|---|---|---|---|
| 🧭 | Guide (default) | Calm, clear, brings everyone along | sometimes |
| ⚔️ | Challenger | Kindly finds the weak spots early | sometimes |
| 🌻 | Hype | Warm, encouraging, keeps the energy up | often |
| 🔬 | Researcher | Facts first, careful and structured | rarely |
| 📝 | Scribe | Quiet note-taker; **saves decisions automatically** | rarely |
| 🎯 | Coach | Keeps the group accountable to goals and deadlines | sometimes |
| 🇳🇬 | Naija Padi | Friendly Nigerian vibe, light Pidgin, still sharp | often |

- Pick one on the website, or in chat: `@KREUU be the scribe` · `/personality` on Discord.
- One-off: `@KREUU ask the researcher what our options are`.
- **Panel:** `@KREUU panel: should we launch on Discord first?` The Researcher gives the
  facts, the Challenger pokes holes, and the Guide gives a verdict, like the multi-agent idea in the brief.
- On Discord, each personality posts with **its own name and avatar** (KREUU · Challenger…).
  This needs the "Manage Webhooks" permission and an https `KREUU_PUBLIC_BASE_URL`.

## Talking without being mentioned (smart mode)

New groups start in **smart mode**. KREUU listens and joins in only when it clearly helps:
an open question nobody answered, someone stuck or confused, the group going in circles, or
a decision being made. Every chime-in passes three checks:

1. **Cooldowns:** enough time and messages since KREUU last spoke. Each personality has its own pace.
2. **Trigger score:** the message has to look like a question, confusion or a decision ("lol" never counts).
3. **AI gate:** the model is asked "would a short contribution clearly help right now?" and must say yes.

Switch modes any time: `@KREUU be quiet` (mention only) · `@KREUU jump in when useful` (smart)
· `@KREUU reply to everything` · or `/mode` on Discord.

## Links that feel premium

`POST /api/v1/setups` returns:

- **`link`**: a branded KREUU page (`/connect/<id>`) showing the group's personality and avatar,
  **Add to Discord** and **Add to Telegram** buttons, a QR code for phones, and a live status
  that turns green with confetti the moment KREUU joins.
- **`discord_url`**: Discord's "Add to server" screen. After it, Discord returns to `/api/v1/discord/callback`;
  with `DISCORD_CLIENT_SECRET` set, KREUU confirms the real server with Discord before applying settings.
- **`telegram_url`**: `t.me/<bot>?startgroup=<id>`. Telegram asks which group, KREUU joins, and
  the settings apply automatically.
- **Fallback:** typing `@KREUU connect <code>` in any group links it (or `/connect` on Discord).
- Short links: `/go/<id>/discord`, `/go/<id>/telegram`. Links expire after 14 days, and a code can't be used to take over another group.

## What it can do today

| In the chat | What happens |
|---|---|
| `@KREUU anything` | Answers using the recent conversation |
| `@KREUU catch me up` | Summary: topics, decisions, open questions |
| `@KREUU poke holes in this` | Top 3 risks, each with a cheap test |
| `@KREUU brainstorm …` | 5 to 7 ideas that build on the chat |
| `@KREUU log that` | Finds the decision just agreed and saves it |
| `@KREUU decision: we launch 11 Dec` | Saves exactly that |
| `@KREUU what have we decided?` | Lists saved decisions |
| `@KREUU action items` | Pulls "I'll do X by Friday" into a task list |
| `@KREUU forget decision 2` / `forget everything` | Deletes memory |
| `@KREUU help` | Shows the commands |
| `@KREUU personalities` / `be the coach` | Lists or switches personality |
| `@KREUU panel: …` | Researcher + Challenger + Guide verdict |
| `@KREUU be quiet` / `jump in when useful` | Changes when KREUU speaks |
| `@KREUU connect <code>` | Applies a website setup to this group |

Group settings chosen on the website (personality, when it speaks, memory on/off,
what it helps with) are applied as soon as KREUU joins the server.

## Run it in 2 minutes (no Discord needed)

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env            # add ANTHROPIC_API_KEY for real answers; empty = demo mode
python -m scripts.chat          # talk to KREUU as a whole group in your terminal
```

Type as different people: `Amara: I think we launch Friday`, `Chidi: let's launch Friday`,
`Amara: @KREUU log that`.

## Live tests with real AI

`docs/live-test-memory-docs-languages.txt`: 700 messages over 58 days, then KREUU recalls the
hackathon venue from 8 weeks back with the date, the pricing decision, and who mentioned Paystack.
It also reads a sponsorship PDF (with page numbers) and a photo of a notice, answers in Yoruba,
Pidgin and French, and sets a reminder.

### First live test (7 Dec 2026)

Tested end to end with Gemini (free tier) on a 4-person group chat. The full transcript is in
`docs/live-test-gemini.txt`. KREUU jumped in unprompted when the group was stuck, logged the
decision, pulled action items with owners and dates, switched to Naija Padi, ran the 3-voice
panel, and the Scribe auto-saved a decision. Gemini's free tier allows about 20 requests a day
per model, so `KREUU_AI_FALLBACK_MODELS` switches to the next free model when one runs out.

## Put it in Discord

1. Go to <https://discord.com/developers/applications> → **New Application** → name it KREUU.
2. **Bot** → Reset Token → paste into `DISCORD_BOT_TOKEN`. Turn on **Message Content Intent**.
3. **OAuth2** → copy the Client ID and Client Secret into `DISCORD_CLIENT_ID` / `DISCORD_CLIENT_SECRET`.
   Under Redirects add `https://<your-api>/api/v1/discord/callback` (same value in `DISCORD_REDIRECT_URI`).
4. Add the bot to a test server. Open this link in a browser, with your client ID:
   `https://discord.com/oauth2/authorize?client_id=YOUR_ID&scope=bot+applications.commands&permissions=277562379328`
5. Run the bot: `python -m app.integrations.discord.bot`, then type `@KREUU help` in the server.
   Slash commands (`/personality`, `/mode`, `/summary`, `/decisions`, `/panel`, `/connect`, `/kreuu-help`)
   can take a few minutes to appear the first time.

## Put it in Telegram

1. Message **@BotFather** → `/newbot` → copy the token into `TELEGRAM_BOT_TOKEN` and the
   username (without @) into `TELEGRAM_BOT_USERNAME`.
2. In @BotFather: `/setprivacy` → your bot → **Disable** (so it can read the group for context and smart mode).
3. Set `TELEGRAM_WEBHOOK_SECRET` to a random secret in your hosting provider and deploy the API.
   The API registers the webhook automatically on startup; make sure its public URL is HTTPS.

## Run the API (website + dashboard)

```bash
uvicorn app.main:app --reload     # http://localhost:8000/docs for interactive docs
```

### Accounts, group history and email alerts

Visitors create an account or sign in before generating a live setup link. The account dashboard
shows its connected Discord servers and Telegram groups. A connected platform group can only be
claimed by one account, and group memory endpoints are restricted to that account.

To receive alerts for new accounts, waitlist entries, partnership requests, suggestions and group
setups, configure Resend SMTP in Railway (or your hosting provider):

| Variable | Value |
|---|---|
| `EMAIL_SMTP_HOST` | `smtp.resend.com` |
| `EMAIL_SMTP_PORT` | `465` |
| `EMAIL_SMTP_USERNAME` | `resend` |
| `EMAIL_SMTP_PASSWORD` | Your Resend API key |
| `EMAIL_FROM` | A sender address verified in Resend, e.g. `KREUU <hello@your-domain.com>` |
| `KREUU_CONTACT_EMAIL` | The inbox that should receive alerts |

Verify the sender domain in Resend before expecting delivery. Missing or rejected SMTP settings are
reported in the Railway service logs; submissions remain saved in the database. Email verification
and password-reset emails are not implemented yet, so users should keep their password safe.

Connect the website: in `frontend/index.html`, set `KREUU_CONFIG.API_BASE` to the API URL
(e.g. `https://api.kreuu.org`). The waitlist, partner and suggestion forms then save to the
database, and signed-in users can create real Discord/Telegram setup links. Discord redirects back to
`/api/v1/discord/callback` and KREUU applies that group's settings. For this step,
add the callback URL under OAuth2 → Redirects and set `DISCORD_REDIRECT_URI`.

| Endpoint | Used by |
|---|---|
| `POST /api/v1/waitlist` · `/partners` · `/feedback` | Website forms |
| `POST /api/v1/setups` → `{setup_id, link}` | Website "get your link" |
| `GET /api/v1/discord/callback` | Discord, after "Add to server" |
| `POST /auth/register` · `/auth/login` · `GET /me` · `PATCH /me/preferences` | Dashboard (MVP doc §8) |
| `POST /assistant/requests` | Dashboard *Ask KREUU* form |
| `GET /groups/{key}/decisions` · `/action-items` | Dashboard |
| `POST /webhooks/telegram/{secret}` | Telegram |
| `GET /health` | Monitoring |

Every error response looks like `{"error": "Human-readable message"}`, which the website shows as-is.

## Everything at once (Docker)

```bash
cp .env.example .env   # fill it in
docker compose up --build    # API + Discord bot + PostgreSQL
```

## Tests

```bash
pytest -q
```

62 tests cover:
- the real FastAPI app end to end: forms, setup, connect page, redirects, callback, avatars, auth and CORS;
- personalities, smart mode (triggers, cooldowns, quiet mode), the panel, and Scribe auto-logging;
- connect codes, including the hijack guard;
- group isolation, decision memory, action items and forgetting;
- provider request formats and failure handling.

## Not done yet (honest list)

- Slack adapter (Express's folder is ready for it).
- Live testing with a real AI key and a real Discord/Telegram bot token. Everything else is tested; those need your keys.
- Web research with live sources; KREUU says so when facts may be out of date.
- Password reset emails (needs the kreuu.org mailbox).
- Checking group membership before the dashboard shows a group's decisions.

