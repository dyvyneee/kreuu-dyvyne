# Putting KREUU online (no coding needed)

## FREE option (₦0, no card): Render + cron-job.org
1. Do steps 1 and 2 below (Gemini key + Discord bot).
2. render.com → sign up with GitHub (no card) → **New + → Blueprint** → pick **kreuu-dyvyne** → it reads
   `render.yaml`. Fill in the 6 boxes it asks for: Gemini key, Discord bot token, Application ID,
   Client Secret, and your Render address twice (`https://kreuu.onrender.com` and
   `https://kreuu.onrender.com/api/v1/discord/callback`; use the address Render shows you).
   Click **Apply**. The first build takes about 5 minutes.
3. Keep it awake: cron-job.org → free account → **Create cronjob** → URL
   `https://YOUR-RENDER-ADDRESS/health` → every **10 minutes** → Save.
   (Free Render apps fall asleep after 15 quiet minutes; this stops that, so the Discord bot stays online.)
4. Continue from step 4 below ("Add KREUU to a Discord server").

Free-tier limits: KREUU's memory resets when Render restarts the app (fine for demos), and Gemini's
free tier allows about 100 replies a day across the 5 models.

---

## Paid option (memory kept forever): Railway

You need 4 accounts: **Google AI Studio** (the brain), **Discord Developer Portal** (the bot),
**Railway** (the always-on computer that runs KREUU), and **Netlify** (the website).
Never paste keys or tokens into a chat. Only paste them into Railway's **Variables** page.

## 1. The brain: Gemini key
aistudio.google.com → **Get API key** → **Create API key** → pick the KREUU project → copy it.
Keep it on your clipboard for step 3.

## 2. The bot: Discord
1. discord.com/developers/applications → **New Application** → name it **KREUU** → Create.
2. **General Information**: upload the KREUU logo. Copy the **Application ID** (this is the Client ID).
3. **OAuth2**: click **Reset Secret** and copy the **Client Secret**.
4. **Bot** → **Reset Token** → copy the token. On the same page, turn ON **Message Content Intent** → Save.

## 3. The always-on computer: Railway
1. railway.com → sign in with GitHub → **New Project** → **Deploy from GitHub repo** → **kreuu-dyvyne**.
2. Click the new service → **Settings → Networking → Generate Domain**. Copy the address
   (it looks like `kreuu-dyvyne-production.up.railway.app`).
3. Right-click the service → **Attach volume** → mount path: `/data`. KREUU's memory lives here.
4. **Variables** → **Raw Editor** → paste this, then replace each `PASTE_...` part:

```
KREUU_AI_PROVIDER=openai
OPENAI_API_KEY=PASTE_YOUR_GEMINI_KEY
OPENAI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
KREUU_AI_MODEL=gemini-4-hydrogen
KREUU_AI_FALLBACK_MODELS=gemini-3.6-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-flash-lite-latest
KREUU_AI_TIMEOUT=90
KREUU_JWT_SECRET=PASTE_ANY_40_RANDOM_LETTERS_AND_NUMBERS
KREUU_PUBLIC_BASE_URL=https://PASTE_YOUR_RAILWAY_ADDRESS
KREUU_CORS_ORIGINS=*
DISCORD_BOT_TOKEN=PASTE_BOT_TOKEN
DISCORD_CLIENT_ID=PASTE_APPLICATION_ID
DISCORD_CLIENT_SECRET=PASTE_CLIENT_SECRET
DISCORD_REDIRECT_URI=https://PASTE_YOUR_RAILWAY_ADDRESS/api/v1/discord/callback
```
5. Save. Railway restarts KREUU by itself.
6. Optional: to use Telegram, add `TELEGRAM_BOT_TOKEN`, `TELEGRAM_BOT_USERNAME` (without `@`),
   and `TELEGRAM_WEBHOOK_SECRET`. The API registers its webhook automatically on startup.
   To receive account, waitlist, partnership, suggestion and group-setup notifications, also add
   `EMAIL_SMTP_HOST=smtp.resend.com`, `EMAIL_SMTP_PORT=465`, `EMAIL_SMTP_USERNAME=resend`,
   `EMAIL_SMTP_PASSWORD=<your Resend API key>`, `EMAIL_FROM=<verified sender address>`, and
   `KREUU_CONTACT_EMAIL=<your inbox>`. Verify the sender domain in Resend first.
7. Back in Discord's portal → **OAuth2 → Redirects → Add Redirect** → paste
   `https://YOUR_RAILWAY_ADDRESS/api/v1/discord/callback` → Save.

**Check it works:** open `https://YOUR_RAILWAY_ADDRESS/health` in your browser. It should say
`"status":"ok"` and `"ai_provider":"gemini"`.

## 4. Add KREUU to a Discord server
Open this in your browser (swap in your Application ID):
`https://discord.com/oauth2/authorize?client_id=YOUR_APPLICATION_ID&scope=bot+applications.commands&permissions=277562379328`
Pick your server → Authorize. Then type **@KREUU help** in any channel.

## 5. The website
Send Claude your Railway address. Claude connects the website to it and gives you a ready
`index.html`. Then on netlify.com → **Add new site → Deploy manually** → drag the folder that
holds `index.html` → done. Later, Claude can help point **kreuu.org** at it.

## If something breaks
Railway → your service → **Deployments → View logs**. Screenshot the red lines and send them to Claude.
