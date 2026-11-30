# SkyWatch setup

You need a GitHub account, git, Python 3.12 and Node 24. Running SkyWatch costs $0: a public
repository gets free GitHub Actions minutes and free GitHub Pages hosting, and every data provider
is used within its free tier.

## 1. Create the repository and push

Create a new **public** repository on GitHub (for example `skywatch`) without a README, then:

```bash
cd SkyWatch
git init -b main
git add -A
git commit -m "SkyWatch v1"
git remote add origin https://github.com/<you>/<repo>.git
git push -u origin main
```

`.gitignore` already excludes `.env`, `.venv/`, `node_modules/`, `web/dist/` and all demo/mock
state (`data/demo/`). If `web/public/data/` holds demo bundles when you commit, that is fine: the
first live run replaces them.

## 2. Repository settings

1. **Settings → Pages → Build and deployment → Source: GitHub Actions.**
2. **Settings → Actions → General → Workflow permissions: Read and write permissions**, then Save.
   The scraper commits `data/` and `web/public/data/` back to `main`.

## 3. Secrets

Add each one under **Settings → Secrets and variables → Actions → New repository secret**.
All of them are optional. Anything missing is logged as "not configured" and the run still
succeeds; without `TRAVELPAYOUTS_TOKEN` no fares are fetched and the dashboard shows health ERROR.

| Secret | Where to get it |
|---|---|
| `TRAVELPAYOUTS_TOKEN` | Sign up at [travelpayouts.com](https://www.travelpayouts.com/), then copy the token from your account's **API token** section. The Data API is free. |
| `SERPAPI_KEY` (optional) | [serpapi.com](https://serpapi.com/) → Dashboard → API key. The free plan allows 250 searches/month; SkyWatch caps itself at 6/day and 180/month. |
| `TELEGRAM_BOT_TOKEN` | In Telegram, message **@BotFather**, send `/newbot`, and copy the token it returns. |
| `TELEGRAM_CHAT_ID` | Send any message to your new bot, open `https://api.telegram.org/bot<TOKEN>/getUpdates`, and copy `message.chat.id` (negative for groups). |
| `RESEND_API_KEY` | [resend.com](https://resend.com/) → API Keys → Create API key. |
| `RESEND_FROM` (optional) | Sender, e.g. `SkyWatch <alerts@yourdomain.com>`. Defaults to `SkyWatch <onboarding@resend.dev>`. Until you verify a domain in Resend, you can only send from `onboarding@resend.dev`, and only to your own Resend account address, so set `ALERT_EMAIL_TO` to that address. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM` | Alternative to Resend. Gmail example: `smtp.gmail.com`, port `465` (SSL; any other port uses STARTTLS, e.g. `587`), your Gmail address, and a 16-character **App password** (Google Account → Security → 2-Step Verification → App passwords). `SMTP_FROM` is optional. |
| `ALERT_EMAIL_TO` | The address that receives email alerts. Required for either email route. |

Email uses Resend when `RESEND_API_KEY` + `ALERT_EMAIL_TO` are set, otherwise SMTP when
`SMTP_HOST` + `SMTP_USER` + `SMTP_PASS` + `ALERT_EMAIL_TO` are set.

Alert deep links point at `https://<owner lowercased>.github.io/<repo>/`. For a custom domain, set
the repository **variable** (not secret) `SKYWATCH_DASHBOARD_URL` on the **Variables** tab.

## 4. First live scrape

Go to **Actions → "Scrape & Deploy" → Run workflow**. Choose branch `main`, leave `dry_run`
unchecked, and set `send_alerts` as you like. The run takes about 5 minutes: it scrapes, commits
the data, builds the dashboard and deploys it to `https://<owner>.github.io/<repo>/`. After that it
runs every hour at :17 UTC (`17 * * * *`). The **CI** workflow runs the tests on every push and
pull request.

- `dry_run`: fetches and scores, but writes nothing, sends nothing and skips the commit. The site
  is redeployed unchanged.
- A failed scrape still redeploys the previous data, then marks the job as failed (GitHub emails
  you).

## 5. Local development

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest                          # offline test suite

.venv/bin/python -m skywatch.run --seed-demo        # demo data: 45 days of history, 30 telemetry runs
cd web && npm ci && npm run dev                     # http://localhost:5173
```

`--seed-demo` needs no API keys and no network. It writes demo state to `data/demo/seed/` and
`mode: "demo"` bundles to `web/public/data/` (the dashboard shows a DEMO banner). It never touches
the live `data/` history, so demo prices can never pollute real baselines. `npm run dev` only
generates its own sample bundles when `web/public/data/summary.json` does not exist yet.

Other modes (all print a short summary at the end):

```bash
.venv/bin/python -m skywatch.run --mock-api         # whole live pipeline against an in-process fake API
set -a; . ./.env; set +a                            # load your real secrets (copy .env.example to .env)
.venv/bin/python -m skywatch.run --dry-run          # real fetch + score; writes nothing, sends nothing
.venv/bin/python -m skywatch.run --help             # every flag
```

Live runs belong to CI. A local live run (no flags) writes the same `data/` that CI commits.

Reset history:

```bash
.venv/bin/python -m skywatch.run --reset-history --demo --yes   # demo/mock state under data/demo/
.venv/bin/python -m skywatch.run --reset-history --yes          # LIVE history (commit and push the deletion)
```

Without `--yes`, `--reset-history` only lists what it would delete.

`make help` lists the shortcuts (`make test`, `make seed`, `make dev`, `make gate`, and others).

## 6. Things to know

- **Warmup.** A route needs 7 prior days of its own price history before it is scored. For about
  the first week every route shows `WARMING_UP (X/7d)` and no alerts are sent; use the globe's
  Preview mode (provisional value score) in the meantime. Routes start to turn `VERIFIED` on day 8.
- **Cron delays.** GitHub starts scheduled runs on a best-effort basis. They are often 5–30+
  minutes late and are occasionally skipped under load. The dashboard flags data as STALE after
  2 hours without a run (twice the hourly cadence).
- **60-day rule.** GitHub disables scheduled workflows in a public repository after 60 days
  without repository activity. Don't count on the bot's data commits to reset that clock: push a
  commit now and then, or re-enable the schedule under **Actions → Scrape & Deploy → Enable
  workflow** if the Actions page warns that it was disabled.
- **Quotas.** About 384 Travelpayouts requests per run, rate-limited to 120/min: about 9,200 a
  day at the hourly cadence, well under Travelpayouts' per-minute limits. SerpApi stays at or
  below 6 calls a day and 180 a month, so only the first 3 runs after midnight UTC use it.
- **Changing the schedule.** Edit the cron in `.github/workflows/scrape-and-deploy.yml` and
  `schedule.cron` + `cadence_hours` in `config/settings.yaml` together (a test checks they match),
  and use a whole number of hours that divides 24. The dashboard's countdown and STALE flag
  only understand whole-hour cadences.
- **Repo growth.** Every run commits its data. At the hourly cadence the repo can grow by up to
  about 1 GB a year (GitHub recommends keeping a Pages source repo under 1 GB), so old data
  commits will eventually need pruning.
