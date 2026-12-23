"""The command line (ARCHITECTURE.md §2, §11): flags and their conflicts, settings errors, the gate in a run, the
GITHUB_OUTPUT file, the state check, --reset-history, and the printed summary.

Every run writes under tmp_path, gets its own env and an explicit --now, and sends nothing: the live guard stays
closed, or the in-process fake source answers. How a run degrades and fails is tested in test_graceful_degradation.py.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from skywatch import run as run_mod
from skywatch.models import LookupRecord, Outcome
from skywatch.paths import DATA_DIR, DEMO_DATA_DIR, ROOT, WEB_DATA_DIR, state_paths, web_paths
from skywatch.run import (
    EXIT_ERROR,
    EXIT_OK,
    EXIT_USAGE,
    GateDecision,
    RunOptions,
    RunOutcome,
    UsageError,
    build_parser,
    check_state_files,
    cli,
    format_summary,
    main,
    resolve_options,
    write_github_output,
)
from skywatch.telemetry import TelemetryRecorder
from skywatch.timeutil import parse_iso
from tests.fixtures.core import TEST_SETTINGS_PATH, make_settings
from tests.fixtures.engine.factory import telemetry_doc_fixture

NOW = "2026-12-22T07:17:42Z"
NOT_DUE = "2026-12-22T12:17:05Z"  # five hours after a run at NOW
DUE = "2026-12-22T12:47:42Z"  # 5 h 30 min after it


def opts(*argv: str) -> RunOptions:
    return resolve_options(build_parser().parse_args(list(argv)))


def dirs(root: Path, now: str = NOW) -> list[str]:
    """The flags that send everything a run writes to `root`."""
    return ["--data-dir", str(root / "data"), "--web-data-dir", str(root / "web"), "--now", now]


def files(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def stats(root: Path) -> dict[str, tuple[int, int]]:
    """Time of the last change and size of every file: equal before and after means that nothing was written."""
    return {str(path): (path.stat().st_mtime_ns, path.stat().st_size) for path in root.rglob("*") if path.is_file()}


def write(path: Path, content: dict[str, Any] | str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return path


def envelope(mode: str = "live", schema_version: int = 2, **payload: Any) -> dict[str, Any]:
    return {"schema_version": schema_version, "mode": mode, "updated_at": NOW, **payload}


def counting_doc() -> dict[str, Any]:
    """A live telemetry document with one run at NOW that counts for the gate."""
    run = {"run_id": NOW, "started_at": NOW, "mode": "live", "by_provider": {"kiwi": {"status": "ok"}}}
    return {"schema_version": 2, "mode": "live", "runs": [run]}


def forbidden(what: str) -> Any:
    def fail(*args: Any, **kwargs: Any) -> None:
        raise AssertionError(what)

    return fail


@pytest.fixture(autouse=True)
def nothing_outside_the_test_changes() -> Iterator[None]:
    before = [stats(root) for root in (DATA_DIR, WEB_DATA_DIR)]
    level = logging.getLogger("skywatch").level
    yield
    logging.getLogger("skywatch").setLevel(level)
    assert [stats(root) for root in (DATA_DIR, WEB_DATA_DIR)] == before


# ---- flags -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "modes",
    [
        ("--dry-run", "--mock-api"),
        ("--mock-api", "--seed-demo"),
        ("--seed-demo", "--reset-history"),
        ("--dry-run", "--reset-history"),
    ],
)
def test_the_modes_exclude_each_other(tmp_path: Path, modes: tuple[str, str]) -> None:
    outcome = cli([*modes, "--data-dir", str(tmp_path / "data")], env={})

    assert (outcome.exit_code, outcome.mode) == (EXIT_USAGE, "usage")
    assert files(tmp_path) == {}


LIVE, DRY, MOCK, DEMO, RESET = (), ("--dry-run",), ("--mock-api",), ("--seed-demo",), ("--reset-history", "--yes")


@pytest.mark.parametrize(
    ("flag", "wrong_modes", "allowed"),
    [
        (("--if-due",), (MOCK, DEMO, RESET), "a live run and --dry-run"),
        (("--no-alerts",), (MOCK, DEMO, RESET), "a live run and --dry-run"),
        (("--web-data-dir", "web"), (DRY, RESET), "a live run, --mock-api and --seed-demo"),
        (("--now", NOW), (RESET,), "a live run, --dry-run, --mock-api and --seed-demo"),
        (("--seed", "0"), (LIVE, DRY, RESET), "--mock-api and --seed-demo"),
        (("--mock-profile", "mixed"), (LIVE, DRY, DEMO, RESET), "--mock-api"),
        (("--demo-days", "10"), (LIVE, DRY, MOCK, RESET), "--seed-demo"),
        (("--demo-runs-per-day", "2"), (LIVE, DRY, MOCK, RESET), "--seed-demo"),
        (("--demo",), (LIVE, DRY, MOCK, DEMO), "--reset-history"),
        (("--yes",), (LIVE, DRY, MOCK, DEMO), "--reset-history"),
    ],
    ids=lambda value: value[0] if isinstance(value, tuple) and value and isinstance(value[0], str) else "",
)
def test_a_flag_outside_its_modes_is_refused(
    flag: tuple[str, ...], wrong_modes: tuple[tuple[str, ...], ...], allowed: str
) -> None:
    for mode in wrong_modes:
        name = mode[0] if mode else "a live run"
        with pytest.raises(UsageError) as refused:
            opts(*mode, *flag)
        assert str(refused.value) == f"{flag[0]} does not apply to {name}; it applies to {allowed}"


@pytest.mark.parametrize("flag", ["--no-alerts", "--if-due"])
def test_a_refused_flag_ends_with_exit_2_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture, flag: str
) -> None:
    code = main(["--mock-api", flag, *dirs(tmp_path)], env={"GITHUB_OUTPUT": str(tmp_path / "github_output")})

    assert code == EXIT_USAGE
    assert files(tmp_path) == {}
    assert capsys.readouterr().out == ""
    assert f"{flag} does not apply to --mock-api" in caplog.text


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--seed-demo", "--demo-days", "0"], "--demo-days takes 1 to 120, not 0"),
        (["--seed-demo", "--demo-days", "121"], "--demo-days takes 1 to 120, not 121"),
        (["--seed-demo", "--demo-runs-per-day", "0"], "--demo-runs-per-day takes 1 to 6, not 0"),
        (["--seed-demo", "--demo-runs-per-day", "7"], "--demo-runs-per-day takes 1 to 6, not 7"),
        (["--mock-api", "--mock-profile", "stormy"], "--mock-profile takes mixed, generous or closed, not 'stormy'"),
        (["--now", "yesterday"], "--now: 'yesterday' is not an ISO-8601 time"),
        (["--now", "2026-13-08T07:17:42Z"], "--now: '2026-13-08T07:17:42Z' is not an ISO-8601 time"),
        (["--settings", "no/such/file.yaml"], "--settings: there is no file no/such/file.yaml"),
    ],
)
def test_a_bad_value_is_refused(argv: list[str], message: str) -> None:
    with pytest.raises(UsageError) as refused:
        opts(*argv)
    assert str(refused.value) == message


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["--if-due", "--no-alerts"], {"mode": "live", "if_due": True, "send_alerts": False}),
        (["--dry-run", "--if-due", "--no-alerts"], {"mode": "dry_run", "if_due": True, "send_alerts": False}),
        (["--mock-api", "--mock-profile", "closed", "--seed", "3"], {"mock_profile": "closed", "seed": 3}),
        (["--mock-api", "--mock-profile", "generous"], {"mode": "mock", "mock_profile": "generous"}),
        (["--seed-demo", "--demo-days", "120", "--demo-runs-per-day", "6"], {"demo_days": 120, "demo_runs_per_day": 6}),
        (["--seed-demo", "--demo-days", "1", "--demo-runs-per-day", "1"], {"demo_days": 1, "demo_runs_per_day": 1}),
        (["--reset-history", "--demo", "--yes"], {"mode": "reset", "reset_demo": True, "yes": True}),
        (["--log-level", "debug"], {"log_level": "DEBUG"}),
        (["--now", "2026-12-22T08:17:42.654321+01:00"], {"now": datetime(2026, 12, 22, 7, 17, 42, tzinfo=UTC)}),
    ],
)
def test_accepted_flags(argv: list[str], expected: dict[str, Any]) -> None:
    options = opts(*argv)

    assert {name: getattr(options, name) for name in expected} == expected


def test_the_defaults_of_each_mode() -> None:
    assert opts() == RunOptions(
        mode="live",
        data_dir=ROOT / "data",
        web_out=ROOT / "web" / "public" / "data",
        now=None,
        settings_path=None,
        send_alerts=True,
        if_due=False,
        seed=None,
        mock_profile="mixed",
        demo_days=45,
        demo_runs_per_day=3,
        reset_demo=False,
        yes=False,
        log_level="INFO",
    )
    assert {argv: opts(*argv).data_dir.relative_to(ROOT).as_posix() for argv in (DRY, MOCK, DEMO, RESET)} == {
        DRY: "data",
        MOCK: "data/demo/mock",
        DEMO: "data/demo/seed",
        RESET: "data",
    }
    assert opts(*RESET, "--demo").data_dir == ROOT / "data" / "demo"


@pytest.mark.parametrize(
    "argv", [["--seed-demo", "--demo-runs", "5"], ["--dry"], ["--log-level", "loud"], ["--colour"], ["now"]]
)
def test_unknown_and_shortened_flags_are_refused(tmp_path: Path, argv: list[str]) -> None:
    assert cli([*argv, *dirs(tmp_path)], env={}).exit_code == EXIT_USAGE
    assert files(tmp_path) == {}


@pytest.mark.parametrize("mode", [MOCK, DEMO, (*RESET, "--demo")], ids=["mock", "demo", "reset demo"])
def test_only_live_modes_may_use_the_live_data_directory(tmp_path: Path, mode: tuple[str, ...]) -> None:
    for live in (DATA_DIR, DATA_DIR / "state", DATA_DIR / "demo" / ".." / "history"):
        with pytest.raises(UsageError, match="refuses the state root") as refused:
            opts(*mode, "--data-dir", str(live))
        assert str(live) in str(refused.value)
    for other in (DEMO_DATA_DIR / "elsewhere", tmp_path):
        assert opts(*mode, "--data-dir", str(other)).data_dir == other
    assert opts("--dry-run", "--data-dir", str(DATA_DIR)).data_dir == DATA_DIR


@pytest.mark.parametrize("module", ["skywatch.run", "skywatch"])
def test_help(module: str) -> None:
    done = subprocess.run(
        [sys.executable, "-m", module, "--help"], cwd=ROOT, capture_output=True, text=True, timeout=120, check=False
    )

    assert done.returncode == EXIT_OK, done.stderr
    assert done.stdout.startswith("usage: python -m skywatch.run")
    named = set(re.findall(r"--[a-z-]+", done.stdout))
    assert named >= {"--dry-run", "--mock-api", "--seed-demo", "--reset-history", "--if-due", "--no-alerts", "--now"}
    assert "SkyWatch live run" not in done.stdout


# ---- settings ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [LIVE, MOCK, DEMO], ids=["live", "mock", "demo"])
@pytest.mark.parametrize(
    ("old", "new", "named"),
    [
        ("max_error_streak: 5", "max_error_streak: 0", "kiwi.max_error_streak"),
        ("last_day: 2027-07-16", "last_day: 2027-06-31", "2027-06-31"),
        ("origins: [EWR,", "origins: [[EWR,", "settings.yaml"),  # broken YAML
    ],
    ids=["a value out of range", "an impossible date", "broken YAML"],
)
def test_a_settings_error_ends_the_run_with_exit_1_and_names_the_problem(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, mode: tuple[str, ...], old: str, new: str, named: str
) -> None:
    text = TEST_SETTINGS_PATH.read_text(encoding="utf-8")
    assert old in text
    settings = write(tmp_path / "settings.yaml", text.replace(old, new))

    outcome = cli([*mode, "--settings", str(settings), *dirs(tmp_path)], env={"GITHUB_OUTPUT": str(tmp_path / "out")})

    assert outcome.exit_code == EXIT_ERROR
    assert outcome.error is not None and outcome.error.startswith("ConfigError: ") and named in outcome.error
    assert named in caplog.text
    assert list(files(tmp_path)) == ["settings.yaml"]
    assert format_summary(outcome) in ("", f"SkyWatch demo seed failed: {outcome.error}")


@pytest.mark.parametrize(
    ("mode", "recorded"), [(LIVE, True), (MOCK, True), (DEMO, False)], ids=["live", "mock", "demo"]
)
@pytest.mark.parametrize(
    ("old", "new", "named"),
    [
        ("self_transfer: [BWN,", "self_transfer: [BWN, XYZ,", "XYZ"),
        ("DCA", "LGA", "LGA"),  # in origins, home_areas and trips.class_day_from_hour
    ],
    ids=["an unknown city", "another home airport"],
)
def test_settings_that_do_not_fit_the_catalog_end_the_run_with_exit_1(
    tmp_path: Path, mode: tuple[str, ...], recorded: bool, old: str, new: str, named: str
) -> None:
    text = TEST_SETTINGS_PATH.read_text(encoding="utf-8")
    assert old in text
    settings = write(tmp_path / "settings.yaml", text.replace(old, new))

    outcome = cli([*mode, "--settings", str(settings), *dirs(tmp_path)], env={})

    assert outcome.exit_code == EXIT_ERROR
    assert outcome.error is not None and outcome.error.startswith("CatalogError: ") and named in outcome.error
    written = files(tmp_path)
    assert set(written) == {"settings.yaml", *(["data/telemetry.json"] if recorded else [])}
    if recorded:
        doc = json.loads(written["data/telemetry.json"])
        assert doc["health"]["reasons"][0] == f"internal error: {outcome.error}"


def test_the_alert_secrets_are_read_and_never_logged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    env = {"TELEGRAM_BOT_TOKEN": "123456:test-token", "TELEGRAM_CHAT_ID": "987654321"}

    assert main(["--log-level", "DEBUG", *dirs(tmp_path)], env=env) == EXIT_OK

    assert "(telegram skipped, email not_configured)" in capsys.readouterr().out  # there was nothing to send
    assert "TELEGRAM_BOT_TOKEN set" in caplog.text
    assert not [value for value in env.values() if value in caplog.text]


# ---- the gate and GITHUB_OUTPUT ------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [LIVE, DRY], ids=["live", "dry run"])
def test_a_run_that_is_not_due_prints_one_line_and_reads_only_the_telemetry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, mode: tuple[str, ...]
) -> None:
    data, out = tmp_path / "data", write(tmp_path / "github_output", "other=1\n")
    write(state_paths(data).telemetry, counting_doc())
    write(state_paths(data).offers, "{")  # the state check would refuse it
    before = stats(data)
    monkeypatch.setattr(run_mod, "Secrets", SimpleNamespace(from_env=forbidden("it reads no secret")))
    monkeypatch.setattr(run_mod, "check_state_files", forbidden("it checks no state file"))
    monkeypatch.setattr(run_mod, "load_validated_catalog", forbidden("it loads no catalog"))

    code = main([*mode, "--if-due", "--data-dir", str(data), "--now", NOT_DUE], env={"GITHUB_OUTPUT": str(out)})

    assert code == EXIT_OK
    assert capsys.readouterr().out == (
        "SkyWatch gate: not due; newest run that counts started 2026-12-22T07:17:42Z, "
        "due from 2026-12-22T12:47:42Z (now 2026-12-22T12:17:05Z)\n"
    )
    assert out.read_text(encoding="utf-8") == "other=1\nran=false\n"
    assert stats(data) == before


def test_a_due_run_writes_ran_true_before_it_asks_the_source(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "github_output"
    write(state_paths(tmp_path / "data").telemetry, counting_doc())
    seen: list[str] = []
    ingestion = run_mod.run_ingestion
    monkeypatch.setattr(
        run_mod, "run_ingestion", lambda *args, **kwargs: seen.append(out.read_text()) or ingestion(*args, **kwargs)
    )

    code = main(["--if-due", *dirs(tmp_path, DUE)], env={"GITHUB_OUTPUT": str(out)})

    lines = capsys.readouterr().out.splitlines()
    assert code == EXIT_OK
    assert (seen, out.read_text()) == (["ran=true\n"], "ran=true\n")
    assert lines[0] == (
        "SkyWatch gate: due; newest run that counts started 2026-12-22T07:17:42Z, due from 2026-12-22T12:47:42Z"
    )
    assert lines[1] == f"SkyWatch live run {DUE}: health HEALTHY"


def test_the_first_run_is_due_and_the_next_hourly_trigger_is_not(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    printed = []
    for now in ("2026-12-22T07:17:42Z", "2026-12-22T08:17:20Z", "2026-12-22T13:17:05Z"):
        assert main(["--if-due", *dirs(tmp_path, now)], env={}) == EXIT_OK
        printed.append(capsys.readouterr().out.splitlines()[0])

    assert printed == [
        "SkyWatch gate: due; no live run that counts",
        "SkyWatch gate: not due; newest run that counts started 2026-12-22T07:17:42Z, "
        "due from 2026-12-22T12:47:42Z (now 2026-12-22T08:17:20Z)",
        "SkyWatch gate: due; newest run that counts started 2026-12-22T07:17:42Z, due from 2026-12-22T12:47:42Z",
    ]
    runs = json.loads(state_paths(tmp_path / "data").telemetry.read_bytes())["runs"]
    assert [run["run_id"] for run in runs] == ["2026-12-22T07:17:42Z", "2026-12-22T13:17:05Z"]


def test_a_run_without_if_due_never_asks_the_gate(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "github_output"
    write(state_paths(tmp_path / "data").telemetry, counting_doc())

    assert main(dirs(tmp_path, NOT_DUE), env={"GITHUB_OUTPUT": str(out)}) == EXIT_OK
    assert out.read_text() == "ran=true\n"
    assert capsys.readouterr().out.startswith(f"SkyWatch live run {NOT_DUE}: health ")


def test_a_dry_run_writes_no_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "github_output"

    code = main(
        ["--dry-run", "--no-alerts", "--data-dir", str(tmp_path / "data"), "--now", NOW],
        env={"GITHUB_OUTPUT": str(out)},
    )

    assert code == EXIT_OK
    assert files(tmp_path) == {"github_output": b"ran=true\n"}
    # The live guard is closed, so nothing was sent.
    assert capsys.readouterr().out.splitlines() == [
        f"SkyWatch dry_run run {NOW}: health HEALTHY",
        "  kiwi: disabled, stopped on disabled after 0 requests in 0.0 s",
        "  searches: 0 found a price, 0 found nothing that fits, 0 invalid, 0 errors; 0 were follow-ups; "
        "0 trips checked, 0 with a price",
        "  trips: 363 total, 0 with a price (0 verified, 0 warming up), 363 never checked",
        "  deals: 0 candidates, 0 alerts (telegram disabled, email disabled)",
    ]


def test_without_github_output_nothing_is_appended() -> None:
    assert [write_github_output("ran", "true", env=env) for env in ({}, {"GITHUB_OUTPUT": ""})] == [False, False]


@pytest.mark.parametrize(
    ("argv", "now"), [([], NOW), (["--if-due"], NOT_DUE)], ids=["ran=true", "ran=false"]
)
def test_a_github_output_that_cannot_be_written_ends_the_run_with_exit_1(
    tmp_path: Path, argv: list[str], now: str
) -> None:
    write(state_paths(tmp_path / "data").telemetry, counting_doc())
    before = stats(tmp_path)

    outcome = cli([*argv, *dirs(tmp_path, now)], env={"GITHUB_OUTPUT": str(tmp_path)})  # a directory

    assert outcome.exit_code == EXIT_ERROR
    assert outcome.error is not None and "GITHUB_OUTPUT" in outcome.error
    assert outcome.telemetry is None
    assert stats(tmp_path) == before


# ---- the state check -----------------------------------------------------------------------------------------


def trip_record(**changes: Any) -> dict[str, Any]:
    record = {"query": "3f2a9c01b7de", "tried": NOW, "checked": NOW, "offers": [], **changes}
    return envelope(trips={"REK:long_weekend": record})


@pytest.mark.parametrize(
    ("name", "content"),
    [
        pytest.param("telemetry.json", {"schema_version": 2, "mode": "mock", "runs": []}, id="telemetry of a mock run"),
        pytest.param("telemetry.json", '{"schema_version": 2, "mode": "live", "ru', id="telemetry cut off"),
        pytest.param("alerts_sent.json", envelope(schema_version=1, entries=[]), id="ledger of schema 1"),
        pytest.param("history/trip_baselines.json", envelope(mode="demo", trips={}), id="baselines of a demo"),
        pytest.param("history/trip_baselines.json", envelope(trips=["REK:long_weekend"]), id="baselines as a list"),
        pytest.param("state/offers.json", "{", id="offers cut off"),
        pytest.param("state/offers.json", envelope(mode="mock", trips={}), id="offers of a mock run"),
        pytest.param("state/offers.json", trip_record(checked=DUE), id="offers answered after they were asked for"),
        pytest.param("state/offers.json", trip_record(seen=NOW), id="offers with an unknown key"),
    ],
)
def test_a_refused_state_file_gives_exit_2_and_stays_as_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, content: dict[str, Any] | str
) -> None:
    out = tmp_path / "github_output"
    path = write(tmp_path / "data" / name, content)
    before = stats(tmp_path)
    monkeypatch.setattr(run_mod, "load_validated_catalog", forbidden("the check comes before the catalog"))

    outcome = cli(dirs(tmp_path), env={"GITHUB_OUTPUT": str(out)})

    assert outcome.exit_code == EXIT_USAGE
    assert outcome.error is not None and str(path) in outcome.error
    assert out.read_text() == "ran=true\n"
    out.unlink()
    assert stats(tmp_path) == before
    assert format_summary(outcome) == ""


def test_the_command_in_the_message_of_the_state_check_helps(tmp_path: Path) -> None:
    write(state_paths(tmp_path / "data").offers, trip_record(checked=DUE))
    refused = cli(dirs(tmp_path), env={})
    assert refused.error is not None and "trips.REK:long_weekend" in refused.error

    command = refused.error.partition("with: python -m skywatch.run ")[2]
    assert cli(command.split(" ")).exit_code == EXIT_OK

    assert cli(dirs(tmp_path), env={}).exit_code == EXIT_OK


def test_a_state_path_that_cannot_be_read_gives_exit_2(tmp_path: Path) -> None:
    path = state_paths(tmp_path / "data").alerts_ledger
    path.mkdir(parents=True)

    outcome = cli(dirs(tmp_path), env={})

    assert outcome.exit_code == EXIT_USAGE
    assert outcome.error is not None and str(path) in outcome.error


# ---- a mock run and a demo run ---------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def mock_run(tmp_path_factory: pytest.TempPathFactory) -> tuple[subprocess.CompletedProcess[str], Path]:
    """`python -m skywatch.run --mock-api` as a process of its own, with a GITHUB_OUTPUT that it must leave alone."""
    root = tmp_path_factory.mktemp("mock_run")
    argv = [sys.executable, "-m", "skywatch.run", "--mock-api", "--settings", str(TEST_SETTINGS_PATH), *dirs(root)]
    env = {"GITHUB_OUTPUT": str(root / "github_output"), "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True, timeout=120, check=False), root


def test_a_mock_run_prints_its_summary_and_writes_state_and_bundles(
    mock_run: tuple[subprocess.CompletedProcess[str], Path],
) -> None:
    done, root = mock_run

    assert done.returncode == EXIT_OK, done.stderr
    lines = done.stdout.splitlines()
    assert lines[0] == f"SkyWatch mock run {NOW}: health HEALTHY"
    assert re.fullmatch(r"  kiwi: ok, stopped on request_budget after 25[0-2] requests in \d{4}\.\d s", lines[1])
    assert [line.split(":")[0] for line in lines[2:]] == ["  searches", "  trips", "  deals", "  bundles"]
    assert lines[4] == "  deals: 0 candidates, 0 alerts (telegram disabled, email disabled)"
    assert lines[5] == "  bundles: 121 written, 0 unchanged, 0 removed"
    assert len(re.findall(r"request \d+: ", done.stderr)) == int(lines[1].split()[6])  # one line in the log for each
    assert "mcp.kiwi.com" not in done.stderr
    written = files(root)
    assert "github_output" not in written
    # There was nothing to alert, so there is no ledger yet.
    state = {"data/state/offers.json", "data/history/trip_baselines.json", "data/telemetry.json"}
    assert {name for name in written if name.startswith("data/")} - {"data/alerts_sent.json"} == state
    assert {json.loads(written[name])["mode"] for name in state} == {"mock"}
    assert json.loads(written["web/summary.json"])["generated_at"] == NOW


def test_an_equal_mock_run_writes_the_same_bytes(
    mock_run: tuple[subprocess.CompletedProcess[str], Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    done, root = mock_run

    assert main(["--mock-api", *dirs(tmp_path)], env={}) == EXIT_OK
    assert capsys.readouterr().out == done.stdout
    assert files(tmp_path) == files(root)

    assert main(["--mock-api", "--seed", "8", *dirs(tmp_path / "other seed")], env={}) == EXIT_OK
    assert files(tmp_path / "other seed")["data/state/offers.json"] != files(root)["data/state/offers.json"]


def test_a_mock_run_of_a_closed_source(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--mock-api", "--mock-profile", "closed", *dirs(tmp_path)], env={}) == EXIT_OK

    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"SkyWatch mock run {NOW}: health DEGRADED"
    assert re.fullmatch(r"  kiwi: blocked, stopped on http_block after 1 request in \d\.\d s", lines[1])


def test_the_state_of_a_mock_run_is_not_for_a_live_run(
    mock_run: tuple[subprocess.CompletedProcess[str], Path],
) -> None:
    data = mock_run[1] / "data"

    check_state_files(data, "mock")
    with pytest.raises(UsageError, match="--reset-history"):
        check_state_files(data, "live")
    check_state_files(data / "no such directory", "live")


def test_a_demo_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["--seed-demo", *dirs(tmp_path), "--demo-days", "2", "--demo-runs-per-day", "1"]

    code = main(argv, env={"GITHUB_OUTPUT": str(tmp_path / "github_output")})

    lines = capsys.readouterr().out.splitlines()
    written = files(tmp_path)
    assert code == EXIT_OK
    assert lines[0] == "SkyWatch demo seed: 2 replayed runs over 2 days"
    assert re.fullmatch(r"  trips: 363 total, 0 verified, \d+ warming up, \d+ without a price; 0 deals", lines[1])
    assert lines[2:] == ["  bundles: 121 written, 0 unchanged, 0 removed"]
    assert json.loads(written["web/summary.json"])["mode"] == "demo"
    telemetry = json.loads(written["data/telemetry.json"])
    assert (telemetry["mode"], len(telemetry["runs"])) == ("demo", 2)
    assert "github_output" not in written


def test_the_flags_of_a_demo_reach_it_and_a_failure_gives_exit_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict[str, Any] = {}

    def seed_demo(*args: Any, **kwargs: Any) -> None:
        seen.update(kwargs)
        raise RuntimeError("no history")

    monkeypatch.setattr("skywatch.demo.seed.seed_demo", seed_demo)
    argv = ["--seed-demo", "--seed", "5", "--demo-days", "3", "--demo-runs-per-day", "2", *dirs(tmp_path)]

    assert main(argv, env={}) == EXIT_ERROR
    assert capsys.readouterr().out == "SkyWatch demo seed failed: RuntimeError: no history\n"
    assert (seen["seed"], seen["days"], seen["runs_per_day"]) == (5, 3, 2)


# ---- --reset-history ------------------------------------------------------------------------------------------


def state_tree(root: Path, mode: str) -> list[Path]:
    return [write(path, envelope(mode=mode)) for path in state_paths(root).all()]


def test_a_reset_deletes_the_four_state_files_and_nothing_else(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = state_tree(tmp_path, "live")
    assert [path.relative_to(tmp_path).as_posix() for path in state] == [
        "state/offers.json",
        "history/trip_baselines.json",
        "alerts_sent.json",
        "telemetry.json",
    ]
    write(tmp_path / "state" / "other.json", "{}")
    write(tmp_path / "mock" / "telemetry.json", "{}")

    code = main(["--reset-history", "--yes", "--data-dir", str(tmp_path)])

    assert code == EXIT_OK
    assert sorted(capsys.readouterr().out.splitlines()) == sorted(map(str, state))
    assert sorted(files(tmp_path)) == ["mock/telemetry.json", "state/other.json"]
    assert main(["--reset-history", "--yes", "--data-dir", str(tmp_path)]) == EXIT_OK  # nothing is left to delete
    assert capsys.readouterr().out == ""


def test_a_reset_without_yes_deletes_nothing(tmp_path: Path) -> None:
    state_tree(tmp_path, "live")

    outcome = cli(["--reset-history", "--data-dir", str(tmp_path)])

    assert outcome.exit_code == EXIT_USAGE
    assert outcome.error is not None and "4 state files" in outcome.error and "--yes" in outcome.error
    assert (len(files(tmp_path)), format_summary(outcome)) == (4, "")


def test_a_demo_reset_deletes_the_state_of_the_mock_and_the_demo_but_no_bundle(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = state_tree(tmp_path / "mock", "mock") + state_tree(tmp_path / "seed", "demo")
    bundles = web_paths(tmp_path / "web")
    for path in (tmp_path / "seed" / "notes.txt", bundles.summary, bundles.telemetry, bundles.nation("IS")):
        write(path, "{}")

    code = main(["--reset-history", "--demo", "--yes", "--data-dir", str(tmp_path)])

    assert code == EXIT_OK
    assert sorted(capsys.readouterr().out.splitlines()) == sorted(map(str, state))
    left = ["seed/notes.txt", "web/nations/IS.json", "web/summary.json", "web/telemetry.json"]
    assert sorted(files(tmp_path)) == left


# ---- the summary ----------------------------------------------------------------------------------------------


def engine_view(coverage: dict[str, int], *, deals: int = 0, alerts: int = 0, email: str = "not_configured") -> Any:
    """The members of an EngineResult that the summary reads."""
    channels = {"telegram": "sent" if alerts else "not_configured", "email": email}
    return SimpleNamespace(coverage=coverage, deals=[None] * deals, alerts_sent=alerts, alert_channels=channels)


def outcome_of(doc: dict[str, Any], *, export: tuple[int, int, int] | None = (121, 0, 0), **changes: Any) -> RunOutcome:
    """The outcome of the live run that `doc` describes."""
    keys = ("files_written", "files_unchanged", "files_removed")
    fields: dict[str, Any] = {
        "exit_code": EXIT_OK,
        "mode": "live",
        "started_at": parse_iso(doc["current"]["started_at"]),
        "engine": engine_view(doc["coverage"]),
        "telemetry": doc,
        "export": None if export is None else dict(zip(keys, export)),
    }
    return RunOutcome(**{**fields, **changes})


def recorded(outcomes: dict[Outcome, int], follow_ups: int) -> list[LookupRecord]:
    """The two requests that open the session, then this many searches of each outcome, the first ones follow-ups."""
    kinds: list[Outcome | None] = [None, None, *(kind for kind, count in outcomes.items() for _ in range(count))]
    return [
        LookupRecord(number + 1, "kiwi", None, "", 2 <= number < 2 + follow_ups, kind, None, 200, 900, 0, 0, None, None)
        for number, kind in enumerate(kinds)
    ]


def test_the_summary_of_a_live_run() -> None:
    start = parse_iso("2026-12-22T07:17:42Z")
    rec = TelemetryRecorder(make_settings(), previous=None, started_at=start, mode="live")
    for record in recorded({"found": 118, "empty": 12}, follow_ups=6):
        rec.record_lookup(record)
    rec.set_provider_status("kiwi", "ok")
    rec.set_lookup_run(stop_reason="request_budget", loop_seconds=561.2, trips_checked=124, trips_priced=115)
    rec.set_freshness({"never_checked": 239})
    doc = rec.finalize(
        finished_at=start + timedelta(seconds=562),
        deals_found=0,
        alerts_sent=0,
        coverage={"trips_total": 363, "trips_with_fares": 115, "trips_verified": 0, "trips_warming": 115},
        baseline_maturity_pct=0.0,
    )

    assert format_summary(outcome_of(doc)).splitlines() == [
        "SkyWatch live run 2026-12-22T07:17:42Z: health HEALTHY",
        "  kiwi: ok, stopped on request_budget after 132 requests in 561.2 s",
        "  searches: 118 found a price, 12 found nothing that fits, 0 invalid, 0 errors; 6 were follow-ups; "
        "124 trips checked, 115 with a price",
        "  trips: 363 total, 115 with a price (0 verified, 115 warming up), 239 never checked",
        "  deals: 0 candidates, 0 alerts (telegram not_configured, email not_configured)",
        "  bundles: 121 written, 0 unchanged, 0 removed",
    ]


def test_the_gate_line_comes_before_the_summary() -> None:
    gate = GateDecision(due=True, now=parse_iso(NOW), last_counting_start=None, due_from=None)

    assert format_summary(outcome_of(telemetry_doc_fixture(), gate=gate)).splitlines()[:5] == [
        "SkyWatch gate: due; no live run that counts",
        "SkyWatch live run 2027-01-20T16:17:12Z: health HEALTHY",
        "  kiwi: ok, stopped on request_budget after 251 requests in 1099.8 s",
        "  searches: 162 found a price, 82 found nothing that fits, 1 invalid, 4 errors; 3 were follow-ups; "
        "132 trips checked, 102 with a price",
        "  trips: 363 total, 102 with a price (0 verified, 102 warming up), 226 never checked",
    ]


def test_a_count_of_one_takes_the_singular() -> None:
    doc = telemetry_doc_fixture()
    ones = dict.fromkeys(("found", "empty", "invalid", "errors", "follow_ups", "trips_checked", "trips_priced"), 1)
    doc["current"]["by_provider"]["kiwi"]["requests"]["total"] = 1
    doc["current"]["lookups"].update(ones, loop_seconds=1.0)
    doc["freshness"]["never_checked"] = 1
    coverage = dict.fromkeys(doc["coverage"], 1)
    engine = engine_view(coverage, deals=1, alerts=1, email="error")

    assert format_summary(outcome_of(doc, engine=engine, export=(1, 1, 1))).splitlines()[1:] == [
        "  kiwi: ok, stopped on request_budget after 1 request in 1.0 s",
        "  searches: 1 found a price, 1 found nothing that fits, 1 invalid, 1 error; 1 was a follow-up; "
        "1 trip checked, 1 with a price",
        "  trips: 1 total, 1 with a price (1 verified, 1 warming up), 1 never checked",
        "  deals: 1 candidate, 1 alert (telegram sent, email error)",
        "  bundles: 1 written, 1 unchanged, 1 removed",
    ]


def test_a_failed_run_prints_what_it_has() -> None:
    doc = telemetry_doc_fixture()
    doc["health"]["status"] = "ERROR"
    doc["current"]["by_provider"]["kiwi"]["status"] = "error"
    doc["current"]["lookups"]["stop_reason"] = None
    doc["freshness"] = None
    failed = outcome_of(doc, export=None, exit_code=EXIT_ERROR, error="KeyError: 'REK'")

    lines = format_summary(failed).splitlines()
    assert lines[0] == "SkyWatch live run 2027-01-20T16:17:12Z: health ERROR"
    assert lines[1] == "  kiwi: error, stopped on an exception after 251 requests in 1099.8 s"
    assert lines[3] == "  trips: 363 total, 102 with a price (0 verified, 102 warming up)"
    assert lines[4:] == [
        "  deals: 0 candidates, 0 alerts (telegram not_configured, email not_configured)",
        "  error: KeyError: 'REK'",
    ]

    failed.engine = None
    doc["current"]["by_provider"]["kiwi"]["requests"]["total"] = 0
    lines = format_summary(failed).splitlines()
    assert lines[1] == "  kiwi: error, the search loop did not run"
    assert [line.split(":")[0] for line in lines[1:]] == ["  kiwi", "  searches", "  error"]
    failed.telemetry = None
    assert format_summary(failed) == ""


def test_the_lines_of_a_demo() -> None:
    result = {"runs": 135, "trips_total": 363, "verified": 40, "warming_up": 80, "no_data": 243, "deals": 3}
    export = {"files_written": 121, "files_unchanged": 0, "files_removed": 0}
    demo = RunOutcome(EXIT_OK, "demo", options=opts("--seed-demo"), seed={**result, "export": export})

    assert format_summary(demo).splitlines() == [
        "SkyWatch demo seed: 135 replayed runs over 45 days",
        "  trips: 363 total, 40 verified, 80 warming up, 243 without a price; 3 deals",
        "  bundles: 121 written, 0 unchanged, 0 removed",
    ]

    demo.options = opts("--seed-demo", "--demo-days", "1")
    demo.seed = {**result, "runs": 1, "deals": 1, "export": export}
    lines = format_summary(demo).splitlines()
    assert lines[0] == "SkyWatch demo seed: 1 replayed run over 1 day"
    assert lines[1].endswith("; 1 deal")


def test_no_url_gets_into_the_log_of_httpx() -> None:
    cli(["--log-level", "DEBUG", "--reset-history", "--data-dir", "no/such/directory"])

    assert logging.getLogger("skywatch").level == logging.DEBUG
    assert {logging.getLogger(name).level for name in ("httpx", "httpcore")} == {logging.WARNING}
