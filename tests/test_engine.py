"""Engine runs (ARCHITECTURE.md §7, §8, §13): multi-day simulation, persistence, dedup, guards, notifier contract."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from skywatch.config import Secrets
from skywatch.engine import EngineResult, catalog_route_keys, process_run
from skywatch.history.statefile import StateModeError
from skywatch.models import IngestResult
from skywatch.paths import DATA_DIR, state_paths
from tests.fixtures.engine.factory import FakeNotifier, make_fare, make_settings, small_catalog

START = datetime(2026, 11, 1, 0, 0, tzinfo=UTC)
SETTINGS = make_settings()
CATALOG = small_catalog()
CONTEXT_KEYS = {"now", "run_day", "mode", "dashboard_url", "health", "coverage", "baseline_maturity_pct", "candidates_total"}


def at(days: float = 0, hours: float = 0) -> datetime:
    return START + timedelta(days=days, hours=hours)


def fares_for(now: datetime, prices: dict[str, int], **kw) -> list:
    return [make_fare(*key.split("-"), price, observed=now, **kw) for key, price in prices.items()]


def run(
    data_dir: Path,
    now: datetime,
    prices: dict[str, int] | None = None,
    *,
    fares: list | None = None,
    notifier=None,
    secrets: Secrets | None = None,
    persist: bool = True,
    send_alerts: bool = True,
    mode: str = "live",
    settings=None,
    telemetry=None,
) -> EngineResult:
    ingest = IngestResult(fares=fares if fares is not None else fares_for(now, prices or {}))
    return process_run(
        settings or SETTINGS, secrets or Secrets(), CATALOG, ingest, data_dir=data_dir, now=now, telemetry=telemetry,
        send_alerts=send_alerts, persist=persist, mode=mode, notifier=notifier,  # type: ignore[arg-type]
    )


def warm_up(data_dir: Path, keys: list[str], days: int = 7, price: int = 1000, notifier=None) -> None:
    for d in range(days):
        run(data_dir, at(d), {k: price for k in keys}, notifier=notifier)


def ledger_entries(data_dir: Path) -> list[dict]:
    path = state_paths(data_dir).alerts_ledger
    return json.loads(path.read_text())["entries"] if path.exists() else []


# --------------------------------------------------------------------------- simulation


def test_multi_day_simulation_verifies_on_day_eight_and_dedups(tmp_path):
    data = tmp_path / "data"
    keys = ["JFK-BCN", "EWR-MAD", "PHL-TYO"]
    notifier = FakeNotifier()
    for d in range(7):
        res = run(data, at(d), {k: 1000 for k in keys}, notifier=notifier)
        assert res.routes["JFK-BCN"].status == "WARMING_UP"
        assert res.routes["JFK-BCN"].sample_days == d  # "WARMING_UP (d/7d)"
        assert res.routes["JFK-BCN"].drop_pct is None
    # Day 8: seven prior days -> VERIFIED; at the median -> TYPICAL, no alert.
    res = run(data, at(7), {k: 1000 for k in keys}, notifier=notifier)
    route = res.routes["JFK-BCN"]
    assert (route.status, route.sample_days, route.drop_pct, route.tier, route.deal_score) == ("VERIFIED", 7, 0.0, "TYPICAL", 50.0)
    assert res.deals == [] and notifier.calls == []

    # Day 9: a 30 % drop on one route fires exactly one alert.
    res = run(data, at(8), {"JFK-BCN": 700, "EWR-MAD": 1000, "PHL-TYO": 1000}, notifier=notifier)
    assert [d.key for d in res.deals] == ["JFK-BCN"]
    assert res.deals[0].tier == "STEAL" and res.deals[0].drop_pct == 30.0
    assert notifier.sent_keys == [["JFK-BCN"]]
    assert res.alerts_sent == 1 and res.alert_channels == {"telegram": "sent", "email": "not_configured"}
    assert [(e["route"], e["price_usd"], e["channels"]) for e in ledger_entries(data)] == [("JFK-BCN", 700, ["telegram"])]

    # Six hours later, same fare: still a candidate, but the ledger suppresses it.
    res = run(data, at(8, 6), {"JFK-BCN": 700}, notifier=notifier)
    assert [d.key for d in res.deals] == ["JFK-BCN"]
    assert len(notifier.calls) == 1 and res.alerts_sent == 0
    assert res.alert_channels == {"telegram": "not_configured", "email": "not_configured"}

    # 5 % cheaper than the last alert re-arms inside the cooldown.
    res = run(data, at(8, 12), {"JFK-BCN": 665}, notifier=notifier)
    assert notifier.sent_keys[-1] == ["JFK-BCN"] and res.alerts_sent == 1
    # 4 % cheaper than 665 does not.
    run(data, at(8, 18), {"JFK-BCN": 640}, notifier=notifier)
    assert len(notifier.calls) == 2

    # 72 h after the last alert the same price alerts again.
    for d in (9, 10):
        run(data, at(d), {k: 1000 for k in keys}, notifier=notifier)
    run(data, at(11, 11), {"JFK-BCN": 640}, notifier=notifier)
    assert len(notifier.calls) == 2  # 71 h after the 12:00 alert: still cooling down
    res = run(data, at(11, 12), {"JFK-BCN": 640}, notifier=notifier)
    assert len(notifier.calls) == 3 and res.alerts_sent == 1
    assert [e["price_usd"] for e in ledger_entries(data)] == [700, 665, 640]


def test_every_catalog_route_is_scored_including_no_data(tmp_path):
    res = run(tmp_path / "data", at(0), {"JFK-BCN": 500, "EWR-FNJ": 900})
    assert list(res.routes) == catalog_route_keys(SETTINGS, CATALOG)
    assert len(res.routes) == 7 * 6
    no_data = res.routes["DCA-TYO"]
    assert no_data.status == "NO_DATA" and no_data.fare is None and no_data.provisional_value_score is None
    assert no_data.baseline is None and no_data.sample_days == 0 and no_data.series == {}
    assert res.routes["EWR-FNJ"].status == "WARMING_UP"  # restricted nations are scored like any other


def test_day_one_warmup_preview(tmp_path):
    prices = {"JFK-BCN": 450, "EWR-BCN": 650, "JFK-TYO": 900, "JFK-PAR": 500}
    res = run(tmp_path / "data", at(0), prices)
    for key in prices:
        r = res.routes[key]
        assert r.status == "WARMING_UP" and r.fresh
        assert 0 <= r.provisional_value_score <= 100 and r.provisional_color.startswith("#")
        assert r.drop_pct is r.deal_score is r.tier is r.color is None
    assert res.routes["JFK-BCN"].provisional_value_score > res.routes["EWR-BCN"].provisional_value_score
    assert res.coverage == {
        "nations_total": 6, "live": 0, "warming_up": 3, "no_data": 3, "gateway_mapped": 1, "cities_total": 7,
        "routes_total": 42, "routes_with_fares": 4, "routes_verified": 0, "routes_warming": 4,
    }
    assert res.baseline_maturity_pct == 0.0
    assert res.routes_updated == 4
    assert res.airport_routes["JFK"] == {"routes_tracked": 7, "routes_with_fares": 3, "routes_verified": 0}
    assert res.airport_routes["DCA"] == {"routes_tracked": 7, "routes_with_fares": 0, "routes_verified": 0}
    assert res.run_day == "2026-11-01"


def test_coverage_and_maturity_once_verified(tmp_path):
    data = tmp_path / "data"
    warm_up(data, ["JFK-BCN", "EWR-NCE"])
    res = run(data, at(7), {"JFK-BCN": 900, "EWR-NCE": 1000, "JFK-TYO": 800})
    assert res.coverage["live"] == 2 and res.coverage["warming_up"] == 1  # ES + MC live, JP warming
    assert (res.coverage["routes_with_fares"], res.coverage["routes_verified"], res.coverage["routes_warming"]) == (3, 2, 1)
    assert res.baseline_maturity_pct == 66.7
    assert res.airport_routes["JFK"] == {"routes_tracked": 7, "routes_with_fares": 2, "routes_verified": 1}


def test_equal_treatment_across_nations(tmp_path):
    data = tmp_path / "data"
    keys = ["JFK-MAD", "JFK-TYO", "JFK-FNJ", "JFK-NCE"]  # Europe, Asia, restricted, gateway microstate
    for d in range(7):
        run(data, at(d), {k: 1000 + 10 * d for k in keys})
    res = run(data, at(7), {k: 780 for k in keys})
    scores = {(r.status, r.drop_pct, r.deal_score, r.tier, r.color, r.sample_days) for r in (res.routes[k] for k in keys)}
    assert len(scores) == 1
    # median of 1000..1060 is 1030: drop (1030 - 780) / 1030 = 24.27 % -> 24.3; score 80.375 -> 80.4
    assert scores.pop()[:4] == ("VERIFIED", 24.3, 80.4, "GREAT_DEAL")


def test_carried_forward_fares_never_add_observations_or_alert(tmp_path):
    data = tmp_path / "data"
    notifier = FakeNotifier()
    warm_up(data, ["JFK-BCN"], notifier=notifier)
    run(data, at(7), {"JFK-BCN": 600}, notifier=notifier)  # 40 % drop: alerts (fresh)
    assert len(notifier.calls) == 1
    res = run(data, at(8), {}, notifier=notifier)  # nothing fresh: the 600 fare carries forward
    route = res.routes["JFK-BCN"]
    assert route.status == "VERIFIED" and route.fare.price_usd == 600 and not route.fresh
    assert "2026-11-09" not in route.series
    assert res.deals == [] and len(notifier.calls) == 1
    assert res.routes_updated == 0
    snap = json.loads(state_paths(data).snapshots.read_text())
    assert snap["routes"]["JFK-BCN"]["strict"]["price_usd"] == 600
    # 72 h after it was observed the carried fare expires.
    res = run(data, at(10), {}, notifier=notifier)
    assert res.routes["JFK-BCN"].status == "NO_DATA"
    assert "JFK-BCN" not in json.loads(state_paths(data).snapshots.read_text())["routes"]


def test_multiple_runs_per_day_keep_the_daily_lowest(tmp_path):
    data = tmp_path / "data"
    for hours, price in ((0, 520), (6, 480), (12, 510), (18, 495)):
        run(data, at(0, hours), {"JFK-BCN": price})
    doc = json.loads(state_paths(data).baselines.read_text())
    assert doc["routes"]["JFK-BCN"]["strict"]["series"] == {"2026-11-01": 480}


def test_flex_primary_never_alerts_by_default(tmp_path):
    data = tmp_path / "data"
    notifier = FakeNotifier()
    for d in range(7):
        run(data, at(d), fares=[make_fare("JFK", "BCN", 1000, observed=at(d), nights=7)], notifier=notifier)
    res = run(data, at(7), fares=[make_fare("JFK", "BCN", 500, observed=at(7), nights=7)], notifier=notifier)
    route = res.routes["JFK-BCN"]
    assert route.window == "flex" and route.status == "VERIFIED" and route.drop_pct == 50.0
    assert res.deals == [] and notifier.calls == []


def test_fares_outside_the_catalog_are_ignored(tmp_path):
    fares = [make_fare("JFK", "ZZZ", 100), make_fare("LGA", "BCN", 100), make_fare("JFK", "BCN", 500)]
    res = run(tmp_path / "data", at(0), fares=fares)
    assert res.routes_updated == 1 and "JFK-ZZZ" not in res.routes


# --------------------------------------------------------------------------- persistence & ledger


def test_state_files_are_deterministic_and_live(tmp_path):
    data = tmp_path / "data"
    run(data, at(0), {"JFK-BCN": 500, "EWR-TYO": 900})
    paths = state_paths(data)
    for path in (paths.baselines, paths.snapshots):
        doc = json.loads(path.read_text())
        assert doc["mode"] == "live" and doc["schema_version"] == 1 and doc["updated_at"] == "2026-11-01T00:00:00Z"
    assert not paths.alerts_ledger.exists()  # nothing sent yet
    before = {p: p.read_text() for p in (paths.baselines, paths.snapshots)}
    run(data, at(0, 6), {})  # nothing new: no churn (carried fares, same day)
    assert {p: p.read_text() for p in before} == before


def test_ledger_is_written_only_after_a_successful_send(tmp_path):
    data = tmp_path / "data"
    warm_up(data, ["JFK-BCN"])
    failing = FakeNotifier({"telegram": "error", "email": "not_configured"})
    res = run(data, at(7), {"JFK-BCN": 600}, notifier=failing)
    assert len(failing.calls) == 1 and res.alerts_sent == 0
    assert not state_paths(data).alerts_ledger.exists()
    # Nothing recorded, so the next run retries the same deal and succeeds.
    ok = FakeNotifier({"telegram": "error", "email": "sent"})
    res = run(data, at(7, 6), {"JFK-BCN": 600}, notifier=ok)
    assert res.alerts_sent == 1
    assert ledger_entries(data)[0]["channels"] == ["email"]


def test_dry_run_writes_nothing(tmp_path):
    data = tmp_path / "data"
    warm_up(data, ["JFK-BCN"])
    snapshot = {p: p.read_text() for p in data.rglob("*.json")}
    notifier = FakeNotifier()
    res = run(data, at(7), {"JFK-BCN": 600}, notifier=notifier, persist=False, send_alerts=False)
    assert res.routes["JFK-BCN"].status == "VERIFIED"  # dry runs still read history
    assert [d.key for d in res.deals] == ["JFK-BCN"]
    assert res.alert_channels == {"telegram": "disabled", "email": "disabled"} and notifier.calls == []
    assert {p: p.read_text() for p in data.rglob("*.json")} == snapshot
    # Even if a caller sends during a non-persisting run, the ledger is never written.
    res = run(data, at(7), {"JFK-BCN": 600}, notifier=notifier, persist=False, send_alerts=True)
    assert res.alerts_sent == 1 and not state_paths(data).alerts_ledger.exists()
    assert {p: p.read_text() for p in data.rglob("*.json")} == snapshot


def test_fresh_data_dir_with_persist_false_creates_no_files(tmp_path):
    run(tmp_path / "data", at(0), {"JFK-BCN": 500}, persist=False)
    assert not (tmp_path / "data").exists()


def test_alerts_disabled_in_settings(tmp_path):
    data = tmp_path / "data"
    warm_up(data, ["JFK-BCN"])
    notifier = FakeNotifier()
    res = run(data, at(7), {"JFK-BCN": 600}, notifier=notifier, settings=make_settings({"alerts": {"enabled": False}}))
    assert res.alert_channels == {"telegram": "disabled", "email": "disabled"} and notifier.calls == []
    assert len(res.deals) == 1 and res.alerts_sent == 0


def test_idle_channel_statuses_reflect_configuration(tmp_path):
    res = run(tmp_path / "a", at(0), {"JFK-BCN": 500})
    assert res.alert_channels == {"telegram": "not_configured", "email": "not_configured"}
    secrets = Secrets(telegram_bot_token="t", telegram_chat_id="c", resend_api_key="k", alert_email_to="me@example.com")
    res = run(tmp_path / "b", at(0), {"JFK-BCN": 500}, secrets=secrets)
    assert res.alert_channels == {"telegram": "skipped", "email": "skipped"}


def test_notifier_failure_is_contained(tmp_path):
    data = tmp_path / "data"
    warm_up(data, ["JFK-BCN"])
    res = run(data, at(7), {"JFK-BCN": 600}, notifier=FakeNotifier(raises=True))
    assert res.alert_channels == {"telegram": "error", "email": "error"} and res.alerts_sent == 0
    assert not state_paths(data).alerts_ledger.exists()


def test_unknown_statuses_are_normalized(tmp_path):
    data = tmp_path / "data"
    warm_up(data, ["JFK-BCN"])
    res = run(data, at(7), {"JFK-BCN": 600}, notifier=FakeNotifier({"telegram": "delivered!"}))
    assert res.alert_channels == {"telegram": "error", "email": "skipped"} and res.alerts_sent == 0


def test_default_notifier_is_built_from_secrets(tmp_path):
    data = tmp_path / "data"
    warm_up(data, ["JFK-BCN"])
    res = run(data, at(7), {"JFK-BCN": 600}, secrets=Secrets())  # no notifier injected, no secrets: no network
    assert res.alert_channels == {"telegram": "not_configured", "email": "not_configured"}
    assert res.alerts_sent == 0 and not state_paths(data).alerts_ledger.exists()


class FakeTelemetry:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0

    def interim(self) -> dict:
        self.calls += 1
        if self.fail:
            raise RuntimeError("telemetry broke")
        return {"status": "HEALTHY", "success_pct": 99.0, "requests": {"total": 10}, "latency_ms": {"n": 10, "avg": 100, "p95": 200}}


def test_notifier_context_shape_and_interim_health(tmp_path):
    data = tmp_path / "data"
    warm_up(data, ["JFK-BCN", "EWR-MAD"])
    notifier, telemetry = FakeNotifier(), FakeTelemetry()
    settings = make_settings({"dashboard": {"url": "https://me.github.io/SkyWatch/"}})
    run(data, at(7), {"JFK-BCN": 600, "EWR-MAD": 700}, notifier=notifier, telemetry=telemetry, settings=settings)
    (deals, context), = notifier.calls
    assert [d.key for d in deals] == ["JFK-BCN", "EWR-MAD"]  # drop desc
    assert set(context) == CONTEXT_KEYS
    assert context["now"] == at(7) and context["run_day"] == "2026-11-08" and context["mode"] == "live"
    assert context["dashboard_url"] == "https://me.github.io/SkyWatch/"
    assert context["health"]["status"] == "HEALTHY" and telemetry.calls == 1
    assert context["coverage"]["routes_verified"] == 2 and context["baseline_maturity_pct"] == 100.0
    assert context["candidates_total"] == 2


def test_broken_telemetry_does_not_block_alerts(tmp_path):
    data = tmp_path / "data"
    warm_up(data, ["JFK-BCN"])
    notifier = FakeNotifier()
    res = run(data, at(7), {"JFK-BCN": 600}, notifier=notifier, telemetry=FakeTelemetry(fail=True))
    assert notifier.calls[0][1]["health"] is None and res.alerts_sent == 1


# --------------------------------------------------------------------------- mode guards


def test_live_run_refuses_mock_state(tmp_path):
    data = tmp_path / "data"
    run(data, at(0), {"JFK-BCN": 500}, mode="mock")
    with pytest.raises(StateModeError):
        run(data, at(1), {"JFK-BCN": 500}, mode="live")


def test_mock_run_refuses_the_live_data_dir():
    before = sorted(p.name for p in DATA_DIR.rglob("*") if p.is_file())
    with pytest.raises(StateModeError):
        run(DATA_DIR, at(0), {"JFK-BCN": 500}, mode="mock")
    with pytest.raises(StateModeError):
        run(DATA_DIR, at(0), {"JFK-BCN": 500}, mode="demo", persist=False)
    assert sorted(p.name for p in DATA_DIR.rglob("*") if p.is_file()) == before


def test_mock_mode_accumulates_in_its_own_dir(tmp_path):
    data = tmp_path / "demo" / "mock"
    for d in range(8):
        res = run(data, at(d), {"JFK-BCN": 1000}, mode="mock")
    assert res.routes["JFK-BCN"].status == "VERIFIED"
    assert json.loads(state_paths(data).baselines.read_text())["mode"] == "mock"
