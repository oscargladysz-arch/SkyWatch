# SkyWatch: how it works

SkyWatch is a personal flight-deal monitor. It watches one city in each of 119 nations from six US East Coast home airports and looks for three kinds of trips that fit the owner's calendar. About every six hours a GitHub Actions run asks Kiwi.com for live fares, compares each trip with its own price history, sends an alert when a price has clearly dropped, and publishes a static dashboard on GitHub Pages.

This document says how the parts work and why. [README.md](README.md) is the overview, [SETUP.md](SETUP.md) the guide for the owner. Four principles:

- **No cost.** There is no server and no database. All state is JSON in this repository (§6).
- **One source, asked politely.** It gets one request at a time, and a refusal (HTTP 401, 403 or 429, a redirect or a bot-check page) ends the run at once (§5.8).
- **A failure does not take the site down.** The stored prices stay, and the site is deployed as usual.
- **Every trip is judged alike,** against its own history. No nation is left out: a trip without a price says why (§7.3).

Words with one meaning in code, files and dashboard:

| Term | Meaning |
|---|---|
| home area | A group of home airports: `EWR` and `JFK`; `PHL`; `IAD`, `BWI` and `DCA`. A trip starts and ends in the same one. The code calls home airports origins. |
| trip type | `long_weekend` (Thursday to Sunday), `break_8` (8 to 10 days) or `break_11` (11 to 21 days), always in this order. |
| break | A window of the calendar for `break_8` and `break_11` trips. |
| blackout | A window of the calendar in which no day of any trip may fall. |
| term | A window of the calendar with classes on the `class_weekdays` (§5.2). |
| slot | The long weekend, or one break trip type in one break: `long_weekend`, `break_8@spring-2027`. |
| trip | One city and one slot: what has a price, a history and a score. Key: `REK:long_weekend`. |
| option | Two days, leaving home and being back home, that a trip may have today (§5.1). |
| offer | One round trip that the source sells, with price, flights, bags and booking link. |
| current fare | The cheapest stored offer of a trip that still counts (§7.2). |
| query | A digest of the rules that decide which offers a trip can have. Stored offers and price history belong to one query (§5.1). |
| search | One question to the source, for one trip (§5.4). |
| scrape | A live run that goes ahead and asks the source. |
| usual price | The median of the daily lowest prices of a trip on earlier days (§7.1). |
| deal score | The current fare against the usual price, 0 to 100, once a trip has prices from enough earlier days (§7.4). Until then it has a preview score (§7.5). |
| bundle | A JSON file that the dashboard loads (§9). |

**Counts in texts.** In every text for the owner (dashboard, alerts, notes, health reasons, run summary) the noun is singular after 1 and plural after any other count: `1 trip`, `0 trips`, `3 entries`. A verb follows the count, and so does the noun after a count written as a word (`one home airport`). A fraction takes the noun of its second number (`2/7 days`). Units (`h`, `km`, `%`) and words that are not nouns (`16 found`) never change. The helpers are `plural` in `skywatch/words.py` and in `web/src/lib/format.ts`.

**Days and times.** A trip runs from home to home: from the local day of the first take-off at a home airport to the local day of the last landing at one, both included. "Today" is the UTC date on which the run started. Timestamps are UTC (`2026-12-22T02:17:05Z`), flight times local to the airport (`2027-04-08T23:10`).

## 1. Layout and module rules

```
.github/workflows/  scrape-and-deploy.yml, ci.yml (§12)
config/         settings (§3), registry and its inputs (§4)
data/           live state, committed by the workflow (§6.2), except demo/ and cache/
schemas/        JSON schemas of the bundles (§9.6)
scripts/        build_catalog.py, the builder of the registry (§4)
tests/          Python tests (§14); web tests stand next to the web code
web/            dashboard (§10); public/data/ holds the bundles, committed with the state
skywatch/       the pipeline, in Python 3.12
  run.py        command line: flags, gate, order of a run, summary (§2, §11)
  __main__.py   lets python -m skywatch start run.py
  config.py     reads settings and environment, holds the live guard (§3, §5.7)
  catalog.py    loads and checks the registry (§4)
  trips.py      calendar, trip rules, slots, options, all trips, which offer fits (§5.1, §5.2)
  engine.py     current fares, samples, scores, coverage, alerts of a run (§7, §8)
  scoring.py    formulas (§7.4, §7.5)
  telemetry.py  record of every run, health rules (§15)
  export.py     writes the bundles (§9)
  models.py     records (flight, offer, fare, request), fixed sets of names
  links.py      links to Google Flights and to the dashboard (§7.2)
  colors.py     colors of the scores (§7.4)
  paths.py      file paths
  jsonio.py     JSON files (§6.1)
  timeutil.py   UTC times
  geo.py        distances
  words.py      counts in texts
  ingest/       asks the source (§5)
    pipeline.py   one run of ingestion (§5.7)
    plan.py       which trips, in which order, with which searches (§5.4)
    kiwi.py       search loop: pauses, budgets, stop rules (§5.6)
    wire.py       messages to the source and its answers (§5.3)
    http.py       HTTP client of one run (§5.9)
    provider.py   what the source did, and its status (§5.6)
  history/      keeps offers and prices (§6.2)
    statefile.py  common frame of the state files, guard between modes
    offers.py     stored offers of every trip (§5.5)
    baselines.py  daily lowest prices of every trip (§7.1)
  alerts/       finds and sends deals (§8)
    __init__.py   passes the new deals to the channels
    select.py     which trips are worth an alert, which of them are new
    ledger.py     alerts already sent, for the cooldown
    render.py     texts
    telegram.py   delivery by Telegram
    email.py      delivery by email
  demo/         invented data (§13)
    mock_api.py   the fake source
    pricing.py    its round trips and prices
    flights.py    its flights
    draw.py       its random numbers, drawn from the seed
    seed.py       replays a demo history
```

Which module may import what, and what has one place:

- The eight modules from `models.py` to `words.py` import nothing from `skywatch` at run time, so every module may import them.
- `trips.py` imports only `geo.py` and `models.py`, because `config.py` builds the trip rules with it.
- `history/` imports neither `ingest/` nor `engine.py`, and these two do not import each other: ingestion hands over a record of `models.py`.
- Only `run.py` imports `demo/`, and only in the runs that use it, so a live run never depends on it.
- The package files of `history`, `ingest` and `demo` define nothing: import a name from the module that defines it.
- Only `load_settings` in `config.py` reads the settings file, and only `misfit` in `trips.py` says whether an offer fits a trip (§5.2).
- Only `ingest/http.py` sends requests to the source, and only `alerts/telegram.py` and `alerts/email.py` send anything else.

## 2. What one run does

`python -m skywatch.run` starts one of four kinds of runs (§11 has all flags):

| Run | Flag | Asks | State | Bundles | Alerts |
|---|---|---|---|---|---|
| live | none | Kiwi.com, if the live guard allows it (§5.7) | `data/` | mode `live` | yes, unless `--no-alerts` |
| dry | `--dry-run` | the same | reads `data/`, writes nothing | none | no |
| mock | `--mock-api` | the fake source (§13) | `data/demo/mock/` | mode `mock` | no |
| demo | `--seed-demo` | the fake source, for many runs | `data/demo/seed/` | mode `demo` | no |

All bundles go to `web/public/data/`. The order of a live run:

1. **Flags and settings.** A wrong flag gives exit code 2, an error in `config/settings.yaml` exit code 1 (§3).
2. **The gate.** With `--if-due` the run goes on only when the newest live run that counts started at least 5 h 30 min ago (§11.1). The trigger is hourly, because GitHub starts only one to five of 24 a day; the gate keeps the pace of about six hours. A run that is not due prints one line and ends with exit code 0.
3. **`ran=true`** or `ran=false` goes into the file named by `GITHUB_OUTPUT`, this early so that the workflow also commits the state of a run that breaks later (§12.1).
4. **Checks.** A state file of another mode or in a broken format ends the run with exit code 2, before anything is sent or overwritten. Then the registry is loaded and checked (§4).
5. **Ingestion** (§5.7). The run loads the stored offers, drops those whose trip is gone or whose rules have changed, plans the searches, sends them one by one and stores what fits.
6. **Engine** (§7, §8). The fare of every trip comes from the stored offers. The lowest price confirmed today becomes the sample of the day. Then come scores and alerts, and price history and alert ledger are saved.
7. **Telemetry and bundles** (§15, §9). The record of the run gets its health and is saved, then the bundles are written.
8. **Summary** (§11.2). The run prints what it did and ends with exit code 0, also when the source failed or blocked it.

**How far one run gets.** A run sends at most 250 searches, which takes about 17 minutes. In the rehearsal of 2026-12-23 all 363 trips together took 745, so about three scrapes reach every trip once: first the trips that were never asked for, then the best current deals, then those with the oldest attempt (§5.4). The others keep their stored offers and stay on the dashboard.

**When a run breaks.** An unexpected error after step 3 gives exit code 1. The run is recorded as `ERROR`, and the bundles are written from the stored state where possible. The gate counts it only if ingestion had already reported the source as `ok`, `blocked` or `disabled`; otherwise the next hourly run tries again. §12.1 says what the workflow does then.

The other runs:

- **Dry run:** the same steps and searches, but it writes only the line of step 3 and sends no alert.
- **Mock run:** it skips steps 2 and 3 and reads no secret. The fake source answers in the format of the real one and in simulated time, so the whole live path runs without network or waiting.
- **Demo run:** it deletes the state files of its directory and replays 45 days with three runs a day: steps 5 to 7 without alerts for each, and the bundles once, at the end.

State files and bundles name their mode. A run refuses state of another mode, and mock and demo runs refuse the live `data/` directory, so invented prices never reach the live history.

## 3. Settings

`config/settings.yaml` holds every value that can be tuned, each with a comment. SETUP.md §9 explains the usual changes and which trips each one starts again.

**How it is read.** `schema_version` must be 2, and `origins` and `calendar` with its `name` are required. Every other key has a default in the code. The file lists them all, except `return_slack_minutes` of `long_weekend` and `break_8`, which use the one of `trips`. An unknown key is an error, and so is a key that occurs twice, so a typing mistake cannot go unnoticed.

**Errors.** Every violation is a `ConfigError` whose message names the key, such as `kiwi.min_gap_seconds must be at least 1`. Impossible dates (`2027-06-31`) and broken YAML end the same way: exit code 1, before the run sends or writes anything. Two checks of the table need the registry and come later (§2, step 4): `origins` and the codes of `kiwi.self_transfer`. They end the run with exit code 1 too, but after `ran=true`, so it is recorded as `ERROR`.

| Section | What it decides | Main checks |
|---|---|---|
| `origins` | The home airports, in display order. | Equal to `config/origins.json` (§4): another home airport is a code change. |
| `home_areas` | Where a trip may start and end. | Every home airport in exactly one area. |
| `search` | The range of days: departure at least `min_lead_days` after today, return at most `horizon_days` after it. | `currency` is `usd`. `market` is the two-letter country of the Google Flights links. |
| `calendar` | The weekdays and the terms with classes, breaks, blackouts and a note for the dashboard. | Ids of lower-case letters, digits and hyphens, unique per list. Breaks do not overlap. |
| `trips` | Weekday, lengths, the last day of the long weekends (null = none), travel-time limits (null = none), the extra time for the way home, first hours of the first day (§5.2). | 1 to 6 nights, `days_min` not above `days_max`, hours 0 to 23. `class_day_from_hour` names home airports only. |
| `kiwi` | Whether and how the source is asked (§5.6), and which cities may need a self-transfer. | `self_transfer` holds city codes of the registry. `user_agent` is plain ASCII, because it goes into a header. |
| `state`, `history` | How long an answer counts, how many days of prices are kept, and how many a deal score needs. | `window_days` above `min_baseline_days`. |
| `scoring`, `alerts` | The drop that scores 100 (§7.4); when a deal is sent, and when again (§8). | The ledger keeps an alert at least as long as the cooldown lasts. |
| `dashboard`, `schedule`, `telemetry` | The address for links in alerts; the cadence and its tolerance (§11.1); how many runs the telemetry keeps. | A test compares `cron` with the workflow. |

The tests run on a copy of their own, so a new break or limit fails none of them; §14 says what they check in this file.

**A changed rule starts trips again.** The query of a trip (§5.1) covers all that decides which offers fit: home areas, airports of the city, break dates, blackouts, weekday, lengths, last day of the long weekends, limits, first hours, class days, range of days and self-transfer. When it changes, the trip loses its stored offers and its price history, because prices found under different rules cannot be compared. A new id for a break does the same to its trips. Names, search budgets, scoring and alert settings start no trip again.

### 3.1 Environment variables

All are optional, and the fare source needs no key. A blank value counts as missing.

| Variable | Purpose |
|---|---|
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Alerts by Telegram; both are needed. |
| `RESEND_API_KEY`, `ALERT_EMAIL_TO` | Alerts by email through Resend; both are needed. `RESEND_FROM` sets the sender. |
| `SMTP_HOST`, `SMTP_USER`, `SMTP_PASS`, `ALERT_EMAIL_TO` | Email through an SMTP server, when Resend is not set up or fails. `SMTP_PORT` is 587 unless given; every port but 465 uses STARTTLS. `SMTP_FROM` sets the sender. |
| `SKYWATCH_DASHBOARD_URL` | The address for links in alerts; it wins over `dashboard.url`. The workflow sets it. |
| `SKYWATCH_ALLOW_LIVE` | `1` allows requests to the source from any machine (§5.7). |
| `GITHUB_ACTIONS`, `RUNNER_ENVIRONMENT`, `ACT` | Otherwise requests need `true`, `github-hosted` and no `ACT` at all, as on GitHub's own runners. |
| `GITHUB_OUTPUT` | The file that tells the workflow whether the run went ahead (§2, step 3). |

`.env.example` lists the ones for a local machine and says how to load them; the code reads no `.env` file.

## 4. The registry

`config/targets.json` says what SkyWatch watches: 119 nations in 15 regions, one city in each, 141 airports, and the six home airports. It is committed but never edited by hand. `scripts/build_catalog.py` generates it from:

| Input | Holds |
|---|---|
| `config/nations_master.json` | The nations with ISO code, name, region and continent, in the order of the registry. |
| `config/origins.json` | The home airports with names, positions and time zone. |
| `config/city_selection.json` | The choice made by hand: city and airports of each nation, its center, the notes for gateways. |
| reference data | Names, positions, countries and time zones of cities and airports. |

The reference data are public files of Travelpayouts; they need no key and hold no fares. The builder downloads them, keeps them for a day in `data/cache/`, and uses the committed subset in `config/reference/` when the download fails or contradicts the selection. `--offline` uses the subset alone, `--refresh-reference` rewrites it, and `--check` writes nothing and gives exit code 3 when the committed files are out of date. The same inputs give the same bytes.

**What is checked.** The builder writes nothing when a nation is missing or not on the list, when a city or an airport is unknown, belongs elsewhere or has no flights, when two cities share a code or an airport, or when `kiwi.self_transfer` names a city that is not in the result. Every run checks the registry again: the nations and their order against `nations_master.json`, the home airports against `origins` in the settings, the codes of `kiwi.self_transfer` against the cities. A violation ends the run with exit code 1. The tests hold the nations and the home airports a second time, so neither can change by accident.

**City codes.** 19 cities have several airports, and 13 city codes are not airport codes: `TYO` stands for `HND` and `NRT`. A search therefore names the airports, never the city (§5.3). Delhi has `DEL` alone, because the source takes the code of its second airport for another city.

**Gateways.** Four nations have no commercial airport and use one in a neighboring country: Monaco has Nice (`NCE`), Andorra Barcelona (`BCN`), Liechtenstein Zurich (`ZRH`) and San Marino Bologna (`BLQ`). Nation and city carry `is_gateway` and a `gateway_note`, which the dashboard shows.

**To change a city or its airports,** edit `config/city_selection.json`, run the builder with `--refresh-reference` and commit `config/`. A city of `kiwi.self_transfer` must be changed in `config/settings.yaml` before the builder runs, and for the tests in `tests/fixtures/settings.yaml` and `web/scripts/make-sample-data.mjs`. Some tests name cities, such as `LIM` and `TYO`. The trips of that city start again (§3).

## 5. Ingestion

Ingestion asks Kiwi.com for the trips of the owner's calendar and keeps the offers that fit. The rules of a trip are in `skywatch/trips.py`, everything about the source is in `skywatch/ingest/`: `plan.py` (which trips, which searches), `wire.py` (messages), `kiwi.py` (the loop), `provider.py` (how it ended), `http.py` (the client) and `pipeline.py` (one run). `skywatch/history/offers.py` stores the result.

### 5.1 Trips and slots

A **trip** is a city and a **slot**, and a slot is one type of trip in one part of the calendar. Every trip has its own current fare and its own price history. The key of a trip is `{city}:{slot}`, for example `REK:long_weekend` or `TYO:break_11@postgrad-2027`. The home airport is not part of it: a search asks for all six at once and the cheapest offer counts.

Dates run from home to home. A trip starts on the local day of the first take-off at a home airport and ends on the local day of the last landing at one. The number of days counts both.

| Type | Slot | Days | Limit out / back |
|---|---|---|---|
| `long_weekend` | `long_weekend`, one for the whole year | leaves on Thursday, is back 3 days later, by `trips.long_weekend.last_day` | 360 / 405 min |
| `break_8` | `break_8@{break}`, one per break | 8 to 10 days inside the break | 600 / 645 min |
| `break_11` | `break_11@{break}`, one per break | 11 to 21 days inside the break | 1440 / 1440 min |

A pair of days that follows this rule is an **option** of the slot if it also leaves on or after today + `min_lead_days`, is back on or before today + `horizon_days`, and touches no blackout. Today is the UTC date on which the run started. A slot exists when its type is enabled and its break has at least `days_min` days, and only slots with an option today have trips. When no slot has one, a run has nothing to search until the calendar gets a new break. In slot order the long weekend comes first, then `break_8` and `break_11` of each break, by date.

A city gets a type of trip only when the fastest conceivable flight stays within the limit out. That time is `60 × (km / 900 + 0.4)` minutes for the great-circle distance to the nearest home airport. On 2026-12-23 this made 363 trips to 119 cities:

| Slot | Options | Trips | Planned searches per trip (§5.4) |
|---|---|---|---|
| `long_weekend` | 26 | 15 | 4 |
| `break_8@spring-2027` | 9 | 55 | 1 |
| `break_11@spring-2027` | 1 | 119 | 2 |
| `break_8@postgrad-2027` | 159 | 55 | 1 |
| `break_11@postgrad-2027` | 506 | 119 | 2 |

**The query of a trip.** `Trip.query` is a fingerprint of 12 hexadecimal digits. It covers everything that decides which offers a trip can have: home airports and home areas, the airports of the city, the rule for its days, both limits, `first_day_from_hour`, `min_lead_days`, `horizon_days`, the blackouts (for a long weekend all of them, for a break trip those that touch the break), and whether a self-transfer is allowed. If class days have another first hour at one of the home airports (§5.2), the class days on which the trip can leave and the first hours of all home airports belong to it too; a term changes no other trip. Stored offers and price histories belong to one query. So a changed rule starts the trips it concerns again, and prices found under different rules are never compared. Names, the order of lists, the search budget and the day do not change it. The id of a break is part of the trip key, so a new id also starts its trips again.

### 5.2 What an offer must fulfil

An offer is one round trip of an answer: the price for one adult in economy, with the flights of both directions. Only `trips.misfit` decides whether it fits a trip. It gives the first reason that applies:

| Reason | The offer does not fit because |
|---|---|
| `airport` | it does not land at and leave from airports of the city, or it does not come back into the home area it started from |
| `dates` | its days are no option of the slot, it takes off before the first hour that counts on that day at its airport, or it is a long weekend whose flight home lands on another day than it takes off |
| `time` | one direction, layovers included, takes longer than its limit |

- **Home areas** (`home_areas`) are `[EWR, JFK]`, `[PHL]` and `[IAD, BWI, DCA]`. Out from JFK and back to EWR fits, out from JFK and back to DCA does not. At the destination the two airports may differ.
- **The first hour** counts on the first day of a long weekend and of a break. A trip takes off at `first_day_from_hour` (5, local time) or later. This leaves out flights shortly after midnight, for which you would leave home the evening before. On the other days of a break any hour fits.
- **Class days** are the `class_weekdays` (Monday to Thursday) of a term, in a break only its first day. When the first day of a trip is one, `class_day_from_hour` replaces the first hour at the airports it names: 17 at IAD and BWI, 16 at DCA. The last class ends at 2 PM in Washington; the rest is an estimate of the way to the airport and the check-in. The other airports keep `first_day_from_hour`, by the owner's choice. This concerns 14 of the 49 long weekends, and the trips in spring break that leave on its first day, March 4.
- **Limits** hold to the minute. The limit of the flight home is `return_slack_minutes` above that of the flight out: 45 for long weekends and trips of 8 to 10 days. Trips of 11 to 21 days have a value of their own, 0, so they get 24 hours each way.

Every offer is checked, because the source cannot be asked for exactly these rules and a search asks for a little more (§5.3).

### 5.3 The source and its message format

`https://mcp.kiwi.com` is Kiwi.com's public server for AI assistants. It speaks the Model Context Protocol: JSON-RPC 2.0 in POST requests. It is free, needs no key and answers with live fares. One search takes several airports on both sides, ranges of days and nights, and some filters. It lists at most 15 round trips, the cheapest first.

Measured on GitHub-hosted runners on 2026-12-22 and 23, in 1,400 trial searches and two rehearsals over all 363 trips with 686 and 745 more, all answered with HTTP 200:

| What the source does | What follows |
|---|---|
| An answer usually takes 0.3 to 2.5 s; the slowest took about 9 s. There are no rate-limit headers. | SkyWatch sets its own pace (§5.8). |
| A wide search leaves out cheap trips that a narrower one shows. | A trip gets a few narrow searches (§5.4). |
| `max_fly_duration` is in whole hours and applies to each direction. It hid no cheaper fare that fits: of 16 planned searches of 2026-12-23, tried with and without it, 14 gave the same cheapest one and 2 gave none either way. Nights count at the destination. The return date is the day of the take-off, not of the landing. | A search asks for a little more than the rule. |
| Nothing makes a trip end where it started: all 15 results for Lima left from EWR and came back to DCA. | `misfit` checks the home area, and a follow-up asks for one area at a time. |
| An unknown airport and a route without fares give the same empty answer. One code is misread: `DXN`, the second airport of Delhi, gives flights to Colombo. | A wrong airport code shows only as a city without prices. Delhi is searched with `DEL` alone. |
| What it sells changes within hours: fares to Vientiane and Pohnpei seen at 02:03 UTC were gone at 03:45. It has nothing for Cuba and next to nothing for Micronesia. For the 63 trips of 11 to 21 days without a price on 2026-12-23, one more search, for the fastest round trips (in spring break from EWR, JFK and PHL), found none that fits either. | An empty answer is a normal result. |
| It does not sell every airline. Among 13,464 round trips in the trial answers of 2026-12-22 there was no flight of United, Delta or Southwest, and searches limited to chosen airlines found none of theirs either, not even within the United States. | The dashboard and the README say so, and every trip with a price has a link to Google Flights to compare. |
| The flight out and the flight home are often two one-way tickets, also of different airlines. | Each direction is one ticket, the whole trip may be two. |
| It names the airline whose number the flight has on the ticket, not the one that flies. | SkyWatch shows that name: a JetBlue flight by way of Doha is one of Qatar Airways. |

**Requests.** A session begins with `initialize` (protocol version `2025-06-18`) and the notification `notifications/initialized`. Every search is a call of the tool `search-flight`. One of the four searches for long weekends in Reykjavik on 2026-12-22, wrapped for reading:

```json
{"jsonrpc":"2.0","method":"tools/call","id":10,"params":{"name":"search-flight","arguments":{
 "flyFrom":"EWR,JFK,PHL,IAD,BWI,DCA","flyTo":"KEF,RKV",
 "departureDate":"25/03/2027","departureDateTo":"01/07/2027","nights_in_dst_from":2,"nights_in_dst_to":3,
 "adults":1,"cabinClass":"M","currency":"USD","sort":"price","fly_days":"4","ret_fly_days":"0",
 "dtime_from":5,"max_fly_duration":7,"allow_self_transfer":false,"allow_diff_airport_connection":false}}}
```

- Weekdays are texts that count from Sunday = 0, so Thursday is `"4"`. A break sends the days of the flight home (`returnDate`, `returnDateTo`) instead of weekdays.
- Hours are whole local hours, inclusive: `dtime_from` is the earliest take-off of the flight out, `ret_dtime_to` the latest one of the flight home.
- `price_from` asks for a further page of a list (§5.4).
- The last two arguments count as true when they are missing. False guarantees one ticket per direction. They are left out for the cities of `kiwi.self_transfer`, which Kiwi.com reaches only, or far cheaper, with a change to another ticket or airport on the way.

**Answers.** The body is JSON or an event stream, and the message with the `id` of the request counts. An answer to such a search, cut to one itinerary and to the fields that are read (the link is made up):

```
event: message
data: {"id":10,"result":{"isError":false,"structuredContent":{"currency":"USD","error":null,"itineraries":[
 {"id":"20a1062e51b451b7f7dc19cb_0|20a1062e51b451b7f7dc19cb_1","tripType":"return","price":460.0,
 "bookingUrl":"https://kiwi.com/u/test000001","baggage":{"personalItem":1,"cabinBag":1,"checkedBag":0},
 "outbound":{"durationSeconds":20700,"segments":[{"from":"JFK","to":"KEF","carrier":"FI","carrierName":"Icelandair",
  "departureTime":"2027-04-08T23:10:00","arrivalTime":"2027-04-09T08:55:00"}]},
 "inbound":{"durationSeconds":22500,"segments":[{"from":"KEF","to":"JFK","carrier":"FI","carrierName":"Icelandair",
  "departureTime":"2027-04-11T19:50:00","arrivalTime":"2027-04-11T22:05:00"}]}}]}}}
```

- Times are local, without a zone. Prices are rounded to whole dollars, travel times up to whole minutes. Stops and airlines come from the segments. The name of an airline gives way to its code when it is longer than 60 characters or holds a web address, because it goes into the alerts.
- An itinerary that breaks the format is skipped and counted. When only the bags are incomplete or the link is not Kiwi.com's, the offer is kept without them.
- The whole answer is invalid when no message has the `id`, when it reports an error (dates in the past set only the `error` field), when prices are not in USD, or when the list is missing or nothing in it can be read. An empty list is valid.
- A **hidden-city ticket** goes on to another airport, and you would have to skip its last flight, which airlines forbid. The source lists such tickets like ordinary fares. Only the `id` gives them away: its parts, joined by `|`, name every flight of the tickets, so there are more parts than flights shown. They are left out and counted on their own.

### 5.4 Plan and searches

**Which trips.** The plan of a run holds every trip once:

1. trips without a record: slot by slot, the nations in the order of the registry;
2. the current deals, the biggest drop first, at most `recheck_deals` (15), so that the best deals stay fresh;
3. all others, beginning with the oldest attempt.

A current deal is a stored price at least 5% below the median of at least `min_baseline_days` (7) earlier days (§7.4). A failed attempt counts as an attempt, so a trip that always fails holds up no other. Only an attempt that ends the whole run leaves the trip where it was (§5.6). One run gets through a part of the plan and the next one goes on: the 745 searches of the last rehearsal are about three runs.

**Why several narrow searches.** The source leaves cheap trips out of the list of a wide search. For trips of 11 to 21 days, measured in 20 cities, one search over all lengths (7 to 20 nights) was on average 3% and at worst 25% above the cheapest trip found. Two searches, 7 to 9 nights and the rest, were 0.4% and 5% above it. Splitting the departure days changed almost nothing there. But one search for all weekends of a year missed the cheapest ones, and for spring break one search per day of the flight home found trips that the search for both days left out. Hence these planned searches, whose offers count together:

| Trip | Planned searches |
|---|---|
| long weekend | the weekends still possible, in at most four groups of about the same size; Thursday to Sunday, 2 to 3 nights |
| break with one possible last day (spring break, 11+ days) | two: flights home that take off on that day, and on the day before; 1 to 10 nights |
| other `break_8` trip | one: 5 to 9 nights |
| other `break_11` trip | two: 7 to 9 nights, and 10 to 20 nights |

What they ask for follows from what can fit:

- A break trip of N days has N − 1 nights, less those lost on the way: up to two when the limits out and back add up to at most 24 hours (`break_8`), otherwise up to three (`break_11`). With one possible last day the dates alone fix the length, so the nights begin at 1.
- A flight home can land the day after its take-off, so its days begin one day before the first possible last day.
- `max_fly_duration` is the limit of the flight home, rounded up: 7, 11 or 24 hours.
- `dtime_from` is the earliest first hour (§5.2) of its days and airports, so 5 for a long weekend and for spring break with 11+ days. It is left out when a trip may leave at any hour on one of the days. The source takes one hour for all airports. So on class days the answers also hold flights from Washington that take off too early, and `misfit` leaves them out. Separate searches for Washington were tried on 2026-12-23: they found no cheaper long weekend in 6 cities and no cheaper trip of 11 days in spring break in 14 cities. For 8 to 10 days in spring break, searches split by the first day were 1% and 3% cheaper in 2 of 10 cities, too little for a second search.
- When only one last day is possible, `ret_dtime_to` is the last hour from which the fastest conceivable flight still lands on it. If there is none, that search is left out.

Flights home that take off two days before the first possible last day fall outside. Within 24 hours only a flight from a city behind New York time can do that, late in the evening and with nearly the full 24 hours. A trip type without a limit would also miss trips that lose more than three nights on the way.

**Follow-ups.** The answers decide what is asked next. A list with an offer that fits is done, because the rest of it costs more. The others are followed as long as nothing fits the trip. Once something does, a list is followed only when it is full (15 itineraries) and its next page would begin below the cheapest fare so far that fits. A trip gets at most three such rounds:

1. **Home areas.** Trips came back into another home area: one search for each home area, over all days of the trip and from the earliest first hour of its airports. They replace all other follow-ups of the round.
2. **Too slow.** Flights were over the limit: the same search with the limit of the flight out (6 or 10 hours), so that slow flights do not fill the list. It leaves out trips whose flight home needs the extra 45 minutes; those are left to rule 3. Trips of 11 to 21 days have one limit for both ways and need no such search.
3. **Next page.** A full list goes on with `price_from`: its highest price, or one dollar more when all its prices are equal.

Rules 1 and 2 look at first pages only. Rule 3 is mainly for lists that hidden-city tickets fill: in the trials of 2026-12-22 the first fare that fits a trip after graduation was on page 2 for Stockholm ($653) and on page 3 for Copenhagen ($766) and Helsinki ($1,063).

### 5.5 Stored offers

`state/offers.json` (§6.2) has one record for every trip that was asked for:

| Field | Meaning |
|---|---|
| `query` | the query of the trip (§5.1); a record of another query counts as none |
| `tried` | start of the newest run that got through with the trip, answered or not |
| `checked` | start of the newest run that got an answer, null without one; it differs from `tried` when the newest attempt failed |
| `offers` | at most five offers that fit, the cheapest first, each on another departure day |

A complete answer replaces the whole record, also when nothing fits, so a fare that is no longer sold disappears. A failed attempt moves only `tried`. Every run begins by dropping trips that no longer exist and records of another query, and its notes say how many trips a changed rule started again.

An offer counts while its record was answered at most 168 hours ago (`fare_ttl_hours`) and its departure is not before the first possible day. The first one is the current fare of the trip, the others are its alternatives (§7.2).

### 5.6 The loop, stop rules and provider status

**Session.** Of the answer to the notification (HTTP 202, empty) only a hard stop counts. Every later request carries the protocol version the server chose and its session id, if it gives one; so far it gives none. A failed `initialize` counts as a failed request and is tried again. After a search that ends with HTTP 404 the session is opened again, because that is how a server says that it no longer knows it.

**One trip.** The planned searches go out first, then the follow-ups. When all were answered, the record is replaced. The first failed search ends the trip: the attempt is noted, the remaining searches are not sent, and fares found until then are not stored, because the price of a day has to be the cheapest of all searches (§7.1). A trip that a stop rule cuts off keeps its record and its place in the plan. To lose few answers that way, a trip is not begun when its planned searches no longer fit into the budget.

**Answers.** The first row that applies decides:

| Answer | Outcome | Effect |
|---|---|---|
| none: timeout, connection error | `error` | a failed request |
| HTTP 401, 403 or 429 | | the run stops: `http_block` |
| HTTP 3xx | | the run stops: `redirect` |
| an HTML page, with HTTP 5xx only if it speaks of a challenge or captcha | | the run stops: `bot_check` |
| HTTP 5xx | `error` | a failed request |
| another HTTP 4xx, or an invalid body (§5.3) | `invalid` | a failed request |
| at least one offer fits | `found` | ends a row of failures |
| no offer fits | `empty` | ends a row of failures |

**Stop reasons.** Before every request but the first the loop pauses for `min_gap_seconds` (3) and then checks the time.

| Stop reason | When |
|---|---|
| `all_checked` | the plan is done |
| `request_budget` | `max_requests_per_run` (250) searches were sent, or the next trip does not fit in; the two requests that open the session do not count |
| `time_budget` | `time_budget_seconds` (1200) have passed since the first request |
| `error_streak` | `max_error_streak` (5) requests in a row failed |
| `http_block`, `redirect`, `bot_check` | the hard stops: the server does not want the requests |
| `disabled` | nothing was sent (§5.7) |

250 searches take about 17 minutes; the time budget is for days on which the source is slow (§12.1). When an exception ends the loop, there is no stop reason (§5.7).

**Provider status.** The first that applies: `disabled`; `blocked` after a hard stop, even if searches were answered before it; `ok` when a search was answered or the plan is done; else `error`. The gate counts a blocked run like a good one (§11.1), so SkyWatch does not come back sooner after a block. Health follows from the status and the outcomes (§15).

The notes of a run say why it ended early (`HTTP 403 from the source after 1 request`) and how many itineraries were skipped or left out. `last_error` is the note of a hard stop or an error streak. When no search was answered, it is the last failure, or that the run ended before its first search.

### 5.7 One run of ingestion and the live guard

The steps in order:

1. Load the offers and the price histories, and drop what no longer counts (§5.5).
2. Decide whether to send: `kiwi.enabled` first, then the live guard.
3. Make the plan and run the loop. An unexpected exception in the loop is contained: the run goes on with the answers it has, without a stop reason, and its health is DEGRADED. The trip it was at keeps its place in the plan.
4. Report status, stop reason, counters and notes to the telemetry. This comes before saving, so that the gate can judge the run even when saving fails.
5. Save the offers (not in a dry run) and count how fresh they are (§9.3).

So a failure of the source never fails a run: the stored offers are scored and shown as before. A state file that cannot be used does (§6.2).

**Live guard.** A live run and a dry run send requests only from a GitHub-hosted runner: `GITHUB_ACTIONS` is `true`, `RUNNER_ENVIRONMENT` is `github-hosted`, and `ACT` is not set (`act`, a tool that runs workflows on your own machine, sets it). Anywhere else the run sends nothing, ends with `disabled` and works with the stored offers. `SKYWATCH_ALLOW_LIVE=1` opens the guard on any machine. Mock and demo runs only use the fake source (§13).

The log has one line per request:

```
request 57: REK:long_weekend [EWR,JFK,PHL,IAD,BWI,DCA out 2027-03-25..2027-07-01 from 5:00, 2-3 nights, at most 7 h] -> found (6 of 9 fit, cheapest $561), 1832 ms
```

### 5.8 Rules of conduct

SkyWatch is a guest on a free public server. These rules always hold:

- One request at a time, a pause before every request but the first, and a fixed budget per run.
- An honest name: `User-Agent: SkyWatch/1.0 (personal flight-deal monitor)`. No imitation of a browser, no proxies, no cookies from an earlier run.
- A failed search is not sent again in the same run. HTTP 401, 403 or 429, a redirect or a bot-check page ends the run at once; five failed requests in a row end it too. SkyWatch does not work around a block.
- Only `search-flight` is called. Another tool of the server sends feedback to Kiwi.com and is never used.
- Live requests come only through the live guard. No test sends a request to a real host.
- Kiwi.com's terms allow personal, non-commercial use. SkyWatch names Kiwi.com as the source of every price, links to its booking pages and uses no logo.

### 5.9 The HTTP client

Only `http.py` sends requests to the source. A run has one client, closed at its end.

- It sends a JSON POST to `base_url` and accepts JSON and event streams. Proxy settings of the environment are ignored, redirects are not followed, and the cookie jar starts empty and lives in memory.
- 401, 403, 429 and 3xx end a request at its headers, so a body that stalls or breaks off cannot hide them.
- Any other answer must be complete `timeout_seconds` (60) after sending, or it does not count. Every single wait has the same limit, so a body that stalls or trickles in holds the run for two minutes at most.
- A transport failure never raises: the request ends without a status and with an error text. Every error text is one line of at most 2,000 characters, without addresses that start with a scheme (`https://`) or with `www.`.

## 6. Persistence

All state is JSON in the repository. Every run starts from the last commit, and the workflow commits what the run changed.

### 6.1 Git hygiene

There is no database and no binary file, so every change can be read as a diff. These rules keep the diffs small:

- `skywatch/jsonio.py` writes every file: sorted keys, no spaces, UTF-8, no NaN or infinity, a newline at the end, one top-level key per line. The big collections (`trips`, `entries`, `runs`) have one entry per line, so one changed trip is one changed line.
- A file is written only when its content changes, and it is replaced in one step. A run that is killed leaves no half-written file.
- Prices are whole dollars and latencies whole milliseconds. Percentages, scores, medians and seconds have one decimal. Times are UTC (`2026-12-22T02:17:05Z`), except flight times, which are local (`2027-04-08T23:10`).
- Everything has a limit: 5 offers per trip, 180 days per price series, 30 days of sent alerts, 60 runs.
- A nation bundle holds no time of the export, so a nation without news keeps its bytes.
- The workflow makes one commit per run that scraped, with `data/` and `web/public/data/`. After a failed scrape the old bundles stay, but the record of the run is committed, for the gate and for the page (§12.1). `.gitignore` leaves out demo data, caches and what a killed write leaves in `data/`.
- `.gitattributes` sets LF line ends and marks generated files. The saved answers in `tests/fixtures/kiwi/` keep their CRLF line ends, which are part of the format.

### 6.2 State files

| File in `data/` | Module | Holds |
|---|---|---|
| `state/offers.json` | `history/offers.py` | the stored offers of every trip (§5.5) |
| `history/trip_baselines.json` | `history/baselines.py` | one price per trip and day (§7.1) |
| `alerts_sent.json` | `alerts/ledger.py` | the deals that were sent (§8) |
| `telemetry.json` | `telemetry.py` | the newest runs and the state of the source (§9.3) |

A mock run has the same four files in `data/demo/mock/`, the demo seed in `data/demo/seed/`. Every file holds `schema_version` (2) and `mode` (`live`, `mock` or `demo`). `updated_at` is the start of the run that last changed the content. `telemetry.json` has `generated_at` instead, the end of its run.

**Guards.** A run loads only files of its own mode, and a mock or demo run never reads or writes `data/` outside `data/demo/`, so invented prices cannot get into the live history. Every run checks its four files before the first request. Broken JSON, another mode, another schema version or a broken record in `offers.json` ends the run with exit code 2 before any state is written; the message names the file and the command that deletes the state (§11). Broken entries of the price histories and of the sent alerts are only left out, with a warning.

**Order.** `offers.json` is saved after the loop, `trip_baselines.json` after scoring, `alerts_sent.json` only when an alert was sent, then `telemetry.json` and the bundles. A run that fails on the way keeps what it has saved and still records itself in `telemetry.json`. A dry run and a run that is not due (§11.1) change no file.

The examples come from a week of mock runs with a test notifier, so `mode` is `mock` and `link` is null. They show Buenos Aires, spring break, 11+ days.

**`offers.json`:**

```json
{
"mode":"mock",
"schema_version":2,
"trips":{
"BUE:break_11@spring-2027":{"checked":"2026-12-29T02:17:05Z","offers":[{"back":{"arr":"2027-03-14T01:56","by":["Copa Airlines"],"dep":"2027-03-13T12:55","from":"AEP","min":901,"stops":["PTY"],"to":"PHL"},"bags":[1,1,0],"link":null,"out":{"arr":"2027-03-05T11:47","by":["Copa Airlines"],"dep":"2027-03-04T20:25","from":"PHL","min":802,"stops":["PTY"],"to":"AEP"},"usd":602}],"query":"8a1632d760aa","tried":"2026-12-29T02:17:05Z"}
},
"updated_at":"2026-12-29T02:17:05Z"
}
```

`bags` counts the personal items, cabin bags and checked bags in the price, or is null when the source does not say all three. `link` is a page of Kiwi.com or null. `dep` and `arr` are local times, `min` is the travel time in minutes with layovers, `by` names the airlines. A stop is one airport, or `LGW/LHR` when you change airports. The format is strict: a missing or unknown key, an impossible value or a wrong order breaks the file, and the message names the trip.

**`trip_baselines.json`,** the line of this trip:

```json
"BUE:break_11@spring-2027":{"query":"8a1632d760aa","series":{"2026-12-22":903,"2026-12-23":906,"2026-12-24":910,"2026-12-25":914,"2026-12-26":919,"2026-12-27":597,"2026-12-28":599,"2026-12-29":602},"stats":{"max":919,"median":904.5,"min":597,"p25":601.3,"sample_days":8}}
```

A sample is the lowest price that the runs of one UTC day confirmed. Series are cut to `window_days`, and trips that no longer exist are dropped. `stats` covers the whole series and is only for people who read the file. The usual price behind scores and alerts leaves out the current day (§7.1): here it is 906.

**`alerts_sent.json`,** one entry per deal that at least one channel sent:

```json
{"channels":["telegram"],"depart_date":"2027-03-04","drop_pct":33.6,"median":906.0,"price_usd":602,"return_date":"2027-03-14","sent_at":"2026-12-29T02:17:05Z","trip":"BUE:break_11@spring-2027"}
```

The cooldown (§8) reads the trip, the dates, the price and `sent_at`; the other fields are for the owner. Entries older than `ledger_retention_days` go when the next alert is sent.

**`telemetry.json`,** some of its lines:

```json
"generated_at":"2026-12-29T02:35:30Z",
"health":{"reasons":[],"status":"HEALTHY"},
"providers":{"kiwi":{"last_error":null,"last_ok_at":"2026-12-29T02:35:30Z","latency_ms":{"avg":1415,"max":2498,"n":251,"p50":1443,"p95":2392},"requests":{"errors":4,"http_429":0,"ok":247,"total":251},"status":"ok"}},
```

`current` is the record of the newest run, and `runs` holds the newest `max_runs` records, the oldest first. The gate reads them (§11.1), and the exporter copies the document unchanged to the dashboard. Three values can come from an earlier run: `last_ok_at` is the end of the newest run that was `ok` and got an answer, `last_error` stays when a run sends nothing and has no error of its own, and `freshness` stays when a run fails before it is computed.

## 7. History and scoring

`skywatch/engine.py` turns the stored offers into scored trips, in ten steps:

1. The run day, the UTC date of the start, decides which trips exist (§5.1).
2. The price histories and the alert ledger are loaded (§6.2). The offers come from ingestion (§5.7).
3. Every trip gets its current fare and the alternatives, or the reason why it has none (§7.2, §7.3).
4. Every fare that this run confirmed adds a sample to the history of its trip (§7.1).
5. The samples of earlier days give the usual price, the status and the deal score (§7.3, §7.4).
6. Every trip with a fare gets a preview score (§7.5).
7. The trips are counted (§7.6).
8. The alerts are selected and sent (§8).
9. The histories are saved, and the ledger when an alert was sent. A dry run saves neither.
10. The telemetry gets the stage counts `engine` and `alerts`, the exporter the scored trips (§9).

When a run breaks before that (§2), the stored offers are scored for the bundles only: nothing is fresh, sent or saved.

From run to run a trip keeps only its offers, its samples and its ledger entries. All trips are scored by the same formulas against their own history, without weights for regions or countries.

### 7.1 Samples and baselines

`skywatch/history/baselines.py` keeps one series per trip with one sample per UTC day: the lowest current fare that the runs of that day confirmed. A day without a confirmed fare has no sample. A trip has an answer only when all its searches were answered (§5.6), so the samples of different days can be compared.

A series belongs to one query of the trip (§5.1); with another query it starts again. It holds the last `history.window_days` (180) days, the run day included.

The **baseline** is computed in every run, from the days before the run day:

| Field | Content |
|---|---|
| `median` | the **usual price**, the only field that the deal score uses |
| `p25` | the lower quartile (inclusive method) |
| `min`, `max` | the lowest and the highest sample |
| `sample_days` | the number of days, which decides the status (§7.3) |

The usual price is a median because one very cheap or very expensive day hardly moves it. With an even number of samples it is the middle between the two in the center. This has three effects:

- Today's price counts from tomorrow on, so a usual price can change overnight without a new search.
- A price that stays low becomes the usual price.
- When the cheapest date is over or sold out, the price rises to that of the next cheapest one and counts as above usual until the usual price has followed.

### 7.2 Current fare and links

A stored offer counts while its answer is at most `state.fare_ttl_hours` (168) hours old and its departure is still possible (§5.5). The cheapest comes first.

- The first offer is the **current fare**. The others are the **alternatives**: at most four, each with another departure day, all from the same answer.
- A fare is **fresh** when its trip got the answer in this run. Only a fresh fare adds a sample and can alert.
- `observed_at` is the start of the run that got the answer, `source` is `kiwi`, `mock` or `demo`, by the mode of the run.

| Link | Leads to | Missing |
|---|---|---|
| Kiwi.com | the booking page of this offer, from the answer | when the answer had none; always in mock and demo runs |
| Google Flights | a search from all home airports to all airports of the city and back, one adult, economy | never |
| SkyWatch | the nation in the dashboard, `{dashboard_url}#nation/{ISO2}`; only in alerts | without a dashboard URL |

`skywatch/links.py` builds the last two without a request. The Google Flights link holds airports and dates in `tfs`, a protobuf message in base64url. Its second date is the day on which the flight home takes off, because Google Flights asks for that day; `return_date` is the day of the landing. The link holds neither the first hour nor the travel-time limits, so Google Flights can also list flights that do not fit the trip.

### 7.3 Status and warm-up

| Status | When | Scores |
|---|---|---|
| `VERIFIED` | a current fare and at least `history.min_baseline_days` (7) earlier days with a sample | all |
| `WARMING_UP` | a current fare and fewer earlier days | the preview score only |
| `NO_DATA` | no current fare | none |

The first deal scores appear on the eighth day at the earliest. One round over all trips takes about three runs (§5.4), so with few runs a day they come later.

A trip without a fare carries the first reason that applies:

| Reason | When |
|---|---|
| `not_checked` | the trip has no record, or only one of another query |
| `no_itinerary` | the last answer is at most 168 hours old and held no offer that fits |
| `lookup_failed` | the newest attempt got no answer |
| `stale` | the last answer is too old, or all its departures have passed |

A failed attempt takes nothing away: the last answer counts until it is too old.

### 7.4 Formulas

M is the usual price and P the current fare. `skywatch/scoring.py` computes:

```
drop_pct   = round((M − P) / M × 100, 1)
deal_score = round(clamp(50 + drop_pct × 50 / clamp_pct, 0, 100), 1)
```

A positive `drop_pct` means cheaper than usual. With `scoring.clamp_pct` 40 the usual price scores 50, a price 40% below it 100 and a price 40% above it 0. Both are rounded as decimal numbers, halves away from zero; Python's `round` does neither. The tier comes from the rounded `drop_pct`: 4.95 becomes 5.0 and is a `GOOD_DEAL`. The first row that applies decides:

| Tier | `drop_pct` | Tier color | Gradient stop at score |
|---|---|---|---|
| `STEAL` | 30 or more | `#00E676` | 93.75 and 100 |
| `GREAT_DEAL` | 15 or more | `#4ADE80` | 78.125 |
| `GOOD_DEAL` | 5 or more | `#A3E635` | 62.5 |
| `TYPICAL` | above −5 | `#FBBF24` | 50 |
| `ABOVE_AVG` | above −20 | `#FB923C` | 34.375 |
| `OVERPRICED` | −20 or less | `#EF4444` | 0 and 12.5 |

The first three are the **deal tiers**. A trip does not get its tier color but the color of its deal score on a gradient: linear in sRGB between the stops, each channel rounded half-up, `#RRGGBB` in capitals. The stops are fixed: the middles of the tiers with a `clamp_pct` of 40. Another value shifts the colors against the tiers.

`skywatch/colors.py` and `web/src/lib/colors.ts` must give the same colors. Golden values for the tests of both: 20 → `#F35F41`, 25 → `#F6713F`, 40 → `#FBA233`, 43.75 → `#FBAD2E`, 56.25 → `#CFD32D`, 68.75 → `#7FE353`, 70 → `#78E259`, 87.5 → `#1EE37A`. Without a deal score the dashboard uses `#22D3EE` (warming up); a trip without a price has no color (§10.5).

**Example 1, a deal.** `REK:long_weekend` has seven earlier samples: 461, 468, 452, 471, 449, 455 and 458. This run finds it for $338.

- Baseline: `median` 458.0, `p25` 453.5, `min` 449, `max` 471, `sample_days` 7: `VERIFIED`.
- `drop_pct`: (458 − 338) / 458 × 100 = 26.2009, so 26.2 and `GREAT_DEAL`.
- `deal_score`: 50 + 26.2 × 50 / 40 = 82.75, so 82.8 and `#34E07D`.

**Example 2, warming up, then above usual.** `LIM:break_8@spring-2027` costs $598 and has two earlier samples, 631 and 598. That is too few: it is `WARMING_UP`, with a preview score only (§7.5). Five samples later (575, 572, 565, 580, 610) the usual price is 580.0 and the trip costs $640.

- `drop_pct`: (580 − 640) / 580 × 100 = −10.3448, so −10.3 and `ABOVE_AVG`.
- `deal_score`: 50 − 10.3 × 50 / 40 = 37.125, so 37.1 and `#FB9A38`.

### 7.5 Preview score

The preview score (`provisional_value_score`) gives a first impression while a trip is warming up. It compares the price per kilometer with that of similar trips. The distance is the great circle from the nearest home airport to the city, at least 1 km.

- **Bands:** five of 2,500 km each, up to 12,500 km, and one beyond. A distance on an edge belongs to the farther band.
- **Peers:** all trips of its type and band that have a fare, the trip itself included. When they are fewer than five, all trips of its type that have one. The breaks count together.
- **Score:** 100 × (1 − rank), where rank = (cheaper peers + half of the others with the same value) / (peers − 1). The cheapest trip scores 100, the most expensive 0, a trip on its own 50.

It is computed in exact fractions and rounded once; its color is on the gradient of §7.4. `VERIFIED` trips have one too. It never leads to an alert, because it does not say whether a price is low for this trip.

The examples of §7.4, with assumed peers:

- Example 1: 338 / 4,198.6 km = 0.0805 per km. The others of its band are at 0.0712, 0.0912, 0.1010, 0.1175 and 0.1302. One is cheaper: rank 1/5, score 80.0.
- Example 2 at $598: 598 / 5,659.6 km = 0.1057 per km. Only three `break_8` trips of its band have a fare, so its peers are all six of that type, the others at 0.0712, 0.0879, 0.0934, 0.1210 and 0.1500. Three are cheaper: rank 3/5, score 40.0.

### 7.6 Aggregations

Trips are in catalog order: nation, city, slot. Ties go to the first one, and a pick without a candidate is empty.

| Value | Rule |
|---|---|
| best trip of a city | the `VERIFIED` trip with the highest deal score, else the cheapest trip |
| status of a city | the best status of its trips: `VERIFIED`, `WARMING_UP`, `NO_DATA` |
| coverage of a nation | `LIVE` with a `VERIFIED` trip, else `WARMING_UP` with a fare, else `NO_DATA` |
| `cheapest`, `best_deal` | the cheapest trip, and the `VERIFIED` trip with the highest deal score; per nation and over all trips |
| `by_trip` | per nation, the cheapest trip of each type |
| `baseline_maturity_pct` | the percentage of trips with a fare that are `VERIFIED`, one decimal; 0 without a fare |
| `deals_count` | `VERIFIED` trips in a deal tier |
| `alert_grade_count` | `VERIFIED` trips at least `alerts.min_drop_pct` below usual, fresh or not |

The ten coverage counters are `nations_total`, `live`, `warming_up` and `no_data` (nations by coverage), `gateway_mapped` (nations watched through a gateway, §4), `cities_total`, `trips_total`, `trips_with_fares`, `trips_verified` and `trips_warming`. `deals_found` in the telemetry counts something else: the alert candidates of the run (§8).

## 8. Alerts

`skywatch/alerts/` selects the deals of a run, holds back those it sent lately, and sends the rest.

**When.** A trip is a candidate when it is `VERIFIED`, its fare is fresh and `drop_pct` is at least `alerts.min_drop_pct` (20). An older fare never alerts, because it may be gone. The biggest drop comes first, then the lower price.

**Cooldown.** A candidate is held back while the newest alert for its trip is younger than `alerts.cooldown_hours` (72), unless the price is at least `alerts.rearm_drop_pct` (5) percent below the price in that alert: after $338, at $321 or less. With `alerts.cooldown_scope: route` this holds for the whole trip, with `route_dates` only for the same two dates. The candidates that are left are the new deals.

**Ledger.** `alerts_sent.json` (§6.2) gets an entry for every new deal when at least one channel has sent. Its time is the start of the run. The settings are refused when `alerts.ledger_retention_days` (30) does not cover the cooldown.

**Text.** Example 1 of §7.4 as a Telegram card:

```
🔥 GREAT DEAL · Reykjavik, Iceland
Long weekend · cheapest of your six home airports
$338 (usually $458, −26%)
Thu Jun 3 → Sun Jun 6 · 4 days
Out: Thu Jun 3, JFK 11:10 PM → KEF 8:55 AM (+1) · nonstop · 5 h 45 min · Icelandair
Back: Sun Jun 6, KEF 7:50 PM → JFK 10:05 PM · nonstop · 6 h 15 min · Icelandair
Kiwi.com · Google Flights · SkyWatch
```

- 🚨 stands for `STEAL`, ✅ for `GOOD_DEAL`, which needs a lower `min_drop_pct`.
- A flight line starts with the day of its own take-off, because a flight home can take off the day before you are back. `(+1)` counts the days until the landing, `(−1)` occurs across the date line. Times are local.
- Unknown airline names and missing links (§7.2) are left out.
- For the cities of `kiwi.self_transfer` the line `Self-transfer possible` follows the flights.
- The bags are only in the dashboard.

**Channels.** They work independently of each other (secrets: §3.1):

| Channel | Sends | Tries |
|---|---|---|
| Telegram | one card per deal, at most `alerts.telegram_max_cards` (5), then one digest with a line for each other deal, as many as fit into 4,096 characters, and the number of the rest | up to 3 per message; HTTP 401, 403, 404 or a lasting 429 ends the batch |
| Email | one digest per run, as HTML and plain text, with the facts of the cards, the run health (§15) and the coverage | up to 3 through Resend, with a key against sending twice; SMTP once, when Resend fails or is not set up |

| Channel status | Meaning |
|---|---|
| `disabled` | `alerts.enabled` is false, or the run sends no alerts: dry, mock and demo runs, `--no-alerts` |
| `not_configured` | secrets are missing |
| `skipped` | there was nothing to send |
| `sent` | the email went out, or at least one Telegram message did |
| `error` | nothing was delivered |

With the deals the channels get a context: `now`, `run_day`, `mode`, `dashboard_url`, `health`, `coverage`, `baseline_maturity_pct` and `candidates_total`.

**When sending fails.** The output shows `error` (§11.2), the run gets a note, and the log says why. Health and exit code stay the same. There is no queue:

- When no channel has sent, the ledger gets no entry, and the deal alerts again when a later run confirms its price. Every run checks the best current deals early (§5.4), so for those this is the next one.
- When one channel has sent, the ledger gets its entry, and the other channel does not send this deal later.
- When only some of the Telegram messages went out, the status is `sent` and every new deal enters the ledger, also those of the failed messages. The log says how many failed.
- The ledger is saved after sending. After a run that broke off in between a deal can come twice, which is better than never.

## 9. Web bundles

The dashboard reads three kinds of JSON files. `skywatch/export.py` writes them into `web/public/data/` at the end of a run:

| File | Root interface | Content |
|---|---|---|
| `summary.json` | `SummaryBundle` | settings, home airports, calendar, counters, one row per nation, the globe |
| `nations/{ISO2}.json` | `NationBundle` | the cities of one nation with all their trips |
| `telemetry.json` | `TelemetryDoc` | the telemetry document of §6.2, unchanged |

The block below is the reference. Its headings 9.1 to 9.3 are comments, and the other comments say where each value comes from. The exporter, the telemetry document, the schemas (§9.6) and the copy in `web/src/types/bundles.ts` follow it. To change a format, change the block first, then all of these and the sample data (§10.10). The tests of §9.7 and §10.10 fail until they agree.

```ts
// ---------- shared ----------
export type Mode = "live" | "mock" | "demo";                                    // models.BundleMode: the mode of the run that exported
export type RunMode = "live" | "dry_run" | "mock" | "demo";                      // models.RunMode
export type OriginCode = "EWR" | "JFK" | "PHL" | "IAD" | "BWI" | "DCA";         // settings.origins, in that order: the six home airports
export type TripType = "long_weekend" | "break_8" | "break_11";                 // models.TripType, TRIP_TYPES order
export type TripStatus = "VERIFIED" | "WARMING_UP" | "NO_DATA";                 // models.TripStatus (§7.3)
export type NoDataReason = "no_itinerary" | "lookup_failed" | "stale" | "not_checked";   // models.NoDataReason (§7.3)
export type DealTier = "STEAL" | "GREAT_DEAL" | "GOOD_DEAL" | "TYPICAL" | "ABOVE_AVG" | "OVERPRICED";   // models.DealTier (§7.4)
export type NationCoverage = "LIVE" | "WARMING_UP" | "NO_DATA";                 // models.NationCoverage (§7.6)
export type FareSource = "kiwi" | "demo" | "mock";                              // models.FareSource
export type Weekday = "MON" | "TUE" | "WED" | "THU" | "FRI" | "SAT" | "SUN";    // trips.WEEKDAY_NAMES
export type HealthStatus = "HEALTHY" | "DEGRADED" | "ERROR";                    // models.HealthStatus (§15)
export type ProviderStatus = "ok" | "blocked" | "error" | "disabled";           // models.ProviderStatus (§5)
export type StopReason = "all_checked" | "time_budget" | "request_budget" | "error_streak" | "http_block" | "redirect" | "bot_check" | "disabled";   // models.StopReason (§5)

/** A position in degrees (WGS84). */
export interface LatLon { lat: number; lon: number }

/**
 * The scores of one trip, copied from its ScoredTrip (§7.4, §7.5).
 * drop_pct, deal_score, tier and color are non-null exactly when the trip is VERIFIED.
 * provisional_value_score and provisional_color are non-null exactly when the trip has a fare.
 */
export interface Scores {
  drop_pct: number | null;                 // ScoredTrip.drop_pct: 1 dp; positive = cheaper than the usual price (baseline median)
  deal_score: number | null;               // ScoredTrip.deal_score: 0 to 100, 1 dp
  tier: DealTier | null;                   // ScoredTrip.tier
  color: string | null;                    // ScoredTrip.color: "#RRGGBB" on the gradient of §7.4
  provisional_value_score: number | null;  // ScoredTrip.provisional_value_score: 0 to 100, 1 dp
  provisional_color: string | null;        // ScoredTrip.provisional_color: "#RRGGBB"
}

// ---------- 9.1 summary.json (loaded at startup and every 10 minutes) ----------
/** The whole dashboard at a glance (export_bundles with BundleBuilder). */
export interface SummaryBundle {
  schema_version: 2;                       // BUNDLE_SCHEMA_VERSION; the web shows "Data is being upgraded" for any other value
  mode: Mode;                              // export_bundles(mode=)
  generated_at: string;                    // export_bundles(now=): the start of the run that exported (§2)
  settings: SummarySettings;               // settings_block
  origins: OriginInfo[];                   // the six home airports, settings.origins order
  home: LatLon;                            // geo.mean_point of the six origins, 4 dp; every globe arc starts here
  calendar: CalendarBlock;                 // calendar_block
  stats: GlobalStats;                      // global_stats
  nations: NationSummary[];                // one per catalog nation, master order; the count comes from the catalog (119 today)
  globe: Globe;                            // globe
}
/** The settings the dashboard reads (Settings, §3). */
export interface SummarySettings {
  origins: OriginCode[];                   // settings.origins
  home_areas: OriginCode[][];              // settings.home_areas: a trip starts and ends in one of them; together they are exactly the origins
  horizon_days: number;                    // search.horizon_days (365): the last return is the run day plus this
  first_day_from_hour: number;             // trips.first_day_from_hour (5): the local hour from which a trip may take off on the first day of a long weekend and of a break; 0 = any hour. OriginInfo.class_day_from_hour can replace it on a class day
  searches_per_scrape: number;             // kiwi.max_requests_per_run: the most searches one run sends
  fare_ttl_hours: number;                  // state.fare_ttl_hours (168): a price confirmed longer ago no longer counts
  min_baseline_days: number;               // history.min_baseline_days (7): days of prices before a deal score
  alert_min_drop_pct: number;              // alerts.min_drop_pct (20)
  clamp_pct: number;                       // scoring.clamp_pct (40)
  cadence_hours: number;                   // schedule.cadence_hours (6)
  cron: string;                            // schedule.cron ("17 * * * *"), UTC
  dashboard_url: string | null;            // Settings.dashboard_url
}
/** One home airport (catalog Origin). Every price is the cheapest from any of these six; the fare says which one. */
export interface OriginInfo {
  iata: OriginCode;
  name: string;
  short_name: string;
  metro: string;
  lat: number;
  lon: number;
  class_day_from_hour: number | null;      // trips.class_day_from_hour: the local hour that replaces settings.first_day_from_hour at this airport when the first day of a trip is a class day (§5.2); null = not replaced
}

/**
 * What SkyWatch looks for on the run day: the trip rules and the owner's calendar from the settings,
 * and the active slots, computed with skywatch.trips and EngineResult.ctx. All dates are inclusive days.
 */
export interface CalendarBlock {
  name: string;                            // calendar.name ("GW spring 2027")
  today: string;                           // ctx.today: the UTC day of the run start (EngineResult.run_day)
  first_depart: string;                    // ctx.first_depart: today + search.min_lead_days
  last_return: string;                     // ctx.last_return: today + search.horizon_days
  trip_types: TripTypeInfo[];              // exactly 3, TRIP_TYPES order, disabled types included
  terms: CalendarWindow[];                 // calendar.terms, by first_day then id, past terms included: the weeks with classes
  breaks: CalendarWindow[];                // calendar.breaks, same order; past breaks included
  blackouts: CalendarWindow[];             // calendar.blackouts, same order; no day of any trip lies in one
  note: string | null;                     // calendar.note: the owner's remark, shown under the breaks (§10.8); null = none
  slots: SlotInfo[];                       // active_slots(ctx), slot order: 5 today, 3 once the spring slots expire, can be 0
}
/** The rule of one trip type (TripRules, §3). */
export interface TripTypeInfo {
  trip: TripType;
  label: string;                           // trip_type_label: "Long weekend", "Break, 8+ days", "Break, 11+ days"
  enabled: boolean;                        // TripRules.enabled
  depart_weekday: Weekday | null;          // long_weekend: WEEKDAY_NAMES of its depart_weekday ("THU"); null for a break type
  days_min: number;                        // days from home to home, both travel days included; long_weekend: nights + 1
  days_max: number;                        // long_weekend: nights + 1
  max_travel_minutes: number | null;       // TripRules.limit_out: one direction, layovers included; null = no limit
  return_max_travel_minutes: number | null; // TripRules.limit_back: limit_out + the return_slack_minutes of the type or the general one; null = no limit
}
/** A term, a break or a blackout (trips.Window). */
export interface CalendarWindow {
  id: string;                              // lowercase id; a break id is part of its slot ids
  name: string;                            // "Spring break", "Fall finals", ...
  first_day: string;
  last_day: string;
  days: number;                            // Window.days
}
/** One active slot (trips.Slot) on the run day. */
export interface SlotInfo {
  id: string;                              // Slot.id: "long_weekend", "break_8@spring-2027", ...
  trip: TripType;                          // Slot.trip_type
  break_id: string | null;                 // Slot.break_id; null for long_weekend
  label: string;                           // slot_label: "Long weekend", "Spring break, 8+ days", "After graduation, 11+ days"
  first_depart: string;                    // earliest departure of slot_options(slot, ctx)
  last_return: string;                     // latest return of slot_options(slot, ctx)
  options: number;                         // len(slot_options(slot, ctx)): valid date pairs today, at least 1
}

/** Counters and picks over all trips (EngineResult.coverage and the pick functions of §7.6). */
export interface GlobalStats {
  nations_total: number;                   // coverage.nations_total
  cities_total: number;                    // coverage.cities_total
  trips_total: number;                     // coverage.trips_total: the size of the trip universe (363 today)
  trips_with_fares: number;                // coverage.trips_with_fares
  trips_verified: number;                  // coverage.trips_verified
  trips_warming: number;                   // coverage.trips_warming
  nations_live: number;                    // coverage.live
  nations_warming: number;                 // coverage.warming_up
  nations_no_data: number;                 // coverage.no_data
  nations_gateway: number;                 // coverage.gateway_mapped
  baseline_maturity_pct: number;           // EngineResult.baseline_maturity_pct, 1 dp
  deals_count: number;                     // VERIFIED trips whose tier is a deal tier (is_deal_tier: STEAL, GREAT_DEAL, GOOD_DEAL)
  alert_grade_count: number;               // VERIFIED trips with drop_pct >= alert_min_drop_pct, fresh or not
  cheapest: TripRef | null;                // pick_cheapest over all trips
  best_deal: TripRef | null;               // pick_best_deal over all trips
}

/**
 * A trip with a current fare (trip_ref of a ScoredTrip whose fare is not null). Summaries, the globe and city
 * cards refer to trips this way. The price is the cheapest from any of the six home airports; origin names the one.
 */
export interface TripRef {
  key: string;                             // trip_key: "REK:long_weekend", "LIM:break_8@spring-2027"
  slot: string;                            // ScoredTrip.slot: the slot id
  trip: TripType;                          // ScoredTrip.trip
  break_id: string | null;                 // ScoredTrip.break_id
  label: string;                           // ScoredTrip.label (slot_label)
  city: string;                            // ScoredTrip.city: the city code
  city_name: string;                       // catalog City.name
  iso2: string;                            // ScoredTrip.iso2: the nation the city is watched for
  nation: string;                          // catalog Nation.name
  status: "VERIFIED" | "WARMING_UP";       // ScoredTrip.status; a trip with a fare is never NO_DATA
  price_usd: number;                       // fare.price_usd
  depart_date: string;                     // fare.depart_date: the day you leave home
  return_date: string;                     // fare.return_date: the day you are back home
  days: number;                            // fare.days: both included
  origin: OriginCode;                      // fare.offer.outbound.origin: the home airport the trip starts from
  stops: number;                           // the larger number of stops of the two directions; 0 = nonstop both ways
  observed_at: string;                     // fare.observed_at: the start of the run that confirmed the price
  sample_days: number;                     // ScoredTrip.sample_days
  scores: Scores;
}
/** The cheapest trip of each type (pick_by_trip). All three members are always present; null = no trip of that type has a fare. */
export interface ByTrip { long_weekend: TripRef | null; break_8: TripRef | null; break_11: TripRef | null }

/** One directory row, also the header of the nation bundle (nation_summary). "Its trips" are the trips of the nation's cities. */
export interface NationSummary {
  iso2: string;                            // catalog Nation
  name: string;
  region: string;
  continent: string;
  centroid: LatLon;
  is_gateway: boolean;                     // is_gateway_nation: watched through a city in another nation (MC, AD, LI, SM)
  gateway_note: string | null;             // Nation.gateway_note, else the note of its gateway city
  restricted: boolean;                     // Nation.restricted (false for every nation today)
  restriction_note: string | null;         // Nation.restriction_note
  coverage: NationCoverage;                // nation_coverage over its trips; NO_DATA when it has no trip
  city_count: number;                      // number of its cities (1 today)
  cities: string[];                        // city codes, catalog order
  trips_total: number;                     // its trips in the universe
  trips_with_fares: number;                // its trips with a fare
  trips_verified: number;                  // its VERIFIED trips
  warmup_days: number;                     // max sample_days among its trips with a fare; 0 when none
  cheapest: TripRef | null;                // pick_cheapest over its trips
  best_deal: TripRef | null;               // pick_best_deal over its trips
  by_trip: ByTrip;                         // pick_by_trip over its trips
}

/** The globe layers (globe). There is one home point, summary.home, and no point per home airport. */
export interface Globe { points: GlobePoint[]; arcs: GlobeArc[] }
/** One per catalog city, catalog order (nation, then city). */
export interface GlobePoint {
  city: string;                            // City.code
  city_name: string;                       // City.name
  iso2: string;                            // the nation the city is watched for
  nation: string;                          // Nation.name
  lat: number;                             // City.lat
  lon: number;                             // City.lon
  is_gateway: boolean;                     // City.is_gateway
  eligible: TripType[];                    // city_facts(...).eligible, TRIP_TYPES order
  status: TripStatus;                      // best_status over the city's trips; NO_DATA when it has no trip
  best: TripRef | null;                    // pick_city_best over the city's trips; null when none has a fare
}
/** One per trip with a fare, catalog order (nation, city, slot). It starts at summary.home and ends at the point of its city. */
export interface GlobeArc extends TripRef {
  is_city_best: boolean;                   // the trip is pick_city_best of its city: exactly one per city with a fare
}

// ---------- 9.2 nations/{ISO2}.json (lazy-loaded; one per catalog nation) ----------
/** The drill-down of one nation (BundleBuilder). It holds no export timestamp, so an unchanged nation writes the same bytes. */
export interface NationBundle {
  schema_version: 2;                       // BUNDLE_SCHEMA_VERSION
  mode: Mode;                              // export_bundles(mode=)
  nation: NationSummary;                   // equal to the row of this nation in summary.nations
  cities: CityDetail[];                    // catalog order, at least 1 (1 today)
}
/** One watched city (city_detail). */
export interface CityDetail {
  code: string;                            // City.code
  name: string;                            // City.name
  lat: number;
  lon: number;
  airports: string[];                      // City.airports: the destination airports every search asks for, catalog order
  is_gateway: boolean;                     // City.is_gateway
  gateway_note: string | null;             // City.gateway_note
  located_in_iso2: string;                 // City.located_in_iso2: differs from nation.iso2 for a gateway city
  distance_km: number;                     // city_facts: great-circle km from the nearest home airport, 1 dp
  min_travel_minutes: number;              // city_facts: estimated shortest one-way travel time, decides eligibility
  eligible: TripType[];                    // city_facts: the trip types within their limit, TRIP_TYPES order
  status: TripStatus;                      // best_status over its trips; NO_DATA when it has no trip
  best: TripRef | null;                    // pick_city_best; null when no trip has a fare
  trips: TripDetail[];                     // one per active slot of an eligible type, slot order: 0 to 5 today
}
/**
 * One trip of a city (trip_detail of a ScoredTrip).
 * VERIFIED and WARMING_UP: fare is set and no_data_reason is null.
 * NO_DATA: fare null, no_data_reason set, alternatives empty, all scores null.
 */
export interface TripDetail {
  key: string;                             // ScoredTrip.key (trip_key)
  slot: string;                            // ScoredTrip.slot
  trip: TripType;                          // ScoredTrip.trip
  break_id: string | null;                 // ScoredTrip.break_id
  label: string;                           // ScoredTrip.label (slot_label)
  status: TripStatus;                      // ScoredTrip.status (§7.3)
  no_data_reason: NoDataReason | null;     // ScoredTrip.no_data_reason: the first row of §7.3 that applies; null with a fare
  fare: FareView | null;                   // ScoredTrip.fare: the current fare (§7.2)
  alternatives: FareOption[];              // ScoredTrip.alternatives: 0 to 4 other offers of the same answer, each with another departure day, cheapest first
  baseline: BaselineStats | null;          // ScoredTrip.baseline: prior-day stats of the trip's series; null with no prior day
  sample_days: number;                     // ScoredTrip.sample_days: prior days in the series (= baseline.sample_days, else 0)
  required_days: number;                   // history.min_baseline_days
  scores: Scores;                          // from ScoredTrip
  is_best: boolean;                        // the trip is pick_city_best of its city
  sparkline: Sparkline | null;             // sparkline(ScoredTrip.series, run_day, history.sparkline_days); null with no value
  checked_at: string | null;               // ScoredTrip.checked_at: the start of the newest run that got an answer for the trip; null without one
  max_travel_minutes: number | null;       // ScoredTrip.max_travel_minutes: the limit of the outbound direction; null = no limit
  self_transfer: boolean;                  // ScoredTrip.self_transfer: the search of this trip also allows a change to another ticket or airport on the way
}
/** The current fare (fare_view of Fare): the cheapest round trip from any of the six home airports that fits the trip. */
export interface FareView {
  price_usd: number;                       // Offer.price_usd: one adult, economy, base fare
  depart_date: string;                     // Offer.depart_date: the day of the first take-off at home
  return_date: string;                     // Offer.return_date: the day of the last landing at home
  days: number;                            // Offer.days: both included
  outbound: FlightView;                    // Offer.outbound: from a home airport to an airport of the city
  inbound: FlightView;                     // Offer.inbound: back into the same home area
  bags: Bags | null;                       // Offer.bags; null when the source does not say
  source: FareSource;                      // Fare.source: "kiwi" in a live run
  observed_at: string;                     // Fare.observed_at: the start of the run that confirmed the price
  booking_link: string | null;             // Offer.link: the booking page at Kiwi.com; null in demo and mock data
  google_flights_link: string;             // Fare.google_flights_link: the same dates at Google Flights, to compare
}
/** One direction of a fare (flight_view of Flight). Times are local to the airport: "YYYY-MM-DDTHH:MM". */
export interface FlightView {
  from: string;                            // Flight.origin: airport of the first take-off
  to: string;                              // Flight.dest: airport of the last landing
  departs: string;
  arrives: string;
  minutes: number;                         // layovers included
  stops: string[];                         // where you change planes, in order; empty = nonstop; "LGW/LHR" = you change airports there
  airlines: string[];                      // airline names, each once, in the order they are flown; empty = the source does not say
}
/** What the price includes, as counts (models.Bags). */
export interface Bags { personal_item: number; cabin_bag: number; checked_bag: number }
/** Another offer of the same answer (option_view of Offer): it leaves on another day. stops as in TripRef. */
export interface FareOption { price_usd: number; depart_date: string; return_date: string; days: number; origin: OriginCode; stops: number; booking_link: string | null }
/** Prior-day statistics of the trip's daily lowest prices (baseline_stats): median and p25 1 dp, min and max int USD. */
export interface BaselineStats { median: number; p25: number; min: number; max: number; sample_days: number }
/** Daily lowest prices for consecutive UTC days from start through the run day: int USD or null for a day without a sample, leading nulls trimmed, at most sparkline_days values. */
export interface Sparkline { start: string; values: (number | null)[] }

// ---------- 9.3 telemetry.json (the telemetry document of §6.2, copied without changes) ----------
/** int ms, nearest rank; all zeros when n is 0 (telemetry.latency_stats). */
export interface LatencyStats { n: number; avg: number; p50: number; p95: number; max: number }
/** HTTP level: total = ok + errors. */
export interface RequestCounts { total: number; ok: number; errors: number; http_429: number }
/** Searches by outcome: something fits, nothing fits, not accepted, no usable response; attempted is the sum of the other four. */
export interface OutcomeCounts { attempted: number; found: number; empty: number; invalid: number; errors: number }
/** The searches of one run (TelemetryRecorder, §6.2). */
export interface LookupStats extends OutcomeCounts {
  follow_ups: number;                      // of attempted: further searches for a trip whose first answers were not enough
  trips_checked: number;                   // trips that got their answer in this run
  trips_priced: number;                    // of those, trips with at least one offer that fits
  median_answer_ms: number;                // int; 0 when nothing was answered
  stop_reason: StopReason | null;          // why the loop stopped; null when an exception ended the loop or the run
  loop_seconds: number;                    // first request to last answer, 1 dp
}
/** Freshness counters over a set of trips (history.offers.freshness); counts of trips unless noted. */
export interface FreshnessCounts {
  trips_total: number;
  trips_with_price: number;                // trips with a current price
  checked_1d: number;                      // trips whose newest answer came at most 24 hours ago
  checked_3d: number;                      // at most 72 hours ago
  checked_7d: number;                      // at most 168 hours ago
  never_checked: number;                   // trips SkyWatch has not asked for yet
  last_try_failed: number;                 // trips whose newest attempt got no answer
  median_age_hours: number | null;         // median age of the current prices, 1 dp; null when there is none
}
/** Freshness after the newest run that computed it, over all trips and per active slot. */
export interface Freshness extends FreshnessCounts {
  by_slot: Record<string, FreshnessCounts>; // open map: slot id to the same counters, every slot that was active in that run
}
/** The ten coverage counters (compute_coverage, telemetry.COVERAGE_KEYS). */
export interface Coverage {
  nations_total: number;
  live: number;                            // nations with a VERIFIED trip
  warming_up: number;                      // nations with a fare and no VERIFIED trip
  no_data: number;                         // nations without a fare
  gateway_mapped: number;                  // gateway nations
  cities_total: number;
  trips_total: number;
  trips_with_fares: number;
  trips_verified: number;
  trips_warming: number;
}
/** One provider in one run. */
export interface ProviderRun { status: ProviderStatus; requests: RequestCounts; latency_ms: LatencyStats }
/** One run (TelemetryRecorder.finalize). */
export interface RunRecord {
  run_id: string;                          // equal to started_at
  started_at: string;
  finished_at: string;
  duration_s: number;                      // 1 dp
  mode: RunMode;                           // never "dry_run": a dry run is not stored
  status: HealthStatus;                    // §15
  reasons: string[];                       // the reason texts of §15 in table order; empty when HEALTHY
  requests: RequestCounts;
  latency_ms: LatencyStats;
  by_provider: Record<string, ProviderRun>; // open map keyed by provider name ("kiwi")
  stages: Record<string, Record<string, number | boolean>>; // open map: stage name to counter name to an int or a bool
  lookups: LookupStats;
  deals_found: number;                     // len(EngineResult.deals): the alert candidates of this run (§8)
  alerts_sent: number;                     // EngineResult.alerts_sent
  coverage: Coverage;
  baseline_maturity_pct: number;           // 1 dp
  notes: string[];                         // at most 40, each at most 300 characters
}
/** One provider across runs (§6.2): its state in the newest run plus two carried-over values. */
export interface ProviderHealth {
  status: ProviderStatus;                  // in the newest run
  last_ok_at: string | null;               // finish of the newest run in which it was ok and answered a search
  last_error: string | null;               // the error text of the newest run that sent a request or whose ingestion failed; null when that run had none
  requests: RequestCounts;                 // newest run
  latency_ms: LatencyStats;                // newest run
}
/** Health of the newest run (§15). STALE is not a health status: the web computes it from Schedule (§10.4). */
export interface Health { status: HealthStatus; reasons: string[] }
/** The cadence gate (§11.1), computed over runs after the newest run was appended. */
export interface Schedule {
  cron: string;                            // schedule.cron, UTC
  cadence_hours: number;                   // schedule.cadence_hours
  tolerance_minutes: number;               // schedule.tolerance_minutes
  last_run_at: string;                     // start of the newest run
  last_counting_run_at: string | null;     // start of the newest live run that counts; always null in a mock or demo document
  due_from: string | null;                 // last_counting_run_at + cadence_hours - tolerance_minutes; null = due now
}
/** data/telemetry.json, written by run.py after finalize and copied by the exporter without changes. */
export interface TelemetryDoc {
  schema_version: 2;                       // telemetry.SCHEMA_VERSION
  mode: Mode;                              // the bundle mode of the runs
  generated_at: string;                    // finish time of the newest run
  health: Health;
  schedule: Schedule;
  current: RunRecord;                      // equal to the last element of runs
  runs: RunRecord[];                       // oldest to newest, 1 to telemetry.max_runs (60)
  providers: Record<string, ProviderHealth>; // open map keyed by provider name
  lookups: LookupStats;                    // equal to current.lookups
  freshness: Freshness | null;             // carried over when the newest run did not compute it; null until a run has
  coverage: Coverage;                      // of the newest run
  baseline_maturity_pct: number;           // of the newest run, 1 dp
}
```

### 9.4 Rules of every bundle

1. **Closed objects.** Every member is always present and nothing else is; `null` stands only where the type allows it. Four members are open maps, because their keys are data: `TelemetryDoc.providers`, `RunRecord.by_provider`, `RunRecord.stages` (with its inner maps) and `Freshness.by_slot`.
2. **Formats.** Days are `YYYY-MM-DD`, instants UTC `YYYY-MM-DDTHH:MM:SSZ`, flight times `YYYY-MM-DDTHH:MM` in the local time of the airport. A nation code has two uppercase letters, an airport code three, a city code three uppercase letters or digits. A stop is one airport, or `LGW/LHR` when you change airports there. Slots are `long_weekend`, `break_8@<break id>` and `break_11@<break id>`, a trip key is `<city>:<slot>`, colors are uppercase `#RRGGBB`.
3. **Numbers.** Prices (US dollars), counts, minutes, days and latencies are whole numbers. Computed percentages, scores, `median`, `p25`, `duration_s`, `loop_seconds`, `median_age_hours` and `distance_km` have one decimal, `home` has four. Halves are rounded away from zero on the exact decimal value (§7.4).
4. **Order.** Nations, cities and trips follow the registry and the slot order; `trip_types` and `eligible` are in the order `long_weekend`, `break_8`, `break_11`. Terms, breaks and blackouts are sorted by first day, `alternatives` by price, `runs` from oldest to newest. Keys are sorted, so the order of members means nothing.
5. **Status.** What a `TripDetail` holds follows from its status (§7.3); `TripRef` and `GlobeArc` obey the same rules:

   | Status | `fare` | `no_data_reason` | `drop_pct`, `deal_score`, `tier`, `color` | preview score and color (`provisional_…`) | `alternatives` |
   |---|---|---|---|---|---|
   | `VERIFIED` | set | null | set | set | 0 to 4 |
   | `WARMING_UP` | set | null | null | set | 0 to 4 |
   | `NO_DATA` | null | set | null | null | none |

   With a fare, `checked_at` equals `fare.observed_at`. Without one it is null for `not_checked`, set for `no_itinerary` and `stale`, and either for `lookup_failed`. `baseline` is null exactly when `sample_days` is 0. A trip without a price can still have a baseline and a sparkline from earlier prices.
6. **Equal values.** `NationBundle.nation` equals the row of the nation in `summary.nations`. `GlobePoint.best`, `CityDetail.best`, the trip with `is_best` and the arc with `is_city_best` are the same trip. There is one point per city and one arc per trip with a fare. `TelemetryDoc.current` is the last of `runs`, and `TelemetryDoc.lookups` its `lookups`.
7. **Home and links.** `origin` is the airport of the first take-off, `stops` the larger number of stops of the two directions. `depart_date` is the date of `outbound.departs`, `return_date` that of `inbound.arrives`, and `outbound.from` and `inbound.to` lie in the same entry of `home_areas`. Every arc starts at `summary.home`, the mean point of the home airports, wherever the trip starts. `booking_link` is null when the answer had none, and in all demo and mock data.
8. **No export time in nation files,** so a file whose values stay the same keeps its bytes. Its values can also change without an answer for its trips: on a new day (usual price, sparkline), after a failed search, when a price runs out, and when similar trips get other prices (preview score, §7.5).
9. **Empty cases.** A city for which no slot is active has `trips: []`, the status `NO_DATA`, no `best` and no arc. Once the last break is over, this is every city too far for a long weekend. A nation without a fare has the coverage `NO_DATA` and null picks.

### 9.5 Where the values come from

The exporter arranges values; it computes no price and no score.

| Interfaces | Source |
|---|---|
| `SummarySettings`, `OriginInfo.class_day_from_hour` | the settings (§3) |
| the rest of `OriginInfo`, `home`, names, positions and notes | the registry (§4) |
| `CalendarBlock`, `eligible` and the distances | calendar and trip rules on the day of the run (§5.1) |
| `FareView`, `FareOption`, `FlightView`, `Bags` | the stored offers of the trip (§5.5): the cheapest current one is the fare, the others are the alternatives |
| `BaselineStats`, `Sparkline` | the price history of the trip (§7.1) |
| the other interfaces of 9.1 and 9.2 | the engine and its picks (§7) |
| all interfaces of 9.3 | the telemetry recorder (§6.2, §15) |

`summary.generated_at` is the start of the run that exported, `TelemetryDoc.generated_at` its end. A sparkline covers the UTC days up to the day of the run, at most `history.sparkline_days`. Days before the first price are cut off, later days without a price are null.

### 9.6 The JSON schemas

`schemas/summary.schema.json`, `schemas/nation.schema.json` and `schemas/telemetry.schema.json` mirror the block, so that the Python tests can check a bundle. The root of each is its root interface. Every other interface and every string union is a definition of the same name, identical in every file that has it; an interface that extends another lists the inherited members too.

The schemas also hold what a type cannot say:
- the formats of §9.4, in definitions such as `Date`, `LocalTime`, `SlotId` and `BookingLink` (a page of Kiwi.com, ASCII only);
- the status rules of §9.4 item 5;
- bounds: exactly 3 trip types; at most 4 alternatives, 60 runs, 60 sparkline values and 40 notes of 300 characters; at least one home area and none empty; flights of at least one minute.

### 9.7 What the schema tests enforce

`tests/test_schemas.py` holds the block, its copy, the schemas and the exporter together:
1. **Copy.** `web/src/types/bundles.ts` is a header comment, an empty line and the block, byte for byte. §9 can hold no other `ts` block.
2. **Mirror.** The test reads the block without its comments: a `type` is a string union, an `interface` has an optional `extends` and members `name: type`, separated by `;` or a line break outside brackets. Each has a definition in every schema that reaches it, with exactly its members. A schema has no other definitions but the formats.
3. **Strictness.** Every object except the four open maps is closed, and a member accepts null exactly when its type does.
4. **Enums.** The unions equal the Literals of `skywatch/models.py`, the weekdays of `skywatch/trips.py` and the home airports of `config/settings.yaml`.
5. **Exports validate:** every mode, status and `no_data_reason`, a city without trips, a nation without fares, and a telemetry document for every health rule (§15).
6. **Mutations fail:** a missing or an extra member at any level, a `NO_DATA` trip with a fare, a fifth alternative, an unknown stop reason, a lowercase color.

`tests/test_export.py` exports the whole registry and checks the rules of §9.4 that no schema can hold.

### 9.8 Size budgets

| File | Budget | Size with most trips priced |
|---|---|---|
| `summary.json` | 1,536 KB | 410 to 530 KB |
| a nation file | 80 KB | 2 to 15 KB |
| `telemetry.json` | 250 KB | 4 KB with one run, 71 KB with 60 |

A larger file is still written; the log warns.

## 10. Dashboard

`web/` is a static site built with Vite, React and Tailwind CSS.
- It runs under any address without a server of its own, because files and data have relative addresses and the views are hash routes. Fonts and country shapes are part of the site, so it asks no other host.
- The globe (three.js) and the Health view load only when needed. `web/vite.config.ts` puts stubs in the place of `h3-js` and the WebGPU parts of three.js, which the globe library imports but SkyWatch never uses.
- Colors, type sizes and controls are in `web/src/index.css`. There is one typeface, B612, and one light theme. Three blues stand for the reach of the three trip types on the trip type bar, both maps and the rules page. Magenta marks what is selected and the focus. Deal colors come from §7.4 and always carry ink text, cyan means warming up, a ring no price.
- `web/src/test/styles.test.ts` checks the contrast of these colors.
- Texts live in the components. Their numbers and trip labels come from the bundles, so they follow a change of the settings.
- Demo and mock data always show a banner that cannot be closed.

| Address | View |
|---|---|
| `#nation/{ISO2}` | deal map with the panel of a nation; alerts link here (§7.2) |
| `#nation/{ISO2}/{CITY}` | the same with a city in focus |
| `#looks-for` | What SkyWatch looks for |
| `#telemetry` | Health |
| anything else | deal map |

| Width | Deal map |
|---|---|
| 1280 px and more | nation list, map and notes side by side; an open nation takes the place of the notes, which then stand below the map |
| 1024 to 1279 px | nation list beside the map, notes below the map; a nation lies over them |
| below 1024 px | one column that scrolls: map, notes, nation list |
| below 640 px | a nation covers the page |

### 10.1 Data loading and page states

`web/src/lib/data.ts` loads `summary.json` and `telemetry.json` at the start and every 10 minutes, and a nation file when its panel opens, once per export. A version in the request address keeps caches from answering with an old file. Every file has to be a JSON object with `schema_version` 2. The first two count independently, so a slow `telemetry.json` does not hold back the prices.

| Situation | What the page shows |
|---|---|
| `summary.json` is missing (HTTP 404) | "No data yet"; the first scrape writes it |
| it has another `schema_version` | "Data is being upgraded"; nothing of the file is drawn |
| it fails in another way | the error and "Try again" |
| a later refresh fails | the old data stays and a notice below the header says so; for another `schema_version` it asks for a reload |
| `telemetry.json` fails and none was loaded before | the rest works; the status line and Health say that the health data is missing |
| a nation file is missing or fails | the panel keeps its head and shows the state in place of the cities |
| the address names an unknown nation | "Unknown nation code" |
| Health or What SkyWatch looks for fails to load or to draw | "Could not load …" with the name of the view and a button that loads the page again; the other views work |

### 10.2 Words and formats

`web/src/lib/format.ts` holds the formats, `web/src/lib/tripText.ts` the sentences about trips. Days and flight times never pass through a time zone, so they read the same in every browser. Instants are in UTC, like the cron line, and their age keeps counting while the page is open. What the telemetry calls a lookup is a "search" in every text.

| Value | Format |
|---|---|
| Price of a trip | `$460`, `from JFK, cheapest of your six home airports` |
| Dates of a trip | `Thu Jun 3 to Sun Jun 6, 4 days`, the year in the title; `Jun 3 to 6` where space is short |
| Flight | `11:10 PM JFK` and `KEF 8:55 AM +1` at the ends of a line; `+1`, `+2` or `−1` is the difference of the two local dates |
| Below a flight | `Out Thu Jun 3, 5 h 45 min, 1 stop (DUB), Icelandair` |
| Stops of both directions | `nonstop`, `up to 1 stop`: the bundle holds the larger number |
| Bags | `Personal item and cabin bag included`, `No bags included`; no line when the source does not say |
| Price against usual | `26% below usual`, `12% above usual`, in lists `26% below`; the title has one decimal and the usual price |
| Warming up | `2 of 7 days`: earlier days with a price, of the days a deal score needs |
| Age of a price | `within the last hour`, `5 hours ago`, `3 days ago`, weeks from 14 days on; `5 h ago` in lists; always rounded down |
| Time of a run | `Dec 8, 07:17 UTC`, `2 h 14 min ago` |

### 10.3 Header

It shows the number of home airports, nations and trips, the three views, the time of the export and a button that refreshes now. Header and status line stay in place while the page scrolls. Below 768 px they would cover much of the screen, so there they scroll with it.

### 10.4 Status line

One line below the header, in sentences. It is on the deal map and on What SkyWatch looks for, and all of it is a link to Health, which opens with the same words.

| Part | First sentence | Second sentence |
|---|---|---|
| Health, with the icon of its status (§15) | when the last scrape was | the first reason, or else when the next scrape is due |
| Searches | how many found a price, and the source | trips checked, and why the run stopped |
| Prices | trips with a price, and how many of these prices were checked in the last 24 hours, by the clock of the page | trips with a deal score, and their share of the priced trips |

"Stale" means that no scrape that counts (§11.1) has started within three times `cadence_hours`; the second sentence then says so. This word and the next scrape exist only for live data, because the gate counts no demo or mock run. Without telemetry only the prices remain, and the first part says so. Below 1024 px the line keeps health and prices in short form.

### 10.5 Deal map

The **range map** (`web/src/features/map/RangeMap.tsx`) is an SVG in Lambert's azimuthal equal-area projection around the home point: every city is in its true direction from home, and its place on the disc follows its distance. A ring per trip type shows how far its travel-time limit (§5.1) reaches. The **globe** draws the same trips, colors and rings in three dimensions. A switch changes between them, and the browser keeps the choice.

- Every route starts at the one home point. A city has one route: its best trip, or its best trip of the chosen type, by the rule of §7.6.
- The trip type bar above list and map chooses for both. It gives each type its limit and the number of cities close enough, in the color of its ring.
- The deal filter keeps the trips with a deal score that are at least that far below their usual price. It is not stored, because a kept value could open the page on an empty map. Trip type, view, color mode and rotation are stored in the browser.
- Colors show the deal score, with cyan for trips that warm up, or the preview score, which every trip with a price has.
- Every city is a dot in the color of its trip, whatever the deal filter hides, and a ring without a price. A city too far for the chosen trip type is a smaller, fainter ring.
- A tooltip gives city, trip, price, dates and verdict, then the age, the home airport and the stops. A click opens the nation with that city in focus. On the range map the pointer picks the nearest dot or route, so nothing has to be hit exactly.
- "Best deals" lists the five drawn trips with the highest deal scores, fewer on a low screen. The score ends at 100, so ties go to the larger drop, then to the lower price. An empty list says why. On the map these routes are thicker and their cities have names, as far as the names have room.
- An open nation is outlined, its route is magenta and the others fade. The globe also flies there and stops turning.
- Without WebGL, or when the globe fails or loses the graphics card, a short text with a button for the range map takes its place. After a failure a second button loads the page again. When the system asks for reduced motion, nothing rotates, flies or pulses.
- Screen readers get one sentence for the drawing. The nation list holds the same trips and is the way in for the keyboard.

### 10.6 Nation list

One row per nation, with a search, filters for region and status, a sort order, and the trip type of the bar.
- The search covers names, codes, regions and cities and ignores accents and punctuation.
- A row shows one trip: the best trip of the nation, or its best trip of the chosen type, by the rule of §7.6 for a city, so list and map agree. With a type only nations with a city close enough for it are listed.
- The status filter goes by that trip: "Deals only" lists the nations whose best trip is a deal, "Warming up" those with a price but without a deal score. Sorted by best deal, rows without a deal score come last. Sorted by price, a row shows the cheapest trip instead, except under "Deals only", which keeps the deals.
- A trip type without an active slot cannot be chosen. When its last slot closes, the choice counts as all types, here and on the map.
- Gateway and restricted nations carry a mark with their note.
- The list is one stop for the Tab key. Arrow keys, Page Up, Page Down, Home and End move in it, and `/` jumps to the search. The row of a nation opened from the map or a link scrolls into view.

### 10.7 Nation detail

Below 640 px the panel covers the page, which then takes no focus and no clicks. Escape closes it, and the focus returns to the row of the nation.

The head holds the notes of the nation and the cheapest price of each trip type with an active slot, or `No price`, or that it is too far. A part per city names its airports, its distance and the trip types it is looked for. Whether a city is too far is an estimate from the distance (§5.1), and the texts say so.

A trip holds, from top to bottom:
1. a block with the price and its verdict, on the color of the deal score, or `Warming up`; beside it the label, a mark for the best trip of the city, the dates and the home airport the trip starts from;
2. a line per direction with airports and local times at its ends and a ring per stop. The line never breaks and fits a phone 320 px wide. Below it stand the day of the take-off, the travel time, the stops and the airlines. Each direction shows its own day, because a flight home can take off the day before you are back;
3. the bags in the price and its age;
4. a tag for demo and mock prices, and `Self-transfer possible` for the cities of `kiwi.self_transfer`;
5. the usual price and, from the second day with a price on, the price history. A trip is not checked every day, so every day with a price is a dot; a solid line joins neighboring days, a fainter one crosses the gaps, and a dashed one is the usual price;
6. up to four other dates with price, home airport and stops; the price is the booking link. They show no age, because all offers of a trip come from the same answer;
7. the links `Kiwi.com` (the booking page, when there is one) and `Google Flights` (the same dates, to compare). The second carries neither the first hour nor the travel-time limits, so its title warns of flights that SkyWatch leaves out.

Without a price the block says `No price` and the text beside it gives the reason, one per `no_data_reason`, and the age of the last answer. The usual price and the history stay when they exist.

### 10.8 What SkyWatch looks for

The page shows the rules in force: the calendar as a drawing of the next year (`web/src/features/looksfor/year.ts`), trip types with their limits and reach, the slots open on the day of the run with their date options, the earliest take-offs per home airport, the source, home airports and home areas, and how the scores work. Where the drawing has no room for the dates, a table below it lists them; a screen reader always gets the table. The page is built from `summary.json` alone, so it is the place to check a change of the settings. Rules that surprise have a sentence of their own: how days are counted, the first hours of the first day, with and without classes (§5.2), connections on one ticket, hidden-city tickets, which are left out, and the airlines that Kiwi.com does not sell (§5.3).

### 10.9 Health

1. **Head:** health with all its reasons, start, duration and mode of the newest run, and the next scrape.
2. **The last 60 runs:** p50 and p95 per run as two lines, and a bar with the health of each run on the same axis. A run without a timed request leaves a gap. Pointer, touch and arrow keys read a single run.
3. **Searches in the newest run:** the counters by outcome, trips checked and priced, extra searches, answer time, why the run stopped and the time used.
4. **Source:** its status in words, last answer, last error, requests and latency.
5. **Freshness:** trips with a price, checked within 1, 3 and 7 days, never checked or failed last time, and the median age of prices, in all and per slot, as of the newest run that saved its prices.
6. **Coverage:** nations and trips by status, from `summary.json` like the prices on the page.
7. **How often prices are checked:** the cadence, the hourly triggers that GitHub skips, which runs count (§11.1), and what to expect. A round over all trips takes about `n` scrapes: `trips_total` × searches per checked trip of the newest run (2 when it checked none) ÷ `searches_per_scrape`, rounded up and at least 1. So every trip has an answer after `n` scrapes and is checked again every `n` to `n` + 1, the best deals in every scrape. With `d` = `min_baseline_days` most trips have a deal score after about `n` × `d` + 1 scrapes, and none before day `d` + 1. The text of a trip that was not checked yet uses the same `n`.
8. **Runs,** newest first. A row opens to its reasons and notes.

### 10.10 Sample data and tests

`web/scripts/make-sample-data.mjs` writes demo bundles for work on the dashboard and for its tests. It reads the registry, mirrors `tests/fixtures/settings.yaml`, repeats the rules of `skywatch/trips.py` and §7.6 and checks its result against §9.4. `npm run dev` runs it first. It keeps bundles that exist; with `--force` it replaces them, but never live ones.

The test setup runs it with a fixed clock and seed into `web/.test-data/`. No test reads `web/public/data/`: live data changes with every scrape and lacks cases the tests need. The tests run in the time zone of Honolulu, so a date that passes through local time shows up (one test in that of Tokyo, for mistakes east of UTC), and with a stand-in for the globe, because their browser has no WebGL.

`web/src/test/contract.test.ts` ties the dashboard to the backend. Every bundle has exactly the members of the types, read by the rule of §9.7 item 2. The mirror equals the settings of the tests, and every nation has an entry in `ISO_NUMERIC`, the table of map numbers. (The map has no shape for 27 small nations, so choosing one outlines nothing.) The generator agrees with `skywatch/trips.py` on 2026-12-08: 363 trips; 15, 55 and 119 cities close enough for the three trip types; 47, 9, 1, 159 and 506 options in the five slots. They change with the registry and the settings of the tests, like those in the Python tests (§14), but not with `config/settings.yaml`.

`npm run lint`, `npm run test` and `npm run build` have to pass (§12.2).

## 11. Command line

`python -m skywatch.run` (or `python -m skywatch`) starts every kind of run. `skywatch/run.py` reads the flags, asks the cadence gate when told to, runs the steps of §2 and prints a summary. The mode flags exclude each other. §2 shows what each mode reads and writes.

| Mode | What it is for |
|---|---|
| live (no flag) | The run of the workflow (§12.1). |
| `--dry-run` | Shows what a run would find: it searches and scores like a live run, but writes nothing and sends no alert. |
| `--mock-api` | One run of the live path against the fake source (§13). Its state grows from run to run. |
| `--seed-demo` | Weeks of demo history for the dashboard (§13). It starts anew each time. |
| `--reset-history` | Deletes the four state files (§6.2) of `data/`, with `--demo` those of every directory under `data/demo/`. Without `--yes` it only lists them. Bundles stay. |

A mock or demo run replaces the bundles of the local dashboard, unless `--web-data-dir` names another directory. §14 has the command that restores them.

| Flag | For | Default | Meaning |
|---|---|---|---|
| `--if-due` | live, `--dry-run` | off | ask the cadence gate first (§11.1) |
| `--no-alerts` | live, `--dry-run` | off | send no alert; deals are still counted |
| `--data-dir DIR` | all | §2 | directory of the state |
| `--web-data-dir DIR` | live, `--mock-api`, `--seed-demo` | `web/public/data/` | directory of the bundles |
| `--now ISO` | all but `--reset-history` | the current time | start of the run; UTC unless it names an offset |
| `--settings PATH` | all | `config/settings.yaml` | settings file |
| `--seed N` | `--mock-api`, `--seed-demo` | 7 and 1337 | seed of the fake source |
| `--mock-profile NAME` | `--mock-api` | `mixed` | `mixed`, `generous` or `closed` (§13) |
| `--demo-days N` | `--seed-demo` | 45 | days to replay, 1 to 120 |
| `--demo-runs-per-day N` | `--seed-demo` | 3 | runs per replayed day, 1 to 6 |
| `--demo` | `--reset-history` | off | reset the mock and demo state instead |
| `--yes` | `--reset-history` | off | confirm the deletion |
| `--log-level LEVEL` | all | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |

A flag outside its modes is an error, and no flag can be shortened, so a slip such as `--demo` alone starts no live run. `--mock-api`, `--seed-demo` and `--reset-history --demo` refuse a state directory in `data/` outside `data/demo/`, because the workflow commits what lies there. A run refuses state files of another mode or format before its first request (§6.2).

| Exit code | When |
|---|---|
| 0 | The run finished, also when the source failed, blocked the run or is switched off, when an alert channel failed or has no secrets, or when the run was not due. The summary says which. |
| 1 | An internal error. After an unexpected exception, or when the registry fails its checks, the run is recorded as `ERROR` (§2). With broken settings or a `GITHUB_OUTPUT` file that cannot be written it has not begun, so nothing is recorded. |
| 2 | A wrong flag or value, a refused directory or state file, or a reset without `--yes`. No state and no bundle is written. |

### 11.1 Cadence gate

SkyWatch wants one scrape about every six hours. GitHub starts only one to five of the 24 hourly triggers of a day, and nobody can tell which. So the trigger is hourly, and the gate decides which of the started runs scrapes.

With `--if-due` a run looks in `data/telemetry.json` for the newest live run that counts. It is due 5 h 30 min after that run started: `schedule.cadence_hours` (6) less `schedule.tolerance_minutes` (30). Without the tolerance, a trigger that comes a few seconds earlier in its hour than the last one would lose an hour. When no run counts, or the file is missing or unreadable, the run is due.

| Status of `kiwi` in a run (§5.6) | Counts | Why |
|---|---|---|
| `ok` | yes | searches were answered |
| `blocked` | yes | the source does not want the requests, so the next try waits too |
| `disabled` | yes | nothing was sent; otherwise every trigger would commit and deploy the same data |
| `error` | no | no search was answered, so the next trigger tries again |

Only this status decides, so a run that crashed after its searches counts as well. A run whose record did not reach the repository is unknown to the gate, and the next trigger scrapes again. That happens when the scrape step hits its time limit or the push fails five times (§12.1).

A run that is not due prints one line, changes nothing under `data/` and `web/` and ends with exit code 0:

```
SkyWatch gate: not due; newest run that counts started 2026-12-22T07:17:42Z, due from 2026-12-22T12:47:42Z (now 2026-12-22T12:17:05Z)
```

A live or dry run also tells the workflow `ran=true` or `ran=false`, before its first request (§2, step 3).

### 11.2 Output

The summary goes to stdout, the log to stderr. With an empty state directory, `python -m skywatch.run --mock-api --now 2026-12-22T07:17:42Z` prints:

```
SkyWatch mock run 2026-12-22T07:17:42Z: health HEALTHY
  kiwi: ok, stopped on request_budget after 252 requests in 1108.9 s
  searches: 144 found a price, 99 found nothing that fits, 5 invalid, 2 errors; 7 were follow-ups; 129 trips checked, 94 with a price
  trips: 363 total, 94 with a price (0 verified, 94 warming up), 227 never checked
  deals: 0 candidates, 0 alerts (telegram disabled, email disabled)
  bundles: 121 written, 0 unchanged, 0 removed
```

§15 explains the health, §5.6 the status and the stop reason. After an exception the line says `stopped on an exception`, and `the search loop did not run` when the run failed before its first request. Two of the requests open the session. The time is that of the search loop, simulated in a mock run. `searches` counts this run, `trips` the stored state. A trip is checked when all its searches were answered, and `never checked` when there was no attempt so far. `verified` trips have enough history for a deal score, `warming up` ones not yet (§7.3). Candidates are trips good enough for an alert (§8). A channel reports `sent`, `skipped` (nothing to send), `not_configured`, `error` or `disabled` (this run sends none).

A dry run has no `bundles` line. Exit code 1 adds a line `error: …`, and `--if-due` puts the line of the gate first. `--seed-demo` prints the replayed runs, the trips by status, the deals and the bundles; `--reset-history` prints the deleted files.

The log has one line per request (§5.7). No secret appears in it. The lines of the HTTP library are off, because the address of a Telegram message holds the bot token.

## 12. GitHub Actions

### 12.1 `scrape-and-deploy.yml`

It starts every hour at minute 17 UTC, away from the full hour when GitHub is busiest, and by hand ("Run workflow") with the inputs `dry_run` (off) and `send_alerts` (on). The cron line must equal `schedule.cron` in the settings, which the dashboard shows; a test compares the two. GitHub switches the schedule off after 60 days without activity in the repository (SETUP.md).

There is one run at a time. A second one waits and never cancels the first, which could be in the middle of a commit. The workflow may write contents (the data commit), pages and the identity token (the deployment).

Job `scrape`, at most 45 minutes:

| # | Step | Runs | What it does and why |
|---|---|---|---|
| 1 | Checkout | always | Takes the tip of the branch, not the commit of the event. A run that waited must see the record of the run before it, or the gate would let it scrape again. |
| 2, 3 | Python 3.12, `requirements.txt` | always | Installs what a run needs. |
| 4 | Scrape, score & export | always | At most 30 minutes. Adds `--if-due` for a scheduled run and every re-run, `--dry-run` and `--no-alerts` by the inputs. A failure does not end the job yet, so the next steps can clean up. |
| 5 | Restore the previous bundles | the scrape failed | Puts `web/public/data/` back to the last commit. `data/` stays, because the gate needs the record of the failed run. The page gets that record too, so it shows the old prices with the error. |
| 6 | Commit | `ran=true`, no dry run, on `main` | Commits `data/` and the bundles as `data: scrape <time> [skip ci]`, if anything changed. Pulls and pushes up to five times, because another commit may come first. |
| 7–10 | Node 24, `npm ci`, build, upload of the site | `ran=true`, the scrape failed, or a re-run | The name of the artifact holds the number of the attempt, because `deploy-pages` stops at two artifacts of one name. |
| 11 | Fail the job | the scrape failed | The run turns red only after the site is built. |

Job `deploy`, at most 10 minutes, publishes the artifact: only on `main`, also after a failed scrape.

Step 4 gets the ten alert secrets and the address of the dashboard for the links in alerts: `https://<owner>.github.io/<repo>/`, or the repository variable `SKYWATCH_DASHBOARD_URL`. A missing secret arrives as an empty string and means `not_configured`.

| Case | Data commit | Site | Run |
|---|---|---|---|
| not due | none | unchanged | green |
| scraped | state and bundles | new | green |
| dry run | none | built from the committed data | green |
| failed after `ran=true` (exception, refused state file, time limit) | what changed in `data/`, and the record for the page | previous bundles, with this run's record if there is one | red |
| failed before `ran=true` (broken settings) | none | previous bundles again | red |
| re-run that is not due | none | built from the committed data | green |
| all five pushes failed | none | unchanged | red |
| the build failed | state and bundles | unchanged | red |
| run on another branch | none | built, not published | green |

A re-run always builds, because the attempt before may have committed its data and then failed to publish. Use "Re-run all jobs": "Re-run failed jobs" can put an older site over a newer one.

A run on another branch asks Kiwi.com like any other but keeps nothing. That makes it the way to try a change against the real source. Switch `dry_run` on there, or it sends alerts that no ledger remembers.

**Time limits.** 250 searches with pauses of 3 seconds take about 17 minutes. When the source is slow, no request starts later than 20 minutes after the first (`kiwi.time_budget_seconds`), and 30 minutes also cover the last answer, the scoring, the alerts (about 8 minutes when every channel times out) and the export. The rest of the job has 15 minutes. If you raise the budgets, raise both limits: prices are saved after the last search, so a run that is cut off loses them.

**Live guard.** It opens by itself on a GitHub-hosted runner (§5.7). The workflow never sets `SKYWATCH_ALLOW_LIVE`, so under `act` or on a self-hosted runner it sends nothing.

### 12.2 `ci.yml`

Runs on every push and pull request to `main` and by hand. A newer run of the same branch cancels the older one. Its two jobs, at most 20 minutes each, only read the repository and get no secret:

- Python 3.12 with `requirements-dev.txt`: `python -m pytest`.
- Node 24 in `web/`: `npm ci`, `npm run lint`, `npm run test`, `npm run build`.

Data commits do not start it: they carry `[skip ci]`, and GitHub starts no workflow for a push made with the token of a workflow. A red CI does not stop the scrape workflow, which runs whatever is on `main`.

### 12.3 Versions

| What | Version | Why |
|---|---|---|
| `actions/checkout`, `actions/setup-python`, `actions/setup-node` | v7 | named by the major version, so fixes arrive without a commit |
| `actions/upload-pages-artifact`, `actions/deploy-pages` | v5 | older majors need the Node 20 runtime, which GitHub's runners do not have |
| Python | 3.12 | the oldest version the code supports |
| Node | 24 (LTS) | Node 20 is past its end of life; Vitest 5 and jsdom 31 need at least 22 |

### 12.4 Files around the pipeline

| File | What it is for |
|---|---|
| `Makefile` | Short commands; `make help` lists them. |
| `requirements.txt`, `requirements-dev.txt` | What a run needs (httpx, PyYAML), and what the tests need on top (pytest, jsonschema). |
| `pyproject.toml` | Python version and pytest settings. The format of the data has its own number, `schema_version`. |
| `.env.example` | The names of the environment variables (§3.1), to copy to `.env`. |
| `.gitignore`, `.gitattributes` | §6.1. The temporary files of a killed run are ignored under `data/` but not under `web/public/data/`, because `git clean` in step 5 skips ignored files. |

## 13. Demo and fake source

`skywatch/demo/` is for work on the dashboard, for the tests, and for seeing what a change does without asking Kiwi.com. Its fake source takes the place of the server behind the HTTP client and speaks its format (§5.3). Everything from the plan to the export is the real code. The fake refuses wrong headers and unknown arguments as the server does, and every tool but `search-flight`. It opens no socket.

| Profile | What the fake source does |
|---|---|
| `mixed` | Some offers break a trip rule, and 1 search in 50 fails. About 3% of the itineraries are hidden-city tickets, but nine in ten for Stockholm, Copenhagen and Helsinki, where they fill whole lists at the real source too. The cities of `kiwi.self_transfer` have offers only when a self-transfer is allowed. Havana has none. |
| `generous` | Only nonstop flights with the shortest travel time, every day and to every city. Nothing fails, so every checked trip gets a price. |
| `closed` | HTTP 403 to the first request, so the run is blocked at once. |

Airports, distances, time zones and the minimum travel time (§5.1) are real. Timetables, airlines, stops, bags, prices and answer times are drawn. A price grows with the distance and depends on region, season and weekday. It drifts by a few percent, and now and then a city has a sale of 15 to 40% for some days, so that deals appear. Every draw comes from the seed: the same command with the same `--now` and an empty state directory gives the same files, byte for byte.

Booking links are null, so no demo page leads to a booking. The Google Flights links are real and show real fares.

The fake cannot tell which searches find the best price. Its lists have no gaps and its prices change once a day, while the real source leaves cheap trips out of wide searches and changes its offers within hours. Only a dry run on a branch (§12.1) answers that.

Time is simulated, so a mock run of 18 minutes is over in a second or two. `--seed-demo` replays 45 days with three runs a day in about half a minute, one run in thirty with `closed`. The result has deals of several tiers, trips without a price and a filled telemetry page.

The dashboard shows a banner above mock and demo data, and a live run refuses their state (§6.2).

## 14. Tests and gates

Rules for the Python tests:

- No test reaches the network. `tests/conftest.py` blocks every name lookup and connection that leaves the machine. HTTP goes to `httpx.MockTransport` or to the fake source.
- No test depends on the machine. The environment variables of §3.1 are removed, the time is passed in, and files go to temporary directories.
- The tests have settings of their own, `tests/fixtures/settings.yaml`, so a new break or another limit in `config/settings.yaml` fails no test. Of your file they check only that it loads, that its home airports are those of the registry and the schemas, that `kiwi.self_transfer` names cities of the registry, that its cron and its time budget fit the workflow, and that it holds no retired name.
- The answers in `tests/fixtures/kiwi/` came from the real server. They are cut to a few itineraries, and their booking links are made up.

| Area | `tests/test_….py` | What they guard |
|---|---|---|
| Trips and settings | `trips`, `models`, `config`, `links`, `timeutil`, `words` | trip rules and the 363 trips, records, the rules of §3, links |
| Registry | `registry_integrity`, `catalog_build` | the 119 nations with one city each, the six home airports; the committed files are what the script builds |
| Source | `wire`, `ingest_http`, `plan`, `kiwi`, `ingest_pipeline` | message format, headers, plan, stop rules, live guard |
| State | `offers`, `baselines`, `statefile` | what an answer or a failure leaves behind, daily samples, refused files |
| Scores and alerts | `engine`, `scoring`, `alerts_select`, `alerts_ledger`, `alerts_render`, `channels` | current fare, deal score, tiers, cooldown, texts, delivery |
| Runs | `cli`, `gate`, `telemetry`, `first_run`, `graceful_degradation`, `e2e_mock_pipeline` | flags, exit codes, gate, health, a failure in every phase, several days of runs |
| Bundles | `export`, `schemas` | contents, and that §9, `web/src/types/bundles.ts` and the JSON schemas agree |
| Fake and demo | `mock_api`, `demo_seed` | the fake refuses what the server refuses; equal seeds give equal bytes |
| Workflows and names | `workflows`, `no_retired_names` | steps and cases of §12.1, the names in SETUP.md; no retired name is left |

The tests of the dashboard lie next to its code in `web/src/` (§10.10).

`make test` runs all Python tests, `.venv/bin/python -m pytest tests/test_trips.py` one file. `make web-check` runs lint, tests and build of the dashboard. CI does both (§12.2).

**Before a release** run `make gate`: the Python tests, the demo seed, then `web-check`, all without an error. Then open the dashboard with `make dev` and look at both maps, the nation list, a nation, What SkyWatch looks for and Health, also at the width of a phone. A change in `skywatch/ingest/` also needs a dry run on a branch, because only the real server shows that it still understands the requests.

The gate leaves demo bundles in `web/public/data/`. Only the workflow commits live ones, so restore the directory before you commit:

```bash
if git ls-files --error-unmatch -- web/public/data >/dev/null 2>&1; then git checkout -- web/public/data; fi
git clean -fdq -- web/public/data
```

**What is never done:**

- No test, gate or CI job asks Kiwi.com. Only the scrape workflow does.
- Do not set `SKYWATCH_ALLOW_LIVE` on your computer, under `act` or on a self-hosted runner. The requests would come from your own connection, and a block would hit it.
- Do not commit what a plain `python -m skywatch.run` leaves on your computer. It sends nothing, but it records a `disabled` run in `data/`, which would hold back the next scrape for up to 5 h 30 min (§11.1).

## 15. Health rules

`skywatch/telemetry.py` gives every run a health status. Each row of this table that applies adds its reason, in this order, and the worst status counts.

| # | When | Status | Reason |
|---|---|---|---|
| 1 | an internal error ended the run | `ERROR` | `internal error: {type}: {message}` |
| 2 | the provider status is `blocked` | `DEGRADED` | `kiwi blocked the run: {stop_reason} after {n} requests` |
| 3 | the provider status is `error`, an exception ended the search loop, or the run stopped on `error_streak`, also after answers | `DEGRADED` | `kiwi failed: {last_error}` |
| 4 | at least 10 searches, and none found a price | `DEGRADED` | `{n} searches and none found a price` |
| 5 | at least 10 searches, and at least half ended `invalid` or `error` | `DEGRADED` | `{failed} of {n} searches failed` |
| | none of these | `HEALTHY` | |

- Rows 4 and 5 count the searches with an outcome (§5.6); fewer than 10 say too little. Row 2 counts all requests.
- `all_checked`, `request_budget` and `time_budget` are normal ends. So is `disabled`, because sending nothing was a decision; a note says why.
- When a run fails before ingestion has reported, the provider status is `error`, so row 3 applies together with row 1.
- A degraded run ends with exit code 0, an `ERROR` run with 1 (§11).

`STALE` in the dashboard is no health status; it comes from the schedule (§10.4).
