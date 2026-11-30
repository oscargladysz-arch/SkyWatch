"""Graceful degradation (ARCHITECTURE.md §3.1, §11, §15).

Missing secrets never fail a run: the pipeline logs what is missing, reports `not_configured`,
exits 0 and still exports all 167 nations. Only internal errors exit 1, and only after an ERROR
run has been recorded and the bundles exported (best effort).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

import skywatch.engine as engine_mod
import skywatch.export as export_mod
from skywatch.catalog import load_catalog
from skywatch.config import load_settings
from skywatch.demo.mock_api import mock_transport
from skywatch.paths import state_paths
from skywatch.run import EXIT_ERROR, EXIT_OK, RunOutcome, cli, format_summary
from skywatch.timeutil import parse_iso

NOW = "2026-11-29T12:07:00Z"


def run_live(tmp_path: Path, env: dict[str, str], *extra: str, **hooks: Any) -> tuple[RunOutcome, Path, Path]:
    state, web = tmp_path / "state", tmp_path / "web"
    outcome = cli(["--now", NOW, "--data-dir", str(state), "--web-data-dir", str(web), *extra], env=env, **hooks)
    return outcome, state, web


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def mock(now: str = NOW) -> Any:
    return mock_transport(load_catalog(), load_settings(), now=parse_iso(now))


# ---------------------------------------------------------------- no env vars at all
@pytest.fixture(scope="module")
def no_env_run(tmp_path_factory: pytest.TempPathFactory) -> tuple[RunOutcome, Path, Path]:
    return run_live(tmp_path_factory.mktemp("noenv"), {})


def test_no_env_exits_zero(no_env_run: tuple[RunOutcome, Path, Path]) -> None:
    outcome, _, _ = no_env_run
    assert outcome.exit_code == EXIT_OK, outcome.error
    assert outcome.error is None


def test_no_env_travelpayouts_not_configured_with_zero_requests(no_env_run: tuple[RunOutcome, Path, Path]) -> None:
    outcome, _, _ = no_env_run
    doc = outcome.telemetry
    assert doc["providers"]["travelpayouts"]["status"] == "not_configured"
    assert doc["providers"]["travelpayouts"]["requests"]["total"] == 0
    assert doc["current"]["requests"]["total"] == 0
    assert doc["current"]["by_provider"]["travelpayouts"]["status"] == "not_configured"
    assert doc["providers"]["serpapi"]["status"] == "not_configured"
    assert outcome.ingest is not None and outcome.ingest.fares == []


def test_no_env_health_error_with_clear_reason(no_env_run: tuple[RunOutcome, Path, Path]) -> None:
    outcome, _, _ = no_env_run
    health = outcome.telemetry["health"]
    assert health["status"] == "ERROR"
    assert any("TRAVELPAYOUTS_TOKEN" in r for r in health["reasons"]), health["reasons"]
    assert outcome.telemetry["current"]["status"] == "ERROR"


def test_no_env_bundles_exported_with_167_no_data_nations(no_env_run: tuple[RunOutcome, Path, Path]) -> None:
    outcome, state, web = no_env_run
    catalog = load_catalog()
    summary = read(web / "summary.json")
    assert summary["mode"] == "live"
    assert [n["iso2"] for n in summary["nations"]] == [n.iso2 for n in catalog.nations]
    assert {n["coverage"] for n in summary["nations"]} == {"NO_DATA"}
    files = sorted(p.stem for p in (web / "nations").glob("*.json"))
    assert files == sorted(n.iso2 for n in catalog.nations)
    nation = read(web / "nations" / "MC.json")
    assert all(len(c["routes"]) == 6 for c in nation["cities"])
    assert all(r["status"] == "NO_DATA" for c in nation["cities"] for r in c["routes"])
    assert read(web / "telemetry.json")["health"]["status"] == "ERROR"
    assert read(state_paths(state).telemetry)["mode"] == "live"
    assert outcome.export is not None and outcome.export["files_written"] == 169


def test_no_env_alert_channels_not_configured(no_env_run: tuple[RunOutcome, Path, Path]) -> None:
    outcome, _, _ = no_env_run
    assert outcome.engine.alert_channels == {"telegram": "not_configured", "email": "not_configured"}
    assert "telegram=not_configured email=not_configured" in format_summary(outcome)


# ---------------------------------------------------------------- partial configuration
def test_serpapi_only_missing_is_not_an_error(tmp_path: Path) -> None:
    outcome, _, _ = run_live(tmp_path, {"TRAVELPAYOUTS_TOKEN": "fake-token"}, "--no-alerts", transport=mock())
    assert outcome.exit_code == EXIT_OK, outcome.error
    doc = outcome.telemetry
    assert doc["providers"]["travelpayouts"]["status"] == "ok"
    assert doc["providers"]["serpapi"]["status"] == "not_configured"
    assert doc["providers"]["serpapi"]["requests"]["total"] == 0
    assert doc["health"]["status"] != "ERROR", doc["health"]
    assert not any("serpapi" in r.lower() for r in doc["health"]["reasons"]), doc["health"]["reasons"]
    assert len(outcome.ingest.fares) > 0


@pytest.mark.parametrize(
    ("env", "channel", "missing"),
    [
        ({"RESEND_API_KEY": "re_partial_key_value"}, "email", "ALERT_EMAIL_TO"),
        ({"ALERT_EMAIL_TO": "partial-to@example.com"}, "email", "RESEND_API_KEY"),
        (
            {"SMTP_HOST": "smtp.partial.example", "SMTP_USER": "smtp-user-value", "ALERT_EMAIL_TO": "partial-to@example.com"},
            "email",
            "SMTP_PASS",
        ),
        ({"TELEGRAM_BOT_TOKEN": "123456:partial-bot-token"}, "telegram", "TELEGRAM_CHAT_ID"),
        ({"TELEGRAM_CHAT_ID": "-100987654321"}, "telegram", "TELEGRAM_BOT_TOKEN"),
    ],
)
def test_partial_alert_config_is_not_configured(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, env: dict[str, str], channel: str, missing: str
) -> None:
    with caplog.at_level(logging.INFO, logger="skywatch"):
        outcome, _, _ = run_live(tmp_path, env)
    assert outcome.exit_code == EXIT_OK
    assert outcome.engine.alert_channels[channel] == "not_configured"
    assert "not_configured" in caplog.text and missing in caplog.text
    for value in env.values():
        assert value not in caplog.text, "secret values must never be logged"


def test_complete_email_config_is_skipped_not_missing(tmp_path: Path) -> None:
    outcome, _, _ = run_live(tmp_path, {"RESEND_API_KEY": "re_full_key_value", "ALERT_EMAIL_TO": "full-to@example.com"})
    assert outcome.exit_code == EXIT_OK
    assert outcome.engine.alert_channels == {"telegram": "not_configured", "email": "skipped"}


def test_no_alerts_flag_disables_channels(tmp_path: Path) -> None:
    outcome, _, _ = run_live(tmp_path, {}, "--no-alerts")
    assert outcome.exit_code == EXIT_OK
    assert outcome.engine.alert_channels == {"telegram": "disabled", "email": "disabled"}


def test_secret_values_never_reach_logs_or_summary(tmp_path: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    env = {"TRAVELPAYOUTS_TOKEN": "tp-SECRET-value", "TELEGRAM_BOT_TOKEN": "tg-SECRET-value", "SMTP_PASS": "smtp-SECRET-value"}
    with caplog.at_level(logging.DEBUG):
        outcome, _, _ = run_live(tmp_path, env, "--no-alerts", transport=mock())
    printed = format_summary(outcome) + capsys.readouterr().out
    for value in env.values():
        assert value not in caplog.text and value not in printed
    assert "TRAVELPAYOUTS_TOKEN=set" in caplog.text


# ---------------------------------------------------------------- internal errors exit 1 (after recording)
def test_crash_in_engine_records_error_run_and_exports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = engine_mod.process_run
    calls = {"n": 0}

    def flaky(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom in engine")
        return real(*args, **kwargs)  # the CLI's best-effort fallback scoring

    monkeypatch.setattr(engine_mod, "process_run", flaky)
    outcome, state, web = run_live(tmp_path, {})
    assert outcome.exit_code == EXIT_ERROR
    assert "boom in engine" in (outcome.error or "")
    saved = json.loads(state_paths(state).telemetry.read_text(encoding="utf-8"))
    assert saved["health"]["status"] == "ERROR"
    assert any("boom in engine" in r for r in saved["health"]["reasons"]), saved["health"]["reasons"]
    assert len(list((web / "nations").glob("*.json"))) == 167
    assert read(web / "telemetry.json")["health"]["status"] == "ERROR"


def test_crash_in_export_still_records_error_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = export_mod.export_bundles
    calls = {"n": 0}

    def flaky(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("disk full")
        return real(*args, **kwargs)

    monkeypatch.setattr(export_mod, "export_bundles", flaky)
    outcome, state, web = run_live(tmp_path, {})
    assert outcome.exit_code == EXIT_ERROR
    saved = json.loads(state_paths(state).telemetry.read_text(encoding="utf-8"))
    assert saved["health"]["status"] == "ERROR"
    assert saved["current"]["status"] == "ERROR" and saved["runs"][-1]["status"] == "ERROR"
    assert any("disk full" in r for r in saved["health"]["reasons"])
    assert read(web / "summary.json")["mode"] == "live"
    assert len(list((web / "nations").glob("*.json"))) == 167
