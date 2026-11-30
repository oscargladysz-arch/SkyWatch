# SkyWatch

A personal, zero-cost flight-deal monitor. It watches round-trip economy fares from **6 US East
Coast airports** (EWR, JFK, PHL, IAD, BWI, DCA) to **167 nations** every 6 hours. It scores every
route against its own price history and alerts you on Telegram and/or email when a fare drops
20 % or more below normal. The results are published as a static 3D-globe dashboard on GitHub Pages.

- **Pipeline** (Python 3.12, GitHub Actions cron `0 */6 * * *`): Travelpayouts cached prices,
  with optional SerpApi enrichment → daily-lowest baselines (180 days) → VERIFIED / WARMING_UP /
  NO_DATA scoring with deal tiers → deduplicated alerts → JSON bundles.
- **Dashboard** (`web/`: Vite, React, TypeScript, Tailwind, react-globe.gl): deal globe, a
  167-nation directory, nation drill-downs (6 airports per city, sparkline vs median, Google Flights
  links), and pipeline telemetry (health, latency, quotas).
- **$0 to run**: a public repo (free Actions minutes and Pages), free provider tiers, and state
  stored as deterministic JSON in git.

## Quick start (no API keys needed)

```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m skywatch.run --seed-demo   # realistic demo data, offline
cd web && npm ci && npm run dev                # open http://localhost:5173
```

## CLI

| Command | What it does |
|---|---|
| `python -m skywatch.run` | Live run (what CI runs every 6 h) |
| `python -m skywatch.run --dry-run` | Fetch + score; writes nothing, sends nothing |
| `python -m skywatch.run --mock-api` | Full pipeline against an in-process fake API |
| `python -m skywatch.run --seed-demo` | Demo history + telemetry for the dashboard |
| `python -m skywatch.run --reset-history [--demo] --yes` | Delete live (or demo) state |

Missing secrets never fail a run. The CLI exits 0 and logs what is not configured. It exits 1
only on internal errors, and only after recording the failed run.

## Docs

- [SETUP.md](SETUP.md): repository, Pages, secrets, first run, local development.
- [ARCHITECTURE.md](ARCHITECTURE.md): module contracts, scoring formulas, data formats.
- [.env.example](.env.example): every environment variable.
- Workflows: [Scrape & Deploy](.github/workflows/scrape-and-deploy.yml) and [CI](.github/workflows/ci.yml).
