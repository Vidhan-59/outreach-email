# Putting the dashboard online (Vercel)

**How it works:** the dashboard runs on Vercel, the data is in Neon (the procurement agent's database), and the
daily 09:30 search runs on the office PC, which saves to the same database. This PC is already set up.

## Deploy (once, about 5 minutes)

1. Push to GitHub: `git push origin main`
2. On vercel.com: **Add New… → Project → import `outreach-email`**. Leave every build setting as it is
   (`vercel.json` handles them) and click **Deploy**.
3. In the new project, open **Storage → Connect Database** and pick the existing **Neon** database (the one the
   procurement agent uses). This fills in the database address for you.
   *(Or add `DATABASE_URL` yourself in Settings → Environment Variables: copy the `DATABASE_URL` line from
   `procurement-agent/.env.local`.)*
4. **Settings → Environment Variables**: add `DASHBOARD_PASSWORD` with the password you and Shailesh will use
   (8+ characters).
5. **Deployments → ⋯ → Redeploy**, so the new settings take effect. Open the address Vercel shows and log in.

After that, every `git push` to `main` updates the dashboard automatically.

## Day to day

- **Daily search**: the office PC runs it at 09:30. If the PC was off then, the search runs when it starts.
- **Find leads now** (online): the PC picks the request up within 10 minutes, if it is switched on.
- **Editing in Excel**: use **Download Excel** in the footer, edit, then **Upload Excel**. The version you
  replace is kept as a backup.
- **Sending email** stays manual, from your own mailbox, as before.

## Good to know

- **Backups**: the newest 60 saves, plus the first save of each day for 30 days, are kept in Neon.
- **Cost**: ₹0 (Neon free tier, Vercel Hobby, your existing Claude plan on the PC). Vercel's Hobby plan is meant
  for non-commercial use; Pro is the plan for business use.
- **The PC's old Excel file** (`SheetalOutreachData\data\outreach-master.xlsx`) is no longer used. The online
  workbook is the record now.
- **Undo going online on the PC**: remove `database_url` from `SheetalOutreachData\secrets.json` and restart the
  app. It then uses the old local Excel file again.
- **Optional, instead of a plain password**: `python -m outreach hash-password` makes a `DASHBOARD_PASSWORD_HASH`
  you can set instead of `DASHBOARD_PASSWORD`.
