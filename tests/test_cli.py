"""CLI: argument parsing, mode guards, --reset-history and --dry-run (ARCHITECTURE.md §11).

Every test uses temporary state / bundle dirs; nothing here may touch the live ``data/`` dir.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
import sys
from pathlib import Path

import pytest

from skywatch import run as cli_mod
from skywatch.catalog import load_catalog
from skywatch.config import Secrets, load_settings
from skywatch.demo.mock_api import mock_transport
from skywatch.paths import DATA_DIR, DEMO_DATA_DIR, ROOT, WEB_DATA_DIR, state_paths
from skywatch.run import EXIT_OK, EXIT_USAGE, UsageError, build_parser, cli, resolve_options

NOW = "2026-11-20T06:07:00Z"
STATE_FILES = ("history/route_baselines.json", "state/snapshots.json", "state/scan_state.json", "alerts_sent.json", "telemetry.json")


def opts(*argv: str) -> cli_mod.RunOptions:
    return resolve_options(build_parser().parse_args(list(argv)))


def tree(root: Path) -> dict[str, tuple[int, str]]:
    """{relative path: (mtime_ns, sha256)} for every file under root."""
    if not root.exists():
        return {}
    return {
        str(p.relative_to(root)): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def write_state(root: Path, mode: str, names: tuple[str, ...] = STATE_FILES) -> list[Path]:
    paths = []
    for name in names:
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"schema_version": 1, "mode": mode, "updated_at": NOW}) + "\n", encoding="utf-8")
        paths.append(p)
    return paths


# ---------------------------------------------------------------- parsing & defaults
def test_default_is_live_with_live_dirs() -> None:
    o = opts()
    assert o.mode == "live"
    assert o.data_dir == DATA_DIR
    assert o.web_out == WEB_DATA_DIR
    assert o.send_alerts is True
    assert o.now is None


@pytest.mark.parametrize(
    ("flag", "mode", "data_dir"),
    [
        ("--dry-run", "dry_run", DATA_DIR),
        ("--mock-api", "mock", DEMO_DATA_DIR / "mock"),
        ("--seed-demo", "demo", DEMO_DATA_DIR / "seed"),
    ],
)
def test_mode_defaults(flag: str, mode: str, data_dir: Path) -> None:
    o = opts(flag)
    assert o.mode == mode
    assert o.data_dir == data_dir
    assert o.web_out == WEB_DATA_DIR


def test_all_flags_parse(tmp_path: Path) -> None:
    settings = tmp_path / "s.yaml"
    settings.write_text((ROOT / "config" / "settings.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    o = opts(
        "--seed-demo",
        "--no-alerts",
        "--data-dir", str(tmp_path / "state"),
        "--web-data-dir", str(tmp_path / "web"),
        "--now", "2026-11-29T18:00:07+00:00",
        "--settings", str(settings),
        "--seed", "42",
        "--demo-days", "20",
        "--demo-runs", "12",
        "--log-level", "debug",
    )  # fmt: skip
    assert (o.mode, o.seed, o.demo_days, o.demo_runs, o.send_alerts) == ("demo", 42, 20, 12, False)
    assert o.data_dir == tmp_path / "state" and o.web_out == tmp_path / "web"
    assert o.now is not None and o.now.isoformat() == "2026-11-29T18:00:07+00:00"
    assert o.settings_path == settings
    assert (o.demo_days, o.demo_runs) == (20, 12)
    assert opts("--seed-demo").demo_days == 45 and opts("--seed-demo").demo_runs == 30


def test_reset_defaults() -> None:
    assert opts("--reset-history").data_dir == DATA_DIR
    assert opts("--reset-history", "--demo").data_dir == DEMO_DATA_DIR
    o = opts("--reset-history", "--demo", "--yes")
    assert (o.mode, o.reset_demo, o.yes) == ("reset", True, True)


@pytest.mark.parametrize(
    "argv",
    [
        ["--dry-run", "--mock-api"],
        ["--seed-demo", "--reset-history"],
        ["--mock-api", "--seed-demo"],
        ["--log-level", "LOUD"],
        ["--demo-days", "x", "--seed-demo"],
        ["--unknown-flag"],
    ],
)
def test_argparse_errors_exit_2(argv: list[str]) -> None:
    assert cli(argv).exit_code == EXIT_USAGE


@pytest.mark.parametrize(
    ("argv", "needle"),
    [
        (["--demo"], "--seed-demo"),
        (["--yes"], "--reset-history"),
        (["--demo-days", "10"], "--seed-demo"),
        (["--demo-runs", "10", "--mock-api"], "--seed-demo"),
        (["--seed", "3"], "--seed"),
        (["--seed-demo", "--demo-days", "0"], "--demo-days"),
        (["--seed-demo", "--demo-runs", "61"], "--demo-runs"),
        (["--now", "yesterday"], "--now"),
        (["--settings", "/nonexistent/settings.yaml"], "--settings"),
    ],
)
def test_invalid_combinations(argv: list[str], needle: str) -> None:
    with pytest.raises(UsageError, match=re.escape(needle)):
        opts(*argv)
    assert cli(argv).exit_code == EXIT_USAGE


def test_help_via_subprocess() -> None:
    for module in ("skywatch.run", "skywatch"):
        proc = subprocess.run([sys.executable, "-m", module, "--help"], capture_output=True, text=True, cwd=ROOT, timeout=60)
        assert proc.returncode == 0, proc.stderr
        for flag in ("--dry-run", "--mock-api", "--seed-demo", "--reset-history", "--no-alerts", "--web-data-dir", "--demo-runs"):
            assert flag in proc.stdout


# ---------------------------------------------------------------- guards
@pytest.mark.parametrize("flag", ["--mock-api", "--seed-demo"])
def test_non_live_modes_refuse_live_data_dir(flag: str) -> None:
    before = tree(DATA_DIR)
    for bad in (DATA_DIR, DATA_DIR / "history", DATA_DIR / "state", DATA_DIR / ".." / "data"):
        with pytest.raises(UsageError, match="live"):
            opts(flag, "--data-dir", str(bad))
        assert cli([flag, "--data-dir", str(bad)]).exit_code == EXIT_USAGE
    assert tree(DATA_DIR) == before


def test_non_live_modes_accept_demo_subdirs(tmp_path: Path) -> None:
    assert opts("--mock-api", "--data-dir", str(DEMO_DATA_DIR / "custom")).data_dir == DEMO_DATA_DIR / "custom"
    assert opts("--seed-demo", "--data-dir", str(tmp_path)).data_dir == tmp_path
    with pytest.raises(UsageError):
        opts("--reset-history", "--demo", "--data-dir", str(DATA_DIR))


def test_live_run_refuses_non_live_state(tmp_path: Path) -> None:
    state, web = tmp_path / "state", tmp_path / "web"
    write_state(state, "demo", ("telemetry.json",))
    before = tree(state)
    outcome = cli(["--now", NOW, "--data-dir", str(state), "--web-data-dir", str(web)], env={})
    assert outcome.exit_code == EXIT_USAGE
    assert "demo-pollution guard" in (outcome.error or "")
    assert tree(state) == before
    assert not web.exists()


def test_mock_run_refuses_demo_state(tmp_path: Path) -> None:
    state, web = tmp_path / "mock", tmp_path / "web"
    write_state(state, "demo", ("history/route_baselines.json",))
    outcome = cli(["--mock-api", "--now", NOW, "--data-dir", str(state), "--web-data-dir", str(web)])
    assert outcome.exit_code == EXIT_USAGE
    assert not web.exists()


def test_corrupt_state_is_refused(tmp_path: Path) -> None:
    state = tmp_path / "state"
    (state / "state").mkdir(parents=True)
    (state / "state" / "snapshots.json").write_text("{not json", encoding="utf-8")
    outcome = cli(["--now", NOW, "--data-dir", str(state), "--web-data-dir", str(tmp_path / "web")], env={})
    assert outcome.exit_code == EXIT_USAGE
    assert "not valid JSON" in (outcome.error or "")


# ---------------------------------------------------------------- --reset-history
def test_reset_requires_yes(tmp_path: Path) -> None:
    files = write_state(tmp_path, "live")
    outcome = cli(["--reset-history", "--data-dir", str(tmp_path)])
    assert outcome.exit_code == EXIT_USAGE
    assert all(p.exists() for p in files)


def test_reset_deletes_state_files_only(tmp_path: Path) -> None:
    files = write_state(tmp_path, "live")
    keep = tmp_path / "cache" / "keep.json"
    keep.parent.mkdir()
    keep.write_text("{}", encoding="utf-8")
    web = tmp_path / "web" / "summary.json"
    web.parent.mkdir()
    web.write_text("{}", encoding="utf-8")
    outcome = cli(["--reset-history", "--yes", "--data-dir", str(tmp_path), "--web-data-dir", str(web.parent)])
    assert outcome.exit_code == EXIT_OK
    assert sorted(outcome.deleted) == sorted(files)
    assert not any(p.exists() for p in files)
    assert keep.exists() and web.exists(), "only state files may be deleted; bundles are left alone"
    # Idempotent: a second reset finds nothing and still succeeds.
    assert cli(["--reset-history", "--yes", "--data-dir", str(tmp_path)]).exit_code == EXIT_OK


def test_reset_demo_is_recursive(tmp_path: Path) -> None:
    demo = tmp_path / "demo"
    seeded = write_state(demo / "seed", "demo")
    mocked = write_state(demo / "mock", "mock")
    outcome = cli(["--reset-history", "--demo", "--yes", "--data-dir", str(demo)])
    assert outcome.exit_code == EXIT_OK
    assert sorted(outcome.deleted) == sorted(seeded + mocked)
    assert not any(p.exists() for p in seeded + mocked)


# ---------------------------------------------------------------- logging
def test_secret_values_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    secrets = Secrets.from_env(
        {
            "TRAVELPAYOUTS_TOKEN": "tp-SECRET-1",
            "TELEGRAM_BOT_TOKEN": "tg-SECRET-2",
            "SMTP_HOST": "smtp.example.com",
            "SMTP_PASS": "smtp-SECRET-3",
        }
    )
    with caplog.at_level(logging.INFO, logger="skywatch"):
        cli_mod.log_secret_presence(secrets, mode="live")
    text = caplog.text
    assert "TRAVELPAYOUTS_TOKEN=set" in text and "SERPAPI_KEY=missing" in text
    assert "TELEGRAM_CHAT_ID is missing" in text
    for value in ("tp-SECRET-1", "tg-SECRET-2", "smtp-SECRET-3", "smtp.example.com"):
        assert value not in text


# ---------------------------------------------------------------- --dry-run
def test_dry_run_writes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    settings, catalog = load_settings(), load_catalog()
    state, web = tmp_path / "state", tmp_path / "web"
    env = {"TRAVELPAYOUTS_TOKEN": "fake-token-for-mock"}

    # Day 1: a normal live run (mock transport) creates live state + bundles in tmp dirs.
    first = cli(
        ["--now", NOW, "--data-dir", str(state), "--web-data-dir", str(web), "--no-alerts"],
        env=env,
        transport=mock_transport(catalog, settings, now=cli_mod.parse_iso(NOW)),
    )
    assert first.exit_code == EXIT_OK, first.error
    assert (web / "summary.json").exists() and state_paths(state).telemetry.exists()
    state_before, web_before = tree(state), tree(web)

    # Day 2: --dry-run fetches and scores but must not write a single byte anywhere.
    day2 = "2026-11-21T06:07:00Z"
    capsys.readouterr()
    dry = cli(
        ["--dry-run", "--now", day2, "--data-dir", str(state), "--web-data-dir", str(web)],
        env=env,
        transport=mock_transport(catalog, settings, now=cli_mod.parse_iso(day2)),
    )
    assert dry.exit_code == EXIT_OK, dry.error
    assert dry.ingest is not None and len(dry.ingest.fares) > 0, "dry run should still fetch"
    assert dry.engine is not None and dry.export is None
    assert set(dry.engine.alert_channels.values()) == {"disabled"}
    assert tree(state) == state_before
    assert tree(web) == web_before
    summary = cli_mod.format_summary(dry)
    assert "dry run" in summary and "nothing written" in summary


def test_dry_run_on_empty_dirs_creates_nothing(tmp_path: Path) -> None:
    state, web = tmp_path / "state", tmp_path / "web"
    outcome = cli(["--dry-run", "--now", NOW, "--data-dir", str(state), "--web-data-dir", str(web)], env={})
    assert outcome.exit_code == EXIT_OK
    assert outcome.telemetry is not None  # finalized for the summary, but never saved
    assert not state.exists() and not web.exists()
