# Putting the outreach app online

The online version has three parts:

| Part | Where | What it does |
|---|---|---|
| Dashboard | **Vercel** (this repository, root folder) | The same dashboard, behind a password. Download or upload the Excel file from the footer. |
| Daily search | **GitHub Actions** (`.github/workflows/daily-search.yml`) | Every day at **09:30 India time**, or when you click **Find leads now**. Uses Claude Code on your Claude plan, so there is no API bill. |
| Data | **Neon Postgres** (the procurement agent's database, tables `outreach_blobs` and `outreach_backups`) | The workbook and the search records. Every save keeps the previous version as a backup. |

Your data is already in Neon: the workbook (215 leads) and the search history were copied with `python -m outreach cloud-init`.

## 1. GitHub: secrets for the daily search (5 minutes)

Open the repository → **Settings → Secrets and variables → Actions → New repository secret**, and add:

| Name | Value |
|---|---|
| `DATABASE_URL` | The Neon connection string: the `DATABASE_URL` line in `procurement-agent/.env.local` |
| `CLAUDE_CODE_OAUTH_TOKEN` | Run `claude setup-token` in a terminal on this PC, sign in, and copy the token it prints. It lets the search use your Claude plan; it is valid for one year. |
| `HUNTER_API_KEY` | `hunter_api_key` from `C:\Users\Vidha\SheetalOutreachData\secrets.json` (optional; without it the search skips Hunter) |

Then test it once: **Actions → Daily lead search → Run workflow**. A search takes 30–60 minutes. The log shows only phases and counts, because the repository is public.

## 2. Vercel: the dashboard (10 minutes)

1. Go to vercel.com → **Add New… → Project** → import **outreach-email** from GitHub.
2. **Root Directory**: leave it as the repository root (`./`). The procurement agent has its own project.
3. **Framework Preset**: *Other*. Leave the build settings as they are; `vercel.json` sets them.
4. **Environment Variables**:

| Name | Value |
|---|---|
| `OUTREACH_STORAGE` | `postgres` |
| `DATABASE_URL` | The same Neon connection string as above |
| `SESSION_SECRET` | A long random text. Make one with `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `DASHBOARD_PASSWORD_HASH` | Run `python -m outreach hash-password`, type the password you and Shailesh will use (12+ characters), and paste the line it prints. The password itself is never stored. |
| `GITHUB_DISPATCH_TOKEN` | *Optional*, for **Find leads now**. Create it on GitHub → Settings → Developer settings → Fine-grained tokens. Give it access to the **outreach-email** repository only, with the permission **Actions: Read and write**. |
| `GITHUB_REPO` | *Optional*, with the token: `Vidhan-59/outreach-email` |

5. Click **Deploy**, open the address Vercel gives you, and log in.

Every push to `main` redeploys the dashboard automatically.

## 3. Switch over from the PC

When the online dashboard works:

1. If you used the PC app since the data was copied, copy the latest version up again (the online copy is kept as a backup):
   `python -m outreach cloud-init --force`
2. Stop the PC's own daily search, so the search doesn't run twice:
   `schtasks /Change /TN "Sheetal Outreach" /Disable`
   (`/Enable` turns it back on.)
3. From then on, use the online dashboard. To edit in Excel, use **Download Excel**, edit the file, then **Upload Excel**.

## Good to know

- **Time**: GitHub sometimes starts scheduled runs a few minutes late. To change the time, edit the `cron` line in `.github/workflows/daily-search.yml` (in UTC: 09:30 India time = `0 4 * * *`) and `daily_time` in `outreach/crawler/settings.json`.
- **Cost**: Neon free tier, GitHub Actions (free for public repositories) and your existing Claude plan. Vercel's free Hobby plan is meant for non-commercial use; Pro is the plan for business use.
- **Backups**: the newest 60 saves, plus the first save of each day for 30 days, are kept in `outreach_backups`.
- **Sending email stays manual**, from your own mailbox, exactly as before.
- **Local use still works**: `python -m outreach` on the PC uses the local Excel file, not the online data.
