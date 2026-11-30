# Putting the dashboard online (Vercel)

Everything runs on Vercel. The data is in Neon (the procurement agent's database, already filled with your
215 leads). There is no schedule: a search runs when you click **Find leads**.

## Deploy (once, about 5 minutes)

1. Push to GitHub: `git push origin main`
2. On vercel.com: **Add New… → Project → import `outreach-email`**. Leave every build setting as it is
   (`vercel.json` handles them) and click **Deploy**.
3. In the new project, open **Storage → Connect Database** and pick the existing **Neon** database (the one the
   procurement agent uses). This fills in the database address for you.
   *(Or add `DATABASE_URL` yourself in Settings → Environment Variables: copy the `DATABASE_URL` line from
   `procurement-agent/.env.local`.)*
4. **Settings → Environment Variables**:
   - `DASHBOARD_PASSWORD`: the password you and Shailesh will use (8+ characters)
   - `HUNTER_API_KEY` (optional): `hunter_api_key` from `C:\Users\Vidha\SheetalOutreachData\secrets.json`, so the
     search can also use Hunter's free credits for companies whose website shows no email
5. **Deployments → ⋯ → Redeploy**, so the settings take effect. Open the address Vercel shows and log in.

After that, every `git push` to `main` updates the dashboard automatically.

## Finding leads

Click **Find leads**, pick the product group, then either:

- **Search automatically**: the crawler reads public member directories and exhibitor lists
  (`outreach/crawler/seeds.json`), then checks each company's own website. Free, no AI.
- **Search with my Claude**: click *Copy the prompt and open Claude*, paste the prompt into the new Claude chat,
  wait for the answer, copy all of it, paste it back into the dashboard and click *Check and add*. This uses your
  own Claude plan; no API key.

Either way, the search first looks for emails for companies already on file. Every new company is checked by the
crawler before it is added: duplicates, country rules, sanctions lists, an email published on its own website,
your products, and the score.

**Keep the dashboard open while a search runs** (about 5–15 minutes). It runs in short steps from the open page,
which is how it fits Vercel's time limits. If you close the page, the search pauses and continues when you open
the dashboard again. **Stop** in the top bar ends it.

## Good to know

- **Editing in Excel**: use **Download Excel** in the footer, edit, then **Upload Excel**. The version you
  replace is kept as a backup.
- **Backups**: the newest 60 saves, plus the first save of each day for 30 days, are kept in Neon.
- **Sending email** stays manual, from your own mailbox, as before.
- **Cost**: ₹0 (Neon free tier, Vercel Hobby, your existing Claude plan, Hunter's free plan). Vercel's Hobby plan
  is meant for non-commercial use; Pro is the plan for business use.
- **More directories**: add pages to `outreach/crawler/seeds.json` (a public page that lists companies with links
  to their websites), push, and the crawler starts using them.
- **The PC app** (`python -m outreach`) works on the same online data and has the same Find leads button. It's
  optional now. To stop it starting with Windows: `schtasks /Change /TN "Sheetal Outreach" /Disable`.
