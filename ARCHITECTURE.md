# SkyWatch: Architecture & Contracts (v1)

Personal, zero-cost flight-deal observability: **6 US East Coast origins × 167 nations**, refreshed hourly by GitHub Actions, published as a static dashboard on GitHub Pages. This document is the **locked contract** between modules. Code must match it. Change it only deliberately, and update both sides (Python and TS) together.

**Principles.** $0 to run. No mutable binary state in git (deterministic JSON only). Every nation and route is scored the same way against its *own* history, with no regional weighting. Missing secrets or provider failures degrade gracefully: the pipeline exits 0 and the site still deploys. The pipeline never silently drops one of the 167 nations.

---

## 1. Repository layout & ownership

```
SkyWatch/
├── ARCHITECTURE.md  SETUP.md  README.md
├── pyproject.toml (pytest cfg)  requirements.txt  requirements-dev.txt
├── config/
│   ├── settings.yaml          all tunables (§3)                      [LEAD, frozen keys]
│   ├── nations_master.json    canonical 167 nations, spec order      [LEAD, FROZEN]
│   ├── origins.json           6 origins, exact spec coordinates      [LEAD, FROZEN]
│   ├── city_selection.json    curated cities per nation (builder input)  [A1]
│   ├── targets.json           GENERATED registry, committed (§4)     [A1 via scripts/build_catalog.py]
│   ├── airlines.json          GENERATED {"airlines":{IATA:name}}     [A1]
│   └── reference/             committed Travelpayouts subset (offline fallback) [A1]
├── scripts/build_catalog.py                                          [A1]
├── skywatch/
│   ├── paths.py jsonio.py timeutil.py geo.py links.py models.py colors.py config.py catalog.py  [LEAD]
│   ├── telemetry.py  ingest/{http,travelpayouts,serpapi,normalize,filters,scan_state,pipeline}.py [A1]
│   ├── scoring.py  history/{baselines,snapshots}.py  alerts/{ledger,select,render,telegram,email}.py
│   │   engine.py  export.py                                          [A2]
│   ├── run.py (CLI)  demo/{seed,mock_api}.py                         [A4]
├── schemas/{summary,nation,telemetry}.schema.json  (JSON Schema of §9) [A2]
├── data/                      LIVE state, committed by CI (§6)
│   └── demo/                  demo/mock state, .gitignored, never live
├── web/                       Vite + React + TS + Tailwind dashboard (§10) [A3]
│   └── public/data/           GENERATED bundles (§9). Written ONLY by skywatch.export
├── tests/                     pytest. A1/A2 add unit-test files; A4 owns conftest + integration
└── .github/workflows/{scrape-and-deploy,ci}.yml                     [A4]
```

Lead-owned files are shared contracts. Agents fix genuine bugs there only with minimal changes, and they report each change.

## 2. Pipeline (one run, hourly)

```
load Settings + Secrets ─► load + validate Catalog (167 nations, 6 origins)
   │
   ▼
INGEST (A1) ── Stage 1 bulk sweep (per origin) ─► Stage 2 gap-fill (rotating, budgeted) ─► SerpApi enrich (quota-guarded)
   │           every request ─► TelemetryRecorder (latency, status, 429s, retries)
   ▼  IngestResult{fares[], route_checks, provider_status, stats}
ENGINE (A2) ── snapshots merge (fresh replaces, stale expires) ─► baselines update (daily lowest, 180 d)
   │           ─► score every route (VERIFIED / WARMING_UP / NO_DATA, tiers, provisional) ─► alerts (dedup) ─► persist
   ▼  EngineResult
TELEMETRY finalize (A1) ─► EXPORT (A2) web/public/data/{summary.json, nations/*.json, telemetry.json}
   ▼
CI (A4): commit data/ + web/public/data/ [skip ci] ─► npm ci && npm run build ─► deploy Pages
```

## 3. Configuration & secrets

`config/settings.yaml` is parsed only by `skywatch.config.load_settings()` into frozen dataclasses. Defaults: strict window 3–5 nights, flex window 6–7 nights, economy, round-trip, unlimited stops, no blocked carriers, 365-day horizon, `min_baseline_days: 7`, `alerts.min_drop_pct: 20`, `cooldown_hours: 72`, `rearm_drop_pct: 5`.

### 3.1 Environment variables (`Secrets.from_env()`; all optional)

| Var | Purpose | When absent |
|---|---|---|
| `TRAVELPAYOUTS_TOKEN` | Primary data (header `X-Access-Token`) | provider `not_configured`, run health `ERROR`, exit 0, bundles still exported |
| `SERPAPI_KEY` | Google Travel Explore enrichment | provider `not_configured` (not an error) |
| `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` | Telegram alerts | channel `not_configured`, logged |
| `RESEND_API_KEY` + `ALERT_EMAIL_TO` (`RESEND_FROM` opt.) | Email via Resend (preferred) | try SMTP |
| `SMTP_HOST` `SMTP_PORT` `SMTP_USER` `SMTP_PASS` `ALERT_EMAIL_TO` (`SMTP_FROM` opt.) | Email fallback (465 = SSL, else STARTTLS) | channel `not_configured` |
| `SKYWATCH_DASHBOARD_URL` | Deep links `{url}#nation/{ISO2}` | links omitted |

Never log secret values. Log presence only, via `Secrets.redacted()`.

## 4. Registry (`config/targets.json`, generated, committed)

`scripts/build_catalog.py` builds it deterministically from `nations_master.json`, `origins.json`, `city_selection.json`, and the Travelpayouts static reference data (`https://api.travelpayouts.com/data/en/{countries,cities,airports,airlines}.json`, no token needed). Downloads are cached in `data/cache/` (gitignored). If the network fails, it falls back to the committed subset in `config/reference/`. Output contains no timestamps, so identical inputs give byte-identical output.

```jsonc
{
  "schema_version": 1,
  "source": {"reference": "travelpayouts" | "fallback", "reference_digest": "sha256:<hex>"},
  "counts": {"nations": 167, "cities": <int>, "origins": 6, "routes": <cities*6>},
  "origins": [ {"iata","name","short_name","metro","lat","lon","tz"} ×6 ],   // from origins.json
  "nations": [                                                               // exactly 167, master order
    {"iso2","name","region","continent",
     "centroid": {"lat","lon"},
     "is_gateway": false, "gateway_note": null,       // true for MC AD LI SM
     "restricted": false, "restriction_note": null,   // informational only, never excluded
     "cities": [ {"code","name","lat","lon","airports":[...],"tz","is_gateway","gateway_note","located_in_iso2"} ]}
  ]
}
```

Rules:
- City count per nation scales with size and connectivity: 1–3 for small nations, up to 5–8 hubs for large ones (BR, IN, CN, AU, JP, ZA, RU, ID…). Target total is **≈300–360 cities (≈1,800–2,200 routes)**.
- `code` is the Travelpayouts **city** code (e.g. `TYO`, `SAO`, `BJS`) and is unique across the catalog. Each airport belongs to exactly one city.
- **Airport-less microstates** (city `is_gateway: true`, `located_in_iso2` = host country, `gateway_note` shown in the UI): Monaco → `NCE`; Andorra → `BCN`, `TLS`; Liechtenstein → `ZRH`; San Marino → `RMI`, `BLQ`.
- **Restricted / sparse** nations (at least KP UA YE SY LY AF SD SS SO RU BY) stay in the registry with `restricted: true` and a short note. With no fares, they show `NO_DATA`.
- `skywatch.catalog.load_catalog()` loads the file and `Catalog.validate()` asserts parity with `nations_master.json`. `run.py` calls `validate()` on every run.

## 5. Ingestion (A1)

### 5.1 Travelpayouts Data API v3 (cached prices, $0)

Async `httpx.AsyncClient`, header `X-Access-Token`, `asyncio.Semaphore(concurrency=4)`, token-bucket limiter at `requests_per_minute: 120`.

| Stage | Endpoint | Params | Calls/run |
|---|---|---|---|
| 1 Bulk discovery | `/aviasales/v3/prices_for_dates` | `origin={IATA}&one_way=false&direct=false&currency=usd&market=us&sorting=price&limit=1000&page=N` (no destination) | ≤ 6 × `max_pages`(2) = 12 |
| 1 Bulk discovery | `/aviasales/v3/get_latest_prices` | `origin={IATA}&period_type=year&one_way=false&currency=usd&limit=1000&sorting=price&show_to_affiliates=false&trip_class=0&page=N` | ≤ 12 |
| 2 Gap-fill | `/aviasales/v3/prices_for_dates` | `origin={IATA}&destination={CITY}&one_way=false&direct=false&currency=usd&sorting=price&limit=30&market=us` | ≤ `max_requests_per_run` (360) and ≤ `time_budget_seconds` (240 s) |

Pagination stops early when a page returns fewer than `limit` rows. Stage 1 and Stage 2 total at most **≈384 TP requests per run (≈9,200/day at the hourly cadence)**, which takes about 3–4 min at 120 rpm.

### 5.2 Expected provider payloads (parse tolerantly; unknown fields ignored)

```jsonc
// prices_for_dates → {"success":true,"currency":"usd","data":[
{"origin":"NYC","destination":"BCN","origin_airport":"JFK","destination_airport":"BCN","price":512,
 "airline":"TP","flight_number":"202","departure_at":"2027-01-14T19:35:00-05:00","return_at":"2027-01-18T11:05:00+01:00",
 "transfers":1,"return_transfers":1,"duration":1210,"duration_to":600,"duration_back":610,"link":"/search/JFK1401BCN18011?t=..."}
// get_latest_prices → {"success":true,"data":[            (city-level rows: no origin_airport / destination_airport)
{"origin":"NYC","destination":"BCN","depart_date":"2027-01-14","return_date":"2027-01-18","value":512,
 "number_of_changes":1,"trip_class":0,"show_to_affiliates":false,"found_at":"2026-11-28T10:11:12+04:00","distance":6150,"actual":true,"duration":1210}
// SerpApi google_travel_explore → {"search_metadata":{...},"search_parameters":{...},"destinations":[
{"name":"Barcelona","country":"Spain","destination_airport":{"code":"BCN"},"start_date":"2027-01-15","end_date":"2027-01-18",
 "flight_price":512,"hotel_price":140,"airline":"TAP Air Portugal","airline_code":"TP","number_of_stops":1,"flight_duration":600,
 "destination_id":"/m/01f62","gps_coordinates":{...},"thumbnail":"...","link":"https://www.google.com/travel/explore?...","serpapi_link":"..."}
```
**Verified by A1 on 2026-11-29** against the official docs (Travelpayouts "Aviasales Data API", updated 2026-11-19; "API rate limits", 2026-10-22; serpapi.com/google-travel-explore-api). The parsed fields above are unchanged; differences are additive or unused:
- Both Travelpayouts endpoints accept a **city or airport** IATA code for `origin` (and the optional `destination`). Auth is the `X-Access-Token` header (or `token`). `market` defaults to `ru`, so `market=us` is required; `limit` max is 1000; prices are cache data (`prices_for_dates`: found in the last 48 h). Limits: 600 req/min (`prices_for_dates`) and 300 req/min (`get_latest_prices`); exceeding them returns 429, and `X-Rate-Limit-Remaining` / `X-Rate-Limit-Reset` headers report the budget.
- `prices_for_dates`: the shape above is exact. `get_latest_prices`: rows are city-level only; `gate` is not documented for v3 (it was v2) and is ignored if present; `found_at` may carry a UTC offset (normalized to `…Z`); `duration` semantics are undocumented, so it is not used. Metro rows (`NYC`/`WAS`) are attributed only to the airport that was queried (§5.3).
- SerpApi: `departure_id` takes one uppercase airport IATA code (or a kgmid), `type=1` round trip, `travel_duration=2` one week (weekend trips, `1`, are too short for the 3–7-night windows and yielded no fares live), `month=0` the next 6 months. An empty search returns HTTP 200 with `{"error":"Google hasn't returned any results for this query."}`, which counts as success with zero rows.
- Reference data: Travelpayouts places `BWI` in its own city `BWI`, not `WAS`. A `BWI` query therefore returns `origin:"BWI"` (attributed by rule 2), never `WAS` rows.

### 5.3 Attribution & mapping
- **Origin**: if `origin_airport` is one of the 6, use it. Else if `origin` is one of the 6, use it. Else if `origin` equals the queried airport's `metro` (NYC / WAS / PHL), attribute the row to the **queried** airport and count it in `stats.rows_metro_attributed`. Else reject. Non-monitored airports such as LGA are rejected.
- **Destination**: `catalog.city_for_code(destination_airport) or catalog.city_for_code(destination)`. Unmonitored → reject.

### 5.4 Normalization & filters → `Fare` (`skywatch/models.py`)
- `depart_date`/`return_date` = first 10 chars of `departure_at`/`return_at` (local calendar dates). `nights = (return − depart).days`.
- Reject reasons, each counted in `stats.rejected_<reason>`: `one_way` (no return), `duration` (not in strict 3–5 or flex 6–7), `dates` (departure before today+`min_lead_days` or beyond `horizon_days`), `cabin` (`trip_class` present and ≠ 0), `carrier` (in `blocked_carriers`), `stops` (> `max_stops` when set), `price` (≤ 0), `origin`, `unmonitored`.
- `window = "strict"` if 3 ≤ nights ≤ 5 (and the weekday pattern holds, if `enforce_weekday_pattern`). Otherwise `"flex"` if 6 ≤ nights ≤ 7 and flex is enabled.
- `weekday_match` = depart ∈ {THU, FRI} and return ∈ {SUN, MON, TUE}. `stops = max(transfers, return_transfers)` or `number_of_changes`.
- Dedup: keep the cheapest fare per `(route, depart_date, return_date)`. On equal price, prefer source order `travelpayouts_dates > travelpayouts_latest > serpapi_explore` (`Fare.sort_key`).

### 5.5 Gap-fill rotation (`data/state/scan_state.json`)
1. Universe = every catalog route (cities × 6). Skip routes that already have a strict fare from Stage 1 in this run.
2. Skip routes in miss-backoff: after `m ≥ 1` consecutive empty results, a route waits `miss_backoff_hours[min(m,5)−1]` (6/12/24/48/72 h) after `last_checked_at`.
3. Priority order: never-checked routes first, ordered by `(city rank within nation, nation index, origin index)`. This puts every nation's primary city × 6 origins first. Remaining routes are ordered by oldest `last_checked_at`.
4. Stop at `max_requests_per_run` or `time_budget_seconds`, whichever comes first. Record `found`/`empty`/`error` per route (errors do not advance `last_checked_at`).

### 5.6 Retry, rate limits, errors
- Retry on 429, 5xx and network/timeouts, at most `max_retries` (4) times. Delay = `min(backoff_max, base·2^attempt) + jitter(0–250 ms)`. Honour `Retry-After`.
- After any 429, halve the limiter rate (floor 10 rpm) for the rest of the run.
- 401/403: mark the provider `error` ("auth"), stop further calls to it this run, continue the pipeline.
- Other 4xx: no retry; record an error.
- `sleep`, `clock` and `transport` are injectable, so tests never sleep and never touch the network.

### 5.7 SerpApi (optional enrichment, $0 tier)
Runs only if `SERPAPI_KEY` is set and the mode is not dry-run. `GET serpapi.com/search.json?engine=google_travel_explore&departure_id={IATA}&type=1&travel_duration=2&month=0&currency=USD&gl=us&hl=en&api_key=…`. Each run rotates `origins_per_run` (2) origins via `next_origin_index`. **Hard guard:** per-run allowance = `min(origins_per_run, daily_cap(6) − used_today, monthly_cap(180) − used_this_month)`. Counters live in `data/telemetry.json` (`providers.serpapi.quota`) and reset at the UTC day/month rollover. Fares go through the same normalization with `source: "serpapi_explore"`. When exhausted, status is `quota_exhausted`.

### 5.8 Links
`google_flights_link(origin, dest_airport or city, depart, return)` →
`https://www.google.com/travel/flights?q=Flights+to+{DEST}+from+{ORIG}+on+{DEPART}+through+{RETURN}`. The Aviasales link is `https://www.aviasales.com` + API `link` when present (`skywatch.links`).

## 6. Persistence (git-safe)

### 6.1 Git hygiene rules
1. **No SQLite or other binary state.** Only deterministic JSON is stored, written via `skywatch.jsonio.write_json`: sorted keys, compact separators, UTF-8, no NaN, trailing newline, atomic replace, **write-only-if-changed**.
2. Large maps are written **one entry per line** (`expand_keys`), so git diffs and pack deltas stay line-local.
3. Number formats: prices are ints (USD); percentages and scores have 1 decimal; medians and p25 have 1 decimal; latencies are int ms.
4. Volatile values (`generated_at`, run counters) live only in `summary.json` and `telemetry.json`. Nation bundles contain **no timestamps of the export itself**, so unchanged nations don't churn.
5. Rolling caps: series 180 days, telemetry 60 runs, alert ledger 30 days. Expired snapshots are deleted.
6. The exporter rewrites `web/public/data/` fully and removes orphan `nations/*.json`.
7. CI commits only `data/` (excluding `data/demo/`) and `web/public/data/`, once per run, with `[skip ci]`, using a shallow checkout (`fetch-depth: 1`). `.gitattributes` marks these paths `linguist-generated`.
8. Estimated growth: state ≈ 1–4 MB and bundles ≈ 2–3 MB on disk. Compressed deltas run ≈ 30–150 KB per run. At the hourly cadence (8,760 runs a year) that is up to ≈ 1.3 GB a year, past GitHub's recommended 1 GB for a Pages source repository, so old data commits will eventually need pruning.

### 6.2 State files (live root `data/`; demo/mock root `data/demo/`). Each file has `"schema_version":1`, `"mode":"live"|"mock"|"demo"`, `"updated_at"`
**Live runs refuse to load a state file whose `mode` ≠ `live`.** This is the demo-pollution guard.

| File | Owner | Shape (`expand_keys`) |
|---|---|---|
| `history/route_baselines.json` | A2 | `routes: {"JFK-BCN": {"strict": {"series": {"2026-11-28": 512, …}, "stats": BaselineStats & {"as_of": "YYYY-MM-DD"}}, "flex"?: {…same…}}}`, `window_days` (expand `routes`) |
| `state/snapshots.json` | A2 | `routes: {"JFK-BCN": {"strict": Fare \| null, "flex": Fare \| null}}`, holding only routes with ≥ 1 fare (expand `routes`). Fare = `Fare.to_dict()` |
| `state/scan_state.json` | A1 | `routes: {"JFK-BCN": {"last_checked_at", "last_found_at", "misses": int, "last_result": "found"\|"empty"\|"error"}}` (expand `routes`) |
| `alerts_sent.json` | A2 | `entries: [{"route", "depart_date", "return_date", "price_usd", "median", "drop_pct", "sent_at", "channels": [...]}]` sorted by (`sent_at`, `route`) (expand `entries`) |
| `telemetry.json` | A1 | `TelemetryDoc` (§9.3), including the SerpApi quota counters (expand `runs`) |

`BaselineStats = {"median": float, "p25": float, "min": int, "max": int, "sample_days": int}`

## 7. Historical scoring engine (A2)

### 7.1 Observations & baselines
- **Observation day** = UTC date of the run start. For each route seen **fresh** this run: `series[day] = min(existing, cheapest fresh fare price)`, kept separately per window (`strict`, `flex`). Carried-forward fares **never** add observations. Series are trimmed to `window_days` (180).
- **Stats use prior days only** (`date < today`): `median` = `statistics.median`. `p25` = `statistics.quantiles(v, n=4, method="inclusive")[0]` (the value itself when n = 1). `sample_days` = count of prior days. All are recomputed every run.

### 7.2 Current fare (snapshots)
- Primary fare for a route = cheapest current `strict` fare if one exists, else cheapest current `flex` fare.
- If the route was observed this run, the fresh best fare per window **replaces** the stored one. If not observed, the stored fare carries forward while `observed_at` is newer than `ttl_hours` (72) and `depart_date ≥ today`. Otherwise it is dropped.

### 7.3 Status & warmup gate
- `NO_DATA`: no current fare.
- `VERIFIED`: current fare and `sample_days(window) ≥ min_baseline_days` (7). The UI labels a route `WARMING_UP (X/7d)` while `X < 7`.
- `WARMING_UP`: current fare otherwise.
- Only `VERIFIED` routes get `drop_pct`, `deal_score`, `tier` and `color`. Warming-up routes **never** alert.

### 7.4 Formulas (identical for every route; no regional weights)
- `drop_pct = round((M − P) / M × 100, 1)`, where M is the prior median and P the current price. Positive means cheaper than normal. **Rounding happens before classification.**
- `deal_score = round(clamp(50 + drop_pct × 50 / clamp_pct, 0, 100), 1)` with `clamp_pct = 40`. So +40% → 100, 0% → 50, −40% → 0.
- Tiers (thresholds applied in order):

| Tier | `drop_pct` | Color |
|---|---|---|
| `STEAL` | ≥ 30 | `#00E676` |
| `GREAT_DEAL` | ≥ 15 | `#4ADE80` |
| `GOOD_DEAL` | ≥ 5 | `#A3E635` |
| `TYPICAL` | > −5 | `#FBBF24` |
| `ABOVE_AVG` | > −20 | `#FB923C` |
| `OVERPRICED` | otherwise (≤ −20) | `#EF4444` |

- **Continuous gradient** (`skywatch/colors.py`, TS twin `web/src/lib/colors.ts`). Linear sRGB interpolation between stops at the tier midpoints:
  `0→#EF4444, 12.5→#EF4444, 34.375→#FB923C, 50→#FBBF24, 62.5→#A3E635, 78.125→#4ADE80, 93.75→#00E676, 100→#00E676`.
  Each channel = `floor(a+(b−a)t+0.5)`. Output is uppercase hex.
  Golden values both implementations must match: `20→#F35F41, 25→#F6713F, 40→#FBA233, 43.75→#FBAD2E, 56.25→#CFD32D, 68.75→#7FE353, 70→#78E259, 87.5→#1EE37A`.
- Muted states: warming `#22D3EE` (cyan), no-data `#475569` (slate).

### 7.5 Provisional value score (Day-1 "Warmup Preview"; any route with a fare)
- `ppk = price_usd / haversine_km(origin, city)`.
- Distance bands (km): `[0,2500) [2500,5000) [5000,7500) [7500,10000) [10000,12500) [12500,∞)`.
- Peers = routes with a current fare in the same band **and** window. If there are fewer than 5 peers, use all routes of that window.
- `ppk_score = 100 × (1 − rank)`, where `rank = (count(ppk < x) + 0.5·(count(ppk == x) − 1)) / (n − 1)`; 50 when n = 1.
- `spread_score`: compare the route's price to the median of that city's current prices across origins (same window). With ≥ 2 prices, `clamp(50 + spread_pct × 50/clamp_pct, 0, 100)`, where `spread_pct = (city_median − P) / city_median × 100`. Otherwise 50.
- `provisional_value_score = round(0.6·ppk_score + 0.4·spread_score, 1)`. `provisional_color = score_color(it)`.

### 7.6 Aggregations
- **City / route "best"**: among the city's routes, take the `VERIFIED` route with the max `deal_score`. If none is verified, take the cheapest price. Ties go to the canonical origin order.
- **Nation coverage**:
  - `LIVE`: any `VERIFIED` route.
  - `WARMING_UP`: any route with a fare.
  - `NO_DATA`: otherwise.
- **Nation fields**:
  - `cheapest`: min price over the nation's primary fares.
  - `best_deal`: max `deal_score` over its `VERIFIED` routes.
  - `best_origin`: `best_deal.origin ?? cheapest.origin`.
  - `warmup_days`: max `sample_days` over routes with fares.
- `baseline_maturity_pct = round(100 × routes_verified / routes_with_fares, 1)`, or 0 when there are no fares.

## 8. Alerting (A2)

- **Candidate**: route is `VERIFIED`; fare window is `strict` (or `include_flex`); the fare is **fresh this run**; `drop_pct ≥ min_drop_pct` (20). Candidates are sorted by `drop_pct` descending.
- **Dedup** (`alerts_sent.json`): with `cooldown_scope: route`, skip if the same route alerted within `cooldown_hours` (72) **unless** `price ≤ last_alert_price × (1 − rearm_drop_pct/100)`. With `route_dates`, the same rule is keyed by `(route, depart, return)`. Ledger entries are written only after ≥ 1 channel reports `sent`, never on dry-run.
- **Telegram** (`sendMessage`, `parse_mode=HTML`, `disable_web_page_preview=true`):
  - Card content: tier emoji (`STEAL 🚨`, `GREAT_DEAL 🔥`, `GOOD_DEAL ✅`), `ORIG → City, Country`, `$Price (was $Median median, −XX%)`, `Thu Jan 14 → Mon Jan 18 · 4 nights`, airline name/IATA, stops, the Google Flights link and the dashboard deep link `{dashboard_url}#nation/{ISO2}`.
  - With more than `telegram_max_cards` (5) deals: send the top 5 cards plus 1 digest. Messages are ≤ 4096 chars, about 1.1 s apart.
- **Email**: one dark-mode HTML digest per run with ≥ 1 new deal, grouped by drop band (≥ 30%, 20–30%), with Google Flights buttons and a footer showing run health and latency (avg/p95), sent via Resend (`POST https://api.resend.com/emails`) or SMTP fallback.
- Missing secrets: log it, set channel status `not_configured`, exit 0. Channel statuses are `sent | skipped | not_configured | error | disabled`.

## 9. Web bundles (`web/public/data/`), the frontend contract

These are TypeScript interfaces. `web/src/types/bundles.ts` copies them **verbatim**. The Python exporter emits exactly these keys; nothing is omitted, and `null` stands for absent. Dates are `YYYY-MM-DD`; timestamps are ISO UTC `…Z`.

```ts
export type Mode = "live" | "mock" | "demo";
export type RunMode = "live" | "dry_run" | "mock" | "demo";
export type OriginCode = "EWR" | "JFK" | "PHL" | "IAD" | "BWI" | "DCA";
export type RouteStatus = "VERIFIED" | "WARMING_UP" | "NO_DATA";
export type DealTier = "STEAL" | "GREAT_DEAL" | "GOOD_DEAL" | "TYPICAL" | "ABOVE_AVG" | "OVERPRICED";
export type NationCoverage = "LIVE" | "WARMING_UP" | "NO_DATA";
export type TripWindow = "strict" | "flex";
export type FareSource = "travelpayouts_dates" | "travelpayouts_latest" | "serpapi_explore" | "demo" | "mock";
export type HealthStatus = "HEALTHY" | "DEGRADED" | "ERROR";
export type ProviderStatus = "ok" | "degraded" | "error" | "not_configured" | "quota_exhausted" | "disabled" | "skipped";

/** Scores: drop/deal/tier/color are non-null only when status === "VERIFIED". */
export interface Scores {
  drop_pct: number | null;                 // 1 dp, +ve = cheaper than median
  deal_score: number | null;               // 0..100, 1 dp
  tier: DealTier | null;
  color: string | null;                    // "#RRGGBB" gradient(deal_score)
  provisional_value_score: number | null;  // 0..100, any route with a fare (§7.5)
  provisional_color: string | null;
}

// ---------- 9.1 summary.json ----------
export interface SummaryBundle {
  schema_version: 1;
  mode: Mode;
  generated_at: string;
  settings: {
    origins: OriginCode[];
    nights_min: number; nights_max: number;
    flex_enabled: boolean; flex_nights_min: number; flex_nights_max: number;
    min_baseline_days: number; alert_min_drop_pct: number; clamp_pct: number;
    cadence_hours: number; cron: string; dashboard_url: string | null;
  };
  origins: OriginInfo[];                   // canonical order
  stats: GlobalStats;
  nations: NationSummary[];                // EXACTLY 167, master order
  globe: { points: GlobePoint[]; arcs: GlobeArc[] };
}
export interface OriginInfo { iata: OriginCode; name: string; short_name: string; metro: string; lat: number; lon: number }
export interface RouteRef extends Scores {
  key: string; origin: OriginCode; city: string; city_name: string; iso2: string; nation: string;
  status: "VERIFIED" | "WARMING_UP";
  window: TripWindow;
  price_usd: number; depart_date: string; return_date: string; nights: number;
  sample_days: number;
}
export interface GlobalStats {
  nations_total: number; cities_total: number; routes_total: number;
  routes_with_fares: number; routes_verified: number; routes_warming: number;
  nations_live: number; nations_warming: number; nations_no_data: number; nations_gateway: number;
  baseline_maturity_pct: number;
  deals_count: number;                     // VERIFIED with tier STEAL|GREAT_DEAL|GOOD_DEAL
  alert_grade_count: number;               // VERIFIED strict with drop_pct >= alert_min_drop_pct
  cheapest: RouteRef | null;
  best_deal: RouteRef | null;
}
export interface NationSummary {
  iso2: string; name: string; region: string; continent: string;
  centroid: { lat: number; lon: number };
  is_gateway: boolean; gateway_note: string | null;
  restricted: boolean; restriction_note: string | null;
  coverage: NationCoverage;
  city_count: number; cities: string[];   // city codes, catalog order
  routes_total: number; routes_with_fares: number; routes_verified: number;
  warmup_days: number;
  cheapest: RouteRef | null;
  best_deal: RouteRef | null;
  best_origin: OriginCode | null;
}
export interface GlobePoint {               // one per monitored city
  city: string; city_name: string; iso2: string; nation: string;
  lat: number; lon: number; is_gateway: boolean;
  status: RouteStatus;                     // best of its 6 routes: VERIFIED > WARMING_UP > NO_DATA
  best: RouteRef | null;
}
export interface GlobeArc extends Scores {  // one per route WITH a current fare
  key: string; origin: OriginCode; city: string; iso2: string;
  status: "VERIFIED" | "WARMING_UP";
  window: TripWindow;
  price_usd: number; depart_date: string; return_date: string; nights: number;
  stops: number | null; airline: string | null;
  sample_days: number;
  is_city_best: boolean;                   // §7.6 rule; ALL-origins mode draws only these
}

// ---------- 9.2 nations/{ISO2}.json (lazy-loaded; one per nation, 167 files) ----------
export interface NationBundle {
  schema_version: 1;
  mode: Mode;
  nation: NationSummary;                   // identical object to summary.nations[i]
  cities: CityDetail[];                    // catalog order, >= 1
}
export interface CityDetail {
  code: string; name: string; lat: number; lon: number; airports: string[];
  is_gateway: boolean; gateway_note: string | null; located_in_iso2: string;
  status: RouteStatus;
  best: RouteRef | null;
  routes: RouteDetail[];                   // EXACTLY 6, settings.origins order
}
export interface RouteDetail extends Scores {
  key: string; origin: OriginCode; city: string;
  status: RouteStatus;
  fare: FareView | null;                   // primary current fare (strict, else flex)
  baseline: BaselineStats | null;          // prior-day stats of fare.window (strict when no fare)
  sample_days: number; required_days: number;
  is_best: boolean;
  sparkline: Sparkline | null;             // series of fare.window (strict when no fare)
}
export interface BaselineStats { median: number; p25: number; min: number; max: number; sample_days: number }
/** Daily lowest prices for consecutive UTC days from `start` through the run day; leading nulls trimmed; ≤ sparkline_days. */
export interface Sparkline { start: string; values: (number | null)[] }
export interface FareView {
  price_usd: number; depart_date: string; return_date: string; nights: number;
  window: TripWindow; weekday_match: boolean;
  airline: string | null; airline_name: string | null;
  stops: number | null; duration_minutes: number | null; dest_airport: string | null;
  source: FareSource; found_at: string | null; observed_at: string;
  google_flights_link: string; aviasales_link: string | null;
}

// ---------- 9.3 telemetry.json (== data/telemetry.json, minus nothing) ----------
export interface LatencyStats { n: number; avg: number; p50: number; p95: number; max: number } // int ms; nearest-rank; zeros when n=0
export interface RequestCounts { total: number; ok: number; errors: number; http_429: number; retries: number }
export interface Coverage {
  nations_total: number; live: number; warming_up: number; no_data: number; gateway_mapped: number;
  cities_total: number; routes_total: number; routes_with_fares: number; routes_verified: number; routes_warming: number;
}
export interface RunRecord {
  run_id: string;                          // == started_at
  started_at: string; finished_at: string; duration_s: number;
  mode: RunMode; status: HealthStatus; reasons: string[];
  requests: RequestCounts; success_pct: number; latency_ms: LatencyStats;
  by_provider: Record<string, { status: ProviderStatus; requests: RequestCounts; latency_ms: LatencyStats }>;
  by_origin: Record<string, { requests: RequestCounts; latency_ms: LatencyStats; fares_found: number }>;
  stages: {
    bulk: { requests: number; fares: number };
    gapfill: { requests: number; routes_checked: number; routes_found: number; routes_pending: number; budget_exhausted: boolean };
    serpapi: { requests: number; fares: number };
  };
  fares_found: number; routes_updated: number; deals_found: number; alerts_sent: number;
  coverage: Coverage; baseline_maturity_pct: number;
  notes: string[];
}
export interface ProviderHealth {
  status: ProviderStatus; last_ok_at: string | null; last_error: string | null;
  requests: RequestCounts; latency_ms: LatencyStats;     // latest run
}
export interface SerpQuota {
  month: string; used_this_month: number; monthly_cap: number; provider_monthly_limit: number;
  day: string; used_today: number; daily_cap: number; next_origin_index: number;
}
export interface AirportHealth {
  status: HealthStatus; routes_tracked: number; routes_with_fares: number; routes_verified: number;
  requests: number; errors: number; avg_latency_ms: number; p95_latency_ms: number;
}
export interface TelemetryDoc {
  schema_version: 1; mode: Mode; generated_at: string;
  health: { status: HealthStatus; reasons: string[] };
  schedule: { cron: string; cadence_hours: number; last_run_at: string | null; next_run_at: string | null };
  current: RunRecord | null;               // === runs[runs.length - 1]
  runs: RunRecord[];                       // oldest → newest, <= 60
  providers: { travelpayouts: ProviderHealth; serpapi: ProviderHealth & { quota: SerpQuota } };
  airports: Record<string, AirportHealth>; // keyed by origin, all 6 present
  coverage: Coverage;
  baseline_maturity_pct: number;
}
```

Size budgets: `summary.json` ≤ 1.5 MB raw (measured ≈ 0.95 MB at 85% route coverage and ≈ 1.1 MB at 100%; only ≈ 70–110 KB gzipped on Pages, and globe arcs dominate). Each nation file ≤ 80 KB (peak measured 62 KB). `telemetry.json` ≤ 250 KB. The exporter logs a warning when a budget is exceeded.

## 10. Frontend (A3), `web/`

Stack: Vite 8, React 19, TypeScript 7 (`tsc -b`), Tailwind CSS 4 (`@tailwindcss/vite`), `react-globe.gl` (three.js), `recharts` 3, `lucide-react`, oxlint, and Vitest 5 with jsdom and Testing Library. Node 24 LTS.
- `vite.config.ts`: `base: './'`. Data is fetched from `${import.meta.env.BASE_URL}data/…`, so the site works under any Pages path.
- Hash routing (no server rewrites): `#nation/{ISO2}` (also accept `#/nation/{ISO2}`), `#telemetry`, default = globe + directory. Python builds deep links as `{dashboard_url}#nation/{ISO2}`.
- `summary.json` and `telemetry.json` load at startup and refresh every 10 min. Nation bundles load lazily and are cached. The globe chunk is code-split (`React.lazy`).
- Visual tokens: background `#060A12`, panels `#0D1422` (glass), borders `#1E293B`, monospace for IATA codes, prices, latencies and percentages. Tier colors and gradient come from §7.4. When `mode !== "live"`, a persistent **DEMO / MOCK DATA** banner is shown.
- Views:
  - Telemetry strip (always visible).
  - 3D deal globe: hubs, arcs and points; origin pills; legend; deal slider; auto-rotate; Strict/Preview toggle; tooltips; click to focus and drill down.
  - 167-nation directory: search, region/status filters, sort.
  - Nation drill-down: city cards with a 6-airport snapshot, sparkline vs median, best badge, Google Flights button. Selecting a city highlights its arcs.
  - Telemetry & Health view.
- Scripts: `dev`, `build` (`tsc -b && vite build`), `lint` (oxlint, zero warnings), `test` (`vitest run`), `typecheck`.

## 11. CLI (`python -m skywatch.run`) (A4)

| Invocation | Network | Writes state | Writes bundles | Alerts |
|---|---|---|---|---|
| *(default)* live | TP (+SerpApi) | `data/` | yes, `mode:"live"` | yes (if secrets) |
| `--dry-run` | TP only (SerpApi skipped to protect quota) | no | no | no (prints summary) |
| `--mock-api` | none (in-process `httpx.MockTransport`) | `data/demo/mock/` only (accumulates across runs) | yes, `mode:"mock"` | no |
| `--seed-demo` | none | `data/demo/seed/` only (wiped + regenerated each time) | yes, `mode:"demo"` | no |
| `--reset-history [--demo] --yes` | none | deletes live (or demo) state files | no | no |

Other flags: `--no-alerts`, `--data-dir`, `--web-data-dir`, `--now ISO`, `--settings`, `--seed N`, `--demo-days 45`, `--demo-runs 30`, `--log-level`.
- **Guards**: non-live modes refuse to use the live `data/` dir (`paths.is_live_data_dir`). Live mode refuses state files whose `mode ≠ live`.
- Exit codes: 0 for success **and** graceful degradation (missing secrets, provider failures); 1 only for unhandled internal errors. On crash, the CLI still records an `ERROR` run and exports bundles (best effort).

## 12. CI/CD (A4)

- **`scrape-and-deploy.yml`**:
  - Triggers: `cron: '17 * * * *'` (hourly, off the top of the hour; must equal `schedule.cron` in `config/settings.yaml`) and `workflow_dispatch` (`dry_run`, `send_alerts` booleans).
  - Permissions: `contents: write`, `pages: write`, `id-token: write`. `concurrency: skywatch-scrape` (no cancel).
  - Steps: checkout (`fetch-depth: 1`) → Python 3.12 (pip cache) → `python -m skywatch.run` with secrets and `SKYWATCH_DASHBOARD_URL=https://<owner lower>.github.io/<repo>/` → commit `data/` and `web/public/data/` (if changed) with `[skip ci]`, `git pull --rebase` + push with retry → Node **24** + `npm ci` + `npm run build` in `web/` → `actions/upload-pages-artifact` → `deploy-pages` job (`environment: github-pages`).
  - A failed scrape step still deploys the previous data, and the job is then marked failed.
- **`ci.yml`**: push/PR to `main` (data commits carry `[skip ci]`). Runs `pytest` (Python 3.12) and, in `web/`, `npm ci && npm run lint && npm run test && npm run build`.
- **Node version**: Node 24 instead of 20. Node 20 reached EOL in April 2026, and Vitest 5 and jsdom 31 require Node ≥ 22.
- **Action versions** (verified 2026-11-30): `checkout@v7`, `setup-python@v7`, `setup-node@v7`, `upload-pages-artifact@v5`, `deploy-pages@v5`. The originally requested `upload-pages-artifact@v3` + `deploy-pages@v4` depend on the Node 20 Actions runtime, which GitHub removed from runners in September 2026 (`deploy-pages@v4` declares `node20`; `upload-pages-artifact@v3` wraps `upload-artifact@v4`).

### 12.1 Implementation notes (additive to §13)
- `EngineResult.run_day: str | None` is the observation day. The exporter uses it as the sparkline end day.
- State files must carry the run's `mode`. A mismatch or missing mode raises `skywatch.history.statefile.StateModeError`. State is always *read* (dry runs score real history) and only *written* when `persist=True`.
- **Rounding** of percentages and scores is exact half-up (56.25 → 56.3, 4.95 → 5.0), not Python's banker's `round()`, to match the TS twin.
- **Notifier context**: `{"now", "run_day", "mode", "dashboard_url", "health": telemetry.interim() | None, "coverage", "baseline_maturity_pct", "candidates_total"}`. `dispatch` receives only post-dedup deals (never empty). The default notifier is `skywatch.alerts.build_notifier(settings, secrets, catalog, *, transport, sleep, smtp_factory)`.
- `mock_transport(...)` also accepts `price_overrides`, `world`, `clock`, `inject_429_every` (test hooks). The CLI exits `2` on usage errors and guard refusals.

## 13. Python module contracts (cross-agent signatures; keep them stable)

```python
# skywatch/telemetry.py (A1)
class TelemetryRecorder:
    def __init__(self, settings: Settings, *, previous: dict | None, started_at: datetime, mode: RunMode) -> None
    def record_request(self, *, provider: str, endpoint: str, origin: str | None, status_code: int | None,
                       latency_ms: float, ok: bool, attempts: int = 1, http_429: int = 0, error: str | None = None) -> None
    def set_provider_status(self, provider: str, status: ProviderStatus, *, error: str | None = None) -> None
    def add_stage(self, stage: str, **counts: int | bool) -> None     # ints accumulate, bools overwrite
    def note(self, message: str) -> None
    def mark_failed(self, error: str) -> None                         # forces run status ERROR
    def interim(self) -> dict                                         # {"requests","latency_ms","success_pct","status"} so far
    def serpapi_allowance(self, now: datetime) -> int                 # §5.7 guard
    def consume_serpapi(self, now: datetime, n: int = 1) -> None
    serpapi_next_origin_index: int                                    # read/write property
    def finalize(self, *, finished_at: datetime, fares_found: int, routes_updated: int, deals_found: int,
                 alerts_sent: int, coverage: dict, baseline_maturity_pct: float,
                 airport_routes: dict[str, dict[str, int]]) -> dict  # -> TelemetryDoc (§9.3)
def load_telemetry(path: Path) -> dict | None
def save_telemetry(path: Path, doc: dict) -> bool
def latency_stats(samples: Sequence[float]) -> dict                   # LatencyStats

# skywatch/ingest/filters.py (A1)
def classify_trip(depart_date: str, return_date: str | None, search: SearchSettings, *, today: date
                  ) -> tuple[TripWindow | None, int | None, bool, str | None]   # (window, nights, weekday_match, reject_reason)

# skywatch/ingest/pipeline.py (A1)
async def run_ingestion(settings: Settings, secrets: Secrets, catalog: Catalog, *, data_dir: Path,
                        telemetry: TelemetryRecorder, now: datetime, transport: httpx.AsyncBaseTransport | None = None,
                        persist: bool = True, allow_serpapi: bool = True,
                        sleep: Callable[[float], Awaitable[None]] | None = None,
                        clock: Callable[[], float] | None = None) -> IngestResult

# skywatch/scoring.py (A2)
def compute_drop_pct(median: float, price: float) -> float
def deal_score(drop_pct: float, clamp_pct: float = 40) -> float
def classify_tier(drop_pct: float) -> DealTier
def baseline_stats(values: Sequence[int]) -> dict | None              # BaselineStats or None if empty

# skywatch/engine.py (A2)
@dataclass
class ScoredRoute:
    key: str; origin: str; city: str; iso2: str; status: RouteStatus
    fare: Fare | None; fresh: bool; baseline: dict | None; sample_days: int
    drop_pct: float | None; deal_score: float | None; tier: DealTier | None; color: str | None
    provisional_value_score: float | None; provisional_color: str | None
    series: dict[str, int]
@dataclass
class EngineResult:
    routes: dict[str, ScoredRoute]               # EVERY catalog route incl. NO_DATA
    deals: list[ScoredRoute]                     # alert candidates this run (pre-dedup), drop desc
    alerts_sent: int
    alert_channels: dict[str, str]               # telegram/email -> sent|skipped|not_configured|error|disabled
    coverage: dict                               # Coverage
    baseline_maturity_pct: float
    routes_updated: int
    airport_routes: dict[str, dict[str, int]]    # origin -> {routes_tracked, routes_with_fares, routes_verified}
class Notifier(Protocol):
    def dispatch(self, deals: list[ScoredRoute], context: dict) -> dict[str, str]   # channel -> status
def process_run(settings: Settings, secrets: Secrets, catalog: Catalog, ingest: IngestResult, *, data_dir: Path,
                now: datetime, telemetry: TelemetryRecorder | None, send_alerts: bool, persist: bool,
                mode: BundleMode = "live", notifier: Notifier | None = None) -> EngineResult

# skywatch/export.py (A2)
def export_bundles(settings: Settings, catalog: Catalog, result: EngineResult, telemetry_doc: dict, *,
                   out_dir: Path, mode: BundleMode, now: datetime) -> dict   # {"files_written","files_unchanged","files_removed"}

# skywatch/demo (A4)
def seed_demo(settings, catalog, *, now: datetime, data_dir: Path, web_out: Path,
              days: int = 45, runs: int = 30, seed: int = 1337) -> dict
def mock_transport(catalog: Catalog, settings: Settings, *, now: datetime, seed: int = 7) -> httpx.MockTransport
```
`run.py` order: settings → catalog.validate → `TelemetryRecorder(previous=load_telemetry)` → `run_ingestion` → `process_run` → `telemetry.finalize` → `save_telemetry` (unless dry-run) → `export_bundles` (unless dry-run).

`--seed-demo` synthesizes prior-day series into `data/demo/seed/history/route_baselines.json` and synthetic history runs into `data/demo/seed/telemetry.json`. It then feeds today's synthetic fares (`source:"demo"`) as an `IngestResult` through the **real** `process_run` (`send_alerts=False`) and `export_bundles(mode="demo")`.

## 14. Testing & verification

- **pytest** (no network; `httpx.MockTransport`/respx; injected `sleep`/`clock`):
  - Registry: exactly 167 names, 6 origins with exact coordinates, gateways.
  - Long-weekend filter.
  - Median, drop, score, gradient math, and the warmup gate.
  - Alert dedup and cooldown.
  - Graceful degradation without any env vars.
  - Retry/backoff/429 handling, budgets and rotation.
  - Telemetry percentiles and the SerpApi quota guard.
  - Export: valid against `schemas/`, 167 nation files, 6 routes per city.
  - E2E multi-day `--mock-api` simulation: routes reach VERIFIED on day 8, alerts fire once and dedup holds.
  - Demo isolation: live `data/` untouched.
- **web**: Vitest renders the directory with **all 167 nations** and every `nations/*.json` drill-down (6 airport rows per city). `react-globe.gl` is mocked in jsdom. Color parity uses the golden values in §7.4. Tests read a deterministic demo dataset that `scripts/make-sample-data.mjs` writes to `web/.test-data/` (Vitest `globalSetup`), never `web/public/data`, which the scraper overwrites with live data.
- **Release gate**: `pytest` green → `python -m skywatch.run --seed-demo` → `npm run lint && npm run test && npm run build` with zero errors → browser check of the globe, directory and drill-downs.

## 15. Health rules (computed in `TelemetryRecorder.finalize`)

| Status | Condition |
|---|---|
| `ERROR` | Travelpayouts `not_configured` or `error`; or `success_pct` < 50 with requests attempted; or `mark_failed` called |
| `DEGRADED` | `success_pct` < 90; or any HTTP 429; or SerpApi `error`; or gap-fill skipped routes because of auth |
| `HEALTHY` | otherwise |

`success_pct = round(100·ok/total, 1)`, or 0.0 when total = 0. Per-airport `AirportHealth.status` applies the same success thresholds to that origin's requests. `reasons[]` holds human-readable causes (e.g. `"TRAVELPAYOUTS_TOKEN not configured"`, `"7.5% of requests failed"`, `"3 HTTP 429 responses"`). The UI additionally flags the data as **STALE** when `now − last_run_at > 2 × cadence`.
