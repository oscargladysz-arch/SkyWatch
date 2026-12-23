# SkyWatch

SkyWatch is a personal flight-deal monitor that costs nothing to run. It watches **119 nations with one
city each** from **six US East Coast home airports**: EWR, JFK, PHL, IAD, BWI and DCA. A few times a day
a GitHub Actions run asks Kiwi.com for live round-trip fares, compares every trip with its own price
history, sends an alert by Telegram or email when a price is at least 20% below usual, and publishes a
dashboard on GitHub Pages.

- **Pipeline:** Python 3.12 in `skywatch/`.
- **Dashboard:** Vite, React and TypeScript in `web/`.
- **State:** JSON files in `data/`, committed to git. There is no server and no database. A public
  repository gets free Actions minutes and free Pages hosting, and the fare source needs no key.

## What SkyWatch looks for

| Trip type | Days, from leaving home to being back home | Longest travel time, with layovers | Cities |
|---|---|---|---|
| Long weekend | Thursday to Sunday (4 days), until July 16, 2027 | 6 h out, 6 h 45 min back | 15 |
| Break, 8+ days | 8 to 10 days inside a break | 10 h out, 10 h 45 min back | 55 |
| Break, 11+ days | 11 to 21 days inside a break | 24 h out, 24 h back | 119 |

The last column counts the cities that are close enough for the limit, judged by distance.

The calendar "GW spring 2027" in `config/settings.yaml` has two breaks: Spring break (March 4 to 14,
2027) and After graduation (May 17 to July 16, 2027). Classes are Monday to Thursday from January 11 to
April 28, 2027, but in spring break only on March 4. No trip touches a blackout: fall finals (December
11 to 17, 2026), spring finals (May 1 to 7, 2027) and commencement weekend (May 13 to 16, 2027). Winter
break 2026-27 is not configured; [SETUP.md](SETUP.md#9-things-to-know) shows how to add it.

One city with one trip type, and for a break type with one break, is a *trip*. That makes 363 trips, and
189 after spring break. For every trip SkyWatch keeps the cheapest round trip that fits these rules:

- You leave tomorrow at the earliest and are back home within 365 days.
- You come back to the area you left: EWR or JFK; PHL; IAD, BWI or DCA.
- On the first day of a long weekend or a break no flight leaves home before 5:00 AM.
- When you have class on that day, flights from DCA count from 4:00 PM and flights from IAD and BWI from
  5:00 PM: your last class ends at 2 PM, and the rest is an estimate of the way to the airport and the
  check-in. Flights from EWR, JFK and PHL count from 5:00 AM on these days too.
  [SETUP.md](SETUP.md#9-things-to-know) says how to change the hours.
- Every connection is on one ticket, except for 15 cities (see below). Tickets on which you would have to
  skip the last flight are left out.
- The price is for one adult in economy.

## Where the prices come from

Kiwi.com runs a public flight search for AI assistants at `https://mcp.kiwi.com`. It needs no key and
answers with live fares, at most 15 round trips per search. SkyWatch sends one to four narrow searches
per trip, and sometimes a few more, because a wide search leaves out cheap fares: in trials with
20 cities, one search for 11 to 21 days was on average 3% and at worst 25% above the cheapest trip found,
two searches 0.4% and 5%.

Kiwi.com's terms allow personal, non-commercial use. Every price links to its booking page at Kiwi.com. A
second link opens the same dates at Google Flights, to compare.

**What SkyWatch cannot see, and what to check before you book:**

- **Missing airlines.** Kiwi.com does not sell every airline. In December 2026 it had no flights of United,
  Delta or Southwest. Compare with Google Flights before you book.
- **Partner flights.** The airline shown is the one on the ticket; a partner may fly the plane. A JetBlue
  flight by way of Doha, for example, is one of Qatar Airways.
- **Some places.** In trials in December 2026 Kiwi.com had nothing for Cuba and next to nothing for
  Micronesia. What it sells changes within hours.
- **Self-transfers.** Kiwi.com reaches 15 cities only with one, or far cheaper: on the way you collect
  your bags and check in again, sometimes at another airport. Such a trip says "Self-transfer possible".
- **Two tickets.** The flight out and the flight home are often separate tickets, also of different
  airlines.
- **Bags.** The dashboard shows which bags a price includes. Alerts do not mention bags.

## When and how often

The workflow "Scrape & Deploy" has an hourly trigger, but GitHub starts only one to five of these 24 runs
a day (measured in December 2026). A gate sets the pace: a scheduled run scrapes when the newest scrape
that counts started at least 5 h 30 min ago. Otherwise it prints one line, changes nothing and ends. A
run started by hand always scrapes.

A scrape counts when its searches were answered, when the source stopped it, or when searching was
switched off. A run that got no answer at all does not count, so the next hourly run tries again.

One scrape sends at most 250 searches, one at a time, which takes about 17 minutes. Trips that were never
checked come first, then the 15 best deals, then the trips that have waited longest. A full round of all
363 trips takes about three scrapes.

## What to expect

The first scrape checks about a third of the trips, long weekends and spring break first, and finds a price
for about a fifth of all trips.

- **First answer.** Every trip gets its first answer within about 3 scrapes.
- **Later checks.** After that a trip is checked again about every 3 to 4 scrapes, the best deals in
  every scrape.
- **No price.** After the first round about a third of the trips have none, because Kiwi.com lists no
  flight that fits. In December 2026 these were more than half of the trips of 8 to 10 days, a
  quarter of the longer ones and 7 of the 15 long weekends. The trip says why.
- **Deal scores and alerts.** They need a price on 7 earlier days: most trips have one after about 22
  scrapes, none before day 8.
- **Old prices.** A price that was not confirmed for 7 days disappears with the next scrape.

## The dashboard

It is at `https://<owner>.github.io/<repo>/`, loads new data every 10 minutes and has three views:

- **Deal map:** a map around your home airports with a ring for the reach of each trip type, a route to
  every city with a price and the five best deals, and a list of all nations with search, filters and
  sorting. A switch shows the same trips on a globe.
- **What SkyWatch looks for:** your calendar, the trip rules, the source and how deal scores work.
- **Health:** the health of the newest run with its reasons, its searches and why it stopped,
  the age of the prices, and the last 60 runs.

A nation opens beside the map with its trips: the price, the dates, both flights with times, stops and
airlines, the bags, the time of the check, the usual price, other dates and the links. A trip without a
price says why. A line below the header sums up the health, the last and the next scrape; it says "Stale"
when no scrape that counts has started for 18 hours. Demo and mock data carry a banner.

## Deal scores and alerts

Each day a scrape finds a price for a trip, the lowest one of that day joins the trip's history, which goes
back 180 days. The usual price is the median of the earlier days. The deal score compares the current price
with it: 40% below usual or more scores 100, the usual price 50, and 40% above usual or more 0. The tiers
are Steal (30% or more below usual), Great deal (15%), Good deal (5%), Typical, Above average (5% or more
above) and Overpriced (20%). Until a trip has prices from 7 earlier days it shows "Warming up". The map
can color all trips with a price by a preview score instead, which compares the price per kilometre with
similar trips.

An alert goes out when a trip with a deal score has a price, seen in this scrape, at least 20% below
usual. The same trip alerts again within 72 hours only when it is at least 5% cheaper than in its last
alert. Telegram gets a card for each of the five best deals and one message for the rest; email gets one
message per scrape. An alert names the price, the usual price, the dates and both flights, and links to
Kiwi.com, Google Flights and the dashboard.

## What SkyWatch will not do

- It does not hide what it is. Every request says `SkyWatch/1.0 (personal flight-deal monitor)`.
- It does not send two requests at once. It pauses 3 seconds between them and repeats no search in a run.
- It does not work around a block: no proxies, no imitated browser, no solved CAPTCHA, no followed
  redirect, no cookies kept from run to run.
- It does not search from your machine, only from a GitHub-hosted runner, unless you set
  `SKYWATCH_ALLOW_LIVE=1`.

## When Kiwi.com refuses or blocks

HTTP 401, 403 or 429, a redirect or a bot-check page ends the run at once, and the next scrape comes about
six hours later. Five failed requests in a row end a run too. The stored prices stay until they are 7 days
old, and the site is deployed as usual. There is no second source.
[SETUP.md](SETUP.md#8-when-kiwicom-refuses-or-blocks) says how to read these cases and what to do when the
source does not recover.

## Run it locally, without live requests

None of these commands sends a request to Kiwi.com:

```bash
make venv          # .venv with Python 3.12 and the test tools
make test          # the offline test suite
make seed          # 45 days of replayed demo history
make web-install   # npm ci in web/
make dev           # the dashboard; Vite prints its address
```

`make seed` uses a fake of the source and writes demo bundles into `web/public/data/`. Restore that
directory before you commit; [SETUP.md](SETUP.md#7-local-development) has the command.

## Command line

`python` is `.venv/bin/python` here.

| Command | What it does |
|---|---|
| `python -m skywatch.run` | A live run: searches, scores, alerts, writes `data/` and the bundles. |
| `python -m skywatch.run --if-due` | The same, if the gate says that a scrape is due. |
| `python -m skywatch.run --dry-run` | Searches and scores, writes nothing and sends no alert. |
| `python -m skywatch.run --mock-api` | One run against the fake source, in simulated time. |
| `python -m skywatch.run --seed-demo` | 45 days of three runs a day against the fake source. |
| `python -m skywatch.run --reset-history --demo --yes` | Deletes the demo and mock state. |
| `python -m skywatch.run --help` | Lists every flag with its default. |

The exit code is 0 for a finished run, also when the source refused, no scrape was due or an alert secret
is missing. It is 1 after an internal error or a mistake in the settings, and 2 after a usage error or
when SkyWatch refuses a state file.

## Documents

- [SETUP.md](SETUP.md): repository settings, secrets, first scrape, local development, changed rules.
- [ARCHITECTURE.md](ARCHITECTURE.md): how the code works, with formulas and data formats.
- [.env.example](.env.example): every environment variable you can set.
- Workflows: [Scrape & Deploy](.github/workflows/scrape-and-deploy.yml), [CI](.github/workflows/ci.yml).
