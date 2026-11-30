"""SkyWatch command line: ``python -m skywatch.run`` (ARCHITECTURE.md §11, §13).

Modes (mutually exclusive):

  (default)          live: Travelpayouts (+ SerpApi) -> data/ -> web/public/data (mode "live") -> alerts
  --dry-run          fetch (Travelpayouts only) + score against the live state; writes nothing,
                     sends nothing, prints a summary
  --mock-api         the full live code path against an in-process fake API (no network);
                     state in data/demo/mock/ (accumulates), bundles mode "mock", no real alerts
  --seed-demo        synthetic 45-day history + 30 telemetry runs (no network); state in
                     data/demo/seed/ (wiped and regenerated), bundles mode "demo"
  --reset-history    delete the live state files (or, with --demo, the demo/mock ones); needs --yes

Run order (§13): settings -> catalog.validate -> TelemetryRecorder(previous) -> run_ingestion ->
process_run -> telemetry.finalize -> save_telemetry (unless dry-run) -> export_bundles (unless dry-run).

Exit codes: 0 = success, including graceful degradation (missing secrets, provider failures);
1 = internal error (an ERROR run is still recorded and bundles exported, best effort);
2 = usage error, or refused by a safety guard (nothing written).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .catalog import Catalog, load_catalog
from .config import Secrets, Settings, load_settings
from .jsonio import read_json
from .models import BundleMode, IngestResult, RunMode
from .paths import DATA_DIR, DEMO_DATA_DIR, WEB_DATA_DIR, is_live_data_dir, state_paths
from .timeutil import ensure_utc, iso_utc, parse_iso, utcnow

log = logging.getLogger("skywatch.run")

SEED_DIR = DEMO_DATA_DIR / "seed"
MOCK_DIR = DEMO_DATA_DIR / "mock"

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2

DEFAULT_DEMO_DAYS = 45
DEFAULT_DEMO_RUNS = 30
DEFAULT_DEMO_SEED = 1337
DEFAULT_MOCK_SEED = 7
MAX_DEMO_DAYS = 180  # history.window_days
MAX_DEMO_RUNS = 60  # telemetry.max_runs

MODE_FLAGS = {"dry_run": "--dry-run", "mock": "--mock-api", "demo": "--seed-demo", "reset": "--reset-history"}

_COVERAGE_KEYS = (
    "nations_total",
    "live",
    "warming_up",
    "no_data",
    "gateway_mapped",
    "cities_total",
    "routes_total",
    "routes_with_fares",
    "routes_verified",
    "routes_warming",
)


class UsageError(Exception):
    """Invalid flag combination or refused by a safety guard (exit code 2, nothing written)."""


@dataclass(frozen=True)
class RunOptions:
    mode: str  # live | dry_run | mock | demo | reset
    data_dir: Path
    web_out: Path
    now: datetime | None = None
    settings_path: Path | None = None
    send_alerts: bool = True
    seed: int | None = None
    demo_days: int = DEFAULT_DEMO_DAYS
    demo_runs: int = DEFAULT_DEMO_RUNS
    reset_demo: bool = False
    yes: bool = False


@dataclass
class RunOutcome:
    """What one CLI invocation did (returned by ``cli()``; ``main()`` prints it and exits)."""

    exit_code: int
    mode: str
    options: RunOptions | None = None
    started_at: datetime | None = None
    ingest: Any = None  # IngestResult
    engine: Any = None  # EngineResult
    telemetry: dict[str, Any] | None = None  # TelemetryDoc
    export: dict[str, int] | None = None
    seed: dict[str, Any] | None = None
    deleted: list[Path] = field(default_factory=list)
    alerts_reason: str | None = None
    error: str | None = None


# --------------------------------------------------------------------------- argument parsing
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m skywatch.run",
        description="SkyWatch flight-deal pipeline: 6 US East Coast origins x 167 nations.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  python -m skywatch.run                     # live run (CI does this every 6 h)\n"
            "  python -m skywatch.run --seed-demo         # offline demo data for `npm run dev`\n"
            "  python -m skywatch.run --mock-api          # full pipeline against a fake API\n"
            "  python -m skywatch.run --dry-run           # fetch + score, write nothing\n"
            "  python -m skywatch.run --reset-history --demo --yes\n"
        ),
    )
    modes = p.add_mutually_exclusive_group()
    modes.add_argument(
        "--dry-run",
        action="store_true",
        help="fetch + score against the live state; write nothing, send nothing (SerpApi skipped)",
    )
    modes.add_argument(
        "--mock-api",
        action="store_true",
        help="full live code path against an in-process fake API; state in data/demo/mock/, bundles mode 'mock'",
    )
    modes.add_argument(
        "--seed-demo",
        action="store_true",
        help="synthetic history + telemetry, no network; state in data/demo/seed/, bundles mode 'demo'",
    )
    modes.add_argument(
        "--reset-history",
        action="store_true",
        help="delete the live state files (or the demo/mock ones with --demo); requires --yes",
    )
    p.add_argument("--demo", action="store_true", help="with --reset-history: target data/demo/ instead of data/")
    p.add_argument("--yes", action="store_true", help="confirm --reset-history")
    p.add_argument("--no-alerts", action="store_true", help="do not send Telegram / email alerts this run")
    p.add_argument("--data-dir", type=Path, metavar="DIR", help="state dir (default: data/, data/demo/mock/ or data/demo/seed/)")
    p.add_argument("--web-data-dir", type=Path, metavar="DIR", help="bundle output dir (default: web/public/data/)")
    p.add_argument("--now", metavar="ISO", help="run time, ISO-8601 (e.g. 2026-11-29T18:00:00Z); default: current UTC time")
    p.add_argument("--settings", type=Path, metavar="PATH", help="settings YAML (default: config/settings.yaml)")
    p.add_argument("--seed", type=int, metavar="N", help=f"RNG seed: --seed-demo (default {DEFAULT_DEMO_SEED}), --mock-api (default {DEFAULT_MOCK_SEED})")
    p.add_argument("--demo-days", type=int, metavar="N", help=f"--seed-demo: days of synthetic price history (default {DEFAULT_DEMO_DAYS})")
    p.add_argument("--demo-runs", type=int, metavar="N", help=f"--seed-demo: telemetry runs to synthesize (default {DEFAULT_DEMO_RUNS})")
    p.add_argument(
        "--log-level",
        default="INFO",
        type=str.upper,
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help="log verbosity (default INFO)",
    )
    return p


def guard_non_live_dir(data_dir: Path, flag: str) -> None:
    """Non-live modes must never use the live ``data/`` dir, nor any dir inside it except ``data/demo/``."""
    resolved = Path(data_dir).resolve()
    if is_live_data_dir(resolved):
        raise UsageError(f"{flag} refuses to use the live state dir {DATA_DIR}; use a directory under {DEMO_DATA_DIR}")
    if resolved.is_relative_to(DATA_DIR.resolve()) and not resolved.is_relative_to(DEMO_DATA_DIR.resolve()):
        raise UsageError(
            f"{flag} refuses {resolved}: it lies inside the live state dir {DATA_DIR}, which CI commits; "
            f"use a directory under {DEMO_DATA_DIR}"
        )


def resolve_options(ns: argparse.Namespace) -> RunOptions:
    """Validate flag combinations and apply mode defaults. Raises ``UsageError``."""
    if ns.dry_run:
        mode = "dry_run"
    elif ns.mock_api:
        mode = "mock"
    elif ns.seed_demo:
        mode = "demo"
    elif ns.reset_history:
        mode = "reset"
    else:
        mode = "live"

    if ns.demo and mode != "reset":
        raise UsageError("--demo only applies to --reset-history (to generate demo data use --seed-demo)")
    if ns.yes and mode != "reset":
        raise UsageError("--yes only applies to --reset-history")
    if (ns.demo_days is not None or ns.demo_runs is not None) and mode != "demo":
        raise UsageError("--demo-days / --demo-runs only apply to --seed-demo")
    if ns.seed is not None and mode not in ("demo", "mock"):
        raise UsageError("--seed only applies to --seed-demo and --mock-api")

    days = DEFAULT_DEMO_DAYS if ns.demo_days is None else ns.demo_days
    runs = DEFAULT_DEMO_RUNS if ns.demo_runs is None else ns.demo_runs
    if not 1 <= days <= MAX_DEMO_DAYS:
        raise UsageError(f"--demo-days must be between 1 and {MAX_DEMO_DAYS}")
    if not 1 <= runs <= MAX_DEMO_RUNS:
        raise UsageError(f"--demo-runs must be between 1 and {MAX_DEMO_RUNS}")

    now: datetime | None = None
    if ns.now:
        try:
            now = parse_iso(ns.now).replace(microsecond=0)
        except ValueError as exc:
            raise UsageError(f"--now: not an ISO-8601 timestamp: {ns.now!r}") from exc

    if ns.settings is not None and not Path(ns.settings).is_file():
        raise UsageError(f"--settings: no such file: {ns.settings}")

    defaults = {
        "live": DATA_DIR,
        "dry_run": DATA_DIR,
        "mock": MOCK_DIR,
        "demo": SEED_DIR,
        "reset": DEMO_DATA_DIR if ns.demo else DATA_DIR,
    }
    data_dir = Path(ns.data_dir) if ns.data_dir is not None else defaults[mode]
    if mode in ("mock", "demo"):
        guard_non_live_dir(data_dir, MODE_FLAGS[mode])
    if mode == "reset" and ns.demo:
        guard_non_live_dir(data_dir, "--reset-history --demo")

    return RunOptions(
        mode=mode,
        data_dir=data_dir,
        web_out=Path(ns.web_data_dir) if ns.web_data_dir is not None else WEB_DATA_DIR,
        now=now,
        settings_path=Path(ns.settings) if ns.settings is not None else None,
        send_alerts=not ns.no_alerts,
        seed=ns.seed,
        demo_days=days,
        demo_runs=runs,
        reset_demo=bool(ns.demo),
        yes=bool(ns.yes),
    )


# --------------------------------------------------------------------------- logging & secrets
def configure_logging(level: str) -> None:
    root = logging.getLogger()
    if not root.handlers:  # leave an embedding app's (or pytest's) handlers alone
        logging.basicConfig(
            level=level,
            format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
            datefmt="%H:%M:%S",
            stream=sys.stderr,
        )
    logging.getLogger("skywatch").setLevel(level)
    # httpx logs full request URLs at INFO, and SerpApi carries its api_key in the query string.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def log_secret_presence(secrets: Secrets, *, mode: str) -> None:
    """Log which secrets are present (never their values) and what each absence means."""
    presence = secrets.redacted()
    log.info("secrets (presence only): %s", " ".join(f"{k}={v}" for k, v in presence.items()))
    if mode == "mock":
        log.info("mock mode: fake provider credentials, in-process API, no real alerts")
        return
    if not secrets.has_travelpayouts:
        log.warning(
            "TRAVELPAYOUTS_TOKEN not configured: Travelpayouts is skipped and no fares are fetched. "
            "Run health will be ERROR; bundles are still exported and the run exits 0."
        )
    if not secrets.has_serpapi:
        log.info("SERPAPI_KEY not configured: optional SerpApi enrichment is skipped (not_configured, not an error).")
    if mode == "dry_run":
        return
    if secrets.has_telegram:
        log.info("Telegram alerts: configured")
    elif secrets.telegram_bot_token or secrets.telegram_chat_id:
        missing = "TELEGRAM_CHAT_ID" if secrets.telegram_bot_token else "TELEGRAM_BOT_TOKEN"
        log.warning("Telegram alerts not_configured: %s is missing (both TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required)", missing)
    else:
        log.info("Telegram alerts not_configured (set TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID to enable)")
    if secrets.has_resend:
        log.info("Email alerts: configured (Resend)")
    elif secrets.has_smtp:
        log.info("Email alerts: configured (SMTP)")
    else:
        have = [
            name
            for name, value in (
                ("RESEND_API_KEY", secrets.resend_api_key),
                ("ALERT_EMAIL_TO", secrets.alert_email_to),
                ("SMTP_HOST", secrets.smtp_host),
                ("SMTP_USER", secrets.smtp_user),
                ("SMTP_PASS", secrets.smtp_pass),
            )
            if value
        ]
        if have:
            log.warning(
                "Email alerts not_configured: incomplete settings (only %s set). Need RESEND_API_KEY + ALERT_EMAIL_TO, "
                "or SMTP_HOST + SMTP_USER + SMTP_PASS + ALERT_EMAIL_TO",
                ", ".join(have),
            )
        else:
            log.info("Email alerts not_configured (set RESEND_API_KEY + ALERT_EMAIL_TO, or SMTP_* + ALERT_EMAIL_TO)")


# --------------------------------------------------------------------------- guards
def check_state_modes(data_dir: Path, mode: BundleMode) -> None:
    """Refuse to run when any existing state file belongs to another mode (demo-pollution guard)."""
    for path in state_paths(data_dir).all():
        if not path.exists():
            continue
        try:
            doc = read_json(path)
        except ValueError as exc:
            raise UsageError(f"{path} is not valid JSON ({exc}); fix it or delete it (--reset-history)") from exc
        file_mode = doc.get("mode") if isinstance(doc, dict) else None
        if file_mode != mode:
            hint = "--reset-history --yes" if mode == "live" else "--reset-history --demo --yes"
            raise UsageError(
                f"{path} has mode={file_mode!r}, but this is a {mode!r} run: refusing to mix states "
                f"(demo-pollution guard). Point --data-dir elsewhere or clear it with {hint}"
            )


def load_validated_catalog(settings: Settings) -> Catalog:
    catalog = load_catalog()
    catalog.validate(expected_origins=settings.origins)
    log.info(
        "catalog: %d nations, %d cities, %d routes, %d origins (validated)",
        len(catalog.nations),
        len(catalog.cities()),
        len(catalog.route_keys()),
        len(catalog.origins),
    )
    return catalog


def empty_coverage(catalog: Catalog | None) -> dict[str, int]:
    cov = dict.fromkeys(_COVERAGE_KEYS, 0)
    if catalog is not None:
        cov["nations_total"] = cov["no_data"] = len(catalog.nations)
        cov["gateway_mapped"] = sum(1 for n in catalog.nations if n.is_gateway or any(c.is_gateway for c in n.cities))
        cov["cities_total"] = len(catalog.cities())
        cov["routes_total"] = len(catalog.route_keys())
    return cov


def mark_doc_failed(doc: dict[str, Any], reason: str) -> None:
    """Force an already finalized TelemetryDoc to ERROR (used when a later step crashes)."""
    health = doc.setdefault("health", {})
    health["status"] = "ERROR"
    health.setdefault("reasons", [])
    if reason not in health["reasons"]:
        health["reasons"].append(reason)
    runs = doc.get("runs") or []
    for rec in [doc.get("current"), runs[-1] if runs else None]:
        if isinstance(rec, dict):
            rec["status"] = "ERROR"
            rec.setdefault("reasons", [])
            if reason not in rec["reasons"]:
                rec["reasons"].append(reason)


# --------------------------------------------------------------------------- live / dry-run / mock
SleepFn = Callable[[float], Awaitable[None]]
ClockFn = Callable[[], float]


def alert_policy(opts: RunOptions, notifier: Any) -> tuple[bool, str]:
    if opts.mode == "dry_run":
        return False, "dry run"
    if opts.mode == "mock" and notifier is None:
        return False, "mock mode never sends real alerts"
    if not opts.send_alerts:
        return False, "--no-alerts"
    return True, "enabled"


def run_pipeline(
    opts: RunOptions,
    settings: Settings,
    *,
    env: Mapping[str, str] | None = None,
    transport: Any = None,
    notifier: Any = None,
    sleep: SleepFn | None = None,
    clock: ClockFn | None = None,
) -> RunOutcome:
    mode = opts.mode
    run_mode: RunMode = mode  # type: ignore[assignment]  # live | dry_run | mock
    bundle_mode: BundleMode = "mock" if mode == "mock" else "live"
    persist = mode != "dry_run"
    outcome = RunOutcome(EXIT_OK, mode, options=opts)

    if mode == "mock":
        from .demo.mock_api import MOCK_SERPAPI_KEY, MOCK_TP_TOKEN

        secrets = Secrets(travelpayouts_token=MOCK_TP_TOKEN, serpapi_key=MOCK_SERPAPI_KEY)
    else:
        secrets = Secrets.from_env(env)
    log_secret_presence(secrets, mode=mode)

    try:
        check_state_modes(opts.data_dir, bundle_mode)
    except UsageError as exc:
        log.error("%s", exc)
        outcome.exit_code, outcome.error = EXIT_USAGE, str(exc)
        return outcome

    started_at = ensure_utc(opts.now or utcnow()).replace(microsecond=0)
    outcome.started_at = started_at
    vclock = None
    if (mode == "mock" or transport is not None) and sleep is None and clock is None:
        from .demo.mock_api import VirtualClock

        vclock = VirtualClock()  # in-process API: rate limits / backoff advance virtual time only
        sleep, clock = vclock.sleep, vclock
    send_alerts, outcome.alerts_reason = alert_policy(opts, notifier)
    log.info(
        "%s run at %s: state %s (%s), bundles %s, alerts %s",
        mode,
        iso_utc(started_at),
        opts.data_dir,
        "read+write" if persist else "read-only",
        opts.web_out if persist else "not written",
        "on" if send_alerts else f"off ({outcome.alerts_reason})",
    )

    paths = state_paths(opts.data_dir)
    wall0 = time.monotonic()
    catalog: Catalog | None = None
    telemetry: Any = None

    def finished_at() -> datetime:
        if vclock is not None:
            return started_at + timedelta(seconds=max(1, round(vclock.elapsed)))
        if opts.now is not None:
            return started_at + timedelta(seconds=max(1, round(time.monotonic() - wall0)))
        return max(utcnow(), started_at)

    deps: dict[str, Any] = {}  # imported lazily so a broken module still yields a recorded ERROR run
    try:
        from .telemetry import TelemetryRecorder, load_telemetry, save_telemetry

        deps["save_telemetry"] = save_telemetry
        telemetry = TelemetryRecorder(settings, previous=load_telemetry(paths.telemetry), started_at=started_at, mode=run_mode)
        from .engine import process_run
        from .export import export_bundles

        deps["process_run"], deps["export_bundles"] = process_run, export_bundles
        catalog = load_validated_catalog(settings)
        from .ingest.pipeline import run_ingestion

        if mode == "mock" and transport is None:
            from .demo.mock_api import mock_transport

            seed = DEFAULT_MOCK_SEED if opts.seed is None else opts.seed
            # Simulated latencies advance the virtual clock, so mock telemetry looks like a real run.
            transport = mock_transport(catalog, settings, now=started_at, seed=seed, clock=vclock)
        outcome.ingest = asyncio.run(
            run_ingestion(
                settings,
                secrets,
                catalog,
                data_dir=opts.data_dir,
                telemetry=telemetry,
                now=started_at,
                transport=transport,
                persist=persist,
                allow_serpapi=mode != "dry_run",
                sleep=sleep,
                clock=clock,
            )
        )
        outcome.engine = process_run(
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
        engine = outcome.engine
        outcome.telemetry = telemetry.finalize(
            finished_at=finished_at(),
            fares_found=len(outcome.ingest.fares),
            routes_updated=engine.routes_updated,
            deals_found=len(engine.deals),
            alerts_sent=engine.alerts_sent,
            coverage=engine.coverage,
            baseline_maturity_pct=engine.baseline_maturity_pct,
            airport_routes=engine.airport_routes,
        )
        if persist:
            save_telemetry(paths.telemetry, outcome.telemetry)
            outcome.export = export_bundles(
                settings, catalog, engine, outcome.telemetry, out_dir=opts.web_out, mode=bundle_mode, now=started_at
            )
    except Exception as exc:
        outcome.exit_code = EXIT_ERROR
        outcome.error = f"{type(exc).__name__}: {exc}"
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
            process_run=deps.get("process_run"),
            export_bundles=deps.get("export_bundles"),
            save_telemetry=deps.get("save_telemetry"),
        )
    return outcome


def _record_failure(
    outcome: RunOutcome,
    *,
    settings: Settings,
    secrets: Secrets,
    catalog: Catalog | None,
    telemetry: Any,
    persist: bool,
    bundle_mode: BundleMode,
    finished_at: Callable[[], datetime],
    process_run: Callable[..., Any] | None,
    export_bundles: Callable[..., Any] | None,
    save_telemetry: Callable[..., Any] | None,
) -> None:
    """Best effort after a crash: record an ERROR run, then export bundles from the stored state."""
    opts = outcome.options
    assert opts is not None
    reason = f"internal error: {outcome.error}"
    doc = outcome.telemetry
    if doc is not None:  # finalize already ran; a later step (save/export) crashed
        mark_doc_failed(doc, reason)
    elif telemetry is not None:
        try:
            telemetry.mark_failed(reason)
        except Exception:
            log.exception("telemetry.mark_failed failed")
    else:
        log.error("no telemetry recorder: the failed run cannot be recorded")
        return

    engine = outcome.engine
    if engine is None and catalog is not None and process_run is not None:
        try:  # score the stored snapshots only (no fresh fares), never persisted, never alerting
            engine = process_run(
                settings,
                secrets,
                catalog,
                IngestResult(provider_status={"travelpayouts": "error"}),
                data_dir=opts.data_dir,
                now=outcome.started_at,
                telemetry=None,
                send_alerts=False,
                persist=False,
                mode=bundle_mode,
            )
        except Exception:
            log.exception("fallback scoring from the stored state failed; bundles will not be exported")
            engine = None

    if doc is None:
        try:
            doc = telemetry.finalize(
                finished_at=finished_at(),
                fares_found=len(outcome.ingest.fares) if outcome.ingest is not None else 0,
                routes_updated=outcome.engine.routes_updated if outcome.engine is not None else 0,
                deals_found=len(engine.deals) if engine is not None else 0,
                alerts_sent=outcome.engine.alerts_sent if outcome.engine is not None else 0,
                coverage=engine.coverage if engine is not None else empty_coverage(catalog),
                baseline_maturity_pct=engine.baseline_maturity_pct if engine is not None else 0.0,
                airport_routes=(
                    engine.airport_routes
                    if engine is not None
                    else {o: {"routes_tracked": 0, "routes_with_fares": 0, "routes_verified": 0} for o in settings.origins}
                ),
            )
            outcome.telemetry = doc
        except Exception:
            log.exception("could not finalize telemetry for the failed run")
            return

    if not persist or save_telemetry is None:
        return
    try:
        save_telemetry(state_paths(opts.data_dir).telemetry, doc)
        log.info("recorded the ERROR run in %s", state_paths(opts.data_dir).telemetry)
    except Exception:
        log.exception("could not save telemetry for the failed run")
    if engine is not None and catalog is not None and export_bundles is not None:
        try:
            outcome.export = export_bundles(
                settings, catalog, engine, doc, out_dir=opts.web_out, mode=bundle_mode, now=outcome.started_at
            )
            log.info("exported bundles after the failure (best effort)")
        except Exception:
            log.exception("could not export bundles after the failure")


# --------------------------------------------------------------------------- seed demo
def run_seed_demo(opts: RunOptions, settings: Settings) -> RunOutcome:
    from .demo.seed import seed_demo

    outcome = RunOutcome(EXIT_OK, "demo", options=opts)
    now = ensure_utc(opts.now or utcnow()).replace(microsecond=0)
    outcome.started_at = now
    try:
        catalog = load_validated_catalog(settings)
        outcome.seed = seed_demo(
            settings,
            catalog,
            now=now,
            data_dir=opts.data_dir,
            web_out=opts.web_out,
            days=opts.demo_days,
            runs=opts.demo_runs,
            seed=DEFAULT_DEMO_SEED if opts.seed is None else opts.seed,
        )
    except Exception as exc:
        outcome.exit_code = EXIT_ERROR
        outcome.error = f"{type(exc).__name__}: {exc}"
        log.exception("--seed-demo failed: %s", outcome.error)
    return outcome


# --------------------------------------------------------------------------- reset history
def _state_files(root: Path, *, recursive: bool) -> list[Path]:
    roots = [root]
    if recursive and root.is_dir():
        roots += sorted(p for p in root.rglob("*") if p.is_dir())
    seen: list[Path] = []
    for r in roots:
        for path in state_paths(r).all():
            if path.is_file() and path not in seen:
                seen.append(path)
    return seen


def reset_history(opts: RunOptions) -> RunOutcome:
    outcome = RunOutcome(EXIT_OK, "reset", options=opts)
    which = "demo/mock" if opts.reset_demo else "LIVE"
    files = _state_files(opts.data_dir, recursive=opts.reset_demo)
    if not opts.yes:
        listing = "\n".join(f"  {p}" for p in files) or "  (no state files found)"
        msg = f"--reset-history deletes the {which} state files under {opts.data_dir}; re-run with --yes to confirm:\n{listing}"
        log.error("%s", msg)
        outcome.exit_code, outcome.error = EXIT_USAGE, "confirmation required (--yes)"
        return outcome
    if not files:
        log.info("--reset-history: no %s state files under %s; nothing to delete", which, opts.data_dir)
        return outcome
    if not opts.reset_demo:
        log.warning("deleting the LIVE price history; CI will commit the deletion on its next run")
    for path in files:
        path.unlink()
        outcome.deleted.append(path)
        log.info("deleted %s", path)
    if opts.reset_demo and opts.data_dir.is_dir():  # tidy now-empty demo directories
        for d in sorted((p for p in opts.data_dir.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
            if not any(d.iterdir()):
                d.rmdir()
    log.info("web bundles in %s are left as they are; the next run overwrites them", opts.web_out)
    return outcome


# --------------------------------------------------------------------------- summary
def _fmt_route(r: Any) -> str:
    fare = r.fare
    tier = f", {r.tier}" if r.tier else ""
    drop = f" ({-r.drop_pct:+.1f}% vs median{tier})" if r.drop_pct is not None else ""  # price change vs median
    dates = f" {fare.depart_date}->{fare.return_date}" if fare is not None else ""
    price = f" ${fare.price_usd:,}" if fare is not None else ""
    return f"{r.key}{price}{dates}{drop}"


def format_summary(outcome: RunOutcome) -> str:
    """Concise end-of-run summary for stdout."""
    opts = outcome.options
    if outcome.mode == "usage" or opts is None:
        return ""
    if outcome.mode == "reset":
        if outcome.exit_code != EXIT_OK:
            return "SkyWatch reset-history: nothing deleted (confirmation required: --yes)"
        return f"SkyWatch reset-history: deleted {len(outcome.deleted)} state file(s) under {opts.data_dir}"
    if outcome.mode == "demo":
        return _format_seed_summary(outcome)

    doc = outcome.telemetry or {}
    cur = doc.get("current") or {}
    health = doc.get("health") or {}
    req = cur.get("requests") or {}
    lat = cur.get("latency_ms") or {}
    providers = cur.get("by_provider") or {}
    engine = outcome.engine
    cov = (engine.coverage if engine is not None else None) or doc.get("coverage") or {}
    when = iso_utc(outcome.started_at) if outcome.started_at else "?"
    status = health.get("status", "?")
    lines = [f"SkyWatch {outcome.mode} run {when}: health {status}" + (" (exit 1: internal error)" if outcome.exit_code == EXIT_ERROR else "")]
    reasons = health.get("reasons") or []
    if reasons:
        lines.append("  reasons   " + "; ".join(str(r) for r in reasons))
    if outcome.error and outcome.exit_code != EXIT_ERROR:
        lines.append(f"  refused   {outcome.error}")
    if req or lat:
        lines.append(
            "  requests  {t} total, {ok} ok, {e} errors, {h} x429, {r} retries; success {s}%; latency p50 {p50} ms, p95 {p95} ms".format(
                t=req.get("total", 0),
                ok=req.get("ok", 0),
                e=req.get("errors", 0),
                h=req.get("http_429", 0),
                r=req.get("retries", 0),
                s=cur.get("success_pct", 0.0),
                p50=lat.get("p50", 0),
                p95=lat.get("p95", 0),
            )
        )
    if providers:
        lines.append("  providers " + " ".join(f"{k}={v.get('status')}" for k, v in sorted(providers.items())))
    if outcome.ingest is not None or engine is not None:
        lines.append(
            "  fares     {f} found, {u} routes updated".format(
                f=len(outcome.ingest.fares) if outcome.ingest is not None else 0,
                u=engine.routes_updated if engine is not None else 0,
            )
        )
    if cov:
        lines.append(
            "  routes    {wf}/{rt} with fares, {v} verified, {w} warming; baseline maturity {m}%".format(
                wf=cov.get("routes_with_fares", 0),
                rt=cov.get("routes_total", 0),
                v=cov.get("routes_verified", 0),
                w=cov.get("routes_warming", 0),
                m=engine.baseline_maturity_pct if engine is not None else doc.get("baseline_maturity_pct", 0.0),
            )
        )
        lines.append(
            "  nations   {l} live, {w} warming up, {n} no data ({g} via gateways) of {t}".format(
                l=cov.get("live", 0),
                w=cov.get("warming_up", 0),
                n=cov.get("no_data", 0),
                g=cov.get("gateway_mapped", 0),
                t=cov.get("nations_total", 0),
            )
        )
    if engine is not None:
        order = sorted(engine.alert_channels, key=lambda c: ({"telegram": 0, "email": 1}.get(c, 2), c))
        channels = " ".join(f"{c}={engine.alert_channels[c]}" for c in order)
        lines.append(f"  alerts    {len(engine.deals)} alert-grade deal(s), {engine.alerts_sent} sent; {channels}")
        for r in list(engine.deals)[:5]:
            lines.append(f"            {_fmt_route(r)}")
    if outcome.mode == "dry_run":
        lines.append("  dry run   nothing written, no alerts sent")
    elif outcome.export is not None:
        e = outcome.export
        lines.append(
            f"  bundles   {opts.web_out}: {e.get('files_written', 0)} written, "
            f"{e.get('files_unchanged', 0)} unchanged, {e.get('files_removed', 0)} removed"
        )
        lines.append(f"  state     {opts.data_dir}")
    return "\n".join(lines)


def _format_seed_summary(outcome: RunOutcome) -> str:
    s = outcome.seed or {}
    opts = outcome.options
    if outcome.exit_code != EXIT_OK or not s:
        return f"SkyWatch seed-demo failed: {outcome.error}"
    cov = s.get("coverage") or {}
    tiers = s.get("tiers") or {}
    exp = s.get("export") or {}
    lines = [
        f"SkyWatch demo data seeded for {s.get('now')} (seed {s.get('seed')}, {s.get('days')} days, {s.get('telemetry_runs')} runs)",
        "  routes    {wf}/{rt} with fares, {v} verified, {w} warming; baseline maturity {m}%".format(
            wf=cov.get("routes_with_fares", 0),
            rt=cov.get("routes_total", 0),
            v=cov.get("routes_verified", 0),
            w=cov.get("routes_warming", 0),
            m=s.get("baseline_maturity_pct", 0.0),
        ),
        "  nations   {l} live, {w} warming up, {n} no data of {t}".format(
            l=cov.get("live", 0), w=cov.get("warming_up", 0), n=cov.get("no_data", 0), t=cov.get("nations_total", 0)
        ),
        "  tiers     " + ", ".join(f"{k} {v}" for k, v in tiers.items()),
        f"  bundles   {s.get('web_out')}: {exp.get('files_written', 0)} written, "
        f"{exp.get('files_unchanged', 0)} unchanged, {exp.get('files_removed', 0)} removed",
        f"  state     {opts.data_dir if opts else s.get('data_dir')} (demo only; live data/ untouched)",
        "  next      cd web && npm run dev",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------- entry points
def execute(
    opts: RunOptions,
    *,
    env: Mapping[str, str] | None = None,
    transport: Any = None,
    notifier: Any = None,
    sleep: SleepFn | None = None,
    clock: ClockFn | None = None,
) -> RunOutcome:
    if opts.mode == "reset":
        return reset_history(opts)
    try:
        settings = load_settings(opts.settings_path, env=env)
    except Exception as exc:
        log.error("cannot load settings: %s", exc)
        return RunOutcome(EXIT_ERROR, opts.mode, options=opts, error=f"{type(exc).__name__}: {exc}")
    if opts.mode == "demo":
        return run_seed_demo(opts, settings)
    return run_pipeline(opts, settings, env=env, transport=transport, notifier=notifier, sleep=sleep, clock=clock)


def cli(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    transport: Any = None,
    notifier: Any = None,
    sleep: SleepFn | None = None,
    clock: ClockFn | None = None,
) -> RunOutcome:
    """Parse ``argv`` and run. Test hooks: ``env`` (instead of os.environ), ``transport`` (httpx),
    ``notifier`` (engine.Notifier; also enables alerts in --mock-api), ``sleep`` / ``clock``."""
    parser = build_parser()
    try:
        ns = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:  # --help, or an argparse usage error (already printed)
        code = exc.code if isinstance(exc.code, int) else EXIT_USAGE
        return RunOutcome(code, "usage")
    configure_logging(ns.log_level)
    try:
        opts = resolve_options(ns)
    except UsageError as exc:
        log.error("%s", exc)
        return RunOutcome(EXIT_USAGE, "usage", error=str(exc))
    return execute(opts, env=env, transport=transport, notifier=notifier, sleep=sleep, clock=clock)


def main(argv: Sequence[str] | None = None, **hooks: Any) -> int:
    outcome = cli(argv, **hooks)
    summary = format_summary(outcome)
    if summary:
        print(summary, flush=True)
    return outcome.exit_code


if __name__ == "__main__":
    sys.exit(main())
