# KREUU admin guide (for Dyvyne)

Everything here is done on Railway, under your project, in the **kreuu-dyvyne** service. Never paste keys or passwords into a chat. Only paste them into Railway's Variables page.

## 1. Turn on the private admin page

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

## 2. Get an email at hello@kreuu.org for every sign-up

| Name | Value |
|---|---|
| `SMTP_PASSWORD` | The password of the hello@kreuu.org mailbox in Spacemail. |

That's all that's needed. The server already uses `mail.spacemail.com`, port 465, user `hello@kreuu.org`. Each email has the person's details, and pressing Reply writes straight back to them.

Optional: `KREUU_NOTIFY_EMAIL` sends the alerts to a different inbox.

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

## 6. Telegram

With `TELEGRAM_BOT_TOKEN` set, the server now connects itself to Telegram on every start. It registers the webhook (with a secret, so only Telegram can call it) and the `/` commands menu. Check `/health`: the `"telegram"` line says whether it's connected.

For KREUU to see all group messages (needed for catch-ups and smart chime-in), open **@BotFather**, then `/mybots`, then your bot, then **Bot Settings**, then **Group Privacy**, then **Turn off**. After changing this, remove and re-add the bot to existing groups.

## 7. Moving kreuu.org to this build

1. On Railway: kreuu-dyvyne, then **Settings**, then **Networking**, then **Custom Domain**. Add `kreuu.org`, then `www.kreuu.org`. Railway shows a record to create for each (a CNAME value, plus a TXT record for verification).
2. Find where kreuu.org's DNS lives: log in to Spaceship and open kreuu.org. If **Nameservers** are Spaceship's, add the records under **Advanced DNS**. If they're Cloudflare's, the records must be changed in that Cloudflare account (whoever set up the tunnel has it).
3. Replace the existing `kreuu.org` / `www` records with Railway's. **Do not touch the MX, SPF/TXT or DKIM records.** Those run hello@kreuu.org email.
4. Then on Railway, update `KREUU_PUBLIC_BASE_URL` to `https://kreuu.org` and `DISCORD_REDIRECT_URI` to `https://kreuu.org/api/v1/discord/callback`. Add the same redirect URL in the Discord Developer Portal (OAuth2, then Redirects).
