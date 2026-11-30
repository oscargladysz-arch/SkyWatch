"""End-to-end: a 10-day ``--mock-api`` simulation through the real live code path (ARCHITECTURE.md §14).

One run per UTC day (plus a second run on the deal day), each through ``skywatch.run.cli`` with the
in-process fake API: ingest -> engine -> telemetry -> export, into temporary dirs.

* Day 1: every route with a fare is WARMING_UP with 0/7 prior days; nothing is VERIFIED.
* Days 2-7: still nothing VERIFIED (at most 6 prior days).
* Day 8: routes with 7 prior days (everything the daily bulk sweep returns) become VERIFIED.
* Day 9: an injected ~40 % price drop on one route triggers exactly one alert through a fake
  Notifier; the next runs (6 h later, and day 10) are suppressed by the dedup ledger.
* Bundles validate against ``schemas/``: 167 nation files, 6 routes per city; live ``data/`` untouched.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from skywatch.catalog import Catalog, load_catalog
from skywatch.config import Settings, load_settings
from skywatch.demo.mock_api import MOCK_NO_SERVICE, MockWorld, mock_transport
from skywatch.models import route_key
from skywatch.paths import DATA_DIR, DEMO_DATA_DIR, SCHEMAS_DIR, state_paths
from skywatch.run import EXIT_OK, RunOutcome, cli
from skywatch.timeutil import iso_utc

pytestmark = pytest.mark.slow

DAY1 = datetime(2026, 11, 20, 6, 7, tzinfo=UTC)
SEED = 7
DEAL_DAY = 9
DEAL_MULTIPLIER = 0.6  # ~40 % below the route's normal price
PREFERRED_NATIONS = ("IS", "NL", "DK", "SE", "JP", "KR")


class RecordingNotifier:
    """Fake engine.Notifier: records every dispatch and reports both channels as sent."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.contexts: list[dict[str, Any]] = []

    def dispatch(self, deals: list[Any], context: dict[str, Any]) -> dict[str, str]:
        self.calls.append([d.key for d in deals])
        self.contexts.append(context)
        return {"telegram": "sent", "email": "sent"}


@dataclass
class RunView:
    label: str
    now: datetime
    outcome: RunOutcome
    summary: dict[str, Any]
    routes: dict[str, dict[str, Any]]  # route key -> RouteDetail from nations/*.json
    dispatches: int  # notifier calls so far


@dataclass
class Simulation:
    settings: Settings
    catalog: Catalog
    world: MockWorld
    deal_key: str
    state: Path
    web: Path
    notifier: RecordingNotifier
    runs: dict[str, RunView]
    live_before: dict[str, str]
    live_after: dict[str, str]


def live_tree() -> dict[str, str]:
    """sha256 of every live state file (data/ minus data/demo/)."""
    out = {}
    if DATA_DIR.exists():
        for p in sorted(DATA_DIR.rglob("*")):
            if p.is_file() and not p.resolve().is_relative_to(DEMO_DATA_DIR.resolve()):
                out[str(p.relative_to(DATA_DIR))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def bundle_routes(web: Path) -> dict[str, dict[str, Any]]:
    routes: dict[str, dict[str, Any]] = {}
    for path in sorted((web / "nations").glob("*.json")):
        for city in read(path)["cities"]:
            for r in city["routes"]:
                routes[r["key"]] = r
    return routes


def pick_deal_route(world: MockWorld, catalog: Catalog, settings: Settings) -> str:
    """A route the daily bulk sweep always returns with a strict fare (so it is VERIFIED on day 8)."""
    for iso2 in PREFERRED_NATIONS:
        for city in catalog.nation(iso2).cities:
            for origin in settings.origins:
                if world.in_bulk(origin, city.code) and not world.flex_only(origin, city.code):
                    return route_key(origin, city.code)
    raise AssertionError("no suitable deal route in the mock world")


@pytest.fixture(scope="module")
def sim(tmp_path_factory: pytest.TempPathFactory) -> Simulation:
    root = tmp_path_factory.mktemp("e2e")
    state, web = root / "state", root / "web"
    settings, catalog = load_settings(), load_catalog()
    world = MockWorld(catalog, settings, seed=SEED)
    deal_key = pick_deal_route(world, catalog, settings)
    notifier = RecordingNotifier()
    live_before = live_tree()

    schedule = [(f"day{d}", DAY1 + timedelta(days=d - 1)) for d in range(1, 10)]
    schedule += [("day9b", DAY1 + timedelta(days=DEAL_DAY - 1, hours=6)), ("day10", DAY1 + timedelta(days=9))]
    deal_from = (DAY1 + timedelta(days=DEAL_DAY - 1)).date()
    runs: dict[str, RunView] = {}
    for label, now in schedule:
        overrides = {deal_key: DEAL_MULTIPLIER} if now.date() >= deal_from else None
        day_world = MockWorld(catalog, settings, seed=SEED, price_overrides=overrides)
        outcome = cli(
            ["--mock-api", "--now", iso_utc(now), "--data-dir", str(state), "--web-data-dir", str(web)],
            transport=mock_transport(catalog, settings, now=now, world=day_world),
            notifier=notifier,
        )
        assert outcome.exit_code == EXIT_OK, f"{label}: {outcome.error}"
        runs[label] = RunView(label, now, outcome, read(web / "summary.json"), bundle_routes(web), len(notifier.calls))
    return Simulation(settings, catalog, world, deal_key, state, web, notifier, runs, live_before, live_tree())


def bulk_strict_routes(sim: Simulation) -> set[str]:
    return {
        route_key(o, c.code)
        for c in sim.catalog.cities()
        for o in sim.settings.origins
        if sim.world.in_bulk(o, c.code) and not sim.world.flex_only(o, c.code)
    }


# ---------------------------------------------------------------- warmup gate
def test_day1_everything_warming_up_zero_of_seven(sim: Simulation) -> None:
    day1 = sim.runs["day1"]
    stats = day1.summary["stats"]
    assert day1.summary["mode"] == "mock"
    assert stats["routes_verified"] == 0
    assert stats["routes_with_fares"] > 1000, "the mock world should cover most routes on day 1"
    assert stats["routes_warming"] == stats["routes_with_fares"]
    with_fares = [r for r in day1.routes.values() if r["fare"] is not None]
    assert len(with_fares) == stats["routes_with_fares"]
    for r in day1.routes.values():
        assert r["required_days"] == 7
        assert r["sample_days"] == 0
        assert r["status"] == ("WARMING_UP" if r["fare"] is not None else "NO_DATA")
        assert r["drop_pct"] is None and r["tier"] is None and r["deal_score"] is None
    coverage = {n["iso2"]: n["coverage"] for n in day1.summary["nations"]}
    assert "LIVE" not in coverage.values()
    for iso2 in MOCK_NO_SERVICE:
        assert coverage[iso2] == "NO_DATA"


def test_days_2_to_7_still_warming(sim: Simulation) -> None:
    for d in range(2, 8):
        view = sim.runs[f"day{d}"]
        assert view.summary["stats"]["routes_verified"] == 0, f"day {d}"
        assert max(r["sample_days"] for r in view.routes.values()) == d - 1


def test_day8_routes_with_seven_prior_days_are_verified(sim: Simulation) -> None:
    day8 = sim.runs["day8"]
    for key, r in day8.routes.items():
        verified = r["fare"] is not None and r["sample_days"] >= 7
        assert (r["status"] == "VERIFIED") == verified, f"{key}: {r['status']} with {r['sample_days']} days"
        if r["status"] == "VERIFIED":
            assert r["tier"] is not None and r["drop_pct"] is not None and r["color"] is not None
    expected = bulk_strict_routes(sim)
    verified = {k for k, r in day8.routes.items() if r["status"] == "VERIFIED"}
    missing = sorted(expected - verified)
    assert not missing, f"{len(missing)} daily-observed routes not VERIFIED on day 8, e.g. {missing[:5]}"
    assert all(day8.routes[k]["sample_days"] == 7 for k in expected)
    assert day8.summary["stats"]["routes_verified"] == len(verified) > 0
    assert any(n["coverage"] == "LIVE" for n in day8.summary["nations"])


def test_no_alerts_before_the_injected_drop(sim: Simulation) -> None:
    for d in range(1, DEAL_DAY):
        view = sim.runs[f"day{d}"]
        assert view.outcome.engine.deals == [], f"day {d}: unexpected candidates"
        assert view.dispatches == 0


# ---------------------------------------------------------------- alert + dedup
def test_injected_drop_alerts_exactly_once(sim: Simulation) -> None:
    deal_day = sim.runs[f"day{DEAL_DAY}"]
    assert sim.notifier.calls[0] == [sim.deal_key], sim.notifier.calls
    assert deal_day.dispatches == 1
    assert deal_day.outcome.engine.alerts_sent == 1
    assert [d.key for d in deal_day.outcome.engine.deals] == [sim.deal_key]
    route = deal_day.routes[sim.deal_key]
    assert route["status"] == "VERIFIED"
    assert route["drop_pct"] >= 20
    assert route["tier"] in ("STEAL", "GREAT_DEAL")
    assert route["fare"]["window"] == "strict"
    ledger = read(state_paths(sim.state).alerts_ledger)
    assert ledger["mode"] == "mock"
    assert [e["route"] for e in ledger["entries"]] == [sim.deal_key]
    assert set(ledger["entries"][0]["channels"]) == {"email", "telegram"}


def test_dedup_suppresses_the_next_runs(sim: Simulation) -> None:
    for label in ("day9b", "day10"):
        view = sim.runs[label]
        assert [d.key for d in view.outcome.engine.deals] == [sim.deal_key], f"{label}: still a candidate"
        assert view.outcome.engine.alerts_sent == 0, f"{label}: dedup failed"
        assert view.dispatches == 1, f"{label}: notifier called again"
    assert len(sim.notifier.calls) == 1
    assert len(read(state_paths(sim.state).alerts_ledger)["entries"]) == 1


# ---------------------------------------------------------------- bundles, telemetry, isolation
def _validator(name: str) -> jsonschema.protocols.Validator:
    schema = read(SCHEMAS_DIR / f"{name}.schema.json")
    cls = jsonschema.validators.validator_for(schema)
    cls.check_schema(schema)
    return cls(schema)


def test_bundles_validate_against_schemas(sim: Simulation) -> None:
    errors: list[str] = []
    summary_v, nation_v, telemetry_v = _validator("summary"), _validator("nation"), _validator("telemetry")
    errors += [f"summary: {e.message}" for e in summary_v.iter_errors(read(sim.web / "summary.json"))]
    for path in sorted((sim.web / "nations").glob("*.json")):
        errors += [f"{path.name}: {e.message}" for e in nation_v.iter_errors(read(path))]
    errors += [f"telemetry: {e.message}" for e in telemetry_v.iter_errors(read(sim.web / "telemetry.json"))]
    assert not errors, "\n".join(errors[:20])


def test_167_nation_files_with_six_routes_per_city(sim: Simulation) -> None:
    files = sorted(p.stem for p in (sim.web / "nations").glob("*.json"))
    assert files == sorted(n.iso2 for n in sim.catalog.nations)
    origins = list(sim.settings.origins)
    for path in (sim.web / "nations").glob("*.json"):
        bundle = read(path)
        assert bundle["mode"] == "mock"
        assert [c["code"] for c in bundle["cities"]] == [c.code for c in sim.catalog.nation(path.stem).cities]
        for city in bundle["cities"]:
            assert [r["origin"] for r in city["routes"]] == origins, f"{path.name}/{city['code']}"
    assert len(read(sim.web / "summary.json")["nations"]) == 167


def test_telemetry_accumulates_mock_runs(sim: Simulation) -> None:
    doc = read(sim.web / "telemetry.json")
    assert doc == read(state_paths(sim.state).telemetry)
    assert doc["mode"] == "mock"
    assert len(doc["runs"]) == len(sim.runs)
    assert doc["current"] == doc["runs"][-1]
    assert {r["mode"] for r in doc["runs"]} == {"mock"}
    assert doc["providers"]["travelpayouts"]["status"] == "ok"
    assert doc["current"]["requests"]["total"] > 0
    assert doc["providers"]["serpapi"]["quota"]["used_this_month"] > 0, "mock mode exercises SerpApi"
    for path in state_paths(sim.state).all():
        assert read(path)["mode"] == "mock", path


def test_live_data_untouched(sim: Simulation) -> None:
    assert sim.live_after == sim.live_before
