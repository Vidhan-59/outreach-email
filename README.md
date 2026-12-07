# Sheetal Aromatics outreach app

Finds new export buyers when you click **Find leads**, and tracks the emails you send them. Runs online (Vercel) or on the PC.

- **Find leads** finds up to 20 buyers with a published email, matched to the products they can buy from you. It first looks for emails for companies already on file that have none, then finds new companies (crawler or your own Claude) to make up the 20. There is no schedule.
- **The dashboard only lists companies with an email.** Companies without one wait in the workbook until the email finder succeeds.
- **You send the emails yourself.** In the dashboard, click **Compose**, send from your own mailbox, then click **✓ Sent**.
- **The Excel workbook stays the single record** of every lead, send, reply and outcome (kept online in Neon). Use Download / Upload Excel to edit it in Excel.

## Open the dashboard

The app starts by itself, hidden, every time you sign in to Windows. Open **http://localhost:8765** in your browser, or double-click **`start-dashboard.bat`**.

## Online version

The dashboard runs on Vercel, with the data in Neon. Searches run when you click **Find leads** (no
schedule), either by the crawler (public directories) or with your own Claude. See [DEPLOY.md](DEPLOY.md): push to
GitHub, import the repo in Vercel, connect the database, set a password.

## Daily routine

1. **Today's leads** shows the leads found this morning (new companies, and older ones whose email was just found), best fit first, with their **target products**. Long lists are split into pages; choose 25, 50 or 100 rows per page at the bottom.
2. Click **Compose**. The email is written for that company and its products. Use **Open in email app** or **Copy text**, then send it from your mailbox.
3. Click **✓ Sent**. If you clicked it by mistake, use **Undo** in the message that appears.
4. **Follow-ups due** lists the leads to email again. A follow-up comes up 4 days after each send, up to 3 emails in total.
5. When someone answers, open the lead and mark **Replied: interested**, **Not now** or **Not interested**. Track samples, quotes and orders with **Outcome** and **Notes**.

**Find leads now** at the top runs a search immediately. It takes about 15–25 minutes, and the top bar shows its progress. The **Searches** tab shows the next search, the last result, how many companies still need an email, Hunter's free credits used this month, history, and which product groups are switched on.

## Built-in guard rails

- Leads in Germany and Canada, and bounced, unsubscribed or not-interested leads, can't be marked as sent.
- South African leads get one consent-request email only, until they reply yes.
- The search uses only emails published on the company's own website (or, as a backup, ones Hunter saw published, within the free plan), never guessed ones. It skips HR, privacy and no-reply inboxes, companies already on file, and sanctioned names.
- A backup is made before every save, and the newest 30 are kept.
- The app only answers this PC's browser (`127.0.0.1`).

## Where things are

| What | Where |
|---|---|
| Workbook, run files, logs | `C:\Users\Vidha\SheetalOutreachData\data` (path in `data-location.txt`; outside OneDrive) |
| Backups | `C:\Users\Vidha\SheetalOutreachData\backups` |
| Hunter key, agent connection | `C:\Users\Vidha\SheetalOutreachData\secrets.json` and `agent-sync.json` (private; outside OneDrive and git) |
| App log | `...\data\logs\app.log` |
| Search settings: daily time, leads per day, markets, product groups switched on | [outreach/crawler/settings.json](outreach/crawler/settings.json). Changes apply to the next search; no restart needed. |

## Commands

```
python -m outreach                          start the app and open the browser
python -m outreach status                   next search, product groups switched on
python -m outreach search --dry-run         run one search without writing the workbook
python -m unittest discover -s tests -t .   run the tests
powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1 [-Remove]   start at sign-in (or stop)
git submodule update --init                 after cloning: fetch SellBird (tools/sellbird)
```

In Claude Code: `/lead-run <cluster> <markets>` researches new leads; `/sellbird-leads <cluster> <markets>` does the same with SellBird finding the companies and the people who buy (a free `TINYFISH_API_KEY` or `SERPER_API_KEY` in `.env` lets it search; without one Claude searches). Both write `data/leads-<cluster>-<date>.xlsx` for review and never send email.

Requirements: Python 3.12 or later with `openpyxl`, `requests`, `beautifulsoup4` and `lxml`, plus Claude Code signed in. Claude Code runs the web search on your existing Claude plan.

See [PROJECT_OVERVIEW.md](PROJECT_OVERVIEW.md) for how it works inside, and `procurement-agent/` for the optional contact-finding web app.
