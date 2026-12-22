"""The SkyWatch command line, ``python -m skywatch.run`` (ARCHITECTURE.md §2, §11).

The modes are mutually exclusive:

* live (no mode flag): asks the real source for fares when the live guard is open (§5.7), writes the state
  under ``data/`` and the bundles under ``web/public/data/``, and sends alerts when their secrets are set.
* ``--dry-run``: the same searches and scoring against the live state; writes no file and sends no alert.
* ``--mock-api``: the live code path against the in-process fake source in simulated time; state under
  ``data/demo/mock/``, bundles of mode ``mock``, no alert.
* ``--seed-demo``: replays simulated runs into ``data/demo/seed/`` and exports bundles of mode ``demo``.
* ``--reset-history``: deletes the state files of ``data/``, or with ``--demo`` every state file under
  ``data/demo/``; it needs ``--yes``.

With ``--if-due`` a live run or a dry run first asks the cadence gate (§11.1). Both append ``ran=true`` or
``ran=false`` to the file named by ``GITHUB_OUTPUT``. Exit codes: 0 when the run finished, also after a graceful
degradation and when the gate found the run not due; 1 after an internal error, when the run is still recorded as
an ``ERROR`` run and bundles are exported from the stored state where possible; 2 for a usage error or a guard
refusal, when nothing under the data and web directories is written.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from .catalog import Catalog, load_catalog
from .config import Secrets, Settings, load_settings
from .engine import CHANNELS, EngineResult, Notifier, process_run
from .export import export_bundles
from .history.baselines import load_baselines
from .history.offers import load_offers
from .history.statefile import StateFileError, load_state_doc
from .ingest.kiwi import PROVIDER_NAME
from .ingest.pipeline import run_ingestion
from .models import BundleMode, IngestResult, RunMode
from .paths import DATA_DIR, DEMO_DATA_DIR, WEB_DATA_DIR, is_live_data_dir, state_paths
from .telemetry import TelemetryRecorder, bundle_mode_for, last_counting_start, load_telemetry, save_telemetry
from .timeutil import due_from, ensure_utc, iso_utc, parse_iso, utcnow
from .words import plural

if TYPE_CHECKING:
    import httpx

log = logging.getLogger("skywatch.run")

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2

SEED_DIR: Path = DEMO_DATA_DIR / "seed"
MOCK_DIR: Path = DEMO_DATA_DIR / "mock"

DEFAULT_DEMO_DAYS = 45
MAX_DEMO_DAYS = 120
DEFAULT_DEMO_RUNS_PER_DAY = 3
MAX_DEMO_RUNS_PER_DAY = 6

_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
_MODES = ("live", "dry_run", "mock", "demo", "reset")
_MODE_NAMES = {
    "live": "a live run",
    "dry_run": "--dry-run",
    "mock": "--mock-api",
    "demo": "--seed-demo",
    "reset": "--reset-history",
}
_DEFAULT_DATA_DIRS = {"live": DATA_DIR, "dry_run": DATA_DIR, "mock": MOCK_DIR, "demo": SEED_DIR, "reset": DATA_DIR}
# (namespace attribute, flag, the modes it applies to): the flags table of §11. --data-dir, --settings and
# --log-level apply to every mode.
_FLAG_MODES: tuple[tuple[str, str, frozenset[str]], ...] = (
    ("if_due", "--if-due", frozenset({"live", "dry_run"})),
    ("no_alerts", "--no-alerts", frozenset({"live", "dry_run"})),
    ("web_data_dir", "--web-data-dir", frozenset({"live", "mock", "demo"})),
    ("now", "--now", frozenset({"live", "dry_run", "mock", "demo"})),
    ("seed", "--seed", frozenset({"mock", "demo"})),
    ("mock_profile", "--mock-profile", frozenset({"mock"})),
    ("demo_days", "--demo-days", frozenset({"demo"})),
    ("demo_runs_per_day", "--demo-runs-per-day", frozenset({"demo"})),
    ("demo", "--demo", frozenset({"reset"})),
    ("yes", "--yes", frozenset({"reset"})),
)


class UsageError(Exception):
    """A flag outside its modes, a bad value or a guard refusal: exit code 2, nothing written."""


@dataclass(frozen=True)
class RunOptions:
    """The options of one invocation after resolve_options applied the defaults of its mode."""

    mode: Literal["live", "dry_run", "mock", "demo", "reset"]
    data_dir: Path
    web_out: Path
    now: datetime | None = None
    settings_path: Path | None = None
    send_alerts: bool = True
    if_due: bool = False
    seed: int | None = None
    mock_profile: str = "mixed"
    demo_days: int = DEFAULT_DEMO_DAYS
    demo_runs_per_day: int = DEFAULT_DEMO_RUNS_PER_DAY
    reset_demo: bool = False
    yes: bool = False
    log_level: str = "INFO"


@dataclass(frozen=True, slots=True)
class GateDecision:
    """The answer of the cadence gate (§11.1)."""

    due: bool
    now: datetime
    last_counting_start: datetime | None
    due_from: datetime | None

    @property
    def line(self) -> str:
        """The line the CLI prints for the gate (§11.1)."""
        if self.last_counting_start is None or self.due_from is None:
            return "SkyWatch gate: due; no live run that counts"
        started, due_from = iso_utc(self.last_counting_start), iso_utc(self.due_from)
        newest = f"newest run that counts started {started}, due from {due_from}"
        if self.due:
            return f"SkyWatch gate: due; {newest}"
        return f"SkyWatch gate: not due; {newest} (now {iso_utc(self.now)})"


@dataclass
class RunOutcome:
    """What one invocation did; main() prints its summary and exits with its exit code."""

    exit_code: int
    mode: str  # a mode of RunOptions, or "usage" when the flags were refused
    options: RunOptions | None = None
    gate: GateDecision | None = None
    started_at: datetime | None = None
    ingest: IngestResult | None = None
    engine: EngineResult | None = None  # after an internal error: the trips derived from the stored state
    telemetry: dict[str, Any] | None = None
    export: dict[str, int] | None = None
    seed: dict[str, Any] | None = None
    deleted: list[Path] = field(default_factory=list)
    alerts_reason: str | None = None  # "on", or why the run sends no alert
    error: str | None = None


# ---- flags -------------------------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    """The flags of §11; resolve_options checks that each flag fits the chosen mode."""
    parser = argparse.ArgumentParser(
        prog="python -m skywatch.run",
        description="SkyWatch flight-deal monitor: searches fares, scores every trip and writes the dashboard data.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        # A shortened flag is a usage error: --demo-runs must not pass for --demo-runs-per-day.
        allow_abbrev=False,
        epilog=(
            "examples:\n"
            "  python -m skywatch.run --seed-demo                   demo data for the dashboard, offline\n"
            "  python -m skywatch.run --mock-api                    the live code path against the fake source\n"
            "  python -m skywatch.run --if-due                      a scheduled live run, as CI starts it\n"
            "  python -m skywatch.run --reset-history --demo --yes  delete the demo and mock state\n"
        ),
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--dry-run", action="store_true", help="search and score against the live state; write no file, send no alert"
    )
    modes.add_argument(
        "--mock-api",
        action="store_true",
        help="run the live code path against the in-process fake source; state in data/demo/mock/",
    )
    modes.add_argument(
        "--seed-demo", action="store_true", help="replay simulated runs into data/demo/seed/ and export demo bundles"
    )
    modes.add_argument(
        "--reset-history",
        action="store_true",
        help="delete the state files of data/ (with --demo: every state file under data/demo/); needs --yes",
    )
    parser.add_argument(
        "--if-due", action="store_true", help="live and --dry-run: ask the cadence gate first and stop when not due"
    )
    parser.add_argument(
        "--no-alerts", action="store_true", help="live and --dry-run: send no alert; deals are still counted"
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        metavar="DIR",
        help="state root (default: data/, data/demo/mock/ or data/demo/seed/; data/demo/ for --reset-history --demo)",
    )
    parser.add_argument("--web-data-dir", type=Path, metavar="DIR", help="bundle directory (default: web/public/data/)")
    parser.add_argument("--now", metavar="ISO", help="run start as ISO-8601 UTC time (default: the current time)")
    parser.add_argument("--settings", type=Path, metavar="PATH", help="settings file (default: config/settings.yaml)")
    parser.add_argument(
        "--seed",
        type=int,
        metavar="N",
        help="seed of the fake source (--mock-api, default 7) or of the replay (--seed-demo, default 1337)",
    )
    parser.add_argument(
        "--mock-profile",
        metavar="NAME",
        help="--mock-api: behaviour of the fake source: mixed (default), generous or closed",
    )
    parser.add_argument(
        "--demo-days",
        type=int,
        metavar="N",
        help=f"--seed-demo: days of replayed history, 1 to {MAX_DEMO_DAYS} (default {DEFAULT_DEMO_DAYS})",
    )
    parser.add_argument(
        "--demo-runs-per-day",
        type=int,
        metavar="N",
        help=f"--seed-demo: replayed runs per day, 1 to {MAX_DEMO_RUNS_PER_DAY} (default {DEFAULT_DEMO_RUNS_PER_DAY})",
    )
    parser.add_argument("--demo", action="store_true", help="--reset-history: target data/demo/ instead of data/")
    parser.add_argument("--yes", action="store_true", help="--reset-history: confirm the deletion")
    parser.add_argument(
        "--log-level", default="INFO", type=str.upper, choices=_LOG_LEVELS, help="log level on stderr (default INFO)"
    )
    return parser


def _mode_of(ns: argparse.Namespace) -> Literal["live", "dry_run", "mock", "demo", "reset"]:
    if ns.dry_run:
        return "dry_run"
    if ns.mock_api:
        return "mock"
    if ns.seed_demo:
        return "demo"
    if ns.reset_history:
        return "reset"
    return "live"


def _listing(names: Sequence[str], word: str = "and") -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} {word} {names[-1]}"


def resolve_options(ns: argparse.Namespace) -> RunOptions:
    """The options of one invocation with the defaults of its mode; raises UsageError (§11 flags and guards)."""
    mode = _mode_of(ns)
    for attr, flag, modes in _FLAG_MODES:
        value = getattr(ns, attr)
        if value is not None and value is not False and mode not in modes:
            allowed = _listing([_MODE_NAMES[m] for m in _MODES if m in modes])
            raise UsageError(f"{flag} does not apply to {_MODE_NAMES[mode]}; it applies to {allowed}")

    now: datetime | None = None
    if ns.now is not None:
        try:
            now = parse_iso(ns.now).replace(microsecond=0)
        except ValueError as exc:
            raise UsageError(f"--now: {ns.now!r} is not an ISO-8601 time") from exc
    demo_days = DEFAULT_DEMO_DAYS if ns.demo_days is None else ns.demo_days
    if not 1 <= demo_days <= MAX_DEMO_DAYS:
        raise UsageError(f"--demo-days takes 1 to {MAX_DEMO_DAYS}, not {demo_days}")
    runs_per_day = DEFAULT_DEMO_RUNS_PER_DAY if ns.demo_runs_per_day is None else ns.demo_runs_per_day
    if not 1 <= runs_per_day <= MAX_DEMO_RUNS_PER_DAY:
        raise UsageError(f"--demo-runs-per-day takes 1 to {MAX_DEMO_RUNS_PER_DAY}, not {runs_per_day}")
    mock_profile = "mixed" if ns.mock_profile is None else ns.mock_profile
    if mode == "mock":
        from .demo.mock_api import MOCK_PROFILES

        if mock_profile not in MOCK_PROFILES:
            raise UsageError(f"--mock-profile takes {_listing(MOCK_PROFILES, 'or')}, not {mock_profile!r}")
    if ns.settings is not None and not ns.settings.is_file():
        raise UsageError(f"--settings: there is no file {ns.settings}")

    if ns.data_dir is not None:
        data_dir = ns.data_dir
    else:
        data_dir = DEMO_DATA_DIR if mode == "reset" and ns.demo else _DEFAULT_DATA_DIRS[mode]
    if (mode in ("mock", "demo") or (mode == "reset" and ns.demo)) and is_live_data_dir(data_dir):
        flag = "--reset-history --demo" if mode == "reset" else _MODE_NAMES[mode]
        raise UsageError(
            f"{flag} refuses the state root {data_dir}: it lies in the live data dir {DATA_DIR}, which CI commits; "
            f"use a directory under {DEMO_DATA_DIR} or outside {DATA_DIR}"
        )

    return RunOptions(
        mode=mode,
        data_dir=data_dir,
        web_out=WEB_DATA_DIR if ns.web_data_dir is None else ns.web_data_dir,
        now=now,
        settings_path=ns.settings,
        send_alerts=not ns.no_alerts,
        if_due=ns.if_due,
        seed=ns.seed,
        mock_profile=mock_profile,
        demo_days=demo_days,
        demo_runs_per_day=runs_per_day,
        reset_demo=ns.demo,
        yes=ns.yes,
        log_level=ns.log_level,
    )


# ---- the gate, GITHUB_OUTPUT and the state check --------------------------------------------------------------


def evaluate_gate(
    doc: Mapping[str, Any] | None, *, now: datetime, cadence_hours: int, tolerance_minutes: int
) -> GateDecision:
    """The cadence gate of §11.1 for the live telemetry document `doc` (None for a missing or unreadable file)."""
    now = ensure_utc(now)
    last = last_counting_start(doc)
    opens = due_from(last, cadence_hours, tolerance_minutes)
    return GateDecision(due=opens is None or now >= opens, now=now, last_counting_start=last, due_from=opens)


def write_github_output(name: str, value: str, *, env: Mapping[str, str]) -> bool:
    """Append ``name=value`` to the file named by GITHUB_OUTPUT; False when the variable is unset or empty.

    Raises OSError when the file cannot be written.
    """
    path = env.get("GITHUB_OUTPUT")
    if not path:
        return False
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(f"{name}={value}\n")
    return True


def check_state_files(data_dir: Path, mode: BundleMode) -> None:
    """Refuse a state file of `data_dir` whose mode is not `mode` or whose schema_version is not 2, offers that
    break §6.2, and baselines whose `trips` is not an object (§11 guards). Missing files are fine.

    Raises UsageError naming the file and --reset-history.
    """
    paths = state_paths(data_dir)
    loaders: dict[Path, Callable[..., object]] = {
        paths.offers: load_offers,
        paths.baselines: load_baselines,
    }
    for path in paths.all():
        try:
            loaders.get(path, load_state_doc)(path, mode=mode)
        except (StateFileError, OSError) as exc:
            raise UsageError(
                f"{exc}. Fix or delete {path}, or delete the state files of {data_dir} with: "
                f"python -m skywatch.run --reset-history --data-dir {data_dir} --yes"
            ) from exc


def load_validated_catalog(settings: Settings) -> Catalog:
    """The registry, validated against the frozen master list and the settings that name its codes; raises
    CatalogError."""
    catalog = load_catalog()
    catalog.validate(expected_origins=settings.origins, known_cities=settings.kiwi.self_transfer)
    log.info(
        "catalog: %s, %s, %s (validated)",
        plural(len(catalog.nations), "nation"),
        plural(len(catalog.cities()), "city", "cities"),
        plural(len(catalog.origins), "origin"),
    )
    return catalog


# ---- live, dry and mock runs ----------------------------------------------------------------------------------


def _alert_policy(opts: RunOptions, notifier: Notifier | None) -> tuple[bool, str]:
    """Whether the run may send alerts, and the reason when it may not (§11)."""
    if opts.mode == "dry_run":
        return False, "a dry run sends no alert"
    if opts.mode == "mock" and notifier is None:
        return False, "a mock run sends no real alert"
    if not opts.send_alerts:
        return False, "--no-alerts"
    return True, "on"


def _log_secrets(secrets: Secrets) -> None:
    log.info(
        "alert channels: telegram %s, email %s",
        "configured" if secrets.has_telegram else "not configured",
        "configured" if secrets.has_email else "not configured",
    )
    log.debug("alert secrets: %s", ", ".join(f"{name} {state}" for name, state in secrets.redacted().items()))


def _finalize(
    telemetry: TelemetryRecorder,
    finished_at: datetime,
    engine: EngineResult | None,
    scored: EngineResult | None,
) -> dict[str, Any]:
    """The telemetry document of the run. `engine` is the result of this run's engine, `scored` the result the
    bundles show: the same one, or after an engine failure the trips derived from the stored state."""
    return telemetry.finalize(
        finished_at=finished_at,
        deals_found=0 if scored is None else len(scored.deals),
        alerts_sent=0 if engine is None else engine.alerts_sent,
        coverage={} if scored is None else scored.coverage,
        baseline_maturity_pct=0.0 if scored is None else scored.baseline_maturity_pct,
    )


def run_pipeline(
    opts: RunOptions,
    settings: Settings,
    *,
    env: Mapping[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    notifier: Notifier | None = None,
    sleep: Callable[[float], None] | None = None,
    clock: Callable[[], float] | None = None,
) -> RunOutcome:
    """One live run, dry run or mock run in the order of §2, from the gate to the export.

    `env` stands in for os.environ: GITHUB_OUTPUT, the alert secrets and the live guard. A mock run, and a run with
    a `transport` but neither `sleep` nor `clock`, uses a VirtualClock, so nothing waits in real time. A mock run
    sends alerts only to an injected `notifier`.
    """
    if opts.mode not in ("live", "dry_run", "mock"):
        raise ValueError(f"run_pipeline runs live, dry_run and mock, not {opts.mode}")
    env = os.environ if env is None else env
    mode = cast(RunMode, opts.mode)
    bundle_mode = bundle_mode_for(mode)
    persist = mode != "dry_run"
    started_at = ensure_utc(utcnow() if opts.now is None else opts.now).replace(microsecond=0)
    outcome = RunOutcome(EXIT_OK, mode, options=opts, started_at=started_at)
    paths = state_paths(opts.data_dir)

    if mode != "mock":
        if opts.if_due:
            schedule = settings.schedule
            outcome.gate = evaluate_gate(
                load_telemetry(paths.telemetry),
                now=started_at,
                cadence_hours=schedule.cadence_hours,
                tolerance_minutes=schedule.tolerance_minutes,
            )
        ran = "true" if outcome.gate is None or outcome.gate.due else "false"
        try:
            write_github_output("ran", ran, env=env)
        except OSError as exc:
            outcome.exit_code, outcome.error = EXIT_ERROR, f"cannot append ran={ran} to GITHUB_OUTPUT: {exc}"
            log.error("%s", outcome.error)
            return outcome
        if ran == "false":
            return outcome

    secrets = Secrets() if mode == "mock" else Secrets.from_env(env)
    if mode != "mock":
        _log_secrets(secrets)
    send_alerts, outcome.alerts_reason = _alert_policy(opts, notifier)
    log.info(
        "%s run %s: state %s (%s), bundles %s, alerts %s",
        mode,
        iso_utc(started_at),
        opts.data_dir,
        "read and write" if persist else "read only",
        opts.web_out if persist else "not written",
        "on" if send_alerts else f"off ({outcome.alerts_reason})",
    )
    try:
        check_state_files(opts.data_dir, bundle_mode)
    except UsageError as exc:
        outcome.exit_code, outcome.error = EXIT_USAGE, str(exc)
        log.error("%s", exc)
        return outcome

    vclock = None
    if sleep is None and clock is None and (mode == "mock" or transport is not None):
        from .demo.mock_api import VirtualClock

        vclock = VirtualClock()
        sleep, clock = vclock.sleep, vclock
    sleep_fn = time.sleep if sleep is None else sleep
    clock_fn = time.monotonic if clock is None else clock
    t0 = clock_fn()

    def finished_at() -> datetime:
        return started_at + timedelta(seconds=round(max(0.0, clock_fn() - t0)))

    telemetry: TelemetryRecorder | None = None
    catalog: Catalog | None = None
    try:
        telemetry = TelemetryRecorder(
            settings, previous=load_telemetry(paths.telemetry), started_at=started_at, mode=mode
        )
        catalog = load_validated_catalog(settings)
        if mode == "mock" and transport is None:
            # The demo package is imported only by the modes that use it, so a live run never depends on it.
            from .demo.mock_api import DEFAULT_MOCK_SEED, mock_transport

            seed = DEFAULT_MOCK_SEED if opts.seed is None else opts.seed
            log.info("mock: fake source with seed %d and profile %s", seed, opts.mock_profile)
            transport = mock_transport(
                catalog, settings, now=started_at, seed=seed, profile=opts.mock_profile, clock=vclock
            )
        outcome.ingest = run_ingestion(
            settings,
            catalog,
            data_dir=opts.data_dir,
            now=started_at,
            mode=mode,
            telemetry=telemetry,
            transport=transport,
            env=env,
            persist=persist,
            sleep=sleep_fn,
            clock=clock_fn,
        )
        engine = process_run(
            settings,
            secrets,
            catalog,
            outcome.ingest,
            data_dir=opts.data_dir,
            now=started_at,
            telemetry=telemetry,
            send_alerts=send_alerts,
            persist=persist,
            mode=bundle_mode,
            notifier=notifier,
        )
        outcome.engine = engine
        outcome.telemetry = _finalize(telemetry, finished_at(), engine, engine)
        if persist:
            save_telemetry(paths.telemetry, outcome.telemetry)
            outcome.export = export_bundles(
                settings, catalog, engine, outcome.telemetry, out_dir=opts.web_out, mode=bundle_mode, now=started_at
            )
    except Exception as exc:  # recorded as an ERROR run below; the exit code is 1
        outcome.exit_code, outcome.error = EXIT_ERROR, f"{type(exc).__name__}: {exc}"
        log.exception("internal error: %s", outcome.error)
        _record_failure(
            outcome,
            settings=settings,
            secrets=secrets,
            catalog=catalog,
            telemetry=telemetry,
            persist=persist,
            bundle_mode=bundle_mode,
            finished_at=finished_at,
        )
    return outcome


def _record_failure(
    outcome: RunOutcome,
    *,
    settings: Settings,
    secrets: Secrets,
    catalog: Catalog | None,
    telemetry: TelemetryRecorder | None,
    persist: bool,
    bundle_mode: BundleMode,
    finished_at: Callable[[], datetime],
) -> None:
    """Record the failed run as an ERROR run and export bundles from the stored state, each step guarded (§11).

    A dry run records nothing on disk; its document only feeds the summary.
    """
    opts = cast(RunOptions, outcome.options)
    started_at = cast(datetime, outcome.started_at)
    if telemetry is None:
        log.error("the run failed before its telemetry recorder existed, so it is not recorded")
        return
    error = f"internal error: {outcome.error}"
    try:
        telemetry.mark_failed(error)
        reported = telemetry.provider_status(PROVIDER_NAME)
        if reported is None:
            # The run failed before run_ingestion reported the provider, so it does not count for the gate.
            telemetry.set_provider_status(PROVIDER_NAME, "error", error=error)
        elif outcome.ingest is None:
            # run_ingestion raised after it reported the provider: the status stays.
            telemetry.set_provider_status(PROVIDER_NAME, reported, error=error)
    except Exception:
        log.exception("recording the failure in the telemetry failed")
        return

    engine = outcome.engine
    scored = engine
    if engine is None and catalog is not None and persist:
        try:
            scored = process_run(
                settings,
                secrets,
                catalog,
                IngestResult.failed(),
                data_dir=opts.data_dir,
                now=started_at,
                telemetry=None,
                send_alerts=False,
                persist=False,
                mode=bundle_mode,
            )
            outcome.engine = scored
        except Exception:
            log.exception("deriving the trips from the stored state failed, so no bundle is exported")
    try:
        outcome.telemetry = _finalize(telemetry, finished_at(), engine, scored)
    except Exception:
        log.exception("finalizing the telemetry of the failed run failed")
        return
    if not persist:
        return
    try:
        save_telemetry(state_paths(opts.data_dir).telemetry, outcome.telemetry)
        log.info("recorded the ERROR run in %s", state_paths(opts.data_dir).telemetry)
    except Exception:
        log.exception("saving the telemetry of the failed run failed")
    if scored is None or catalog is None:
        return
    try:
        outcome.export = export_bundles(
            settings, catalog, scored, outcome.telemetry, out_dir=opts.web_out, mode=bundle_mode, now=started_at
        )
    except Exception:
        log.exception("exporting the bundles of the failed run failed")


# ---- demo seed and reset --------------------------------------------------------------------------------------


def run_seed_demo(opts: RunOptions, settings: Settings) -> RunOutcome:
    """Replay the demo history into opts.data_dir and export its bundles to opts.web_out (§13)."""
    started_at = ensure_utc(utcnow() if opts.now is None else opts.now).replace(microsecond=0)
    outcome = RunOutcome(EXIT_OK, "demo", options=opts, started_at=started_at)
    try:
        from .demo.seed import DEFAULT_DEMO_SEED, seed_demo

        catalog = load_validated_catalog(settings)
        outcome.seed = seed_demo(
            settings,
            catalog,
            now=started_at,
            data_dir=opts.data_dir,
            web_out=opts.web_out,
            days=opts.demo_days,
            runs_per_day=opts.demo_runs_per_day,
            seed=DEFAULT_DEMO_SEED if opts.seed is None else opts.seed,
        )
        outcome.export = dict(outcome.seed["export"])
    except Exception as exc:  # the exit code is 1
        outcome.exit_code, outcome.error = EXIT_ERROR, f"{type(exc).__name__}: {exc}"
        log.exception("--seed-demo failed: %s", outcome.error)
    return outcome


def _state_files(root: Path, *, recursive: bool) -> list[Path]:
    """The state files of §6.2 under `root` that exist: its own four, or with `recursive` those of every
    directory below it as well. A directory that holds summary.json is a bundle directory, and its
    telemetry.json is a bundle, so it is skipped."""
    bases = [root]
    if recursive and root.is_dir():
        bases += sorted(path for path in root.rglob("*") if path.is_dir())
    found: list[Path] = []
    for base in bases:
        if (base / "summary.json").is_file():
            continue
        for path in state_paths(base).all():
            if path.is_file() and path not in found:
                found.append(path)
    return found


def reset_history(opts: RunOptions) -> RunOutcome:
    """Delete the state files of opts.data_dir (§11 guards): its four state files, or with opts.reset_demo every
    state file found anywhere under it. Bundles are never deleted. Without opts.yes nothing is deleted (exit 2)."""
    outcome = RunOutcome(EXIT_OK, "reset", options=opts)
    files = _state_files(opts.data_dir, recursive=opts.reset_demo)
    if not opts.yes:
        outcome.exit_code = EXIT_USAGE
        outcome.error = (
            f"--reset-history would delete {plural(len(files), 'state file')} under {opts.data_dir}; "
            "add --yes to confirm"
        )
        log.error("%s", outcome.error)
        for path in files:
            log.error("  %s", path)
        return outcome
    if not files:
        log.info("there is no state file under %s, so nothing is deleted", opts.data_dir)
    elif is_live_data_dir(opts.data_dir):
        log.warning("deleting the live state; the next live run starts without history")
    for path in files:
        path.unlink()
        outcome.deleted.append(path)
        log.info("deleted %s", path)
    return outcome


# ---- the summary ----------------------------------------------------------------------------------------------


def _bundles_line(export: Mapping[str, int]) -> str:
    return (
        f"bundles: {export['files_written']} written, {export['files_unchanged']} unchanged, "
        f"{export['files_removed']} removed"
    )


def _provider_line(provider: str, entry: Mapping[str, Any], lookups: Mapping[str, Any]) -> str:
    stop, requests = lookups["stop_reason"], entry["requests"]["total"]
    if stop is None and not requests:
        return f"{provider}: {entry['status']}, the search loop did not run"
    sent, seconds = plural(requests, "request"), lookups["loop_seconds"]
    return f"{provider}: {entry['status']}, stopped on {stop or 'an exception'} after {sent} in {seconds:.1f} s"


def _searches_line(lookups: Mapping[str, Any]) -> str:
    follow_ups = "1 was a follow-up" if lookups["follow_ups"] == 1 else f"{lookups['follow_ups']} were follow-ups"
    return (
        f"searches: {lookups['found']} found a price, {lookups['empty']} found nothing that fits, "
        f"{lookups['invalid']} invalid, {plural(lookups['errors'], 'error')}; {follow_ups}; "
        f"{plural(lookups['trips_checked'], 'trip')} checked, {lookups['trips_priced']} with a price"
    )


def _trips_line(coverage: Mapping[str, int], freshness: Mapping[str, Any] | None) -> str:
    text = (
        f"trips: {coverage['trips_total']} total, {coverage['trips_with_fares']} with a price "
        f"({coverage['trips_verified']} verified, {coverage['trips_warming']} warming up)"
    )
    if freshness is not None:
        text += f", {freshness['never_checked']} never checked"
    return text


def _deals_line(engine: EngineResult) -> str:
    channels = ", ".join(f"{channel} {engine.alert_channels[channel]}" for channel in CHANNELS)
    return f"deals: {plural(len(engine.deals), 'candidate')}, {plural(engine.alerts_sent, 'alert')} ({channels})"


def _run_lines(outcome: RunOutcome, doc: Mapping[str, Any]) -> list[str]:
    current = doc["current"]
    lookups = current["lookups"]
    started = iso_utc(cast(datetime, outcome.started_at))
    lines = [f"SkyWatch {outcome.mode} run {started}: health {doc['health']['status']}"]
    lines += [f"  {_provider_line(p, entry, lookups)}" for p, entry in current["by_provider"].items()]
    lines.append(f"  {_searches_line(lookups)}")
    if outcome.engine is not None:
        lines.append(f"  {_trips_line(outcome.engine.coverage, doc.get('freshness'))}")
        lines.append(f"  {_deals_line(outcome.engine)}")
    if outcome.export is not None:
        lines.append(f"  {_bundles_line(outcome.export)}")
    if outcome.exit_code == EXIT_ERROR:
        lines.append(f"  error: {outcome.error}")
    return lines


def _seed_lines(outcome: RunOutcome) -> list[str]:
    result, opts = outcome.seed, outcome.options
    if result is None or opts is None:
        return [f"SkyWatch demo seed failed: {outcome.error}"] if outcome.error else []
    return [
        f"SkyWatch demo seed: {plural(result['runs'], 'replayed run')} over {plural(opts.demo_days, 'day')}",
        f"  trips: {result['trips_total']} total, {result['verified']} verified, {result['warming_up']} warming up, "
        f"{result['no_data']} without a price; {plural(result['deals'], 'deal')}",
        f"  {_bundles_line(result['export'])}",
    ]


def format_summary(outcome: RunOutcome) -> str:
    """The text for stdout (§11.1, §11.2): the gate line, then the run summary; the seed lines; or the deleted
    paths. Empty when there is nothing to report, as after a usage error or --help."""
    if outcome.mode == "reset":
        return "\n".join(str(path) for path in outcome.deleted)
    if outcome.mode == "demo":
        return "\n".join(_seed_lines(outcome))
    if outcome.mode not in ("live", "dry_run", "mock"):
        return ""
    lines = [] if outcome.gate is None else [outcome.gate.line]
    if outcome.telemetry is not None:
        lines += _run_lines(outcome, outcome.telemetry)
    return "\n".join(lines)


# ---- entry points ---------------------------------------------------------------------------------------------


def _configure_logging(level: str) -> None:
    root = logging.getLogger()
    if not root.handlers:  # an embedding program, or pytest, keeps its own handlers
        logging.basicConfig(
            level=level,
            format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
            datefmt="%H:%M:%S",
            stream=sys.stderr,
        )
    logging.getLogger("skywatch").setLevel(level)
    # httpx logs every request URL at INFO; no URL may reach the log.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def cli(argv: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None, **hooks: Any) -> RunOutcome:
    """Parse `argv`, run the chosen mode and return what it did; prints nothing but the help and argparse errors.

    `env` stands in for os.environ. The hooks (`transport`, `notifier`, `sleep`, `clock`) go to run_pipeline.
    """
    try:
        ns = build_parser().parse_args(None if argv is None else list(argv))
    except SystemExit as exc:  # --help, or a usage error that argparse has printed
        return RunOutcome(exc.code if isinstance(exc.code, int) else EXIT_USAGE, "usage")
    _configure_logging(ns.log_level)
    try:
        opts = resolve_options(ns)
    except UsageError as exc:
        log.error("%s", exc)
        return RunOutcome(EXIT_USAGE, "usage", error=str(exc))
    if opts.mode == "reset":
        return reset_history(opts)
    env = os.environ if env is None else env
    try:
        settings = load_settings(opts.settings_path, env=env)
    except Exception as exc:  # ConfigError, or an unreadable file: exit code 1 and nothing recorded
        log.error("cannot load the settings: %s", exc)
        return RunOutcome(EXIT_ERROR, opts.mode, options=opts, error=f"{type(exc).__name__}: {exc}")
    if opts.mode == "demo":
        return run_seed_demo(opts, settings)
    return run_pipeline(opts, settings, env=env, **hooks)


def main(argv: Sequence[str] | None = None, **hooks: Any) -> int:
    """Run the CLI, print its summary to stdout and return the exit code."""
    outcome = cli(argv, **hooks)
    summary = format_summary(outcome)
    if summary:
        print(summary, flush=True)
    return outcome.exit_code


if __name__ == "__main__":
    sys.exit(main())
