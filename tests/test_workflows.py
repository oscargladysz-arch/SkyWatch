"""Static checks for the GitHub Actions workflows (ARCHITECTURE.md §12).

Pages actions: the user asked for upload-pages-artifact@v3 + deploy-pages@v4 "unless deprecated/broken".
Both depend on the Node 20 runtime that GitHub removed from Actions runners on 2026-09-23
(deploy-pages@v4 declares `node20`; upload-pages-artifact@v3 wraps upload-artifact@v4), so the
workflow pins the current Node 24 majors, v5 + v5. That is asserted below.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Iterator
from typing import Any

import pytest
import yaml

from skywatch.config import load_settings
from skywatch.paths import ROOT

WORKFLOWS = ROOT / ".github" / "workflows"
SCRAPE = "scrape-and-deploy.yml"
CI = "ci.yml"

SECRET_VARS = (
    "TRAVELPAYOUTS_TOKEN",
    "SERPAPI_KEY",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "RESEND_API_KEY",
    "RESEND_FROM",
    "ALERT_EMAIL_TO",
    "SMTP_HOST",
    "SMTP_PORT",
    "SMTP_USER",
    "SMTP_PASS",
    "SMTP_FROM",
)


def load(name: str) -> dict[str, Any]:
    doc = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(doc, dict), f"{name} did not parse to a mapping"
    # PyYAML follows YAML 1.1, where the bare key `on` parses as boolean True.
    if True in doc:
        doc["on"] = doc.pop(True)
    return doc


def steps(doc: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    for job_id, job in doc["jobs"].items():
        for step in job.get("steps", []):
            yield job_id, step


def uses(doc: dict[str, Any]) -> list[str]:
    return [s["uses"] for _, s in steps(doc) if "uses" in s]


def step_named(doc: dict[str, Any], needle: str) -> dict[str, Any]:
    found = [s for _, s in steps(doc) if needle.lower() in str(s.get("name", "")).lower()]
    assert len(found) == 1, f"expected exactly one step named like {needle!r}, found {len(found)}"
    return found[0]


def step_with_id(doc: dict[str, Any], step_id: str) -> dict[str, Any]:
    found = [s for _, s in steps(doc) if s.get("id") == step_id]
    assert len(found) == 1, f"expected exactly one step with id {step_id!r}"
    return found[0]


@pytest.fixture(scope="module")
def scrape() -> dict[str, Any]:
    return load(SCRAPE)


@pytest.fixture(scope="module")
def ci() -> dict[str, Any]:
    return load(CI)


# ---------------------------------------------------------------- scrape-and-deploy.yml
def test_both_workflows_parse() -> None:
    for name in (SCRAPE, CI):
        doc = load(name)
        assert doc.get("name")
        assert doc.get("on")
        assert doc.get("jobs")


def test_schedule_is_hourly_and_matches_settings(scrape: dict[str, Any]) -> None:
    assert scrape["on"]["schedule"] == [{"cron": "17 * * * *"}]
    # The dashboard's countdown and STALE flag read the cadence from settings.yaml.
    schedule = load_settings().schedule
    assert (schedule.cron, schedule.cadence_hours) == ("17 * * * *", 1)


def test_workflow_dispatch_boolean_inputs(scrape: dict[str, Any]) -> None:
    inputs = scrape["on"]["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"dry_run", "send_alerts"}
    assert inputs["dry_run"]["type"] == "boolean"
    assert inputs["dry_run"]["default"] is False
    assert inputs["send_alerts"]["type"] == "boolean"
    assert inputs["send_alerts"]["default"] is True


def test_permissions(scrape: dict[str, Any]) -> None:
    assert scrape["permissions"] == {"contents": "write", "pages": "write", "id-token": "write"}


def test_concurrency_and_timeouts(scrape: dict[str, Any]) -> None:
    assert scrape["concurrency"]["group"] == "skywatch-scrape"
    assert scrape["concurrency"]["cancel-in-progress"] is False
    for job_id, job in scrape["jobs"].items():
        assert isinstance(job.get("timeout-minutes"), int), f"job {job_id} needs timeout-minutes"
    assert isinstance(step_with_id(scrape, "scrape").get("timeout-minutes"), int)


def test_checkout_is_shallow(scrape: dict[str, Any]) -> None:
    checkout = [s for _, s in steps(scrape) if s.get("uses", "").startswith("actions/checkout@")]
    assert checkout and all(s.get("with", {}).get("fetch-depth") == 1 for s in checkout)


def test_python_312_with_pip_cache(scrape: dict[str, Any]) -> None:
    py = [s for _, s in steps(scrape) if s.get("uses", "").startswith("actions/setup-python@")]
    assert len(py) == 1
    assert str(py[0]["with"]["python-version"]) == "3.12"
    assert py[0]["with"]["cache"] == "pip"
    assert "requirements.txt" in py[0]["with"]["cache-dependency-path"]
    assert any("pip install -r requirements.txt" in s.get("run", "") for _, s in steps(scrape))


def test_scrape_step_passes_every_secret_and_dashboard_url(scrape: dict[str, Any]) -> None:
    step = step_with_id(scrape, "scrape")
    env = step["env"]
    for name in SECRET_VARS:
        assert env.get(name) == f"${{{{ secrets.{name} }}}}", f"{name} not passed from secrets"
    script = step["run"]
    assert "python -m skywatch.run" in script
    assert "SKYWATCH_DASHBOARD_URL" in script and "export SKYWATCH_DASHBOARD_URL" in script
    assert "${GITHUB_REPOSITORY_OWNER,,}" in script, "owner must be lowercased"
    assert 'https://${owner}.github.io/${repo}/' in script


def test_inputs_map_to_cli_flags(scrape: dict[str, Any]) -> None:
    step = step_with_id(scrape, "scrape")
    assert step["env"]["DRY_RUN"] == "${{ inputs.dry_run }}"
    assert step["env"]["SEND_ALERTS"] == "${{ inputs.send_alerts }}"
    script = step["run"]
    assert re.search(r'DRY_RUN\}?"? = "true".*--dry-run', script)
    assert re.search(r'SEND_ALERTS\}?"? = "false".*--no-alerts', script)


def test_failed_scrape_still_deploys_then_fails(scrape: dict[str, Any]) -> None:
    step = step_with_id(scrape, "scrape")
    assert step.get("continue-on-error") is True
    restore = step_named(scrape, "restore the previous data")
    assert restore["if"] == "steps.scrape.outcome == 'failure'"
    assert "git checkout -- data web/public/data" in restore["run"]
    fail = step_named(scrape, "fail the job")
    assert fail["if"] == "steps.scrape.outcome == 'failure'"
    assert "exit 1" in fail["run"]
    # The failing step is the last one, after the Pages artifact upload.
    job_steps = scrape["jobs"]["scrape"]["steps"]
    upload_idx = next(i for i, s in enumerate(job_steps) if "upload-pages-artifact" in s.get("uses", ""))
    assert job_steps.index(fail) == len(job_steps) - 1 > upload_idx
    deploy = scrape["jobs"]["deploy"]
    assert deploy["needs"] == "scrape"
    assert "!cancelled()" in deploy["if"]


def test_commit_step(scrape: dict[str, Any]) -> None:
    commit = step_named(scrape, "commit")
    cond = commit["if"]
    assert "steps.scrape.outcome == 'success'" in cond
    assert "inputs.dry_run != true" in cond, "dry runs must skip the commit"
    script = commit["run"]
    assert 'git config user.name "github-actions[bot]"' in script
    assert "git add -A -- data web/public/data" in script
    assert "git diff --cached --quiet" in script, "commit only if changed"
    assert "[skip ci]" in script
    assert "git pull --rebase" in script
    assert "git push" in script and "for attempt in" in script, "push needs a retry loop"


def test_node_24_build(scrape: dict[str, Any]) -> None:
    node = [s for _, s in steps(scrape) if s.get("uses", "").startswith("actions/setup-node@")]
    assert len(node) == 1
    assert str(node[0]["with"]["node-version"]) == "24"
    assert node[0]["with"]["cache"] == "npm"
    assert node[0]["with"]["cache-dependency-path"] == "web/package-lock.json"
    runs = {(s.get("working-directory"), s.get("run")) for _, s in steps(scrape) if "run" in s}
    assert ("web", "npm ci") in runs
    assert ("web", "npm run build") in runs


def test_node_20_comment_present() -> None:
    for name in (SCRAPE, CI):
        text = (WORKFLOWS / name).read_text(encoding="utf-8")
        assert re.search(r"#.*Node 20.*end-of-life", text), f"{name}: explain why Node 24, not 20"
        assert not re.search(r"node-version:\s*['\"]?20", text)


def test_pages_actions(scrape: dict[str, Any]) -> None:
    all_uses = uses(scrape)
    assert "actions/upload-pages-artifact@v5" in all_uses
    assert "actions/deploy-pages@v5" in all_uses
    upload = next(s for _, s in steps(scrape) if s.get("uses") == "actions/upload-pages-artifact@v5")
    assert upload["with"]["path"] == "web/dist"
    deploy = scrape["jobs"]["deploy"]
    assert deploy["environment"]["name"] == "github-pages"
    assert deploy["steps"][0]["uses"] == "actions/deploy-pages@v5"


def test_current_action_majors() -> None:
    expected = {
        "actions/checkout": "v7",
        "actions/setup-python": "v7",
        "actions/setup-node": "v7",
    }
    for name in (SCRAPE, CI):
        for ref in uses(load(name)):
            action, _, version = ref.partition("@")
            if action in expected:
                assert version == expected[action], f"{name}: {ref}"


def _bash_bodies(doc: dict[str, Any]) -> list[str]:
    # Replace GitHub expressions so the remaining text is plain bash.
    return [re.sub(r"\$\{\{.*?\}\}", "X", s["run"]) for _, s in steps(doc) if "run" in s]


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")
def test_run_scripts_are_valid_bash() -> None:
    for name in (SCRAPE, CI):
        for body in _bash_bodies(load(name)):
            proc = subprocess.run(["bash", "-n"], input=body, text=True, capture_output=True)
            assert proc.returncode == 0, f"{name}: bash syntax error: {proc.stderr}\n{body}"


# ---------------------------------------------------------------- ci.yml
def test_ci_triggers(ci: dict[str, Any]) -> None:
    on = ci["on"]
    assert "push" in on and "pull_request" in on
    assert on["push"]["branches"] == ["main"]
    assert ci["permissions"] == {"contents": "read"}


def test_ci_runs_pytest(ci: dict[str, Any]) -> None:
    job = ci["jobs"]["python"]
    py = [s for s in job["steps"] if s.get("uses", "").startswith("actions/setup-python@")]
    assert str(py[0]["with"]["python-version"]) == "3.12"
    runs = [s.get("run", "") for s in job["steps"]]
    assert any("pip install -r requirements-dev.txt" in r for r in runs)
    assert any(r.strip() == "python -m pytest" for r in runs)


def test_ci_web_lint_test_build(ci: dict[str, Any]) -> None:
    job = ci["jobs"]["web"]
    assert job["defaults"]["run"]["working-directory"] == "web"
    node = [s for s in job["steps"] if s.get("uses", "").startswith("actions/setup-node@")]
    assert str(node[0]["with"]["node-version"]) == "24"
    assert node[0]["with"]["cache-dependency-path"] == "web/package-lock.json"
    runs = [s["run"] for s in job["steps"] if "run" in s]
    assert runs == ["npm ci", "npm run lint", "npm run test", "npm run build"]
    for job_id, j in ci["jobs"].items():
        assert isinstance(j.get("timeout-minutes"), int), f"job {job_id} needs timeout-minutes"
