# Outreach dashboard: Sheetal Aromatics

A small local web app for running email outreach to buyers. It reads and writes
`data/outreach-master.xlsx` directly, so the Excel file stays the single record of
every lead, send, reply and outcome.

## Start

- Double-click **`start-dashboard.bat`**, or run `python server.py` in this folder.
- Your browser opens **http://localhost:8765**. Leave the black window open while you work.
- Requirements: Python 3 with `openpyxl` (already installed on this PC: `pip install openpyxl` if not).

## Daily routine

1. **Ready to email** tab: highest-fit leads first. Click a row to open the lead.
2. **✉ Compose**: picks the right email for the step (first email, follow-up 1, follow-up 2),
   with the recommended products, a tracked product link, the country-specific line,
   your signature, postal address and unsubscribe line. Edit it if you like, then
   **Open in email app** (or **Copy text**) and send it from your outreach mailbox.
3. Click **✓ Mark as sent**. This updates Send status, Sequence step, First/Last sent and
   Owner in the Excel file and logs it in the **Activity** sheet.
4. **Follow-ups due** tab: everything whose follow-up date (4 days after the last send) has arrived.
5. When someone answers: **Replied: interested / not now / not interested**. Bounces and
   unsubscribes have their own buttons; those leads are blocked from further emails.
6. Use **Outcome**, **Owner** and **Notes** in the lead panel to track samples, quotes and orders.

## Good to know

- **Excel and the dashboard together:** you can still open the file in Excel, but close it
  before saving from the dashboard (Excel locks the file; the dashboard will tell you).
  Changes made in Excel appear in the dashboard when you click ↻ Refresh or return to the tab.
- **Backups:** before every save a copy goes to `backups/` (last 30 kept).
- **Guard rails built in:** leads marked "No" for cold email (Germany, Canada) and suppressed
  leads (bounced, unsubscribed, not interested) can't be marked as sent by accident.
- **Only research columns are read-only** in the UI; edit those (company data, rules) in Excel.
- The app listens on `localhost` only, so it isn't reachable from other computers.
- This folder holds other companies' contact details: don't upload it to a public repo.

## Procurement contact agent (optional)

`procurement-agent/` is a separate web app, deployed on Vercel. It finds procurement heads, purchase managers and other buyer contacts at each company and verifies their emails. To connect it:

1. Deploy the app (see `procurement-agent/README.md`).
2. Create `agent-sync.json` here: `{"url": "https://your-agent.vercel.app", "token": "<SYNC_API_TOKEN>"}`.
3. Restart the dashboard. Two buttons appear: **⇪ Push companies** and **⇩ Pull contacts**.

Pulling writes a **Contacts** sheet into the workbook and fills or upgrades Primary emails before any email has been sent. Each lead panel then shows that company's buyer contacts.

## Files

| Path | What it is |
|---|---|
| `data/outreach-master.xlsx` | The master list (sheets: Dashboard, Mailing List, Products, How to use, Activity) |
| `server.py` | Local server: reads/writes the workbook (Python standard library + openpyxl) |
| `static/` | The web interface (HTML, CSS, JavaScript) |
| `backups/` | Automatic copies before each save |
| `start-dashboard.bat` | Double-click launcher for Windows |
