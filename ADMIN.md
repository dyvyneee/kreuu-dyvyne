# KREUU admin guide (for Dyvyne)

Everything here is done on Railway, under your project, in the **kreuu-dyvyne** service. Never paste keys or passwords into a chat. Only paste them into Railway's Variables page.

## 1. The private team site (see 6d for the full version)

Railway, then kreuu-dyvyne, then **Variables**, then **New Variable**:

| Name | Value |
|---|---|
| `KREUU_ADMIN_KEY` | A long password only you know (at least 20 characters). |

After Railway redeploys, open **/admin** on your site (for example `https://kreuu-dyvyne-production.up.railway.app/admin`) and enter that password. You'll see:

- Waitlist sign-ups
- Group setups (people who used "Add KREUU to your group")
- Feedback and reviews, with star ratings
- Support escalations (help-chat conversations KREUU couldn't solve)
- Partner requests and accounts
- Every group KREUU is in, and how many AI replies it used today

Each tab has a **Download CSV** button that opens in Excel or Google Sheets.

## 2. Email (sign-in codes, "KREUU joined" emails, team alerts)

**Railway blocks normal mail-server (SMTP) sending on Free, Trial and Hobby plans.** `SMTP_PASSWORD` alone looks "on" but nothing arrives. KREUU sends through an email service's web API instead, still from hello@kreuu.org. Pick one.

**Option A: Brevo (quickest, 300 emails a day free)**
1. Sign up free at brevo.com.
2. Go to **Senders, Domains & Dedicated IPs**, then **Senders**, and add `hello@kreuu.org`. Click the link Brevo emails to that inbox.
3. For better delivery (fewer emails in spam), also go to **Domains** and add `kreuu.org`. Send the DNS records Brevo shows to whoever manages kreuu.org's Cloudflare.
4. Go to **SMTP & API**, then **API Keys**, and create a key.
5. In Railway Variables, set `BREVO_API_KEY` to that key.

**Option B: Resend (100 a day free, cleanest emails, needs DNS first)**
1. Sign up at resend.com, then go to **Domains** and add `kreuu.org`.
2. Send the 3–4 DNS records it shows to whoever manages kreuu.org's Cloudflare (DNS only, grey cloud). Wait until Resend says **Verified**.
3. Go to **API Keys**, create one, and set `RESEND_API_KEY` in Railway.

Then open `/health`. `"email"` should say `on (Brevo API)` or `on (Resend API)`. After the first email goes out it adds "last email sent OK". If something's wrong it says why (for example "the sending address isn't verified yet"). The team site shows the same.

If a code can't be sent, the website now says so and asks the person to try again, instead of pretending it worked.

Optional: `KREUU_NOTIFY_EMAIL` sends team alerts to a different inbox, and `KREUU_EMAIL_FROM` changes the "from" address (it must be verified with the email service).

## 3. Add each sign-up to a Google Sheet (optional)

1. Create a Google Sheet called "KREUU sign-ups".
2. Click **Extensions**, then **Apps Script**, delete what's there, and paste:

```javascript
function doPost(e) {
  const d = JSON.parse(e.postData.contents);
  const book = SpreadsheetApp.getActive();
  const sh = book.getSheetByName(d.kind) || book.insertSheet(d.kind);
  if (sh.getLastRow() === 0) sh.appendRow(Object.keys(d));
  const head = sh.getRange(1, 1, 1, sh.getLastColumn()).getValues()[0];
  Object.keys(d).forEach(k => { if (!head.includes(k)) { head.push(k); sh.getRange(1, head.length).setValue(k); } });
  sh.appendRow(head.map(k => d[k] ?? ''));
  return ContentService.createTextOutput('ok');
}
```

3. Click **Deploy**, then **New deployment**, choose type **Web app**, set "Who has access" to **Anyone**, then **Deploy**. Allow the permissions it asks for.
4. Copy the Web app URL and add it on Railway:

| Name | Value |
|---|---|
| `SHEETS_WEBHOOK_URL` | The Web app URL you copied. |

Each type of sign-up (waitlist, setup, feedback, support…) gets its own tab.

## 4. Keep your data when Railway redeploys (important)

Without a volume, sign-ups and group memory are wiped on every deploy.

Railway, then kreuu-dyvyne, then right-click the service (or the **+** button), then **Add Volume**, and set the mount path to **`/data`**.

Check it worked: open `/health`. `"storage"` should say `"persistent"`. The admin page shows a red warning while it isn't.

## 5. Daily limit per group (saves AI credits)

Default: **80 AI replies per group per day**. A "panel" answer counts as 3. Help, settings and forgetting are free. When a group hits the limit, KREUU says so once and stays quiet until midnight in that group's time zone.

To change it, set `KREUU_DAILY_GROUP_LIMIT` (for example `150`). The website help chat allows 30 questions per visitor per day (`KREUU_SUPPORT_DAILY_LIMIT`).

**Spam protection.** On top of the daily limit, each person can send KREUU **6 requests a minute** and each group **20 a minute**. Sending the same request twice in a row is ignored. When someone goes over, KREUU tells them to slow down once, then stays quiet until the minute is up. Change these with `KREUU_SPAM_USER_PER_MIN` and `KREUU_SPAM_GROUP_PER_MIN`.

## 5b. What KREUU keeps, and for how long

- Chat that KREUU remembers is deleted after **90 days** in every group, on Discord and Telegram (`KREUU_RETENTION_DAYS`). A clean-up runs every hour.
- When KREUU is **removed** from a server or group, everything about that group is deleted **30 days** later (`KREUU_REMOVED_GROUP_DAYS`). Adding KREUU back before then cancels it. The admin page's **Removed groups** tab shows each group and its deletion date.
- On Discord, `/read-history` lets KREUU read back up to 3,000 older messages. Telegram doesn't allow bots to read messages sent before they joined, so there KREUU remembers from the moment it's added.

## 5c. "My groups" (the people's dashboard)

Everyone who sets KREUU up can change its settings later at **/#/dashboard** ("My groups" in the menu): personality, when it replies, reply length, language, time zone, notes, and clearing its memory. The browser they used remembers their groups. On another device they sign in with a **6-digit code** emailed to their setup address (it works for 10 minutes and once only, and 5 wrong tries cancel it). This needs email (step 2) to be switched on. No passwords: only the person with the link, or the email inbox, can change a group.

## 6. Telegram

**If `/health` shows `telegram: error … 401 Unauthorized`, Telegram is rejecting the token.** The bot then can't receive anything, including being added to groups, so it can't announce itself. To fix it:
1. Open **@BotFather**, send `/mybots`, choose your bot, then **API Token**. If you're not sure the token is current, tap **Revoke current token** to get a fresh one.
2. Copy the token (it looks like `1234567890:AAH…`, a number, a colon, then letters).
3. In Railway's Variables, set `TELEGRAM_BOT_TOKEN` to exactly that: no spaces, no quotes, no `bot` in front.
4. After Railway redeploys, `/health` should say `online as @yourbot · webhook registered`.

With `TELEGRAM_BOT_TOKEN` set, the server now connects itself to Telegram on every start. It registers the webhook (with a secret, so only Telegram can call it) and the `/` commands menu. Check `/health`: the `"telegram"` line says whether it's connected.

For KREUU to see all group messages (needed for catch-ups and smart chime-in), open **@BotFather**, then `/mybots`, then your bot, then **Bot Settings**, then **Group Privacy**, then **Turn off**. After changing this, remove and re-add the bot to existing groups.

## 6b. Discord: make the website know when KREUU joins (important)

Without this, Discord never sends people back to KREUU after "Add to server", so the website can't tell which server KREUU joined (they'd have to type `@KREUU connect <code>`).

1. Go to discord.com/developers/applications, then your KREUU app, then **OAuth2**.
2. Under **Redirects**, add `https://kreuu-dyvyne-production.up.railway.app/api/v1/discord/callback` (after the move to kreuu.org, add `https://kreuu.org/api/v1/discord/callback` too). Save.
3. On the same page, copy the **Client Secret** (Reset Secret if you've never seen it).
4. In Railway Variables, set:
   - `DISCORD_REDIRECT_URI` to the exact URL from step 2
   - `DISCORD_CLIENT_SECRET` to the secret from step 3
5. `/health` should then say `"discord_connect": "automatic (Discord confirms the server and who added KREUU)"`.

Discord then confirms which server KREUU joined and which Discord account added it, using that person's own Discord login. They must already have "Manage Server" permission there, and Discord checks that. The owner's dashboard updates by itself, and they get an email.

## 6c. Accounts, codes and the "different emails" question

- Setting KREUU up, and signing in to **My groups**, need a 6-digit code sent to the person's email (10 minutes, one use, 5 tries). People stay signed in for 30 days on that device. Only hashes of codes and sessions are stored.
- A group belongs to the **KREUU account (verified email)** that made its setup link. The **Discord or Telegram account that adds KREUU can use any email**, because Discord or Telegram verifies that person themselves. KREUU records who it was ("Added by …") and shows it to the owner and on the team site.
- One setup link works for one group only. If another account tries to link a group that someone else already manages, it's refused. The same person setting it up again is fine.
- To switch verification off for testing only: `KREUU_REQUIRE_VERIFIED_EMAIL=0`.

## 6d. The team site (admin.kreuu.org)

A separate private site for the KREUU team: users, groups (owner, who added it, status, today's usage), complaints (reply, mark resolved), reviews, waitlist, partners, removed groups, and an activity log of everything the team does there.

1. In Railway Variables, set `KREUU_ADMIN_EMAILS` to the team's emails, separated by commas (for example `hello@kreuu.org,dyvyddiva@gmail.com`). Only these emails can get in, by 6-digit code. Removing an email ends that person's access at once.
2. In Railway, open kreuu-dyvyne, then **Settings**, then **Networking**, then **Custom Domain**, and add `admin.kreuu.org`. Create the record Railway shows in your domain's DNS (same place as step 7).
3. Set `KREUU_ADMIN_HOST=admin.kreuu.org`. From then on, the team site only opens on admin.kreuu.org, and `/admin` on the main site sends people there.
4. Until then, the team site is at `/admin` on the main site.

`KREUU_ADMIN_KEY` still works as an emergency key if email is down.

## 7. Moving kreuu.org to this build

1. On Railway: kreuu-dyvyne, then **Settings**, then **Networking**, then **Custom Domain**. Add `kreuu.org`, then `www.kreuu.org`. Railway shows a record to create for each (a CNAME value, plus a TXT record for verification).
2. Find where kreuu.org's DNS lives: log in to Spaceship and open kreuu.org. If **Nameservers** are Spaceship's, add the records under **Advanced DNS**. If they're Cloudflare's, the records must be changed in that Cloudflare account (whoever set up the tunnel has it).
3. Replace the existing `kreuu.org` / `www` records with Railway's. **Do not touch the MX, SPF/TXT or DKIM records.** Those run hello@kreuu.org email.
4. Then on Railway, update `KREUU_PUBLIC_BASE_URL` to `https://kreuu.org` and `DISCORD_REDIRECT_URI` to `https://kreuu.org/api/v1/discord/callback`. Add the same redirect URL in the Discord Developer Portal (OAuth2, then Redirects).
