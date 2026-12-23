# SkyWatch setup

This guide sets SkyWatch up in a GitHub repository of your own and explains how to run it. You need a
GitHub account and git; for work on your own machine also Python 3.12 and Node 24. Nothing here costs
money. [README.md](README.md) explains what SkyWatch looks for and what to expect.

## 1. Create the repository and push

Create a new **public** repository on GitHub without a README. Public repositories get free Actions
minutes and free Pages hosting. Then run in the folder of SkyWatch:

```bash
git init -b main
git add -A
git commit -m "SkyWatch"
git remote add origin https://github.com/<you>/<repo>.git
git push -u origin main
```

`.gitignore` leaves out `.env`, `.venv/`, `node_modules/`, `web/dist/` and all demo state.

## 2. Repository settings

1. **Settings → Pages → Build and deployment → Source: GitHub Actions.**
2. **Settings → Actions → General → Workflow permissions: Read and write permissions**, then **Save**. The
   scrape workflow commits `data/` and `web/public/data/` to `main`.

## 3. Alert secrets and the dashboard address

Kiwi.com needs no key. All secrets are for alerts, and all are optional: a channel without its secrets is
reported as "not configured", and the run goes on. Add each one under **Settings → Secrets and variables →
Actions → New repository secret**.

| Secret | Where to get it |
|---|---|
| `TELEGRAM_BOT_TOKEN` | In Telegram, send `/newbot` to `@BotFather` and copy the token it returns. |
| `TELEGRAM_CHAT_ID` | Send any message to your new bot, open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy `message.chat.id` (negative for groups). |
| `ALERT_EMAIL_TO` | The address for email alerts; separate several with commas. Resend and SMTP both need it. |
| `RESEND_API_KEY` | [resend.com](https://resend.com/) → API Keys → Create API key. |
| `RESEND_FROM` (optional) | The sender, such as `SkyWatch <alerts@yourdomain.com>`. Until you verify a domain at Resend, leave it out: the default `SkyWatch <onboarding@resend.dev>` works, but reaches only the address of your own Resend account. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM` | Email without Resend, or when Resend fails. For Gmail: `smtp.gmail.com`, port `465`, your Gmail address and an app password (Google Account → Security → 2-Step Verification → App passwords). Port 465 uses SSL, any other port STARTTLS; without `SMTP_PORT` it is 587. `SMTP_FROM` is optional. |

Links in alerts lead to `https://<owner>.github.io/<repo>/`. For another address, such as your own domain,
open the **Variables** tab of the same page, press **New repository variable** and add
`SKYWATCH_DASHBOARD_URL`.

## 4. Live requests only from GitHub-hosted runners

SkyWatch sends requests to Kiwi.com only while its live guard is open. That is the case

- on a GitHub-hosted runner: `GITHUB_ACTIONS` is `true`, `RUNNER_ENVIRONMENT` is `github-hosted`, and there
  is no variable `ACT`, not even an empty one;
- where `SKYWATCH_ALLOW_LIVE` is `1`.

The workflows use GitHub-hosted runners, so there is nothing to set. Everywhere else, also under `act` and
on a self-hosted runner, a scrape sends nothing and the dashboard shows the source as "Off". Do not open
the guard on your own machine: the searches would come from your connection, and Kiwi.com could block it.

## 5. The first scrape

Open **Actions → Scrape & Deploy → Run workflow**, keep the branch `main` and the two boxes as they are,
and press **Run workflow**. The step "Scrape, score & export" searches for about 17 minutes. Then the run
commits the data, builds the dashboard and deploys it to `https://<owner>.github.io/<repo>/`. From then on
the hourly trigger does the work. The workflow **CI** runs the tests on every push and pull request to
`main`.

- **`dry_run`** searches and scores, but stores nothing and sends no alert. The searches are real, so use
  it sparingly. To try a change of the code against Kiwi.com, push it to a branch and start a dry run there.
- **`send_alerts`** unchecked: the run scrapes as usual and sends no alert.
- **A failed scrape** commits what it stored in `data/`, deploys the previous prices again and turns the run
  red, so GitHub emails you. **Health** shows the error, but only the log does after most mistakes
  in the settings, a refused state file or the 30-minute limit. Before the first good scrape the dashboard
  says "No data yet".
- **A failed build or deploy** loses nothing, because the prices are on `main` already. Open the run and
  choose **Re-run jobs → Re-run all jobs**. It asks the gate first, so normally it publishes the data
  without another scrape. Do not use **Re-run failed jobs**: it can put an older dashboard over a newer one.

## 6. The schedule and the cadence gate

The workflow has an hourly trigger (minute 17, UTC), because GitHub starts only one to five of these 24
runs a day, often late. The gate keeps the scrapes about six hours apart. Scheduled runs and re-runs ask it
(`--if-due`). A run you start with **Run workflow** does not ask and always scrapes.

- A run is **due** when the newest live run that counts started at least 5 h 30 min ago, or when there is
  none. The time is `schedule.cadence_hours` less `schedule.tolerance_minutes` in `config/settings.yaml`.
- A run **counts** when its source is `ok` (searches were answered), `blocked` (the source stopped it) or
  `disabled` (searching was switched off). With `error` no search was answered, so the next hourly run
  tries again.

A scheduled run that is not due prints one line and ends green, without a commit, a build or a deploy (a
re-run still builds and deploys the stored data):

```
SkyWatch gate: not due; newest run that counts started 2026-12-22T07:17:42Z, due from 2026-12-22T12:47:42Z (now 2026-12-22T12:17:05Z)
```

Runs never overlap: a second one waits, then reads what the first one committed. The gate does not know a
scrape that its 30-minute limit ended or whose data could not be pushed after five tries. The next hourly
run then scrapes again.

## 7. Local development

The workflow commits to `main` after every scrape. So run `git pull --rebase` before you change, check or
reset anything, and again after your commit, before you push.

```bash
make venv          # .venv with Python 3.12 and requirements-dev.txt
make test          # the offline test suite
make seed          # 45 days of demo history; bundles in web/public/data/
make web-install   # npm ci in web/
make dev           # the dashboard; Vite prints its address (normally http://localhost:5173/)
make help          # every target
```

None of these sends a request to Kiwi.com. The tests block every connection that leaves the machine, and
`make seed` and `make mock` use a fake of the source inside the process. `make dev` shows the bundles in
`web/public/data/` and writes sample data first when there are none.

`make mock` adds one run to its own state in `data/demo/mock/`. `--mock-profile` changes the fake source:
`mixed` (the default: a few searches fail), `generous` (every checked trip gets a price) or `closed` (HTTP 403
to the first request).

```bash
.venv/bin/python -m skywatch.run --mock-api --mock-profile closed
.venv/bin/python -m skywatch.run --help
```

Live and dry runs belong to the workflow. On your machine both send nothing. `make dry-run` scores the
stored prices and writes nothing. A run without a flag records itself in `data/` with the source
`disabled`: do not commit that, because it counts for the gate and delays the next scrape.

**Before you commit,** restore `web/public/data/`, where `make seed`, `make mock`, `make gate` and `make dev`
leave demo data:

```bash
if git ls-files --error-unmatch -- web/public/data >/dev/null 2>&1; then git checkout -- web/public/data; fi; git clean -fdq -- web/public/data
```

`make gate` is the release gate: tests, `make seed`, then lint, tests and build of the dashboard.
[.env.example](.env.example) lists the environment variables; local work needs none of them.

To start over:

```bash
make reset-demo                                          # demo and mock state
.venv/bin/python -m skywatch.run --reset-history --yes   # LIVE state: prices, history, sent alerts, telemetry
```

Commit and push the deletion; the next scheduled run starts from nothing. Without `--yes` the second
command only lists the files.

## 8. When Kiwi.com refuses or blocks

**Where to look.** **Health** on the dashboard shows the health of the newest run with its
reasons, the status of Kiwi.com, why the run stopped, and the last 60 runs with their notes. The log of the
step "Scrape, score & export" has one line per request and a summary at the end.

| Kiwi.com | Reason | What happened | What comes next |
|---|---|---|---|
| OK | none | Searches were answered. A few failures are normal. | A trip whose search failed keeps its last price and is asked again in a later scrape. |
| OK | `kiwi failed: 5 failed requests in a row; last: …` | The source stopped answering during the run. | The prices found before are stored, and the run counts. |
| OK | `… searches and none found a price`, `… searches failed` | The answers were of no use. Kiwi.com may have changed its format. | The run counts. If it stays like this, the code needs a fix. |
| Blocked | `kiwi blocked the run: …` | HTTP 401, 403 or 429, a redirect or a bot-check page. | The run stopped at once and counts. The next scrape comes about six hours later. |
| Error | `kiwi failed: …` | No search was answered. | The run does not count. The next hourly run tries again. If it stays like this for days, Kiwi.com may have changed its address (`kiwi.base_url` in `config/settings.yaml`) or its format, which needs a fix in the code. |
| Off | none, but a note | `kiwi.enabled` is `false`, or the run was not on a GitHub-hosted runner. | Nothing was sent. The run counts. |
| any | `kiwi failed: provider failed: …` | An error inside SkyWatch; the text names it. | The code needs a fix. |

In all these cases the run ends green and the site is deployed. Stored prices stay until they are 7 days
old, each with the time of its check.

**When it does not recover for several days:**

1. Read the reasons and notes of the newest runs, and the log. A note `redirect to …` names a new address:
   if it is one of Kiwi.com, put it into `kiwi.base_url` in `config/settings.yaml`.
2. To pause, set `kiwi.enabled: false` in `config/settings.yaml` and push. Runs then send nothing. Prices
   disappear when they are 7 days old, and the history stays. `true` starts the searches again.
3. To stop the runs, open **Actions → Scrape & Deploy** and choose **Disable workflow** in the **…** menu.
   The site stays online with its last data. **Enable workflow** on the same page starts the runs again.
4. Do not work around a block: no proxy, no extra runs, no self-hosted runner, no searches from your own
   machine. There is no second source.

## 9. Things to know

**Home airports.** `origins` in `config/settings.yaml` must hold the six airports of `config/origins.json`.
Another home airport is a code change, because the registry of cities and its tests are made for these six.
You can change `home_areas`: a trip comes back to the area it left, and one list with all six airports allows
every combination.

**The hour you can leave.** Two settings hold the earliest take-off on the first day of a long weekend and of
a break, in whole hours from 0 to 23, local time:

```yaml
trips:
  first_day_from_hour: 5
  class_day_from_hour: {IAD: 17, BWI: 17, DCA: 16}
```

The first one counts at every home airport. When you have class on that day, the second one replaces it at the
airports it names: your last class ends at 2 PM in Washington, and the rest is an estimate of the way to the
airport and the check-in. Change the hours when your last class ends at another time or when you need longer.
An airport that is not in the list keeps `first_day_from_hour`; with `class_day_from_hour: {}` all of them do.

You have class on the `class_weekdays` of every term in `calendar.terms`, but in a break only on its first day.
Each semester needs a term of its own, or none of its days is a class day. The file holds the one for spring
2027:

```yaml
calendar:
  class_weekdays: [MON, TUE, WED, THU]
  terms:
    - {id: spring-classes-2027, name: Spring classes, first_day: 2027-01-11, last_day: 2027-04-28}
```

**A new break or blackout.** Add an entry to its list in `config/settings.yaml`. The dates here are examples:

```yaml
calendar:
  name: GW spring 2027
  note: null
  # class_weekdays and terms stay as they are
  breaks:
    - id: winter-2026
      name: Winter break
      first_day: 2026-12-18
      last_day: 2027-01-10
    # the breaks that are already there
  blackouts:
    - {id: visitors-2027, name: Visitors at home, first_day: 2027-06-04, last_day: 2027-06-06}
    # the blackouts that are already there
```

`first_day` is the first day you can leave home, `last_day` the last day you can be back. Both count. If you
still have class on the first day, it must lie in a term; otherwise flights from every airport count from
`first_day_from_hour` on. An `id` has lower-case letters, digits and hyphens; do not change the one of a break
that has prices. Breaks may not overlap, and one of fewer than 8 days holds no trip. The dashboard shows the
`note`, which says that winter break is missing, so change it too, or set it to `null`.

**The last long weekend.** `trips.long_weekend.last_day` is the last day you can be back from a long weekend.
`null` means that they go on. After July 16, 2027 the settings hold neither a long weekend nor a break, so
SkyWatch looks for nothing until you change this day or add a break.

**Self-transfers.** `kiwi.self_transfer` holds the 15 cities by their codes in `config/targets.json`. Take a
city out if you do not want a self-transfer there. It then costs far more or has no price.

**What a changed rule does.** The trips it concerns start again: the next scrape deletes their stored prices
and their history and checks them first, and they need prices from 7 earlier days again for a deal score. A
price found under the old rule says nothing about the new one, and a cheaper fare that only the new rule
allows would look like a price drop.

| Change | Trips that start again |
|---|---|
| `home_areas`, `trips.first_day_from_hour`, `search.horizon_days`, `search.min_lead_days` | all |
| `trips.class_day_from_hour` | all long weekends, and those of a break that begins on a class day |
| `calendar.class_weekdays`, `calendar.terms` | all long weekends if the Thursdays with class change, and those of a break if its first day becomes a class day or stops being one |
| `trips.return_slack_minutes` | all with a travel-time limit, except those of a type with a value of its own |
| limit, `return_slack_minutes`, weekday, days, nights or `last_day` of a trip type | those of the type; the number of cities can change |
| dates of a break | those of the break, and all long weekends if the Thursdays with class change |
| a new or deleted break | all long weekends if the Thursdays with class change, else none |
| a new, changed or deleted blackout | all long weekends, and those of the breaks it touches |
| `kiwi.self_transfer` | those of the cities you add or take out |
| `id` of a break | those of the break, as new trips |
| names, the `note` and all other settings | none |

The trips of a break you delete or of a trip type you switch off go, with their prices and history. Old
values are then only in the git history of `data/`. Leave terms, breaks and blackouts in the file when they are
over: deleting one can start all long weekends again. To see what a change does before you push it, run
`make dry-run`: on your machine it sends and writes nothing, and its log says how many trips start again.

**Mistakes in the settings.** Run `make test` before you push; CI does the same after it. A mistake ends every
run with exit code 1 until it is corrected. The log names the key, or the line of broken YAML:

```
cannot load the settings: calendar.breaks[1].last_day must be a date written YYYY-MM-DD, not '2027-06-31'
cannot load the settings: unknown key trips.first_day_hour
```

**A refused state file.** Exit code 2 and a message that names a file in `data/` mean that SkyWatch cannot use
this file. Every run fails until you restore it from git or delete it, and push.

**Alerts are sent once,** by the run that saw the price. When Telegram or the email service fails, the
summary in the log says `error`, and the run gets a note in **Health**. If neither could send,
the next scrape that finds the deal again sends the alert. If one of two did, the other does not get it
later. The deal stays on the dashboard.

**No scrape for a day.** The dashboard shows STALE after 18 hours without a scrape that counts. Look at the
Actions tab and start a run by hand. GitHub switches off the schedule of a public repository after 60 days
without activity, and the data commits of the workflow may not count as activity. Push a commit now and
then, or press **Enable workflow** under **Actions → Scrape & Deploy** when it has happened.

**Another schedule.** Keep the trigger hourly and change `schedule.cadence_hours`. If you change the cron,
change it in `.github/workflows/scrape-and-deploy.yml` and in `schedule.cron`; a test compares the two.

**Size of the repository.** A scrape adds about 100 KB, measured with real prices. Three a day would add a
little more than 100 MB a year.

## 10. Upgrading from revision 1

- Delete the secrets `TRAVELPAYOUTS_TOKEN` and `SERPAPI_KEY` under **Settings → Secrets and variables →
  Actions**. Nothing reads them.
- Prices, history and sent alerts start from nothing. The first hourly run after the change is due and
  scrapes by itself. Until then the old dashboard stays online.
- When `make mock` ends with exit code 2 and names a file in `data/demo/`, run `make reset-demo` once.
