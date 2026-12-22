"""Graceful degradation (ARCHITECTURE.md §2, §5.6, §5.7, §11, §15).

A run whose searches are off, blocked or failing, or that has no alert secrets, exits 0 and writes valid state and
pages with the stored prices. An internal error exits 1 after the run is recorded as an ERROR run and the pages are
exported from the stored state, each step guarded. Every run writes under tmp_path with an explicit env, in
simulated time, and the in-process fake source answers, or the test in its place.
"""

from __future__ import annotations

import json
import shutil
import time
from collections.abc import Callable
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from jsonschema import Draft202012Validator

import skywatch.ingest.pipeline as pipeline_mod
from skywatch import run as run_mod
from skywatch.catalog import load_catalog
from skywatch.demo.mock_api import VirtualClock, mock_transport
from skywatch.history.baselines import BaselineStore, save_baselines
from skywatch.models import BundleMode
from skywatch.paths import SCHEMAS_DIR, state_paths, web_paths
from skywatch.run import EXIT_ERROR, EXIT_OK, EXIT_USAGE, RunOutcome, cli, evaluate_gate, format_summary
from skywatch.telemetry import TelemetryRecorder
from skywatch.timeutil import parse_iso
from tests.fixtures.core import TEST_SETTINGS_PATH, make_ctx, make_settings, make_trip
from tests.fixtures.engine.factory import FakeNotifier

NOW = "2026-12-22T07:17:42Z"
LATER = "2026-12-22T13:17:20Z"
HOUR_AFTER_LATER = "2026-12-22T14:17:08Z"
HOSTED = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}  # opens the live guard
# 60 searches are enough here: in the first run four for each of the 15 long weekends.
SETTINGS = TEST_SETTINGS_PATH.read_text(encoding="utf-8").replace("requests_per_run: 250", "requests_per_run: 60")
CATALOG = load_catalog()
AIRPORTS = {city.code: ",".join(city.airports) for city in CATALOG.cities()}  # as a search names them
VALIDATORS = {
    name: Draft202012Validator(json.loads((SCHEMAS_DIR / f"{name}.schema.json").read_text(encoding="utf-8")))
    for name in ("summary", "nation", "telemetry")
}

type Change = Callable[[int], httpx.Response | None]  # the answer to request number 1, 2, ..., None for the usual one


def run(
    root: Path,
    now: str,
    *argv: str,
    settings: str = SETTINGS,
    env: dict[str, str] | None = None,
    change: Change | None = None,
    sent: list[str] | None = None,
    **hooks: Any,
) -> RunOutcome:
    """One run of the CLI on a hosted runner, with its state in root/data and its pages in root/web.

    The fake source answers with offers that fit, but for the requests that `change` answers or fails. `sent` gets
    the arrival airports of every request, "" for the two that open the session.
    """
    clock = VirtualClock()
    source = mock_transport(CATALOG, make_settings(), now=parse_iso(now), profile="generous", clock=clock)
    requests = [] if sent is None else sent

    def answer(request: httpx.Request) -> Any:
        requests.append(json.loads(request.content).get("params", {}).get("arguments", {}).get("flyTo", ""))
        changed = None if change is None else change(len(requests))
        return source.handler(request) if changed is None else changed

    if "--mock-api" not in argv:  # which brings its own fake source
        hooks |= {"transport": httpx.MockTransport(answer), "sleep": clock.sleep, "clock": clock}
    (root / "settings.yaml").write_text(settings, encoding="utf-8")
    paths = ["--settings", str(root / "settings.yaml"), "--data-dir", str(root / "data")]
    if "--dry-run" not in argv:
        paths += ["--web-data-dir", str(root / "web")]
    return cli([*argv, *paths, "--now", now], env=HOSTED if env is None else env, **hooks)


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def files(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def stored(root: Path) -> dict[str, Any]:
    trips: dict[str, Any] = read(state_paths(root / "data").offers)["trips"]
    return trips


def prices(trips: dict[str, Any]) -> dict[str, int]:
    """The cheapest stored offer of every trip that has one."""
    return {key: min(offer["usd"] for offer in record["offers"]) for key, record in trips.items() if record["offers"]}


@cache  # most runs leave most pages as they were
def is_valid(name: str, text: str) -> bool:
    return bool(VALIDATORS[name].is_valid(json.loads(text)))


def telemetry_of(root: Path) -> dict[str, Any]:
    path = state_paths(root / "data").telemetry
    assert is_valid("telemetry", path.read_text(encoding="utf-8"))
    doc: dict[str, Any] = read(path)
    return doc


def shown(root: Path, *, generated_at: str) -> dict[str, int]:
    """The prices on the pages under root/web, after a check that every bundle is there and matches its schema."""
    web = web_paths(root / "web")
    nations = list(web.nations_dir.iterdir())
    assert len(nations) == len(CATALOG.nations)
    for name, path in (("summary", web.summary), ("telemetry", web.telemetry), *(("nation", p) for p in nations)):
        assert is_valid(name, path.read_text(encoding="utf-8")), path
    assert read(web.summary)["generated_at"] == generated_at
    trips = [trip for path in nations for city in read(path)["cities"] for trip in city["trips"]]
    return {trip["key"]: trip["fare"]["price_usd"] for trip in trips if trip["fare"] is not None}


def due_an_hour_later(doc: dict[str, Any]) -> bool:
    return evaluate_gate(doc, now=parse_iso(HOUR_AFTER_LATER), cadence_hours=6, tolerance_minutes=30).due


def raising(exc: Exception) -> Callable[..., Any]:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise exc

    return fail


@pytest.fixture(scope="module")
def first_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The files of a live run at NOW from an empty state."""
    root = tmp_path_factory.mktemp("first_run")
    assert run(root, NOW).exit_code == EXIT_OK
    assert shown(root, generated_at=NOW) == prices(stored(root)) != {}
    return root


@pytest.fixture
def site(first_run: Path, tmp_path: Path) -> Path:
    """A copy of the files of the first run, for the run after it."""
    shutil.copytree(first_run, tmp_path, dirs_exist_ok=True)
    return tmp_path


# ---- runs that degrade and still exit 0 --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "enabled", "note"),
    [
        ({}, "true", "live searches are off outside CI (set SKYWATCH_ALLOW_LIVE=1 to override)"),
        (HOSTED, "false", "kiwi is disabled in settings"),
    ],
    ids=["closed live guard", "disabled in the settings"],
)
def test_a_run_that_may_not_search_sends_nothing_and_writes_everything(
    site: Path, env: dict[str, str], enabled: str, note: str
) -> None:
    assert "kiwi:\n  enabled: true\n" in SETTINGS
    settings = SETTINGS.replace("kiwi:\n  enabled: true\n", f"kiwi:\n  enabled: {enabled}\n")
    before, sent = stored(site), []

    outcome = run(site, LATER, settings=settings, env=env, sent=sent)

    doc = telemetry_of(site)
    assert outcome.exit_code == EXIT_OK, outcome.error
    assert sent == [] and doc["current"]["requests"]["total"] == 0
    assert doc["current"]["by_provider"]["kiwi"]["status"] == "disabled"
    assert doc["health"] == {"status": "HEALTHY", "reasons": []}
    assert doc["current"]["notes"] == [note]
    assert stored(site) == before
    assert shown(site, generated_at=LATER) == prices(before)
    assert not due_an_hour_later(doc)


def always(status: int, text: str) -> Change:
    return lambda number: httpx.Response(status, text=text)


STREAK = "5 failed requests in a row; last: "


@pytest.mark.parametrize(
    ("change", "status", "stop_reason", "requests", "last_error"),
    [
        (always(403, "no"), "blocked", "http_block", 1, "HTTP 403 from the source after 1 request"),
        (always(429, "slow down"), "blocked", "http_block", 1, "HTTP 429 from the source after 1 request"),
        (always(200, " <!DOCTYPE html>"), "blocked", "bot_check", 1, "bot-check page after 1 request"),
        (always(502, "Bad Gateway"), "error", "error_streak", 5, f"{STREAK}HTTP 502"),
        (always(200, "{}"), "error", "error_streak", 5, STREAK),
        (raising(httpx.ReadTimeout("late")), "error", "error_streak", 5, STREAK),
    ],
    ids=["403", "429", "bot check", "bad gateway", "broken answers", "timeouts"],
)
def test_a_source_that_never_answers_leaves_the_stored_prices_on_the_pages(
    site: Path, change: Change, status: str, stop_reason: str, requests: int, last_error: str
) -> None:
    before, sent = stored(site), []
    answered_at = telemetry_of(site)["generated_at"]

    outcome = run(site, LATER, change=change, sent=sent)

    doc = telemetry_of(site)
    provider = doc["providers"]["kiwi"]
    assert outcome.exit_code == EXIT_OK, outcome.error
    assert (provider["status"], doc["lookups"]["stop_reason"]) == (status, stop_reason)
    assert len(sent) == provider["requests"]["total"] == requests
    assert provider["last_error"].startswith(last_error)
    assert provider["last_ok_at"] == answered_at
    blocked = f"kiwi blocked the run: {stop_reason} after 1 request"
    reason = blocked if status == "blocked" else f"kiwi failed: {provider['last_error']}"
    assert doc["health"] == {"status": "DEGRADED", "reasons": [reason]}
    assert stored(site) == before
    assert shown(site, generated_at=LATER) == prices(before)
    # A blocked run waits for its next turn; a run without an answer is tried again at the next trigger.
    assert due_an_hour_later(doc) is (status == "error")


def from_the_40th_request(change: Change) -> Change:
    return lambda number: change(number) if number >= 40 else None


@pytest.mark.parametrize(
    ("change", "status", "reason", "requests"),
    [
        (always(403, "no"), "blocked", "kiwi blocked the run: http_block after 40 requests", 40),
        (always(502, "Bad Gateway"), "ok", f"kiwi failed: {STREAK}HTTP 502", 44),
        (raising(RuntimeError("boom")), "ok", "kiwi failed: provider failed: RuntimeError: boom", 40),
    ],
    ids=["403", "bad gateway", "crash"],
)
def test_a_run_cut_short_keeps_its_answers_and_the_next_run_begins_with_the_trip_it_did_not_finish(
    site: Path, change: Change, status: str, reason: str, requests: int
) -> None:
    before, sent, sent_next = stored(site), [], []

    outcome = run(site, LATER, change=from_the_40th_request(change), sent=sent)

    doc, after = telemetry_of(site), stored(site)
    assert outcome.exit_code == EXIT_OK, outcome.error
    assert doc["current"]["by_provider"]["kiwi"]["status"] == status
    assert doc["health"] == {"status": "DEGRADED", "reasons": [reason]}
    assert len(sent) == requests
    # Every trip of this run is one of the spring break, so the airports tell the trips apart.
    broken, cut_off = set(sent[39:]), sent[-1]
    answered = [key for key, record in after.items() if record["checked"] == LATER]
    failed = [key for key, record in after.items() if record["tried"] == LATER != record["checked"]]
    assert {AIRPORTS[key.split(":")[0]] for key in answered} == set(sent[2:]) - broken != set()
    assert {AIRPORTS[key.split(":")[0]] for key in failed} == broken - {cut_off}
    assert after == {**before, **{key: after[key] for key in (*answered, *failed)}}
    assert shown(site, generated_at=LATER) == prices(after)
    assert not due_an_hour_later(doc)

    assert run(site, "2026-12-22T19:17:05Z", sent=sent_next).exit_code == EXIT_OK
    assert sent_next[:3] == ["", "", cut_off]


def test_a_crash_before_the_first_answer_is_a_failed_run(site: Path) -> None:
    before = stored(site)

    outcome = run(site, LATER, change=raising(RuntimeError("boom")))

    doc = telemetry_of(site)
    assert outcome.exit_code == EXIT_OK, outcome.error
    assert doc["current"]["by_provider"]["kiwi"]["status"] == "error"
    assert doc["health"] == {"status": "DEGRADED", "reasons": ["kiwi failed: provider failed: RuntimeError: boom"]}
    assert shown(site, generated_at=LATER) == prices(before)
    assert due_an_hour_later(doc)


def test_a_transport_without_a_clock_runs_in_simulated_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    waited = raising(AssertionError("the run waited in real time"))
    monkeypatch.setattr(run_mod, "time", SimpleNamespace(sleep=waited, monotonic=time.monotonic))
    argv = ["--data-dir", str(tmp_path / "data"), "--web-data-dir", str(tmp_path / "web"), "--now", NOW]

    outcome = cli(argv, env=HOSTED, transport=httpx.MockTransport(lambda request: httpx.Response(502)))

    assert outcome.exit_code == EXIT_OK, outcome.error
    assert telemetry_of(tmp_path)["current"]["duration_s"] == 12.0  # the four pauses between five requests


@pytest.mark.parametrize("argv", [(), ("--dry-run",)], ids=["live", "dry run"])
def test_damaged_state_ends_the_run_with_exit_2_and_stays_as_it_is(site: Path, argv: tuple[str, ...]) -> None:
    offers = state_paths(site / "data").offers
    offers.write_bytes(offers.read_bytes()[:-200])
    before, sent = files(site), []

    outcome = run(site, LATER, *argv, sent=sent)

    assert outcome.exit_code == EXIT_USAGE
    assert outcome.error is not None and "--reset-history" in outcome.error
    assert (sent, files(site)) == ([], before)


# ---- alerts ------------------------------------------------------------------------------------------------


MOCK = ("--mock-api", "--mock-profile", "generous")


def with_a_deal(root: Path, first_run: Path, mode: BundleMode = "live") -> str:
    """Store three earlier days on which a trip cost twice as much as in the first run, and one that the next save
    drops because it lies before the window of 180 days. Returns the key of the trip."""
    key, price = next(iter(prices(stored(first_run)).items()))
    trip = make_trip(key, catalog=CATALOG, ctx=make_ctx(parse_iso(NOW).date()))
    history = BaselineStore()
    for day in ("2026-05-01", "2026-12-01", "2026-12-08", "2026-12-15"):
        history.observe(trip, day, 2 * price)
    save_baselines(state_paths(root / "data").baselines, history, mode=mode, now=parse_iso(NOW))
    return key


@pytest.mark.parametrize(
    ("argv", "statuses", "channels", "alerts", "reason"),
    [
        ([], None, ("not_configured", "not_configured"), 0, "on"),
        ([], ("sent", "error"), ("sent", "error"), 1, "on"),
        ([], ("error", "error"), ("error", "error"), 0, "on"),
        (["--no-alerts"], ("sent", "sent"), ("disabled", "disabled"), 0, "--no-alerts"),
        (["--dry-run"], ("sent", "sent"), ("disabled", "disabled"), 0, "a dry run sends no alert"),
        ([*MOCK], None, ("disabled", "disabled"), 0, "a mock run sends no real alert"),
        ([*MOCK], ("sent", "sent"), ("sent", "sent"), 1, "on"),
    ],
    ids=["no secrets", "one fails", "both fail", "--no-alerts", "dry run", "mock", "mock with a notifier"],
)
def test_a_deal_with_or_without_alerts_leaves_the_run_healthy(
    first_run: Path,
    tmp_path: Path,
    argv: list[str],
    statuses: tuple[Any, Any] | None,
    channels: tuple[str, str],
    alerts: int,
    reason: str,
) -> None:
    key = with_a_deal(tmp_path, first_run, "mock" if "--mock-api" in argv else "live")
    notifier = None if statuses is None else FakeNotifier(dict(zip(("telegram", "email"), statuses)))

    outcome = run(tmp_path, NOW, *argv, notifier=notifier)

    doc = outcome.telemetry
    assert doc is not None and outcome.exit_code == EXIT_OK, outcome.error
    assert (doc["current"]["deals_found"], doc["current"]["alerts_sent"]) == (1, alerts)
    assert doc["health"]["status"] == "HEALTHY"
    assert outcome.alerts_reason == reason
    sent = "1 alert" if alerts else "0 alerts"
    line = f"  deals: 1 candidate, {sent} (telegram {channels[0]}, email {channels[1]})"
    assert line in format_summary(outcome).splitlines()
    if notifier is not None:
        assert notifier.sent_keys == ([[key]] if reason == "on" else [])


def test_a_run_whose_engine_fails_sends_no_alert_and_adds_no_history(
    first_run: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_a_deal(tmp_path, first_run)
    history = files(tmp_path)["data/history/trip_baselines.json"]
    notifier = FakeNotifier({"telegram": "sent", "email": "sent"})
    fail_once(monkeypatch, run_mod, "process_run", KeyError("REK"))

    outcome = run(tmp_path, LATER, notifier=notifier)

    assert outcome.exit_code == EXIT_ERROR
    assert "  deals: 0 candidates, 0 alerts (telegram disabled, email disabled)" in format_summary(outcome).splitlines()
    assert notifier.sent_keys == []
    assert files(tmp_path)["data/history/trip_baselines.json"] == history
    assert set(telemetry_of(tmp_path)["current"]["stages"]) == {"lookups"}


# ---- internal errors: exit 1, recorded as an ERROR run -----------------------------------------------------


def fail_once(monkeypatch: pytest.MonkeyPatch, module: Any, name: str, exc: Exception) -> None:
    """The next call of this function raises `exc`; later calls go through."""
    real, pending = getattr(module, name), [exc]

    def first_fails(*args: Any, **kwargs: Any) -> Any:
        if pending:
            raise pending.pop()
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, first_fails)


@pytest.mark.parametrize(
    ("module", "name", "exc", "status", "in_ingestion"),
    [
        (run_mod, "run_ingestion", RuntimeError("no client"), "error", True),
        (pipeline_mod, "save_offers", OSError("No space left on device"), "ok", True),
        (run_mod, "process_run", KeyError("REK"), "ok", False),
        (run_mod, "export_bundles", PermissionError("web/public/data is read-only"), "ok", False),
    ],
    ids=["before the searches", "while saving the offers", "in the engine", "in the export"],
)
def test_an_internal_error_is_recorded_and_the_pages_show_the_stored_prices(
    site: Path, monkeypatch: pytest.MonkeyPatch, module: Any, name: str, exc: Exception, status: str, in_ingestion: bool
) -> None:
    fail_once(monkeypatch, module, name, exc)
    error = f"{type(exc).__name__}: {exc}"
    source_error = f"internal error: {error}" if in_ingestion else None

    outcome = run(site, LATER)

    doc, after = telemetry_of(site), stored(site)
    provider = doc["providers"]["kiwi"]
    reasons = [f"internal error: {error}", *([f"kiwi failed: internal error: {error}"] if status == "error" else [])]
    assert (outcome.exit_code, outcome.error) == (EXIT_ERROR, error)
    assert doc["health"] == {"status": "ERROR", "reasons": reasons}
    assert [record["run_id"] for record in doc["runs"]] == [NOW, LATER]
    assert (provider["status"], provider["last_error"]) == (status, source_error)
    assert doc["lookups"]["stop_reason"] == (None if status == "error" else "request_budget")
    # A run that asked the source counts for the gate, also when it failed after that.
    assert due_an_hour_later(doc) is (status == "error")
    assert any(record["tried"] == LATER for record in after.values()) is not in_ingestion
    assert shown(site, generated_at=LATER) == prices(after)
    assert read(web_paths(site / "web").telemetry)["health"] == doc["health"]
    assert format_summary(outcome).splitlines()[-1] == f"  error: {error}"


@pytest.mark.parametrize(
    ("broken", "recorded", "exported"),
    [
        ([(run_mod, "load_validated_catalog")], True, False),
        ([(run_mod, "process_run")], True, False),
        ([(run_mod, "export_bundles")], True, False),
        ([(run_mod, "save_telemetry")], False, True),
        ([(run_mod, "TelemetryRecorder")], False, False),
        ([(TelemetryRecorder, "finalize")], False, False),
        ([(run_mod, "process_run"), (TelemetryRecorder, "mark_failed")], False, False),
    ],
    ids=["catalog", "engine", "export", "telemetry file", "recorder", "finalize", "engine and mark_failed"],
)
def test_what_is_left_of_a_run_when_a_step_fails_every_time(
    site: Path, monkeypatch: pytest.MonkeyPatch, broken: list[tuple[Any, str]], recorded: bool, exported: bool
) -> None:
    before = files(site)
    for owner, name in broken:
        monkeypatch.setattr(owner, name, raising(RuntimeError("broken")))

    outcome = run(site, LATER)

    assert (outcome.exit_code, outcome.error) == (EXIT_ERROR, "RuntimeError: broken")
    if recorded:
        doc = telemetry_of(site)
        assert (doc["current"]["run_id"], doc["health"]["status"]) == (LATER, "ERROR")
    else:
        assert files(site)["data/telemetry.json"] == before["data/telemetry.json"]
    if exported:
        assert shown(site, generated_at=LATER) == prices(stored(site))
        assert read(web_paths(site / "web").telemetry)["health"]["status"] == "ERROR"
    else:
        assert outcome.export is None
        assert files(site / "web") == {name[4:]: data for name, data in before.items() if name.startswith("web/")}


@pytest.mark.parametrize("fails", [False, True], ids=["finishes", "fails"])
def test_a_dry_run_searches_and_writes_nothing(site: Path, monkeypatch: pytest.MonkeyPatch, fails: bool) -> None:
    before, sent = files(site), []
    if fails:
        monkeypatch.setattr(run_mod, "process_run", raising(KeyError("REK")))

    outcome = run(site, LATER, "--dry-run", sent=sent)

    assert outcome.exit_code == (EXIT_ERROR if fails else EXIT_OK)
    assert len(sent) > 50
    assert files(site) == before
    lines = format_summary(outcome).splitlines()
    assert lines[0] == f"SkyWatch dry_run run {LATER}: health {'ERROR' if fails else 'HEALTHY'}"
    parts = ["  kiwi", "  searches", *(["  error"] if fails else ["  trips", "  deals"])]
    assert [line.split(":")[0] for line in lines[1:]] == parts
