"""``--seed-demo``: offline, realistic, deterministic, demo-only (ARCHITECTURE.md §11, §13, §14)."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from skywatch.catalog import load_catalog
from skywatch.config import load_settings
from skywatch.demo.seed import NO_DATA_NATIONS, seed_demo
from skywatch.paths import DATA_DIR, DEMO_DATA_DIR, SCHEMAS_DIR, state_paths
from skywatch.run import EXIT_OK, EXIT_USAGE, RunOutcome, cli
from skywatch.timeutil import parse_iso

NOW = "2026-11-29T14:23:11Z"
SEED = "1337"


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def digest_tree(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def live_tree() -> dict[str, str]:
    out = {}
    if DATA_DIR.exists():
        for p in sorted(DATA_DIR.rglob("*")):
            if p.is_file() and not p.resolve().is_relative_to(DEMO_DATA_DIR.resolve()):
                out[str(p.relative_to(DATA_DIR))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def seed_into(root: Path, *extra: str) -> RunOutcome:
    return cli(["--seed-demo", "--now", NOW, "--seed", SEED, "--data-dir", str(root / "state"), "--web-data-dir", str(root / "web"), *extra])


@pytest.fixture(scope="module")
def seeded(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("seed")
    before = live_tree()
    outcome = seed_into(root)
    return {"root": root, "outcome": outcome, "web": root / "web", "state": root / "state", "live_before": before, "live_after": live_tree()}


def test_seed_succeeds(seeded: dict[str, Any]) -> None:
    outcome = seeded["outcome"]
    assert outcome.exit_code == EXIT_OK, outcome.error
    assert outcome.seed is not None and outcome.seed["mode"] == "demo"


def test_167_nation_files_in_demo_mode(seeded: dict[str, Any]) -> None:
    web = seeded["web"]
    catalog, settings = load_catalog(), load_settings()
    files = sorted(p.stem for p in (web / "nations").glob("*.json"))
    assert files == sorted(n.iso2 for n in catalog.nations)
    summary = read(web / "summary.json")
    assert summary["mode"] == "demo" and len(summary["nations"]) == 167
    for path in (web / "nations").glob("*.json"):
        bundle = read(path)
        assert bundle["mode"] == "demo"
        for city in bundle["cities"]:
            assert [r["origin"] for r in city["routes"]] == list(settings.origins)
            for r in city["routes"]:
                if r["fare"] is not None:
                    assert r["fare"]["source"] == "demo"
    assert read(web / "telemetry.json")["mode"] == "demo"


def test_thirty_runs_of_realistic_telemetry(seeded: dict[str, Any]) -> None:
    doc = read(seeded["web"] / "telemetry.json")
    runs = doc["runs"]
    assert len(runs) == 30
    assert doc["current"] == runs[-1]
    assert [r["started_at"] for r in runs] == sorted(r["started_at"] for r in runs)
    # The final run ends at the seed time (never in the future) and started before it.
    assert runs[-1]["finished_at"] == NOW
    assert runs[-1]["started_at"] < NOW
    statuses = Counter(r["status"] for r in runs)
    assert statuses["DEGRADED"] == 1 and statuses["HEALTHY"] == 29, statuses
    degraded = next(r for r in runs if r["status"] == "DEGRADED")
    assert degraded["requests"]["http_429"] > 0
    assert sum(r["requests"]["http_429"] for r in runs) == degraded["requests"]["http_429"]
    healthy = [r for r in runs if r["status"] == "HEALTHY"]
    p50 = sorted(r["latency_ms"]["p50"] for r in healthy)
    p95 = sorted(r["latency_ms"]["p95"] for r in healthy)
    assert 280 <= p50[len(p50) // 2] <= 480, p50
    assert 850 <= p95[len(p95) // 2] <= 1650, p95
    assert all(r["requests"]["total"] > 250 for r in runs)
    quota = doc["providers"]["serpapi"]["quota"]
    assert quota["used_this_month"] > 0 and quota["used_today"] <= quota["daily_cap"]
    assert {r["by_provider"]["serpapi"]["status"] for r in runs} >= {"ok"}
    assert doc["providers"]["travelpayouts"]["status"] == "ok"
    assert doc["health"]["status"] == "HEALTHY"
    assert set(doc["airports"]) == set(load_settings().origins)


def test_coverage_mix(seeded: dict[str, Any]) -> None:
    summary = read(seeded["web"] / "summary.json")
    coverage = {n["iso2"]: n["coverage"] for n in summary["nations"]}
    counts = Counter(coverage.values())
    for iso2 in NO_DATA_NATIONS:
        assert coverage[iso2] == "NO_DATA", iso2
    assert counts["NO_DATA"] == len(NO_DATA_NATIONS)
    assert 8 <= counts["WARMING_UP"] <= 20, counts
    assert counts["LIVE"] >= 125, counts
    for n in summary["nations"]:
        if n["coverage"] == "WARMING_UP":
            assert 1 <= n["warmup_days"] <= 6, (n["iso2"], n["warmup_days"])
    stats = summary["stats"]
    assert stats["routes_with_fares"] < stats["routes_total"], "some airport routes must be missing"
    assert stats["routes_verified"] > 0.8 * stats["routes_with_fares"]
    assert stats["nations_gateway"] == 4


def test_every_tier_and_flex_only_routes(seeded: dict[str, Any]) -> None:
    tiers: Counter[str] = Counter()
    flex_primary: set[str] = set()
    missing_in_live = 0
    for path in (seeded["web"] / "nations").glob("*.json"):
        bundle = read(path)
        for city in bundle["cities"]:
            for r in city["routes"]:
                if r["status"] == "VERIFIED":
                    tiers[r["tier"]] += 1
                if r["fare"] is not None and r["fare"]["window"] == "flex":
                    flex_primary.add(path.stem)
                if r["fare"] is None and bundle["nation"]["coverage"] == "LIVE":
                    missing_in_live += 1
    assert set(tiers) == {"STEAL", "GREAT_DEAL", "GOOD_DEAL", "TYPICAL", "ABOVE_AVG", "OVERPRICED"}, tiers
    assert tiers["STEAL"] >= 10
    assert flex_primary, "remote nations should have flex-only routes"
    assert missing_in_live > 0
    summary = read(seeded["web"] / "summary.json")
    assert summary["stats"]["deals_count"] > 0 and summary["stats"]["alert_grade_count"] > 0
    assert summary["stats"]["best_deal"]["tier"] == "STEAL"


def test_state_files_are_demo_only(seeded: dict[str, Any]) -> None:
    paths = state_paths(seeded["state"])
    baselines = read(paths.baselines)
    assert (baselines["mode"], baselines["schema_version"], baselines["window_days"]) == ("demo", 1, 180)
    some = next(iter(baselines["routes"].values()))
    window = some.get("strict") or some.get("flex")
    assert window["series"] and window["stats"]["sample_days"] >= 1
    longest = max(len(w["series"]) for r in baselines["routes"].values() for w in r.values())
    assert 40 <= longest <= 46, longest  # 45 prior days (+ today), minus occasional gaps
    assert read(paths.snapshots)["mode"] == "demo"
    assert read(paths.telemetry)["mode"] == "demo"
    assert not paths.alerts_ledger.exists(), "the demo never sends alerts"


def test_bundles_validate_against_schemas(seeded: dict[str, Any]) -> None:
    web = seeded["web"]
    errors: list[str] = []
    for name, files in (
        ("summary", [web / "summary.json"]),
        ("telemetry", [web / "telemetry.json"]),
        ("nation", sorted((web / "nations").glob("*.json"))),
    ):
        schema = read(SCHEMAS_DIR / f"{name}.schema.json")
        validator = jsonschema.validators.validator_for(schema)(schema)
        for path in files:
            errors += [f"{path.name}: {e.message}" for e in validator.iter_errors(read(path))]
    assert not errors, "\n".join(errors[:20])


def test_deterministic_for_fixed_seed_and_now(seeded: dict[str, Any], tmp_path: Path) -> None:
    again = seed_into(tmp_path)
    assert again.exit_code == EXIT_OK
    assert digest_tree(tmp_path / "web") == digest_tree(seeded["web"])
    assert digest_tree(tmp_path / "state") == digest_tree(seeded["state"])


def test_other_seed_changes_the_data(seeded: dict[str, Any], tmp_path: Path) -> None:
    other = cli(["--seed-demo", "--now", NOW, "--seed", "99", "--data-dir", str(tmp_path / "s"), "--web-data-dir", str(tmp_path / "w")])
    assert other.exit_code == EXIT_OK
    assert read(tmp_path / "w" / "summary.json") != read(seeded["web"] / "summary.json")


def test_live_data_never_written(seeded: dict[str, Any]) -> None:
    assert seeded["live_after"] == seeded["live_before"]


def test_reseeding_wipes_old_demo_state(tmp_path: Path) -> None:
    stale = tmp_path / "state" / "alerts_sent.json"
    stale.parent.mkdir(parents=True)
    stale.write_text(json.dumps({"schema_version": 1, "mode": "demo", "entries": []}), encoding="utf-8")
    outcome = seed_into(tmp_path, "--demo-days", "10", "--demo-runs", "5")
    assert outcome.exit_code == EXIT_OK
    assert not stale.exists()
    doc = read(tmp_path / "web" / "telemetry.json")
    assert len(doc["runs"]) == 5
    baselines = read(state_paths(tmp_path / "state").baselines)
    assert max(len(w["series"]) for r in baselines["routes"].values() for w in r.values()) <= 11


def test_seed_refuses_the_live_dir() -> None:
    before = live_tree()
    assert cli(["--seed-demo", "--data-dir", str(DATA_DIR)]).exit_code == EXIT_USAGE
    with pytest.raises(ValueError, match="live"):
        seed_demo(load_settings(), load_catalog(), now=parse_iso(NOW), data_dir=DATA_DIR, web_out=DATA_DIR / "x")
    assert live_tree() == before
